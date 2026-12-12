import pytest

from apps.accounting.models import PaymentAllocation, SettlementPosition
from apps.inventory.models import CountFreeze, StockBalance, ValuationState
from tests.conftest import stock_line

pytestmark = pytest.mark.django_db(transaction=True)


def test_sale_settlement_and_bounced_payment_restore_open_item(received):
    api, receipt = received
    sale = api.post(api.doc("sales-invoices", [stock_line(api, "2")], party_id=api.customer["id"]))
    payment = api.call(
        "post",
        "payments",
        {
            "party_id": api.customer["id"],
            "bank_account_id": api.accounts["BANK"]["id"],
            "business_date": "2026-12-01",
            "direction": "RECEIPT",
            "amount_minor": sale["gross_minor"],
            "reason": "Customer paid",
            "allocations": [{"invoice_id": sale["id"], "amount_minor": sale["gross_minor"]}],
        },
    ).json()
    payment = api.post(payment)
    assert SettlementPosition.objects.get(document_id=sale["id"]).open_minor == 0
    reversal = api.call(
        "post",
        f"payments/{payment['id']}/reverse",
        {
            "business_date": "2026-12-01",
            "reason": "Bank returned the cheque unpaid",
        },
    ).json()
    api.post(reversal)
    assert SettlementPosition.objects.get(document_id=sale["id"]).open_minor == sale["gross_minor"]
    assert PaymentAllocation.objects.count() == 1
    result = api.call("get", "reports/reconciliation", {"as_of": "2026-12-01"}).json()
    assert result["balanced"], result


def test_service_sale_and_non_po_bill_do_not_move_stock(api):
    sale = api.post(
        api.doc(
            "sales-invoices",
            [
                {
                    "product_id": api.service["id"],
                    "quantity": "1",
                    "unit_price": "1000",
                    "tax_code_id": api.tax_codes["NG_VAT_7_5"]["id"],
                }
            ],
            party_id=api.customer["id"],
            warehouse_id=None,
        )
    )
    bill = api.post(
        api.doc(
            "supplier-invoices",
            [
                {
                    "description": "Office electricity",
                    "quantity": "1",
                    "unit_price": "200",
                    "account_id": api.accounts["EXPENSE"]["id"],
                    "tax_code_id": api.tax_codes["NG_VAT_7_5_RECOVERABLE"]["id"],
                }
            ],
            party_id=api.supplier["id"],
            reference="ELECTRIC-001",
            warehouse_id=None,
        )
    )
    assert sale["gross_minor"] == 107500
    assert bill["gross_minor"] == 21500
    assert not StockBalance.objects.exists()
    assert api.call("get", "reports/reconciliation", {"as_of": "2026-12-01"}).json()["balanced"]


def test_resalable_and_damaged_returns_keep_cost_pool_consistent(received):
    api, receipt = received
    sale = api.post(api.doc("sales-invoices", [stock_line(api, "3")], party_id=api.customer["id"]))
    returned = api.post(
        api.doc(
            "customer-returns",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "2",
                    "origin_line_id": sale["lines"][0]["id"],
                }
            ],
            party_id=api.customer["id"],
        )
    )
    assert ValuationState.objects.get(product_id=api.product["id"]).quantity == 7
    for disposition in ["SELLABLE", "DAMAGED"]:
        api.post(
            api.doc(
                "return-inspections",
                [
                    {
                        "product_id": api.product["id"],
                        "quantity": "1",
                        "origin_line_id": returned["lines"][0]["id"],
                        "disposition": disposition,
                    }
                ],
                party_id=api.customer["id"],
            )
        )
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.quantity == 8 and state.value_minor == 80000
    assert StockBalance.objects.get(bucket__status="DAMAGED").quantity == 1
    credit = api.post(
        api.doc(
            "credit-notes",
            [stock_line(api, "2", "999", origin_line_id=sale["lines"][0]["id"])],
            party_id=api.customer["id"],
        )
    )
    assert credit["net_minor"] == 30000
    assert credit["tax_minor"] == 2250
    assert api.call("get", "reports/reconciliation", {"as_of": "2026-12-01"}).json()["balanced"]


def test_transfer_partial_receive_keeps_transit_and_value(received):
    api, receipt = received
    transfer = api.post(
        api.doc(
            "stock/transfers",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "4",
                    "bucket_id": receipt["lines"][0]["bucket_id"],
                }
            ],
            destination_id=api.other_warehouse["id"],
        )
    )
    api.post(
        api.doc(
            "stock/transfer-receipts",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "2",
                    "origin_line_id": transfer["lines"][0]["id"],
                }
            ],
            warehouse_id=api.other_warehouse["id"],
        )
    )
    assert StockBalance.objects.get(bucket__status="TRANSIT").quantity == 2
    assert (
        StockBalance.objects.get(
            bucket__status="SELLABLE", bucket__location__warehouse_id=api.other_warehouse["id"]
        ).quantity
        == 2
    )
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.quantity == 10 and state.value_minor == 100000


def test_count_cancel_unfreezes_and_posted_count_adjusts(received):
    api, receipt = received
    count = api.doc(
        "stock/counts",
        [
            {
                "product_id": api.product["id"],
                "quantity": "9",
                "bucket_id": receipt["lines"][0]["bucket_id"],
            }
        ],
    )
    submitted = api.call(
        "post",
        f"documents/{count['id']}/actions",
        {
            "action": "submit",
            "reason": "Start physical count",
        },
        version=count["version"],
    ).json()
    assert CountFreeze.objects.get(document_id=count["id"]).active
    api.call(
        "post",
        f"documents/{count['id']}/actions",
        {
            "action": "cancel",
            "reason": "Abandoned physical count",
        },
        version=submitted["version"],
    )
    assert not CountFreeze.objects.get(document_id=count["id"]).active
    api.post(
        api.doc(
            "stock/counts",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "9",
                    "bucket_id": receipt["lines"][0]["bucket_id"],
                }
            ],
        )
    )
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.quantity == 9 and state.value_minor == 90000


def test_variance_and_impairment_floors_are_explicit(received):
    api, receipt = received
    api.call(
        "put",
        "costing-policy",
        {
            "variance_approved": True,
            "reason": "Accountant approves pooled current-quantity allocation",
        },
    )
    adjustment = api.post(
        api.doc(
            "stock/cost-variances",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "10",
                    "origin_line_id": receipt["lines"][0]["id"],
                    "unit_price": "-2000",
                }
            ],
        )
    )
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.value_minor == 0
    assert adjustment["lines"][0]["stock_value_minor"] == -100000
    assert api.call("get", "reports/reconciliation", {"as_of": "2026-12-01"}).json()["balanced"]


def test_supplier_return_before_invoice_clears_unbilled_grni(received):
    api, receipt = received
    api.post(
        api.doc(
            "supplier-returns",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "2",
                    "origin_line_id": receipt["lines"][0]["id"],
                    "bucket_id": receipt["lines"][0]["bucket_id"],
                }
            ],
            party_id=api.supplier["id"],
        )
    )
    api.post(
        api.doc(
            "supplier-invoices",
            [
                stock_line(
                    api,
                    "8",
                    "100",
                    origin_line_id=receipt["lines"][0]["id"],
                    tax_code_id=api.tax_codes["NG_VAT_7_5_RECOVERABLE"]["id"],
                )
            ],
            party_id=api.supplier["id"],
            reference="SUP-NET-8",
        )
    )
    trial = api.call("get", "reports/trial-balance", {"as_of": "2026-12-01"}).json()
    assert next((row["balance_minor"] for row in trial["rows"] if row["code"] == "GRNI"), 0) == 0
    assert api.call("get", "reports/reconciliation", {"as_of": "2026-12-01"}).json()["balanced"]


def test_billed_supplier_return_and_credit_clear_return_account(received):
    api, receipt = received
    invoice = api.post(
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
            reference="SUP-BILLED",
        )
    )
    returned = api.post(
        api.doc(
            "supplier-returns",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "2",
                    "origin_line_id": receipt["lines"][0]["id"],
                    "bucket_id": receipt["lines"][0]["bucket_id"],
                }
            ],
            party_id=api.supplier["id"],
        )
    )
    credit = api.post(
        api.doc(
            "supplier-credits",
            [
                stock_line(
                    api,
                    "2",
                    "100",
                    origin_line_id=invoice["lines"][0]["id"],
                    related_return_id=returned["lines"][0]["id"],
                )
            ],
            party_id=api.supplier["id"],
        )
    )
    assert credit["gross_minor"] == 21500
    trial = api.call("get", "reports/trial-balance", {"as_of": "2026-12-01"}).json()
    assert (
        next(
            (
                row["balance_minor"]
                for row in trial["rows"]
                if row["code"] == "SUPPLIER_RETURN_CLEARING"
            ),
            0,
        )
        == 0
    )
    assert api.call("get", "reports/reconciliation", {"as_of": "2026-12-01"}).json()["balanced"]
