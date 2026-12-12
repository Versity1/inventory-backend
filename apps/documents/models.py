from django.conf import settings
from django.db import models

from apps.common.models import ImmutableModel, OrgModel


class Document(OrgModel):
    class Kind(models.TextChoices):
        PURCHASE_ORDER = "PURCHASE_ORDER"
        RECEIPT = "RECEIPT"
        SUPPLIER_INVOICE = "SUPPLIER_INVOICE"
        SALES_ORDER = "SALES_ORDER"
        SALES_INVOICE = "SALES_INVOICE"
        CUSTOMER_RETURN = "CUSTOMER_RETURN"
        RETURN_ACCEPTANCE = "RETURN_ACCEPTANCE"
        SUPPLIER_RETURN = "SUPPLIER_RETURN"
        CREDIT_NOTE = "CREDIT_NOTE"
        SUPPLIER_CREDIT = "SUPPLIER_CREDIT"
        TRANSFER = "TRANSFER"
        TRANSFER_RECEIPT = "TRANSFER_RECEIPT"
        COUNT = "COUNT"
        ADJUSTMENT = "ADJUSTMENT"
        OPENING = "OPENING"
        VARIANCE = "VARIANCE"
        IMPAIRMENT = "IMPAIRMENT"
        MANUAL_JOURNAL = "MANUAL_JOURNAL"
        PAYMENT = "PAYMENT"
        PAYMENT_ALLOCATION = "PAYMENT_ALLOCATION"
        PAYMENT_REVERSAL = "PAYMENT_REVERSAL"
        YEAR_END = "YEAR_END"
        CLOSE_REVERSAL = "CLOSE_REVERSAL"
        PERIOD_CLOSE = "PERIOD_CLOSE"
        PERIOD_REOPEN = "PERIOD_REOPEN"
        OPENING_AR = "OPENING_AR"
        OPENING_AP = "OPENING_AP"
        OPENING_GL = "OPENING_GL"
        TAX_CLOSE = "TAX_CLOSE"

    class Status(models.TextChoices):
        DRAFT = "DRAFT"
        SUBMITTED = "SUBMITTED"
        APPROVED = "APPROVED"
        POSTED = "POSTED"
        CANCELLED = "CANCELLED"

    kind = models.CharField(max_length=30, choices=Kind)
    status = models.CharField(max_length=12, choices=Status, default=Status.DRAFT)
    version = models.PositiveIntegerField(default=1)
    number = models.CharField(max_length=100, null=True, blank=True)
    business_date = models.DateField()
    occurred_on = models.DateField(null=True, blank=True)
    tax_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    source = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="children"
    )
    target_period = models.ForeignKey(
        "accounting.AccountingPeriod",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    fiscal_year = models.ForeignKey(
        "accounting.FiscalYear", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    target_tax_period = models.ForeignKey(
        "taxation.TaxPeriod", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    party = models.ForeignKey(
        "organizations.Party", on_delete=models.PROTECT, null=True, blank=True
    )
    warehouse = models.ForeignKey(
        "organizations.Warehouse", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    destination = models.ForeignKey(
        "organizations.Warehouse", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    posted_at = models.DateTimeField(null=True)
    currency = models.CharField(max_length=3)
    currency_places = models.PositiveSmallIntegerField()
    price_includes_tax = models.BooleanField(default=False)
    discount_minor = models.BigIntegerField(default=0)
    net_minor = models.BigIntegerField(default=0)
    tax_minor = models.BigIntegerField(default=0)
    gross_minor = models.BigIntegerField(default=0)
    reference = models.CharField(max_length=100, blank=True)
    reason = models.TextField(blank=True)
    snapshot = models.JSONField(default=dict)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "number"], name="document_org_number"),
            models.CheckConstraint(
                condition=models.Q(discount_minor__gte=0), name="document_discount_nonnegative"
            ),
            models.UniqueConstraint(
                fields=["organization", "party", "reference"],
                condition=models.Q(kind="SUPPLIER_INVOICE", status="POSTED")
                & ~models.Q(reference=""),
                name="unique_posted_supplier_reference",
            ),
        ]
        indexes = [models.Index(fields=["organization", "kind", "business_date"])]


class DocumentLine(OrgModel):
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="lines")
    position = models.PositiveIntegerField()
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT, null=True, blank=True)
    description = models.CharField(max_length=250)
    unit = models.ForeignKey("catalog.Unit", on_delete=models.PROTECT, null=True, blank=True)
    quantity = models.DecimalField(max_digits=20, decimal_places=6)
    base_quantity = models.DecimalField(max_digits=20, decimal_places=6)
    unit_factor = models.DecimalField(max_digits=20, decimal_places=6, default=1)
    unit_price = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    tax_code = models.ForeignKey(
        "taxation.TaxCode", on_delete=models.PROTECT, null=True, blank=True
    )
    tax_rule = models.ForeignKey(
        "taxation.TaxRuleVersion", on_delete=models.PROTECT, null=True, blank=True
    )
    account = models.ForeignKey(
        "accounting.Account", on_delete=models.PROTECT, null=True, blank=True
    )
    origin_line = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="derived_lines"
    )
    related_return = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    bucket = models.ForeignKey(
        "inventory.StockBucket", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    lot_code = models.CharField(max_length=100, default="UNTRACKED")
    expiry_date = models.DateField(null=True, blank=True)
    disposition = models.CharField(max_length=20, default="SELLABLE")
    discount_minor = models.BigIntegerField(default=0)
    net_minor = models.BigIntegerField(default=0)
    tax_minor = models.BigIntegerField(default=0)
    gross_minor = models.BigIntegerField(default=0)
    stock_value_minor = models.BigIntegerField(default=0)
    original_cost_minor = models.BigIntegerField(default=0)
    snapshot = models.JSONField(default=dict)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["document", "position"], name="document_line_position")
        ]


class DocumentSequence(OrgModel):
    kind = models.CharField(max_length=30)
    year = models.PositiveIntegerField()
    next_value = models.PositiveBigIntegerField(default=1)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["organization", "kind", "year"], name="document_sequence_key"
            )
        ]


class Approval(ImmutableModel):
    document = models.ForeignKey(Document, on_delete=models.PROTECT)
    document_version = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    self_approved = models.BooleanField(default=False)
    policy_snapshot = models.JSONField(default=dict)
    reason = models.TextField()


class LineMatch(ImmutableModel):
    source_line = models.ForeignKey(
        DocumentLine, on_delete=models.PROTECT, related_name="outgoing_matches"
    )
    target_line = models.ForeignKey(
        DocumentLine, on_delete=models.PROTECT, related_name="incoming_matches"
    )
    kind = models.CharField(max_length=30)
    quantity = models.DecimalField(max_digits=20, decimal_places=6)

    class Meta(ImmutableModel.Meta):
        constraints = ImmutableModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["source_line", "target_line", "kind"], name="line_match_once"
            ),
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="line_match_positive"),
        ]
