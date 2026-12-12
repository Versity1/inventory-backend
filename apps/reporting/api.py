import io
from datetime import date
from uuid import UUID

from django.http import FileResponse
from django.utils import timezone
from ninja import File, Path, Router
from ninja.files import UploadedFile

from apps.audit.models import AuditEvent
from apps.audit.services import record
from apps.common.errors import DomainError
from apps.common.schemas import ReportInput
from apps.documents.services import get_document
from apps.organizations.access import context, scoped
from apps.organizations.api import mutate
from apps.reporting.files import invoice_pdf, read_private
from apps.reporting.models import Attachment, ReportRun
from apps.reporting.queries import authorize_report
from apps.reporting.services import consistent_report, request_report, upload_attachment

router = Router(tags=["Reports and private files"])


@router.get("/reports/{kind}", response=dict)
def reports(request, org_id: Path[UUID], kind: str, as_of: date, starts_on: date | None = None):
    ctx = context(request, org_id, "reports.read")
    return consistent_report(ctx, kind, as_of, starts_on)


@router.post("/report-runs", response={200: dict, 201: dict, 202: dict})
def export(request, org_id: Path[UUID], data: ReportInput):
    ctx = context(request, org_id, "reports.read")
    authorize_report(ctx, data.kind, evidence=data.format == "evidence")

    def action():
        row = request_report(ctx, data)
        return {"id": str(row.id), "status": row.status, "expires_at": row.expires_at.isoformat()}

    return mutate(request, ctx, "reports.request", data.model_dump(), action)


@router.get("/report-runs/{run_id}", response=dict)
def export_status(request, org_id: Path[UUID], run_id: UUID):
    ctx = context(request, org_id, "reports.read")
    row = scoped(ReportRun, ctx, run_id)
    authorize_report(ctx, row.kind, evidence=row.parameters.get("format") == "evidence")
    return {
        "id": str(row.id),
        "kind": row.kind,
        "status": row.status,
        "checksum": row.checksum,
        "error": row.error,
        "expires_at": row.expires_at.isoformat(),
    }


@router.get("/report-runs/{run_id}/download", response=None)
def export_download(request, org_id: Path[UUID], run_id: UUID):
    ctx = context(request, org_id, "reports.read")
    row = scoped(ReportRun, ctx, run_id)
    authorize_report(ctx, row.kind, evidence=row.parameters.get("format") == "evidence")
    if row.status != "COMPLETE" or row.expires_at <= timezone.now():
        raise DomainError("export_unavailable", "The export is incomplete or expired.", 404)
    record(ctx, "report.downloaded", row)
    import hashlib
    from pathlib import Path as FilePath

    content = read_private(row.file_path)
    if hashlib.sha256(content).hexdigest() != row.checksum:
        raise DomainError("export_checksum", "The stored export failed its integrity check.", 503)
    response = FileResponse(
        io.BytesIO(content),
        as_attachment=True,
        filename=f"{row.kind}-{row.id}{FilePath(row.file_path).suffix}",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@router.get("/documents/{document_id}/pdf", response=None)
def document_pdf(request, org_id: Path[UUID], document_id: UUID):
    ctx = context(request, org_id, "documents.read")
    doc = get_document(ctx, document_id)
    response = FileResponse(
        io.BytesIO(invoice_pdf(doc)), as_attachment=True, filename=f"{doc.number or doc.id}.pdf"
    )
    response["Cache-Control"] = "private, no-store"
    return response


@router.post("/documents/{document_id}/attachments", response={200: dict, 201: dict, 202: dict})
def attachment(request, org_id: Path[UUID], document_id: UUID, file: File[UploadedFile]):
    ctx = context(request, org_id, "attachments.write")
    get_document(ctx, document_id)
    # File contents join the request hash; only a digest is retained in the idempotency row.
    import hashlib

    if not 0 < file.size <= 10 * 1024 * 1024:
        raise DomainError("invalid_upload_size", "Attachments must contain 1 byte to 10 MB.", 422)
    checksum = hashlib.sha256(file.read()).hexdigest()
    file.seek(0)
    return mutate(
        request,
        ctx,
        "attachments.upload",
        {"document_id": document_id, "checksum": checksum},
        lambda: {
            "id": str((row := upload_attachment(ctx, document_id, file)).id),
            "status": row.status,
        },
    )


@router.get("/attachments/{attachment_id}", response=dict)
def attachment_status(request, org_id: Path[UUID], attachment_id: UUID):
    ctx = context(request, org_id, "documents.read")
    row = scoped(Attachment, ctx, attachment_id)
    get_document(ctx, row.document_id)
    return {
        "id": str(row.id),
        "status": row.status,
        "checksum": row.checksum,
        "scan_evidence": row.scan_evidence,
    }


@router.get("/attachments/{attachment_id}/download", response=None)
def attachment_download(request, org_id: Path[UUID], attachment_id: UUID):
    ctx = context(request, org_id, "documents.read")
    row = scoped(Attachment, ctx, attachment_id)
    get_document(ctx, row.document_id)
    if row.status != "CLEAN":
        raise DomainError(
            "attachment_quarantined", "Only clean-scanned attachments can be downloaded.", 403
        )
    import hashlib

    content = read_private(row.file_path)
    if hashlib.sha256(content).hexdigest() != row.checksum:
        raise DomainError(
            "attachment_checksum", "The stored attachment failed its integrity check.", 503
        )
    response = FileResponse(
        io.BytesIO(content),
        content_type=row.mime_type,
        as_attachment=True,
        filename=row.original_name,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@router.get("/audit-events", response=dict)
def audit(request, org_id: Path[UUID], limit: int = 50, offset: int = 0):
    ctx = context(request, org_id, "audit.read")
    if not 1 <= limit <= 100 or not 0 <= offset <= 100000:
        raise DomainError("invalid_page", "Invalid pagination.", 422)
    query = AuditEvent.objects.filter(organization=ctx.organization).order_by("-created_at", "id")
    return {
        "total": query.count(),
        "items": [
            {
                "id": str(row.id),
                "action": row.action,
                "object_id": row.object_id,
                "actor_id": str(row.actor_id) if row.actor_id else None,
                "created_at": row.created_at.isoformat(),
                "reason": row.reason,
                "request_id": row.request_id,
                "data": row.data,
            }
            for row in query[offset : offset + limit]
        ],
    }
