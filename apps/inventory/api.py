from uuid import UUID

from django.utils import timezone
from ninja import Path, Router

from apps.common.errors import DomainError
from apps.common.money import decimal_value
from apps.common.schemas import ReservationInput
from apps.documents.models import DocumentLine
from apps.inventory.models import StockBucket
from apps.inventory.services import release_reservation, reserve
from apps.organizations.access import context, scoped
from apps.organizations.api import mutate
from apps.reporting.queries import operational_report

router = Router(tags=["Inventory"])


@router.get("/stock/balances", response=dict)
def balances(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "inventory.read")
    return operational_report(ctx, "stock", timezone.localdate())


@router.post("/stock/reservations", response={200: dict, 201: dict, 202: dict})
def reservation(request, org_id: Path[UUID], data: ReservationInput):
    ctx = context(request, org_id, "inventory.write")

    def action():
        if timezone.is_naive(data.expires_at):
            raise DomainError(
                "timezone_required", "Reservation expiry must include its timezone offset.", 422
            )
        line = scoped(DocumentLine, ctx, data.order_line_id)
        bucket = scoped(StockBucket, ctx, data.bucket_id)
        row = reserve(
            ctx, line, bucket, decimal_value(data.quantity, allow_zero=False), data.expires_at
        )
        return {
            "id": str(row.id),
            "quantity": str(row.quantity),
            "remaining": str(row.remaining),
            "expires_at": row.expires_at.isoformat(),
        }

    return mutate(request, ctx, "stock.reserve", data.model_dump(), action)


@router.post(
    "/stock/reservations/{reservation_id}/release", response={200: dict, 201: dict, 202: dict}
)
def release(request, org_id: Path[UUID], reservation_id: UUID):
    ctx = context(request, org_id, "inventory.write")

    def action():
        row = release_reservation(ctx, reservation_id)
        return {"id": str(row.id), "remaining": str(row.remaining)}

    return mutate(request, ctx, "stock.release", {"id": reservation_id}, action)
