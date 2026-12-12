from datetime import timedelta

from dateutil.relativedelta import relativedelta

from apps.accounting.models import Account, AccountingPeriod, FiscalYear
from apps.common.errors import DomainError
from apps.documents.models import DocumentSequence
from apps.taxation.models import TaxPeriod

ACCOUNTS = [
    ("BANK", "Cash and bank", "ASSET", False, True),
    ("INVENTORY", "Gross inventory", "ASSET", True, False),
    ("IMPAIRMENT", "Inventory impairment allowance", "ASSET", True, False),
    ("AR", "Accounts receivable", "ASSET", True, False),
    ("INPUT_TAX", "Recoverable input tax", "ASSET", True, False),
    ("SUPPLIER_ADVANCES", "Supplier advances", "ASSET", True, False),
    ("AP", "Accounts payable", "LIABILITY", True, False),
    ("GRNI", "Goods received not invoiced", "LIABILITY", True, False),
    ("SUPPLIER_RETURN_CLEARING", "Supplier returns awaiting credit", "ASSET", True, False),
    ("OUTPUT_TAX", "Output tax payable", "LIABILITY", True, False),
    ("CUSTOMER_DEPOSITS", "Customer deposits", "LIABILITY", True, False),
    ("SALES", "Sales revenue", "REVENUE", False, False),
    ("SALES_RETURNS", "Sales returns", "REVENUE", False, False),
    ("COGS", "Cost of goods sold", "EXPENSE", False, False),
    ("DAMAGE", "Damage and shrinkage", "EXPENSE", False, False),
    ("PPV", "Purchase price variance", "EXPENSE", False, False),
    ("EXPENSE", "Operating expenses", "EXPENSE", False, False),
    ("OPENING_EQUITY", "Opening balance equity", "EQUITY", False, False),
    ("RETAINED_EARNINGS", "Retained earnings", "EQUITY", True, False),
]


def create_year(organization, starts_on):
    if not 1900 <= starts_on.year < 9999:
        raise DomainError("invalid_year", "Fiscal year start is outside the supported range.", 422)
    ends_on = starts_on + relativedelta(years=1) - timedelta(days=1)
    if FiscalYear.objects.filter(
        organization=organization, starts_on__lte=ends_on, ends_on__gte=starts_on
    ).exists():
        raise DomainError("overlapping_year", "A fiscal year overlaps this range.")
    code = starts_on.isoformat()
    year = FiscalYear.objects.create(
        organization=organization, code=code, starts_on=starts_on, ends_on=ends_on
    )
    cursor = starts_on
    index = 1
    while cursor <= ends_on:
        end = min(cursor + relativedelta(months=1) - timedelta(days=1), ends_on)
        period_code = f"{code}-{index:02}"
        AccountingPeriod.objects.create(
            organization=organization,
            fiscal_year=year,
            code=period_code,
            starts_on=cursor,
            ends_on=end,
        )
        TaxPeriod.objects.create(
            organization=organization,
            code=period_code,
            starts_on=cursor,
            ends_on=end,
        )
        cursor = end + timedelta(days=1)
        index += 1
    AccountingPeriod.objects.create(
        organization=organization,
        fiscal_year=year,
        code=f"{code}-CLOSE",
        starts_on=ends_on,
        ends_on=ends_on,
        adjustment=True,
    )
    for calendar_year in {starts_on.year, ends_on.year}:
        for kind in ["SALES_INVOICE", "SUPPLIER_INVOICE", "CREDIT_NOTE", "SUPPLIER_CREDIT"]:
            DocumentSequence.objects.get_or_create(
                organization=organization, kind=kind, year=calendar_year
            )
    return year


def bootstrap_accounts(organization):
    for code, name, kind, control, is_bank in ACCOUNTS:
        Account.objects.create(
            organization=organization,
            code=code,
            name=name,
            kind=kind,
            control=control,
            is_bank=is_bank,
        )
