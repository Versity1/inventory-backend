from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.audit.services import record
from apps.common.errors import DomainError
from apps.common.money import rounded
from apps.inventory.models import (
    CountFreeze,
    Lot,
    Reservation,
    ReservationEvent,
    StockBalance,
    StockBucket,
    StockMovement,
    StockMovementLine,
    ValuationState,
)
from apps.organizations.models import Location


def ensure_bucket(ctx, product, warehouse_id, lot_code="UNTRACKED", expiry=None, status="SELLABLE"):
    ctx.warehouse(warehouse_id)
    if product.item_type != "STOCKED":
        raise DomainError("non_stock_item", "Only stocked products have stock buckets.", 422)
    if product.requires_lot and lot_code == "UNTRACKED":
        raise DomainError("lot_required", "A tracked lot is required.", 422)
    lot, created = Lot.objects.get_or_create(
        organization=ctx.organization,
        product=product,
        code=lot_code,
        defaults={"expires_on": expiry},
    )
    if product.requires_expiry and lot.expires_on is None:
        raise DomainError("expiry_required", "An expiry date is required.", 422)
    if expiry and lot.expires_on != expiry:
        raise DomainError("lot_expiry_conflict", "The existing lot has a different expiry date.")
    code = "TRANSIT" if status == "TRANSIT" else "DEFAULT"
    location, created = Location.objects.get_or_create(
        organization=ctx.organization,
        warehouse_id=warehouse_id,
        code=code,
    )
    bucket, created = StockBucket.objects.get_or_create(
        organization=ctx.organization,
        product=product,
        location=location,
        lot=lot,
        status=status,
    )
    StockBalance.objects.get_or_create(organization=ctx.organization, bucket=bucket)
    return bucket


def lock_valuations(ctx, product_ids, business_date=None):
    result = {}
    for state in (
        ValuationState.objects.filter(organization=ctx.organization, product_id__in=product_ids)
        .order_by("product_id")
        .select_for_update()
    ):
        if business_date and state.last_business_date and business_date < state.last_business_date:
            raise DomainError(
                "valuation_backdate",
                "Post a current-period adjustment instead of backdating valuation.",
            )
        result[state.product_id] = state
    if set(result) != set(product_ids):
        raise DomainError(
            "missing_valuation", "A stocked product is missing its valuation state.", 422
        )
    return result


def assert_unfrozen(bucket_id, own_count=None):
    query = CountFreeze.objects.filter(bucket_id=bucket_id, active=True)
    if own_count:
        query = query.exclude(document=own_count)
    if query.exists():
        raise DomainError("stock_frozen", "This stock bucket is frozen for counting.")


class StockBook:
    def __init__(self, ctx, document, states, buckets):
        self.ctx = ctx
        self.doc = document
        self.states = states
        self.buckets = {bucket.id: bucket for bucket in buckets}
        self.balances = {
            row.bucket_id: row
            for row in StockBalance.objects.filter(
                organization=ctx.organization, bucket_id__in=self.buckets
            )
            .order_by("bucket_id")
            .select_for_update()
        }
        self.reservations = list(
            Reservation.objects.filter(
                organization=ctx.organization, bucket_id__in=self.buckets, remaining__gt=0
            )
            .order_by("id")
            .select_for_update()
        )
        self.movements = []
        self.extra_specs = []

    def _touch(self, bucket, quantity_delta, value_delta, line):
        assert_unfrozen(bucket.id, self.doc if self.doc.kind == "COUNT" else None)
        balance = self.balances[bucket.id]
        balance.quantity += quantity_delta
        if balance.quantity < balance.reserved or balance.quantity < 0:
            raise DomainError(
                "insufficient_stock",
                "Stock cannot become negative or consume another order's reservation.",
            )
        state = self.states[bucket.product_id]
        if bucket.valued:
            state.quantity += quantity_delta
            state.value_minor += value_delta
            if state.quantity < 0 or state.value_minor < state.impairment_minor:
                raise DomainError(
                    "invalid_valuation", "The movement would create a negative inventory value."
                )
            if state.quantity == 0 and state.value_minor != 0:
                raise DomainError(
                    "valuation_residual", "The final issue must clear the carrying value."
                )
            state.sequence += 1
            state.last_business_date = self.doc.business_date
        elif value_delta:
            raise DomainError(
                "nonvalued_bucket",
                "Damaged/inspection stock must not change the regular cost pool.",
            )
        self.movements.append((line, bucket, quantity_delta, value_delta, state.sequence))

    def receive(self, line, bucket, quantity, value):
        if quantity <= 0 or value < 0:
            raise DomainError("invalid_receipt", "Receipt quantity/cost is invalid.", 422)
        self._touch(bucket, quantity, value, line)

    def take(self, line, bucket, quantity, *, order_line=None, expense_code="COGS"):
        if quantity <= 0:
            raise DomainError("invalid_quantity", "Issue quantity must be positive.", 422)
        balance = self.balances[bucket.id]
        own = [
            reservation
            for reservation in self.reservations
            if order_line
            and reservation.order_line_id == order_line.id
            and reservation.bucket_id == bucket.id
            and reservation.expires_at > timezone.now()
        ]
        available = (
            balance.quantity - balance.reserved + sum((r.remaining for r in own), Decimal(0))
        )
        if quantity > available:
            raise DomainError("insufficient_stock", "Insufficient available stock.")
        consume = quantity
        for reservation in own:
            used = min(consume, reservation.remaining)
            if used:
                reservation.remaining -= used
                reservation.save(update_fields=["remaining"])
                balance.reserved -= used
                ReservationEvent.objects.create(
                    organization=self.ctx.organization,
                    reservation=reservation,
                    action="CONSUMED",
                    quantity=used,
                )
                consume -= used
        state = self.states[bucket.product_id]
        value = 0
        impairment = 0
        if bucket.valued:
            if state.quantity < quantity or state.quantity == 0:
                raise DomainError("insufficient_stock", "Insufficient valued stock.")
            value = (
                state.value_minor
                if quantity == state.quantity
                else rounded(Decimal(state.value_minor) * quantity / state.quantity)
            )
            impairment = (
                state.impairment_minor
                if quantity == state.quantity
                else rounded(Decimal(state.impairment_minor) * quantity / state.quantity)
            )
            state.impairment_minor -= impairment
            if impairment:
                self.extra_specs.extend([("IMPAIRMENT", impairment), (expense_code, -impairment)])
                from apps.inventory.models import InventoryValueAdjustment

                InventoryValueAdjustment.objects.create(
                    organization=self.ctx.organization,
                    document=self.doc,
                    product_id=bucket.product_id,
                    business_date=self.doc.business_date,
                    impairment_delta_minor=-impairment,
                    operands={"reason": "release_on_issue", "source_line_id": str(line.id)},
                )
        self._touch(bucket, -quantity, -value, line)
        return value, impairment

    def transfer(self, line, source, destination, quantity):
        if source.product_id != destination.product_id or source.valued != destination.valued:
            raise DomainError(
                "invalid_transfer", "A transfer must preserve product and valuation class."
            )
        if (
            quantity <= 0
            or quantity > self.balances[source.id].quantity - self.balances[source.id].reserved
        ):
            raise DomainError("insufficient_stock", "Insufficient unreserved transfer stock.")
        state = self.states[source.product_id]
        value = (
            rounded(Decimal(state.value_minor) * quantity / state.quantity)
            if source.valued and state.quantity
            else 0
        )
        # Transfer carries value between buckets without changing the organization-wide pool.
        assert_unfrozen(source.id)
        assert_unfrozen(destination.id)
        self.balances[source.id].quantity -= quantity
        self.balances[destination.id].quantity += quantity
        state.sequence += 1
        state.last_business_date = self.doc.business_date
        self.movements.extend(
            [
                (line, source, -quantity, -value, state.sequence),
                (line, destination, quantity, value, state.sequence),
            ]
        )
        return value

    def issue_fefo(self, line, candidates, quantity):
        selected = sorted(
            candidates,
            key=lambda bucket: (
                bucket.lot.expires_on is None,
                bucket.lot.expires_on or self.doc.business_date,
                str(bucket.id),
            ),
        )
        remaining = quantity
        total = 0
        impairment = 0
        allocations = []
        for bucket in selected:
            if bucket.lot.expires_on and bucket.lot.expires_on < self.doc.business_date:
                continue
            balance = self.balances[bucket.id]
            own = sum(
                (
                    r.remaining
                    for r in self.reservations
                    if line.origin_line_id
                    and r.order_line_id == line.origin_line_id
                    and r.bucket_id == bucket.id
                    and r.expires_at > timezone.now()
                ),
                Decimal(0),
            )
            available = balance.quantity - balance.reserved + own
            take = min(remaining, available)
            if take > 0:
                cost, release = self.take(line, bucket, take, order_line=line.origin_line)
                total += cost
                impairment += release
                allocations.append(
                    {
                        "bucket_id": str(bucket.id),
                        "lot": bucket.lot.code,
                        "quantity": str(take),
                        "cost_minor": cost,
                    }
                )
                remaining -= take
            if remaining == 0:
                break
        if remaining:
            raise DomainError("insufficient_stock", "Insufficient available, unexpired stock.")
        line.snapshot["allocations"] = allocations
        line.snapshot["cogs_minor"] = total - impairment
        return total, impairment

    def flush(self):
        for state in self.states.values():
            state.save(
                update_fields=[
                    "quantity",
                    "value_minor",
                    "impairment_minor",
                    "sequence",
                    "last_business_date",
                ]
            )
        for balance in self.balances.values():
            balance.save(update_fields=["quantity", "reserved"])
        if self.movements:
            movement = StockMovement.objects.create(
                organization=self.ctx.organization,
                document=self.doc,
                business_date=self.doc.business_date,
                event_key="posted",
            )
            StockMovementLine.objects.bulk_create(
                [
                    StockMovementLine(
                        organization=self.ctx.organization,
                        movement=movement,
                        source_line=line,
                        bucket=bucket,
                        quantity_delta=quantity,
                        value_delta_minor=value,
                        valuation_sequence=sequence,
                    )
                    for line, bucket, quantity, value, sequence in self.movements
                ]
            )


def freeze_count(ctx, document):
    lines = list(document.lines.select_related("product", "bucket"))
    if any(
        not line.bucket_id or not line.product_id or line.product.item_type != "STOCKED"
        for line in lines
    ):
        raise DomainError(
            "count_bucket_required", "Every count line must specify a stocked bucket.", 422
        )
    if len({line.bucket_id for line in lines}) != len(lines):
        raise DomainError(
            "duplicate_count_bucket", "A count may include each bucket only once.", 422
        )
    lock_valuations(ctx, {line.product_id for line in lines})
    balances = list(
        StockBalance.objects.filter(
            organization=ctx.organization, bucket_id__in=[line.bucket_id for line in lines]
        )
        .order_by("bucket_id")
        .select_for_update()
    )
    for balance in balances:
        assert_unfrozen(balance.bucket_id)
        CountFreeze.objects.create(
            organization=ctx.organization,
            document=document,
            bucket_id=balance.bucket_id,
            baseline_quantity=balance.quantity,
        )


@transaction.atomic
def reserve(ctx, order_line, bucket, quantity, expires_at):
    ctx.require("inventory.write")
    if order_line.document.kind != "SALES_ORDER" or order_line.document.status != "POSTED":
        raise DomainError("invalid_order", "Reserve against a posted sales order.", 422)
    if order_line.product_id != bucket.product_id or bucket.status != "SELLABLE":
        raise DomainError("invalid_bucket", "Choose a sellable bucket for this product.", 422)
    ctx.warehouse(bucket.location.warehouse_id)
    from apps.documents.models import Document

    Document.objects.filter(pk=order_line.document_id).select_for_update().get()
    lock_valuations(ctx, {bucket.product_id})
    balance = StockBalance.objects.select_for_update().get(bucket=bucket)
    assert_unfrozen(bucket.id)
    existing = sum(
        Reservation.objects.filter(order_line=order_line).values_list("remaining", flat=True),
        Decimal(0),
    )
    from apps.documents.services import remaining_quantity

    if (
        quantity <= 0
        or existing + quantity > remaining_quantity(order_line, "SALE")
        or quantity > balance.quantity - balance.reserved
    ):
        raise DomainError(
            "insufficient_stock", "Reservation exceeds availability or unfulfilled order quantity."
        )
    if (
        expires_at <= timezone.now()
        or bucket.lot.expires_on
        and bucket.lot.expires_on < timezone.localdate()
    ):
        raise DomainError("invalid_expiry", "The reservation or lot is expired.", 422)
    reservation = Reservation.objects.create(
        organization=ctx.organization,
        order_line=order_line,
        bucket=bucket,
        quantity=quantity,
        remaining=quantity,
        expires_at=expires_at,
    )
    balance.reserved += quantity
    balance.save(update_fields=["reserved"])
    ReservationEvent.objects.create(
        organization=ctx.organization, reservation=reservation, action="CREATED", quantity=quantity
    )
    record(ctx, "stock.reserved", reservation)
    return reservation


@transaction.atomic
def release_reservation(ctx, reservation_id, *, expired=False):
    reservation = (
        Reservation.objects.select_related("bucket", "bucket__location")
        .filter(pk=reservation_id, organization=ctx.organization)
        .first()
    )
    if reservation is None:
        raise DomainError("not_found", "Reservation not found.", 404)
    ctx.warehouse(reservation.bucket.location.warehouse_id)
    lock_valuations(ctx, {reservation.bucket.product_id})
    balance = StockBalance.objects.select_for_update().get(bucket_id=reservation.bucket_id)
    reservation = Reservation.objects.select_for_update().get(pk=reservation_id)
    if expired and reservation.expires_at > timezone.now():
        return reservation
    if reservation.remaining:
        quantity = reservation.remaining
        balance.reserved -= quantity
        balance.save(update_fields=["reserved"])
        reservation.remaining = 0
        reservation.save(update_fields=["remaining"])
        ReservationEvent.objects.create(
            organization=ctx.organization,
            reservation=reservation,
            action="EXPIRED" if expired else "RELEASED",
            quantity=quantity,
        )
        record(ctx, "stock.reservation_released", reservation)
    return reservation
