from django.conf import settings
from django.db import models

from apps.common.models import OrgModel


class ReportRun(OrgModel):
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=60)
    parameters = models.JSONField(default=dict)
    status = models.CharField(max_length=12, default="PENDING")
    file_path = models.CharField(max_length=250, blank=True)
    checksum = models.CharField(max_length=64, blank=True)
    error = models.CharField(max_length=250, blank=True)
    expires_at = models.DateTimeField()


class Attachment(OrgModel):
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    original_name = models.CharField(max_length=200)
    file_path = models.CharField(max_length=250)
    mime_type = models.CharField(max_length=80)
    size = models.PositiveIntegerField()
    checksum = models.CharField(max_length=64)
    status = models.CharField(max_length=12, default="QUARANTINE")
    scan_evidence = models.JSONField(default=dict)
