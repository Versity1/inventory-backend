import base64
import csv
import hashlib
import io
import socket
import struct
import uuid
import zipfile
from decimal import Decimal
from html import escape
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from apps.common.commands import canonical
from apps.common.errors import DomainError


def private_path(relative):
    root = Path(settings.PRIVATE_MEDIA_ROOT).resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise DomainError("invalid_file_path", "Invalid private file reference.")
    return target


def store(relative, content):
    if settings.PRIVATE_STORAGE_BACKEND == "s3":
        import boto3

        if (
            not settings.S3_PRIVATE_BUCKET
            or relative.startswith("/")
            or ".." in Path(relative).parts
        ):
            raise DomainError(
                "private_storage_configuration",
                "Invalid private object storage configuration.",
                503,
            )
        options = (
            {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": settings.S3_KMS_KEY_ID}
            if settings.S3_KMS_KEY_ID
            else {"ServerSideEncryption": "AES256"}
        )
        digest = hashlib.sha256(content).hexdigest()
        boto3.client("s3").put_object(
            Bucket=settings.S3_PRIVATE_BUCKET,
            Key=relative,
            Body=content,
            ContentType="application/octet-stream",
            Metadata={"sha256": digest},
            **options,
        )
        return digest
    target = private_path(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
    temporary.write_bytes(content)
    temporary.replace(target)
    return hashlib.sha256(content).hexdigest()


def read_private(relative):
    if settings.PRIVATE_STORAGE_BACKEND == "s3":
        import boto3

        if (
            relative.startswith("/")
            or ".." in Path(relative).parts
            or not settings.S3_PRIVATE_BUCKET
        ):
            raise DomainError("invalid_file_path", "Invalid private object reference.")
        body = boto3.client("s3").get_object(Bucket=settings.S3_PRIVATE_BUCKET, Key=relative)[
            "Body"
        ]
        try:
            content = body.read(100 * 1024 * 1024 + 1)
        finally:
            body.close()
        if len(content) > 100 * 1024 * 1024:
            raise DomainError(
                "file_too_large", "Private download exceeds the supported limit.", 413
            )
        return content
    return private_path(relative).read_bytes()


def csv_bytes(report):
    rows = report.get("rows", [])
    fields = sorted({key for row in rows for key in row})
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        cleaned = {}
        for key in fields:
            value = row.get(key, "")
            if isinstance(value, (dict, list)):
                value = canonical(value)
            if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
                value = "'" + value
            cleaned[key] = value
        writer.writerow(cleaned)
    return output.getvalue().encode("utf-8-sig")


def pdf_bytes(title, report):
    output = io.BytesIO()
    styles = getSampleStyleSheet()
    rows = report.get("rows", [])
    fields = list(rows[0])[:8] if rows else []
    document = SimpleDocTemplate(
        output,
        pagesize=landscape(A4),
        rightMargin=24,
        leftMargin=24,
        topMargin=24,
        bottomMargin=24,
    )
    elements = [
        Paragraph(escape(title), styles["Title"]),
        Paragraph(
            escape(
                f"Currency: {report.get('currency', 'NGN')} | As of: {report.get('as_of', '')} | "
                f"Organization: {report.get('organization_id', '')}"
            ),
            styles["Normal"],
        ),
        Spacer(1, 12),
    ]
    if fields:
        cells = [[Paragraph(escape(str(key)), styles["Normal"]) for key in fields]]
        cells += [
            [Paragraph(escape(str(row.get(key, ""))), styles["Normal"]) for key in fields]
            for row in rows
        ]
        table = LongTable(
            cells, repeatRows=1, colWidths=[(landscape(A4)[0] - 48) / len(fields)] * len(fields)
        )
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5eaf1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        elements.append(table)
    else:
        elements.append(Paragraph("No rows for the selected period.", styles["Normal"]))
    document.build(elements)
    return output.getvalue()


def invoice_pdf(doc):
    if doc.status != "POSTED":
        raise DomainError("posted_document_required", "Only posted documents have official PDFs.")
    if doc.kind not in {"SALES_INVOICE", "SUPPLIER_INVOICE", "CREDIT_NOTE", "SUPPLIER_CREDIT"}:
        raise DomainError(
            "invoice_required",
            "Use an inventory report for stock documents; this endpoint renders invoices/credit notes.",
            422,
        )
    output = io.BytesIO()
    styles = getSampleStyleSheet()
    issuer = doc.snapshot.get("organization", {})
    party = doc.snapshot.get("party") or {}

    def money(value):
        return (
            f"{doc.currency} {Decimal(value) / (10**doc.currency_places):,.{doc.currency_places}f}"
        )

    def text(value):
        return Paragraph(escape(str(value)), styles["Normal"])

    elements = [
        Paragraph(escape(issuer.get("name", "Versity Stock")), styles["Title"]),
        text(issuer.get("address", "")),
        text(f"Tax registration: {issuer.get('tax_registration', '')}"),
        Spacer(1, 12),
        Paragraph(
            escape(f"{doc.kind.replace('_', ' ')}: {doc.number or doc.id}"), styles["Heading1"]
        ),
        text(
            f"Business date: {doc.business_date} | Due date: {doc.due_date or ''} | Reference: {doc.reference}"
        ),
        text(
            f"Party: {party.get('name', '')} | Tax registration: {party.get('tax_registration', '')}"
        ),
        text(party.get("address", "")),
        Spacer(1, 12),
    ]
    cells = [[text(value) for value in ["Description", "Quantity", "Net", "VAT", "Total"]]]
    for line in doc.lines.order_by("position"):
        cells.append(
            [
                text(line.description),
                text(str(line.quantity)),
                text(money(line.net_minor)),
                text(money(line.tax_minor)),
                text(money(line.gross_minor)),
            ]
        )
    cells.append(
        [
            text("TOTAL"),
            text(""),
            text(money(doc.net_minor)),
            text(money(doc.tax_minor)),
            text(money(doc.gross_minor)),
        ]
    )
    table = LongTable(cells, repeatRows=1, colWidths=[200, 55, 90, 85, 95])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5eaf1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey),
            ]
        )
    )
    elements.extend(
        [table, Spacer(1, 12), text(f"Discount included above: {money(doc.discount_minor)}")]
    )
    SimpleDocTemplate(output, pagesize=A4, leftMargin=35, rightMargin=35).build(elements)
    return output.getvalue()


def sign_manifest(content):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, utils

    digest = hashlib.sha256(content).digest()
    if settings.EVIDENCE_SIGNING_PROVIDER == "aws-kms" and settings.EVIDENCE_KMS_KEY_ID:
        import boto3

        client = boto3.client("kms")
        result = client.sign(
            KeyId=settings.EVIDENCE_KMS_KEY_ID,
            Message=digest,
            MessageType="DIGEST",
            SigningAlgorithm="RSASSA_PSS_SHA_256",
        )
        public_der = client.get_public_key(KeyId=result["KeyId"])["PublicKey"]
        signature, key_id = result["Signature"], result["KeyId"]
        public_key = serialization.load_der_public_key(public_der)
    elif settings.EVIDENCE_SIGNING_PROVIDER == "local-development" and settings.DEBUG:
        if not settings.EVIDENCE_LOCAL_KEY:
            raise DomainError(
                "signing_not_configured", "Configure a local development signing key.", 503
            )
        private = serialization.load_pem_private_key(
            Path(settings.EVIDENCE_LOCAL_KEY).read_bytes(), password=None
        )
        public_key = private.public_key()
        signature = private.sign(
            digest,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
            utils.Prehashed(hashes.SHA256()),
        )
        key_id = "local-development"
    else:
        raise DomainError(
            "signing_not_configured",
            "Configure the separately controlled evidence signing provider.",
            503,
        )
    public_pem = public_key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return {
        "algorithm": "RSASSA_PSS_SHA_256",
        "key_id": key_id,
        "signature_base64": base64.b64encode(signature).decode(),
        "public_key_pem": public_pem.decode(),
        "manifest_sha256": digest.hex(),
    }


def evidence_zip(files):
    manifest = {
        "version": 1,
        "generated_at": timezone.now().isoformat(),
        "files": {
            name: hashlib.sha256(content).hexdigest() for name, content in sorted(files.items())
        },
    }
    raw_manifest = canonical(manifest).encode()
    signature = sign_manifest(raw_manifest)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            archive.writestr(name, content)
        archive.writestr("manifest.json", raw_manifest)
        archive.writestr("signature.json", canonical(signature))
    return output.getvalue()


def clamav_scan(content):
    if not settings.CLAMAV_HOST:
        raise DomainError("scanner_unavailable", "The attachment scanner is not configured.", 503)
    with socket.create_connection(
        (settings.CLAMAV_HOST, settings.CLAMAV_PORT), timeout=15
    ) as client:
        client.sendall(b"zVERSION\0")
        version = client.recv(4096).rstrip(b"\0").decode("utf-8", errors="replace")
    if not version.startswith("ClamAV "):
        raise DomainError(
            "scanner_unavailable",
            "The scanner did not return a valid engine/signature version.",
            503,
        )
    # clamd VERSION includes signature build time; fail closed if no current timestamp is available.
    try:
        raw_date = version.split("/", 2)[2].strip()
        from datetime import UTC, datetime

        signature_date = datetime.strptime(raw_date, "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
    except (IndexError, ValueError):
        raise DomainError(
            "scanner_signatures_unknown", "Cannot verify scanner signature freshness.", 503
        ) from None
    if (timezone.now() - signature_date).total_seconds() > 72 * 3600:
        raise DomainError("scanner_signatures_stale", "Scanner signatures are stale.", 503)
    with socket.create_connection(
        (settings.CLAMAV_HOST, settings.CLAMAV_PORT), timeout=30
    ) as client:
        client.sendall(b"zINSTREAM\0")
        for offset in range(0, len(content), 65536):
            chunk = content[offset : offset + 65536]
            client.sendall(struct.pack("!I", len(chunk)) + chunk)
        client.sendall(struct.pack("!I", 0))
        reply = bytearray()
        while len(reply) < 8192:
            part = client.recv(4096)
            if not part:
                break
            reply.extend(part)
            if b"\0" in part:
                break
    result = bytes(reply).rstrip(b"\0").decode("utf-8", errors="replace")
    if result == "stream: OK":
        return {"clean": True, "engine": version, "checked_at": timezone.now().isoformat()}
    if result.endswith(" FOUND"):
        return {"clean": False, "engine": version, "checked_at": timezone.now().isoformat()}
    raise DomainError("scanner_error", "The scanner did not return a definitive verdict.", 503)
