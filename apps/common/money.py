from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from functools import wraps

from apps.common.errors import DomainError

MAX_MINOR = 9_000_000_000_000_000


def exact(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with localcontext() as ctx:
            ctx.prec = 60
            return function(*args, **kwargs)

    return wrapped


def decimal_value(value, *, allow_negative=False, allow_zero=True):
    if not isinstance(value, (str, Decimal)):
        raise DomainError("invalid_decimal", "Send decimal quantities and prices as strings.", 422)
    if isinstance(value, str) and len(value) > 64:
        raise DomainError("invalid_decimal", "Decimal input is too long.", 422)
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise DomainError("invalid_decimal", "Invalid decimal value.", 422) from None
    if not result.is_finite() or result.copy_abs() >= Decimal("100000000000000"):
        raise DomainError("invalid_decimal", "Decimal value is outside the supported range.", 422)
    if result.as_tuple().exponent < -6:
        raise DomainError("invalid_precision", "At most six decimal places are supported.", 422)
    if not allow_negative and result < 0 or not allow_zero and result == 0:
        raise DomainError("invalid_decimal", "Value has an invalid sign or is zero.", 422)
    return result


@exact
def rounded(value):
    value = Decimal(value)
    if not value.is_finite() or value.copy_abs() > MAX_MINOR:
        raise DomainError("amount_overflow", "Money amount is outside the supported range.", 422)
    result = int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if abs(result) > MAX_MINOR:
        raise DomainError("amount_overflow", "Money amount is outside the supported range.", 422)
    return result


@exact
def minor(value, places):
    return rounded(Decimal(value) * (10**places))


@exact
def allocate(total, weights):
    """Largest remainder, stable string keys, including signed credit allocations."""
    if not weights:
        if total:
            raise DomainError("invalid_allocation", "No eligible lines for allocation.", 422)
        return {}
    if any(Decimal(v) < 0 for v in weights.values()):
        raise DomainError("invalid_allocation", "Allocation weights cannot be negative.", 422)
    denominator = sum((Decimal(v) for v in weights.values()), Decimal(0))
    if denominator == 0:
        if total:
            raise DomainError("invalid_allocation", "Cannot allocate against a zero base.", 422)
        return {key: 0 for key in weights}
    absolute = abs(total)
    exact = {key: Decimal(absolute) * Decimal(v) / denominator for key, v in weights.items()}
    portions = {key: int(value) for key, value in exact.items()}
    remainder = absolute - sum(portions.values())
    ordered = sorted(weights, key=lambda key: (-(exact[key] - portions[key]), str(key)))
    for key in ordered[:remainder]:
        portions[key] += 1
    sign = -1 if total < 0 else 1
    return {key: sign * value for key, value in portions.items()}


@exact
def apportion_raw(raw, target):
    """Round nonnegative raw minor-unit amounts to an exact group total."""
    result = {key: int(value) for key, value in raw.items()}
    remaining = target - sum(result.values())
    if remaining < 0 or remaining > len(result):
        raise DomainError("rounding_error", "The tax rounding group is inconsistent.")
    order = sorted(raw, key=lambda key: (-(raw[key] - result[key]), str(key)))
    for key in order[:remaining]:
        result[key] += 1
    return result
