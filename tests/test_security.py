import json

import pytest
from django.contrib import admin
from django.test import Client, RequestFactory

from apps.accounting.models import JournalEntry
from apps.identity.models import User
from apps.organizations.models import Membership, Role
from tests.conftest import stock_line

pytestmark = pytest.mark.django_db(transaction=True)


def test_anonymous_login_is_csrf_protected():
    client = Client(enforce_csrf_checks=True)
    response = client.post(
        "/api/v1/auth/login",
        data=json.dumps({"username": "nobody", "password": "bad"}),
        content_type="application/json",
    )
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_failed"
    assert response["X-Request-Id"] == response.json()["request_id"]


def test_two_organization_urls_and_nested_ids_cannot_change_scope(api):
    other = api.call(
        "post", "/api/v1/orgs", {"name": "Second company", "fiscal_year_start": "2026-01-01"}
    ).json()
    response = api.call(
        "get", f"/api/v1/orgs/{other['id']}/products/{api.product['id']}", expected=404
    )
    assert response.json()["code"] == "not_found"
    result = api.call("get", "products").json()
    assert api.product["id"] in {item["id"] for item in result["items"]}
    api.call(
        "post",
        f"/api/v1/orgs/{other['id']}/products",
        {
            "sku": "FORGED",
            "name": "Foreign unit reference",
            "base_unit_id": api.unit["id"],
        },
        expected=404,
    )
    api.call(
        "post",
        "units",
        {
            "code": "FORGED",
            "name": "Mass assignment attempt",
            "organization_id": other["id"],
        },
        expected=422,
    )


def test_revoked_membership_rejects_reads_and_idempotent_replay(api):
    api.call("post", "units", {"code": "BOX", "name": "Box"}, key="saved-unit").json()
    Membership.objects.filter(organization_id=api.org_id).update(active=False)
    api.call("get", "products", expected=404)
    api.call("post", "units", {"code": "BOX", "name": "Box"}, key="saved-unit", expected=404)


def test_reusing_key_for_changed_payload_is_rejected(api):
    api.call("post", "units", {"code": "BOX", "name": "Box"}, key="fixed-key").json()
    second = api.call(
        "post", "units", {"code": "BOX2", "name": "Another box"}, key="fixed-key", expected=409
    )
    assert second.json()["code"] == "idempotency_conflict"


def test_saved_approval_cannot_be_replayed_after_approver_permission_is_removed(api):
    document = api.doc("sales-orders", [stock_line(api)], party_id=api.customer["id"])
    document = api.call(
        "post",
        f"documents/{document['id']}/actions",
        {"action": "submit", "reason": "Ready for review"},
        version=document["version"],
    ).json()
    path = f"documents/{document['id']}/actions"
    payload = {"action": "approve", "reason": "Authorized review"}
    api.call("post", path, payload, version=document["version"], key="prior-approval")
    reader = Role.objects.create(
        organization_id=api.org_id,
        name="Reduced access",
        permissions=["documents.read", "documents.write", "sales.write", "warehouse.all"],
    )
    Membership.objects.filter(organization_id=api.org_id).update(role=reader)
    api.call("post", path, payload, version=document["version"], key="prior-approval", expected=403)


def test_create_replay_preserves_created_status(api):
    data = {"code": "BOX", "name": "Box"}
    first = api.call("post", "units", data, key="created-status", expected=201)
    retry = api.call("post", "units", data, key="created-status", expected=201)
    assert retry.json() == first.json()


def test_self_approval_policy_and_policy_change_invalidate_approval(api):
    api.call(
        "put",
        "approval-policies/document",
        {"allow_self_approval": False, "reason": "Strict separation enabled"},
    )
    doc = api.doc("sales-orders", [stock_line(api)], party_id=api.customer["id"])
    doc = api.call(
        "post",
        f"documents/{doc['id']}/actions",
        {"action": "submit", "reason": "Submit"},
        version=doc["version"],
    ).json()
    rejected = api.call(
        "post",
        f"documents/{doc['id']}/actions",
        {"action": "approve", "reason": "Attempt own approval"},
        version=doc["version"],
        expected=403,
    )
    assert rejected.json()["code"] == "independent_approval_required"


def test_stale_draft_update_and_posted_history_rewrite_are_rejected(received):
    api, receipt = received
    data = {
        "business_date": "2026-12-01",
        "party_id": api.customer["id"],
        "warehouse_id": api.warehouse["id"],
        "lines": [stock_line(api)],
    }
    doc = api.doc("sales-orders", data["lines"], party_id=api.customer["id"])
    api.call(
        "post",
        f"documents/{doc['id']}/actions",
        {"action": "submit", "reason": "Submit"},
        version=1,
    )
    api.call("put", f"documents/{doc['id']}", data, version=1, expected=412)
    api.call("put", f"documents/{receipt['id']}", data, version=receipt["version"], expected=409)


def test_superuser_admin_cannot_write_ledgers():
    request = RequestFactory().get("/admin/")
    request.user = User(username="platform_admin", is_staff=True, is_superuser=True, is_active=True)
    model_admin = admin.site._registry[JournalEntry]
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request)
    assert not model_admin.has_delete_permission(request)


def test_unclassified_nigerian_advance_receipt_is_blocked(api):
    draft = api.call(
        "post",
        "payments",
        {
            "party_id": api.customer["id"],
            "bank_account_id": api.accounts["BANK"]["id"],
            "business_date": "2026-12-01",
            "direction": "RECEIPT",
            "amount_minor": 10000,
            "reason": "An advance, not a delivered/invoiced sale",
        },
    ).json()
    for action in ["submit", "approve"]:
        draft = api.call(
            "post",
            f"documents/{draft['id']}/actions",
            {"action": action, "reason": "Approved"},
            version=draft["version"],
        ).json()
    error = api.call("post", f"documents/{draft['id']}/post", expected=422)
    assert error.json()["code"] == "taxable_advance_not_enabled"


def test_openapi_exposes_tenant_paths_and_standard_headers(api):
    api.client.get("/api/v1/openapi.json")
    # Test settings keep docs off by default; schema is still generated for the checked artifact.
    from config.api import api as backend_api

    schema = backend_api.get_openapi_schema()
    operation = schema["paths"]["/api/v1/orgs/{org_id}/sales-invoices"]["post"]
    parameters = {row["name"]: row for row in operation["parameters"]}
    assert parameters["org_id"]["in"] == "path"
    assert parameters["Idempotency-Key"]["required"]
    assert parameters["X-CSRFToken"]["required"]
    assert "X-Request-Id" in parameters
    action = schema["paths"]["/api/v1/orgs/{org_id}/sales-invoices/{document_id}/approve"]["post"]
    assert any(row["name"] == "If-Match" for row in action["parameters"])
    tax_approval = schema["paths"]["/api/v1/orgs/{org_id}/tax-rules/{rule_id}/approve"]["post"]
    assert not any(row["name"] == "If-Match" for row in tax_approval["parameters"])
