from collections import Counter

from django.db import IntegrityError, connection, transaction
from pydantic import ValidationError

from apps.accounting.services import create_journal, create_open_item
from apps.audit.models import AuditEvent
from apps.audit.services import record
from apps.common.commands import fingerprint
from apps.common.errors import DomainError
from apps.common.schemas import DocumentInput, ManualJournalInput, OpeningItemInput
from apps.documents.services import create_document
from apps.organizations.models import Organization


def opening_import(ctx, data):
    ctx.require("accounting.write")
    ctx.require("documents.write")
    # NO KEY UPDATE serializes import manifests without blocking organization FK key-share locks.
    Organization.objects.select_for_update(no_key=connection.vendor == "postgresql").get(
        pk=ctx.organization.id
    )
    checksum = fingerprint([entry.model_dump() for entry in data.entries])
    existing = AuditEvent.objects.filter(
        organization=ctx.organization,
        action="opening_import.created",
        object_id=str(data.batch_id),
    ).first()
    if existing:
        if existing.data["checksum"] != checksum:
            raise DomainError(
                "import_batch_conflict", "This batch ID belongs to different source data."
            )
        return existing.data["summary"]
    total_lines = sum(
        len(item.data.get("lines", [])) if isinstance(item.data, dict) else 0
        for item in data.entries
    )
    if total_lines > 1000:
        raise DomainError(
            "import_too_large", "Submit at most 1,000 draft lines per reviewable import batch.", 422
        )
    errors, documents = [], []
    with transaction.atomic():
        for index, item in enumerate(data.entries, 1):
            try:
                with transaction.atomic():
                    if item.kind == "STOCK":
                        document = create_document(
                            ctx, "OPENING", DocumentInput.model_validate(item.data)
                        )
                    elif item.kind in {"AR", "AP"}:
                        payload = {
                            **item.data,
                            "kind": "OPENING_AR" if item.kind == "AR" else "OPENING_AP",
                        }
                        document = create_open_item(ctx, OpeningItemInput.model_validate(payload))
                    else:
                        document = create_journal(
                            ctx, ManualJournalInput.model_validate(item.data), opening=True
                        )
                    documents.append(str(document.id))
            except ValidationError as exc:
                errors.append(
                    {
                        "row": index,
                        "code": "validation_error",
                        "fields": [
                            {"field": ".".join(map(str, error["loc"])), "message": error["msg"]}
                            for error in exc.errors()
                        ],
                    }
                )
            except DomainError as exc:
                errors.append({"row": index, "code": exc.code, "message": exc.message})
            except IntegrityError:
                errors.append(
                    {
                        "row": index,
                        "code": "database_conflict",
                        "message": "A reference or uniqueness constraint failed.",
                    }
                )
        if data.dry_run or errors:
            transaction.set_rollback(True)
    if errors and not data.dry_run:
        raise DomainError(
            "import_validation_failed", "No import rows were committed.", 422, {"rows": errors}
        )
    summary = {
        "batch_id": str(data.batch_id),
        "checksum": checksum,
        "dry_run": data.dry_run,
        "valid": not errors,
        "errors": errors,
        "entry_count": len(data.entries),
        "kinds": dict(Counter(item.kind for item in data.entries)),
        "document_ids": [] if data.dry_run else documents,
        "approval_required": True,
    }
    if not data.dry_run:
        record(
            ctx,
            "opening_import.created",
            data.batch_id,
            data={
                "checksum": checksum,
                "summary": summary,
                "source": [item.model_dump(mode="json") for item in data.entries],
            },
        )
    return summary
