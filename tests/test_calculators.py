from decimal import Decimal

import pytest

from apps.common.errors import DomainError
from apps.common.money import allocate, apportion_raw, decimal_value, minor


def test_largest_remainder_is_stable_under_input_order():
    assert allocate(1, {"b": 1, "a": 1}) == {"b": 0, "a": 1}
    assert allocate(-1, {"a": 1, "b": 1}) == {"a": -1, "b": 0}
    assert sum(allocate(1234567, {"a": 100, "b": 200, "c": 3}).values()) == 1234567


def test_raw_tax_rounding_preserves_group_total():
    portions = apportion_raw({"b": Decimal("0.5"), "a": Decimal("0.5")}, 1)
    assert portions == {"b": 0, "a": 1}


@pytest.mark.parametrize("value", [1.1, 1, True, "NaN", "Infinity", "-1", "1.0000001"])
def test_decimal_inputs_reject_floats_nonfinite_sign_and_precision(value):
    with pytest.raises(DomainError):
        decimal_value(value)


def test_minor_units_round_half_up_without_binary_float():
    assert minor(Decimal("1.005"), 2) == 101
    assert minor(Decimal("0.1") + Decimal("0.2"), 2) == 30
