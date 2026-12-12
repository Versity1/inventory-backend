from django.conf import settings
from django.db import models

from apps.common.models import ImmutableModel, OrgModel


class TaxCode(OrgModel):
    class Treatment(models.TextChoices):
        TAXABLE = "TAXABLE"
        ZERO = "ZERO"
        EXEMPT = "EXEMPT"
        OUT_OF_SCOPE = "OUT_OF_SCOPE"

    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    treatment = models.CharField(max_length=20, choices=Treatment)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="tax_code_org_code")
        ]


class TaxRuleVersion(OrgModel):
    tax_code = models.ForeignKey(TaxCode, on_delete=models.PROTECT, related_name="versions")
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    jurisdiction = models.CharField(max_length=80)
    authority_source = models.URLField(blank=True)
    recoverable_fraction = models.DecimalField(max_digits=7, decimal_places=6, default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    approved_at = models.DateTimeField(null=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.CheckConstraint(
                condition=models.Q(effective_to__isnull=True)
                | models.Q(effective_to__gte=models.F("effective_from")),
                name="tax_rule_dates",
            ),
            models.CheckConstraint(
                condition=models.Q(recoverable_fraction__gte=0, recoverable_fraction__lte=1),
                name="tax_recovery_fraction",
            ),
        ]


class TaxComponent(OrgModel):
    rule = models.ForeignKey(TaxRuleVersion, on_delete=models.PROTECT, related_name="components")
    name = models.CharField(max_length=80)
    order = models.PositiveSmallIntegerField(default=0)
    rate = models.DecimalField(max_digits=9, decimal_places=6)
    compound = models.BooleanField(default=False)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["rule", "order"], name="tax_component_order"),
            models.CheckConstraint(
                condition=models.Q(rate__gte=0, rate__lte=1), name="tax_component_rate"
            ),
        ]


class TaxPeriod(OrgModel):
    code = models.CharField(max_length=30)
    starts_on = models.DateField()
    ends_on = models.DateField()
    status = models.CharField(max_length=10, default="OPEN")

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="tax_period_org_code")
        ]


class TaxTransaction(ImmutableModel):
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT)
    line = models.ForeignKey("documents.DocumentLine", on_delete=models.PROTECT)
    rule = models.ForeignKey(TaxRuleVersion, on_delete=models.PROTECT)
    component = models.ForeignKey(TaxComponent, on_delete=models.PROTECT)
    tax_period = models.ForeignKey(TaxPeriod, on_delete=models.PROTECT)
    tax_date = models.DateField()
    direction = models.CharField(max_length=10)
    taxable_minor = models.BigIntegerField()
    tax_minor = models.BigIntegerField()
    recoverable_minor = models.BigIntegerField(default=0)
    snapshot = models.JSONField(default=dict)


class TaxReturnSnapshot(ImmutableModel):
    tax_period = models.ForeignKey(TaxPeriod, on_delete=models.PROTECT)
    data = models.JSONField()
    checksum = models.CharField(max_length=64)
