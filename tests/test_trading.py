from decimal import Decimal

import pytest

from apps.accounting.models import JournalEntry
from apps.common.models import IdempotencyRecord
from apps.documents.models import Document
from apps.inventory.models import StockBalance, ValuationState
from tests.conftest import stock_line

pytestmark = pytest.mark.django_db(transaction=True)


def test_receipt_invoice_sale_and_exact_double_entry(received):
    api, receipt = received
    purchase = api.post(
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
            reference="SUP-001",
        )
    )
    sale = api.post(
        api.doc(
            "sales-invoices",
            [stock_line(api, "3")],
            party_id=api.customer["id"],
        )
    )
    assert purchase["gross_minor"] == 107500
    assert sale["net_minor"] == 45000
    assert sale["tax_minor"] == 3375
    assert sale["gross_minor"] == 48375
    assert sale["lines"][0]["stock_value_minor"] == 30000
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.quantity == Decimal(7)
    assert state.value_minor == 70000
    for journal in JournalEntry.objects.all():
        lines = list(journal.lines.all())
        assert len(lines) >= 2
        assert sum(line.debit_minor for line in lines) == sum(line.credit_minor for line in lines)


def test_post_retry_has_one_effect_and_changed_payload_is_conflict(received):
    api, receipt = received
    sale = api.doc("sales-invoices", [stock_line(api, "1")], party_id=api.customer["id"])
    first = api.post(sale, key="same-post-key")
    count = JournalEntry.objects.count()
    second = api.call("post", f"documents/{sale['id']}/post", key="same-post-key").json()
    assert first == second
    assert JournalEntry.objects.count() == count
    assert StockBalance.objects.get(bucket_id=receipt["lines"][0]["bucket_id"]).quantity == 9


def test_insufficient_stock_rolls_back_every_business_effect_and_key(received):
    api, receipt = received
    sale = api.doc("sales-invoices", [stock_line(api, "11")], party_id=api.customer["id"])
    for action in ["submit", "approve"]:
        sale = api.call(
            "post",
            f"documents/{sale['id']}/actions",
            {"action": action, "reason": "Approved"},
            version=sale["version"],
        ).json()
    count = JournalEntry.objects.count()
    response = api.call("post", f"documents/{sale['id']}/post", key="rejected-post", expected=409)
    assert response.json()["code"] == "insufficient_stock"
    assert not IdempotencyRecord.objects.filter(key="rejected-post").exists()
    assert JournalEntry.objects.count() == count
    assert Document.objects.get(pk=sale["id"]).status == "APPROVED"
    assert ValuationState.objects.get(product_id=api.product["id"]).quantity == 10
