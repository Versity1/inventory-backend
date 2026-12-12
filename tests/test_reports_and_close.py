import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa, utils
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from pypdf import PdfReader

from apps.accounting.models import AccountingPeriod, FiscalYear
from apps.integrations.models import OutboxEvent
from apps.integrations.tasks import drain
from apps.organizations.access import Context
from apps.organizations.models import Membership
from apps.reporting.files import csv_bytes, evidence_zip
from apps.reporting.models import Attachment, ReportRun
from apps.reporting.queries import aging
from tests.conftest import stock_line

pytestmark = pytest.mark.django_db(transaction=True)


def test_posted_invoice_pdf_uses_frozen_issuer_and_money(received):
    api, receipt = received
    sale = api.post(api.doc("sales-invoices", [stock_line(api, "2")], party_id=api.customer["id"]))
    response = api.client.get(f"/api/v1/orgs/{api.org_id}/documents/{sale['id']}/pdf")
    assert response.status_code == 200
    pdf = b"".join(response.streaming_content)
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "Test Trading Ltd" in text
    assert "NGN 322.50" in text
    assert "TEST-REGISTRATION" in text
    assert sale["number"] in text


def test_csv_export_job_is_private_complete_and_checksummed(received, settings, tmp_path):
    api, receipt = received
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    queued = api.call(
        "post",
        "report-runs",
        {
            "kind": "inventory-valuation",
            "as_of": "2026-12-01",
            "format": "csv",
        },
    ).json()
    drain()
    run = ReportRun.objects.get(pk=queued["id"])
    assert run.status == "COMPLETE", run.error
    response = api.client.get(f"/api/v1/orgs/{api.org_id}/report-runs/{run.id}/download")
    assert response.status_code == 200
    data = b"".join(response.streaming_content)
    assert hashlib.sha256(data).hexdigest() == run.checksum
    assert b"WIDGET" in data
    assert response["Cache-Control"] == "private, no-store"


def test_csv_formula_injection_is_neutralized():
    content = csv_bytes({"rows": [{"name": '=HYPERLINK("bad")', "minor": -100}]}).decode(
        "utf-8-sig"
    )
    assert "'=HYPERLINK" in content
    assert "-100" in content


def test_signed_evidence_manifest_verifies_and_detects_changes(settings, tmp_path):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_file = tmp_path / "signing.pem"
    key_file.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    settings.DEBUG = True
    settings.EVIDENCE_SIGNING_PROVIDER = "local-development"
    settings.EVIDENCE_LOCAL_KEY = str(key_file)
    content = evidence_zip({"data.json": b'{"amount":100}'})
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        manifest = archive.read("manifest.json")
        metadata = json.loads(archive.read("signature.json"))
        import base64

        private.public_key().verify(
            base64.b64decode(metadata["signature_base64"]),
            hashlib.sha256(manifest).digest(),
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
            utils.Prehashed(hashes.SHA256()),
        )
        assert (
            json.loads(manifest)["files"]["data.json"]
            == hashlib.sha256(archive.read("data.json")).hexdigest()
        )


def test_scan_failure_keeps_attachment_quarantined(received, settings, tmp_path, monkeypatch):
    api, receipt = received
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    file = SimpleUploadedFile(
        "proof.pdf", b"%PDF-1.4\nsome test bytes", content_type="application/pdf"
    )
    response = api.client.post(
        f"/api/v1/orgs/{api.org_id}/documents/{receipt['id']}/attachments",
        data={"file": file},
        HTTP_X_CSRFTOKEN=api.token,
        HTTP_IDEMPOTENCY_KEY="upload-proof",
    )
    assert response.status_code == 200, response.content
    attachment = Attachment.objects.get(pk=response.json()["id"])

    def unavailable(content):
        raise OSError("Scanner is offline")

    monkeypatch.setattr("apps.reporting.services.clamav_scan", unavailable)
    drain()
    attachment.refresh_from_db()
    assert attachment.status == "QUARANTINE"
    assert (
        api.client.get(
            f"/api/v1/orgs/{api.org_id}/attachments/{attachment.id}/download"
        ).status_code
        == 403
    )
    monkeypatch.setattr(
        "apps.reporting.services.clamav_scan",
        lambda content: {"clean": True, "engine": "test-engine/current-signatures"},
    )
    OutboxEvent.objects.filter(kind="attachment.scan").update(
        available_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    drain()
    attachment.refresh_from_db()
    assert attachment.status == "CLEAN"


def test_period_close_and_fiscal_transfer_preserve_balanced_equity(received, monkeypatch):
    api, receipt = received
    monkeypatch.setattr(
        "django.utils.timezone.localdate", lambda *args, **kwargs: datetime(2027, 1, 2).date()
    )
    api.post(api.doc("sales-invoices", [stock_line(api, "1")], party_id=api.customer["id"]))
    for period in AccountingPeriod.objects.filter(
        organization_id=api.org_id, adjustment=False
    ).order_by("starts_on"):
        request = api.call(
            "post", f"periods/{period.id}/close", {"reason": "Controls checked; close month"}
        ).json()
        api.post(request)
    year = FiscalYear.objects.get(organization_id=api.org_id)
    close = api.call(
        "post", f"fiscal-years/{year.id}/close", {"reason": "Annual accounts reviewed"}
    ).json()
    api.post(close)
    result = api.call("get", "reports/balance-sheet", {"as_of": "2026-12-31"}).json()
    assert result["balanced"]
    assert result["unclosed_earnings_minor"] == 0
    income = api.call("get", "reports/profit-and-loss", {"as_of": "2026-12-31"}).json()
    assert income["profit_minor"] == 5000
    reopen = api.call(
        "post",
        f"fiscal-years/{year.id}/reopen",
        {"reason": "Approved correction and reclose required"},
    ).json()
    api.post(reopen)
    result = api.call("get", "reports/balance-sheet", {"as_of": "2026-12-31"}).json()
    assert result["balanced"]
    assert result["unclosed_earnings_minor"] == 5000


def test_receivables_aging_query_count_does_not_grow_per_invoice(received):
    api, receipt = received
    for _unused in range(3):
        api.post(api.doc("sales-invoices", [stock_line(api, "1")], party_id=api.customer["id"]))
    membership = Membership.objects.select_related("user", "role", "organization").get(
        organization_id=api.org_id
    )
    ctx = Context(membership.organization, membership.user, membership)
    with CaptureQueriesContext(connection) as captured:
        result = aging(ctx, datetime(2026, 12, 31).date())
    assert len(result["rows"]) == 3
    assert len(captured) <= 4
