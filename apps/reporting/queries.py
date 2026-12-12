from collections import defaultdict
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import Sum
from django.utils import timezone

from apps.accounting.models import (
    Account,
    AllocationReversal,
    BankReconciliation,
    BankStatementLine,
    FiscalYear,
    JournalLine,
    PaymentAllocation,
)
from apps.common.errors import DomainError
from apps.documents.models import Document, DocumentLine
from apps.inventory.models import (
    InventoryValueAdjustment,
    StockBalance,
    StockMovementLine,
)
from apps.taxation.models import TaxTransaction

CALCULATION_VERSION = "versity-v1"


def authorize_report(ctx, kind, *, evidence=False):
    ctx.require("reports.read")
    if evidence or kind in {"audit", "self-approvals"}:
        ctx.require("audit.read")
    if evidence or kind in {
        "trial-balance",
        "balance-sheet",
        "profit-and-loss",
        "receivables-aging",
        "payables-aging",
        "tax-register",
        "reconciliation",
        "general-ledger",
        "bank-reconciliation",
    }:
        ctx.require("accounting.read")
        ctx.require("warehouse.all")
    if kind == "inventory-valuation":
        ctx.require("inventory.read")
        ctx.require("warehouse.all")


def envelope(ctx, cutoff, rows, **extra):
    return {
        "organization_id": str(ctx.organization.id),
        "currency": ctx.organization.currency,
        "currency_places": ctx.organization.currency_places,
        "timezone": ctx.organization.timezone,
        "as_of": cutoff.isoformat(),
        "date_basis": "business_date",
        "posted_only": True,
        "generated_at": timezone.now().isoformat(),
        "calculation_version": CALCULATION_VERSION,
        "rows": rows,
        **extra,
    }


def trial_balance(ctx, cutoff):
    totals = (
        JournalLine.objects.filter(organization=ctx.organization, entry__business_date__lte=cutoff)
        .values("account_id")
        .annotate(debit=Sum("debit_minor"), credit=Sum("credit_minor"))
    )
    indexed = {row["account_id"]: row for row in totals}
    rows = []
    for account in Account.objects.filter(organization=ctx.organization).order_by("code"):
        total = indexed.get(account.id, {})
        debit, credit = total.get("debit", 0), total.get("credit", 0)
        if debit or credit:
            balance = debit - credit
            rows.append(
                {
                    "account_id": str(account.id),
                    "code": account.code,
                    "name": account.name,
                    "kind": account.kind,
                    "debit_minor": debit,
                    "credit_minor": credit,
                    "balance_minor": balance,
                }
            )
    return envelope(
        ctx,
        cutoff,
        rows,
        total_debit_minor=sum(row["debit_minor"] for row in rows),
        total_credit_minor=sum(row["credit_minor"] for row in rows),
        balanced=sum(row["balance_minor"] for row in rows) == 0,
    )


def inventory_valuation(ctx, cutoff):
    # Integer money sums are exact even on SQLite; quantity verification is authoritative on PG.
    moves = (
        StockMovementLine.objects.filter(
            organization=ctx.organization,
            movement__business_date__lte=cutoff,
            bucket__status__in=["SELLABLE", "QUARANTINE", "TRANSIT"],
        )
        .values("bucket__product_id", "bucket__product__sku", "bucket__product__name")
        .annotate(quantity=Sum("quantity_delta"), value=Sum("value_delta_minor"))
    )
    changes = defaultdict(lambda: [0, 0])
    for row in (
        InventoryValueAdjustment.objects.filter(
            organization=ctx.organization, business_date__lte=cutoff
        )
        .values("product_id")
        .annotate(value=Sum("value_delta_minor"), impairment=Sum("impairment_delta_minor"))
    ):
        changes[row["product_id"]] = [row["value"] or 0, row["impairment"] or 0]
    indexed = {}
    for row in moves:
        product_id = row["bucket__product_id"]
        value_change, impairment = changes.pop(product_id, [0, 0])
        gross = (row["value"] or 0) + value_change
        indexed[product_id] = {
            "product_id": str(product_id),
            "sku": row["bucket__product__sku"],
            "name": row["bucket__product__name"],
            "quantity": str(row["quantity"] or Decimal(0)),
            "gross_minor": gross,
            "impairment_minor": impairment,
            "net_minor": gross - impairment,
        }
    if changes:
        from apps.catalog.models import Product

        for product in Product.objects.filter(pk__in=changes):
            gross, impairment = changes[product.id]
            indexed[product.id] = {
                "product_id": str(product.id),
                "sku": product.sku,
                "name": product.name,
                "quantity": "0",
                "gross_minor": gross,
                "impairment_minor": impairment,
                "net_minor": gross - impairment,
            }
    rows = sorted(indexed.values(), key=lambda row: row["sku"])
    return envelope(
        ctx,
        cutoff,
        rows,
        gross_minor=sum(row["gross_minor"] for row in rows),
        impairment_minor=sum(row["impairment_minor"] for row in rows),
        net_minor=sum(row["net_minor"] for row in rows),
    )


def income_statement(ctx, starts_on, ends_on):
    totals = (
        JournalLine.objects.filter(
            organization=ctx.organization,
            entry__business_date__gte=starts_on,
            entry__business_date__lte=ends_on,
            entry__closing=False,
            account__kind__in=["REVENUE", "EXPENSE"],
        )
        .values("account__code", "account__name", "account__kind")
        .annotate(debit=Sum("debit_minor"), credit=Sum("credit_minor"))
        .order_by("account__code")
    )
    rows = [
        {
            "code": row["account__code"],
            "name": row["account__name"],
            "kind": row["account__kind"],
            "amount_minor": (row["credit"] - row["debit"])
            if row["account__kind"] == "REVENUE"
            else (row["debit"] - row["credit"]),
        }
        for row in totals
    ]
    revenue = sum(row["amount_minor"] for row in rows if row["kind"] == "REVENUE")
    expenses = sum(row["amount_minor"] for row in rows if row["kind"] == "EXPENSE")
    return envelope(
        ctx,
        ends_on,
        rows,
        starts_on=starts_on.isoformat(),
        revenue_minor=revenue,
        expenses_minor=expenses,
        profit_minor=revenue - expenses,
    )


def balance_sheet(ctx, cutoff):
    trial = trial_balance(ctx, cutoff)
    rows = [row for row in trial["rows"] if row["kind"] not in {"REVENUE", "EXPENSE"}]
    unclosed = -sum(
        row["balance_minor"] for row in trial["rows"] if row["kind"] in {"REVENUE", "EXPENSE"}
    )
    year = FiscalYear.objects.filter(
        organization=ctx.organization, starts_on__lte=cutoff, ends_on__gte=cutoff
    ).first()
    starts_on = year.starts_on if year else date(cutoff.year, 1, 1)
    current_totals = JournalLine.objects.filter(
        organization=ctx.organization,
        entry__business_date__gte=starts_on,
        entry__business_date__lte=cutoff,
        account__kind__in=["REVENUE", "EXPENSE"],
    ).aggregate(debit=Sum("debit_minor"), credit=Sum("credit_minor"))
    current = (current_totals["credit"] or 0) - (current_totals["debit"] or 0)
    rows.append(
        {
            "code": "CURRENT_UNCLOSED_EARNINGS",
            "name": "Current-year unclosed earnings",
            "kind": "EQUITY",
            "balance_minor": -current,
        }
    )
    if unclosed != current:
        rows.append(
            {
                "code": "PRIOR_UNCLOSED_EARNINGS",
                "name": "Prior-year unclosed earnings",
                "kind": "EQUITY",
                "balance_minor": -(unclosed - current),
            }
        )
    assets = sum(row["balance_minor"] for row in rows if row["kind"] == "ASSET")
    liabilities = -sum(row["balance_minor"] for row in rows if row["kind"] == "LIABILITY")
    equity = -sum(row["balance_minor"] for row in rows if row["kind"] == "EQUITY")
    return envelope(
        ctx,
        cutoff,
        rows,
        assets_minor=assets,
        liabilities_minor=liabilities,
        equity_minor=equity,
        unclosed_earnings_minor=unclosed,
        balanced=assets == liabilities + equity,
    )


def aging(ctx, cutoff, *, payable=False):
    kinds = ["SUPPLIER_INVOICE", "OPENING_AP"] if payable else ["SALES_INVOICE", "OPENING_AR"]
    rows = []
    allocated_totals = {
        row["invoice_id"]: row["total"]
        for row in PaymentAllocation.objects.filter(
            organization=ctx.organization, source__business_date__lte=cutoff
        )
        .values("invoice_id")
        .annotate(total=Sum("amount_minor"))
    }
    reversed_totals = {
        row["allocation__invoice_id"]: row["total"]
        for row in AllocationReversal.objects.filter(
            organization=ctx.organization, source__business_date__lte=cutoff
        )
        .values("allocation__invoice_id")
        .annotate(total=Sum("amount_minor"))
    }
    credit_totals = defaultdict(int)
    for line in DocumentLine.objects.filter(
        organization=ctx.organization,
        document__status="POSTED",
        document__business_date__lte=cutoff,
        document__kind="SUPPLIER_CREDIT" if payable else "CREDIT_NOTE",
    ).values("origin_line__document_id", "snapshot"):
        credit_totals[line["origin_line__document_id"]] += int(
            line["snapshot"].get("credit_applied_minor", 0)
        )
    for invoice in (
        Document.objects.filter(
            organization=ctx.organization,
            kind__in=kinds,
            status="POSTED",
            business_date__lte=cutoff,
        )
        .select_related("party")
        .order_by("business_date", "id")
    ):
        allocated = allocated_totals.get(invoice.id, 0)
        reversed_amount = reversed_totals.get(invoice.id, 0)
        credits = credit_totals[invoice.id]
        open_minor = invoice.gross_minor - allocated + reversed_amount - credits
        due = invoice.due_date or invoice.business_date
        days = max((cutoff - due).days, 0)
        rows.append(
            {
                "document_id": str(invoice.id),
                "number": invoice.number,
                "reference": invoice.reference,
                "party_id": str(invoice.party_id),
                "party": invoice.party.name,
                "due_date": due.isoformat(),
                "days_overdue": days,
                "open_minor": open_minor,
                "bucket": "CURRENT"
                if cutoff <= due
                else "1-30"
                if days <= 30
                else "31-60"
                if days <= 60
                else "61-90"
                if days <= 90
                else "90+",
            }
        )
    return envelope(ctx, cutoff, rows, total_open_minor=sum(row["open_minor"] for row in rows))


def tax_register(ctx, starts_on, ends_on):
    transactions = (
        TaxTransaction.objects.filter(
            organization=ctx.organization, tax_date__gte=starts_on, tax_date__lte=ends_on
        )
        .select_related("document", "line", "rule__tax_code", "component")
        .order_by("tax_date", "id")
    )
    rows = [
        {
            "id": str(row.id),
            "document_id": str(row.document_id),
            "number": row.document.number,
            "line_id": str(row.line_id),
            "direction": row.direction,
            "tax_date": row.tax_date.isoformat(),
            "financial_date": row.document.business_date.isoformat(),
            "code": row.rule.tax_code.code,
            "component": row.component.name,
            "taxable_minor": row.taxable_minor,
            "tax_minor": row.tax_minor,
            "recoverable_minor": row.recoverable_minor,
            "rule_id": str(row.rule_id),
        }
        for row in transactions
    ]
    output = sum(row["tax_minor"] for row in rows if row["direction"] == "OUTPUT")
    input_tax = sum(row["tax_minor"] for row in rows if row["direction"] == "INPUT")
    recovery = sum(row["recoverable_minor"] for row in rows if row["direction"] == "INPUT")
    opening_rows = (
        JournalLine.objects.filter(
            organization=ctx.organization,
            entry__source__kind="OPENING_GL",
            entry__business_date__lte=ends_on,
            account__code__in=["INPUT_TAX", "OUTPUT_TAX"],
        )
        .values("account__code")
        .annotate(debit=Sum("debit_minor"), credit=Sum("credit_minor"))
    )
    opening = {row["account__code"]: row["debit"] - row["credit"] for row in opening_rows}
    return envelope(
        ctx,
        ends_on,
        rows,
        starts_on=starts_on.isoformat(),
        output_tax_minor=output,
        input_tax_minor=input_tax,
        recoverable_input_minor=recovery,
        nonrecoverable_input_minor=input_tax - recovery,
        net_tax_minor=output - recovery,
        filing_status="WORKPAPER_NOT_SUBMITTED",
        date_basis="tax_date",
        opening_input_control_minor=opening.get("INPUT_TAX", 0),
        opening_output_control_minor=-opening.get("OUTPUT_TAX", 0),
        opening_balances_excluded_from_period_transaction_tax=True,
    )


def reconcile(ctx, cutoff):
    trial = trial_balance(ctx, cutoff)
    balances = {row["code"]: row["balance_minor"] for row in trial["rows"]}
    inventory = inventory_valuation(ctx, cutoff)
    receivables = aging(ctx, cutoff)
    payables = aging(ctx, cutoff, payable=True)
    tax_rows = (
        TaxTransaction.objects.filter(
            organization=ctx.organization,
            document__business_date__lte=cutoff,
        )
        .values("direction")
        .annotate(tax=Sum("tax_minor"), recovery=Sum("recoverable_minor"))
    )
    tax_totals = {row["direction"]: row for row in tax_rows}
    opening_tax = {}
    for row in (
        JournalLine.objects.filter(
            organization=ctx.organization,
            entry__source__kind="OPENING_GL",
            entry__business_date__lte=cutoff,
            account__code__in=["INPUT_TAX", "OUTPUT_TAX"],
        )
        .values("account__code")
        .annotate(debit=Sum("debit_minor"), credit=Sum("credit_minor"))
    ):
        opening_tax[row["account__code"]] = row["debit"] - row["credit"]
    checks = {
        "trial_balance": trial["total_debit_minor"] - trial["total_credit_minor"],
        "gross_inventory": inventory["gross_minor"] - balances.get("INVENTORY", 0),
        "inventory_impairment": inventory["impairment_minor"] + balances.get("IMPAIRMENT", 0),
        "receivables": receivables["total_open_minor"] - balances.get("AR", 0),
        "payables": payables["total_open_minor"] + balances.get("AP", 0),
        "output_tax": tax_totals.get("OUTPUT", {}).get("tax", 0)
        + balances.get("OUTPUT_TAX", 0)
        - opening_tax.get("OUTPUT_TAX", 0),
        "input_tax": tax_totals.get("INPUT", {}).get("recovery", 0)
        - balances.get("INPUT_TAX", 0)
        + opening_tax.get("INPUT_TAX", 0),
    }
    return envelope(
        ctx,
        cutoff,
        [{"control": key, "difference_minor": value} for key, value in checks.items()],
        balanced=all(value == 0 for value in checks.values()),
    )


def operational_report(ctx, kind, cutoff, starts_on=None):
    from apps.audit.models import AuditEvent
    from apps.documents.services import visible_documents
    from apps.organizations.models import WarehouseAccess

    if kind in {"stock", "low-stock", "expiry", "reservations"}:
        balances = (
            StockBalance.objects.filter(organization=ctx.organization)
            .select_related("bucket__product", "bucket__lot", "bucket__location__warehouse")
            .order_by("bucket_id")
        )
        perms = ctx.membership.role.permissions
        if "*" not in perms and "warehouse.all" not in perms:
            balances = balances.filter(
                bucket__location__warehouse_id__in=WarehouseAccess.objects.filter(
                    membership=ctx.membership
                ).values("warehouse_id")
            )
        rows = []
        for row in balances:
            available = (
                row.quantity - row.reserved if row.bucket.status == "SELLABLE" else Decimal(0)
            )
            if kind == "low-stock" and available > row.bucket.product.reorder_level:
                continue
            if kind == "expiry" and row.bucket.lot.expires_on is None:
                continue
            rows.append(
                {
                    "bucket_id": str(row.bucket_id),
                    "sku": row.bucket.product.sku,
                    "product_id": str(row.bucket.product_id),
                    "warehouse": row.bucket.location.warehouse.code,
                    "lot": row.bucket.lot.code,
                    "expires_on": row.bucket.lot.expires_on.isoformat()
                    if row.bucket.lot.expires_on
                    else None,
                    "status": row.bucket.status,
                    "quantity": str(row.quantity),
                    "reserved": str(row.reserved),
                    "available": str(available),
                }
            )
        return envelope(
            ctx,
            timezone.localdate(timezone=ZoneInfo(ctx.organization.timezone)),
            rows,
            date_basis="current_projection",
            requested_as_of=cutoff.isoformat(),
            historical=False,
        )
    if kind in {"sales", "purchases", "returns", "grni", "adjustments", "transfers"}:
        kinds = {
            "sales": ["SALES_INVOICE", "CREDIT_NOTE"],
            "purchases": ["SUPPLIER_INVOICE", "SUPPLIER_CREDIT"],
            "returns": ["CUSTOMER_RETURN", "RETURN_ACCEPTANCE", "SUPPLIER_RETURN"],
            "grni": ["RECEIPT"],
            "adjustments": ["ADJUSTMENT", "COUNT", "VARIANCE", "IMPAIRMENT"],
            "transfers": ["TRANSFER", "TRANSFER_RECEIPT"],
        }[kind]
        query = visible_documents(ctx).filter(
            kind__in=kinds, status="POSTED", business_date__lte=cutoff
        )
        if starts_on:
            query = query.filter(business_date__gte=starts_on)
        if query.count() > 10000:
            raise DomainError("report_too_large", "Narrow the report date scope.", 422)
        rows = [
            {
                "id": str(doc.id),
                "kind": doc.kind,
                "number": doc.number,
                "business_date": doc.business_date.isoformat(),
                "net_minor": doc.net_minor,
                "tax_minor": doc.tax_minor,
                "gross_minor": doc.gross_minor,
                "stock_value_minor": sum((line.stock_value_minor for line in doc.lines.all()), 0),
            }
            for doc in query.order_by("business_date", "id").prefetch_related("lines")
        ]
        return envelope(ctx, cutoff, rows)
    if kind in {"audit", "self-approvals"}:
        ctx.require("audit.read")
        query = AuditEvent.objects.filter(organization=ctx.organization)
        if kind == "self-approvals":
            query = query.filter(data__approval_self_approved=True)
        if query.count() > 10000:
            raise DomainError(
                "report_too_large", "Use the paginated audit API or narrow the scope.", 422
            )
        return envelope(
            ctx,
            cutoff,
            [
                {
                    "id": str(row.id),
                    "action": row.action,
                    "object_id": row.object_id,
                    "actor_id": str(row.actor_id) if row.actor_id else None,
                    "created_at": row.created_at.isoformat(),
                    "reason": row.reason,
                    "data": row.data,
                }
                for row in query.order_by("created_at", "id")
            ],
        )
    if kind == "bank-reconciliation":
        rows = [
            {
                "id": str(row.id),
                "date": row.business_date.isoformat(),
                "amount_minor": row.amount_minor,
                "reference": row.reference,
                "matched": BankReconciliation.objects.filter(statement_line=row).exists(),
            }
            for row in BankStatementLine.objects.filter(
                organization=ctx.organization, business_date__lte=cutoff
            )
        ]
        return envelope(ctx, cutoff, rows)
    raise DomainError("unknown_report", "Unknown report kind.", 404)


def report(ctx, kind, *, as_of=None, starts_on=None):
    authorize_report(ctx, kind)
    cutoff = as_of or timezone.localdate(timezone=ZoneInfo(ctx.organization.timezone))
    start = starts_on or date(cutoff.year, 1, 1)
    if kind in {
        "trial-balance",
        "balance-sheet",
        "profit-and-loss",
        "receivables-aging",
        "payables-aging",
        "tax-register",
        "reconciliation",
        "general-ledger",
        "bank-reconciliation",
    }:
        ctx.require("accounting.read")
        ctx.require("warehouse.all")
    if kind == "inventory-valuation":
        ctx.require("inventory.read")
        ctx.require("warehouse.all")
    if start > cutoff:
        raise DomainError("invalid_dates", "Report start date is after its cutoff.", 422)
    if kind == "trial-balance":
        return trial_balance(ctx, cutoff)
    if kind == "inventory-valuation":
        return inventory_valuation(ctx, cutoff)
    if kind == "balance-sheet":
        return balance_sheet(ctx, cutoff)
    if kind == "profit-and-loss":
        return income_statement(ctx, start, cutoff)
    if kind == "receivables-aging":
        return aging(ctx, cutoff)
    if kind == "payables-aging":
        return aging(ctx, cutoff, payable=True)
    if kind == "tax-register":
        return tax_register(ctx, start, cutoff)
    if kind == "reconciliation":
        return reconcile(ctx, cutoff)
    if kind == "general-ledger":
        query = JournalLine.objects.filter(
            organization=ctx.organization, entry__business_date__range=(start, cutoff)
        )
        if query.count() > 10000:
            raise DomainError("report_too_large", "Narrow the general-ledger date range.", 422)
        return envelope(
            ctx,
            cutoff,
            [
                {
                    "entry_id": str(row.entry_id),
                    "source_id": str(row.entry.source_id),
                    "date": row.entry.business_date.isoformat(),
                    "account": row.account.code,
                    "debit_minor": row.debit_minor,
                    "credit_minor": row.credit_minor,
                }
                for row in query.select_related("entry", "account").order_by(
                    "entry__business_date", "id"
                )
            ],
        )
    return operational_report(ctx, kind, cutoff, start)
