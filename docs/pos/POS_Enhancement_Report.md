# POS Module Enhancement Report

**Scope:** `/pos` checkout, catalog, session start, and related schema uniqueness.  
**Date:** 5 December 2026  
**Status:** P1 checkout, payment, inventory, and tenant-isolation findings in this module are resolved. The module is not marked commercially complete (POS still does not post into shop sales reports; that remains the existing P2 item).

## Findings (before)

| ID | Severity | Issue |
|---|---|---|
| P1-1 | Critical | `complete_sale` overwrote name/tax/cost from the product row but **kept the browser selling price**. Cart JSON was the financial authority. |
| P1-2 | Critical | Invalid `item_type` could be coerced to a product line. Quick-sale payloads could carry a `product_id`. |
| P1-3 | High | Non-integer `customer_id` (e.g. `"abc"`) was treated as walk-in instead of rejected. |
| P1-4 | High | Duplicate cart lines were not aggregated before stock checks, so two lines of the same SKU could oversell. |
| P1-5 | High | Totals and payments were not Decimal-validated; NaN/Inf and mismatched split payments were not a hard server gate. |
| P1-6 | High | POS session uniqueness was `(user_id, business_date)` without `tenant_id`, colliding across shops that share a numeric user id. |
| P1-7 | Medium | Staff POS writes were not consistently gated with `can("create","sales") or can("create","pos")` on both session start and complete. |
| P1-8 | Medium | Catalog/session-start failures and double-submit on checkout were not handled on the client. |

## Corrections

### Server-side checkout (`models/pos_model.py`)

- Cart lines are classified as `product`, `service`, or `quick` only. Anything else is rejected.
- **Products:** tenant-scoped `FOR UPDATE` load; must be active; `raw_material` / `service` / `raw` types rejected; **name, selling price, tax rate, and unit cost come from the database**; client price/tax/name ignored; quantity aggregated per product vs on-hand stock; `unit_cost_origin='captured'`.
- **Services:** tenant-scoped `FOR UPDATE` load; must be active; **name and price from the database**; tax remains **0** (unchanged business rule).
- **Quick sale:** allowed only when `item_type=quick`; no product/service id; name required (max 200); price via `parse_money` (finite, non-negative, capped).
- Customer ids must parse as positive integers; then `require_customer` enforces tenant scope. Malformed ids raise `ValueError`.
- Discount is parsed as money and cannot exceed server subtotal. Document totals are recalculated with `calculate_document_totals` (GST-on-pre-discount rule unchanged).
- Payments: `cash` / `upi` take the server grand total; `split` amounts must be Cash/UPI and match grand total within **₹0.05**.
- One database transaction covers sale, items, payments, stock decrement (`stock_qty >= line qty`), and `stock_movements`. Any exception rolls back. `GET_LOCK('vera_pos_bill_{tenant}_{year}')` is always released in `finally`.
- Open POS session is re-read `FOR UPDATE` for the authenticated `user_id` **and** `tenant_id`.

### Permissions (`controllers/pos_controller.py`)

- `/pos/session/start` and `/pos/complete` call `_require_pos_write()` (`can("create","sales") or can("create","pos")`). CSRF remains the global `validate_csrf` before_request. Staff POS POST paths stay on the existing `/pos/complete` and `/pos/session/start` allow-list.

### Schema (`utils/schema.py`)

- Tenant-scoped unique index `uq_pos_sessions_tenant_user_day` on `(tenant_id, user_id, business_date)` when data is clean; legacy `uq_pos_session_user_day` is dropped after that index is present. Bill numbers remain tenant-scoped (`uq_pos_sales_tenant_bill`).

### Frontend (`static/js/pos.js`)

- Layout and workflow unchanged.
- Finite numeric helpers for totals, quick sale, and split payments.
- Catalog non-OK / non-array responses show “Could not load catalog.”
- Session start parses JSON, checks `ok`, and surfaces failures.
- `checkoutBusy` plus disabled Complete button to prevent double submit.
- Client checks are UX only; the server remains the authority.

## Files changed

- `models/pos_model.py`
- `controllers/pos_controller.py`
- `static/js/pos.js`
- `utils/schema.py`
- `tests/test_pos.py` (new)
- `docs/pos/POS_Enhancement_Report.md` (this file)

No changes to Sales, Purchase, or Payment document workflows. No new Python dependencies.

## Tests executed

Command (WSL, MariaDB via DDEV):

```text
DB_HOST=127.0.0.1 DB_PORT=61064 DB_USER=db DB_PASSWORD=db DB_NAME=db
./venv/bin/python -m pytest tests/test_pos.py -q --tb=short
```

**Result: 6 passed in 3.05s** (`tests/test_pos.py`).

Coverage in that suite:

- Product checkout uses database selling price; client price/tax/name ignored; unit cost captured; stock and `stock_movements` consistent.
- Inactive product, raw material, and cross-tenant product rejected.
- Service checkout uses database price; inactive and cross-tenant services rejected.
- Invalid quick-sale name/id, NaN/Inf/negative qty, and unknown `item_type` rejected.
- Cash, UPI, and exact split payments accepted; mismatched split rejected.
- Malformed customer id and cross-tenant customer rejected.
- Insufficient stock (including duplicate lines of the same SKU) rejected without overselling.
- Mid-checkout payment insert failure rolls back sale rows and stock.
- Wrong user cannot complete against another user’s session.
- Concurrent checkouts produce distinct bill numbers.
- POS write routes abort 403 when `can()` is false.
- CSRF: missing token → 400; `X-CSRF-Token` accepted. `pos.js` sends `X-CSRF-Token` / `csrf_token` and uses `checkoutBusy`.

Related suites:

```text
./venv/bin/python -m pytest tests/test_totals.py tests/test_schema_versions.py tests/test_product_masters.py tests/test_shop_hardening.py -q --tb=line
```

**Result: 12 passed, 1 failed in 1.28s.**

The failure is `tests/test_schema_versions.py::test_tenant_id_default_matches_legacy_shop` (`products.tenant_id` COLUMN_DEFAULT is `None`, expected legacy shop id `1`). That assertion is about global `tenant_id` defaults, not POS checkout, and was not introduced by the POS unique-index change.

`from app import app` isolation tests were not re-run here (venv historically missing `requests`; those tests are out of POS scope).

## Security / financial-integrity / tenant-isolation summary

- **Financial integrity:** Selling price, tax, service price, names, discount cap, GST, grand total, and payment allocation are computed from tenant-scoped database rows and Decimal parsers. Browser numbers cannot underprice a line or invent tax.
- **Inventory integrity:** Quantities are aggregated, rows locked, stock updated with `stock_qty >= qty`, movements written in the same transaction, and failures roll back.
- **Tenant isolation:** Products, services, customers, sessions, bill locks, and stock updates are all keyed by `tid()`. Cross-tenant ids fail closed. POS day sessions are unique per tenant rather than globally per user id.
- **AuthZ / CSRF:** Existing CSRF validation is unchanged. POS mutations still require a create grant on sales or POS; staff may complete POS via the existing path allow-list plus that grant.

## Print / sales view (5 Dec 2026)

POS bills on `/sales/pos/<id>` reuse the sales invoice template. Line items were stored but could disappear in **Print Invoice**: `html { overflow-x: clip }` plus `page-break-inside: avoid` on the items table clipped the table off the first printed page. Print CSS now allows overflow, and POS lines are loaded with `product_name`, qty, rate, GST, amount, HSN/unit (product or service). Totals and checkout accounting are unchanged.

Print layout follow-up: Shop Details / Customer Details boxes share the same height and a smaller type size. POS Bill (or Sales Invoice) meta is one line. Subtotal, discount, GST, and grand total sit in a separate block after the item rows so they print once at the end of a multi-page bill instead of repeating via `table-footer-group`.

After POS checkout, **Print** downloads a PDF named `{bill_no}.pdf` (`Content-Disposition` plus `showSaveFilePicker` suggestedName / `a.download`). The Windows “Save Print Output As” dialog from Microsoft Print to PDF cannot be given a default name by a web page; the generated file uses the bill number instead. Checkout totals are unchanged.

## Remaining (not P1 for this pass)

- POS still uses a separate ledger; shop sales reports do not automatically include POS (documented P2).
- Service GST remains 0 unless a later confirmed requirement changes it.
- Test database `customers` table in this environment lacks `email`/`phone`; POS tests insert using the columns that exist.
