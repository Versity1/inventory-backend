from django.db import models

from apps.common.models import OrgModel


class OutboxEvent(OrgModel):
    kind = models.CharField(max_length=80)
    key = models.CharField(max_length=150)
    data = models.JSONField(default=dict)
    status = models.CharField(max_length=12, default="PENDING")
    attempts = models.PositiveIntegerField(default=0)
    available_at = models.DateTimeField()
    error = models.CharField(max_length=250, blank=True)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(fields=["organization", "kind", "key"], name="outbox_event_key")
        ]
