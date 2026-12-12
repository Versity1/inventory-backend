import logging

from apps.audit.models import AuditEvent


def record(ctx, action, obj, *, data=None, reason=""):
    return AuditEvent.objects.create(
        organization=ctx.organization,
        actor=ctx.user,
        action=action,
        object_id=str(getattr(obj, "id", obj)),
        request_id=ctx.request_id,
        business_date=getattr(obj, "business_date", None),
        reason=reason,
        data=data or {},
    )


def failed_attempt(request, code):
    # Called by the exception handler AFTER the command's atomic() has exited.
    logging.getLogger("versity.security").warning(
        "request_rejected code=%s request_id=%s actor=%s",
        code,
        getattr(request, "request_id", ""),
        str(request.user.pk) if request.user.is_authenticated else "anonymous",
    )
