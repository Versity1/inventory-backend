import json
import secrets
from datetime import date

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.test import Client
from django.utils import timezone

from apps.identity.models import User


class Command(BaseCommand):
    help = "Create synthetic Nigeria/NGN demo data and save generated credentials to a private local file."

    def add_arguments(self, parser):
        parser.add_argument("--allow-self-approval", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG or not options["allow_self_approval"]:
            raise CommandError(
                "Use local settings and explicitly pass --allow-self-approval for this synthetic demo."
            )
        if User.objects.filter(username="demo_owner").exists():
            self.stdout.write("Demo user already exists; no data was changed.")
            return
        password = secrets.token_urlsafe(24)
        User.objects.create_user(
            "demo_owner", password=password, email="demo-owner@example.invalid"
        )
        # Exercise actual public command endpoints rather than bypassing the posting services.
        client = Client(enforce_csrf_checks=True, HTTP_HOST="localhost")
        token = client.get("/api/v1/auth/csrf").json()["csrf_token"]
        response = client.post(
            "/api/v1/auth/login",
            data=json.dumps({"username": "demo_owner", "password": password}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )
        if response.status_code != 200:
            raise CommandError("Could not establish the demo API session.")
        token = response.json()["csrf_token"]
        today = timezone.localdate()
        org_id = None

        def call(path, data):
            url = path if path.startswith("/api/") else f"/api/v1/orgs/{org_id}/{path}"
            response = client.post(
                url,
                data=json.dumps(data),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
                HTTP_IDEMPOTENCY_KEY=secrets.token_hex(16),
            )
            if response.status_code not in {200, 201, 202}:
                raise CommandError(f"Demo setup failed at {path}: HTTP {response.status_code}.")
            return response.json()

        org = call(
            "/api/v1/orgs",
            {
                "name": "Versity Stock Demo",
                "fiscal_year_start": date(today.year, 1, 1).isoformat(),
                "currency": "NGN",
                "timezone": "Africa/Lagos",
                "jurisdiction": "NG",
                "tax_registration": "SYNTHETIC-DEMO-NOT-A-REAL-REGISTRATION",
                "allow_self_approval": True,
            },
        )
        org_id = org["id"]
        unit = call("units", {"code": "EA", "name": "Each"})
        warehouse = call("warehouses", {"code": "MAIN", "name": "Demo warehouse"})
        product = call(
            "products", {"sku": "DEMO-001", "name": "Demo stock item", "base_unit_id": unit["id"]}
        )
        supplier = call(
            "parties",
            {"name": "Synthetic supplier", "kind": "SUPPLIER", "tax_registration": "DEMO-SUPPLIER"},
        )
        customer = call("parties", {"name": "Synthetic customer", "kind": "CUSTOMER"})
        defaults = call(
            "tax-defaults/nigeria", {"reason": "Synthetic demo only; no statutory filing"}
        )
        for rule in defaults["rules"]:
            call(
                f"tax-rules/{rule['id']}/approve", {"reason": "Explicit synthetic 2026 demo policy"}
            )

        def post_document(document):
            for action in ["submit", "approve"]:
                response = client.post(
                    f"/api/v1/orgs/{org_id}/documents/{document['id']}/actions",
                    data=json.dumps({"action": action, "reason": "Synthetic demo authorization"}),
                    content_type="application/json",
                    HTTP_X_CSRFTOKEN=token,
                    HTTP_IDEMPOTENCY_KEY=secrets.token_hex(16),
                    HTTP_IF_MATCH=f'"{document["version"]}"',
                )
                if response.status_code != 200:
                    raise CommandError("Demo approval failed.")
                document = response.json()
            return call(f"documents/{document['id']}/post", {})

        post_document(
            call(
                "goods-receipts",
                {
                    "business_date": today.isoformat(),
                    "party_id": supplier["id"],
                    "warehouse_id": warehouse["id"],
                    "reason": "Synthetic opening purchase receipt",
                    "lines": [
                        {
                            "product_id": product["id"],
                            "quantity": "100",
                            "unit_price": "1000",
                        }
                    ],
                },
            )
        )
        tax_codes = client.get(f"/api/v1/orgs/{org_id}/tax-codes").json()["items"]
        standard = next(code for code in tax_codes if code["code"] == "NG_VAT_7_5")
        post_document(
            call(
                "sales-invoices",
                {
                    "business_date": today.isoformat(),
                    "party_id": customer["id"],
                    "warehouse_id": warehouse["id"],
                    "reason": "Synthetic demo sale",
                    "lines": [
                        {
                            "product_id": product["id"],
                            "quantity": "3",
                            "unit_price": "1500",
                            "tax_code_id": standard["id"],
                        }
                    ],
                },
            )
        )
        credential_path = settings.BASE_DIR / ".secrets" / f"demo-login-{connection.vendor}.json"
        credential_path.parent.mkdir(parents=True, exist_ok=True)
        credential_data = json.dumps(
            {
                "username": "demo_owner",
                "password": password,
                "organization_id": org_id,
                "warning": "Synthetic local development data only.",
            },
            indent=2,
        )
        transaction.on_commit(lambda: credential_path.write_text(credential_data, encoding="utf-8"))
        self.stdout.write(
            self.style.SUCCESS(
                f"Created Nigeria/NGN synthetic demo. Credentials are in {credential_path}; none were printed."
            )
        )
