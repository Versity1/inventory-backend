# Versity Stock Backend Development Plan

**Prepared:** 12 December 2026  
**Status:** Implemented development baseline; production acceptance remains  
**Revision:** Architecture and accounting review incorporated; Nigeria/NGN confirmed  
**Product:** Versity Stock  
**Required stack:** Python 3, Django 6.1, Django Ninja, SQLite for local development, PostgreSQL for production.

**Implementation:** See [README.md](README.md) for setup, [implementation status](docs/implementation-status.md) for delivered behavior and release gates, and [API examples](docs/api-examples.md) for the frontend contract. This document retains the full design and rollout requirements; code completion alone does not certify a production deployment.

## 1. Product objective

Build an API backend that lets a business know what stock it owns, where that stock is, what it costs, what it has sold, what customers owe, what it owes suppliers, and how those activities affect its accounts and taxes.

Every posted business transaction must have a traceable source document, an authorized actor, consistent inventory and financial effects, and enough retained evidence for an accountant or auditor to reproduce the result.

The first release targets a trading business with multiple warehouses. Industry-specific requirements will be confirmed during discovery; the product name does not imply a university-specific workflow.

## 2. Scope and planning assumptions

### First production release

- Organization settings, branches, warehouses, storage locations, users, roles, and approval policies.
- Product catalog with stocked, non-stock, and service items, SKUs, barcodes, categories, price lists, units of measure, and purchase/sale unit conversions.
- Stock receipts, reservations, sales issues, transfers, counts, adjustments, returns, and opening balances.
- Perpetual inventory valuation and cost of goods sold (COGS).
- Purchase orders, goods receipts, matched supplier invoices, direct non-PO supplier bills, supplier credits, and supplier payments.
- Sales orders, customer invoices, customer credits, customer receipts, and refunds.
- A focused double-entry accounting ledger, receivables, payables, payment reversals, expense journals, bank reconciliation, period close, and fiscal year-end close.
- Configurable tax calculations, tax transaction registers, and accountant-reviewed return workpapers.
- Inventory, commercial, accounting, tax, and audit reports, with CSV exports, selected PDF documents, and signed audit evidence packs.
- Secure APIs, administrative tools, monitoring, backups, and production deployment.

### Initial defaults

| Decision | Planning default | Confirmation point |
| --- | --- | --- |
| Organization model | Organization-scoped records; pilot one legal entity with multiple warehouses | Discovery |
| Request scope | Every tenant endpoint includes `/orgs/{org_id}/`; session state never chooses the organization | Foundation |
| Currency | NGN (Nigerian naira), integer kobo for posted amounts; one currency per organization | Confirmed by user |
| Costing | Perpetual moving weighted average per organization and SKU; damaged/scrap goods excluded from the normal valuation pool | Before inventory implementation |
| Negative stock | Disallowed, including concurrent sales and reservations | Before stock posting |
| Accounting | Accrual accounting with perpetual inventory | Accountant review in discovery |
| Sales recognition | Stocked lines recognized with coordinated delivery/invoice posting; non-stock/service lines use approved completion rules; advances remain deposits | Before sales implementation |
| Tax jurisdiction | Nigeria (NG); effective-dated, explicitly approved VAT rules and workpapers | Confirmed by user; accountant approves classification and eligibility |
| Time handling | Store timestamps in UTC; configure business timezone and local reporting dates | Discovery |
| Traceability | Lot and expiry tracking available when required; serialized inventory is a separate scope decision | Before catalog models |
| Approvals | Independent approval by default; explicit pilot policy may permit and flag self-approval where allowed | Before role setup |
| Delivery scope | Retain the full first-release scope; rebaseline to 28-36 weeks with a 32-week planning baseline | Discovery and staffing review |

### Later releases

Manufacturing and bills of materials, payroll, fixed assets, multi-currency accounting, intercompany transactions, consignment, offline synchronization, demand forecasting, SaaS billing, marketplace integrations, and automated statutory filing are outside the initial release. FIFO or another valuation method requires a separately designed migration and validation; it is not a switch on existing posted stock.

## 3. Technology and compatibility

| Component | Proposed choice | Purpose |
| --- | --- | --- |
| Runtime | Python 3.14, latest supported patch | Consistent local, CI, and production runtime |
| Framework | Django 6.1, latest approved 6.1 patch | ORM, migrations, authentication, administration, transactions |
| API | Compatible stable Django Ninja and Pydantic versions | Typed request/response schemas and generated OpenAPI documentation |
| Local databases | SQLite onboarding profile plus Docker PostgreSQL 18 domain-development profile | SQLite for quick setup/unit checks; PostgreSQL is the team default for inventory, finance, tax, and reports |
| Production database | PostgreSQL 18 with Psycopg 3 | Transactional posting, row locks, exact numeric storage, production reporting |
| CI and staging database | Same PostgreSQL major version as production | Verify production behavior throughout development |
| Background processing | Celery workers with Redis; dependency integration proven in Week 2 | Durable outbox delivery, exports, scanning dispatch, scheduled operational jobs |
| Files | Local media in development; private object storage in production | Attachments, invoice PDFs, generated reports |
| PDF rendering | ReportLab PDF Toolkit, with pinned fonts and required image dependencies | Programmatic invoice, credit-note, and report layouts; render a sample in the production image in Week 2 |
| MFA | django-otp candidate, with TOTP and recovery-token integration verified in Week 2 | Privileged-user MFA without inventing an OTP algorithm |
| Attachment scanning | Isolated ClamAV `clamd` service plus FreshClam signature updates | Worker-driven quarantine-to-clean promotion; scanner failures leave attachments quarantined |
| Verification | pytest, pytest-django, Ruff, type checking, dependency scanning | Business correctness and maintainability |
| Packaging and deployment | Locked dependencies, Docker image, Gunicorn WSGI behind an HTTPS reverse proxy | Reproducible releases; synchronous transactional services |

Django 6.1 supports the proposed Python version. Django Ninja's published package metadata declares Django 6.1 and Python 3.14 support. During Phase 1, Week 2, install the complete candidate stack in the production Docker base image: Django Ninja/Pydantic, Psycopg 3 against PostgreSQL 18, Celery/Redis, django-otp, ReportLab and its image/font dependencies, and the ClamAV integration. Exercise schema generation, CSRF/session login, MFA enrollment/challenge/recovery, migrations, a retried worker task, attachment scanning, and a rendered sample PDF. Lock versions only after this compatibility gate passes. If a dependency fails, resolve its version or choose a documented compatible Python 3 minor version before domain implementation. [Django 6.1 release notes](https://docs.djangoproject.com/en/6.1/releases/6.1/), [Django Ninja package metadata](https://pypi.org/project/django-ninja/).

As checked on the preparation date, Django lists 6.1.4 as the latest official patch. Its mainstream support ends in April 2027 and extended support ends in December 2027. Start development on the requested 6.1 series. Add an explicit checkpoint when Django 6.2 LTS is released, currently scheduled for April 2027: rerun the complete dependency, migration, concurrency, and reporting suites, rehearse the upgrade in staging, and target the latest validated 6.2 LTS patch before pilot. If its release or a dependency slips, record a dated upgrade decision at the pilot gate and complete the upgrade before 6.1 security support ends. [Django downloads and support schedule](https://www.djangoproject.com/download/).

ReportLab is the selected PDF engine, not an assumption that the container needs no native/image dependencies. Validate required wheels, fonts, text shaping, and multilingual output using the actual invoice layout. ClamAV runs as a separate service with signature freshness monitored operationally. [ReportLab installation](https://docs.reportlab.com/install/Installation/), [ClamAV scanning](https://docs.clamav.net/manual/Usage/Scanning.html), [ClamAV signature updates](https://docs.clamav.net/manual/Usage/SignatureManagement.html).

Django 6.1 documents PostgreSQL 15+ and SQLite 3.37+ support. Verify actual runtime versions during setup rather than assuming a machine's installed database is suitable. [Django database requirements](https://docs.djangoproject.com/en/6.1/ref/databases/).

## 4. Architecture

Use a modular Django monolith with one authoritative relational database. Keep stock, costing, invoices, journals, and posting audit events inside the same database transaction. Separate services can be considered later when measured operational needs justify them.

```text
API clients / administrative interface
                  |
    Django Ninja /api/v1/orgs/{org_id}
     authentication + scoped permissions
                  |
       Application command services
     approvals + validation + idempotency
                  |
  Inventory | Purchasing | Sales | Tax | Accounting
                  |
       Django ORM + atomic transactions
                  |
       SQLite locally / PostgreSQL in production
                  |
       Transactional outbox -> background workers
                             exports / notifications
```

- Routers handle HTTP concerns; schemas explicitly define public fields.
- Command services enforce business rules and own transaction boundaries.
- Query/selectors provide organization-scoped reads and reporting queries.
- Models define relationships and database constraints.
- Pure Python calculators handle prices, taxes, rounding, and costing.
- All entry points, including administrative actions, imports, and workers, call the same command services.
- Django Admin exposes ledger, movement, tax transaction, and posted document models through read-only `ModelAdmin` classes with add/change/delete and bulk-write actions disabled, including for superusers. Draft preparation and posting use dedicated service-backed interfaces; a Django superuser does not bypass database constraints or command rules.
- Avoid business-critical posting in Django signals; explicit orchestration makes ordering and rollback reviewable.
- Inventory and financial posting remain synchronous. Workers must never be responsible for making a completed sale financially consistent.

### Proposed project structure

```text
inventory-backend/
  manage.py
  pyproject.toml
  requirements.lock
  .env.example
  config/
    api.py
    urls.py
    settings/{base,local,test,production}.py
    wsgi.py
    celery.py
  apps/
    common/           # IDs, money/quantity utilities, errors, idempotency
    organizations/    # Organizations, branches, warehouses, memberships
    identity/         # Custom user, authentication, roles, access policies
    catalog/          # Products, barcodes, units, conversions, price lists
    inventory/        # Movements, balances, reservations, counts, valuation
    purchasing/       # Orders, receipts, supplier invoices and returns
    sales/            # Orders, fulfillment, customer invoices and returns
    accounting/       # Accounts, journals, AR/AP, settlements, periods
    taxation/         # Tax codes, effective rules, calculations, registers
    reporting/        # Report definitions, snapshots, exports
    audit/            # Business audit events and evidence references
    integrations/     # Outbox, external references, future adapters
  tests/
    unit/
    integration/
    api/
    concurrency/
  docs/
    architecture/
    accounting/
    operations/
  deployment/
  plan.md
```

Create a custom user model before the first migration. Within each domain, add `models.py`, `schemas.py`, `api.py`, `services.py`, `selectors.py`, and tests as needed; split files only when their size or responsibilities justify it.

## 5. Organization boundaries, roles, and approvals

Every business record belongs to an organization. Warehouse access is a further restriction inside that boundary. Every tenant request names its organization in `/api/v1/orgs/{org_id}/...`; validate the authenticated user's active membership for that organization on every request. Resolve all nested IDs within this scope, and reject a conflicting organization in the body. A remembered UI preference may choose the next navigation URL but never determines the scope of a submitted request. This keeps two browser tabs working on different organizations independent.

| Role | Main responsibilities |
| --- | --- |
| Business owner | Organization settings, user administration, business summaries |
| Inventory manager | Stock approvals, warehouse controls, transfers, counts |
| Warehouse officer | Prepare receipts, picking, deliveries, and counts in assigned warehouses |
| Purchasing officer | Suppliers, purchase orders, receipt matching |
| Sales officer | Customers, orders, quotations where enabled, invoice preparation |
| Accountant | Account mappings, invoice/credit approval, settlements, journals, tax review, period close |
| Auditor | Read-only access to approved reports, source documents, and audit evidence |

Implement granular permissions such as `stock.receive`, `stock.adjust.approve`, `invoice.post`, `journal.approve`, and `period.close`. Roles are configurable collections of permissions rather than hard-coded checks scattered through routers.

Material adjustments, supplier bank-detail changes, refunds, manual journals, payment reversals, and period reopening require recorded reasons and approval according to versioned `ApprovalPolicy` thresholds. The default requires independent preparation and approval. A small pilot may explicitly enable self-approval for named actions and limits where the organization's obligations permit it; snapshot the permitting policy, require a reason, flag the event as self-approved, and highlight it in exception reports and evidence packs. Changing that policy is itself a controlled, audited action. Statutorily required independent approval cannot be relaxed by pilot policy. Editing an approved draft invalidates its approval. All roles, including organization administrators, follow the applicable policy.

## 6. Core data model

| Domain | Main entities and important relationships |
| --- | --- |
| Organization | Organization, Branch, Warehouse, Location, Membership, Role, ApprovalPolicy |
| Parties | Customer, Supplier, Address, Contact, PaymentTerms, TaxRegistration |
| Catalog | Product with `item_type`, Category, Barcode, UnitOfMeasure, UnitConversion, PriceList, ProductTaxAssignment |
| Inventory | Lot, StockBucket, StockMovement, StockMovementLine, StockBalance, Reservation, Transfer, StockCount, StockAdjustment |
| Costing | ValuationState, IssueCostAllocation, InventoryValueAdjustment, ReceiptVarianceAllocation, ImpairmentAdjustment, CostingPolicy |
| Purchasing | PurchaseOrder/Line, GoodsReceipt/Line, SupplierInvoice/Line, ReceiptInvoiceMatch, SupplierReturn |
| Sales | SalesOrder/Line, Fulfillment/Line, SalesInvoice/Line, CustomerReturn, CreditNote/Line |
| Accounting | Account, FiscalYear, AccountingPeriod, ManualJournalDraft/Line, JournalEntry/Line, JournalReversal, Payment, PaymentAllocation, PaymentReversal, AllocationReversal, SettlementPosition, YearEndClose, BankStatementLine, Reconciliation |
| Tax | TaxCode, TaxRuleVersion, TaxComponent, TaxTransaction, TaxPeriod, TaxReturnSnapshot |
| Controls | DocumentSequence, Approval, IdempotencyRecord, AuditEvent, Attachment, OutboxEvent, ReportRun |

Use explicit foreign keys for financial source links and matching records. A polymorphic source reference alone must not allow a journal or stock movement to point at a missing or foreign-organization document.

### Common data rules

- Use UUIDs for public resource IDs and separate human-readable document numbers. Drafts have an independent provisional reference.
- Assign statutory invoice/credit-note numbers only during successful posting. Use an organization/type/period `DocumentSequence` only when the approved numbering policy requires transactional continuity; acquire these row locks last, immediately before final numbered inserts/updates and commit. Never use `MAX(number) + 1`. Keep committed voids in the legal register.
- Internal stock/journal identifiers use UUIDs and posting timestamps, or a PostgreSQL sequence when an internal counter is useful; sequence gaps are acceptable. Sequence/UUID order is not proof of commit order. Inventory valuation ordering is recorded under the per-SKU valuation lock, without a shared organization-wide journal counter.
- Store actor, creation time, business date, posting time, status, and version where relevant.
- Snapshot party identity, addresses, tax registration, product description, unit conversion, prices, discounts, tax components, and account mappings on posted documents.
- Archive master data that has been used. Protect posted source records and ledger links from deletion.
- Enforce organization-scoped uniqueness for normalized SKUs, barcodes where appropriate, document numbers, and external references.
- Use explicit non-null stock bucket identities for location/lot/status combinations; do not rely on nullable unique columns to prevent duplicate balances.
- Validate that every linked warehouse, product, account, party, lot, and period belongs to the same organization. Add database-level enforcement for critical cross-organization relationships in production.
- Use relational columns for amounts, quantities, statuses, tax references, and account relationships; reserve JSON for supplemental metadata and snapshots.

### Numeric representation

Use Python `Decimal` for all quantity, unit-price, cost, exchange-rate preparation, and tax calculations; reject floating-point monetary inputs. Expose decimal values as documented strings in the API.

Store final posted invoice, tax, journal, and stock-value amounts as signed integer currency minor units, with the currency precision recorded on the organization and document snapshot. This keeps ledger summation exact on both databases. Use explicitly scaled decimal fields for quantities, unit costs, and rates, with up to six decimal places initially; confirm maximum values and required product precision during discovery.

Define rounding mode, calculation order, and residual allocation centrally. Retain sufficient internal cost precision; when the last quantity is issued, clear the remaining carrying-value residual through that issue. Do not silently drop rounding differences or post unexplained balancing lines.

For document-level discounts, allocate the absolute minor-unit total proportionally to eligible pre-discount line bases: floor each exact share, then distribute remaining units by largest fractional remainder, breaking ties by immutable line UUID in ascending order. Apply the sign afterwards, cap discounts at each eligible base, and reject an impossible allocation. Apply the same residual method to a document-rounded tax total within each identical tax-rule/component group; never move residual tax between different tax rates or treatments. Zero-base groups cannot absorb a nonzero allocation. Credit reversals use stored original allocations. Persist final net/discount/tax/gross line amounts and derive GL lines directly from their sums; do not independently recalculate GL totals with a different rounding path.

### PostgreSQL enforcement and migration pattern

Use portable Django fields and constraints for the common schema, and explicit PostgreSQL-only DDL for guarantees the ORM cannot express:

1. **Organization-safe relationships:** Add modeled `UniqueConstraint(organization_id, id)` keys to critical referenced tables. Add composite foreign keys such as `(organization_id, account_id) -> account(organization_id, id)` and equivalent document, product, bucket, movement, and journal relationships through PostgreSQL DDL. Retain ordinary Django relationships for ORM navigation; a normal single-column `ForeignKey` alone is insufficient for this guarantee.
2. **Immutable posted ledgers:** Keep editable `ManualJournalDraft` and draft lines separate from insert-only `JournalEntry` and `JournalLine`. Posting inserts a complete journal; it never changes a ledger header from draft to posted. Apply the same append-only model to stock movements/lines, value adjustments, tax transactions, audit events, and allocation/reversal events. `StockBalance`, `ValuationState`, settlement projections, commercial draft documents, outbox delivery state, and report job state remain mutable in separate tables.
3. **Actual database privileges:** Web and worker roles are non-owner roles and receive only required `SELECT`/`INSERT` privileges on immutable tables. Revoke `UPDATE`, `DELETE`, and `TRUNCATE`, including privileges inherited through other roles; the application cannot disable triggers. Use a separate owner/migration role for DDL. Posted commercial documents retain narrowly permitted lifecycle/projection updates, with triggers rejecting changes to posted financial fields and lines.
4. **Balanced journals at commit:** Install PostgreSQL `CONSTRAINT TRIGGER ... DEFERRABLE INITIALLY DEFERRED` checks on journal header and line insertion. At commit, every journal must have at least two lines and exact `SUM(debit_minor) = SUM(credit_minor)`. A header check catches a journal with no lines; row-level `CHECK`s enforce nonnegative debit/credit fields with exactly one nonzero side. This aggregate cannot be implemented by an ordinary row `CHECK`.
5. **No later append to a completed entry:** Insert guards allow journal/movement lines only in their header's creating database transaction, using a database-assigned transaction identity such as `pg_current_xact_id()`. Otherwise `INSERT` permission alone would allow new lines to be attached to an old posted header. Retain source-posting uniqueness and valid source links as separate constraints. Test this guard across separately committed transactions, as specified in Section 17; nested savepoints do not establish a new top-level transaction identity.

Implement a reusable `PostgreSQLRunSQL` migration operation whose forward and reverse execution first checks `schema_editor.connection.vendor == 'postgresql'`; on other vendors it is an intentional no-op. Use named, reversible SQL and explicit migration dependencies. Keep modeled keys in Django's migration state; use `SeparateDatabaseAndState` only where needed to keep state and actual schema aligned. Do not place unconditional PostgreSQL SQL in a migration and assume `RunSQL` detects the vendor. Test fresh install, upgrades, reversals, and schema changes on both engines, and inspect the expected constraints/triggers/privileges in PostgreSQL CI. [PostgreSQL constraints](https://www.postgresql.org/docs/18/ddl-constraints.html), [PostgreSQL constraint triggers](https://www.postgresql.org/docs/18/sql-createtrigger.html), [Django migration operations](https://docs.djangoproject.com/en/6.1/ref/migration-operations/).

## 7. Inventory ledger and operational rules

### Authoritative stock records

Treat posted stock movements as the source of truth. `StockBalance` and `ValuationState` are transactionally maintained projections for fast reads and locking; they must be independently reconcilable to movements and cost allocations.

Each movement records its organization, product, base-unit quantity, source/destination buckets, lot where required, movement type, business date, posting sequence, source document line, actor, and signed carrying-value effect.

The inventory model must distinguish physical location, ownership, availability, and valuation status. Regular owned stock in transit or ordinary quality quarantine remains valued but cannot be promised to a customer. Customer returns pending inspection and known damaged/scrap goods are physically tracked in explicitly non-valued buckets outside the regular moving-average pool; physical ownership does not automatically imply a positive carrying value.

```text
Closing owned quantity = opening + external receipts + customer returns
                        - sales issues - supplier returns +/- adjustments

Available quantity = sellable on-hand quantity - active reservations

Closing gross inventory value = opening gross value + receipt costs + return values
                                - issue costs +/- approved gross value adjustments

Net inventory value = closing gross inventory value - impairment balance
```

Internal transfers conserve organization-wide owned quantity and carrying value. Reservations affect availability, not ownership, physical stock, or the general ledger.

### Required movement workflows

- **Receipt:** Match an approved purchase order or authorized direct receipt; support partial receipts and explicit over-receipt tolerances.
- **Reservation:** Reserve available quantities against an approved sales order; support partial release, expiry, cancellation, and atomic conversion into fulfillment.
- **Sales issue:** Consume the appropriate reservation and issue available stock through the coordinated sales posting command. Prevent unauthorized use of another order's reservation.
- **Transfer:** Dispatch from the source into an in-transit bucket, then receive partially or fully at the destination. Resolve transit damage or shortages through approved adjustments; do not make dispatched stock available at both warehouses.
- **Count:** Freeze selected buckets under a recorded count owner. Reject physical movements, new reservations, and reservation increases in those buckets; existing reservations remain intact, and release/expiry may continue. Compare approved counts with the frozen physical baseline and create adjustment movements. If counted stock is below active reservations, resolve/reallocate the shortfall under approval before finalizing; do not silently create negative availability. Successful posting releases the freeze atomically. A `CANCELLED` path releases an abandoned count's own freezes without any quantity adjustment; monitor stale counts and require an explicit cancellation reason.
- **Adjustment:** Require a reason code, evidence, account mapping, and threshold-based approval for damage, shrinkage, expiry, corrections, and write-offs.
- **Customer return:** Link to original fulfilled lines, cap cumulative return quantity, receive into non-valued inspection buckets, then approve resalable acceptance or damaged/scrap treatment. Separate physical receipt, inspection, financial credit, and refund events.
- **Supplier return:** Link to eligible receipts and supplier credit documents; prevent returning quantities already returned or unavailable.
- **Opening stock:** Import quantities and approved carrying values through a controlled opening transaction tied to opening financial balances.

Normalize all quantities to a product's base unit and snapshot the conversion on document lines. Reject incompatible unit dimensions. Use first-expiry-first-out for physical picking where expiry applies; this picking rule is separate from the financial costing method.

### Valuation policy

Start with moving weighted average using one locked regular valuation state per organization and stocked SKU across regular owned warehouse, transit, and quality-quarantine stock. Exclude non-valued return-inspection and damaged/scrap buckets from both its quantity denominator and value numerator. Receipts increase regular quantity and acquisition value; issues use the current average carrying cost and retain their original issue cost permanently. Moving average does not identify which receipt batch funded a subsequent sale; lot/receipt links establish operational traceability rather than FIFO cost-layer consumption.

For example, receiving 10 units at 100 and another 10 at 120 gives 20 units valued at 2,200 and an average cost of 110. Selling 3 units records COGS of 330 and leaves 17 units valued at 1,870. These numbers are illustrative currency units, not tax rules.

- Recoverable input tax is excluded from inventory cost; approved non-recoverable taxes and attributable acquisition costs follow the configured accounting policy.
- Resalable customer returns enter the regular pool at the original issue cost and reverse that quantity's original COGS. A return stays at zero inventory value while inspection is pending. Non-resalable returns remain outside the regular pool: retain their original COGS, or explicitly reclassify that cost to returns/damage expense under the approved policy, without reversing it into healthy inventory. A later accepted recovery/disposal has its own approved treatment; never expense the same loss twice. Credits use the original commercial/tax snapshot independently of inspection.
- Supplier returns remove the approved carrying value; differences from the supplier's credit go to a documented variance treatment.
- Receipt-to-invoice price differences and late landed costs follow the deterministic current-period variance policy below; they do not rewrite past issue costs or imply receipt-layer tracing.
- Ordinary postings cannot be inserted before the latest valued movement for an affected SKU. Record a late transaction's original occurrence date separately and post the valuation effect in an open current period. Retroactive recosting is outside the first release.
- An accounting write-down changes net carrying value without inventing a physical movement. Retain an impairment allocation and contra-asset balance separately from the gross moving-average pool, release it appropriately on disposal, and reconcile gross value less impairment to net inventory GL controls. Known worthless/damaged goods leave the regular pool through an approved costed write-off into non-valued tracking.

### Moving-average receipt and landed-cost variances

Adopt the following as a proposed allocation convention requiring accountant approval for the selected accounting framework. It is a reproducible approximation based on current pooled quantities, not a claim about the actual unsold portion of a historical receipt. If it is unsuitable or produces a material misstatement, block automatic allocation and use an approved current-period inventory/expense adjustment with explicit evidence.

For each matched receipt quantity, while its SKU valuation state is locked:

```text
Qr = positive base-unit quantity covered by this receipt cost adjustment
Qh = current quantity in the regular valued owned pool
V  = current gross inventory carrying value in minor units
D  = signed additional acquisition-cost variance, excluding recoverable tax
f  = min(Qh, Qr) / Qr
C0 = round_to_minor_units(D * f)
C  = max(-V, C0)             # capitalized portion; never make value negative
E  = D - C                  # expense portion to approved PPV/COGS account
new_inventory_value = V + C
```

Reject `Qr <= 0`, retain all operands and policy versions, and bind each adjustment to a unique source difference to prevent reapplication. Recompute the average from the unchanged regular quantity and adjusted value; if `Qh == 0`, capitalize zero and expense the full variance. A credit reaching the floor routes the remaining negative variance to the approved expense account and raises a review exception. Allocate multi-receipt charges by approved quantity/value/weight bases using the same deterministic rounding rules.

For example, `Qr=100`, `Qh=25`, and `D=200` allocates 50 to inventory and 150 to expense. If a negative variance would reduce inventory below zero, cap the inventory reduction at its existing value and record the remainder explicitly. If an impairment balance exists, additionally reject or resolve any adjustment that would make net carrying value negative; do not silently release impairment. Post a value-adjustment event and balanced journal in the current open period; retain original issue costs and tax evidence.

## 8. Posting, consistency, and concurrency

Use explicit document state machines. A common path is `DRAFT -> SUBMITTED -> APPROVED -> POSTED`; `REJECTED` returns work for correction, and `CANCELLED` applies only before posting. Transfers, orders, and returns also have independently derived fulfillment/settlement states for partial activity.

A posted document's financial content and ledger rows are immutable. Corrections use linked reversal, return, credit, or adjustment documents. A receipt already consumed by later movements cannot simply be deleted or mechanically reversed: validate dependencies and use the appropriate compensating workflow.

### Global lock hierarchy

All commands, imports, count actions, allocation/reversal actions, and close/reopen jobs follow one hierarchy. Acquire the idempotency key first; it serializes only duplicate calls for that key. Then acquire these classes in order:

```text
Period gates: FiscalYear -> AccountingPeriod -> TaxPeriod (ascending ID each)
  -> Source document headers (fixed table rank, then ascending UUID)
  -> Party credit-control rows, where needed (ascending party UUID)
  -> ValuationState (ascending product UUID)
  -> StockBucket / StockBalance (ascending bucket UUID)
  -> Reservation (ascending UUID)
  -> SettlementPosition / allocation targets (fixed table rank, ascending UUID)
  -> DocumentSequence (ascending organization/type/period key) LAST
```

Document the fixed table ranks in the locking helper and use the same database UUID ordering everywhere. Discover and sort the complete lock set before acquiring it; request line order must not determine lock order. Revalidate the discovered set after source locks; if concurrent edits changed it, restart the command rather than acquiring earlier-class locks out of order. A physical invoice/payment header belongs to the source-document class and is not first locked again as a late settlement target. Pre-create stable valuation/credit-control rows where practical; resolve unique-key creation races by retrying the entire command. Do not acquire an earlier-class lock after a later one. No report rendering, external call, or new domain lock is allowed after acquiring a statutory numbering sequence.

### Period-gate implementation

Under PostgreSQL `READ COMMITTED`, the posting helper executes parameterized `SELECT status FROM accounting_period WHERE organization_id = %s AND id = %s FOR SHARE` inside the transaction, and rechecks `status == OPEN` on the returned locked row. Use equivalent helpers for affected fiscal-year/tax gates. Shared posting locks coexist; close/reopen takes `FOR UPDATE`, rechecks the state after acquiring it, and runs reconciliation using fresh queries after prior postings have committed. Keep the exclusive gate through the close decision and commit. A normal document post never upgrades its shared gate lock to exclusive; closing is a separate command.

Django `select_for_update()` does not express `FOR SHARE`; implement this specific operation behind a backend helper with bound parameters. SQLite uses an explicit development fallback and makes no equivalent concurrency guarantee. Set bounded lock timeouts and test posting-after-close, close-after-posting, multiple gates, and year-end races. [PostgreSQL lock modes](https://www.postgresql.org/docs/18/explicit-locking.html).

### Standard posting command

1. Parse the explicit URL organization, authenticate, and check active membership and action/warehouse permissions. Recheck authorization for idempotent replays too.
2. Begin a short `transaction.atomic()` block and acquire/create the uniquely constrained idempotency record for this key using the conflict-safe insertion and locked-read pattern below.
3. Acquire shared period gates through the helper, then lock every required domain row in the global order above, excluding numbering sequences for now.
4. Recheck document version, applicable approval policy, open periods, rule versions, quantities, credit restrictions, availability, and source-posting uniqueness after locks are held.
5. Calculate final stored minor-unit line amounts, stock costs, tax transactions, and a balanced journal payload server-side. Complete all validation before allocating legal numbers.
6. Acquire only required statutory `DocumentSequence` rows in sorted order as the final lock class, allocate the numbers, and perform the final inserts/updates without external work.
7. Insert immutable stock/value, journal, tax, and allocation events; update mutable balance projections and the commercial document's posting transition in the same transaction.
8. Write the business audit event, outbox records, and durable success response. Deferred database constraints validate the completed ledgers at commit.
9. Commit and return the posted document. Any failure, including a deferred constraint failure, rolls back all business effects and transactional number allocations.

Use PostgreSQL row locks and database constraints as the final protection against overselling, duplicate posting, over-allocation, and double payment. Handle first-time balance creation with unique constraints and retry the whole transaction on a creation race. Apply bounded retries only to identified transient lock/deadlock failures, using the same idempotency key.

Require idempotency keys on posting, stock-changing, payment, payment reversal, refund, and import commands. Scope them to explicit organization, actor/client, and operation; persist a canonical request hash. Store and replay committed successful status/body/resource references only. An identical committed retry returns that result; a different payload with the same committed key returns a conflict. Record source-to-ledger uniqueness separately so a different key cannot post the same source twice.

For concurrent key creation on PostgreSQL, use `INSERT ... ON CONFLICT DO NOTHING` targeting the scoped idempotency unique constraint, then a separate `SELECT ... FOR UPDATE` statement to read the winning row under `READ COMMITTED`. Compare its request hash and replay a completed result, or continue if this transaction inserted the new row. A Django `get_or_create` path must protect the racing insert with an inner savepoint and handle any expected uniqueness error after that savepoint has rolled back. Never catch a bare `IntegrityError` inside the outer posting transaction and immediately query the aborted connection. Unexpected constraint failures still abort the whole command. [PostgreSQL conflict handling](https://www.postgresql.org/docs/18/sql-insert.html), [Django savepoints and database errors](https://docs.djangoproject.com/en/6.1/topics/db/transactions/).

In the first release, deterministic 4xx business rejections such as insufficient stock are not cached: their business transaction and idempotency row roll back, so the same key can succeed after the business condition changes. Transient lock/deadlock failures also leave no completed result and can be retried with the same key. If terminal rejection caching is introduced later, design an outer transaction/savepoint or separate durable result mechanism explicitly; do not assume records inside a rolled-back `atomic()` block survive. Log rejected attempts after rollback through the security/audit sink.

For drafts, use a version field or `If-Match` to reject stale edits. For notifications and export dispatch, persist a transactional outbox; `on_commit()` may wake a worker but is not the durable delivery guarantee. Consumers must tolerate at-least-once delivery. [Django transaction boundaries and commit hooks](https://docs.djangoproject.com/en/6.1/topics/db/transactions/).

### SQLite and PostgreSQL responsibilities

Keep SQLite available as the zero-service onboarding profile and for isolated unit/API smoke tests. Docker PostgreSQL 18 is the default day-to-day workflow for anyone touching Phases 2-7: inventory, costing, purchasing/sales posting, accounting, tax, and reporting. SQLite does not provide PostgreSQL row-lock behavior, and its decimal storage/arithmetic differs. Run financial verification, database-enforcement tests, period-close races, and report reconciliation on PostgreSQL. [Django database differences](https://docs.djangoproject.com/en/6.1/ref/databases/), [Django row-lock behavior](https://docs.djangoproject.com/en/6.1/ref/models/querysets/#select-for-update).

Follow the vendor-gated migration pattern in Section 6 and test both paths. Production must refuse to start with SQLite, missing enforcement migrations/privileges, or missing security configuration.

## 9. Purchasing and sales workflows

### Stocked, non-stock, and service lines

Define `Product.item_type` as `STOCKED`, `NON_STOCK`, or `SERVICE`, and snapshot it on each line. `STOCKED` participates in quantities, reservations, receipts/issues, and valuation. `NON_STOCK` supports purchased/resold or immediately expensed items without perpetual stock tracking. `SERVICE` supports freight, delivery, handling, utilities, rent, and other service charges. Non-stock/service lines require approved expense/asset/revenue coding and applicable tax treatment, but never create `StockMovement`, `StockBucket`, or `ValuationState` rows. Prevent changing an item's type once posted documents use it.

Allow mixed invoices containing stocked goods and delivery/service charges. Stocked sales lines require matched fulfillment; service/non-stock lines use an approved service-completion or acceptance rule and may be invoiced independently when that rule is satisfied. Non-stock purchasing follows its expense/asset policy rather than manufacturing inventory COGS. A third-party freight bill may instead be explicitly allocated as a landed cost through the variance workflow, without being expensed and capitalized twice.

### Purchase to payment

```text
Purchase order -> approval -> partial/full goods receipt -> receipt/invoice match
               -> supplier invoice posting -> partial/full supplier payment
               -> supplier return and credit when needed
```

Match order quantities, received quantities, invoice quantities, prices, and taxes. Track unmatched receipts in goods-received-not-invoiced (GRNI), retain supplier invoice numbers, and flag duplicate supplier documents. Invoice discrepancies outside configured tolerances enter an exception queue for approval and cost correction.

Direct non-PO supplier invoices are a first-release workflow. Code utilities, rent, professional services, freight, and other eligible bills directly to approved expense or asset accounts with tax recovery treatment, approval, due dates, and duplicate checks. They create AP open items and participate in supplier aging, payments, credits, and reversals without a PO, goods receipt, or GRNI entry. A bill for acquired stocked goods still requires the inventory receipt/matching path; a direct bill cannot bypass stock valuation.

### Order to receipt

```text
Sales order -> approval/credit check -> reservation -> fulfillment preparation
            -> coordinated delivery + invoice posting -> customer receipt
            -> return inspection, credit, and refund when needed
```

For stocked lines under the initial recognition policy, each posted invoice is tied to the quantity delivered in that command; partial delivery creates a corresponding partial invoice. Revenue and COGS are therefore recognized together. Service/non-stock charges follow the completion rule above. Customer deposits are held as liabilities until applied. Independent pre-billing, deferred revenue, or shipment-with-later-invoicing for stocked goods needs a separately approved recognition design.

Support partial settlements, credit notes, payment allocation across invoices, unapplied customer receipts, supplier advances, and refunds. Never infer payment from an invoice status or assume all money received is revenue. Reversing an allocation must preserve the original payment trail.

### Payment reversals and bounced payments

Add an approved, idempotent `PaymentReversal` command for bounced cheques, erroneous bank coding, and voided posted payments. The first release reverses a whole unreversed payment; a normal customer refund is a new outgoing settlement, not a bounced-payment reversal.

Lock the payment and all affected source invoices/credits in the source-document class, then settlement projections/allocations in their defined class. Insert immutable allocation-reversal events, restore original AR/AP open items and unapplied balances, and insert a compensating journal that exactly reverses the original payment's recorded money/account effects. Perform this in one transaction in an open period, retaining original payment/allocation rows and a unique original-payment-to-reversal link. A reversed payment cannot be reallocated or reversed again.

For a bank-reconciled payment, require reconciliation-exception approval and retain the original statement match; a later bounced-payment statement line is separately matched to the reversal. Cash-basis tax effects, if enabled for the selected jurisdiction, require linked tax adjustment events as part of the same reversal policy. Recalculate invoice settlement statuses from the resulting allocation balances.

## 10. Accounting design

Implement a focused general ledger alongside inventory rather than generating financial reports from sales totals alone. An accountant must approve the chart of accounts, mappings, opening balances, recognition rules, and reporting layout before pilot migration.

### Initial account groups

Inventory, inventory impairment, cash/bank, accounts receivable, supplier advances, recoverable input tax, GRNI, accounts payable, customer deposits, output tax payable, withholding receivable/payable when applicable, sales revenue, sales returns, COGS, purchase/cost variances, shrinkage/write-offs, operating expenses, equity, and retained earnings.

### Illustrative posting matrix

| Business event | Debit | Credit |
| --- | --- | --- |
| Goods received at approved acquisition cost | Inventory | GRNI |
| Matched supplier invoice, without cost differences | GRNI and recoverable input tax | Accounts payable |
| Direct non-PO expense/asset supplier bill | Approved expense/asset and recoverable input tax | Accounts payable |
| Supplier payment | Accounts payable | Bank/cash |
| Delivered customer invoice | Accounts receivable | Sales revenue and output tax payable |
| Stock cost of that delivery, same posting transaction | COGS | Inventory |
| Accepted non-stock/service sales line | Accounts receivable | Approved revenue and output tax payable |
| Customer payment allocated to an invoice | Bank/cash | Accounts receivable |
| Unapplied customer deposit | Bank/cash | Customer deposits |
| Apply a customer deposit | Customer deposits | Accounts receivable |
| Reverse a bounced customer payment previously applied to AR | Accounts receivable | Original bank/cash account; linked allocation reversal reopens the invoice |
| Approved stock loss | Shrinkage/write-off expense | Inventory |
| Accepted resalable customer return | Inventory | COGS, at original issue cost |
| Customer credit note | Sales returns and output-tax reversal, as applicable | Accounts receivable or refund liability |
| Same-entity warehouse transfer | No organization-wide GL change; optional location reclassification | Same value preserved |

This matrix is a design example. Non-recoverable tax, supplier returns, withholding, impairment, discounts, cost differences, and refund journals require explicit mappings and acceptance examples before their workflows are enabled.

### Ledger controls

- A posted journal balances exactly in minor units, has at least two lines, and has no line with both debit and credit values.
- Every line references an active account in the same organization; control accounts accept system subledger postings only.
- A source event creates its financial journal once. Related inventory, tax, and journal records commit together.
- `ManualJournalDraft` is editable until approved; posting inserts a new immutable `JournalEntry`/line set and links back to the draft. Every ledger entry is posted from creation, so ledger `UPDATE` privileges are unnecessary.
- Posted entries cannot be edited, deleted, or extended with later lines. Corrections insert compensating journals and reversal-link events with source links, reasons, approvals, and the current permissible posting period.
- Implement Section 6's composite foreign keys, deferred aggregate triggers, insert guards, and actual role privileges; test them using the ordinary application database role, not the migration owner.
- Opening inventory agrees with the inventory control account; customer and supplier opening items agree with AR/AP control accounts.
- Support accountant-approved manual and expense journals for business activity outside inventory. Reports must state the ledger coverage and any omitted activity.

### Close and reconciliation

Before closing a period, reconcile stock ledger quantities to balances, stock valuation to the inventory control account, open customer items to AR, open supplier items to AP, tax registers to tax accounts, and bank allocations to imported statement lines where available. Review GRNI, unmatched invoices, deposits, cost differences, and unapproved transactions.

Close the accounting and inventory periods together through the period gate so a concurrent posting cannot slip into a closed period. Close relevant tax periods using their configured tax dates. Preserve report snapshots and unresolved exception explanations. Reopening requires accountant authority, approval under the applicable `ApprovalPolicy`, a reason, and an audit record; previously exported reports remain identifiable as earlier versions.

Apply the configured independent/self-approval policy to reopening, with any permitted pilot exception conspicuously flagged. The period helper must take the exclusive gate before running its reconciliation queries; a pre-lock report is not sufficient evidence that every committed posting has been checked.

Trial balance, profit and loss, and balance sheet reports use posted journals. Inventory gross profit is a narrower report based on revenue and recorded COGS and must not be presented as complete business net profit. Financial statements require complete opening balances, expense/accrual entries, and accountant-approved account classification.

### Fiscal year-end close and interim equity

Define a `YearEndClose` workflow with approval, a unique close-run identity, a closing journal, and a close snapshot. Require all ordinary periods to be reconciled/closed, all approved adjusting entries to be posted, and opening/carry-forward balances to agree. Take the fiscal-year exclusive gate before subordinate period gates so normal posts cannot race the close.

Post an idempotent year-end journal in a designated adjustment/closing period: clear revenue and expense account balances and transfer net profit or loss to retained earnings. Assets, liabilities, and permanent equity accounts carry forward without duplicating their lifetime ledger balances. Do not create a second opening copy if reports already use continuous posted history.

Tag closing entries explicitly. The annual income statement excludes these technical closing entries from operating activity so closing does not make reported annual profit zero. An interim balance sheet includes a derived equity line, **Current-year unclosed earnings**, for nominal-account earnings not yet transferred to retained earnings as of its cutoff. After the closing journal transfers those balances, that derived amount is zero and retained earnings includes the result; never count both. Acceptance examples must demonstrate `Assets = Liabilities + Equity` before close, after close, and after a loss year.

A permitted year reopening creates an approved reversal of the close journal and a superseding close run after corrections; it never edits the original journal or signed snapshot. Define reporting versions and tax-period implications before allowing this operation.

## 11. Tax design

Implement a versioned tax engine rather than hard-coding a percentage into product or invoice code. Jurisdiction, registration status, applicable tax types, accounting framework, filing basis, and document requirements remain discovery decisions.

### Rule configuration and calculation

- Tax codes distinguish standard/reduced taxable supplies, zero-rated supplies, exempt supplies, and out-of-scope activity.
- Rule versions include jurisdiction, registration applicability, effective dates, rate/components, product/party treatment, recoverability, inclusive/exclusive pricing, and account mappings.
- Define tax-point selection, discount treatment, compound-tax ordering if needed, line-versus-document rounding, and currency precision explicitly.
- Prevent overlapping applicable rule versions and require controlled approval of changes.
- Snapshot the selected rules, taxable base, rates, calculated amounts, recoverability, rounding treatment, and tax date on posted lines.
- Credit notes link to original tax evidence and use the jurisdiction-approved adjustment treatment; a later rate change must not silently recalculate an old invoice.
- Keep withholding separate from invoice sales tax and settlement amounts. Enable it only with an approved jurisdiction-specific design.

For a simple exclusive-price rule, the calculator starts with quantity multiplied by unit price, subtracts allocated eligible discounts, applies the effective rate to the taxable base, and rounds using the configured rule. Inclusive pricing derives the net amount from the gross and retains a consistent gross/net/tax reconciliation. More complex rules belong in tested jurisdiction adapters.

### Tax deliverables

Provide sales/output-tax and purchases/input-tax registers, recoverable versus non-recoverable tax totals, credit-note adjustments, tax-account reconciliation, and a versioned tax-period workpaper with document drill-down. A simple net-tax summary is output tax minus recoverable input tax plus/minus approved adjustments; it is not a universal filing formula.

Before enabling a jurisdiction, record the official authority sources, their effective dates, accountant-approved worked examples, mandatory invoice fields, reporting periods, retention obligations, and filing/export schema. The first release produces reviewed workpapers; statutory return submission, corporate income-tax computation, and electronic invoicing integrations require their own confirmed scope and validation.

## 12. Audit evidence and retention

Keep the stock ledger, financial ledger, and business audit trail distinct but linked. A business audit event records organization, actor or service identity, action, object, UTC time, business date, request/correlation ID, reason, approval, and a redacted before/after change where applicable.

Audit role changes, failed and successful sensitive actions, product/unit/tax configuration changes, supplier payment-detail changes, approvals, stock and financial posting, reversals, imports, exports, period close/reopening, and exceptional access. Failed attempts belong in security/audit logs without requiring a rolled-back business transaction to persist.

- Posted source snapshots and attachments retain checksums and private storage references.
- The ordinary application database role cannot update, delete, or truncate posted ledger or business audit rows; mutable drafts/projections are separate as specified in Section 6. Controlled migration/maintenance access is separate and monitored.
- Export audit records and signed/hash-manifest evidence to retention-controlled storage. A hash stored beside editable data alone does not prove tamper resistance.
- Retention periods and personal-data handling follow the confirmed jurisdiction and organization policy; support legal holds and controlled archival without breaking financial traceability.
- An audit evidence pack includes source documents, approvals, movement/journal/tax links, relevant configuration versions, reconciliation results, export parameters, and checksum manifest.
- Flag policy-permitted self-approvals and privileged maintenance in that pack. Sign the manifest with a separately controlled provider-backed signing key and retain the key/version and verification procedure; the application database alone is not the evidence trust boundary.

Persist failed-attempt audit events only after the business transaction has rolled back, for example in the exception handler using a fresh transaction, or emit them to an independent structured security-log sink. Do not insert a failed-attempt row inside the transaction being rolled back. Give the log event the original request ID, redact sensitive payloads, and make any logging failure observable.

## 13. Reporting and exports

| Report group | First-release reports | Authoritative source |
| --- | --- | --- |
| Inventory | On hand, available, reserved, in transit, quarantine, low stock, movements, count variances, expiry, inventory valuation | Stock movements, reservations, cost allocations |
| Purchasing | Order fulfillment, supplier purchases, unmatched receipts/GRNI, return history, supplier aging | Purchase documents, matches, AP allocations |
| Sales | Sales by product/customer/warehouse, returns, discounts, gross margin, customer aging | Posted sales, issue costs, AR allocations |
| Accounting | Trial balance, general ledger, P&L, balance sheet including unclosed earnings, year-end close, bank reconciliation, gross/net inventory controls, AR/AP control reconciliation | Posted journal lines, close runs, and subledgers |
| Tax | Sales/purchase registers, tax-code breakdown, input-tax recovery, adjustments, tax-period workpaper | Tax transactions and original snapshots |
| Audit | Adjustments, approvals, reversals, configuration changes, access changes, period actions, evidence pack | Business audit events and linked source records |

Every report declares organization, timezone, currency, date basis, filters, generation time, and posted-only/draft policy. Support business-date and posting-date views explicitly. Aging reports calculate open items at the requested cutoff, accounting for later payments correctly.

Generate official period exports from a consistent PostgreSQL read snapshot or closed-period snapshot, so concurrent changes cannot mix totals from different points in time. Preserve a report ID, calculation version, row count, totals, and checksum. Report drill-down must reconcile to source lines and the GL where applicable.

Use explicit `select_related`/`prefetch_related` plans for high-volume selectors. In selector/serialization tests, apply `QuerySet.fetch_mode(models.FETCH_RAISE)` to catch accidental deferred-field and supported relationship fetches, and assert query budgets with increasing result sizes. Fetch mode does not block every related-manager query; query-count assertions are still required. [Django 6.1 fetch modes](https://docs.djangoproject.com/en/6.1/topics/db/fetch-modes/).

Provide CSV first, with formula-injection protection for untrusted text, and selected PDF invoices, credit notes, and audit summaries. Large reports run as jobs with status, expiry, and private download links; recheck access when a file is downloaded. Never put confidential exports in a public media directory.

## 14. API contract

Use `/api/v1/` with domain routers, explicit input/output schemas, documented errors, pagination, and generated OpenAPI documentation. Every tenant endpoint, including reports, downloads, administration, and posting actions, is nested below `/api/v1/orgs/{org_id}/`. Only authentication/bootstrap and the current user's organization listing are unscoped. Validate active membership on each request and replay; do not support an implicit session organization or a conflicting header/body override. Django Ninja provides schema-driven API handling and documentation. [Django Ninja documentation](https://django-ninja.dev/).

| Area | Representative endpoints |
| --- | --- |
| Identity | `GET /api/v1/auth/csrf`, `POST /api/v1/auth/login`, `POST /api/v1/auth/logout`, `GET /api/v1/auth/me` |
| Organizations | `GET /api/v1/orgs`, `GET /api/v1/orgs/{org_id}/memberships` |
| Catalog | `GET /api/v1/orgs/{org_id}/products`, `POST /api/v1/orgs/{org_id}/price-lists` |
| Inventory | `GET /api/v1/orgs/{org_id}/stock/balances`, `GET /api/v1/orgs/{org_id}/stock/movements` |
| Purchasing | `POST /api/v1/orgs/{org_id}/purchase-orders`, `POST /api/v1/orgs/{org_id}/supplier-invoices` |
| Sales | `POST /api/v1/orgs/{org_id}/sales-orders`, `POST /api/v1/orgs/{org_id}/sales-invoices` |
| Posting | `POST /api/v1/orgs/{org_id}/goods-receipts/{id}/post`, `POST /api/v1/orgs/{org_id}/sales-invoices/{id}/post` |
| Transfers/counts | `POST /api/v1/orgs/{org_id}/stock/transfers/{id}/dispatch`, `POST /api/v1/orgs/{org_id}/stock/counts/{id}/cancel` |
| Accounting | `POST /api/v1/orgs/{org_id}/journal-drafts/{id}/post`, `GET /api/v1/orgs/{org_id}/journals` |
| Settlements | `POST /api/v1/orgs/{org_id}/payments`, `POST /api/v1/orgs/{org_id}/payments/{id}/reverse` |
| Close | `POST /api/v1/orgs/{org_id}/periods/{id}/close`, `POST /api/v1/orgs/{org_id}/fiscal-years/{id}/close` |
| Tax | `GET /api/v1/orgs/{org_id}/tax-codes`, `POST /api/v1/orgs/{org_id}/tax-return-snapshots` |
| Reports/audit | `GET /api/v1/orgs/{org_id}/reports/trial-balance`, `POST /api/v1/orgs/{org_id}/report-runs`, `GET /api/v1/orgs/{org_id}/audit-events` |

Paths in this table are complete examples. All other warehouse, unit, reservation, return, allocation, reopen, attachment-download, and job-status routes use the same explicit organization prefix. Resource families include only actions allowed by their lifecycle; there is no generic edit/delete endpoint for posted financial data.

- Use bounded pagination, allowlisted ordering/filtering, date-range limits, and query-count budgets backed by selector tests and `FETCH_RAISE` where applicable.
- Standard request headers: `Idempotency-Key` is required on the mutation commands listed in Section 8; `If-Match` carries the last-read version/ETag for draft edits; `X-CSRFToken` is required for unsafe session-authenticated requests; and optional `X-Request-Id` supplies a bounded, validated correlation ID. Generate a request ID when absent or invalid and return the effective `X-Request-Id` on every response, matching the error body's `request_id`. Correlation IDs never authorize a request or replace idempotency keys.
- Return a consistent error shape: `{code, message, field_errors, request_id}` without stack traces.
- Distinguish unauthenticated, unauthorized, invalid state, insufficient stock, duplicate request, stale version, and closed-period failures.
- Use `201` for creation, `202` for export jobs, `409` for state/idempotency conflicts, and `422` for schema validation; document business-validation status choices consistently.
- Derive totals and organization-sensitive fields server-side. Explicit schemas prevent mass assignment of approval, posting, and ownership fields.
- Publish example requests/responses and an OpenAPI artifact for frontend integration. Restrict interactive documentation in production.

## 15. Authentication and application security

Start with Django session authentication for the first-party web client, secure HttpOnly session cookies, HTTPS, and explicit Django Ninja/Django CSRF enforcement on every unsafe cookie-authenticated operation, including login and logout. Add `GET /api/v1/auth/csrf`: use Django `get_token()` with cookie bootstrap such as `ensure_csrf_cookie`, return the masked token in a non-cacheable JSON response, and accept it in `X-CSRFToken` on subsequent unsafe requests. Refresh the token after login rotation. Authentication transport for future mobile/partner clients is a separate decision; do not create an ad hoc JWT implementation. [Django CSRF integration](https://docs.djangoproject.com/en/6.1/howto/csrf/).

Prefer a same-origin frontend/API deployment. If the frontend is on a trusted sibling subdomain, document exact HTTPS frontend/API origins; keep session cookies host-only, send credentialed requests, allow only the frontend origin in credentialed CORS, and configure its full origin in `CSRF_TRUSTED_ORIGINS`. Use secure SameSite settings appropriate to the actual same-site deployment; CORS permission does not replace CSRF checking. The masked bootstrap token avoids requiring frontend JavaScript to read an API-host cookie. Do not use wildcard credentialed origins or broaden cookie domains to untrusted subdomains. Verify bootstrap, login rotation, logout, and preflight behavior in Week 2 and browser integration tests.

Require server-side authorization on every operation and object lookup. Include organization isolation tests for normal reads, nested relations, administrative actions, imports, background jobs, and report downloads.

Add password validation, controlled account recovery, login throttling, session expiry/revocation, and privileged-user MFA. Prototype django-otp TOTP/recovery-token integration during the Week 2 dependency gate; pin a validated version or select a reviewed alternative at that gate if compatibility fails. Cover enrollment, challenge, replay prevention, recovery, device removal, and step-up checks for sensitive operations. Avoid user enumeration in authentication responses.

Keep secrets outside source control, set `DEBUG=False` in production, enforce allowed hosts and secure proxy settings, redact sensitive data from logs, and use the database privileges and Admin restrictions in Sections 4 and 6.

For attachments, enforce size limits and MIME/magic-byte allowlists before storing them in an isolated private quarantine namespace. An outbox-backed worker streams the exact checksummed object to the isolated ClamAV service and records the engine/signature version and result. Only a successful clean verdict promotes that object to downloadable status; errors, timeouts, and stale signatures leave it quarantined and generate an actionable exception. Serve approved files through authorized short-lived links from an isolated download origin with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`. The no-service SQLite profile may disable attachment ingestion; production has no scan-bypass fallback.

## 16. Development, migration, and data import

### Development setup

1. Initialize the repository and dependency lock; configure the agreed Python runtime and custom user model.
2. Add settings profiles, `.env.example`, structured logging, health checks, and the SQLite onboarding/unit-test profile.
3. Add Docker PostgreSQL 18 as the documented default for domain development and PostgreSQL-only migrations. Add Redis/worker/ClamAV profiles; run the complete dependency/auth/PDF/scanning compatibility gate in Week 2 before locking versions.
4. Run schema migrations and seed synthetic organizations, roles, warehouses, accounts, products, and example documents.
5. Configure CI with SQLite smoke/migration checks and required PostgreSQL integration, custom-DDL, and application-role enforcement checks.
6. Document setup, API conventions, posting invariants, accounting mappings, and database differences.

### SQLite to PostgreSQL

Use Django migrations to build a clean PostgreSQL schema; never copy the SQLite database file into production. Normally development data is disposable. If approved pilot data must move, perform a controlled, versioned export/import with a rehearsal, maintenance window, backup, explicit UUID/foreign-key preservation, sequence repair where needed, validation, and rollback procedure.

Validate row counts, document uniqueness, base-unit quantities, inventory values, journal balance, tax totals, AR/AP balances, and attachments before enabling writes. Do not use an unreviewed fixture dump as a financial migration strategy.

### Opening balances and historical imports

Imports support upload validation, dry-run, row-level errors, batch identity, source checksums, idempotent retry, and reconciliation reports. Import parties/products first, then approved opening stock, open AR/AP items, and balancing GL entries at an agreed cutover date. Avoid double-counting inventory when both opening stock and opening trial-balance data are loaded.

Historical documents either migrate with complete source/ledger links or remain in a clearly separated read-only archive. They must not accidentally repost into opening balances. An accountant signs off the opening reconciliation before live transactions begin.

## 17. Verification strategy

Tests focus on business invariants and failure scenarios, including database behavior that could change money or stock. A successful happy-path API request is insufficient evidence of accounting correctness.

| Layer | Required coverage |
| --- | --- |
| Calculators | Units, decimal precision, inclusive/exclusive tax, largest-remainder allocations, weighted average, variance floors, cost residuals |
| Domain services | Partial receipts/deliveries/returns, service/non-stock invoices, direct AP bills, count cancellation, approvals |
| Ledger integration | Atomic stock/tax/GL effects, source uniqueness, payment reversals, immutable-ledger privileges, deferred aggregate checks |
| Authorization | Explicit organization/warehouse scope, two-organization browser tabs, policy-permitted self-approval flags, Admin restrictions, export access |
| PostgreSQL concurrency | Sorted multi-line locks, disjoint-SKU throughput, last-item sales, first bucket creation, duplicate commands, payments/reversals, close races |
| Reporting | As-of valuation, historical aging, tax snapshots, net inventory controls, year-end/interim earnings, query budgets with `FETCH_RAISE` |
| Operations | Both-engine migration rehearsals, backup restoration, worker retries, CSRF bootstrap, MFA recovery, scanned private files, signed evidence verification |

### Mandatory acceptance scenarios

1. Two independent database connections try to sell the last unit: exactly one succeeds, with no negative balance and no partial journal.
2. Repeating a posting or payment request produces one business effect and returns the original result; a reused key with changed data is rejected.
3. A failure between movement creation and journal completion rolls back movements, balances, tax rows, document status, and audit posting together.
4. A partially received purchase order and partially invoiced receipt retain correct remaining quantities and GRNI.
5. A partial transfer remains in transit until receipt; losses require an approved separate entry.
6. A return after a price, tax-rate, or average-cost change uses the original applicable commercial/tax and issue-cost evidence.
7. Returns, refunds, and payment allocations cannot cumulatively exceed eligible original amounts or quantities.
8. A tax period can be reproduced from its retained rule versions and transactions after configuration changes.
9. Inventory valuation equals its GL control balance; AR, AP, and tax controls reconcile to their subledgers.
10. Period closing and concurrent posting cannot leave a transaction in a closed period without inclusion in its close checks.
11. A user cannot access another organization's data through IDs, filters, foreign keys, attachments, or export jobs.
12. Restoring a production-like backup reproduces agreed control totals and report checksums.
13. Opposite request-line ordering produces the same lock ordering; disjoint-SKU postings proceed concurrently until the short statutory-number allocation step, without an early shared journal counter bottleneck.
14. The normal application role cannot update/delete/truncate a ledger, add lines to an old entry, insert a cross-organization link, or commit a missing-line/unbalanced journal; editable draft workflows still succeed. For the append-guard check, commit a complete entry in transaction A, then attempt an otherwise balanced line append in transaction B and assert the guard-specific rejection rather than a balance-constraint error.
15. Non-stock/service sales and direct non-PO supplier bills create correct revenue/expense, tax, and AR/AP without stock movements or GRNI.
16. A payment reversal atomically restores every affected open item, preserves original allocations, reverses the journal, and rejects a second reversal, including when it races a new allocation.
17. A cancelled count releases its own freezes; existing reservations survive a count, and a counted shortage cannot produce negative availability or silently discard reservations.
18. Damaged returns do not change the healthy moving average; positive/negative receipt variances reconcile exactly, including no-stock cases, repeated attempts, and the carrying-value floor.
19. Multi-line discounts/tax with a one-minor-unit residual are deterministic under reordered input; stored line sums equal invoice and GL totals exactly.
20. Strict approval policy rejects self-approval; an explicitly permitted pilot policy succeeds within its limits and flags the exception in audit exports.
21. Year-end close/reversal/reclose is idempotent, preserves annual profit reporting, and produces a balanced balance sheet without double-counted current-year earnings.
22. An insufficient-stock rejection leaves no cached result and the same key succeeds after replenishment; transient lock failures also leave no false completed response.
23. Two organization tabs, CSRF bootstrap/login rotation, scanner failure/quarantine, and production-image PDF rendering behave according to the documented contracts.

Run lock tests using real transactions and independent connections, such as Django `TransactionTestCase` or pytest transactional database fixtures, against PostgreSQL. Ordinary Django `TestCase` wrapping can conceal incorrect lock usage. [Django locking test guidance](https://docs.djangoproject.com/en/6.1/ref/models/querysets/#select-for-update).

Scenario 14's transaction-ID append-guard test must use `TransactionTestCase` or pytest with transactional database access and explicit commit boundaries. A single-transaction Django `TestCase`, even with nested `atomic()` blocks, keeps `pg_current_xact_id()` unchanged and cannot verify rejection after the creating transaction commits. [Django transaction-aware testing](https://docs.djangoproject.com/en/6.1/topics/testing/tools/#transactiontestcase).

Require formatter/linter/type checks, migration-drift checks, calculator/domain tests, PostgreSQL integration tests, and security configuration checks before release. Generate coverage reports, but use invariant coverage and accountant-approved examples as the primary quality gate.

## 18. Deployment and operational readiness

Deploy the same immutable application image to staging and production with separate secrets, databases, storage, and worker queues. Production consists of the reverse proxy, web processes, PostgreSQL, workers/scheduler, Redis, private/quarantine object storage, an isolated ClamAV service with FreshClam updates, and the separately controlled evidence-signing key service. Build ReportLab's fonts/image dependencies into the image verified in Week 2.

- Run migrations as a controlled release step, not separately from every web worker. Prefer backward-compatible expand/migrate/contract changes and documented roll-forward recovery.
- Run Django deployment checks, verify schema/custom triggers/constraints and non-owner role privileges, then enable traffic and perform a non-destructive smoke check. Repeat the full release gate at the planned Django 6.2 LTS checkpoint.
- Provide liveness and database-aware readiness endpoints without leaking configuration.
- Use encrypted database backups, PostgreSQL point-in-time recovery where supported, private attachment backups, and a scheduled restore drill.
- Treat PostgreSQL as the business source of truth. Redis loss must not erase accounting work; the durable outbox can redispatch pending jobs.
- Keep scheduled operational tasks idempotent, including reservation expiry, low-stock alerts, outbox delivery, and reconciliation checks. A single scheduler coordinates execution.
- Monitor ClamAV readiness and signature freshness; never expose its scanning socket publicly. A scan outage blocks attachment release, with bounded retry and operator-owned remediation. Validate quarantine/download isolation and signature updates in staging before pilot.
- Verify evidence-pack signatures with the retained key version and test recovery of verification access. Keep signing permissions and key rotation separate from application database ownership.
- Define connection limits, worker concurrency, request/job timeouts, and report workload limits against the chosen hosting resources.
- Prepare runbooks for failed posting, reconciliation differences, stuck transfers, deadlocks, worker backlog, data import rollback, and backup recovery.

Proposed pilot objectives, to validate against an agreed dataset and workload: normal paginated reads and postings below 500 ms at p95 excluding export generation; 99.5% monthly API availability; database recovery point within 15 minutes and recovery time within four hours. Confirm budgets, production scale, and hosting capability before treating these as service commitments.

Monitor posting failures, stock availability conflicts, ledger imbalance/reconciliation exceptions, lock waits by class, statutory-sequence hold time, stale count freezes, slow queries, error rates, outbox lag, failed jobs, quarantined-file backlog, scanner signature age, evidence-signing failures, export duration, storage growth, and backup age. Route actionable alerts to named operators and retain request IDs for investigation.

## 19. Delivery phases and completion gates

Retain the full first-release scope, including bank statement import/reconciliation, late landed-cost allocation, impairment, price lists, and externally signed evidence packs. Use a **28-36 week planning range with a 32-week baseline**, assuming two backend engineers, shared QA/DevOps support, and scheduled product-owner and accountant availability. Discovery occupies two weeks and overlaps technical setup. A 28-week outcome requires agreed module overlap and a narrowly bounded pilot; allow up to 36 weeks for integration and accounting/UAT findings. A single-engineer delivery needs a longer estimate. Re-estimate at the end of discovery and the first ledger prototype, including jurisdiction complexity, holidays, staffing, and migration volume.

| Phase | Indicative timing | Deliverables | Completion gate |
| --- | --- | --- | --- |
| 0. Domain discovery | Weeks 1-2, overlapping foundation | Workflow workshops, one jurisdiction, chart of accounts, costing/variance/recognition policies, approval matrix, scale and sample documents | Product owner/accountant approve bounded scope and representative worked examples; open issues have owners and deadlines |
| 1. Foundation and compatibility | Weeks 1-3; dependency gate in Week 2 | Custom user, explicit organization URLs, CSRF/MFA, CI, SQLite/PostgreSQL profiles, vendor-gated DDL prototype; Ninja/Psycopg/Celery/Redis/MFA/ReportLab/ClamAV checks in the production image | Entire candidate stack works; versions are locked; migration/state and access boundaries verified |
| 2. Inventory and accounting kernel | Weeks 4-7 | Item types, catalog/units/price lists, stock buckets, reservations, weighted average, immutable journals, line rounding/tax calculators, lock hierarchy, numbering, idempotency, audit | Last-unit/multi-line races, rollback, exact money, cross-org FKs, append-only privileges, and deferred balance checks pass on PostgreSQL |
| 3. Purchasing and warehouse workflows | Weeks 8-11 | Orders/receipts, transfers, freeze/cancel counts, adjustments, supplier matching, direct AP bills, GRNI/input tax, supplier returns, receipt/late landed-cost variance allocation | Purchase-to-payment examples and variance floors reconcile stock, GRNI, AP, and tax |
| 4. Sales and settlements | Weeks 12-15 | Reservations, mixed stock/service invoices, coordinated stock delivery, AR/output tax, inspected returns, credits, deposits, receipts/refunds, payment reversals | Sales/return/bounced-payment examples reconcile revenue, COGS, healthy-pool values, AR, and tax |
| 5. Accounting close | Weeks 16-19 | Manual/expense journals, bank import/matching/reconciliation, impairment, period close/reopen, fiscal year-end transfer and interim earnings | Accountant accepts close/reopen/year-end and net-control examples; balance sheets balance before/after close |
| 6. Jurisdiction tax and cutover tooling | Weeks 20-23 | Final jurisdiction adapters, effective rules, tax workpapers/periods, opening-balance and historical import tooling, rehearsal datasets | Official rules and worked examples approved; dry-run imports and tax snapshots reconcile |
| 7. Reporting and hardening | Weeks 24-27 | Full report catalog, CSV/ReportLab PDFs, signed evidence packs, self-approval exception reports, retention, Admin restrictions, load/security/recovery work | Reports reconcile; query budgets, two-org/browser security, AV quarantine, signatures, and restore checks pass |
| 8. Pilot and cutover | Weeks 28-31 | Migration rehearsal, warehouse/accountant UAT, production readiness, training/runbooks, controlled cutover and monitored pilot | Opening balances signed off; actual period-close rehearsal complete; upgrade decision recorded; no unresolved critical defects |
| 9. Release stabilization reserve | Week 32 baseline; extend within the planning range when needed | Resolve integrated pilot findings and verify fixes against affected controls | Release owner and accountant approve wider rollout against the definition of done |

Accounting, tax calculation, authorization, and audit foundations begin with the ledger kernel and continue through all phases. Approved baseline tax fixtures are required before purchase/sales posting; Phase 6 completes jurisdiction coverage and cutover rather than adding tax to previously posted transactions. Lot/expiry requirements must be decided before Phase 2; required serialized tracking or complex statutory integration changes the estimate.

The Django 6.2 LTS checkpoint is tied to its scheduled April 2027 release, independent of phase numbering. For a December 2026 start, assess it during the accounting-close portion of the baseline, plan staging validation promptly after a stable release, and target the validated upgrade before pilot. An unresolved dependency or changed upstream schedule must have an explicit owner, deadline, and pilot decision; never drift past the 6.1 security-support deadline by default.

## 20. Main risks and mitigations

| Risk | Mitigation |
| --- | --- |
| SQLite hides concurrency or decimal issues | Required PostgreSQL checks from Phase 1; production-enforced posting controls |
| Wrong or incomplete tax assumptions | Confirm jurisdiction early; use official effective rules and accountant-approved fixtures |
| Stock and accounts diverge | One posting transaction, immutable ledgers, control-account reconciliation, close gate |
| Backdated changes alter prior cost or reports | Restrict valuation backdating; use explicit current-period adjustments and retained snapshots |
| Returns and late acquisition costs distort margins | Exclude damaged returns from the healthy pool; retain original issue costs; approve variance convention, floors, and exception handling |
| Excessive ERP scope delays release | Rebaseline full scope to 28-36 weeks; separate accounting-close from tax/migration work and gate each phase |
| Shared counters or inconsistent row order serialize/deadlock posting | Sort every lock class, take statutory numbering locks last, and use UUID/internal sequence IDs elsewhere |
| Cross-organization data exposure | Scoped service/query design, related-object validation, isolation tests, database controls |
| Dependency or framework support expires | Prove the entire production-image stack in Week 2 and run the explicit April 2027 Django 6.2 LTS checkpoint |
| Scanner or evidence-signing service fails | Keep unscanned files quarantined; monitor signatures/queues and retain verifiable signed evidence versions |
| Opening data is incomplete or double-counted | Dry-runs, cutover controls, stock/AR/AP/GL reconciliation, accountant acceptance |
| Unrecoverable operational failure | Tested backups, restore drills, outbox recovery, documented operator ownership |

## 21. Definition of done for the first production release

- Agreed warehouse, purchasing, non-PO AP, stock/service sales, inspected returns, settlement/payment reversal, and fiscal close workflows work through explicit organization-scoped APIs.
- Stock cannot become negative or be posted twice, including under concurrent requests.
- Every posted stock/financial transaction has consistent source snapshots and immutable ledger/tax/audit evidence, enforced under the non-owner application role without blocking legitimate draft editing.
- Inventory, AR, AP, and tax reports reconcile to the general ledger on the signed-off pilot dataset.
- The selected jurisdiction's configured tax examples and mandatory document fields have been reviewed and accepted.
- PostgreSQL migrations, concurrency tests, authorization checks, deployment checks, export controls, and restore drills pass.
- Opening balances, a complete period close, and fiscal year-end/interim earnings have been rehearsed with the accountant and warehouse users; all balance-sheet cutoffs balance.
- Non-stock lines, count cancellation, deterministic rounding, policy-permitted self-approval flags, damaged-return exclusion, and negative variance floors pass their acceptance examples.
- Full dependency/PDF/MFA/CSRF/scanning checks and the Django LTS upgrade checkpoint have passed or have an explicit supported pilot decision with a deadline.
- API documentation, deployment/recovery runbooks, operational monitoring, and ownership are in place.
- No unresolved defect can change stock, money, tax, access boundaries, or audit evidence without detection.

## 22. Decisions to resolve during discovery

1. Business type, country/jurisdiction, tax registrations, accounting framework, and financial year.
2. Pilot organization count, warehouse/location structure, users, concurrent transactions, SKU count, and historical data volume.
3. Currency precision, fractional units, packaging conversions, lot/expiry/serial requirements, and barcode rules.
4. Acceptance of moving weighted average, the pooled-quantity variance approximation or an approved alternative, impairment, damaged-return treatment, and valuation backdating restrictions.
5. Stock/service sales recognition and tax-point policy, direct AP coding, supplier tolerances, payment reversals, credit limits, deposits, approval thresholds, and any permitted pilot self-approval.
6. Required invoice layouts, report formats, statutory exports, retention periods, and external accounting integrations.
7. Client hostnames/CSRF/CORS constraints, complete dependency gate, production hosting/scanner/signing service, backup objectives, operational owners, 28-36 week staffing/budget, and the Django LTS upgrade checkpoint.

These decisions refine the implementation backlog. They do not prevent creating the project foundation and proving the requested technology stack.
