from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounting.ledger import entry
from apps.accounting.models import SettlementPosition
from apps.audit.services import record
from apps.common.errors import DomainError
from apps.common.locking import cutover_gate, posting_gates
from apps.common.money import allocate, minor, rounded
from apps.documents.models import Approval, Document, DocumentLine, DocumentSequence, LineMatch
from apps.documents.services import (
    approval_policy,
    authorize_kind,
    get_document,
    match,
    remaining_quantity,
    serialize,
)
from apps.integrations.models import OutboxEvent
from apps.inventory.models import (
    CostingPolicy,
    CountFreeze,
    InventoryValueAdjustment,
    StockBucket,
)
from apps.inventory.services import StockBook, ensure_bucket, lock_valuations
from apps.organizations.models import Party
from apps.taxation.calculator import calculate
from apps.taxation.models import TaxTransaction

INVOICES = {"SALES_INVOICE", "SUPPLIER_INVOICE"}
CREDITS = {"CREDIT_NOTE", "SUPPLIER_CREDIT"}
RECEIVING = {"RECEIPT", "OPENING", "CUSTOMER_RETURN", "RETURN_ACCEPTANCE", "TRANSFER_RECEIPT"}


def _source_locks(ctx, doc):
    initial_version = doc.version
    ids = {doc.id}
    if doc.source_id:
        ids.add(doc.source_id)
    origin_ids = set(
        doc.lines.exclude(origin_line=None).values_list("origin_line__document_id", flat=True)
    )
    ids.update(origin_ids)
    ids.update(
        doc.lines.exclude(related_return=None).values_list("related_return__document_id", flat=True)
    )
    ids.update(doc.allocation_plans.values_list("invoice_id", flat=True))
    if doc.kind == "PAYMENT_REVERSAL":
        from apps.accounting.models import PaymentAllocation

        ids.update(
            PaymentAllocation.objects.filter(payment__document_id=doc.source_id).values_list(
                "invoice_id", flat=True
            )
        )
        ids.update(
            PaymentAllocation.objects.filter(payment__document_id=doc.source_id).values_list(
                "source_id", flat=True
            )
        )
    # Recursively include immutable upstream receipts/orders used by matching.
    while True:
        expanded = set(
            Document.objects.filter(id__in=ids)
            .exclude(source=None)
            .values_list("source_id", flat=True)
        )
        if expanded <= ids:
            break
        ids.update(expanded)
    list(
        Document.objects.filter(organization=ctx.organization, id__in=ids)
        .order_by("id")
        .select_for_update()
    )
    list(
        DocumentLine.objects.filter(organization=ctx.organization, document_id__in=ids)
        .order_by("id")
        .select_for_update()
    )
    doc = get_document(ctx, doc.id)
    if doc.version != initial_version:
        raise DomainError("stale_version", "Document changed while acquiring posting locks.", 412)
    if doc.kind == "PAYMENT_REVERSAL":
        current_dependencies = set(
            PaymentAllocation.objects.filter(payment__document_id=doc.source_id).values_list(
                "invoice_id", flat=True
            )
        )
        current_dependencies.update(
            PaymentAllocation.objects.filter(payment__document_id=doc.source_id).values_list(
                "source_id", flat=True
            )
        )
        if not current_dependencies <= ids:
            raise DomainError(
                "posting_dependencies_changed",
                "Payment allocations changed during lock acquisition; retry the reversal.",
            )
    return doc


def _proportion(origin, target, field, match_kind):
    remaining = remaining_quantity(origin, match_kind)
    if target.base_quantity > remaining or target.base_quantity <= 0:
        raise DomainError(
            "quantity_exceeded", "Quantity exceeds the source line's remaining quantity."
        )
    value = getattr(origin, field)
    if target.base_quantity == remaining:
        used = (
            LineMatch.objects.filter(source_line=origin, kind=match_kind).aggregate(
                total=Sum(f"target_line__{field}")
            )["total"]
            or 0
        )
        return value - used
    return rounded(Decimal(value) * target.base_quantity / origin.base_quantity)


def _origin(line, kinds):
    if line.origin_line is None or line.origin_line.document.kind not in kinds:
        raise DomainError(
            "origin_required", f"Link this line to a posted {'/'.join(sorted(kinds))} line.", 422
        )
    if line.origin_line.product_id != line.product_id:
        raise DomainError("invalid_origin", "Origin product does not match.", 422)
    return line.origin_line


def _unbilled_receipt(origin):
    invoices = LineMatch.objects.filter(source_line=origin, kind="PURCHASE_INVOICE")
    billed_qty = sum(invoices.values_list("quantity", flat=True), Decimal(0))
    billed_cost = sum(invoices.values_list("target_line__stock_value_minor", flat=True), 0)
    return_lines = DocumentLine.objects.filter(
        origin_line=origin, document__kind="SUPPLIER_RETURN", document__status="POSTED"
    )
    returned_qty = sum(
        (Decimal(row.snapshot.get("unbilled_quantity", "0")) for row in return_lines), Decimal(0)
    )
    returned_cost = sum(
        (int(row.snapshot.get("unbilled_cost_minor", 0)) for row in return_lines), 0
    )
    return (
        origin.base_quantity - billed_qty - returned_qty,
        origin.stock_value_minor - billed_cost - returned_cost,
    )


def _buckets(ctx, doc, lines, states):
    by_line = {}
    all_buckets = {}
    for line in lines:
        if not line.product_id or line.product.item_type != "STOCKED":
            by_line[line.id] = []
            continue
        selected = []
        if doc.kind in RECEIVING:
            status = "RETURN_PENDING" if doc.kind == "CUSTOMER_RETURN" else line.disposition
            if doc.kind in {"RECEIPT", "OPENING", "TRANSFER_RECEIPT"} and status not in {
                "SELLABLE",
                "QUARANTINE",
            }:
                raise DomainError(
                    "invalid_disposition",
                    "New owned stock must be sellable or quality-quarantined.",
                    422,
                )
            if doc.kind == "RETURN_ACCEPTANCE" and status not in {"SELLABLE", "DAMAGED"}:
                raise DomainError(
                    "invalid_disposition", "Inspect the return into sellable or damaged stock.", 422
                )
            warehouse_id = doc.warehouse_id
            if doc.kind == "TRANSFER_RECEIPT":
                origin = _origin(line, {"TRANSFER"})
                warehouse_id = origin.document.destination_id
                if doc.warehouse_id != warehouse_id:
                    raise DomainError(
                        "invalid_destination",
                        "Receive into the transfer's destination warehouse.",
                        422,
                    )
            if not warehouse_id:
                raise DomainError("warehouse_required", "This document requires a warehouse.", 422)
            bucket = ensure_bucket(
                ctx, line.product, warehouse_id, line.lot_code, line.expiry_date, status
            )
            selected.append(bucket)
            line.bucket = bucket
            if doc.kind in {"RETURN_ACCEPTANCE", "TRANSFER_RECEIPT"}:
                origin = line.origin_line
                source_id = (
                    origin.snapshot.get("transit_bucket_id")
                    if doc.kind == "TRANSFER_RECEIPT"
                    else str(origin.bucket_id)
                )
                source = (
                    StockBucket.objects.select_related("lot", "location")
                    .filter(pk=source_id, organization=ctx.organization)
                    .first()
                )
                if source is None or source.product_id != line.product_id:
                    raise DomainError(
                        "invalid_origin_bucket",
                        "Original transit/inspection bucket was not found.",
                        422,
                    )
                ctx.warehouse(source.location.warehouse_id)
                selected.append(source)
        elif doc.kind == "TRANSFER":
            if not line.bucket_id or line.bucket.status != "SELLABLE" or not doc.destination_id:
                raise DomainError(
                    "transfer_bucket_required",
                    "Specify source sellable buckets and a destination.",
                    422,
                )
            if (
                line.bucket.location.warehouse_id != doc.warehouse_id
                or doc.warehouse_id == doc.destination_id
            ):
                raise DomainError(
                    "invalid_transfer",
                    "Transfer between distinct matching source/destination warehouses.",
                    422,
                )
            transit = ensure_bucket(
                ctx,
                line.product,
                doc.warehouse_id,
                line.bucket.lot.code,
                line.bucket.lot.expires_on,
                "TRANSIT",
            )
            selected.extend([line.bucket, transit])
        elif doc.kind == "SALES_INVOICE":
            if not doc.warehouse_id:
                raise DomainError("warehouse_required", "Stocked sales require a warehouse.", 422)
            query = StockBucket.objects.filter(
                organization=ctx.organization,
                product=line.product,
                location__warehouse_id=doc.warehouse_id,
                status="SELLABLE",
            )
            if line.bucket_id:
                query = query.filter(pk=line.bucket_id)
            selected = list(query.select_related("lot", "location"))
        elif doc.kind in {"ADJUSTMENT", "COUNT", "SUPPLIER_RETURN"}:
            if not line.bucket_id:
                raise DomainError("bucket_required", "Specify the stock bucket.", 422)
            if doc.warehouse_id and line.bucket.location.warehouse_id != doc.warehouse_id:
                raise DomainError("invalid_bucket", "Bucket belongs to another warehouse.", 422)
            selected.append(line.bucket)
        by_line[line.id] = selected
        all_buckets.update({bucket.id: bucket for bucket in selected})
    # Lock bucket identities before balances, using the same ascending UUID order.
    list(StockBucket.objects.filter(id__in=all_buckets).order_by("id").select_for_update())
    return by_line, list(all_buckets.values())


def _variance(ctx, doc, line, book, delta, receipt_quantity):
    policy = CostingPolicy.objects.filter(organization=ctx.organization).first()
    if not policy or not policy.variance_approved or not doc.reason.strip():
        raise DomainError(
            "variance_policy_required",
            "Approve the costing variance policy and record a reason before allocating a difference.",
            422,
        )
    if receipt_quantity <= 0:
        raise DomainError(
            "invalid_variance_quantity", "Cost variance quantity must be positive.", 422
        )
    state = book.states[line.product_id]
    fraction = min(state.quantity, receipt_quantity) / receipt_quantity
    candidate = rounded(Decimal(delta) * fraction)
    capitalized = max(-state.value_minor, candidate)
    if state.value_minor + capitalized < state.impairment_minor:
        raise DomainError(
            "impairment_floor",
            "Resolve impairment before reducing gross value below its allowance.",
        )
    state.value_minor += capitalized
    state.sequence += 1
    state.last_business_date = doc.business_date
    InventoryValueAdjustment.objects.create(
        organization=ctx.organization,
        document=doc,
        product=line.product,
        business_date=doc.business_date,
        value_delta_minor=capitalized,
        operands={
            "policy_id": str(policy.id),
            "policy_version": policy.version,
            "receipt_quantity": str(receipt_quantity),
            "pool_quantity": str(state.quantity),
            "delta_minor": delta,
            "capitalized_minor": capitalized,
            "expense_minor": delta - capitalized,
            "floor_applied": capitalized != candidate,
        },
    )
    return capitalized, delta - capitalized


def _invoice(ctx, doc, lines, book, buckets, tax_period):
    if not doc.party_id:
        raise DomainError("party_required", "Invoices require a trading party.", 422)
    if doc.kind == "SALES_INVOICE" and doc.party.kind not in {"CUSTOMER", "BOTH"}:
        raise DomainError("invalid_party", "Sales require a customer.", 422)
    if doc.kind == "SUPPLIER_INVOICE" and doc.party.kind not in {"SUPPLIER", "BOTH"}:
        raise DomainError("invalid_party", "Purchases require a supplier.", 422)
    if doc.kind == "SUPPLIER_INVOICE" and not doc.reference.strip():
        raise DomainError(
            "supplier_reference_required", "Record the supplier's invoice number.", 422
        )
    calculated = calculate(doc, lines)
    specs = []
    for line in lines:
        result = calculated[str(line.id)]
        line.tax_rule = result["rule"]
        for field in ["discount_minor", "net_minor", "tax_minor", "gross_minor"]:
            setattr(line, field, result[field])
        line.snapshot["tax"] = {
            "rule_id": str(result["rule"].id),
            "treatment": result["rule"].tax_code.treatment,
            "authority_source": result["rule"].authority_source,
            "recoverable_fraction": str(result["rule"].recoverable_fraction),
            "components": [
                {
                    "id": str(component.id),
                    "name": component.name,
                    "rate": str(component.rate),
                    "amount_minor": amount,
                    "compound": component.compound,
                }
                for component, amount in result["components"]
            ],
        }
        dimensions = {
            "party": doc.party_id,
            "product": line.product_id,
            "warehouse": doc.warehouse_id,
        }
        recoverable = rounded(Decimal(line.tax_minor) * result["rule"].recoverable_fraction)
        if line.tax_minor and not ctx.organization.tax_registration:
            raise DomainError(
                "tax_registration_required",
                "Record tax registration before posting VAT-bearing invoices.",
                422,
            )
        if doc.kind == "SUPPLIER_INVOICE" and recoverable and not doc.party.tax_registration:
            raise DomainError(
                "supplier_tax_registration_required",
                "Record supplier tax registration before claiming input VAT.",
                422,
            )
        if doc.kind == "SALES_INVOICE":
            if line.product_id and line.product.item_type == "STOCKED":
                if line.origin_line:
                    _origin(line, {"SALES_ORDER"})
                    match(ctx, line.origin_line, line, "SALE", line.base_quantity)
                cost, impairment = book.issue_fefo(line, buckets[line.id], line.base_quantity)
                line.stock_value_minor = cost
                line.original_cost_minor = cost - impairment
                specs.extend([("COGS", cost, dimensions), ("INVENTORY", -cost, dimensions)])
            else:
                line.snapshot["recognition"] = (
                    "invoice_date_service_completion_confirmed_by_approval"
                )
            revenue_code = line.account.code if line.account_id else "SALES"
            if line.account_id and (line.account.kind != "REVENUE" or line.account.control):
                raise DomainError(
                    "invalid_revenue_account", "Select a non-control revenue account.", 422
                )
            specs.extend(
                [
                    ("AR", line.gross_minor, dimensions),
                    (revenue_code, -line.net_minor, dimensions),
                    ("OUTPUT_TAX", -line.tax_minor, dimensions),
                ]
            )
        else:
            acquisition = line.net_minor + line.tax_minor - recoverable
            if line.product_id and line.product.item_type == "STOCKED":
                origin = _origin(line, {"RECEIPT"})
                remaining_qty, remaining_cost = _unbilled_receipt(origin)
                if line.base_quantity > remaining_qty or line.base_quantity <= 0:
                    raise DomainError(
                        "quantity_exceeded", "This receipt quantity was invoiced or returned."
                    )
                receipt_cost = (
                    remaining_cost
                    if line.base_quantity == remaining_qty
                    else rounded(
                        Decimal(origin.stock_value_minor)
                        * line.base_quantity
                        / origin.base_quantity
                    )
                )
                line.stock_value_minor = receipt_cost
                match(ctx, origin, line, "PURCHASE_INVOICE", line.base_quantity)
                variance = acquisition - receipt_cost
                capitalized, expensed = (
                    _variance(ctx, doc, line, book, variance, line.base_quantity)
                    if variance
                    else (0, 0)
                )
                specs.extend(
                    [
                        ("GRNI", receipt_cost, dimensions),
                        ("INVENTORY", capitalized, dimensions),
                        ("PPV", expensed, dimensions),
                    ]
                )
            else:
                if (
                    not line.account_id
                    or line.account.control
                    or line.account.kind not in {"EXPENSE", "ASSET"}
                ):
                    raise DomainError(
                        "expense_account_required",
                        "Direct AP bills need a non-control expense/asset account.",
                        422,
                    )
                specs.append((line.account.code, acquisition, dimensions))
            specs.extend(
                [("INPUT_TAX", recoverable, dimensions), ("AP", -line.gross_minor, dimensions)]
            )
        parts = {str(component.id): amount for component, amount in result["components"]}
        from apps.common.money import allocate

        recoveries = allocate(recoverable, parts)
        for component, amount in result["components"]:
            TaxTransaction.objects.create(
                organization=ctx.organization,
                document=doc,
                line=line,
                rule=line.tax_rule,
                component=component,
                tax_period=tax_period,
                tax_date=doc.tax_date or doc.business_date,
                direction="OUTPUT" if doc.kind == "SALES_INVOICE" else "INPUT",
                taxable_minor=line.net_minor,
                tax_minor=amount,
                recoverable_minor=recoveries[str(component.id)]
                if doc.kind == "SUPPLIER_INVOICE"
                else 0,
                snapshot=line.snapshot["tax"],
            )
    doc.net_minor = sum(line.net_minor for line in lines)
    doc.tax_minor = sum(line.tax_minor for line in lines)
    doc.gross_minor = doc.net_minor + doc.tax_minor
    rounded(doc.gross_minor)
    if doc.kind == "SALES_INVOICE" and doc.party.credit_limit_minor:
        existing = sum(
            (
                p.open_minor
                for p in SettlementPosition.objects.filter(
                    organization=ctx.organization,
                    document__party=doc.party,
                    document__kind="SALES_INVOICE",
                )
            ),
            0,
        )
        if existing + doc.gross_minor > doc.party.credit_limit_minor:
            raise DomainError("credit_limit", "The customer credit limit would be exceeded.")
    SettlementPosition.objects.create(
        organization=ctx.organization, document=doc, total_minor=doc.gross_minor
    )
    return specs


def _credit(ctx, doc, lines, tax_period):
    if not doc.party_id:
        raise DomainError("party_required", "Credit notes require the original trading party.", 422)
    specs = []
    sign = 1 if doc.kind == "CREDIT_NOTE" else -1
    kind = "CUSTOMER_CREDIT" if sign == 1 else "SUPPLIER_CREDIT"
    positions = {
        row.document_id: row
        for row in SettlementPosition.objects.filter(
            organization=ctx.organization,
            document_id__in={line.origin_line.document_id for line in lines if line.origin_line},
        )
        .order_by("id")
        .select_for_update()
    }
    for line in lines:
        original = _origin(line, {"SALES_INVOICE"} if sign == 1 else {"SUPPLIER_INVOICE"})
        line.net_minor = _proportion(original, line, "net_minor", kind)
        line.tax_minor = _proportion(original, line, "tax_minor", kind)
        line.gross_minor = line.net_minor + line.tax_minor
        line.tax_code = original.tax_code
        line.tax_rule = original.tax_rule
        line.snapshot["tax"] = original.snapshot["tax"]
        match(ctx, original, line, kind, line.base_quantity)
        position = positions.get(original.document_id)
        if position is None:
            raise DomainError(
                "missing_open_item", "The original invoice has no settlement position."
            )
        applied = min(line.gross_minor, max(position.open_minor, 0))
        excess = line.gross_minor - applied
        position.credited_minor += applied
        line.snapshot["credit_applied_minor"] = applied
        dimensions = {"party": doc.party_id, "product": line.product_id}
        original_tax = list(
            TaxTransaction.objects.filter(line=original).select_related("component", "rule")
        )
        previously_reversed = {
            row["component_id"]: row
            for row in TaxTransaction.objects.filter(
                organization=ctx.organization,
                line__origin_line=original,
                document__kind=doc.kind,
                document__status="POSTED",
            )
            .values("component_id")
            .annotate(tax=Sum("tax_minor"), recovery=Sum("recoverable_minor"))
        }
        remaining_taxes = {
            str(row.component_id): row.tax_minor
            + previously_reversed.get(row.component_id, {}).get("tax", 0)
            for row in original_tax
        }
        taxes = allocate(line.tax_minor, remaining_taxes)
        recoveries = {}
        for row in original_tax:
            key = str(row.component_id)
            remaining_recovery = row.recoverable_minor + previously_reversed.get(
                row.component_id, {}
            ).get("recovery", 0)
            recoveries[key] = (
                rounded(Decimal(taxes[key]) * remaining_recovery / remaining_taxes[key])
                if sign == -1 and remaining_taxes[key]
                else 0
            )
        recovery = sum(recoveries.values())
        if sign == 1:
            specs.extend(
                [
                    ("SALES_RETURNS", line.net_minor, dimensions),
                    ("OUTPUT_TAX", line.tax_minor, dimensions),
                    ("AR", -applied, dimensions),
                    ("CUSTOMER_DEPOSITS", -excess, dimensions),
                ]
            )
        else:
            acquisition = line.gross_minor - recovery
            # Stock supplier credits reclassify the prior physical return clearing balance.
            if line.product_id and line.product.item_type == "STOCKED":
                returned = line.related_return
                if returned is None or returned.origin_line_id != original.origin_line_id:
                    raise DomainError(
                        "physical_return_required",
                        "Stock supplier credits must link the matching posted supplier-return line.",
                        422,
                    )
                eligible = Decimal(returned.snapshot.get("billed_quantity", "0"))
                clearing_total = int(returned.snapshot.get("clearing_minor", 0))
                previous = LineMatch.objects.filter(
                    source_line=returned, kind="SUPPLIER_RETURN_CREDIT"
                )
                used_qty = sum(previous.values_list("quantity", flat=True), Decimal(0))
                used_cost = sum(
                    (
                        int(v.get("return_clearing_minor", 0))
                        for v in previous.values_list("target_line__snapshot", flat=True)
                    ),
                    0,
                )
                if line.base_quantity > eligible - used_qty:
                    raise DomainError(
                        "return_credit_exceeded",
                        "Credit exceeds the invoiced quantity actually returned.",
                    )
                clearing = (
                    clearing_total - used_cost
                    if line.base_quantity == eligible - used_qty
                    else rounded(Decimal(clearing_total) * line.base_quantity / eligible)
                )
                match(ctx, returned, line, "SUPPLIER_RETURN_CREDIT", line.base_quantity)
                line.snapshot["return_clearing_minor"] = clearing
                specs.extend(
                    [
                        ("SUPPLIER_RETURN_CLEARING", -clearing, dimensions),
                        ("PPV", -(acquisition - clearing), dimensions),
                    ]
                )
            else:
                if not original.account_id:
                    raise DomainError(
                        "missing_expense_account", "Original expense coding is missing."
                    )
                specs.append((original.account.code, -acquisition, dimensions))
            specs.extend(
                [
                    ("INPUT_TAX", -recovery, dimensions),
                    ("AP", applied, dimensions),
                    ("SUPPLIER_ADVANCES", excess, dimensions),
                ]
            )
        for row in original_tax:
            amount = taxes[str(row.component_id)]
            recovery = recoveries[str(row.component_id)]
            TaxTransaction.objects.create(
                organization=ctx.organization,
                document=doc,
                line=line,
                rule=row.rule,
                component=row.component,
                tax_period=tax_period,
                tax_date=doc.tax_date or doc.business_date,
                direction=row.direction,
                taxable_minor=-line.net_minor,
                tax_minor=-amount,
                recoverable_minor=-recovery,
                snapshot=original.snapshot["tax"],
            )
    for position in positions.values():
        position.save(update_fields=["credited_minor"])
    doc.net_minor = sum(line.net_minor for line in lines)
    doc.tax_minor = sum(line.tax_minor for line in lines)
    doc.gross_minor = doc.net_minor + doc.tax_minor
    return specs


def _inventory(ctx, doc, lines, book, buckets):
    specs = []
    for line in lines:
        if not line.product_id or line.product.item_type != "STOCKED":
            raise DomainError(
                "stocked_item_required", "This stock command requires stocked products.", 422
            )
        selected = buckets[line.id]
        quantity = line.base_quantity
        dims = {"product": line.product_id, "warehouse": doc.warehouse_id, "party": doc.party_id}
        if doc.kind in {"RECEIPT", "OPENING"}:
            if doc.kind == "RECEIPT":
                if not doc.party_id or doc.party.kind not in {"SUPPLIER", "BOTH"}:
                    raise DomainError(
                        "supplier_required", "Goods receipts require a supplier.", 422
                    )
                if line.origin_line:
                    origin = _origin(line, {"PURCHASE_ORDER"})
                    match(ctx, origin, line, "RECEIPT", quantity)
                elif not doc.reason.strip():
                    raise DomainError(
                        "direct_receipt_reason", "Authorize a direct receipt with a reason.", 422
                    )
            value = minor(line.quantity * line.unit_price, ctx.organization.currency_places)
            book.receive(line, selected[0], quantity, value)
            line.stock_value_minor = value
            specs.extend(
                [
                    ("INVENTORY", value, dims),
                    ("GRNI" if doc.kind == "RECEIPT" else "OPENING_EQUITY", -value, dims),
                ]
            )
        elif doc.kind == "CUSTOMER_RETURN":
            origin = _origin(line, {"SALES_INVOICE"})
            if line.lot_code not in {
                item["lot"] for item in origin.snapshot.get("allocations", [])
            }:
                raise DomainError(
                    "return_lot", "Return a lot actually delivered by the original sale.", 422
                )
            already_returned = LineMatch.objects.filter(
                source_line=origin, kind="PHYSICAL_RETURN", target_line__lot_code=line.lot_code
            ).aggregate(total=Sum("quantity"))["total"] or Decimal(0)
            sold_lot_qty = sum(
                (
                    Decimal(item["quantity"])
                    for item in origin.snapshot.get("allocations", [])
                    if item["lot"] == line.lot_code
                ),
                Decimal(0),
            )
            if already_returned + quantity > sold_lot_qty:
                raise DomainError(
                    "return_lot_quantity", "Return quantity exceeds this delivered lot."
                )
            cost = _proportion(origin, line, "original_cost_minor", "PHYSICAL_RETURN")
            match(ctx, origin, line, "PHYSICAL_RETURN", quantity)
            line.original_cost_minor = cost
            book.receive(line, selected[0], quantity, 0)
        elif doc.kind == "RETURN_ACCEPTANCE":
            origin = _origin(line, {"CUSTOMER_RETURN"})
            cost = _proportion(origin, line, "original_cost_minor", "RETURN_INSPECTION")
            match(ctx, origin, line, "RETURN_INSPECTION", quantity)
            destination, source = selected
            book.take(line, source, quantity)
            value = cost if destination.status == "SELLABLE" else 0
            book.receive(line, destination, quantity, value)
            line.original_cost_minor = cost
            line.stock_value_minor = value
            if value:
                specs.extend([("INVENTORY", value, dims), ("COGS", -value, dims)])
        elif doc.kind in {"TRANSFER", "TRANSFER_RECEIPT"}:
            if doc.kind == "TRANSFER":
                source, destination = selected
                line.snapshot["transit_bucket_id"] = str(destination.id)
            else:
                origin = _origin(line, {"TRANSFER"})
                match(ctx, origin, line, "TRANSFER_RECEIPT", quantity)
                destination, source = selected
            line.stock_value_minor = book.transfer(line, source, destination, quantity)
        elif doc.kind in {"ADJUSTMENT", "COUNT"}:
            bucket = selected[0]
            delta = quantity
            if doc.kind == "COUNT":
                freeze = CountFreeze.objects.filter(
                    document=doc, bucket=bucket, active=True
                ).first()
                if freeze is None:
                    raise DomainError("count_not_frozen", "Submit/freeze the count before posting.")
                if book.balances[bucket.id].quantity != freeze.baseline_quantity:
                    raise DomainError("count_baseline_changed", "Frozen count baseline changed.")
                delta -= freeze.baseline_quantity
            if not doc.reason.strip():
                raise DomainError(
                    "reason_required", "Stock corrections require an explanation.", 422
                )
            if delta < 0:
                value, released = book.take(line, bucket, -delta, expense_code="DAMAGE")
                specs.extend([("DAMAGE", value, dims), ("INVENTORY", -value, dims)])
                line.stock_value_minor = -value
            elif delta > 0:
                state = book.states[line.product_id]
                value = (
                    rounded(Decimal(state.value_minor) * delta / state.quantity)
                    if state.quantity
                    else minor(
                        delta * line.unit_price / line.unit_factor, ctx.organization.currency_places
                    )
                )
                book.receive(line, bucket, delta, value)
                specs.extend([("INVENTORY", value, dims), ("DAMAGE", -value, dims)])
                line.stock_value_minor = value
        elif doc.kind == "SUPPLIER_RETURN":
            origin = _origin(line, {"RECEIPT"})
            if selected[0].lot_id != origin.bucket.lot_id:
                raise DomainError("return_lot", "Supplier return must use the receipt's lot.", 422)
            unbilled_qty, unbilled_cost = _unbilled_receipt(origin)
            unbilled = min(quantity, max(unbilled_qty, Decimal(0)))
            removed_grni = (
                unbilled_cost
                if unbilled == unbilled_qty
                else rounded(Decimal(origin.stock_value_minor) * unbilled / origin.base_quantity)
            )
            match(ctx, origin, line, "SUPPLIER_RETURN", quantity)
            value, released = book.take(line, selected[0], quantity, expense_code="PPV")
            line.stock_value_minor = value
            unbilled_carrying = rounded(Decimal(value) * unbilled / quantity)
            clearing = value - unbilled_carrying
            line.snapshot.update(
                {
                    "unbilled_quantity": str(unbilled),
                    "unbilled_cost_minor": removed_grni,
                    "billed_quantity": str(quantity - unbilled),
                    "clearing_minor": clearing,
                }
            )
            specs.extend(
                [
                    ("GRNI", removed_grni, dims),
                    ("SUPPLIER_RETURN_CLEARING", clearing, dims),
                    ("PPV", unbilled_carrying - removed_grni, dims),
                    ("INVENTORY", -value, dims),
                ]
            )
        elif doc.kind == "VARIANCE":
            origin = _origin(line, {"RECEIPT"})
            delta = minor(line.unit_price, ctx.organization.currency_places)
            capitalized, expensed = _variance(ctx, doc, line, book, delta, quantity)
            # Reclassify an already expensed acquisition cost, never invent AP a second time.
            specs.extend([("INVENTORY", capitalized, dims), ("PPV", -capitalized, dims)])
            line.stock_value_minor = capitalized
        elif doc.kind == "IMPAIRMENT":
            state = book.states[line.product_id]
            delta = minor(line.unit_price, ctx.organization.currency_places)
            policy = CostingPolicy.objects.filter(organization=ctx.organization).first()
            if delta < 0 and (not policy or not policy.allow_impairment_reversal):
                raise DomainError(
                    "impairment_reversal_disabled",
                    "The approved policy does not permit impairment reversal.",
                )
            if (
                not doc.reason.strip()
                or not 0 <= state.impairment_minor + delta <= state.value_minor
            ):
                raise DomainError(
                    "invalid_impairment",
                    "Explain the adjustment and keep impairment within gross value.",
                    422,
                )
            state.impairment_minor += delta
            state.sequence += 1
            state.last_business_date = doc.business_date
            InventoryValueAdjustment.objects.create(
                organization=ctx.organization,
                document=doc,
                product=line.product,
                business_date=doc.business_date,
                impairment_delta_minor=delta,
                operands={"reason": doc.reason},
            )
            specs.extend([("DAMAGE", delta, dims), ("IMPAIRMENT", -delta, dims)])
    return specs


@transaction.atomic
def post_document(ctx, document_id):
    ctx.require("documents.post")
    doc = get_document(ctx, document_id)
    authorize_kind(ctx, doc.kind)
    if doc.status != "APPROVED" or doc.posted_at:
        raise DomainError("invalid_state", "Only an approved, unposted document can be posted.")
    opening_kinds = {"OPENING", "OPENING_AR", "OPENING_AP", "OPENING_GL"}
    cutover_gate(ctx, opening=doc.kind in opening_kinds)
    if doc.business_date > timezone.localdate(timezone=ZoneInfo(ctx.organization.timezone)):
        raise DomainError(
            "future_posting",
            "Financial/physical documents cannot be posted before their business date.",
            422,
        )
    if doc.occurred_on and doc.occurred_on > doc.business_date:
        raise DomainError(
            "future_occurrence",
            "The recorded occurrence cannot follow the financial posting date.",
            422,
        )
    if doc.tax_date and doc.tax_date > doc.business_date:
        raise DomainError(
            "future_tax_date", "Tax date cannot follow the financial posting date.", 422
        )
    if (
        ctx.organization.jurisdiction == "NG"
        and doc.kind in INVOICES
        and (
            (doc.tax_date or doc.business_date)
            > min(doc.occurred_on or doc.business_date, doc.business_date)
        )
    ):
        raise DomainError(
            "nigeria_tax_point",
            "VAT tax date cannot follow the recorded invoice/supply tax point.",
            422,
        )
    if doc.kind in {"PERIOD_CLOSE", "PERIOD_REOPEN", "YEAR_END", "CLOSE_REVERSAL", "TAX_CLOSE"}:
        from apps.accounting.closing import post_close

        return post_close(ctx, doc)
    if doc.kind not in opening_kinds | {"PURCHASE_ORDER", "SALES_ORDER"}:
        cutover = (
            Document.objects.filter(
                organization=ctx.organization,
                kind__in=opening_kinds,
                status="POSTED",
            )
            .values_list("business_date", flat=True)
            .first()
        )
        if cutover and doc.business_date < cutover:
            raise DomainError(
                "before_cutover",
                "Live postings cannot precede the opening-balance cutover date.",
                422,
            )
    period, tax_period = posting_gates(
        ctx, doc.business_date, tax=doc.kind in INVOICES | CREDITS, tax_date=doc.tax_date
    )
    doc = _source_locks(ctx, doc)
    if (
        doc.status != "APPROVED"
        or not Approval.objects.filter(
            document=doc, document_version=doc.version, actor=doc.approved_by
        ).exists()
    ):
        raise DomainError("approval_invalid", "Approval is missing or has been invalidated.")
    approval = Approval.objects.get(
        document=doc, document_version=doc.version, actor=doc.approved_by
    )
    if approval.policy_snapshot.get("version") != approval_policy(ctx).version:
        raise DomainError(
            "approval_policy_changed",
            "Resubmit and approve this document under the current policy.",
        )
    # Party credit row precedes valuation/bucket/reservation/settlement locks.
    if doc.party_id and (
        doc.kind
        in {"PAYMENT", "PAYMENT_ALLOCATION", "PAYMENT_REVERSAL", "CREDIT_NOTE", "SUPPLIER_CREDIT"}
        or doc.kind == "SALES_INVOICE"
        and doc.party.credit_limit_minor
    ):
        Party.objects.select_for_update().get(pk=doc.party_id, organization=ctx.organization)
    lines = list(
        doc.lines.select_related(
            "product",
            "product__base_unit",
            "unit",
            "tax_code",
            "account",
            "origin_line",
            "origin_line__document",
            "bucket",
            "bucket__lot",
            "bucket__location",
            "related_return",
            "related_return__document",
        ).order_by("id")
    )
    states = lock_valuations(
        ctx,
        {
            line.product_id
            for line in lines
            if line.product_id and line.product.item_type == "STOCKED"
        },
        doc.business_date,
    )
    if doc.kind == "OPENING":
        from apps.accounting.services import assert_opening_window

        assert_opening_window(ctx, doc)
    selected, all_buckets = _buckets(ctx, doc, lines, states)
    book = StockBook(ctx, doc, states, all_buckets)
    if doc.kind in INVOICES:
        specs = _invoice(ctx, doc, lines, book, selected, tax_period)
    elif doc.kind in CREDITS:
        specs = _credit(ctx, doc, lines, tax_period)
    elif doc.kind in {"PURCHASE_ORDER", "SALES_ORDER"}:
        if not doc.party_id:
            raise DomainError("party_required", "Orders require a trading party.", 422)
        specs = []
    elif doc.kind in {
        "PAYMENT",
        "PAYMENT_ALLOCATION",
        "PAYMENT_REVERSAL",
        "MANUAL_JOURNAL",
        "OPENING_AR",
        "OPENING_AP",
        "OPENING_GL",
    }:
        from apps.accounting.services import post_financial

        specs = post_financial(ctx, doc, period)
    else:
        specs = _inventory(ctx, doc, lines, book, selected)
    specs.extend(book.extra_specs)
    # All calculations and domain locks precede the short legal numbering section.
    if doc.kind in INVOICES | CREDITS:
        sequence = (
            DocumentSequence.objects.select_for_update()
            .filter(organization=ctx.organization, kind=doc.kind, year=doc.business_date.year)
            .first()
        )
        if sequence is None:
            raise DomainError("missing_sequence", "Initialize legal numbering for this year.", 422)
        doc.number = f"{doc.kind}-{sequence.year}-{sequence.next_value:08}"
        sequence.next_value += 1
        sequence.save(update_fields=["next_value"])
    doc.snapshot.update(
        {
            "organization": {
                "name": ctx.organization.name,
                "currency": doc.currency,
                "jurisdiction": ctx.organization.jurisdiction,
                "tax_registration": ctx.organization.tax_registration,
                "address": ctx.organization.address,
            },
            "party": {
                "name": doc.party.name,
                "address": doc.party.address,
                "tax_registration": doc.party.tax_registration,
            }
            if doc.party_id
            else None,
            "recognition_policy": "coordinated-delivery-and-invoice-v1",
        }
    )
    for line in lines:
        line.save()
    book.flush()
    journal = entry(ctx, doc, period, specs)
    doc.status = "POSTED"
    doc.posted_at = timezone.now()
    doc.posted_by = ctx.user
    doc.version += 1
    doc.save()
    if doc.kind == "COUNT":
        CountFreeze.objects.filter(document=doc, active=True).update(active=False)
    record(
        ctx,
        "document.posted",
        doc,
        reason=doc.reason,
        data={
            "kind": doc.kind,
            "number": doc.number,
            "journal_id": str(journal.id) if journal else None,
            "approval_self_approved": Approval.objects.filter(
                document=doc, self_approved=True
            ).exists(),
        },
    )
    OutboxEvent.objects.create(
        organization=ctx.organization,
        kind="document.posted",
        key=str(doc.id),
        data={"document_id": str(doc.id)},
        available_at=timezone.now(),
    )
    return serialize(doc)
