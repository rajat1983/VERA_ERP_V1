# Sales Add Enhancement Report

**Scope:** `/sales/add`, `create_sale()`, Quick Add Customer, invoice-line persistence and invoice retrieval/display.  
**Out of scope:** `/sales` listing, sales edit, cancellation, POS.  
**Branch:** `VERA_ERP_V4`  
**Date:** 5 December 2026  
**Status:** Architecture corrections plus sales-only 3-dp quantity reject, zero-price alignment, and QTY_MAX-before-quantize are implemented.

## Findings

| ID | Severity | Issue |
|---|---|---|
| S1 | High | Product IDs were stored as strings. `"1"` and `"01"` / `"1.0"` were treated as different lines. Duplicate detection ran before tenant/active checks. |
| S2 | High | `create_sale` did not require an active, current-tenant product. Inactive and foreign-tenant IDs could be posted. Stock was checked on a **separate connection**, then deducted later without `FOR UPDATE`. |
| S3 | High | Invoice lines stored qty/price only. View joined live `products` for name, HSN, unit, and GST %, so master-data edits rewrote historical invoices. |
| S4 | Medium | Customer ID was only checked as a non-empty string. Inactive and foreign-tenant customers were not rejected. |
| S5 | Medium | Quantity used `int()`, truncating fractions. Date was unvalidated. NaN/Inf/out-of-range money could raise or persist badly. |
| S6 | Medium | Failed POSTs re-rendered a blank form. Confirm-then-submit had no busy flag, so double submit was possible. |
| S7 | Policy | Staff may POST `/sales/add`. The UI always exposes selling price and 0–100% discount. **No role-based price or discount cap exists in code.** |
| S8 | Medium | Shared `parse_qty()` silently quantized more than 3 decimal places (`1.2345` → `1.235`). |
| S9 | Medium | Backend allowed `price = 0`; add-sale JS treated `price <= 0` as incomplete, so free/promotional lines could not be confirmed in the browser. |
| S10 | Medium | `_parse_sale_qty` called `quantize()` before the `QTY_MAX` check, so extreme Decimals could raise unhandled `InvalidOperation`. |
| S11 | High | `sale_create.html` looped `{% for item in form.items %}`. Jinja binds that to `dict.items`, so GET `/sales/add` raised `TypeError: 'builtin_function_or_method' object is not iterable`. |

## Pricing and discount policy (decision required)

Inspected `utils/permissions.py`: staff can create/edit sales (including `/sales/add` and `/sales/quick-customer`). There is no rule that staff must use `selling_price` or that discount is limited below 100%.

**Enforced behaviour:** any caller that can create a sale may post a non-negative selling price and a 0–100% header discount. Server GST still uses the **product master tax rate at invoice time** (now snapshotted), not a posted GST field. Existing price-override behaviour is preserved.

**Decision still required from the business owner:** should staff (or any role) be forbidden from changing price, or capped to a maximum discount percent? Do not invent a threshold until that is confirmed.

## Historical snapshots and legacy invoices

Idempotent helper `ensure_sale_item_snapshots()` (invoked from `ensure_schema()`):

- Adds nullable `sale_items.product_name`, `product_description`, `hsn_code`, `unit`, `tax_rate`.
- Promotes integer `qty` to `DECIMAL(12,3)` when the column is still an integer type.
- **Does not backfill** from current product masters. Existing rows stay NULL.

New invoices copy name, description, HSN, unit, and tax rate inside the same transaction as the sale.

`get_sale_by_id` uses `COALESCE(snapshot, live product)` and `LEFT JOIN products` so a deleted SKU can still print from the snapshot.

**Legacy limitation:** invoices created before this migration have NULL snapshot columns. Display falls back to **today’s** product name/HSN/unit/GST %. Header `gst_amount` and stored `line_total` are not rewritten. Printed GST **%** on those old lines can therefore diverge from what was charged if the master tax rate changed later. New invoices do not have that gap.

`ensure_customer_columns()` and `sales.remarks` are additive, nullable/defaulted, and do not rewrite rows. They exist so Quick Add / invoice view work on stripped test schemas.

## Fixes

### Product and stock

- Product IDs are parsed as positive integers (`Decimal` so `"01"` and `"1.0"` canonicalize to `1`) **before** duplicate detection.
- `require_product(..., require_active=True, for_update=True)` on the sale connection. Missing, inactive, and other-tenant products are rejected.
- On-hand stock is read from the locked row, then reduced with `stock_qty >= qty`. Failure rolls back header, lines, and movements. Movement type remains `sale` with negative quantity and `reference_type='sale'`. Historical `unit_cost` capture is unchanged.
- Exclusive `line_total` (`qty × price`) and header GST via `calculate_document_totals` are unchanged.

### Customer and Quick Add

- Customer ID must be a positive integer. `require_customer(..., require_active=True, for_update=True)`.
- Quick Add still forces `Active`, uses `tid()`, and sends `X-CSRF-Token` / `csrf_token` from `sales.js`. Search remains tenant-scoped and active-only.

### Input and form

- Sale date must be a real `YYYY-MM-DD` calendar date.
- Quantity, price, and discount use Decimal finite-number parsers (qty up to 3 dp, money 2 dp, discount 0–100%).
- **Sales quantity** uses a sales-only parser (`_parse_sale_qty`): finite and non-negative; `QTY_MAX` is checked **before** `quantize()`; scale is inspected via `normalize().as_tuple().exponent` so `1.2345` is rejected without rounding; `1` / `1.2` / `1.25` / `1.234` are kept. Extreme exponents (`1e50`, `1e999999`) become `ValueError`, not `InvalidOperation`. Shared `parse_qty()` is unchanged.
- Zero selling price is allowed on the server and in `sales.js` (`price < 0` is rejected). Discount and GST formulas are unchanged (a zero line contributes zero GST and zero discount base).
- Failed `/sales/add` re-renders customer, date, lines, qty, price, discount, and remarks. Qty inputs use `step="0.001"`. Confirm Save sets `dataset.busy` and disables submit.
- Line rows iterate `form['items']` so Jinja does not bind `dict.items`.

## Files changed

- `models/sales_model.py` — create validation, snapshots, transactional stock; sales-only qty scale reject; `QTY_MAX` before quantize; zero price allowed.
- `controllers/sales_controller.py` — form preservation; no traceback dump to the user.
- `utils/ownership.py` — optional `require_active` on product and customer (default off for purchases/POS).
- `utils/schema.py` — `ensure_sale_item_snapshots`, `ensure_customer_columns`, `sales.remarks`.
- `templates/sales/sale_create.html` — posted values, fractional qty, `id="saleForm"`; `form['items']` (not `form.items`).
- `static/js/sales.js` — duplicate-submit guard; allow zero price; reject qty with more than 3 dp.
- `tests/test_sales.py` — dedicated regression suite.
- `docs/sales/Sales_Add_Enhancement_Report.md` — this report.

Invoice numbering (`GET_LOCK` + year sequence), accounting formulas, and GST-on-pre-discount-line rules were not changed.

## Tests

```bash
export DB_HOST=127.0.0.1 DB_PORT=61064 DB_USER=db DB_PASSWORD=db DB_NAME=db
./venv/bin/python -m pytest tests/test_sales.py -q --tb=short
./venv/bin/python -m pytest tests/test_sales.py tests/test_totals.py tests/test_pos.py tests/test_purchases.py -q --tb=line
```

**Results (5 December 2026, DDEV MariaDB `db` on `127.0.0.1:61064`):**

- `tests/test_sales.py` — **19 passed**
- Combined sales + totals + POS + purchases — **45 passed**

Coverage in `test_sales.py` includes active/inactive/missing/cross-tenant products and customers; invalid dates and malformed IDs; duplicate IDs including alternate numeric forms; qty with 1–3 dp and rejection of 4+ dp; values above `QTY_MAX` and extreme Decimal exponents (`1e50`, `1e999999`); zero-priced lines and negative prices; JS/HTML consistency for zero price and qty scale; NaN/Infinity/negative/excessive values; staff price override and discount (current policy); snapshot vs master-data change; legacy COALESCE fallback; insufficient stock rollback and movement/on-hand reconciliation; Quick Add validation/CSRF/tenant isolation; form preservation after a failed submit.
