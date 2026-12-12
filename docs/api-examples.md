# Frontend API contract and examples

Base URL: `http://127.0.0.1:8000/api/v1`. JSON requests reject unknown input fields. IDs are UUIDs; dates are ISO dates and timestamps include UTC/offset. Monetary outputs ending `_minor` are integer kobo for NGN. Send quantities/unit prices/rates as strings, never floating-point JSON numbers.

## Session and request headers

First `GET /auth/csrf` returns `{"csrf_token":"..."}` and sets a CSRF cookie. `POST /auth/login` with `{"username":"...","password":"...","token":""}` and `X-CSRFToken` establishes the session. If enrolled, supply the TOTP or one-use recovery token. Save the returned rotated `csrf_token`. Cookies are HttpOnly; read the token from JSON. Use `GET /auth/me` to verify the session. Enrollment, confirmation, challenge, recovery-token generation, device removal, password reset, and logout live under `/auth`.

| Header | Contract |
| --- | --- |
| `Content-Type: application/json` | JSON requests; attachments use multipart form data |
| `X-CSRFToken` | Required for all unsafe HTTP methods, including anonymous login/reset |
| `Idempotency-Key` | Required for mutating tenant commands; 1–128 letters, digits, `._:-` |
| `If-Match: "3"` | Current quoted version for document replacement and submit/approve/cancel |
| `X-Request-Id` | Optional correlation ID, 1–64 letters, digits, `._-`; invalid values are replaced |

Idempotency scope is organization + user + operation + key. Payload changes with an existing key return 409. Successful responses replay their original HTTP status and body; authorization is checked again. Failed commands roll back, including the idempotency reservation, and can be retried after fixing the cause. Retain the exact key and payload when recovering from a lost response. Organization creation itself returns 201 but has no tenant idempotency scope.

Status conventions: create/prepare 201; queued export 202; workflow/post/read 200. Responses include `X-Request-Id`. `GET /orgs/{org_id}/documents/{id}` also returns an `ETag` such as `"3"`. Paginated document, product, journal, and audit lists accept `limit`/`offset`; read their response envelopes for `items`/`total`.

Business failures use:

```json
{
  "code": "insufficient_stock",
  "message": "The requested quantity is unavailable.",
  "field_errors": {},
  "request_id": "..."
}
```

401 requires sign-in; 403 denies a permission/CSRF check; 404 hides inaccessible resources; 409 is a business/idempotency conflict; 412 means stale version; 422 is invalid input/configuration; 428 requires `If-Match`; 429 is throttling; 503 is unavailable infrastructure. Never assume a failed HTTP connection means the transaction failed—retry with its original key.

## Organization and master data

`POST /orgs`:

```json
{
  "name": "Example Trading Ltd",
  "currency": "NGN",
  "currency_places": 2,
  "jurisdiction": "NG",
  "timezone": "Africa/Lagos",
  "fiscal_year_start": "2026-01-01",
  "tax_registration": "YOUR-VERIFIED-REGISTRATION",
  "address": "Your registered address",
  "allow_self_approval": false
}
```

The creator becomes Owner; default accounts, fiscal/accounting/tax periods, roles, policies, and legal sequences are initialized. Enroll MFA before privileged production work. All following paths are relative to `/orgs/{org_id}`.

Create `/units` (`{"code":"EA","name":"Each","precision":0}`), `/warehouses` (`{"code":"MAIN","name":"Main"}`), `/products` (`{"sku":"ITEM-1","name":"Item","base_unit_id":"UNIT_UUID"}`), and `/parties` (`{"name":"Supplier","kind":"SUPPLIER","tax_registration":"VERIFIED-ID"}`). Customer kind is `CUSTOMER`; `BOTH` is supported. Unit conversions are product-specific at `/products/{id}/conversions`; service/non-stock products do not create physical stock.

`POST /tax-defaults/nigeria` with a reason prepares unapproved 2026 rules. An authorized accountant reviews each rule and `POST /tax-rules/{id}/approve` with a reason under the configured approval policy. `GET /tax-codes` returns codes/versions/components. The ordinary 7.5% code is `NG_VAT_7_5`; eligible recoverable purchase VAT uses an explicitly separate code. Exempt, zero, and out-of-scope treatments require deliberate selection. HTTPS source links are evidence references; the API does not certify a source's legal interpretation.

## Receive, invoice, and sell

Create `POST /goods-receipts`:

```json
{
  "business_date": "2026-12-01",
  "party_id": "SUPPLIER_UUID",
  "warehouse_id": "WAREHOUSE_UUID",
  "reason": "Authorized direct receipt",
  "lines": [{"product_id":"PRODUCT_UUID","quantity":"10","unit_price":"1000"}]
}
```

For every financial/stock document, use its returned `id` and `version`:

1. `POST /documents/{id}/actions`, `If-Match: "1"`, `{"action":"submit","reason":"Ready for review"}`.
2. Independent approver sends the returned current version and `{"action":"approve","reason":"Checked source evidence"}`.
3. `POST /documents/{id}/post` with an idempotency key and empty JSON body.

Fetch the latest version between actors. Resource aliases also expose `/{id}/submit`, `/approve`, `/cancel`, and `/post`. Draft totals are provisional; posted totals, tax snapshots, costs, and legal numbers are authoritative. Amounts are calculated server-side.

The receipt debits inventory and credits GRNI. Match `POST /supplier-invoices` to its posted receipt line using `origin_line_id`, the supplier's unique invoice `reference`, and explicit `tax_code_id`:

```json
{
  "business_date": "2026-12-01",
  "party_id": "SUPPLIER_UUID",
  "reference": "SUPPLIER-INV-001",
  "lines": [{
    "product_id":"PRODUCT_UUID", "origin_line_id":"RECEIPT_LINE_UUID",
    "quantity":"10", "unit_price":"1000", "tax_code_id":"TAX_CODE_UUID"
  }]
}
```

Post through the same approval workflow. Recoverable VAT requires organization/supplier registrations and reviewed eligibility. Acquisition cost differences require an approved costing policy and documented allocation; they cannot silently drive the inventory pool negative.

`POST /sales-invoices` supplies customer, warehouse, business date, and lines with product, quantity, unit price, and explicit tax code. Posting coordinates delivery, weighted-average COGS, revenue, output VAT, and receivables. Legal numbers are assigned during posting. `GET /documents/{id}/pdf` downloads a posted invoice/credit PDF from frozen issuer/party/tax snapshots.

`business_date` controls financial recognition; `occurred_on` records actual supply/occurrence; `tax_date` controls VAT rules and registers. Historical tax dates still need an open tax period and the Nigerian earlier-of tax-point rule. Future physical/financial posts are rejected. Inventory chronology cannot be backdated behind a product's posted valuation history.

## Returns, stock, and settlements

Customer `/customer-returns` link original sale lines and delivered lots. `/return-inspections` accept pending physical returns into sellable or damaged stock. Healthy returns restore original net COGS; damaged returns stay outside normal valued stock. `/credit-notes` reverse original commercial/tax amounts separately. Supplier `/supplier-returns` distinguish unbilled GRNI from billed clearing; `/supplier-credits` link the original invoice line plus `related_return_id`.

`/stock/transfers` dispatch sellable buckets into owned transit; `/stock/transfer-receipts` receive partial quantities at the destination. `/stock/counts` freeze the affected buckets on submission and unfreeze on cancel/post. `/stock/adjustments`, `/stock/cost-variances`, and `/stock/impairments` require approved explanations. Impairment uses separate contra-asset balances. `/stock/reservations` holds stock against posted sales-order lines with an aware expiry timestamp; release/expiry frees it.

`POST /payments` prepares a bookkeeping document (no bank transfer):

```json
{
  "party_id":"CUSTOMER_UUID", "bank_account_id":"BANK_ACCOUNT_UUID",
  "business_date":"2026-12-01", "direction":"RECEIPT",
  "amount_minor":107500, "reason":"Customer settlement",
  "allocations":[{"invoice_id":"INVOICE_UUID","amount_minor":107500}]
}
```

Submit/approve/post as usual. `PAYOUT` settles suppliers. `/payments/{id}/allocate` prepares later allocations, and `/payments/{id}/reverse` prepares a full bounced-payment reversal. Refunds use `purpose: "REFUND"` against available deposits/advances. Unallocated Nigerian customer receipts must explicitly be a genuine `REFUNDABLE_SECURITY_DEPOSIT`; taxable advances are blocked until their dedicated VAT workflow is implemented.

`/journal-drafts` supports balanced non-control GL entries. `/opening-items` creates structured AR/AP at cutover; `/opening-journals` supplies complementary GL balances. `/imports/opening-balances` validates at most 100 entries / 1,000 lines:

```json
{
  "batch_id":"STABLE_IMPORT_UUID",
  "dry_run":true,
  "entries":[{"kind":"STOCK","data":{
    "business_date":"2026-01-01","warehouse_id":"WAREHOUSE_UUID",
    "reason":"Approved cutover stock",
    "lines":[{"product_id":"PRODUCT_UUID","quantity":"20","unit_price":"1000"}]
  }}]
}
```

Dry-run rolls back created drafts and returns row errors. Commit the identical source with `dry_run:false` and a new idempotency key. The stable batch ID/source checksum prevents duplicate commits. Commit creates reviewable drafts; it never auto-posts them. Opening documents share a cutover date and must precede live postings.

## Reports, closing, and evidence

`GET /reports/{kind}?as_of=2026-12-01` provides trial balance, general ledger, balance sheet, profit-and-loss, inventory valuation, receivables/payables aging, VAT register, control reconciliation, stock/expiry/low-stock, trade, bank, and audit reports. Use `starts_on` for period reports. Current-stock projections explicitly return `historical:false`; use inventory valuation for historical financial stock. Financial/valuation reports require organization-wide warehouse access. Large trade/ledger reports reject overbroad requests instead of truncating.

`POST /report-runs` (`{"kind":"trial-balance","as_of":"2026-12-01","format":"csv"}`) returns 202. Poll `/report-runs/{id}` then use its authenticated `/download` endpoint. Formats: CSV, PDF, or signed `evidence` ZIP. Run a worker or local `manage.py process_outbox`. Exports expire after seven days and downloads verify content checksums.

Attachments use multipart `POST /documents/{id}/attachments`. Only PDF/JPEG/PNG up to 10 MB with matching magic bytes are accepted. Files remain quarantined until a fresh-signature ClamAV scan succeeds; poll `/attachments/{id}`. Downloading unscanned/rejected files is denied.

Period/tax/year `/close` and `/reopen` endpoints prepare documents. Submit/approve/post them explicitly. Close checks earlier periods, pending work, frozen counts, and control reconciliation. Year-end transfers nominal balances to retained earnings; reopening posts a linked reversal. Tax reports are return workpapers and do not submit statutory returns.
