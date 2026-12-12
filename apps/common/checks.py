import os

from django.apps import apps
from django.conf import settings
from django.core.checks import Error, Tags, register
from django.db import connection

from apps.common.db_integrity import IMMUTABLE_TABLES, _foreign_keys


@register(Tags.security, deploy=True)
def production_services(app_configs, **kwargs):
    if settings.DEPLOYMENT_ENV != "production":
        return []
    errors = []
    if settings.PRIVATE_STORAGE_BACKEND != "s3" or not settings.S3_PRIVATE_BUCKET:
        errors.append(
            Error("Configure private S3 object storage for production.", id="versity.E001")
        )
    if not settings.CLAMAV_HOST:
        errors.append(Error("Configure the private ClamAV scanning service.", id="versity.E002"))
    if settings.EVIDENCE_SIGNING_PROVIDER != "aws-kms" or not settings.EVIDENCE_KMS_KEY_ID:
        errors.append(
            Error(
                "Configure the separately controlled evidence-signing KMS key.", id="versity.E003"
            )
        )
    if not os.getenv("SMTP_HOST"):
        errors.append(Error("Configure SMTP for production password recovery.", id="versity.E004"))
    return errors


def database_integrity_ready():
    if settings.DEPLOYMENT_ENV != "production":
        return True
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolsuper,rolcreaterole,rolcreatedb FROM pg_roles WHERE rolname=current_user"
        )
        if any(cursor.fetchone()):
            return False
        cursor.execute(
            "SELECT 1 FROM pg_tables WHERE schemaname='public' AND tableowner=current_user LIMIT 1"
        )
        if cursor.fetchone():
            return False
        for table in IMMUTABLE_TABLES:
            cursor.execute(
                "SELECT has_table_privilege(current_user,%s,'UPDATE,DELETE,TRUNCATE')", [table]
            )
            if cursor.fetchone()[0]:
                return False
            cursor.execute(
                "SELECT 1 FROM pg_trigger WHERE tgrelid=%s::regclass AND tgname='versity_no_mutation' AND tgenabled<>'D'",
                [table],
            )
            if not cursor.fetchone():
                return False
        for table, trigger in [
            ("accounting_journalline", "versity_same_transaction"),
            ("accounting_journalentry", "versity_journal_complete"),
            ("documents_document", "versity_guard"),
        ]:
            cursor.execute(
                "SELECT 1 FROM pg_trigger WHERE tgrelid=%s::regclass AND tgname=%s AND tgenabled<>'D'",
                [table, trigger],
            )
            if not cursor.fetchone():
                return False
        expected = {name for table, column, target, name in _foreign_keys(apps)}
        cursor.execute("SELECT conname FROM pg_constraint WHERE conname LIKE %s", ["tenant_%"])
        if not expected <= {row[0] for row in cursor.fetchall()}:
            return False
    return True
