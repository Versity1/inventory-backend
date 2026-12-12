from django.conf import settings
from django.db import models

from apps.common.models import ImmutableModel


class AuditEvent(ImmutableModel):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    action = models.CharField(max_length=100)
    object_id = models.CharField(max_length=100)
    request_id = models.CharField(max_length=64, blank=True)
    business_date = models.DateField(null=True)
    reason = models.TextField(blank=True)
    data = models.JSONField(default=dict)

    class Meta(ImmutableModel.Meta):
        constraints = ImmutableModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["organization", "action", "object_id"],
                condition=models.Q(action="opening_import.created"),
                name="opening_import_batch_once",
            )
        ]
