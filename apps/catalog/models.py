from django.db import models

from apps.common.models import OrgModel


class Category(OrgModel):
    name = models.CharField(max_length=100)


class Unit(OrgModel):
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=100)
    dimension = models.CharField(max_length=30, default="COUNT")
    precision = models.PositiveSmallIntegerField(default=0)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="unit_org_code"),
            models.CheckConstraint(condition=models.Q(precision__lte=6), name="unit_precision"),
        ]


class Product(OrgModel):
    class ItemType(models.TextChoices):
        STOCKED = "STOCKED"
        NON_STOCK = "NON_STOCK"
        SERVICE = "SERVICE"

    sku = models.CharField(max_length=80)
    name = models.CharField(max_length=200)
    item_type = models.CharField(max_length=12, choices=ItemType, default=ItemType.STOCKED)
    base_unit = models.ForeignKey(Unit, on_delete=models.PROTECT)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, null=True, blank=True)
    requires_lot = models.BooleanField(default=False)
    requires_expiry = models.BooleanField(default=False)
    reorder_level = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    active = models.BooleanField(default=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "sku"], name="product_org_sku")
        ]


class UnitConversion(OrgModel):
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT)
    factor = models.DecimalField(max_digits=20, decimal_places=6)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["product", "unit"], name="conversion_product_unit"),
            models.CheckConstraint(condition=models.Q(factor__gt=0), name="conversion_positive"),
        ]


class Barcode(OrgModel):
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    code = models.CharField(max_length=100)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "code"], name="barcode_org_code")
        ]


class PriceList(OrgModel):
    name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)


class PriceListItem(OrgModel):
    price_list = models.ForeignKey(PriceList, on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    unit_price = models.DecimalField(max_digits=20, decimal_places=6)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["price_list", "product"], name="price_list_product"),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0), name="price_list_nonnegative"
            ),
        ]
