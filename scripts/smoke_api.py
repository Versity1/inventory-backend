"""Smoke-test the running local API using private, generated synthetic demo credentials."""

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/api/v1")
    parser.add_argument("--database", choices=["sqlite", "postgresql"], default="postgresql")
    options = parser.parse_args()
    parsed = urlparse(options.base_url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.scheme != "http":
        raise RuntimeError(
            "Synthetic-credential smoke tests are restricted to the local development API."
        )
    credentials = json.loads(
        (ROOT / ".secrets" / f"demo-login-{options.database}.json").read_text(encoding="utf-8")
    )
    session = requests.Session()
    base = options.base_url.rstrip("/")
    checks = {}

    def get(path):
        response = session.get(f"{base}/{path}", timeout=30)
        response.raise_for_status()
        return response

    checks["liveness"] = get("health/live").json()["status"] == "ok"
    checks["readiness"] = get("health/ready").json()["status"] == "ready"
    csrf = get("auth/csrf").json()["csrf_token"]
    response = session.post(
        f"{base}/auth/login",
        json={"username": credentials["username"], "password": credentials["password"]},
        headers={"X-CSRFToken": csrf},
        timeout=30,
    )
    response.raise_for_status()
    csrf = response.json()["csrf_token"]
    checks["session_login"] = get("auth/me").json()["username"] == credentials["username"]
    org = f"orgs/{credentials['organization_id']}"
    today = datetime.now(ZoneInfo("Africa/Lagos")).date().isoformat()
    checks["naira_profile"] = get(org).json()["currency"] == "NGN"
    checks["stock_balance"] = bool(get(f"{org}/stock/balances").json()["rows"])
    controls = get(f"{org}/reports/reconciliation?as_of={today}").json()
    checks["reconciliation"] = controls["balanced"]
    documents = get(f"{org}/documents?kind=SALES_INVOICE&status=POSTED").json()["items"]
    invoice = get(f"{org}/documents/{documents[0]['id']}/pdf")
    checks["invoice_pdf"] = invoice.content.startswith(b"%PDF-")
    import uuid

    key = uuid.uuid4().hex
    payload = {"kind": "inventory-valuation", "as_of": today, "format": "csv"}
    headers = {"X-CSRFToken": csrf, "Idempotency-Key": key}
    response = session.post(f"{base}/{org}/report-runs", json=payload, headers=headers, timeout=30)
    response.raise_for_status()
    queued = response.json()
    retry = session.post(f"{base}/{org}/report-runs", json=payload, headers=headers, timeout=30)
    retry.raise_for_status()
    checks["queued_export_replay"] = (
        response.status_code == retry.status_code == 202 and retry.json() == queued
    )
    subprocess.run(
        [sys.executable, "manage.py", "process_outbox", "--limit", "100"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    run = get(f"{org}/report-runs/{queued['id']}").json()
    exported = get(f"{org}/report-runs/{queued['id']}/download")
    checks["private_csv"] = (
        run["status"] == "COMPLETE"
        and hashlib.sha256(exported.content).hexdigest() == run["checksum"]
    )
    checks["openapi"] = "paths" in get("openapi.json").json()
    if not all(checks.values()):
        raise RuntimeError(
            f"Smoke checks failed: {[key for key, passed in checks.items() if not passed]}"
        )
    (ROOT / "docs" / "http-smoke.json").write_text(
        json.dumps({"database": options.database, "checks": checks, "all_passed": True}, indent=2),
        encoding="utf-8",
    )
    print(
        f"HTTP API smoke passed: {len(checks)} checks, including committed export replay and checksum download."
    )


if __name__ == "__main__":
    main()
