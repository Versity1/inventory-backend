from django.db import models

from apps.common.models import ImmutableModel, OrgModel


class Lot(OrgModel):
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT)
    code = models.CharField(max_length=100)
    expires_on = models.DateField(null=True, blank=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["product", "code"], name="lot_product_code")
        ]


class StockBucket(OrgModel):
    class Status(models.TextChoices):
        SELLABLE = "SELLABLE"
        QUARANTINE = "QUARANTINE"
        TRANSIT = "TRANSIT"
        RETURN_PENDING = "RETURN_PENDING"
        DAMAGED = "DAMAGED"

    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT)
    location = models.ForeignKey("organizations.Location", on_delete=models.PROTECT)
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT)
    status = models.CharField(max_length=20, choices=Status, default=Status.SELLABLE)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["product", "location", "lot", "status"], name="stock_bucket_identity"
            )
        ]

    @property
    def valued(self):
        return self.status in {"SELLABLE", "QUARANTINE", "TRANSIT"}


class StockBalance(OrgModel):
    bucket = models.OneToOneField(StockBucket, on_delete=models.PROTECT, related_name="balance")
    quantity = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    reserved = models.DecimalField(max_digits=20, decimal_places=6, default=0)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.CheckConstraint(
                condition=models.Q(quantity__gte=0), name="stock_quantity_nonnegative"
            ),
            models.CheckConstraint(
                condition=models.Q(reserved__gte=0, reserved__lte=models.F("quantity")),
                name="stock_reservation_range",
            ),
        ]


class ValuationState(OrgModel):
    product = models.OneToOneField("catalog.Product", on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    value_minor = models.BigIntegerField(default=0)
    impairment_minor = models.BigIntegerField(default=0)
    sequence = models.PositiveBigIntegerField(default=0)
    last_business_date = models.DateField(null=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.CheckConstraint(
                condition=models.Q(quantity__gte=0, value_minor__gte=0),
                name="valuation_nonnegative",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    impairment_minor__gte=0, impairment_minor__lte=models.F("value_minor")
                ),
                name="impairment_range",
            ),
        ]


class StockMovement(ImmutableModel):
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT)
    business_date = models.DateField()
    event_key = models.CharField(max_length=100)
    transaction_token = models.CharField(max_length=64, blank=True, editable=False)

    class Meta(ImmutableModel.Meta):
        constraints = ImmutableModel.Meta.constraints + [
            models.UniqueConstraint(fields=["document", "event_key"], name="movement_source_event")
        ]


class StockMovementLine(ImmutableModel):
    movement = models.ForeignKey(StockMovement, on_delete=models.PROTECT, related_name="lines")
    source_line = models.ForeignKey("documents.DocumentLine", on_delete=models.PROTECT)
    bucket = models.ForeignKey(StockBucket, on_delete=models.PROTECT)
    quantity_delta = models.DecimalField(max_digits=20, decimal_places=6)
    value_delta_minor = models.BigIntegerField()
    valuation_sequence = models.PositiveBigIntegerField(default=0)


class InventoryValueAdjustment(ImmutableModel):
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT)
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT)
    business_date = models.DateField()
    value_delta_minor = models.BigIntegerField(default=0)
    impairment_delta_minor = models.BigIntegerField(default=0)
    operands = models.JSONField(default=dict)


class CostingPolicy(OrgModel):
    variance_approved = models.BooleanField(default=False)
    allow_impairment_reversal = models.BooleanField(default=False)
    approved_by = models.ForeignKey("identity.User", on_delete=models.PROTECT, null=True)
    reason = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization"], name="one_costing_policy")
        ]


class Reservation(OrgModel):
    order_line = models.ForeignKey("documents.DocumentLine", on_delete=models.PROTECT)
    bucket = models.ForeignKey(StockBucket, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=20, decimal_places=6)
    remaining = models.DecimalField(max_digits=20, decimal_places=6)
    expires_at = models.DateTimeField()

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.CheckConstraint(
                condition=models.Q(
                    quantity__gt=0, remaining__gte=0, remaining__lte=models.F("quantity")
                ),
                name="reservation_range",
            )
        ]


class ReservationEvent(ImmutableModel):
    reservation = models.ForeignKey(Reservation, on_delete=models.PROTECT)
    action = models.CharField(max_length=20)
    quantity = models.DecimalField(max_digits=20, decimal_places=6)


class CountFreeze(OrgModel):
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT)
    bucket = models.ForeignKey(StockBucket, on_delete=models.PROTECT)
    baseline_quantity = models.DecimalField(max_digits=20, decimal_places=6)
    active = models.BooleanField(default=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["bucket"],
                condition=models.Q(active=True),
                name="one_active_count_per_bucket",
            )
        ]
