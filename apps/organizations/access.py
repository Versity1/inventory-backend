from dataclasses import dataclass
from uuid import UUID

from django.conf import settings

from apps.common.errors import DomainError
from apps.organizations.models import Membership, WarehouseAccess


@dataclass
class Context:
    organization: object
    user: object
    membership: object
    request_id: str = ""

    def require(self, permission):
        permissions = self.membership.role.permissions
        if "*" not in permissions and permission not in permissions:
            raise DomainError("forbidden", "This action is not permitted.", 403)

    def warehouse(self, warehouse_id):
        if warehouse_id is None:
            return
        from apps.organizations.models import Warehouse

        if not Warehouse.objects.filter(
            pk=warehouse_id, organization=self.organization, active=True
        ).exists():
            raise DomainError("not_found", "Warehouse not found.", 404)
        if (
            "*" in self.membership.role.permissions
            or "warehouse.all" in self.membership.role.permissions
        ):
            return
        if not WarehouseAccess.objects.filter(
            membership=self.membership, warehouse_id=warehouse_id
        ).exists():
            raise DomainError("forbidden", "Warehouse access is not permitted.", 403)


def context(request, org_id, permission=None):
    if not request.user.is_authenticated or not request.user.is_active:
        raise DomainError("unauthenticated", "Sign in to continue.", 401)
    header_org = request.headers.get("X-Organization-Id")
    if header_org and header_org.lower() != str(org_id).lower():
        raise DomainError(
            "organization_scope_conflict",
            "The URL is authoritative; remove the conflicting organization header.",
            422,
        )
    membership = (
        Membership.objects.select_related("organization", "role")
        .filter(organization_id=org_id, user=request.user, active=True, organization__active=True)
        .first()
    )
    if membership is None:
        raise DomainError("not_found", "Organization not found.", 404)
    if settings.MFA_REQUIRED and not request.user.is_verified():
        raise DomainError("mfa_required", "Complete MFA enrollment or verification.", 403)
    result = Context(
        membership.organization, request.user, membership, getattr(request, "request_id", "")
    )
    if permission:
        result.require(permission)
    return result


def scoped(model, ctx, object_id, **filters):
    try:
        object_id = UUID(str(object_id))
    except (ValueError, TypeError, AttributeError):
        raise DomainError("not_found", "Resource not found.", 404) from None
    obj = model.objects.filter(organization=ctx.organization, pk=object_id, **filters).first()
    if obj is None:
        raise DomainError("not_found", "Resource not found.", 404)
    return obj
