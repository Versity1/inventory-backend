from uuid import UUID

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import connection
from ninja import Path, Router, Status

from apps.audit.services import record
from apps.common.commands import command
from apps.common.errors import DomainError
from apps.common.schemas import (
    BranchInput,
    CostingPolicyInput,
    MembershipInput,
    OrganizationInput,
    PartyInput,
    PolicyInput,
    RoleInput,
    UserInput,
    WarehouseInput,
)
from apps.identity.models import User
from apps.inventory.models import CostingPolicy
from apps.organizations.access import context, scoped
from apps.organizations.models import (
    ApprovalPolicy,
    Branch,
    Location,
    Membership,
    Organization,
    Party,
    Role,
    Warehouse,
    WarehouseAccess,
)
from apps.organizations.services import create_organization

router = Router(tags=["Organizations and access"])


def mutate(request, ctx, operation, data, action):
    def authorize_replay(result):
        # Serialized document responses retain their current warehouse/domain access checks.
        if isinstance(result, dict) and {"id", "kind", "version"} <= result.keys():
            from apps.documents.services import authorize_kind, get_document

            document = get_document(ctx, result["id"])
            authorize_kind(ctx, document.kind)

    status, result = command(
        ctx,
        request.headers.get("Idempotency-Key"),
        operation,
        data,
        action,
        status=response_status(operation),
        authorize_replay=authorize_replay,
    )
    return Status(status, result)


def response_status(operation):
    if operation == "reports.request":
        return 202
    if (
        operation.endswith((".create", ".prepare"))
        or operation.startswith(("documents.create.", "close.prepare."))
        or operation == "stock.reserve"
    ):
        return 201
    return 200


def organization_dict(org):
    return {
        "id": str(org.id),
        "name": org.name,
        "currency": org.currency,
        "currency_places": org.currency_places,
        "timezone": org.timezone,
        "jurisdiction": org.jurisdiction,
        "tax_registration": org.tax_registration,
    }


@router.get("", response=dict)
def organizations(request):
    return {
        "items": [
            organization_dict(membership.organization)
            for membership in Membership.objects.filter(
                user=request.user, active=True
            ).select_related("organization")
        ]
    }


@router.post("", response={200: dict, 201: dict, 202: dict})
def create(request, data: OrganizationInput):
    if settings.MFA_REQUIRED and not request.user.is_verified():
        raise DomainError("mfa_required", "Verify MFA before creating an organization.", 403)
    return Status(
        201, organization_dict(create_organization(request.user, data, request.request_id))
    )


@router.get("/{org_id}", response=dict)
def get(request, org_id: Path[UUID]):
    return organization_dict(context(request, org_id, "organization.read").organization)


@router.get("/{org_id}/roles", response=dict)
def roles(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "organization.read")
    return {
        "items": [
            {"id": str(role.id), "name": role.name, "permissions": role.permissions}
            for role in Role.objects.filter(organization=ctx.organization).order_by("name")
        ]
    }


@router.post("/{org_id}/roles", response={200: dict, 201: dict, 202: dict})
def create_role(request, org_id: Path[UUID], data: RoleInput):
    ctx = context(request, org_id, "organization.manage")

    def action():
        known = {
            "organization.read",
            "organization.manage",
            "catalog.read",
            "catalog.write",
            "party.read",
            "party.write",
            "documents.read",
            "documents.write",
            "documents.approve",
            "documents.post",
            "accounting.read",
            "accounting.write",
            "accounting.close",
            "tax.read",
            "tax.configure",
            "tax.approve",
            "inventory.read",
            "inventory.write",
            "warehouse.all",
            "sales.write",
            "purchasing.write",
            "payments.write",
            "reports.read",
            "audit.read",
            "attachments.write",
            "*",
        }
        if not set(data.permissions) <= known:
            raise DomainError("unknown_permission", "The role contains unknown permissions.", 422)
        role = Role.objects.create(
            organization=ctx.organization, name=data.name, permissions=sorted(set(data.permissions))
        )
        record(ctx, "role.created", role, data={"permissions": role.permissions})
        return {"id": str(role.id), "name": role.name}

    return mutate(request, ctx, "roles.create", data.model_dump(), action)


@router.get("/{org_id}/memberships", response=dict)
def memberships(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "organization.manage")
    return {
        "items": [
            {
                "id": str(row.id),
                "user_id": str(row.user_id),
                "username": row.user.username,
                "role_id": str(row.role_id),
                "role": row.role.name,
                "active": row.active,
            }
            for row in Membership.objects.filter(organization=ctx.organization).select_related(
                "user", "role"
            )
        ]
    }


@router.post("/{org_id}/memberships", response={200: dict, 201: dict, 202: dict})
def set_membership(request, org_id: Path[UUID], data: MembershipInput):
    ctx = context(request, org_id, "organization.manage")

    def action():
        # Serialize access-policy changes on this organization; ordinary posts do not lock it.
        Organization.objects.select_for_update(no_key=connection.vendor == "postgresql").get(
            pk=ctx.organization.id
        )
        role = scoped(Role, ctx, data.role_id)
        user = User.objects.filter(pk=data.user_id, is_active=True).first()
        if user is None:
            raise DomainError("not_found", "Active user not found.", 404)
        for warehouse_id in data.warehouse_ids:
            scoped(Warehouse, ctx, warehouse_id)
        row, created = Membership.objects.get_or_create(
            organization=ctx.organization, user=user, defaults={"role": role, "active": data.active}
        )
        other_admins = Membership.objects.filter(
            organization=ctx.organization, active=True
        ).exclude(pk=row.pk)
        if (
            row.active
            and "*" in row.role.permissions
            and (not data.active or "*" not in role.permissions)
            and not any(
                "*" in item.role.permissions for item in other_admins.select_related("role")
            )
        ):
            raise DomainError("last_owner", "Keep at least one active owner.")
        row.role, row.active = role, data.active
        row.save(update_fields=["role", "active"])
        WarehouseAccess.objects.filter(membership=row).delete()
        WarehouseAccess.objects.bulk_create(
            [
                WarehouseAccess(organization=ctx.organization, membership=row, warehouse_id=value)
                for value in set(data.warehouse_ids)
            ]
        )
        record(ctx, "membership.changed", row, data={"role": str(role.id), "active": row.active})
        return {"id": str(row.id), "active": row.active}

    return mutate(request, ctx, "memberships.set", data.model_dump(), action)


@router.post("/{org_id}/users", response={200: dict, 201: dict, 202: dict})
def create_user(request, org_id: Path[UUID], data: UserInput):
    ctx = context(request, org_id, "organization.manage")

    def action():
        candidate = User(username=data.username, email=data.email)
        try:
            validate_password(data.password, candidate)
            candidate.full_clean(exclude=["password"])
        except ValidationError as exc:
            raise DomainError(
                "invalid_user",
                "User details or password are invalid.",
                422,
                {"details": exc.messages},
            ) from None
        user = User.objects.create_user(data.username, email=data.email, password=data.password)
        record(ctx, "user.created", user, data={"username": user.username})
        return {"id": str(user.id), "username": user.username}

    # Never persist passwords in an idempotency payload/response; only its canonical hash is stored.
    return mutate(request, ctx, "users.create", data.model_dump(), action)


@router.get("/{org_id}/warehouses", response=dict)
def warehouses(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "organization.read")
    query = Warehouse.objects.filter(organization=ctx.organization)
    if (
        "*" not in ctx.membership.role.permissions
        and "warehouse.all" not in ctx.membership.role.permissions
    ):
        query = query.filter(
            id__in=WarehouseAccess.objects.filter(membership=ctx.membership).values("warehouse_id")
        )
    return {
        "items": [
            {"id": str(row.id), "code": row.code, "name": row.name, "active": row.active}
            for row in query.order_by("code")
        ]
    }


@router.post("/{org_id}/warehouses", response={200: dict, 201: dict, 202: dict})
def create_warehouse(request, org_id: Path[UUID], data: WarehouseInput):
    ctx = context(request, org_id, "organization.manage")

    def action():
        branch = scoped(Branch, ctx, data.branch_id) if data.branch_id else None
        row = Warehouse.objects.create(
            organization=ctx.organization, branch=branch, code=data.code.upper(), name=data.name
        )
        Location.objects.create(organization=ctx.organization, warehouse=row, code="DEFAULT")
        record(ctx, "warehouse.created", row)
        return {"id": str(row.id), "code": row.code, "name": row.name}

    return mutate(request, ctx, "warehouses.create", data.model_dump(), action)


@router.post("/{org_id}/branches", response={200: dict, 201: dict, 202: dict})
def create_branch(request, org_id: Path[UUID], data: BranchInput):
    ctx = context(request, org_id, "organization.manage")

    def action():
        row = Branch.objects.create(
            organization=ctx.organization, code=data.code.upper(), name=data.name
        )
        record(ctx, "branch.created", row)
        return {"id": str(row.id), "code": row.code, "name": row.name}

    return mutate(request, ctx, "branches.create", data.model_dump(), action)


@router.get("/{org_id}/parties", response=dict)
def parties(request, org_id: Path[UUID], limit: int = 50, offset: int = 0):
    ctx = context(request, org_id, "party.read")
    if not 1 <= limit <= 100 or not 0 <= offset <= 100000:
        raise DomainError(
            "invalid_page", "Use limit 1-100 and a nonnegative offset up to 100000.", 422
        )
    query = Party.objects.filter(organization=ctx.organization).order_by("name", "id")
    return {
        "total": query.count(),
        "items": [
            {
                "id": str(row.id),
                "name": row.name,
                "kind": row.kind,
                "email": row.email,
                "payment_terms_days": row.payment_terms_days,
                "credit_limit_minor": row.credit_limit_minor,
            }
            for row in query[offset : offset + limit]
        ],
    }


@router.post("/{org_id}/parties", response={200: dict, 201: dict, 202: dict})
def create_party(request, org_id: Path[UUID], data: PartyInput):
    ctx = context(request, org_id, "party.write")

    def action():
        row = Party.objects.create(organization=ctx.organization, **data.model_dump())
        record(ctx, "party.created", row)
        return {"id": str(row.id), "name": row.name, "kind": row.kind}

    return mutate(request, ctx, "parties.create", data.model_dump(), action)


@router.put("/{org_id}/approval-policies/{action}", response={200: dict, 201: dict, 202: dict})
def approval_policy(request, org_id: Path[UUID], action: str, data: PolicyInput):
    ctx = context(request, org_id, "organization.manage")
    if action not in {"document", "tax"}:
        raise DomainError("unknown_policy", "Unknown approval policy.", 404)

    def update():
        row = ApprovalPolicy.objects.select_for_update().get(
            organization=ctx.organization, action=action
        )
        if row.mandatory_independent and data.allow_self_approval:
            raise DomainError(
                "mandatory_independence", "This policy requires independent approval.", 403
            )
        row.allow_self_approval = data.allow_self_approval
        row.version += 1
        row.save(update_fields=["allow_self_approval", "version"])
        record(
            ctx,
            "approval_policy.changed",
            row,
            reason=data.reason,
            data={"version": row.version, "self_approval": row.allow_self_approval},
        )
        return {
            "id": str(row.id),
            "version": row.version,
            "allow_self_approval": row.allow_self_approval,
        }

    return mutate(request, ctx, f"policy.{action}", data.model_dump(), update)


@router.put("/{org_id}/costing-policy", response={200: dict, 201: dict, 202: dict})
def costing_policy(request, org_id: Path[UUID], data: CostingPolicyInput):
    ctx = context(request, org_id, "accounting.write")

    def update():
        row, created = CostingPolicy.objects.get_or_create(organization=ctx.organization)
        row = CostingPolicy.objects.select_for_update().get(pk=row.pk)
        row.variance_approved = data.variance_approved
        row.allow_impairment_reversal = data.allow_impairment_reversal
        row.approved_by = ctx.user
        row.reason = data.reason
        row.version += 1
        row.save()
        record(
            ctx,
            "costing_policy.approved",
            row,
            reason=data.reason,
            data={"version": row.version, "variance_approved": row.variance_approved},
        )
        return {
            "id": str(row.id),
            "version": row.version,
            "variance_approved": row.variance_approved,
        }

    return mutate(request, ctx, "costing-policy.update", data.model_dump(), update)
