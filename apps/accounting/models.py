from django.db import models

from apps.common.models import ImmutableModel, OrgModel


class Account(OrgModel):
    class Kind(models.TextChoices):
        ASSET = "ASSET"
        LIABILITY = "LIABILITY"
        EQUITY = "EQUITY"
        REVENUE = "REVENUE"
        EXPENSE = "EXPENSE"

    code = models.CharField(max_length=40)
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=12, choices=Kind)
    control = models.BooleanField(default=False)
    is_bank = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="account_org_code")
        ]


class FiscalYear(OrgModel):
    code = models.CharField(max_length=30)
    starts_on = models.DateField()
    ends_on = models.DateField()
    status = models.CharField(max_length=10, default="OPEN")

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="fiscal_year_org_code")
        ]


class AccountingPeriod(OrgModel):
    fiscal_year = models.ForeignKey(FiscalYear, on_delete=models.PROTECT, related_name="periods")
    code = models.CharField(max_length=30)
    starts_on = models.DateField()
    ends_on = models.DateField()
    adjustment = models.BooleanField(default=False)
    status = models.CharField(max_length=10, default="OPEN")

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="period_org_code")
        ]


class JournalEntry(ImmutableModel):
    source = models.ForeignKey(
        "documents.Document", on_delete=models.PROTECT, related_name="journals"
    )
    event_key = models.CharField(max_length=100)
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT)
    business_date = models.DateField()
    closing = models.BooleanField(default=False)
    description = models.CharField(max_length=250)
    transaction_token = models.CharField(max_length=64, blank=True, editable=False)

    class Meta(ImmutableModel.Meta):
        constraints = ImmutableModel.Meta.constraints + [
            models.UniqueConstraint(fields=["source", "event_key"], name="journal_source_event")
        ]


class JournalLine(ImmutableModel):
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    debit_minor = models.BigIntegerField(default=0)
    credit_minor = models.BigIntegerField(default=0)
    party = models.ForeignKey(
        "organizations.Party", on_delete=models.PROTECT, null=True, blank=True
    )
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT, null=True, blank=True)
    warehouse = models.ForeignKey(
        "organizations.Warehouse", on_delete=models.PROTECT, null=True, blank=True
    )

    class Meta(ImmutableModel.Meta):
        constraints = ImmutableModel.Meta.constraints + [
            models.CheckConstraint(
                condition=(
                    models.Q(debit_minor__gt=0, credit_minor=0)
                    | models.Q(credit_minor__gt=0, debit_minor=0)
                ),
                name="journal_one_positive_side",
            )
        ]


class ManualJournalDraft(OrgModel):
    document = models.OneToOneField("documents.Document", on_delete=models.PROTECT)


class ManualJournalDraftLine(OrgModel):
    draft = models.ForeignKey(ManualJournalDraft, on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    debit_minor = models.BigIntegerField(default=0)
    credit_minor = models.BigIntegerField(default=0)
    party = models.ForeignKey(
        "organizations.Party", on_delete=models.PROTECT, null=True, blank=True
    )


class JournalReversal(ImmutableModel):
    original = models.OneToOneField(JournalEntry, on_delete=models.PROTECT, related_name="reversal")
    reversing_entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="+")


class SettlementPosition(OrgModel):
    document = models.OneToOneField("documents.Document", on_delete=models.PROTECT)
    total_minor = models.BigIntegerField(default=0)
    allocated_minor = models.BigIntegerField(default=0)
    credited_minor = models.BigIntegerField(default=0)

    @property
    def open_minor(self):
        return self.total_minor - self.allocated_minor - self.credited_minor


class Payment(OrgModel):
    document = models.OneToOneField("documents.Document", on_delete=models.PROTECT)
    direction = models.CharField(
        max_length=10, choices=[("RECEIPT", "RECEIPT"), ("PAYOUT", "PAYOUT")]
    )
    bank_account = models.ForeignKey(Account, on_delete=models.PROTECT)
    amount_minor = models.BigIntegerField()
    purpose = models.CharField(max_length=12, default="SETTLEMENT")
    unapplied_classification = models.CharField(max_length=40, default="NONE")

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.CheckConstraint(condition=models.Q(amount_minor__gt=0), name="payment_positive")
        ]


class PaymentAllocation(ImmutableModel):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="allocations")
    invoice = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    source = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    amount_minor = models.BigIntegerField()

    class Meta(ImmutableModel.Meta):
        constraints = ImmutableModel.Meta.constraints + [
            models.CheckConstraint(
                condition=models.Q(amount_minor__gt=0), name="allocation_positive"
            )
        ]


class PaymentAllocationDraft(OrgModel):
    document = models.ForeignKey(
        "documents.Document", on_delete=models.PROTECT, related_name="allocation_plans"
    )
    invoice = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    amount_minor = models.BigIntegerField()


class PaymentReversal(ImmutableModel):
    document = models.OneToOneField("documents.Document", on_delete=models.PROTECT)
    payment = models.OneToOneField(Payment, on_delete=models.PROTECT)


class AllocationReversal(ImmutableModel):
    allocation = models.OneToOneField(PaymentAllocation, on_delete=models.PROTECT)
    source = models.ForeignKey("documents.Document", on_delete=models.PROTECT)
    amount_minor = models.BigIntegerField()


class YearEndClose(ImmutableModel):
    fiscal_year = models.ForeignKey(FiscalYear, on_delete=models.PROTECT)
    document = models.OneToOneField("documents.Document", on_delete=models.PROTECT)
    snapshot = models.JSONField()
    checksum = models.CharField(max_length=64)


class BankStatementLine(OrgModel):
    bank_account = models.ForeignKey(Account, on_delete=models.PROTECT)
    import_key = models.CharField(max_length=100)
    line_key = models.CharField(max_length=100)
    business_date = models.DateField()
    amount_minor = models.BigIntegerField()
    reference = models.CharField(max_length=200, blank=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["bank_account", "import_key", "line_key"], name="bank_import_line"
            )
        ]


class BankReconciliation(ImmutableModel):
    statement_line = models.OneToOneField(BankStatementLine, on_delete=models.PROTECT)
    payment_document = models.OneToOneField("documents.Document", on_delete=models.PROTECT)
    reason = models.TextField()
