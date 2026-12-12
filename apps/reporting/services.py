import hashlib
import json
import uuid
from datetime import date, timedelta

from django.db import connection, transaction
from django.utils import timezone

from apps.audit.services import record
from apps.common.commands import canonical
from apps.common.errors import DomainError
from apps.documents.services import get_document, serialize
from apps.integrations.models import OutboxEvent
from apps.organizations.access import Context
from apps.organizations.models import Membership
from apps.reporting.files import (
    clamav_scan,
    csv_bytes,
    evidence_zip,
    pdf_bytes,
    read_private,
    store,
)
from apps.reporting.models import Attachment, ReportRun
from apps.reporting.queries import authorize_report, report

REPORT_KINDS = {
    "trial-balance",
    "inventory-valuation",
    "balance-sheet",
    "profit-and-loss",
    "receivables-aging",
    "payables-aging",
    "tax-register",
    "reconciliation",
    "general-ledger",
    "stock",
    "low-stock",
    "expiry",
    "reservations",
    "sales",
    "purchases",
    "returns",
    "grni",
    "adjustments",
    "transfers",
    "audit",
    "self-approvals",
    "bank-reconciliation",
}


def request_report(ctx, data):
    authorize_report(ctx, data.kind, evidence=data.format == "evidence")
    if data.kind not in REPORT_KINDS:
        raise DomainError("unknown_report", "Unknown report kind.", 422)
    if data.format == "evidence":
        ctx.require("audit.read")
    row = ReportRun.objects.create(
        organization=ctx.organization,
        requested_by=ctx.user,
        kind=data.kind,
        parameters=json.loads(canonical(data.model_dump())),
        expires_at=timezone.now() + timedelta(days=7),
    )
    OutboxEvent.objects.create(
        organization=ctx.organization,
        kind="report.generate",
        key=str(row.id),
        data={"report_id": str(row.id)},
        available_at=timezone.now(),
    )
    record(ctx, "report.requested", row, data={"kind": row.kind, "format": data.format})
    return row


def consistent_report(ctx, kind, as_of, starts_on=None):
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return report(ctx, kind, as_of=as_of, starts_on=starts_on)


def generate_report(report_id, *, organization_id, lease=None):
    row = ReportRun.objects.select_related("organization", "requested_by").get(
        pk=report_id, organization_id=organization_id
    )
    if row.status == "COMPLETE":
        return
    membership = (
        Membership.objects.select_related("role")
        .filter(
            organization=row.organization, user=row.requested_by, active=True, user__is_active=True
        )
        .first()
    )
    if membership is None:
        raise DomainError("access_revoked", "Report requester's access has been revoked.", 403)
    ctx = Context(row.organization, row.requested_by, membership)
    params = row.parameters
    cutoff = date.fromisoformat(params["as_of"])
    start = date.fromisoformat(params["starts_on"]) if params.get("starts_on") else None
    extension = params["format"]
    if extension == "csv":
        content = csv_bytes(consistent_report(ctx, row.kind, cutoff, start))
    elif extension == "pdf":
        content = pdf_bytes(
            f"Versity Stock | {row.kind}", consistent_report(ctx, row.kind, cutoff, start)
        )
    else:
        ctx.require("audit.read")
        # A single evidence snapshot includes sources, approvals, audit and control reports.
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            from apps.audit.models import AuditEvent
            from apps.documents.models import Approval, Document

            data = report(ctx, row.kind, as_of=cutoff, starts_on=start)
            documents = (
                Document.objects.filter(
                    organization=ctx.organization, status="POSTED", business_date__lte=cutoff
                )
                .prefetch_related("lines")
                .order_by("id")
            )
            if documents.count() > 10000:
                raise DomainError(
                    "evidence_too_large", "Narrow the evidence scope before export.", 422
                )
            files = {
                "requested-report.json": canonical(data).encode(),
                "controls.json": canonical(report(ctx, "reconciliation", as_of=cutoff)).encode(),
                "documents.json": canonical([serialize(doc) for doc in documents]).encode(),
                "approvals.json": canonical(
                    [
                        {
                            "document_id": str(approval.document_id),
                            "actor_id": str(approval.actor_id),
                            "self_approved": approval.self_approved,
                            "policy": approval.policy_snapshot,
                            "reason": approval.reason,
                        }
                        for approval in Approval.objects.filter(organization=ctx.organization)
                    ]
                ).encode(),
                "audit.json": canonical(
                    [
                        {
                            "id": str(event.id),
                            "action": event.action,
                            "object_id": event.object_id,
                            "actor_id": str(event.actor_id) if event.actor_id else None,
                            "created_at": event.created_at,
                            "request_id": event.request_id,
                            "reason": event.reason,
                            "data": event.data,
                        }
                        for event in AuditEvent.objects.filter(
                            organization=ctx.organization
                        ).order_by("created_at", "id")
                    ]
                ).encode(),
            }
        content = evidence_zip(files)
        extension = "zip"
    # Each attempt writes a distinct object. A stale worker cannot overwrite a newer artifact.
    relative = f"exports/{row.organization_id}/{row.id}-{uuid.uuid4().hex}.{extension}"
    checksum = store(relative, content)
    with transaction.atomic():
        if lease:
            event = OutboxEvent.objects.select_for_update().get(pk=lease[0])
            if event.attempts != lease[1] or event.status != "PROCESSING":
                return
        ReportRun.objects.filter(pk=row.id).update(
            status="COMPLETE", file_path=relative, checksum=checksum, error=""
        )


def upload_attachment(ctx, document_id, uploaded):
    ctx.require("attachments.write")
    doc = get_document(ctx, document_id)
    content = uploaded.read(10 * 1024 * 1024 + 1)
    if len(content) > 10 * 1024 * 1024 or not content:
        raise DomainError("invalid_upload_size", "Attachments must contain 1 byte to 10 MB.", 422)
    mime = None
    if content.startswith(b"%PDF-"):
        mime = "application/pdf"
    elif content.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif content.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    if mime is None or uploaded.content_type != mime:
        raise DomainError(
            "unsupported_file",
            "Upload a PDF, JPEG, or PNG with matching MIME type and magic bytes.",
            422,
        )
    attachment_id = uuid.uuid4()
    relative = f"quarantine/{ctx.organization.id}/{attachment_id}.bin"
    checksum = store(relative, content)
    row = Attachment.objects.create(
        id=attachment_id,
        organization=ctx.organization,
        document=doc,
        uploaded_by=ctx.user,
        original_name=uploaded.name[:200],
        file_path=relative,
        mime_type=mime,
        size=len(content),
        checksum=checksum,
    )
    OutboxEvent.objects.create(
        organization=ctx.organization,
        kind="attachment.scan",
        key=str(row.id),
        data={"attachment_id": str(row.id)},
        available_at=timezone.now(),
    )
    record(ctx, "attachment.quarantined", row, data={"checksum": checksum})
    return row


def scan_attachment(attachment_id, *, organization_id, lease=None):
    row = Attachment.objects.get(pk=attachment_id, organization_id=organization_id)
    if row.status in {"CLEAN", "REJECTED"}:
        return
    content = read_private(row.file_path)
    if hashlib.sha256(content).hexdigest() != row.checksum:
        raise DomainError("attachment_checksum", "Quarantined file checksum changed.")
    verdict = clamav_scan(content)
    with transaction.atomic():
        if lease:
            event = OutboxEvent.objects.select_for_update().get(pk=lease[0])
            if event.attempts != lease[1] or event.status != "PROCESSING":
                return
        Attachment.objects.filter(pk=row.pk).update(
            status="CLEAN" if verdict["clean"] else "REJECTED", scan_evidence=verdict
        )
