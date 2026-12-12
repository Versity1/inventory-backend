from datetime import timedelta

import pytest
from django.utils import timezone

from apps.integrations.models import OutboxEvent
from apps.integrations.tasks import drain
from apps.reporting.models import ReportRun

pytestmark = pytest.mark.django_db(transaction=True)


def test_unknown_outbox_event_retries_then_fails_explicitly(api):
    row = OutboxEvent.objects.create(
        organization_id=api.org_id,
        kind="unknown.event",
        key="unknown-test",
        available_at=timezone.now(),
        data={},
    )
    assert drain() == 1
    row.refresh_from_db()
    assert row.status == "PENDING" and row.attempts == 1
    assert row.error == "ValueError"
    OutboxEvent.objects.filter(pk=row.pk).update(attempts=9, available_at=timezone.now())
    assert drain() == 1
    row.refresh_from_db()
    assert row.status == "FAILED" and row.attempts == 10
    assert drain() == 0


def test_expired_final_worker_lease_does_not_leave_export_processing_forever(api):
    queued = api.call(
        "post",
        "report-runs",
        {
            "kind": "trial-balance",
            "as_of": "2026-12-01",
            "format": "csv",
        },
    ).json()
    event = OutboxEvent.objects.get(kind="report.generate")
    OutboxEvent.objects.filter(pk=event.pk).update(
        status="PROCESSING",
        attempts=10,
        available_at=timezone.now() - timedelta(minutes=1),
    )
    assert drain() == 0
    run = ReportRun.objects.get(pk=queued["id"])
    assert run.status == "FAILED" and run.error == "lease_exhausted"


def test_stale_failed_worker_cannot_overwrite_completed_export(api, monkeypatch):
    queued = api.call(
        "post",
        "report-runs",
        {
            "kind": "trial-balance",
            "as_of": "2026-12-01",
            "format": "csv",
        },
    ).json()
    event = OutboxEvent.objects.get(kind="report.generate")
    OutboxEvent.objects.filter(pk=event.pk).update(attempts=9)

    def superseded_worker(*args, **kwargs):
        OutboxEvent.objects.filter(pk=event.pk).update(status="DONE")
        ReportRun.objects.filter(pk=queued["id"]).update(status="COMPLETE")
        raise OSError("Synthetic stale worker failure")

    monkeypatch.setattr("apps.reporting.services.generate_report", superseded_worker)
    assert drain() == 1
    assert ReportRun.objects.get(pk=queued["id"]).status == "COMPLETE"
