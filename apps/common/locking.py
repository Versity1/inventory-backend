import hashlib

from django.db import connection

from apps.accounting.models import AccountingPeriod, FiscalYear
from apps.common.errors import DomainError
from apps.taxation.models import TaxPeriod


def cutover_gate(ctx, *, opening=False):
    """Rare opening posts exclude live posts across all years; live posts share the gate."""
    if connection.vendor == "postgresql":
        key = int.from_bytes(
            hashlib.sha256(f"versity:cutover:{ctx.organization.id}".encode()).digest()[:8],
            signed=True,
        )
        function = "pg_advisory_xact_lock" if opening else "pg_advisory_xact_lock_shared"
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {function}(%s)", [key])


def gate(obj, *, exclusive=False, require_open=True):
    if connection.vendor == "postgresql":
        table = connection.ops.quote_name(obj._meta.db_table)
        mode = "UPDATE" if exclusive else "SHARE"
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT status FROM {table} WHERE organization_id = %s AND id = %s FOR {mode}",
                [obj.organization_id, obj.id],
            )
            row = cursor.fetchone()
        status = row[0] if row else None
    else:
        locked = type(obj).objects.select_for_update().filter(pk=obj.pk).first()
        status = locked.status if locked else None
    if status is None:
        raise DomainError("not_found", "Period gate not found.", 404)
    if require_open and status != "OPEN":
        raise DomainError("closed_period", "The applicable fiscal/accounting/tax period is closed.")
    obj.status = status
    return obj


def posting_gates(ctx, business_date, *, tax=False, tax_date=None, adjustment=False):
    period = (
        AccountingPeriod.objects.filter(
            organization=ctx.organization,
            starts_on__lte=business_date,
            ends_on__gte=business_date,
            adjustment=adjustment,
        )
        .select_related("fiscal_year")
        .first()
    )
    if period is None:
        raise DomainError(
            "missing_period", "Create an accounting period covering the business date.", 422
        )
    gate(period.fiscal_year)
    gate(period)
    tax_period = None
    if tax:
        tax_period = TaxPeriod.objects.filter(
            organization=ctx.organization,
            starts_on__lte=tax_date or business_date,
            ends_on__gte=tax_date or business_date,
        ).first()
        if tax_period is None:
            raise DomainError(
                "missing_tax_period", "Create a tax period covering the tax date.", 422
            )
        gate(tax_period)
    return period, tax_period


def lock_year(ctx, year_id):
    year = FiscalYear.objects.filter(pk=year_id, organization=ctx.organization).first()
    if year is None:
        raise DomainError("not_found", "Fiscal year not found.", 404)
    return gate(year, exclusive=True, require_open=False)
