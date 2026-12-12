import hashlib
import hmac
import json
import re
import time
import uuid
from decimal import localcontext

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from apps.common.errors import DomainError
from apps.common.models import IdempotencyRecord


def canonical(value):
    return json.dumps(value, cls=DjangoJSONEncoder, sort_keys=True, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _idempotency_row(ctx, operation, key, request_hash):
    filters = dict(organization=ctx.organization, actor=ctx.user, operation=operation, key=key)
    if connection.vendor == "postgresql":
        table = connection.ops.quote_name(IdempotencyRecord._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} "
                "(id, created_at, organization_id, actor_id, operation, key, request_hash, response, response_status, completed) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,200,FALSE) "
                "ON CONFLICT ON CONSTRAINT idempotency_scope DO NOTHING",
                [
                    uuid.uuid4(),
                    timezone.now(),
                    ctx.organization.id,
                    ctx.user.id,
                    operation,
                    key,
                    request_hash,
                    "{}",
                ],
            )
    else:
        # Django protects get_or_create's racing insert with an inner savepoint.
        IdempotencyRecord.objects.get_or_create(**filters, defaults={"request_hash": request_hash})
    return IdempotencyRecord.objects.select_for_update().get(**filters)


def command(ctx, key, operation, payload, action, *, status=200, authorize_replay=None):
    if not key or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key):
        raise DomainError(
            "idempotency_required", "Supply an Idempotency-Key of 1-128 safe characters.", 422
        )
    request_hashes = {
        hmac.new(secret.encode(), canonical(payload).encode(), hashlib.sha256).hexdigest()
        for secret in [settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS]
    }
    request_hash = hmac.new(
        settings.SECRET_KEY.encode(), canonical(payload).encode(), hashlib.sha256
    ).hexdigest()
    for attempt in range(3):
        try:
            with transaction.atomic():
                row = _idempotency_row(ctx, operation, key, request_hash)
                if row.request_hash not in request_hashes:
                    raise DomainError(
                        "idempotency_conflict", "This key was used with another request."
                    )
                if row.completed:
                    if authorize_replay:
                        authorize_replay(row.response)
                    return row.response_status, row.response
                with localcontext() as decimal_context:
                    decimal_context.prec = 60
                    response = json.loads(canonical(action()))
                row.response = response
                row.completed = True
                row.response_status = status
                row.save(update_fields=["response", "response_status", "completed"])
            return status, response
        except DatabaseError as exc:
            sqlstate = getattr(exc.__cause__, "sqlstate", "")
            if sqlstate not in {"40001", "40P01", "55P03"} or attempt == 2:
                raise
            time.sleep(0.025 * (attempt + 1))
    raise AssertionError("Unreachable retry state")
