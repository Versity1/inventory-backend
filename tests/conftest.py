import json
import uuid

import pytest
from django.test import Client

from apps.identity.models import User


class API:
    def __init__(self, client):
        self.client = client
        self.token = self.client.get("/api/v1/auth/csrf").json()["csrf_token"]
        response = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps({"username": "owner", "password": "Test-owner-password!123"}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.token,
        )
        assert response.status_code == 200, response.content
        self.token = response.json()["csrf_token"]
        self.org_id = None

    def call(self, method, path, data=None, *, version=None, key=None, expected=200):
        if not path.startswith("/api/"):
            path = f"/api/v1/orgs/{self.org_id}/{path}"
        headers = {"HTTP_X_CSRFTOKEN": self.token, "HTTP_IDEMPOTENCY_KEY": key or uuid.uuid4().hex}
        if version is not None:
            headers["HTTP_IF_MATCH"] = f'"{version}"'
        response = getattr(self.client, method)(
            path,
            data=json.dumps(data or {}) if method != "get" else data or {},
            content_type="application/json",
            **headers,
        )
        if expected is not None:
            allowed = {200, 201, 202} if expected == 200 else {expected}
            assert response.status_code in allowed, response.content.decode()[:3000]
        return response

    def doc(self, resource, lines, **kwargs):
        data = {
            "business_date": "2026-12-01",
            "reason": "Test business authorization",
            "warehouse_id": self.warehouse["id"],
            "lines": lines,
            **kwargs,
        }
        return self.call("post", resource, data).json()

    def post(self, document, *, key=None):
        for action in ["submit", "approve"]:
            document = self.call(
                "post",
                f"documents/{document['id']}/actions",
                {"action": action, "reason": "Explicit test approval policy"},
                version=document["version"],
            ).json()
        return self.call("post", f"documents/{document['id']}/post", key=key).json()


@pytest.fixture
def api(db):
    User.objects.create_user("owner", password="Test-owner-password!123")
    value = API(Client(enforce_csrf_checks=True))
    organization = value.call(
        "post",
        "/api/v1/orgs",
        {
            "name": "Test Trading Ltd",
            "currency": "NGN",
            "currency_places": 2,
            "jurisdiction": "NG",
            "timezone": "Africa/Lagos",
            "fiscal_year_start": "2026-01-01",
            "tax_registration": "TEST-REGISTRATION",
            "allow_self_approval": True,
        },
    ).json()
    value.org_id = organization["id"]
    value.organization = organization
    value.unit = value.call("post", "units", {"code": "EA", "name": "Each", "precision": 0}).json()
    value.product = value.call(
        "post",
        "products",
        {
            "sku": "WIDGET",
            "name": "Widget",
            "base_unit_id": value.unit["id"],
        },
    ).json()
    value.service = value.call(
        "post",
        "products",
        {
            "sku": "DELIVERY",
            "name": "Delivery",
            "base_unit_id": value.unit["id"],
            "item_type": "SERVICE",
        },
    ).json()
    value.warehouse = value.call(
        "post", "warehouses", {"code": "MAIN", "name": "Main warehouse"}
    ).json()
    value.other_warehouse = value.call(
        "post", "warehouses", {"code": "BRANCH", "name": "Branch warehouse"}
    ).json()
    value.supplier = value.call(
        "post",
        "parties",
        {"name": "Supplier", "kind": "SUPPLIER", "tax_registration": "TEST-SUPPLIER-TAX-ID"},
    ).json()
    value.customer = value.call("post", "parties", {"name": "Customer", "kind": "CUSTOMER"}).json()
    defaults = value.call(
        "post",
        "tax-defaults/nigeria",
        {"reason": "Prepare official-source 2026 tax rules for tests"},
    ).json()
    for rule in defaults["rules"]:
        value.call(
            "post",
            f"tax-rules/{rule['id']}/approve",
            {"reason": "Eligibility and source reviewed for test company"},
        )
    value.tax_codes = {row["code"]: row for row in value.call("get", "tax-codes").json()["items"]}
    value.accounts = {row["code"]: row for row in value.call("get", "accounts").json()["items"]}
    return value


@pytest.fixture
def received(api):
    receipt = api.post(
        api.doc(
            "goods-receipts",
            [
                {
                    "product_id": api.product["id"],
                    "quantity": "10",
                    "unit_price": "100",
                }
            ],
            party_id=api.supplier["id"],
        )
    )
    return api, receipt


def stock_line(api, quantity="1", price="150", **kwargs):
    return {
        "product_id": api.product["id"],
        "quantity": quantity,
        "unit_price": price,
        "tax_code_id": api.tax_codes["NG_VAT_7_5"]["id"],
        **kwargs,
    }
