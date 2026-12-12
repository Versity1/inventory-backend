from collections import defaultdict
from decimal import Decimal

from django.db.models import Q

from apps.common.errors import DomainError
from apps.common.money import allocate, apportion_raw, exact, minor, rounded
from apps.taxation.models import TaxRuleVersion


def select_rule(organization, code_id, business_date):
    rules = list(
        TaxRuleVersion.objects.filter(
            organization=organization,
            tax_code_id=code_id,
            approved_at__isnull=False,
            effective_from__lte=business_date,
        )
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=business_date))
        .select_related("tax_code")
        .prefetch_related("components")[:2]
    )
    if len(rules) != 1:
        raise DomainError(
            "tax_rule_required",
            "Exactly one approved effective tax rule is required for every invoice line.",
            422,
        )
    return rules[0]


@exact
def calculate(document, lines):
    org = document.organization
    pricing = {
        str(line.id): minor(line.quantity * line.unit_price, org.currency_places) for line in lines
    }
    if document.discount_minor > sum(pricing.values()):
        raise DomainError(
            "discount_exceeds_base", "Discount exceeds the eligible document base.", 422
        )
    discounts = allocate(document.discount_minor, pricing)
    groups = defaultdict(list)
    calculated = {}
    for line in lines:
        if line.tax_code_id is None:
            raise DomainError(
                "tax_code_required", "Every invoice line needs an explicit tax treatment.", 422
            )
        rule = select_rule(org, line.tax_code_id, document.tax_date or document.business_date)
        components = sorted(rule.components.all(), key=lambda item: (item.order, str(item.id)))
        if not components:
            raise DomainError(
                "tax_components_required", "The approved rule has no components.", 422
            )
        weights = []
        previous = Decimal(0)
        for component in components:
            weight = component.rate * (1 + previous if component.compound else 1)
            weights.append((component, weight))
            previous += weight
        amount = pricing[str(line.id)] - discounts[str(line.id)]
        raw_net = (
            Decimal(amount) / (1 + previous) if document.price_includes_tax else Decimal(amount)
        )
        raw = {(str(line.id), str(component.id)): raw_net * weight for component, weight in weights}
        calculated[str(line.id)] = {
            "line": line,
            "rule": rule,
            "weights": weights,
            "raw_net": raw_net,
            "pricing_minor": amount,
            "discount_minor": discounts[str(line.id)],
            "raw": raw,
        }
        groups[str(rule.id)].append(calculated[str(line.id)])
    for group in groups.values():
        raw = {key: value for item in group for key, value in item["raw"].items()}
        if document.price_includes_tax:
            target = sum(item["pricing_minor"] for item in group) - rounded(
                sum(item["raw_net"] for item in group)
            )
        else:
            target = rounded(sum(raw.values()))
        portions = apportion_raw(raw, target)
        for item in group:
            line_id = str(item["line"].id)
            item["components"] = [
                (component, portions[(line_id, str(component.id))])
                for component, weight in item["weights"]
            ]
            item["tax_minor"] = sum(amount for component, amount in item["components"])
            item["net_minor"] = (
                item["pricing_minor"] - item["tax_minor"]
                if document.price_includes_tax
                else item["pricing_minor"]
            )
            item["gross_minor"] = item["net_minor"] + item["tax_minor"]
    return calculated
