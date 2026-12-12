import uuid

import pytest

from apps.documents.models import Document

pytestmark = pytest.mark.django_db(transaction=True)


def test_opening_import_dry_run_creates_nothing_then_commit_creates_approvable_drafts(api):
    data = {
        "batch_id": str(uuid.uuid4()),
        "dry_run": True,
        "entries": [
            {
                "kind": "STOCK",
                "data": {
                    "business_date": "2026-01-01",
                    "warehouse_id": api.warehouse["id"],
                    "reason": "Approved cutover stock",
                    "lines": [
                        {
                            "product_id": api.product["id"],
                            "quantity": "20",
                            "unit_price": "100",
                        }
                    ],
                },
            },
            {
                "kind": "AR",
                "data": {
                    "business_date": "2026-01-01",
                    "due_date": "2026-01-31",
                    "party_id": api.customer["id"],
                    "amount_minor": 50000,
                    "reference": "LEGACY-AR-1",
                    "reason": "Approved customer opening item",
                },
            },
        ],
    }
    checked = api.call("post", "imports/opening-balances", data).json()
    assert checked["valid"] and checked["document_ids"] == []
    assert not Document.objects.exists()
    created = api.call("post", "imports/opening-balances", {**data, "dry_run": False}).json()
    assert len(created["document_ids"]) == 2
    for document_id in created["document_ids"]:
        document = api.call("get", f"documents/{document_id}").json()
        api.post(document)
    retry = api.call("post", "imports/opening-balances", {**data, "dry_run": False}).json()
    assert retry["document_ids"] == created["document_ids"]
    result = api.call("get", "reports/reconciliation", {"as_of": "2026-01-01"}).json()
    assert result["balanced"], result


def test_opening_import_row_errors_leave_no_partial_rows(api):
    data = {
        "batch_id": str(uuid.uuid4()),
        "dry_run": False,
        "entries": [
            {
                "kind": "AR",
                "data": {
                    "business_date": "2026-01-01",
                    "due_date": "2026-01-31",
                    "party_id": api.customer["id"],
                    "amount_minor": 50000,
                    "reference": "VALID-ROW",
                    "reason": "Opening balance",
                },
            },
            {"kind": "STOCK", "data": {"unexpected": "invalid row"}},
        ],
    }
    error = api.call("post", "imports/opening-balances", data, expected=422).json()
    assert error["code"] == "import_validation_failed"
    assert error["field_errors"]["rows"][0]["row"] == 2
    assert not Document.objects.exists()
