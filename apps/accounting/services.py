from django.db.models import Sum

from apps.accounting.ledger import reverse_entry
from apps.accounting.models import (
    Account,
    AllocationReversal,
    JournalEntry,
    JournalLine,
    ManualJournalDraft,
    ManualJournalDraftLine,
    Payment,
    PaymentAllocation,
    PaymentAllocationDraft,
    PaymentReversal,
    SettlementPosition,
)
from apps.audit.services import record
from apps.common.errors import DomainError
from apps.common.money import MAX_MINOR
from apps.documents.models import Document
from apps.documents.services import get_document
from apps.organizations.access import scoped
from apps.organizations.models import Party

OPENING_KINDS = {"OPENING", "OPENING_AR", "OPENING_AP", "OPENING_GL"}


def financial_draft(ctx, kind, business_date, reason, *, party=None, source=None):
    ctx.require("accounting.write")
    return Document.objects.create(
        organization=ctx.organization,
        kind=kind,
        business_date=business_date,
        creator=ctx.user,
        party=party,
        source=source,
        reason=reason,
        currency=ctx.organization.currency,
        currency_places=ctx.organization.currency_places,
    )


def _amount(value):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value <= MAX_MINOR:
        raise DomainError(
            "invalid_amount", "Supply a positive supported integer minor-unit amount.", 422
        )
    return value


def _plans(ctx, doc, plans, party_id, invoice_kind):
    if len(plans) > 100:
        raise DomainError("allocation_limit", "At most 100 invoice allocations per command.", 422)
    seen = set()
    for plan in plans:
        invoice = get_document(ctx, plan.invoice_id)
        if invoice.id in seen:
            raise DomainError(
                "duplicate_invoice", "List each invoice once per allocation command.", 422
            )
        seen.add(invoice.id)
        allowed = {invoice_kind, "OPENING_AR" if invoice_kind == "SALES_INVOICE" else "OPENING_AP"}
        if (
            invoice.kind not in allowed
            or invoice.status != "POSTED"
            or invoice.party_id != party_id
        ):
            raise DomainError(
                "invalid_invoice",
                "Choose posted invoices for the same party and payment direction.",
                422,
            )
        PaymentAllocationDraft.objects.create(
            organization=ctx.organization,
            document=doc,
            invoice=invoice,
            amount_minor=_amount(plan.amount_minor),
        )


def create_payment(ctx, data):
    ctx.require("payments.write")
    party = scoped(Party, ctx, data.party_id, active=True)
    bank = scoped(Account, ctx, data.bank_account_id, active=True, is_bank=True)
    if (
        bank.kind != "ASSET"
        or data.direction not in {"RECEIPT", "PAYOUT"}
        or data.purpose not in {"SETTLEMENT", "REFUND"}
    ):
        raise DomainError(
            "invalid_payment", "Choose a bank asset, direction, and supported purpose.", 422
        )
    customer = (data.direction == "RECEIPT") == (data.purpose == "SETTLEMENT")
    if party.kind not in ({"CUSTOMER", "BOTH"} if customer else {"SUPPLIER", "BOTH"}):
        raise DomainError("invalid_party", "Party kind does not match this settlement/refund.", 422)
    doc = financial_draft(ctx, "PAYMENT", data.business_date, data.reason, party=party)
    doc.reference = data.reference
    doc.gross_minor = _amount(data.amount_minor)
    doc.net_minor = doc.gross_minor
    doc.save()
    Payment.objects.create(
        organization=ctx.organization,
        document=doc,
        direction=data.direction,
        bank_account=bank,
        amount_minor=doc.gross_minor,
        purpose=data.purpose,
        unapplied_classification=data.unapplied_classification,
    )
    if data.purpose == "REFUND" and data.allocations:
        raise DomainError(
            "refund_allocations",
            "Refunds draw on existing customer credits/supplier advances, not invoices.",
            422,
        )
    _plans(
        ctx, doc, data.allocations, party.id, "SALES_INVOICE" if customer else "SUPPLIER_INVOICE"
    )
    if sum(plan.amount_minor for plan in data.allocations) > doc.gross_minor:
        raise DomainError("overallocated_payment", "Allocations exceed the payment.", 422)
    record(ctx, "payment.prepared", doc)
    return doc


def create_allocation(ctx, payment_document_id, data):
    ctx.require("payments.write")
    original = get_document(ctx, payment_document_id)
    payment = Payment.objects.filter(document=original, purpose="SETTLEMENT").first()
    if payment is None or original.status != "POSTED":
        raise DomainError("invalid_payment", "Allocate a posted settlement payment.", 422)
    doc = financial_draft(
        ctx,
        "PAYMENT_ALLOCATION",
        data.business_date,
        data.reason,
        party=original.party,
        source=original,
    )
    _plans(
        ctx,
        doc,
        data.allocations,
        original.party_id,
        "SALES_INVOICE" if payment.direction == "RECEIPT" else "SUPPLIER_INVOICE",
    )
    if not data.allocations:
        raise DomainError("allocations_required", "Supply at least one invoice allocation.", 422)
    record(ctx, "allocation.prepared", doc)
    return doc


def create_reversal(ctx, payment_document_id, data):
    ctx.require("payments.write")
    original = get_document(ctx, payment_document_id)
    if original.kind != "PAYMENT" or original.status != "POSTED":
        raise DomainError("invalid_payment", "Reverse a posted payment.", 422)
    if not data.reason.strip():
        raise DomainError("reason_required", "Explain the payment reversal.", 422)
    doc = financial_draft(
        ctx,
        "PAYMENT_REVERSAL",
        data.business_date,
        data.reason,
        party=original.party,
        source=original,
    )
    record(ctx, "payment_reversal.prepared", doc)
    return doc


def create_journal(ctx, data, *, opening=False):
    doc = financial_draft(
        ctx, "OPENING_GL" if opening else "MANUAL_JOURNAL", data.business_date, data.reason
    )
    draft = ManualJournalDraft.objects.create(organization=ctx.organization, document=doc)
    if not 2 <= len(data.lines) <= 200:
        raise DomainError("invalid_journal", "A journal needs between 2 and 200 lines.", 422)
    for item in data.lines:
        account = scoped(Account, ctx, item.account_id, active=True)
        party = scoped(Party, ctx, item.party_id) if item.party_id else None
        if (
            item.debit_minor < 0
            or item.credit_minor < 0
            or bool(item.debit_minor) == bool(item.credit_minor)
        ):
            raise DomainError(
                "invalid_journal_line", "Each line needs exactly one positive debit/credit.", 422
            )
        ManualJournalDraftLine.objects.create(
            organization=ctx.organization,
            draft=draft,
            account=account,
            party=party,
            debit_minor=item.debit_minor,
            credit_minor=item.credit_minor,
        )
    record(ctx, "journal.prepared", doc)
    return doc


def create_open_item(ctx, data):
    party = scoped(Party, ctx, data.party_id)
    if data.kind not in {"OPENING_AR", "OPENING_AP"}:
        raise DomainError("invalid_opening_kind", "Choose OPENING_AR or OPENING_AP.", 422)
    expected = "CUSTOMER" if data.kind == "OPENING_AR" else "SUPPLIER"
    if party.kind not in {expected, "BOTH"}:
        raise DomainError("invalid_party", "Opening item has the wrong party kind.", 422)
    doc = financial_draft(ctx, data.kind, data.business_date, data.reason, party=party)
    doc.gross_minor = _amount(data.amount_minor)
    doc.net_minor = doc.gross_minor
    doc.reference = data.reference
    doc.due_date = data.due_date
    doc.save()
    record(ctx, "opening_item.prepared", doc)
    return doc


def account_balance(ctx, code, party_id):
    totals = JournalLine.objects.filter(
        organization=ctx.organization, account__code=code, party_id=party_id
    ).aggregate(debit=Sum("debit_minor"), credit=Sum("credit_minor"))
    return (totals["debit"] or 0) - (totals["credit"] or 0)


def assert_opening_window(ctx, doc):
    if (
        JournalEntry.objects.filter(organization=ctx.organization)
        .exclude(source__kind__in=OPENING_KINDS)
        .exists()
    ):
        raise DomainError(
            "opening_window_closed",
            "Opening balances must be posted before live financial activity.",
        )
    original = Document.objects.filter(
        organization=ctx.organization, kind__in=OPENING_KINDS, status="POSTED"
    ).first()
    if original and original.business_date != doc.business_date:
        raise DomainError(
            "opening_date_mismatch", "All cutover opening documents must use the same date.", 422
        )


def _allocate(ctx, doc, payment, plans):
    if PaymentReversal.objects.filter(payment=payment).exists():
        raise DomainError("payment_reversed", "This payment has been reversed.")
    existing = (
        PaymentAllocation.objects.filter(
            payment=payment, allocationreversal__isnull=True
        ).aggregate(total=Sum("amount_minor"))["total"]
        or 0
    )
    amount = sum(plan.amount_minor for plan in plans)
    if existing + amount > payment.amount_minor:
        raise DomainError(
            "overallocated_payment", "Allocation exceeds the payment's unapplied amount."
        )
    clearing = "CUSTOMER_DEPOSITS" if payment.direction == "RECEIPT" else "SUPPLIER_ADVANCES"
    balance = account_balance(ctx, clearing, doc.party_id) * (
        -1 if payment.direction == "RECEIPT" else 1
    )
    if doc.kind == "PAYMENT":
        balance += payment.amount_minor
    if amount > balance:
        raise DomainError(
            "unapplied_funds_unavailable",
            "The party's unapplied funds were refunded or otherwise consumed.",
        )
    positions = {
        position.document_id: position
        for position in SettlementPosition.objects.filter(
            organization=ctx.organization, document_id__in=[plan.invoice_id for plan in plans]
        )
        .order_by("id")
        .select_for_update()
    }
    specs = []
    for plan in plans:
        position = positions.get(plan.invoice_id)
        if position is None or plan.amount_minor > position.open_minor:
            raise DomainError(
                "invoice_overallocated", "Allocation exceeds an invoice's current open balance."
            )
        PaymentAllocation.objects.create(
            organization=ctx.organization,
            payment=payment,
            invoice_id=plan.invoice_id,
            source=doc,
            amount_minor=plan.amount_minor,
        )
        position.allocated_minor += plan.amount_minor
        position.save(update_fields=["allocated_minor"])
        dims = {"party": doc.party_id}
        if payment.direction == "RECEIPT":
            specs.extend(
                [("CUSTOMER_DEPOSITS", plan.amount_minor, dims), ("AR", -plan.amount_minor, dims)]
            )
        else:
            specs.extend(
                [("AP", plan.amount_minor, dims), ("SUPPLIER_ADVANCES", -plan.amount_minor, dims)]
            )
    return specs


def post_financial(ctx, doc, period):
    ctx.require("accounting.write")
    dims = {"party": doc.party_id}
    if doc.kind in OPENING_KINDS:
        assert_opening_window(ctx, doc)
    if doc.kind in {"MANUAL_JOURNAL", "OPENING_GL"}:
        draft = ManualJournalDraft.objects.get(document=doc)
        specs = []
        for line in draft.lines.select_related("account"):
            if doc.kind == "OPENING_GL":
                if line.account.code in {
                    "INVENTORY",
                    "IMPAIRMENT",
                    "AR",
                    "AP",
                } or line.account.kind in {"REVENUE", "EXPENSE"}:
                    raise DomainError(
                        "structured_opening_required",
                        "Use stock/open-item openings for inventory/AR/AP; carry prior nominal earnings into equity.",
                        422,
                    )
            elif line.account.control:
                raise DomainError(
                    "control_account", "Control accounts accept subledger postings only.", 422
                )
            specs.append(
                (line.account.code, line.debit_minor - line.credit_minor, {"party": line.party_id})
            )
        return specs
    if doc.kind in {"OPENING_AR", "OPENING_AP"}:
        SettlementPosition.objects.create(
            organization=ctx.organization, document=doc, total_minor=doc.gross_minor
        )
        return (
            [
                ("AR", doc.gross_minor, dims),
                ("OPENING_EQUITY", -doc.gross_minor, dims),
            ]
            if doc.kind == "OPENING_AR"
            else [
                ("OPENING_EQUITY", doc.gross_minor, dims),
                ("AP", -doc.gross_minor, dims),
            ]
        )
    if doc.kind == "PAYMENT":
        payment = Payment.objects.get(document=doc)
        plans = list(doc.allocation_plans.order_by("invoice_id"))
        unapplied = payment.amount_minor - sum(plan.amount_minor for plan in plans)
        if (
            ctx.organization.jurisdiction == "NG"
            and payment.direction == "RECEIPT"
            and payment.purpose == "SETTLEMENT"
            and unapplied
            and payment.unapplied_classification != "REFUNDABLE_SECURITY_DEPOSIT"
        ):
            raise DomainError(
                "taxable_advance_not_enabled",
                "Unapplied Nigerian receipts need an approved prepayment VAT workflow. "
                "Only explicitly identified refundable non-supply security deposits are supported here.",
                422,
            )
        if payment.purpose == "REFUND":
            code = "CUSTOMER_DEPOSITS" if payment.direction == "PAYOUT" else "SUPPLIER_ADVANCES"
            available = account_balance(ctx, code, doc.party_id) * (
                -1 if code == "CUSTOMER_DEPOSITS" else 1
            )
            if payment.amount_minor > available:
                raise DomainError(
                    "refund_exceeds_credit",
                    "Refund exceeds the party's unapplied credit/advance balance.",
                )
            return (
                [
                    (code, payment.amount_minor, dims),
                    (payment.bank_account.code, -payment.amount_minor, dims),
                ]
                if payment.direction == "PAYOUT"
                else [
                    (payment.bank_account.code, payment.amount_minor, dims),
                    (code, -payment.amount_minor, dims),
                ]
            )
        specs = (
            [
                (payment.bank_account.code, payment.amount_minor, dims),
                ("CUSTOMER_DEPOSITS", -payment.amount_minor, dims),
            ]
            if payment.direction == "RECEIPT"
            else [
                ("SUPPLIER_ADVANCES", payment.amount_minor, dims),
                (payment.bank_account.code, -payment.amount_minor, dims),
            ]
        )
        return specs + _allocate(ctx, doc, payment, plans)
    if doc.kind == "PAYMENT_ALLOCATION":
        payment = Payment.objects.get(document=doc.source)
        return _allocate(ctx, doc, payment, list(doc.allocation_plans.order_by("invoice_id")))
    if doc.kind == "PAYMENT_REVERSAL":
        payment = Payment.objects.get(document=doc.source)
        if PaymentReversal.objects.filter(payment=payment).exists():
            raise DomainError("payment_reversed", "This payment has already been reversed.")
        allocations = list(PaymentAllocation.objects.filter(payment=payment).order_by("id"))
        if payment.purpose == "SETTLEMENT":
            applied = sum(
                row.amount_minor
                for row in allocations
                if not AllocationReversal.objects.filter(allocation=row).exists()
            )
            unapplied = payment.amount_minor - applied
            clearing = (
                "CUSTOMER_DEPOSITS" if payment.direction == "RECEIPT" else "SUPPLIER_ADVANCES"
            )
            available = account_balance(ctx, clearing, doc.party_id) * (
                -1 if payment.direction == "RECEIPT" else 1
            )
            if unapplied > available:
                raise DomainError(
                    "dependent_settlements",
                    "Resolve dependent refunds/settlements before reversing this unapplied payment.",
                )
        positions = {
            row.document_id: row
            for row in SettlementPosition.objects.filter(
                document_id__in=[allocation.invoice_id for allocation in allocations]
            )
            .order_by("id")
            .select_for_update()
        }
        for allocation in allocations:
            if not AllocationReversal.objects.filter(allocation=allocation).exists():
                AllocationReversal.objects.create(
                    organization=ctx.organization,
                    allocation=allocation,
                    source=doc,
                    amount_minor=allocation.amount_minor,
                )
                positions[allocation.invoice_id].allocated_minor -= allocation.amount_minor
        for position in positions.values():
            position.save(update_fields=["allocated_minor"])
        sources = {payment.document_id} | {allocation.source_id for allocation in allocations}
        for journal in JournalEntry.objects.filter(source_id__in=sources).order_by("id"):
            reverse_entry(ctx, journal, doc, period)
        PaymentReversal.objects.create(organization=ctx.organization, document=doc, payment=payment)
        return []
    raise DomainError("unsupported_financial_kind", "Unsupported financial command.", 422)
