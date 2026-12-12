import concurrent.futures
import threading
from datetime import date

import pytest
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, close_old_connections, connection, transaction
from django.test import Client

from apps.accounting.models import Account, AccountingPeriod, JournalEntry, JournalLine
from apps.common.errors import DomainError
from apps.common.locking import gate, posting_gates
from apps.documents.models import Document, DocumentLine
from apps.inventory.models import ValuationState
from apps.organizations.access import Context
from apps.organizations.models import Membership
from tests.conftest import stock_line

pytestmark = [pytest.mark.postgresql, pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def postgres_only():
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks, constraint triggers, and actual commits.")


@pytest.fixture
def app_role():
    if not connection.settings_dict["NAME"].startswith("test_"):
        raise AssertionError("Role tests must run only in the isolated test database.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname='versity_test_app'")
        if not cursor.fetchone():
            cursor.execute(
                "CREATE ROLE versity_test_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE"
            )
    call_command("apply_db_role", role="versity_test_app", verbosity=0)
    return "versity_test_app"


def _approved(api, quantity="1"):
    doc = api.doc("sales-invoices", [stock_line(api, quantity)], party_id=api.customer["id"])
    for action in ["submit", "approve"]:
        doc = api.call(
            "post",
            f"documents/{doc['id']}/actions",
            {"action": action, "reason": "Concurrent posting test"},
            version=doc["version"],
        ).json()
    return doc


def _concurrent_call(api, document_id, key, barrier):
    close_old_connections()
    try:
        client = Client(enforce_csrf_checks=True)
        client.cookies.update(api.client.cookies)
        barrier.wait(timeout=15)
        response = client.post(
            f"/api/v1/orgs/{api.org_id}/documents/{document_id}/post",
            data="{}",
            content_type="application/json",
            HTTP_X_CSRFTOKEN=api.token,
            HTTP_IDEMPOTENCY_KEY=key,
        )
        return response.status_code, response.json()
    finally:
        close_old_connections()


def test_committed_header_rejects_otherwise_balanced_later_append(received):
    api, receipt = received
    original = JournalEntry.objects.get(source_id=receipt["id"])
    bank = Account.objects.get(organization_id=api.org_id, code="BANK")
    expense = Account.objects.get(organization_id=api.org_id, code="EXPENSE")
    # The fixture's receipt POST has COMMITTED. This is a distinct transaction, not a savepoint.
    with pytest.raises(IntegrityError, match="versity_append_guard"):
        with transaction.atomic():
            JournalLine.objects.create(
                organization_id=api.org_id,
                entry=original,
                account=bank,
                debit_minor=1,
            )
            JournalLine.objects.create(
                organization_id=api.org_id,
                entry=original,
                account=expense,
                credit_minor=1,
            )
    assert original.lines.count() == 2


def test_deferred_journal_checks_reject_empty_and_unbalanced_commits(received):
    api, receipt = received
    original = JournalEntry.objects.get(source_id=receipt["id"])
    with pytest.raises(IntegrityError, match="versity_journal_balance"):
        with transaction.atomic():
            JournalEntry.objects.create(
                organization_id=api.org_id,
                source_id=receipt["id"],
                period=original.period,
                business_date=date(2026, 12, 1),
                description="No lines",
                event_key="invalid-empty",
            )
    with pytest.raises(IntegrityError, match="versity_journal_balance"):
        with transaction.atomic():
            journal = JournalEntry.objects.create(
                organization_id=api.org_id,
                source_id=receipt["id"],
                period=original.period,
                business_date=date(2026, 12, 1),
                description="Unbalanced",
                event_key="invalid-unbalanced",
            )
            JournalLine.objects.create(
                organization_id=api.org_id,
                entry=journal,
                account=Account.objects.get(organization_id=api.org_id, code="BANK"),
                debit_minor=100,
            )
            JournalLine.objects.create(
                organization_id=api.org_id,
                entry=journal,
                account=Account.objects.get(organization_id=api.org_id, code="EXPENSE"),
                credit_minor=99,
            )


def test_database_role_cannot_mutate_ledgers_but_can_edit_drafts(received, app_role):
    api, receipt = received
    journal = JournalEntry.objects.get(source_id=receipt["id"])
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL ROLE versity_test_app")
                cursor.execute(
                    "UPDATE accounting_journalentry SET description='forged' WHERE id=%s",
                    [journal.id],
                )
    draft = api.doc("sales-orders", [stock_line(api)], party_id=api.customer["id"])
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL ROLE versity_test_app")
            cursor.execute(
                "UPDATE documents_document SET reason='Allowed draft edit' WHERE id=%s",
                [draft["id"]],
            )
    assert Document.objects.get(pk=draft["id"]).reason == "Allowed draft edit"
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL ROLE versity_test_app")
                cursor.execute("TRUNCATE accounting_journalline")
    with pytest.raises(IntegrityError, match="versity_document_guard"):
        with transaction.atomic():
            Document.objects.filter(pk=receipt["id"]).update(reason="Forbidden history rewrite")


def test_composite_fk_rejects_foreign_organization_product(api):
    other = api.call(
        "post",
        "/api/v1/orgs",
        {
            "name": "Other company",
            "fiscal_year_start": "2026-01-01",
        },
    ).json()
    foreign_account = Account.objects.get(organization_id=other["id"], code="EXPENSE")
    draft = api.doc("sales-orders", [stock_line(api)], party_id=api.customer["id"])
    with pytest.raises(IntegrityError) as raised:
        with transaction.atomic():
            DocumentLine.objects.filter(document_id=draft["id"]).update(account=foreign_account)
    assert raised.value.__cause__.sqlstate == "23503"


def test_two_sales_of_last_unit_have_one_winner(received):
    api, receipt = received
    api.post(api.doc("sales-invoices", [stock_line(api, "9")], party_id=api.customer["id"]))
    documents = [_approved(api), _approved(api)]
    barrier = threading.Barrier(2)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_concurrent_call, api, doc["id"], f"last-item-{index}", barrier)
            for index, doc in enumerate(documents)
        ]
        results = [future.result(timeout=30) for future in futures]
    assert sorted(status for status, body in results) == [200, 409], results
    state = ValuationState.objects.get(product_id=api.product["id"])
    assert state.quantity == 0 and state.value_minor == 0


def test_concurrent_identical_idempotency_key_replays_committed_response(received):
    api, receipt = received
    doc = _approved(api)
    barrier = threading.Barrier(2)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_concurrent_call, api, doc["id"], "racing-identical-key", barrier)
            for unused in range(2)
        ]
        results = [future.result(timeout=30) for future in futures]
    assert [status for status, body in results] == [200, 200], results
    assert results[0][1] == results[1][1]
    assert JournalEntry.objects.filter(source_id=doc["id"]).count() == 1
    assert ValuationState.objects.get(product_id=api.product["id"]).quantity == 9


def test_period_share_lock_rechecks_closed_state_after_wait(api):
    membership = Membership.objects.select_related("organization", "role", "user").get(
        organization_id=api.org_id
    )
    ctx = Context(membership.organization, membership.user, membership)
    period = AccountingPeriod.objects.get(
        organization_id=api.org_id,
        starts_on=date(2026, 12, 1),
        adjustment=False,
    )
    held = threading.Event()
    release = threading.Event()
    attempted = threading.Event()
    finished = threading.Event()

    def closer():
        close_old_connections()
        try:
            with transaction.atomic():
                current = AccountingPeriod.objects.get(pk=period.pk)
                gate(current, exclusive=True)
                current.status = "CLOSED"
                current.save(update_fields=["status"])
                held.set()
                assert release.wait(15)
        finally:
            close_old_connections()

    def posting():
        close_old_connections()
        try:
            assert held.wait(15)
            attempted.set()
            with transaction.atomic():
                posting_gates(ctx, date(2026, 12, 1))
        except DomainError as exc:
            return exc.code
        finally:
            finished.set()
            close_old_connections()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        close_future = pool.submit(closer)
        post_future = pool.submit(posting)
        assert attempted.wait(15)
        assert not finished.wait(0.2)
        release.set()
        close_future.result(timeout=20)
        assert post_future.result(timeout=20) == "closed_period"


def test_opening_window_waits_for_live_commit_then_rechecks(api, monkeypatch):
    import apps.documents.posting as posting

    live = api.doc(
        "sales-invoices",
        [
            {
                "product_id": api.service["id"],
                "quantity": "1",
                "unit_price": "100",
                "tax_code_id": api.tax_codes["NG_VAT_7_5"]["id"],
            }
        ],
        party_id=api.customer["id"],
        warehouse_id=None,
    )
    opening = api.call(
        "post",
        "opening-items",
        {
            "kind": "OPENING_AR",
            "party_id": api.customer["id"],
            "amount_minor": 10000,
            "business_date": "2026-01-01",
            "due_date": "2026-01-31",
            "reference": "LEGACY-CUTOVER",
            "reason": "Opening balance race",
        },
    ).json()
    approved = []
    for document in [live, opening]:
        for action in ["submit", "approve"]:
            document = api.call(
                "post",
                f"documents/{document['id']}/actions",
                {"action": action, "reason": "Race test authorization"},
                version=document["version"],
            ).json()
        approved.append(document)
    live, opening = approved
    held, attempted, release = threading.Event(), threading.Event(), threading.Event()
    real_entry, real_gate = posting.entry, posting.cutover_gate

    def delayed_entry(ctx, document, *args, **kwargs):
        result = real_entry(ctx, document, *args, **kwargs)
        if str(document.id) == live["id"]:
            held.set()
            assert release.wait(15)
        return result

    def observed_gate(ctx, *, opening=False):
        if opening:
            attempted.set()
        return real_gate(ctx, opening=opening)

    monkeypatch.setattr(posting, "entry", delayed_entry)
    monkeypatch.setattr(posting, "cutover_gate", observed_gate)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        live_future = pool.submit(
            _concurrent_call, api, live["id"], "first-live", threading.Barrier(1)
        )
        try:
            assert held.wait(15)
            opening_future = pool.submit(
                _concurrent_call, api, opening["id"], "racing-opening", threading.Barrier(1)
            )
            assert attempted.wait(15)
            assert not opening_future.done()
        finally:
            release.set()
        assert live_future.result(timeout=20)[0] == 200
        status, body = opening_future.result(timeout=20)
        assert status == 409 and body["code"] == "opening_window_closed"
    assert JournalEntry.objects.count() == 1
