import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models

from apps.common.models import BaseModel


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)


class LoginAttempt(BaseModel):
    fingerprint = models.CharField(max_length=64, db_index=True)
    succeeded = models.BooleanField(default=False)
