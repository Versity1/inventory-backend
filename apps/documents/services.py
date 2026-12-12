from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from apps.accounting.models import Account
from apps.audit.services import record
from apps.catalog.models import Product, Unit, UnitConversion
from apps.common.errors import DomainError
from apps.common.money import decimal_value
from apps.documents.models import Approval, Document, DocumentLine, LineMatch
from apps.organizations.access import scoped
from apps.organizations.models import ApprovalPolicy, Party
from apps.taxation.models import TaxCode

FINANCIAL = {
    "RECEIPT",
    "SUPPLIER_INVOICE",
    "SALES_INVOICE",
    "CREDIT_NOTE",
    "SUPPLIER_CREDIT",
    "SUPPLIER_RETURN",
    "RETURN_ACCEPTANCE",
    "ADJUSTMENT",
    "COUNT",
    "OPENING",
    "VARIANCE",
    "IMPAIRMENT",
    "PAYMENT",
    "PAYMENT_ALLOCATION",
    "PAYMENT_REVERSAL",
    "MANUAL_JOURNAL",
    "YEAR_END",
    "CLOSE_REVERSAL",
}
PREPARABLE = {
    "PURCHASE_ORDER",
    "RECEIPT",
    "SUPPLIER_INVOICE",
    "SALES_ORDER",
    "SALES_INVOICE",
    "CUSTOMER_RETURN",
    "RETURN_ACCEPTANCE",
    "SUPPLIER_RETURN",
    "CREDIT_NOTE",
    "SUPPLIER_CREDIT",
    "TRANSFER",
    "TRANSFER_RECEIPT",
    "COUNT",
    "ADJUSTMENT",
    "OPENING",
    "VARIANCE",
    "IMPAIRMENT",
}


def authorize_kind(ctx, kind, action="write"):
    perms = set(ctx.membership.role.permissions)
    if "*" in perms:
        return
    if kind in {"RECEIPT", "CUSTOMER_RETURN", "RETURN_ACCEPTANCE", "SUPPLIER_RETURN"}:
        needed = {"inventory.write", "purchasing.write", "sales.write", "accounting.write"}
    elif kind in {"PURCHASE_ORDER", "SUPPLIER_INVOICE", "SUPPLIER_CREDIT"}:
        needed = {"purchasing.write", "accounting.write"}
    elif kind in {
        "SALES_ORDER",
        "SALES_INVOICE",
        "CUSTOMER_RETURN",
        "RETURN_ACCEPTANCE",
        "CREDIT_NOTE",
    }:
        needed = {"sales.write", "accounting.write"}
    elif kind in {"TRANSFER", "TRANSFER_RECEIPT", "COUNT", "ADJUSTMENT"}:
        needed = {"inventory.write", "accounting.write"}
    else:
        needed = {"accounting.write"}
    if not perms.intersection(needed):
        raise DomainError("forbidden", "Your role cannot manage this document type.", 403)


def visible_documents(ctx):
    from django.db.models import Q

    from apps.organizations.models import WarehouseAccess

    queryset = Document.objects.filter(organization=ctx.organization)
    permissions = ctx.membership.role.permissions
    if "*" not in permissions and "warehouse.all" not in permissions:
        warehouses = WarehouseAccess.objects.filter(membership=ctx.membership).values(
            "warehouse_id"
        )
        queryset = queryset.filter(
            Q(warehouse__isnull=True) | Q(warehouse_id__in=warehouses)
        ).filter(Q(destination__isnull=True) | Q(destination_id__in=warehouses))
    return queryset


def get_document(ctx, document_id, *, lock=False):
    queryset = visible_documents(ctx)
    if lock:
        queryset = queryset.select_for_update()
    doc = queryset.filter(pk=document_id).first()
    if doc is None:
        raise DomainError("not_found", "Document not found.", 404)
    return doc


def check_version(document, expected):
    if expected is None:
        raise DomainError(
            "version_required", 'Send If-Match with the quoted document version, e.g. "1".', 428
        )
    if document.version != expected:
        raise DomainError("stale_version", "The document changed; fetch it again.", 412)


def approval_policy(ctx, action="document"):
    policy = ApprovalPolicy.objects.filter(organization=ctx.organization, action=action).first()
    if policy is None:
        raise DomainError("approval_policy_required", "Configure an approval policy.", 422)
    return policy


def validate_approver(ctx, creator_id, policy, reason):
    self_approved = creator_id == ctx.user.id
    if not reason.strip():
        raise DomainError("reason_required", "An approval reason is required.", 422)
    if self_approved and (policy.mandatory_independent or not policy.allow_self_approval):
        raise DomainError(
            "independent_approval_required",
            "Another authorized user must approve this document.",
            403,
        )
    return self_approved


def _lines(ctx, doc, inputs):
    if not inputs or len(inputs) > 200:
        raise DomainError("invalid_lines", "Supply between 1 and 200 lines.", 422)
    for field in ["origin_line_id", "related_return_id"]:
        values = [getattr(data, field) for data in inputs if getattr(data, field)]
        if len(values) != len(set(values)):
            raise DomainError(
                "duplicate_source_line",
                "Use each matched source/return line once per document; split quantities across separate documents.",
                422,
            )
    for position, data in enumerate(inputs, 1):
        if (
            doc.kind
            in {
                "RECEIPT",
                "OPENING",
                "SALES_INVOICE",
                "SUPPLIER_INVOICE",
                "PURCHASE_ORDER",
                "SALES_ORDER",
            }
            and "unit_price" not in data.model_fields_set
        ):
            raise DomainError(
                "price_required",
                "Record an explicit unit price, including an intentional zero price.",
                422,
            )
        product = scoped(Product, ctx, data.product_id, active=True) if data.product_id else None
        unit = (
            scoped(Unit, ctx, data.unit_id)
            if data.unit_id
            else (product.base_unit if product else None)
        )
        factor = Decimal(1)
        if product and unit.id != product.base_unit_id:
            conversion = UnitConversion.objects.filter(product=product, unit=unit).first()
            if conversion is None or unit.dimension != product.base_unit.dimension:
                raise DomainError(
                    "invalid_conversion", "Configure a compatible product unit conversion.", 422
                )
            factor = conversion.factor
        quantity = decimal_value(
            data.quantity,
            allow_negative=doc.kind == "ADJUSTMENT",
            allow_zero=doc.kind in {"COUNT", "IMPAIRMENT", "VARIANCE"},
        )
        base_quantity = quantity * factor
        if base_quantity.copy_abs() >= Decimal("100000000000000"):
            raise DomainError(
                "quantity_overflow", "Converted quantity exceeds the supported range.", 422
            )
        if base_quantity.as_tuple().exponent < -6 and base_quantity != base_quantity.quantize(
            Decimal("0.000001")
        ):
            raise DomainError(
                "invalid_precision", "Converted quantity exceeds six decimal places.", 422
            )
        if product and base_quantity != base_quantity.quantize(
            Decimal(1).scaleb(-product.base_unit.precision)
        ):
            raise DomainError(
                "invalid_precision", "Quantity violates the product base-unit precision.", 422
            )
        unit_price = decimal_value(
            data.unit_price, allow_negative=doc.kind in {"VARIANCE", "IMPAIRMENT"}
        )
        tax_code = scoped(TaxCode, ctx, data.tax_code_id) if data.tax_code_id else None
        account = scoped(Account, ctx, data.account_id, active=True) if data.account_id else None
        if product is None and not data.description.strip():
            raise DomainError(
                "description_required", "Non-catalog invoice lines need a description.", 422
            )
        origin = scoped(DocumentLine, ctx, data.origin_line_id) if data.origin_line_id else None
        related_return = (
            scoped(DocumentLine, ctx, data.related_return_id) if data.related_return_id else None
        )
        if origin:
            get_document(ctx, origin.document_id)
        if related_return:
            get_document(ctx, related_return.document_id)
        if related_return and (
            related_return.document.status != "POSTED"
            or related_return.document.kind != "SUPPLIER_RETURN"
            or related_return.product_id != (product.id if product else None)
            or related_return.document.party_id != doc.party_id
        ):
            raise DomainError(
                "invalid_return", "Link a posted supplier return for the same party and item.", 422
            )
        if origin and (
            origin.document.status != "POSTED"
            or origin.product_id != (product.id if product else None)
        ):
            raise DomainError(
                "invalid_origin", "Origin must be a posted line for the same item.", 422
            )
        if origin and doc.party_id and origin.document.party_id != doc.party_id:
            raise DomainError("invalid_origin", "Origin belongs to another trading party.", 422)
        bucket = None
        if data.bucket_id:
            from apps.inventory.models import StockBucket

            bucket = scoped(StockBucket, ctx, data.bucket_id)
            ctx.warehouse(bucket.location.warehouse_id)
            if not product or bucket.product_id != product.id:
                raise DomainError(
                    "invalid_bucket", "The stock bucket belongs to another product.", 422
                )
        if product and product.item_type != "STOCKED" and bucket:
            raise DomainError(
                "non_stock_bucket", "Non-stock/service lines cannot use stock buckets.", 422
            )
        DocumentLine.objects.create(
            organization=ctx.organization,
            document=doc,
            position=position,
            product=product,
            description=data.description or (product.name if product else ""),
            unit=unit,
            quantity=quantity,
            base_quantity=base_quantity,
            unit_factor=factor,
            unit_price=unit_price,
            tax_code=tax_code,
            account=account,
            origin_line=origin,
            related_return=related_return,
            bucket=bucket,
            lot_code=data.lot_code,
            expiry_date=data.expiry_date,
            disposition=data.disposition,
            snapshot={
                "sku": product.sku if product else "",
                "item_type": product.item_type if product else "SERVICE",
                "unit": unit.code if unit else "",
                "unit_factor": str(factor),
                "description": data.description or (product.name if product else ""),
            },
        )


def create_document(ctx, kind, data):
    ctx.require("documents.write")
    authorize_kind(ctx, kind)
    if kind not in PREPARABLE:
        raise DomainError("invalid_kind", "Use the dedicated endpoint for this document type.", 422)
    ctx.warehouse(data.warehouse_id)
    ctx.warehouse(data.destination_id)
    party = scoped(Party, ctx, data.party_id, active=True) if data.party_id else None
    source = get_document(ctx, data.source_id) if data.source_id else None
    if source and source.status != "POSTED":
        raise DomainError("invalid_source", "Source document must be posted.", 422)
    doc = Document.objects.create(
        organization=ctx.organization,
        kind=kind,
        business_date=data.business_date,
        occurred_on=data.occurred_on or data.business_date,
        tax_date=data.tax_date or min(data.occurred_on or data.business_date, data.business_date),
        due_date=data.due_date
        or (data.business_date + timedelta(days=party.payment_terms_days) if party else None),
        party=party,
        warehouse_id=data.warehouse_id,
        destination_id=data.destination_id,
        source=source,
        creator=ctx.user,
        currency=ctx.organization.currency,
        currency_places=ctx.organization.currency_places,
        price_includes_tax=data.price_includes_tax,
        discount_minor=data.discount_minor,
        reference=data.reference,
        reason=data.reason,
    )
    _lines(ctx, doc, data.lines)
    if kind in {"CREDIT_NOTE", "SUPPLIER_CREDIT"}:
        original_ids = set(
            doc.lines.exclude(origin_line=None).values_list("origin_line__document_id", flat=True)
        )
        if len(original_ids) != 1:
            raise DomainError(
                "one_invoice_per_credit",
                "Each credit note must reference exactly one original invoice.",
                422,
            )
        original = get_document(ctx, original_ids.pop())
        if doc.source_id and doc.source_id != original.id:
            raise DomainError(
                "invalid_source", "Credit-note source must be the original invoice.", 422
            )
        doc.source = original
        doc.price_includes_tax = original.price_includes_tax
        doc.save(update_fields=["source", "price_includes_tax"])
    record(ctx, "document.created", doc, data={"kind": kind, "version": doc.version})
    return doc


@transaction.atomic
def replace_document(ctx, document_id, expected, data):
    ctx.require("documents.write")
    doc = get_document(ctx, document_id, lock=True)
    authorize_kind(ctx, doc.kind)
    if doc.kind not in PREPARABLE:
        raise DomainError(
            "dedicated_draft", "Cancel and recreate this dedicated financial draft.", 422
        )
    check_version(doc, expected)
    if doc.status not in {"DRAFT", "SUBMITTED", "APPROVED"} or doc.posted_at:
        raise DomainError("immutable_document", "Posted/cancelled documents cannot be edited.")
    if doc.kind == "COUNT" and doc.status != "DRAFT":
        raise DomainError("frozen_count", "Cancel the active count before preparing another one.")
    ctx.warehouse(data.warehouse_id)
    ctx.warehouse(data.destination_id)
    if data.party_id:
        scoped(Party, ctx, data.party_id, active=True)
    if data.source_id:
        source = get_document(ctx, data.source_id)
        if source.status != "POSTED":
            raise DomainError("invalid_source", "Source document must be posted.", 422)
    before = serialize(doc)
    doc.lines.all().delete()
    for name in [
        "business_date",
        "occurred_on",
        "tax_date",
        "due_date",
        "party_id",
        "warehouse_id",
        "destination_id",
        "source_id",
        "price_includes_tax",
        "discount_minor",
        "reference",
        "reason",
    ]:
        setattr(doc, name, getattr(data, name))
    doc.occurred_on = doc.occurred_on or doc.business_date
    doc.tax_date = doc.tax_date or min(doc.occurred_on, doc.business_date)
    doc.status = "DRAFT"
    doc.approved_by = None
    doc.version += 1
    doc.save()
    _lines(ctx, doc, data.lines)
    record(
        ctx,
        "document.revised",
        doc,
        data={
            "version": doc.version,
            "before": before,
            "after": serialize(doc),
        },
    )
    return doc


@transaction.atomic
def transition(ctx, document_id, expected, action, reason):
    ctx.require("documents.approve" if action == "approve" else "documents.write")
    doc = get_document(ctx, document_id, lock=True)
    authorize_kind(ctx, doc.kind)
    check_version(doc, expected)
    if action == "submit" and doc.status in {"DRAFT", "APPROVED"}:
        if doc.kind == "COUNT" and doc.status == "DRAFT":
            from apps.inventory.services import freeze_count

            freeze_count(ctx, doc)
        doc.status = "SUBMITTED"
        doc.approved_by = None
    elif action == "approve" and doc.status == "SUBMITTED":
        policy = approval_policy(ctx)
        self_approved = validate_approver(ctx, doc.creator_id, policy, reason)
        # The approval records the version that will be posted, after this transition.
        Approval.objects.create(
            organization=ctx.organization,
            document=doc,
            document_version=doc.version + 1,
            actor=ctx.user,
            self_approved=self_approved,
            reason=reason,
            policy_snapshot={
                "id": str(policy.id),
                "version": policy.version,
                "allow_self_approval": policy.allow_self_approval,
                "mandatory_independent": policy.mandatory_independent,
            },
        )
        doc.approved_by = ctx.user
        doc.status = "APPROVED"
    elif action == "cancel" and doc.status in {"DRAFT", "SUBMITTED", "APPROVED"}:
        if not reason.strip():
            raise DomainError("reason_required", "A cancellation reason is required.", 422)
        from apps.inventory.models import CountFreeze

        if doc.kind == "COUNT":
            freezes = list(
                CountFreeze.objects.filter(document=doc, active=True)
                .order_by("bucket_id")
                .select_for_update()
            )
            CountFreeze.objects.filter(pk__in=[freeze.pk for freeze in freezes]).update(
                active=False
            )
        doc.status = "CANCELLED"
    else:
        raise DomainError("invalid_state", "This transition is not available in the current state.")
    doc.version += 1
    doc.save()
    record(ctx, f"document.{action}", doc, reason=reason, data={"version": doc.version})
    return doc


def remaining_quantity(origin, kind):
    used = LineMatch.objects.filter(source_line=origin, kind=kind).aggregate(total=Sum("quantity"))[
        "total"
    ] or Decimal(0)
    return origin.base_quantity - used


def match(ctx, origin, target, kind, quantity):
    if quantity <= 0 or quantity > remaining_quantity(origin, kind):
        raise DomainError(
            "quantity_exceeded", "Quantity exceeds the source line's remaining quantity."
        )
    LineMatch.objects.create(
        organization=ctx.organization,
        source_line=origin,
        target_line=target,
        kind=kind,
        quantity=quantity,
    )


def serialize(doc):
    return {
        "id": str(doc.id),
        "kind": doc.kind,
        "status": doc.status,
        "version": doc.version,
        "creator_id": str(doc.creator_id),
        "approved_by_id": str(doc.approved_by_id) if doc.approved_by_id else None,
        "posted_by_id": str(doc.posted_by_id) if doc.posted_by_id else None,
        "draft_reference": str(doc.id),
        "number": doc.number,
        "business_date": doc.business_date.isoformat(),
        "due_date": doc.due_date.isoformat() if doc.due_date else None,
        "occurred_on": doc.occurred_on.isoformat()
        if doc.occurred_on
        else doc.business_date.isoformat(),
        "tax_date": doc.tax_date.isoformat() if doc.tax_date else doc.business_date.isoformat(),
        "party_id": str(doc.party_id) if doc.party_id else None,
        "warehouse_id": str(doc.warehouse_id) if doc.warehouse_id else None,
        "destination_id": str(doc.destination_id) if doc.destination_id else None,
        "source_id": str(doc.source_id) if doc.source_id else None,
        "reference": doc.reference,
        "reason": doc.reason,
        "currency": doc.currency,
        "currency_places": doc.currency_places,
        "price_includes_tax": doc.price_includes_tax,
        "discount_minor": doc.discount_minor,
        "net_minor": doc.net_minor,
        "tax_minor": doc.tax_minor,
        "gross_minor": doc.gross_minor,
        "posted_at": doc.posted_at.isoformat() if doc.posted_at else None,
        "snapshot": doc.snapshot,
        "lines": [
            {
                "id": str(line.id),
                "position": line.position,
                "product_id": str(line.product_id) if line.product_id else None,
                "description": line.description,
                "quantity": str(line.quantity),
                "base_quantity": str(line.base_quantity),
                "unit_price": str(line.unit_price),
                "unit_id": str(line.unit_id) if line.unit_id else None,
                "unit_factor": str(line.unit_factor),
                "account_id": str(line.account_id) if line.account_id else None,
                "bucket_id": str(line.bucket_id) if line.bucket_id else None,
                "origin_line_id": str(line.origin_line_id) if line.origin_line_id else None,
                "related_return_id": str(line.related_return_id)
                if line.related_return_id
                else None,
                "lot_code": line.lot_code,
                "expiry_date": line.expiry_date.isoformat() if line.expiry_date else None,
                "disposition": line.disposition,
                "tax_code_id": str(line.tax_code_id) if line.tax_code_id else None,
                "net_minor": line.net_minor,
                "tax_minor": line.tax_minor,
                "gross_minor": line.gross_minor,
                "discount_minor": line.discount_minor,
                "stock_value_minor": line.stock_value_minor,
                "original_cost_minor": line.original_cost_minor,
                "snapshot": line.snapshot,
            }
            for line in sorted(doc.lines.all(), key=lambda row: row.position)
        ],
    }
