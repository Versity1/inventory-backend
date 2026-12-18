from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction

from apps.accounting.bootstrap import bootstrap_accounts, create_year
from apps.audit.services import record
from apps.common.errors import DomainError
from apps.organizations.access import Context
from apps.organizations.models import ApprovalPolicy, Membership, Organization, Role

ROLE_PERMISSIONS = {
    "Owner": ["*"],
    "Accountant": [
        "organization.read",
        "catalog.read",
        "party.write",
        "documents.read",
        "accounting.read",
        "accounting.write",
        "accounting.close",
        "tax.configure",
        "tax.approve",
        "tax.read",
        "documents.approve",
        "documents.post",
        "reports.read",
        "audit.read",
        "warehouse.all",
        "documents.write",
        "payments.write",
        "attachments.write",
        "party.read",
        "inventory.read",
    ],
    "Inventory manager": [
        "organization.read",
        "catalog.read",
        "catalog.write",
        "party.read",
        "documents.read",
        "documents.write",
        "documents.approve",
        "documents.post",
        "inventory.read",
        "inventory.write",
        "warehouse.all",
        "reports.read",
        "attachments.write",
    ],
    "Sales officer": [
        "organization.read",
        "catalog.read",
        "party.read",
        "party.write",
        "documents.read",
        "documents.write",
        "sales.write",
        "inventory.read",
        "attachments.write",
    ],
    "Purchasing officer": [
        "organization.read",
        "catalog.read",
        "party.read",
        "party.write",
        "documents.read",
        "documents.write",
        "purchasing.write",
        "inventory.read",
        "attachments.write",
    ],
    "Auditor": [
        "organization.read",
        "catalog.read",
        "party.read",
        "documents.read",
        "accounting.read",
        "tax.read",
        "inventory.read",
        "reports.read",
        "audit.read",
        "warehouse.all",
    ],
}


@transaction.atomic
def create_organization(user, data, request_id=""):
    if not user.is_authenticated or not user.is_active:
        raise DomainError("unauthenticated", "Sign in to continue.", 401)
    if data.jurisdiction == "NG" and (data.currency != "NGN" or data.currency_places != 2):
        raise DomainError(
            "invalid_naira_precision", "The Nigeria profile uses NGN with two decimal places.", 422
        )
    try:
        ZoneInfo(data.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise DomainError("invalid_timezone", "Unknown IANA timezone.", 422) from None
    org = Organization.objects.create(
        name=data.name,
        currency=data.currency.upper(),
        currency_places=data.currency_places,
        timezone=data.timezone,
        jurisdiction=data.jurisdiction,
        address=data.address,
        tax_registration=data.tax_registration,
    )
    roles = {
        name: Role.objects.create(organization=org, name=name, permissions=permissions)
        for name, permissions in ROLE_PERMISSIONS.items()
    }
    membership = Membership.objects.create(organization=org, user=user, role=roles["Owner"])
    ApprovalPolicy.objects.create(
        organization=org, action="document", allow_self_approval=data.allow_self_approval
    )
    ApprovalPolicy.objects.create(
        organization=org, action="tax", allow_self_approval=data.allow_self_approval
    )
    bootstrap_accounts(org)
    create_year(org, data.fiscal_year_start)
    ctx = Context(org, user, membership, request_id)
    record(
        ctx,
        "organization.created",
        org,
        data={
            "currency": org.currency,
            "jurisdiction": org.jurisdiction,
            "pilot_self_approval_enabled": data.allow_self_approval,
        },
    )
    return org
