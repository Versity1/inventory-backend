# Implementation status

Baseline date: 12 December 2026. User-confirmed profile: Nigeria, Nigerian naira (NGN), Africa/Lagos.

## Delivered

| Area | Implemented behavior |
| --- | --- |
| Foundation | Django 6.1/Ninja API, SQLite local/PostgreSQL configuration, UUIDs, migrations, strict input schemas, CSRF sessions, request IDs, consistent errors, OpenAPI export |
| Identity/access | MFA TOTP and one-use recovery tokens, password reset, throttling, organization/role/warehouse permissions, separate preparation/approval/posting |
| Catalog | Stocked/non-stock/service products, units/precision, conversions, categories, barcodes, price lists |
| Inventory | Append-only movements, moving weighted average by organization/SKU, FEFO selection, lots/expiry, reservations/expiry, counts/freeze/cancel, adjustments, transit/partial transfer receipts, opening stock |
| Trading | Orders, goods receipts, GRNI matching, stocked supplier invoices and direct AP bills, coordinated sale/delivery, returns/inspection, linked credits, party credit limits |
| Accounting | Integer-kobo balanced GL, controlled accounts, AR/AP positions, payments/allocations/refunds, bounced-payment reversals, draft journals, opening AR/AP/GL, shared/exclusive cutover gate, bank statement import/matching |
| Tax | Versioned approved effective-date rules, inclusive/exclusive/group rounding, input recovery, immutable tax snapshots/registers, historical tax dates, tax-period close workpapers |
| Close | Shared/exclusive period gates, monthly close/reopen, year-end retained earnings and linked reopen reversal, reconciliation snapshots |
| Audit | Immutable business/posting events, draft before/after evidence, explicit self-approval flags, separate sanitized failed-attempt logs |
| Files/reports | Financial/stock/trade/audit reports, historical AR/AP aging, CSV/PDF/private downloads, checksums, quarantined uploads, ClamAV adapter, RSA-signed evidence packs |
| Integration | Controlled opening-balance JSON dry-run/commit manifests, durable outbox, retry/lease fencing, Celery worker/beat |
| Operations | Non-root image, local Compose, CI, exact dependency pins, restricted PostgreSQL role grants/readiness checks, local database tooling and backup/restore drill |

Commercial/stock document kinds share a normalized lifecycle header/line model; their inventory, GL, tax, matching, and audit ledgers remain distinct. This is a deliberate implementation simplification relative to the plan's separate lifecycle model names, not a generic untyped financial posting endpoint.

## Verification evidence

See [verification.json](verification.json) for recorded runtime versions, test counts, migrations, API smoke, and the local restore result. Tests cover complete workflows and failure atomicity, tenant isolation, permission revocation/replay, CSRF, MFA, tax rounding, unit costs, impairment, historical tax dates, opening imports, aging query counts, exports, signature verification, and close/reopen.

PostgreSQL-specific tests use committed transactions for the same-transaction append guard and separate connections for competing last-stock sales, idempotency insertion, close/post locks, and opening/live cutover races. Database tests check immutable privileges, deferred journal balancing, and composite organization foreign keys. SQLite skips these controls because it cannot prove PostgreSQL semantics.

## Production acceptance still required

The development baseline is runnable and testable. A production deployment has not been created. Docker Desktop's engine was unavailable on the development host, so the image/Compose services require the CI or a working Docker environment to verify. Native PostgreSQL provided real database verification instead.

Live Redis/Celery broker delivery, ClamAV daemon/signature updates, SMTP, private S3 IAM/retention, AWS KMS, production TLS/proxy settings, load/soak behavior, production monitoring/alerts, and production PITR/object-store restoration require end-to-end deployment acceptance. Tests exercise in-process outbox handlers, scanner failures/mock verdicts, local private storage, and actual local cryptographic signing/verification; they do not prove those external services.

Nigeria defaults are unapproved source-backed 2026 configuration. Rate eligibility, zero/exempt classification, recovery entitlement, 2027 successor legislation/rules, invoice content, costing variance convention, opening balances, and statutory reconciliation need the organization's accountant approval. Official reference: [National Assembly certified Nigeria Tax Act](https://nass.gov.ng/documents/download/11249). Rules explicitly cite sources; the software does not issue tax advice or file returns.

## Bounded product scope

- One currency per organization; no FX, consolidation, manufacturing, serialized inventory, payroll, fixed-asset depreciation, or automated government filing.
- Stocked sales coordinate delivery and invoice; independent pre-billing/unbilled dispatch is not enabled. Service completion is evidenced through approval.
- Taxable Nigerian advance receipts are blocked. Genuine refundable security deposits require explicit classification; supplier advances do not create an input VAT claim.
- Price differences use the approved pooled weighted-average allocation convention, with floor/impairment controls. This does not reconstruct FIFO layers or infer sold receipt quantities.
- Bank reconciliation is explicit exact matching to posted payments/reversals. It does not initiate bank transfers or fetch bank feeds.
- Opening imports accept bounded structured JSON for stock, AR, AP, and GL; they create drafts for review. Arbitrary spreadsheet ETL and automatic bulk posting are outside this baseline.
- Report date scopes are bounded where implemented; current-stock views describe current projections, while historical valuation/aging come from ledgers. Large production volumes need measured query/index/load acceptance.
- Retention policies, key custody/rotation, outbox failure replay decisions, approved access onboarding, and alert routing remain operational configuration.

Follow [operations.md](operations.md) for deployment and the original [plan](../plan.md) for the full acceptance and rollout requirements.
