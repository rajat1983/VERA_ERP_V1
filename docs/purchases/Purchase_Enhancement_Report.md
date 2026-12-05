# Purchase Module Enhancement Report

**Scope:** `/purchases` add, edit, view, list, cancel.  
**Branch:** `VERA_ERP_V4`  
**Date:** 5 December 2026  
**Status:** Listed P1 calculation, stock, validation, uniqueness, P2 form/pagination, `/purchases/add` eligibility, and `/purchases/view` line-total display items are resolved.

## Findings

| ID | Severity | Issue |
|---|---|---|
| P1-1 | Critical | `update_purchase` set `line_total = qty * price` **before** GST totals, so edited lines omitted GST. Create used `inclusive_line_total=True`. Add and Edit disagreed. |
| P1-2 | Critical | Purchase edit reduced stock for old lines but **did not write reversal movements**, then wrote only replacement `purchase_edit` rows. Ledger and on-hand stock could not be reconciled. |
| P1-6 | Critical | Edit then called `bump_stock(-old_qty)` before adding the new qty. If part of the receipt had already been sold, the reversal failed even when the edited quantity was unchanged or increased. |
| P1-3 | High | Totals on edit were computed **after** inserting lines, so a failure left GST-exclusive `line_total` values. |
| P1-4 | High | `generate_purchase_number` used `MAX(id)+1` without a lock. `_items_from_form` used `int(float(qty))`, silently truncating fractional quantities. NaN/Inf/`int(product_id)` could raise HTTP 500. |
| P1-5 | High | Vendor invoice uniqueness was a SELECT only (race-prone). Test/legacy DBs were missing `vendor_invoice_no`, `subtotal`, and even `purchase_items`. |
| P2-1 | Medium | Failed Add/Edit re-rendered DB values (edit) or an empty line (add), dropping submitted header and lines. |
| P2-2 | Medium | `page = int(request.args.get("page", 1))` 500s on non-numeric pages; invalid/zero/negative pages were not clamped. |
| A-1 | High | New purchases accepted inactive products; `_prepare_purchase_item` only called `require_product`. |
| A-2 | High | Purchase Quick Add Vendor could post `inactive` and then auto-select that vendor. |
| A-3 | High | Service products could receive physical purchase stock movements. |
| A-4 | Medium | Purchase Quick Add Product could set opening stock, duplicating the later purchase quantity. |
| A-5 | Medium | Add Purchase product search always sent `include_inactive=1`. |
| E-1 | Medium | Edit Purchase autocomplete sent `include_inactive=1`, so unrelated inactive products were selectable. Existing inactive lines already render from the purchase document. |
| V-1 | High | Historical `purchase_items.line_total` could be GST-exclusive (`qty × price`). The view showed that stored value, so line totals omitted GST even when header `gst_amount` was correct. |
| V-2 | Medium | View totals showed discount amount only, not discount %. Optional MRP/batch/expiry and Edit-on-cancel were already partly handled. |
| V-3 | Medium | View always calculated a GST-inclusive line total, which could hide a stored amount that matched neither exclusive nor inclusive. |

## Fixes

### Calculations

Create and edit both call `_prepare_lines_and_totals` then `calculate_document_totals(..., inclusive_line_total=True)` **before** writing lines. Every `purchase_items.line_total` includes GST. Header `subtotal`, `discount`, `gst_amount`, and `total_amount` use the same totals. `utils/totals.py` now rounds with Decimal (GST still on the pre-discount line amount).

### Stock movements

On edit, quantities are aggregated by product. Only **net_adjustment = new_total − old_total** is applied to `products.stock_qty`, with `FOR UPDATE` and `stock_qty + net >= 0` so on-hand stock cannot go negative. Full negative `purchase_edit` movements are still written for every old line and positive movements for every new line, so the ledger keeps a complete reversal/replacement history. Create still uses `purchase`. Cancel still uses `adjustment` / `purchase_cancel` and rejects a second cancel. Header, items, product cost/sell/tax updates, net stock, and movements share one transaction.

### Validation

Vendor, invoice number, date, tenant-owned product, quantity (positive, 3 dp), money, GST, MRP, selling price, and 0–100% discount are parsed with Decimal helpers. Medicine shops require batch and expiry on the server. Historical edit may keep the same inactive vendor; new purchases still require an active vendor. New purchases accept **active products only**. Edit may keep an existing inactive product if it was already on the document, but cannot introduce a different inactive product. Service product types cannot be received on a purchase (raw material and finished goods remain allowed). `ValueError` is flashed; unexpected errors do not dump a 500 traceback to the user.

### Add Purchase eligibility and quick-add

- Product status and type are enforced in `models/purchase_model.py` (`_assert_purchase_product`). `update_purchase` loads existing line product IDs **before** prepare so historical inactive SKUs can be retained unchanged.
- Add and Edit Purchase autocomplete (`/product-search`) return **active products only**, including when `include_inactive=1` is posted. Existing inactive SKUs stay on the edit form from stored line `product_id` / `product_name`. `_assert_purchase_product` still allows those IDs on save and rejects unrelated inactive IDs.
- `/api/vendors/add` always stores `active`. The purchase modal has no inactive option. The client selects a vendor only when the returned status is active, and writes both `vendor_id` and the visible search label together.
- `/api/products/quick-add` (purchase modal) forces `status=active` and `stock_qty=0`, and rejects `service`. Opening stock stays a first-class field on the normal Product Add page.
- Failed purchase/quick-add requests roll back; no partial purchase or stock rows are left. Invalid vendor/product quick-add payloads do not insert catalog rows.

### Purchase number and vendor invoice

- Number: `GET_LOCK('vera_purchase_{tenant}')`, then `PUR` + sequence from tenant `purchase_no` (`FOR UPDATE`). Concurrent reuse of a previewed number allocates the next free value. Tenant unique index `uq_purchases_tenant_no` remains.
- Vendor invoice: check under the same lock; `IntegrityError` becomes a controlled error. Composite unique `uq_purchases_tenant_vendor_invoice` on `(tenant_id, vendor_id, vendor_invoice_no)` is created **only if data is clean**. Duplicates are reported and never deleted or merged.
- Schema also adds missing `vendor_invoice_no` / `subtotal` and creates `purchase_items` when absent (idempotent).

### Form preservation and listing

Failed Add/Edit re-render submitted header fields and every posted line, including product lookup labels when the product is in the current tenant. Qty inputs allow three decimal places. List pages use `parse_page`, clamp to `1…total_pages`, and keep `q` on pagination links (`urlencode`).

### Purchase view and historical GST line totals

GST remains on the pre-discount line amount. Header `subtotal`, `discount`, `discount_amount`, `gst_amount`, and `total_amount` are not recalculated on view and are not rewritten by migration.

`present_purchase_view` inspects stored `purchase_items.line_total` first (`classify_purchase_line_total`):

- Matches GST-inclusive: display the stored value.
- Matches GST-exclusive `qty × price`: display the GST-inclusive amount.
- Stored NULL/blank: display a calculated inclusive amount only when quantity, price, and tax rate are all valid; otherwise flag the line for review.
- Matches neither: keep the stored value, set `needs_review`, and do **not** substitute a calculated amount.

The template shows a warning badge and the stored figure on review lines. Header totals are not recalculated.

Idempotent backfill `backfill_exclusive_purchase_line_totals` (from `ensure_schema`):

- Updates `line_total` only for exclusive or calculable-NULL rows, using the same classifier.
- Skips already-inclusive rows and inconsistent rows (not overwritten).
- Does not touch purchase header columns.
- Logs counts plus auditable refs `tenant_id:purchase_id:item_id` for updated and skipped-other rows (no vendor names or amounts). Safe to re-run.

View presentation: purchase number, date (`dd-mm-yyyy`), status, vendor, vendor invoice, item count, subtotal, discount % and amount, GST, grand total. Lines show product, qty, purchase price, GST %, MRP, selling price, batch, expiry, GST-inclusive line total. Missing optional values show —. Edit is shown only when `can('edit', 'purchase')` and the purchase is not cancelled. Print hides actions (`no-print`) and avoids breaking cards.

### Edit Purchase product autocomplete

`/product-search` always uses `product_search(..., active_only=True)`. Purchase lookup JS no longer appends `include_inactive=1` and also drops inactive rows client-side. Existing purchase lines keep their name and hidden product ID from the server-rendered row. Catalog `product_search(active_only=False)` is unchanged for non-autocomplete use.

## Files changed

- `models/purchase_model.py`
- `controllers/purchase_controller.py`
- `templates/purchases/view.html`
- `tests/test_totals.py`
- `models/purchase_cancel.py` (unchanged behaviour; still the cancel path)
- `utils/totals.py`
- `utils/schema.py`
- `templates/purchases/add.html`
- `templates/purchases/edit.html`
- `templates/purchases/_line.html`
- `templates/purchases/list.html`
- `templates/purchases/_quick_modals.html`
- `static/js/purchase-lookup.js`
- `controllers/vendor_controller.py`
- `controllers/product_controller.py`
- `models/vendor_model.py`
- `tests/test_purchases.py`
- `tests/test_purchase_quick_add.py`
- `tests/test_vendors.py`
- `docs/purchases/Purchase_Enhancement_Report.md`

CSRF, permissions, tenant session context, GST calculations, net stock on edit, and POS/service sale workflows were not redesigned.

## Tests executed

```text
DB_HOST=127.0.0.1 DB_PORT=61064 DB_USER=db DB_PASSWORD=db DB_NAME=db
./venv/bin/python -m pytest tests/test_purchases.py tests/test_purchase_quick_add.py tests/test_totals.py tests/test_products_catalogue.py::test_inactive_excluded_from_sales_pos_not_purchase -q --tb=short
```

**Result: 26 passed in 8.44s.**

Autocomplete coverage: Edit/Add `/product-search` returns only active products even with `include_inactive=1`; unrelated inactive SKUs are omitted; an existing inactive line keeps its name and saves unchanged; a crafted inactive product ID is rejected; tenant B cannot see tenant A products.

Earlier eligibility/GST suites (`test_purchases.py` plus product/vendor files) last recorded **79 passed in 17.39s**.

`tests/test_phase1_security.py` and `tests/test_tenant_isolation.py` were not used as a pass/fail gate here: several cases still fail on `from app import app` because `requests` is missing in this venv (`ModuleNotFoundError`). That is unrelated to purchase eligibility.

## Unresolved

- If historical `(tenant_id, vendor_id, vendor_invoice_no)` duplicates exist, the composite invoice index stays `blocked_by_duplicates` until they are resolved manually. Runtime lock + SELECT still rejects new duplicates.
- This DDEV database previously lacked `purchase_items` and `vendor_invoice_no`; ensure_schema now creates/adds them. Existing rows are not rewritten except copying `invoice_no` → `vendor_invoice_no` when that legacy column exists and the new column is empty.
- Sales invoice GST remains pre-discount (unchanged business rule).
