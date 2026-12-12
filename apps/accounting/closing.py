from zoneinfo import ZoneInfo

from django.utils import timezone

from apps.accounting.ledger import entry, reverse_entry
from apps.accounting.models import AccountingPeriod, FiscalYear, JournalEntry, YearEndClose
from apps.accounting.services import financial_draft
from apps.audit.services import record
from apps.common.commands import fingerprint
from apps.common.errors import DomainError
from apps.common.locking import gate
from apps.documents.models import Approval, Document
from apps.documents.services import approval_policy, serialize
from apps.inventory.models import CountFreeze
from apps.organizations.access import scoped
from apps.reporting.queries import reconcile, tax_register, trial_balance
from apps.taxation.models import TaxPeriod, TaxReturnSnapshot


def close_draft(ctx, kind, target_id, reason):
    ctx.require("accounting.close")
    if not reason.strip():
        raise DomainError("reason_required", "Explain the close/reopen request.", 422)
    if kind in {"PERIOD_CLOSE", "PERIOD_REOPEN"}:
        target = scoped(AccountingPeriod, ctx, target_id)
        if target.adjustment:
            raise DomainError(
                "year_end_required", "Adjustment periods close through fiscal year-end.", 422
            )
        doc = financial_draft(ctx, kind, target.ends_on, reason)
        doc.target_period = target
        doc.fiscal_year = target.fiscal_year
    elif kind in {"YEAR_END", "CLOSE_REVERSAL"}:
        year = scoped(FiscalYear, ctx, target_id)
        doc = financial_draft(ctx, kind, year.ends_on, reason)
        doc.fiscal_year = year
        if kind == "CLOSE_REVERSAL":
            prior = YearEndClose.objects.filter(fiscal_year=year).order_by("-created_at").first()
            if prior is None:
                raise DomainError("not_closed", "This year has no close to reverse.")
            doc.source = prior.document
    elif kind == "TAX_CLOSE":
        target = scoped(TaxPeriod, ctx, target_id)
        year = FiscalYear.objects.filter(
            organization=ctx.organization,
            starts_on__lte=target.ends_on,
            ends_on__gte=target.ends_on,
        ).first()
        if year is None:
            raise DomainError("missing_year", "No fiscal year covers the tax period.", 422)
        doc = financial_draft(ctx, kind, target.ends_on, reason)
        doc.fiscal_year = year
        doc.target_tax_period = target
    else:
        raise DomainError("invalid_close", "Unsupported closing operation.", 422)
    doc.save()
    record(ctx, "close.prepared", doc)
    return doc


def _ready(ctx, doc, cutoff):
    earlier = AccountingPeriod.objects.filter(
        organization=ctx.organization, adjustment=False, ends_on__lt=cutoff
    ).exclude(status="CLOSED")
    if earlier.exists():
        raise DomainError("earlier_period_open", "Close earlier accounting periods first.")
    pending = (
        Document.objects.filter(
            organization=ctx.organization,
            business_date__lte=cutoff,
            kind__in=[
                "RECEIPT",
                "SALES_INVOICE",
                "SUPPLIER_INVOICE",
                "PAYMENT",
                "PAYMENT_ALLOCATION",
                "PAYMENT_REVERSAL",
                "MANUAL_JOURNAL",
                "CREDIT_NOTE",
                "SUPPLIER_CREDIT",
                "ADJUSTMENT",
                "COUNT",
                "VARIANCE",
                "IMPAIRMENT",
                "RETURN_ACCEPTANCE",
            ],
        )
        .exclude(status__in=["POSTED", "CANCELLED"])
        .exclude(pk=doc.pk)
    )
    if pending.exists():
        raise DomainError(
            "unposted_documents",
            "Post, cancel, or redate pending financial documents before close.",
        )
    if CountFreeze.objects.filter(
        organization=ctx.organization, active=True, document__business_date__lte=cutoff
    ).exists():
        raise DomainError("active_count", "Complete or cancel active stock counts.")
    result = reconcile(ctx, cutoff)
    if not result["balanced"]:
        raise DomainError(
            "reconciliation_failed",
            "Ledger controls do not reconcile.",
            fields={"controls": result["rows"]},
        )
    return result


def post_close(ctx, doc):
    from apps.documents.posting import _source_locks

    ctx.require("accounting.close")
    if doc.business_date > timezone.localdate(timezone=ZoneInfo(ctx.organization.timezone)):
        raise DomainError("future_close", "Cannot close a future accounting/tax period.", 422)
    if not doc.fiscal_year_id:
        raise DomainError("missing_close_target", "Close target is missing.", 422)
    year = scoped(FiscalYear, ctx, doc.fiscal_year_id)
    gate(year, exclusive=doc.kind in {"YEAR_END", "CLOSE_REVERSAL"}, require_open=False)
    period = None
    if doc.target_period_id:
        period = scoped(AccountingPeriod, ctx, doc.target_period_id)
        gate(period, exclusive=True, require_open=False)
    elif doc.kind in {"YEAR_END", "CLOSE_REVERSAL"}:
        for candidate in year.periods.order_by("id"):
            gate(candidate, exclusive=True, require_open=False)
        period = year.periods.get(adjustment=True)
    if doc.kind == "TAX_CLOSE":
        tax_period = scoped(TaxPeriod, ctx, doc.target_tax_period_id)
        gate(tax_period, exclusive=True)
    doc = _source_locks(ctx, doc)
    if (
        doc.status != "APPROVED"
        or not Approval.objects.filter(
            document=doc, document_version=doc.version, actor=doc.approved_by
        ).exists()
    ):
        raise DomainError("approval_invalid", "The close request must have a current approval.")
    approval = Approval.objects.get(
        document=doc, document_version=doc.version, actor=doc.approved_by
    )
    if approval.policy_snapshot.get("version") != approval_policy(ctx).version:
        raise DomainError(
            "approval_policy_changed",
            "Resubmit and approve this close request under the current policy.",
        )
    if doc.kind == "PERIOD_CLOSE":
        if year.status != "OPEN" or period.status != "OPEN":
            raise DomainError("closed_period", "The period/year is already closed.")
        result = _ready(ctx, doc, period.ends_on)
        doc.snapshot["reconciliation"] = result
        doc.snapshot["checksum"] = fingerprint(result)
        period.status = "CLOSED"
        period.save(update_fields=["status"])
    elif doc.kind == "PERIOD_REOPEN":
        if year.status != "OPEN" or period.status != "CLOSED":
            raise DomainError(
                "invalid_reopen", "Reopen the fiscal year first, or choose a closed period."
            )
        period.status = "OPEN"
        period.save(update_fields=["status"])
    elif doc.kind == "YEAR_END":
        if (
            year.status != "OPEN"
            or year.periods.filter(adjustment=False).exclude(status="CLOSED").exists()
        ):
            raise DomainError("unclosed_periods", "Close all ordinary periods before year-end.")
        if (
            FiscalYear.objects.filter(organization=ctx.organization, ends_on__lt=year.starts_on)
            .exclude(status="CLOSED")
            .exists()
        ):
            raise DomainError("prior_year_open", "Close previous fiscal years first.")
        result = reconcile(ctx, year.ends_on)
        if not result["balanced"]:
            raise DomainError("reconciliation_failed", "Year-end controls do not reconcile.")
        trial = trial_balance(ctx, year.ends_on)
        nominal = [row for row in trial["rows"] if row["kind"] in {"REVENUE", "EXPENSE"}]
        specs = [(row["code"], -row["balance_minor"]) for row in nominal]
        specs.append(("RETAINED_EARNINGS", sum(row["balance_minor"] for row in nominal)))
        entry(ctx, doc, period, specs, closing=True)
        snapshot = {"trial_balance": trial, "reconciliation": result}
        YearEndClose.objects.create(
            organization=ctx.organization,
            fiscal_year=year,
            document=doc,
            snapshot=snapshot,
            checksum=fingerprint(snapshot),
        )
        period.status = "CLOSED"
        year.status = "CLOSED"
        period.save(update_fields=["status"])
        year.save(update_fields=["status"])
    elif doc.kind == "CLOSE_REVERSAL":
        if year.status != "CLOSED" or not doc.source_id:
            raise DomainError("invalid_reopen", "Select a closed year with an original close.")
        year.status = "OPEN"
        period.status = "OPEN"
        year.save(update_fields=["status"])
        period.save(update_fields=["status"])
        for original in JournalEntry.objects.filter(source=doc.source).order_by("id"):
            reverse_entry(ctx, original, doc, period)
    elif doc.kind == "TAX_CLOSE":
        result = tax_register(ctx, tax_period.starts_on, tax_period.ends_on)
        TaxReturnSnapshot.objects.create(
            organization=ctx.organization,
            tax_period=tax_period,
            data=result,
            checksum=fingerprint(result),
        )
        tax_period.status = "CLOSED"
        tax_period.save(update_fields=["status"])
        doc.snapshot["tax_workpaper"] = result
    doc.status = "POSTED"
    doc.posted_at = timezone.now()
    doc.posted_by = ctx.user
    doc.version += 1
    doc.save()
    record(ctx, f"accounting.{doc.kind.lower()}", doc, reason=doc.reason)
    return serialize(doc)
