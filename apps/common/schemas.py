from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field, StrictInt

Text = Annotated[str, Field(min_length=1, max_length=200)]
Amount = Annotated[StrictInt, Field(ge=0, le=9_000_000_000_000_000)]


class Input(Schema):
    model_config = ConfigDict(extra="forbid")


class LoginInput(Input):
    username: Annotated[str, Field(min_length=1, max_length=150)]
    password: Annotated[str, Field(min_length=1, max_length=256)]
    token: Annotated[str, Field(max_length=32)] = ""


class TokenInput(Input):
    token: Annotated[str, Field(min_length=1, max_length=32)]


class OrganizationInput(Input):
    name: Text
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] = "NGN"
    currency_places: Annotated[StrictInt, Field(ge=0, le=4)] = 2
    timezone: Annotated[str, Field(min_length=1, max_length=80)] = "Africa/Lagos"
    jurisdiction: Annotated[str, Field(min_length=1, max_length=80)] = "NG"
    fiscal_year_start: date
    allow_self_approval: bool = False
    tax_registration: Annotated[str, Field(max_length=100)] = ""
    address: Annotated[str, Field(max_length=2000)] = ""


class WarehouseInput(Input):
    code: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,30}$")]
    name: Text
    branch_id: UUID | None = None


class BranchInput(Input):
    code: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,30}$")]
    name: Text


class PartyInput(Input):
    name: Text
    kind: Literal["CUSTOMER", "SUPPLIER", "BOTH"]
    email: Annotated[str, Field(max_length=254)] = ""
    address: Annotated[str, Field(max_length=2000)] = ""
    tax_registration: Annotated[str, Field(max_length=100)] = ""
    payment_terms_days: Annotated[StrictInt, Field(ge=0, le=730)] = 0
    credit_limit_minor: Amount = 0


class UnitInput(Input):
    code: Annotated[str, Field(pattern=r"^[A-Za-z0-9_/-]{1,20}$")]
    name: Text
    dimension: Annotated[str, Field(max_length=30)] = "COUNT"
    precision: Annotated[StrictInt, Field(ge=0, le=6)] = 0


class ProductInput(Input):
    sku: Annotated[str, Field(min_length=1, max_length=80)]
    name: Text
    item_type: Literal["STOCKED", "NON_STOCK", "SERVICE"] = "STOCKED"
    base_unit_id: UUID
    category_id: UUID | None = None
    requires_lot: bool = False
    requires_expiry: bool = False
    reorder_level: str = "0"


class ConversionInput(Input):
    unit_id: UUID
    factor: str


class BarcodeInput(Input):
    code: Annotated[str, Field(min_length=1, max_length=100)]


class DocumentLineInput(Input):
    product_id: UUID | None = None
    description: Annotated[str, Field(max_length=250)] = ""
    quantity: str = "1"
    unit_price: str = "0"
    unit_id: UUID | None = None
    tax_code_id: UUID | None = None
    account_id: UUID | None = None
    origin_line_id: UUID | None = None
    related_return_id: UUID | None = None
    bucket_id: UUID | None = None
    lot_code: Annotated[str, Field(min_length=1, max_length=100)] = "UNTRACKED"
    expiry_date: date | None = None
    disposition: Literal["SELLABLE", "QUARANTINE", "DAMAGED"] = "SELLABLE"


class DocumentInput(Input):
    business_date: date
    occurred_on: date | None = None
    tax_date: date | None = None
    due_date: date | None = None
    party_id: UUID | None = None
    warehouse_id: UUID | None = None
    destination_id: UUID | None = None
    source_id: UUID | None = None
    reference: Annotated[str, Field(max_length=100)] = ""
    reason: Annotated[str, Field(max_length=4000)] = ""
    price_includes_tax: bool = False
    discount_minor: Amount = 0
    lines: Annotated[list[DocumentLineInput], Field(min_length=1, max_length=200)]


class ReasonInput(Input):
    reason: Annotated[str, Field(min_length=1, max_length=4000)]


class ActionInput(ReasonInput):
    action: Literal["submit", "approve", "cancel"]


class AllocationInput(Input):
    invoice_id: UUID
    amount_minor: Annotated[Amount, Field(gt=0)]


class PaymentInput(Input):
    party_id: UUID
    bank_account_id: UUID
    business_date: date
    direction: Literal["RECEIPT", "PAYOUT"]
    purpose: Literal["SETTLEMENT", "REFUND"] = "SETTLEMENT"
    unapplied_classification: Literal["NONE", "REFUNDABLE_SECURITY_DEPOSIT"] = "NONE"
    amount_minor: Annotated[Amount, Field(gt=0)]
    reference: Annotated[str, Field(max_length=100)] = ""
    reason: Annotated[str, Field(min_length=1, max_length=4000)]
    allocations: Annotated[list[AllocationInput], Field(max_length=100)] = []


class AllocationCommand(Input):
    business_date: date
    reason: Annotated[str, Field(min_length=1, max_length=4000)]
    allocations: Annotated[list[AllocationInput], Field(min_length=1, max_length=100)]


class ReversalInput(ReasonInput):
    business_date: date


class ManualJournalLineInput(Input):
    account_id: UUID
    debit_minor: Amount = 0
    credit_minor: Amount = 0
    party_id: UUID | None = None


class ManualJournalInput(ReasonInput):
    business_date: date
    lines: Annotated[list[ManualJournalLineInput], Field(min_length=2, max_length=200)]


class OpeningItemInput(ReasonInput):
    kind: Literal["OPENING_AR", "OPENING_AP"]
    party_id: UUID
    business_date: date
    due_date: date
    amount_minor: Annotated[Amount, Field(gt=0)]
    reference: Annotated[str, Field(max_length=100)]


class ReservationInput(Input):
    order_line_id: UUID
    bucket_id: UUID
    quantity: str
    expires_at: datetime


class TaxCodeInput(Input):
    code: Annotated[str, Field(min_length=1, max_length=40)]
    name: Text
    treatment: Literal["TAXABLE", "ZERO", "EXEMPT", "OUT_OF_SCOPE"]


class TaxComponentInput(Input):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    rate: str
    compound: bool = False


class TaxRuleInput(Input):
    effective_from: date
    effective_to: date | None = None
    jurisdiction: Annotated[str, Field(max_length=80)] = "NG"
    authority_source: Annotated[str, Field(max_length=200)]
    recoverable_fraction: str = "0"
    components: Annotated[list[TaxComponentInput], Field(min_length=1, max_length=10)]


class AccountInput(Input):
    code: Annotated[str, Field(pattern=r"^[A-Z0-9_]{1,40}$")]
    name: Text
    kind: Literal["ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"]
    is_bank: bool = False


class MembershipInput(Input):
    user_id: UUID
    role_id: UUID
    warehouse_ids: list[UUID] = []
    active: bool = True


class RoleInput(Input):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    permissions: list[str]


class UserInput(Input):
    username: Annotated[str, Field(min_length=1, max_length=150)]
    password: Annotated[str, Field(min_length=12, max_length=256)]
    email: Annotated[str, Field(max_length=254)] = ""


class PolicyInput(ReasonInput):
    allow_self_approval: bool


class CostingPolicyInput(ReasonInput):
    variance_approved: bool = False
    allow_impairment_reversal: bool = False


class FiscalYearInput(Input):
    starts_on: date


class ReportInput(Input):
    kind: Annotated[str, Field(max_length=60)]
    as_of: date
    starts_on: date | None = None
    format: Literal["csv", "pdf", "evidence"] = "csv"


class BankLineInput(Input):
    line_key: Annotated[str, Field(min_length=1, max_length=100)]
    business_date: date
    amount_minor: StrictInt
    reference: Annotated[str, Field(max_length=200)] = ""


class BankImportInput(Input):
    bank_account_id: UUID
    import_key: Annotated[str, Field(min_length=1, max_length=100)]
    lines: Annotated[list[BankLineInput], Field(min_length=1, max_length=1000)]


class BankMatchInput(ReasonInput):
    payment_document_id: UUID


class PriceItemInput(Input):
    product_id: UUID
    unit_price: str


class PriceListInput(Input):
    name: Text
    items: Annotated[list[PriceItemInput], Field(max_length=1000)]


class OpeningImportEntry(Input):
    kind: Literal["STOCK", "AR", "AP", "JOURNAL"]
    data: dict


class OpeningImportInput(Input):
    batch_id: UUID
    dry_run: bool = True
    entries: Annotated[list[OpeningImportEntry], Field(min_length=1, max_length=100)]
