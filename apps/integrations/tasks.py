import logging
from datetime import timedelta

from celery import shared_task
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.integrations.models import OutboxEvent


def drain(limit=100):
    exhausted = OutboxEvent.objects.filter(
        status="PROCESSING", attempts__gte=10, available_at__lte=timezone.now()
    )
    for event in exhausted:
        changed = OutboxEvent.objects.filter(
            pk=event.pk,
            status="PROCESSING",
            attempts=event.attempts,
            available_at__lte=timezone.now(),
        ).update(status="FAILED", error="lease_exhausted")
        if changed and event.kind == "report.generate":
            from apps.reporting.models import ReportRun

            ReportRun.objects.filter(
                pk=event.data["report_id"], organization_id=event.organization_id
            ).exclude(status="COMPLETE").update(status="FAILED", error="lease_exhausted")
    processed = 0
    for _unused in range(limit):
        with transaction.atomic():
            now = timezone.now()
            query = OutboxEvent.objects.filter(
                Q(status="PENDING") | Q(status="PROCESSING"),
                available_at__lte=now,
                attempts__lt=10,
            ).order_by("available_at", "id")
            query = (
                query.select_for_update(skip_locked=True)
                if connection.vendor == "postgresql"
                else query.select_for_update()
            )
            row = query.first()
            if row is None:
                break
            row.status = "PROCESSING"
            row.attempts += 1
            row.available_at = now + timedelta(minutes=10)
            row.save(update_fields=["status", "attempts", "available_at"])
        try:
            if row.kind == "report.generate":
                from apps.reporting.services import generate_report

                generate_report(
                    row.data["report_id"],
                    organization_id=row.organization_id,
                    lease=(row.id, row.attempts),
                )
            elif row.kind == "attachment.scan":
                from apps.reporting.services import scan_attachment

                scan_attachment(
                    row.data["attachment_id"],
                    organization_id=row.organization_id,
                    lease=(row.id, row.attempts),
                )
            elif row.kind != "document.posted":
                raise ValueError("Unknown outbox event kind")
        except Exception as exc:
            code = getattr(exc, "code", type(exc).__name__)
            # Sanitized error metadata; no untrusted payloads or credentials in queue errors.
            status = "FAILED" if row.attempts >= 10 else "PENDING"
            changed = OutboxEvent.objects.filter(
                pk=row.pk, attempts=row.attempts, status="PROCESSING"
            ).update(
                status=status,
                error=code[:250],
                available_at=timezone.now() + timedelta(seconds=min(30 * 2**row.attempts, 3600)),
            )
            if changed and row.kind == "report.generate" and status == "FAILED":
                from apps.reporting.models import ReportRun

                ReportRun.objects.filter(
                    pk=row.data["report_id"], organization_id=row.organization_id
                ).exclude(status="COMPLETE").update(status="FAILED", error=code[:250])
            logging.getLogger("versity.outbox").warning(
                "outbox_retry event=%s code=%s", row.id, code
            )
        else:
            OutboxEvent.objects.filter(
                pk=row.pk, attempts=row.attempts, status="PROCESSING"
            ).update(status="DONE", error="")
        processed += 1
    return processed


@shared_task
def drain_outbox():
    return drain()
