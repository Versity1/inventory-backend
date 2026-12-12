from django.conf import settings
from django.db import models

from apps.common.models import BaseModel, OrgModel


class Organization(BaseModel):
    name = models.CharField(max_length=200)
    currency = models.CharField(max_length=3)
    currency_places = models.PositiveSmallIntegerField(default=2)
    timezone = models.CharField(max_length=80, default="UTC")
    jurisdiction = models.CharField(max_length=80, blank=True)
    tax_registration = models.CharField(max_length=100, blank=True)
    address = models.TextField(blank=True)
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class Role(OrgModel):
    name = models.CharField(max_length=80)
    permissions = models.JSONField(default=list)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "name"], name="role_org_name")
        ]


class Membership(OrgModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    role = models.ForeignKey(Role, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "user"], name="membership_org_user")
        ]


class Branch(OrgModel):
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=160)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="branch_org_code")
        ]


class Warehouse(OrgModel):
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, null=True, blank=True)
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=160)
    active = models.BooleanField(default=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="warehouse_org_code")
        ]


class Location(OrgModel):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    code = models.CharField(max_length=60)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["warehouse", "code"], name="location_warehouse_code")
        ]


class WarehouseAccess(OrgModel):
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["membership", "warehouse"], name="warehouse_member_access"
            )
        ]


class Party(OrgModel):
    class Kind(models.TextChoices):
        CUSTOMER = "CUSTOMER"
        SUPPLIER = "SUPPLIER"
        BOTH = "BOTH"

    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=10, choices=Kind, default=Kind.CUSTOMER)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    tax_registration = models.CharField(max_length=100, blank=True)
    payment_terms_days = models.PositiveIntegerField(default=0)
    credit_limit_minor = models.BigIntegerField(default=0)
    active = models.BooleanField(default=True)


class ApprovalPolicy(OrgModel):
    action = models.CharField(max_length=60)
    allow_self_approval = models.BooleanField(default=False)
    mandatory_independent = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["organization", "action"], name="approval_policy_action"
            )
        ]
