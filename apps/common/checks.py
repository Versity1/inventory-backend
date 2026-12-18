import os

from django.conf import settings
from django.core.checks import Error, Tags, register
from django.db import connection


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
    if connection.vendor == "sqlite":
        return True
    return False
