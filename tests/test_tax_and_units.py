import pytest

from apps.inventory.models import ValuationState
from tests.conftest import stock_line


def test_partial_supplier_credits_never_reverse_component_tax_or_recovery_twice(api):
    from django.db.models import Sum

    from apps.taxation.models import TaxTransaction

    code = api.call(
        "post",
        "tax-codes",
        {
            "code": "SYNTHETIC_SPLIT",
            "name": "Synthetic rounding test",
            "treatment": "TAXABLE",
        },
    ).json()
    rule = api.call(
        "post",
        f"tax-codes/{code['id']}/rules",
        {
            "effective_from": "2026-01-01",
            "effective_to": "2026-12-31",
            "authority_source": "https://example.invalid/synthetic-test-only",
            "recoverable_fraction": "0.5",
            "components": [{"name": "Test A", "rate": "0.05"}, {"name": "Test B", "rate": "0.05"}],
        },
    ).json()
    api.call("post", f"tax-rules/{rule['id']}/approve", {"reason": "Synthetic arithmetic only"})
    invoice = api.post(
        api.doc(
            "supplier-invoices",
            [
                {
                    "product_id": api.service["id"],
                    "quantity": "2",
                    "unit_price": "0.10",
                    "tax_code_id": code["id"],
                    "account_id": api.accounts["EXPENSE"]["id"],
                }
            ],
            party_id=api.supplier["id"],
            reference="SPLIT-CREDIT-TEST",
            warehouse_id=None,
        )
    )
    assert invoice["tax_minor"] == 2
    for _ in range(2):
        api.post(
            api.doc(
                "supplier-credits",
                [
                    {
                        "product_id": api.service["id"],
                        "quantity": "1",
                        "origin_line_id": invoice["lines"][0]["id"],
                    }
                ],
                party_id=api.supplier["id"],
                warehouse_id=None,
            )
        )
    totals = list(
        TaxTransaction.objects.values("component_id").annotate(
            tax=Sum("tax_minor"),
            recovery=Sum("recoverable_minor"),
        )
    )
    assert len(totals) == 2
    assert all(row["tax"] == row["recovery"] == 0 for row in totals)
    assert api.call("get", "reports/reconciliation", {"as_of": "2026-12-01"}).json()["balanced"]


pytestmark = pytest.mark.django_db(transaction=True)


def test_pack_receipt_cost_uses_purchase_unit_price_not_base_quantity(api):
    pack = api.call("post", "units", {"code": "PACK", "name": "Pack of 12"}).json()
    api.call(
        "post", f"products/{api.product['id']}/conversions", {"unit_id": pack["id"], "factor": "12"}
    )
    api.post(
        api.doc(
            "goods-receipts",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "2",
                    "unit_id": pack["id"],
                    "unit_price": "120",
                }
            ],
            party_id=api.supplier["id"],
        )
    )
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.quantity == 24 and state.value_minor == 24000
    sale = api.post(
        api.doc("sales-invoices", [stock_line(api, "1", "15")], party_id=api.customer["id"])
    )
    assert sale["lines"][0]["stock_value_minor"] == 1000


@pytest.mark.parametrize("inclusive,net,tax,gross", [(False, 30, 2, 32), (True, 28, 2, 30)])
def test_multiline_tax_rounding_uses_stored_minor_units(api, inclusive, net, tax, gross):
    sale = api.post(
        api.doc(
            "sales-invoices",
            [
                {
                    "product_id": api.service["id"],
                    "quantity": "1",
                    "unit_price": "0.10",
                    "tax_code_id": api.tax_codes["NG_VAT_7_5"]["id"],
                }
                for unused in range(3)
            ],
            party_id=api.customer["id"],
            warehouse_id=None,
            price_includes_tax=inclusive,
        )
    )
    assert (sale["net_minor"], sale["tax_minor"], sale["gross_minor"]) == (net, tax, gross)
    assert sum(line["tax_minor"] for line in sale["lines"]) == tax
    assert sum(line["gross_minor"] for line in sale["lines"]) == gross


def test_document_discount_largest_remainder_is_visible_on_lines(api):
    sale = api.post(
        api.doc(
            "sales-invoices",
            [
                {
                    "product_id": api.service["id"],
                    "quantity": "1",
                    "unit_price": "0.10",
                    "tax_code_id": api.tax_codes["NG_VAT_7_5"]["id"],
                }
                for unused in range(3)
            ],
            party_id=api.customer["id"],
            warehouse_id=None,
            discount_minor=1,
        )
    )
    assert sale["net_minor"] == 29
    assert sum(line["discount_minor"] for line in sale["lines"]) == 1
    ordered = sorted(sale["lines"], key=lambda line: line["id"])
    assert ordered[0]["discount_minor"] == 1


def test_return_uses_original_issue_cost_after_new_expensive_receipt(received):
    api, receipt = received
    sale = api.post(api.doc("sales-invoices", [stock_line(api, "2")], party_id=api.customer["id"]))
    api.post(
        api.doc(
            "goods-receipts",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "5",
                    "unit_price": "200",
                }
            ],
            party_id=api.supplier["id"],
        )
    )
    returned = api.post(
        api.doc(
            "customer-returns",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "1",
                    "origin_line_id": sale["lines"][0]["id"],
                }
            ],
            party_id=api.customer["id"],
        )
    )
    accepted = api.post(
        api.doc(
            "return-inspections",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "1",
                    "origin_line_id": returned["lines"][0]["id"],
                }
            ],
            party_id=api.customer["id"],
        )
    )
    assert accepted["lines"][0]["stock_value_minor"] == 10000
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.quantity == 14 and state.value_minor == 190000


def test_impairment_release_reconciles_gross_and_net_inventory(received):
    api, receipt = received
    api.post(
        api.doc(
            "stock/impairments",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "0",
                    "unit_price": "400",
                }
            ],
        )
    )
    sale = api.post(api.doc("sales-invoices", [stock_line(api, "2")], party_id=api.customer["id"]))
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.value_minor == 80000 and state.impairment_minor == 32000
    assert sale["lines"][0]["original_cost_minor"] == 12000
    result = api.call("get", "reports/reconciliation", {"as_of": "2026-12-01"}).json()
    assert result["balanced"], result


def test_original_tax_date_is_separate_from_current_financial_posting(received):
    api, receipt = received
    api.post(
        api.doc(
            "supplier-invoices",
            [
                stock_line(
                    api,
                    "10",
                    "100",
                    origin_line_id=receipt["lines"][0]["id"],
                    tax_code_id=api.tax_codes["NG_VAT_7_5_RECOVERABLE"]["id"],
                )
            ],
            party_id=api.supplier["id"],
            reference="LATE-NOVEMBER",
            business_date="2026-12-02",
            occurred_on="2026-11-30",
            tax_date="2026-11-30",
        )
    )
    tax = api.call(
        "get", "reports/tax-register", {"as_of": "2026-11-30", "starts_on": "2026-11-01"}
    ).json()
    assert tax["date_basis"] == "tax_date" and tax["recoverable_input_minor"] == 7500
    assert tax["rows"][0]["financial_date"] == "2026-12-02"
    for cutoff in ["2026-11-30", "2026-12-02"]:
        result = api.call("get", "reports/reconciliation", {"as_of": cutoff}).json()
        assert result["balanced"], result


def test_missing_or_expired_rule_cannot_silently_charge_zero_vat(api):
    draft = api.doc(
        "sales-invoices",
        [
            {
                "product_id": api.service["id"],
                "quantity": "1",
                "unit_price": "100",
            }
        ],
        party_id=api.customer["id"],
        warehouse_id=None,
    )
    for action in ["submit", "approve"]:
        draft = api.call(
            "post",
            f"documents/{draft['id']}/actions",
            {"action": action, "reason": "Approved"},
            version=draft["version"],
        ).json()
    error = api.call("post", f"documents/{draft['id']}/post", expected=422)
    assert error.json()["code"] == "tax_code_required"
