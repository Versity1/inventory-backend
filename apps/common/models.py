import uuid

from django.db import models


class BaseModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class OrgModel(BaseModel):
    organization = models.ForeignKey("organizations.Organization", on_delete=models.PROTECT)

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="%(app_label)s_%(class)s_org_id"
            )
        ]


class ImmutableQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValueError("Posted ledger rows are immutable; insert a compensating event.")

    def delete(self):
        raise ValueError("Posted ledger rows cannot be deleted.")

    def bulk_update(self, *args, **kwargs):
        raise ValueError("Posted ledger rows cannot be updated.")


class ImmutableModel(OrgModel):
    objects = ImmutableQuerySet.as_manager()

    class Meta(OrgModel.Meta):
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Posted ledger rows are immutable.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Posted ledger rows cannot be deleted.")


class IdempotencyRecord(OrgModel):
    actor = models.ForeignKey("identity.User", on_delete=models.PROTECT)
    operation = models.CharField(max_length=100)
    key = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=64)
    response = models.JSONField(default=dict)
    response_status = models.PositiveSmallIntegerField(default=200)
    completed = models.BooleanField(default=False)

    class Meta(OrgModel.Meta):
        constraints = OrgModel.Meta.constraints + [
            models.UniqueConstraint(
                fields=["organization", "actor", "operation", "key"], name="idempotency_scope"
            )
        ]
