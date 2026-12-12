# Versity Stock API

Django 6.1 and Django Ninja backend for stock, purchasing, sales, Nigerian VAT workpapers, and double-entry accounting. Organizations default to Nigeria, NGN with two decimal places, and Africa/Lagos business dates.

The implementation includes working transaction workflows, migrations, PostgreSQL integrity controls, automated tests, private exports, and deployment tooling. Read [implementation status](docs/implementation-status.md) before production rollout.

## Run locally with SQLite

The checked environment uses Python 3.15.2, Django 6.1.4, and Django Ninja 1.8.0. Use Python 3.14 or 3.15 and the pinned dependencies. The existing local virtual environment is named `myenv`.

```powershell
python -m venv myenv
.\myenv\Scripts\python.exe -m pip install -r requirements.lock
Copy-Item .env.example .env
.\myenv\Scripts\python.exe manage.py migrate
.\myenv\Scripts\python.exe manage.py createsuperuser
.\myenv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

Keep an existing `.env` instead of overwriting it. Linux/macOS commands use `myenv/bin/python`. Interactive API documentation is at [localhost:8000/api/v1/docs](http://127.0.0.1:8000/api/v1/docs); the schema is [openapi.json](docs/openapi.json). Sign in through `/api/v1/auth/login` after obtaining a CSRF token. Django admin edits authentication users; business records are read-only there.

For a separate synthetic demo, run:

```powershell
.\myenv\Scripts\python.exe manage.py seed_demo --allow-self-approval
```

This creates a Nigeria/NGN organization, stock receipt, taxable sale, and explicitly approved synthetic tax configuration. Generated credentials are saved to the ignored `.secrets/demo-login-sqlite.json` file. Self-approval is an explicit demo choice; ordinary organizations require an independent approver.

## Exercise PostgreSQL

SQLite supports local functional development. PostgreSQL is authoritative for row locks, concurrency, composite tenant foreign keys, deferred journal validation, and immutable ledger guards.

On this Windows workspace a private PostgreSQL 18.7 instance can run without Docker:

```powershell
.\myenv\Scripts\python.exe scripts/dev_postgres.py download
.\myenv\Scripts\python.exe scripts/dev_postgres.py start
.\myenv\Scripts\python.exe scripts/with_postgres.py manage.py migrate
.\myenv\Scripts\python.exe scripts/with_postgres.py manage.py apply_db_role --role versity_app
.\myenv\Scripts\python.exe scripts/with_postgres.py -m pytest -q
```

The helper binds only to `127.0.0.1:5438` and stores generated development passwords in ignored `.postgres/credentials.json`. It defaults to the migration owner. Set `VERSITY_DB_PROFILE=app` when running the server to exercise the restricted application role. Use the owner for migrations, tests, and the backup drill; never use it for a production web process. `scripts/dev_postgres.py stop` stops this local cluster.

Alternatively use `compose.yaml` for a local PostgreSQL/Redis/ClamAV environment. Stop the native PostgreSQL instance first because they share port 5438:

```powershell
docker compose up -d db redis clamav
docker compose run --rm web python manage.py migrate
docker compose up -d web worker scheduler
```

Compose deliberately uses development settings and credentials. [Operations](docs/operations.md) describes production roles, TLS, private storage, mail, signing, workers, backups, and release checks.

## API conventions

- Base: `/api/v1`; tenant routes: `/api/v1/orgs/{org_id}`. Membership and permissions are checked for each request.
- Authentication: Django session cookie, CSRF token in `X-CSRFToken`, including login. Pass browser `credentials: "include"` and use the rotated token returned after login.
- Mutating tenant requests: `Idempotency-Key`. Retry the same operation with the same key and payload to replay its committed status and response.
- Draft edits and submit/approve/cancel: `If-Match: "1"` with the current document version. Posting uses the approved version plus idempotency.
- Correlation: optional `X-Request-Id`, echoed in responses.
- Monetary totals: integer minor units; `10000` is NGN 100.00. Quantities, rates, and unit prices are decimal strings. A unit price is in naira per entered unit.
- Documents: create draft → submit → independent approval → post. Posted financial/stock entries are append-only; corrections use linked returns, credits, reversals, or approved adjustment documents.
- Missing tax rules fail explicitly. Nigeria defaults are drafts bounded to 2026 and must be reviewed before approval. Successor rules and product classification are configuration work.

See [API examples](docs/api-examples.md) for a complete purchase/sale flow, settlements, opening imports, and reports.

## Development checks

```powershell
.\myenv\Scripts\ruff.exe check apps config tests scripts manage.py
.\myenv\Scripts\ruff.exe format --check apps config tests scripts manage.py
.\myenv\Scripts\python.exe manage.py check
.\myenv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\myenv\Scripts\python.exe -m pytest -q
.\myenv\Scripts\python.exe scripts/with_postgres.py -m pytest -q
.\myenv\Scripts\python.exe manage.py export_openapi
```

Tests create isolated databases and synthetic data. PostgreSQL tests use separate committed transactions for append guards and concurrent connections for races; Django `TestCase`'s single wrapping transaction would conceal these behaviors. CI repeats functional and PostgreSQL checks and builds the image.

## Structure

`apps/documents` provides typed commercial and stock document headers, lines, approvals, matching, and posting. Inventory, accounting, taxation, and audit ledgers remain separate relational modules and post atomically. Purchasing and sales API resources map to explicit document kinds instead of duplicating lifecycle tables. `apps/common/db_integrity.py` installs PostgreSQL-only guards through a reversible migration. `apps/integrations` owns controlled opening imports and the durable outbox. `apps/reporting` owns reproducible report queries, exports, quarantine, scanning, and signed evidence packs.

The original design and acceptance scenarios remain in [plan.md](plan.md).
