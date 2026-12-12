from datetime import date
from urllib.parse import urlparse
from uuid import UUID

from django.db.models import Q
from django.utils import timezone
from ninja import Path, Router

from apps.audit.services import record
from apps.common.errors import DomainError
from apps.common.money import decimal_value
from apps.common.schemas import ReasonInput, TaxCodeInput, TaxRuleInput
from apps.documents.services import approval_policy, validate_approver
from apps.organizations.access import context, scoped
from apps.organizations.api import mutate
from apps.taxation.models import TaxCode, TaxComponent, TaxPeriod, TaxRuleVersion

router = Router(tags=["Tax configuration"])
NIGERIA_SOURCE = "https://nass.gov.ng/documents/download/11249"


def rule_dict(rule):
    return {
        "id": str(rule.id),
        "tax_code_id": str(rule.tax_code_id),
        "effective_from": rule.effective_from.isoformat(),
        "effective_to": rule.effective_to.isoformat() if rule.effective_to else None,
        "jurisdiction": rule.jurisdiction,
        "authority_source": rule.authority_source,
        "recoverable_fraction": str(rule.recoverable_fraction),
        "approved": rule.approved_at is not None,
        "components": [
            {
                "id": str(component.id),
                "name": component.name,
                "rate": str(component.rate),
                "compound": component.compound,
            }
            for component in rule.components.all()
        ],
    }


def create_rule(ctx, code, data):
    fraction = decimal_value(data.recoverable_fraction)
    if fraction > 1:
        raise DomainError(
            "invalid_recoverability", "Recoverability must be a fraction between zero and one.", 422
        )
    if data.effective_to and data.effective_to < data.effective_from:
        raise DomainError("invalid_dates", "Effective end precedes its start.", 422)
    if urlparse(data.authority_source).scheme != "https":
        raise DomainError("source_required", "Record an HTTPS official-authority source.", 422)
    if data.jurisdiction != ctx.organization.jurisdiction:
        raise DomainError(
            "jurisdiction_mismatch", "Rule jurisdiction must match the organization.", 422
        )
    rule = TaxRuleVersion.objects.create(
        organization=ctx.organization,
        tax_code=code,
        effective_from=data.effective_from,
        effective_to=data.effective_to,
        jurisdiction=data.jurisdiction,
        authority_source=data.authority_source,
        recoverable_fraction=fraction,
        created_by=ctx.user,
    )
    for index, item in enumerate(data.components):
        rate = decimal_value(item.rate)
        if rate > 1 or code.treatment != "TAXABLE" and rate:
            raise DomainError(
                "invalid_tax_rate",
                "Rates are fractional; non-taxable treatments require zero.",
                422,
            )
        TaxComponent.objects.create(
            organization=ctx.organization,
            rule=rule,
            order=index,
            name=item.name,
            rate=rate,
            compound=item.compound,
        )
    record(ctx, "tax_rule.prepared", rule)
    return rule


@router.get("/tax-codes", response=dict)
def codes(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "tax.read")
    return {
        "items": [
            {
                "id": str(code.id),
                "code": code.code,
                "name": code.name,
                "treatment": code.treatment,
                "versions": [rule_dict(rule) for rule in code.versions.all()],
            }
            for code in TaxCode.objects.filter(organization=ctx.organization).prefetch_related(
                "versions__components"
            )
        ]
    }


@router.post("/tax-codes", response={200: dict, 201: dict, 202: dict})
def new_code(request, org_id: Path[UUID], data: TaxCodeInput):
    ctx = context(request, org_id, "tax.configure")

    def action():
        code = TaxCode.objects.create(organization=ctx.organization, **data.model_dump())
        record(ctx, "tax_code.created", code)
        return {"id": str(code.id), "code": code.code}

    return mutate(request, ctx, "tax-codes.create", data.model_dump(), action)


@router.post("/tax-codes/{code_id}/rules", response={200: dict, 201: dict, 202: dict})
def new_rule(request, org_id: Path[UUID], code_id: UUID, data: TaxRuleInput):
    ctx = context(request, org_id, "tax.configure")
    return mutate(
        request,
        ctx,
        "tax-rule.create",
        {"code": code_id, **data.model_dump()},
        lambda: rule_dict(create_rule(ctx, scoped(TaxCode, ctx, code_id), data)),
    )


@router.post("/tax-rules/{rule_id}/approve", response={200: dict, 201: dict, 202: dict})
def approve_rule(request, org_id: Path[UUID], rule_id: UUID, data: ReasonInput):
    ctx = context(request, org_id, "tax.approve")

    def action():
        rule = scoped(TaxRuleVersion, ctx, rule_id)
        TaxCode.objects.select_for_update().get(pk=rule.tax_code_id)
        rule = TaxRuleVersion.objects.select_for_update().get(pk=rule.id)
        if rule.approved_at:
            raise DomainError("already_approved", "The tax rule is already approved.")
        policy = approval_policy(ctx, "tax")
        self_approved = validate_approver(ctx, rule.created_by_id, policy, data.reason)
        if rule.recoverable_fraction and not ctx.organization.tax_registration:
            raise DomainError(
                "tax_registration_required",
                "Record tax registration and confirm input-tax eligibility before approving recovery.",
                422,
            )
        overlap = TaxRuleVersion.objects.filter(
            tax_code=rule.tax_code,
            approved_at__isnull=False,
            effective_from__lte=rule.effective_to or date.max,
        ).filter(Q(effective_to__isnull=True) | Q(effective_to__gte=rule.effective_from))
        if overlap.exists():
            raise DomainError(
                "overlapping_tax_rule", "Approved effective rule versions may not overlap."
            )
        rule.approved_by = ctx.user
        rule.approved_at = timezone.now()
        rule.save(update_fields=["approved_by", "approved_at"])
        record(
            ctx,
            "tax_rule.approved",
            rule,
            reason=data.reason,
            data={
                "self_approved": self_approved,
                "policy_version": policy.version,
                "recoverable_fraction": str(rule.recoverable_fraction),
            },
        )
        return rule_dict(rule)

    return mutate(request, ctx, "tax-rule.approve", {"id": rule_id, **data.model_dump()}, action)


@router.post("/tax-defaults/nigeria", response={200: dict, 201: dict, 202: dict})
def nigeria_defaults(request, org_id: Path[UUID], data: ReasonInput):
    ctx = context(request, org_id, "tax.configure")

    def action():
        if (
            ctx.organization.jurisdiction != "NG"
            or ctx.organization.currency != "NGN"
            or ctx.organization.currency_places != 2
        ):
            raise DomainError(
                "nigeria_profile_required",
                "Nigeria defaults require NG, NGN, and two decimal places.",
                422,
            )
        definitions = [
            (
                "NG_VAT_7_5",
                "Nigeria VAT 7.5% - input recovery not presumed",
                "TAXABLE",
                "0.075",
                "0",
            ),
            (
                "NG_VAT_7_5_RECOVERABLE",
                "Nigeria VAT 7.5% - approved eligible input recovery",
                "TAXABLE",
                "0.075",
                "1",
            ),
            ("NG_ZERO", "Nigeria zero-rated supply", "ZERO", "0", "0"),
            ("NG_EXEMPT", "Nigeria exempt supply", "EXEMPT", "0", "0"),
            ("NG_OUT_OF_SCOPE", "Out-of-scope transaction", "OUT_OF_SCOPE", "0", "0"),
        ]
        result = []
        for code, name, treatment, rate, recovery in definitions:
            tax_code, created = TaxCode.objects.get_or_create(
                organization=ctx.organization,
                code=code,
                defaults={"name": name, "treatment": treatment},
            )
            if not tax_code.versions.exists():
                rule = create_rule(
                    ctx,
                    tax_code,
                    TaxRuleInput(
                        effective_from=date(2026, 1, 1),
                        effective_to=date(2026, 12, 31),
                        jurisdiction="NG",
                        authority_source=NIGERIA_SOURCE,
                        recoverable_fraction=recovery,
                        components=[{"name": "VAT", "rate": rate}],
                    ),
                )
                result.append(rule_dict(rule))
        record(ctx, "nigeria_tax_defaults.prepared", ctx.organization, reason=data.reason)
        return {
            "rules": result,
            "approval_required": True,
            "coverage": "2026 calendar year; review 2027 changes before publishing successor rules",
            "classification": "No product exemption, zero-rating, registration exemption, or recovery eligibility is inferred.",
        }

    return mutate(request, ctx, "tax.nigeria-defaults", data.model_dump(), action)


@router.get("/tax-periods", response=dict)
def periods(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "tax.read")
    return {
        "items": [
            {
                "id": str(row.id),
                "code": row.code,
                "starts_on": row.starts_on.isoformat(),
                "ends_on": row.ends_on.isoformat(),
                "status": row.status,
            }
            for row in TaxPeriod.objects.filter(organization=ctx.organization).order_by("starts_on")
        ]
    }
