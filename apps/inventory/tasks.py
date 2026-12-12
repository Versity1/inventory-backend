from types import SimpleNamespace

from celery import shared_task
from django.utils import timezone

from apps.inventory.models import Reservation
from apps.inventory.services import release_reservation
from apps.organizations.access import Context


@shared_task
def expire_reservations():
    rows = Reservation.objects.filter(
        remaining__gt=0, expires_at__lte=timezone.now()
    ).select_related("organization")[:1000]
    count = 0
    for row in rows:
        ctx = Context(
            row.organization,
            None,
            SimpleNamespace(role=SimpleNamespace(permissions=["*"])),
            request_id="reservation-expiry-worker",
        )
        release_reservation(ctx, row.id, expired=True)
        count += 1
    return count
