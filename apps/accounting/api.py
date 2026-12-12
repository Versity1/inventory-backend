from uuid import UUID

from django.db import connection
from ninja import Path, Router

from apps.accounting.bootstrap import create_year
from apps.accounting.closing import close_draft
from apps.accounting.models import (
    Account,
    AccountingPeriod,
    BankReconciliation,
    BankStatementLine,
    FiscalYear,
    JournalEntry,
    Payment,
)
from apps.accounting.services import (
    create_allocation,
    create_journal,
    create_open_item,
    create_payment,
    create_reversal,
)
from apps.audit.services import record
from apps.common.errors import DomainError
from apps.common.schemas import (
    AccountInput,
    AllocationCommand,
    BankImportInput,
    BankMatchInput,
    FiscalYearInput,
    ManualJournalInput,
    OpeningItemInput,
    PaymentInput,
    ReasonInput,
    ReversalInput,
)
from apps.documents.services import get_document, serialize
from apps.organizations.access import context, scoped
from apps.organizations.api import mutate

router = Router(tags=["Accounting and settlements"])


@router.get("/accounts", response=dict)
def accounts(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "accounting.read")
    return {
        "items": [
            {
                "id": str(row.id),
                "code": row.code,
                "name": row.name,
                "kind": row.kind,
                "control": row.control,
                "is_bank": row.is_bank,
                "active": row.active,
            }
            for row in Account.objects.filter(organization=ctx.organization).order_by("code")
        ]
    }


@router.post("/accounts", response={200: dict, 201: dict, 202: dict})
def new_account(request, org_id: Path[UUID], data: AccountInput):
    ctx = context(request, org_id, "accounting.write")

    def action():
        if data.is_bank and data.kind != "ASSET":
            raise DomainError(
                "bank_asset_required", "Bank/cash accounts must be asset accounts.", 422
            )
        row = Account.objects.create(organization=ctx.organization, **data.model_dump())
        record(ctx, "account.created", row)
        return {"id": str(row.id), "code": row.code}

    return mutate(request, ctx, "accounts.create", data.model_dump(), action)


@router.get("/journals", response=dict)
def journals(request, org_id: Path[UUID], limit: int = 50, offset: int = 0):
    ctx = context(request, org_id, "accounting.read")
    if not 1 <= limit <= 100 or not 0 <= offset <= 100000:
        raise DomainError("invalid_page", "Invalid pagination.", 422)
    query = JournalEntry.objects.filter(organization=ctx.organization).order_by("-created_at", "id")
    return {
        "total": query.count(),
        "items": [
            {
                "id": str(row.id),
                "source_id": str(row.source_id),
                "event_key": row.event_key,
                "business_date": row.business_date.isoformat(),
                "closing": row.closing,
                "lines": [
                    {
                        "account_id": str(line.account_id),
                        "debit_minor": line.debit_minor,
                        "credit_minor": line.credit_minor,
                        "party_id": str(line.party_id) if line.party_id else None,
                    }
                    for line in row.lines.all()
                ],
            }
            for row in query.prefetch_related("lines")[offset : offset + limit]
        ],
    }


@router.post("/journal-drafts", response={200: dict, 201: dict, 202: dict})
def journal_draft(request, org_id: Path[UUID], data: ManualJournalInput):
    ctx = context(request, org_id, "accounting.write")
    return mutate(
        request,
        ctx,
        "journals.prepare",
        data.model_dump(),
        lambda: serialize(create_journal(ctx, data)),
    )


@router.post("/opening-journals", response={200: dict, 201: dict, 202: dict})
def opening_journal(request, org_id: Path[UUID], data: ManualJournalInput):
    ctx = context(request, org_id, "accounting.write")
    return mutate(
        request,
        ctx,
        "opening-journals.prepare",
        data.model_dump(),
        lambda: serialize(create_journal(ctx, data, opening=True)),
    )


@router.post("/opening-items", response={200: dict, 201: dict, 202: dict})
def opening_item(request, org_id: Path[UUID], data: OpeningItemInput):
    ctx = context(request, org_id, "accounting.write")
    return mutate(
        request,
        ctx,
        "opening-items.prepare",
        data.model_dump(),
        lambda: serialize(create_open_item(ctx, data)),
    )


@router.post("/payments", response={200: dict, 201: dict, 202: dict})
def payment(request, org_id: Path[UUID], data: PaymentInput):
    ctx = context(request, org_id, "payments.write")
    return mutate(
        request,
        ctx,
        "payments.prepare",
        data.model_dump(),
        lambda: serialize(create_payment(ctx, data)),
    )


@router.post("/payments/{document_id}/allocate", response={200: dict, 201: dict, 202: dict})
def allocate_payment(request, org_id: Path[UUID], document_id: UUID, data: AllocationCommand):
    ctx = context(request, org_id, "payments.write")
    return mutate(
        request,
        ctx,
        "allocations.prepare",
        {"id": document_id, **data.model_dump()},
        lambda: serialize(create_allocation(ctx, document_id, data)),
    )


@router.post("/payments/{document_id}/reverse", response={200: dict, 201: dict, 202: dict})
def reverse_payment(request, org_id: Path[UUID], document_id: UUID, data: ReversalInput):
    ctx = context(request, org_id, "payments.write")
    return mutate(
        request,
        ctx,
        "reversals.prepare",
        {"id": document_id, **data.model_dump()},
        lambda: serialize(create_reversal(ctx, document_id, data)),
    )


@router.get("/fiscal-years", response=dict)
def years(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "accounting.read")
    return {
        "items": [
            {
                "id": str(row.id),
                "code": row.code,
                "starts_on": row.starts_on.isoformat(),
                "ends_on": row.ends_on.isoformat(),
                "status": row.status,
            }
            for row in FiscalYear.objects.filter(organization=ctx.organization).order_by(
                "starts_on"
            )
        ]
    }


@router.post("/fiscal-years", response={200: dict, 201: dict, 202: dict})
def new_year(request, org_id: Path[UUID], data: FiscalYearInput):
    ctx = context(request, org_id, "accounting.write")

    def action():
        # Fiscal configuration is rare; serialize overlapping-range checks.
        from apps.organizations.models import Organization

        Organization.objects.select_for_update(no_key=connection.vendor == "postgresql").get(
            pk=ctx.organization.id
        )
        row = create_year(ctx.organization, data.starts_on)
        record(ctx, "fiscal_year.created", row)
        return {"id": str(row.id), "code": row.code}

    return mutate(request, ctx, "years.create", data.model_dump(), action)


@router.get("/periods", response=dict)
def periods(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "accounting.read")
    return {
        "items": [
            {
                "id": str(row.id),
                "code": row.code,
                "fiscal_year_id": str(row.fiscal_year_id),
                "starts_on": row.starts_on.isoformat(),
                "ends_on": row.ends_on.isoformat(),
                "status": row.status,
                "adjustment": row.adjustment,
            }
            for row in AccountingPeriod.objects.filter(organization=ctx.organization).order_by(
                "starts_on", "adjustment"
            )
        ]
    }


def _close_route(kind):
    def request_close(request, org_id: Path[UUID], target_id: UUID, data: ReasonInput):
        ctx = context(request, org_id, "accounting.close")
        return mutate(
            request,
            ctx,
            f"close.prepare.{kind}",
            {"target": target_id, **data.model_dump()},
            lambda: {
                **serialize(close_draft(ctx, kind, target_id, data.reason)),
                "approval_required": True,
            },
        )

    return request_close


for route, kind in {
    "/periods/{target_id}/close": "PERIOD_CLOSE",
    "/periods/{target_id}/reopen": "PERIOD_REOPEN",
    "/fiscal-years/{target_id}/close": "YEAR_END",
    "/fiscal-years/{target_id}/reopen": "CLOSE_REVERSAL",
    "/tax-periods/{target_id}/close": "TAX_CLOSE",
}.items():
    router.add_api_operation(
        route,
        ["POST"],
        _close_route(kind),
        response={200: dict, 201: dict, 202: dict},
        operation_id=f"prepare_{kind.lower()}",
    )


@router.post("/bank-statements/import", response={200: dict, 201: dict, 202: dict})
def bank_import(request, org_id: Path[UUID], data: BankImportInput):
    ctx = context(request, org_id, "accounting.write")

    def action():
        bank = scoped(Account, ctx, data.bank_account_id, is_bank=True, active=True)
        seen = set()
        rows = []
        for line in data.lines:
            if line.line_key in seen:
                raise DomainError(
                    "duplicate_statement_line", "Statement line keys must be unique.", 422
                )
            seen.add(line.line_key)
            if not line.amount_minor or abs(line.amount_minor) > 9_000_000_000_000_000:
                raise DomainError("invalid_amount", "Statement amount is invalid.", 422)
            row, created = BankStatementLine.objects.get_or_create(
                organization=ctx.organization,
                bank_account=bank,
                import_key=data.import_key,
                line_key=line.line_key,
                defaults=line.model_dump(exclude={"line_key"}),
            )
            if row.amount_minor != line.amount_minor or row.business_date != line.business_date:
                raise DomainError(
                    "import_conflict", "A previous import has different values for this line."
                )
            rows.append(str(row.id))
        record(
            ctx,
            "bank_statement.imported",
            bank,
            data={"import_key": data.import_key, "rows": len(rows)},
        )
        return {"statement_line_ids": rows, "count": len(rows)}

    return mutate(request, ctx, "bank.import", data.model_dump(), action)


@router.post("/bank-statements/{line_id}/match", response={200: dict, 201: dict, 202: dict})
def bank_match(request, org_id: Path[UUID], line_id: UUID, data: BankMatchInput):
    ctx = context(request, org_id, "accounting.write")

    def action():
        doc = get_document(ctx, data.payment_document_id, lock=True)
        statement = scoped(BankStatementLine, ctx, line_id)
        statement = BankStatementLine.objects.select_for_update().get(pk=statement.pk)
        if doc.kind == "PAYMENT":
            payment = Payment.objects.get(document=doc)
            signed = (
                payment.amount_minor if payment.direction == "RECEIPT" else -payment.amount_minor
            )
        elif doc.kind == "PAYMENT_REVERSAL":
            payment = Payment.objects.get(document=doc.source)
            signed = (
                -payment.amount_minor if payment.direction == "RECEIPT" else payment.amount_minor
            )
        else:
            raise DomainError("payment_required", "Match a posted payment or its reversal.", 422)
        if (
            doc.status != "POSTED"
            or statement.bank_account_id != payment.bank_account_id
            or signed != statement.amount_minor
        ):
            raise DomainError(
                "bank_match_mismatch",
                "Account, direction, amount, or posting status does not match.",
            )
        row = BankReconciliation.objects.create(
            organization=ctx.organization,
            statement_line=statement,
            payment_document=doc,
            reason=data.reason,
        )
        record(ctx, "bank_statement.matched", row, reason=data.reason)
        return {"id": str(row.id), "matched": True}

    return mutate(request, ctx, "bank.match", {"line": line_id, **data.model_dump()}, action)
