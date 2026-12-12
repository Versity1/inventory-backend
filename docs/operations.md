# Deployment and operations

## Environment and roles

Use Python 3.14/3.15, the exact reviewed `requirements.lock`, PostgreSQL 15+ (development verification uses 18.7), Redis, a private ClamAV service, private S3-compatible AWS storage, and an asymmetric AWS KMS signing key. The supplied Dockerfile runs Gunicorn as a non-root user. Compose is a local integration setup; it is not production configuration.

Set `DJANGO_SETTINGS_MODULE=config.settings.production`, a random `DJANGO_SECRET_KEY` of at least 50 characters, explicit `DJANGO_ALLOWED_HOSTS`, HTTPS `FRONTEND_ORIGINS`, and a PostgreSQL `DATABASE_URL` with `sslmode=verify-full` and a valid CA path. Keep secrets outside source control. A proxy must strip client-supplied forwarding headers before enabling `DJANGO_TRUST_PROXY_HEADERS=true`. Serve HTTPS, static admin assets from `collectstatic`, and restrict request-body size and request rates at the proxy.

Create separate migration-owner and application-login roles. The application role must not own the database/schema/tables, inherit owner membership, hold CREATE/CREATEROLE/CREATEDB/superuser privileges, or change replication/trigger settings. As the owner, apply migrations then run `manage.py apply_db_role --role YOUR_APP_ROLE`. This grants ordinary CRUD but removes UPDATE/DELETE/TRUNCATE from immutable ledgers and audit evidence. Repeat the grant command after migrations that introduce tables. Use the restricted role for web, worker, and scheduler. The readiness probe checks selected ownership, privilege, tenant-FK, and trigger controls; it supplements explicit infrastructure role review.

Never make `migrate` part of each web worker's startup. Run a single migration job, validate schema/privileges, deploy compatible processes, then switch traffic. Test a restore before destructive migration changes.

## Private services

| Variables | Purpose |
| --- | --- |
| `CELERY_BROKER_URL` | Private authenticated Redis, durable broker and restricted network access |
| `CLAMAV_HOST`, `CLAMAV_PORT` | Private ClamAV INSTREAM endpoint; monitor freshclam signatures |
| `PRIVATE_STORAGE_BACKEND=s3`, `S3_PRIVATE_BUCKET` | Block public access; encryption, retention, lifecycle, and least-privilege IAM |
| `S3_KMS_KEY_ID` | Optional dedicated storage encryption key |
| `EVIDENCE_SIGNING_PROVIDER=aws-kms`, `EVIDENCE_KMS_KEY_ID` | Asymmetric RSA SIGN_VERIFY key, RSA-PSS SHA-256 signing |
| `AWS_DEFAULT_REGION` / workload identity | Region and short-lived credentials for storage/KMS; do not embed access keys |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD` | Password recovery delivery through Django mailers |
| `SMTP_USE_TLS`, `SMTP_USE_SSL`, `DEFAULT_FROM_EMAIL` | Default STARTTLS/587; SSL/465 requires disabling STARTTLS |

Production fails deployment checks for missing private storage, ClamAV, evidence signing, or SMTP. It enforces MFA for privileged organization actions, secure session/CSRF cookies, HTTPS redirect, HSTS, explicit PostgreSQL TLS, and DEBUG off. Configure and verify real services; passing a configuration check does not prove connectivity, retention, or IAM correctness.

For a local-only evidence test, `manage.py generate_dev_signing_key` creates an ignored development RSA key. Set `EVIDENCE_SIGNING_PROVIDER=local-development` and `EVIDENCE_LOCAL_KEY` to its path under local DEBUG settings. Production does not permit this provider.

## Workers and failure recovery

Opening-balance posts acquire a transaction-scoped exclusive PostgreSQL advisory gate for their organization; ordinary posts share that gate. This serializes the rare cutover check against the first live commit across fiscal years without serializing ordinary posts with each other. After live journal activity commits, additional opening balances are rejected. Live postings cannot predate an established opening cutover date.

Run `celery -A config.celery:app worker --loglevel=info` and one `celery -A config.celery:app beat --loglevel=info` scheduler. Windows development can use `manage.py process_outbox --limit 100` without Redis; scheduled reservation expiry additionally needs the scheduler or direct `apps.inventory.tasks.expire_reservations()` invocation. Production workers should run on Linux.

Business posting writes the durable outbox in the same transaction as inventory, tax, journals, and posting audit events. Workers claim short leases using PostgreSQL SKIP LOCKED, retry with backoff, and fence stale attempts. A crash after generation can leave an unreferenced private object; reconcile storage to referenced attachments/exports before lifecycle deletion. Do not purge evidence through an unaudited endpoint.

Monitor pending/processing age, failed events, attempts, report failure rates, scan failures, signature age, reservation lag, database lock/deadlock events, request error rates, and reconciliation differences. A stale scanner fails closed. Unknown outbox events fail and retry; they are not silently acknowledged. A `document.posted` event is an internal completion acknowledgement, not an external notification integration.

Liveness: `GET /api/v1/health/live`. Readiness: `GET /api/v1/health/ready`. Structured logs include request IDs and sanitized failure codes; configure central collection/retention and alert routing in the deployment platform. Keep user-entered document details and secrets out of operational logging.

## Backups and restore

Use encrypted PostgreSQL backups plus WAL/PITR for the business RPO/RTO, off-site retention, private object-store versioning/backups, and separately controlled KMS public-key/manifest verification records. Retain secrets/configuration needed to recover service without disclosing signing private material.

The repository provides a restricted local drill:

```powershell
.\myenv\Scripts\python.exe scripts/with_postgres.py scripts/verify_backup_restore.py
```

It dumps the local `versity` database, restores into a fresh randomly named scratch database, compares exact row checksums and ledger totals for source, stock, tax, allocations, and audit tables, writes verification evidence to ignored `.postgres/backups`, and drops only the scratch database it created. The source database is read-only to the drill. This proves a logical development restore; it does not test production PITR, private object recovery, external signing services, or a timed RTO.

Production rehearsal must restore a representative backup to an isolated environment using owner credentials, reapply restricted application privileges, check readiness and every GL/subledger control, verify private-file checksums and evidence signatures, run API smoke flows, and record duration and recovery point. Re-enable writes only after the restored instance is accepted.

## Release checks

Run Ruff, Django checks, migration drift checks, SQLite functional tests, PostgreSQL transaction/concurrency tests, image build, and dependency review. Run `manage.py check --deploy` with the actual production environment, verify the non-owner runtime role and end-to-end mail/Redis/ClamAV/S3/KMS connections, and rehearse backup/restore. Add load/soak tests using expected SKU/document/warehouse volumes and operational alert delivery.

Get accountant acceptance for opening control totals, VAT classifications/recovery, invoice layout, price-variance allocation, impairment, recognition, and period/year close. Review Nigeria's 2027 tax changes and publish successor effective-dated rules before 2027 postings; supplied defaults deliberately end on 31 December 2026. The API produces VAT workpapers and supports evidence; it does not perform government filing, electronic-invoice submission, WHT returns, or corporate-income-tax calculation.
