# Purchase Module Enhancement Report

**Scope:** `/purchases` add, edit, view, list, cancel.  
**Branch:** `VERA_ERP_V4`  
**Date:** 5 December 2026  
**Status:** Listed P1 calculation, stock, validation, uniqueness, and P2 form/pagination items are resolved.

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

## Fixes

### Calculations

Create and edit both call `_prepare_lines_and_totals` then `calculate_document_totals(..., inclusive_line_total=True)` **before** writing lines. Every `purchase_items.line_total` includes GST. Header `subtotal`, `discount`, `gst_amount`, and `total_amount` use the same totals. `utils/totals.py` now rounds with Decimal (GST still on the pre-discount line amount).

### Stock movements

On edit, quantities are aggregated by product. Only **net_adjustment = new_total − old_total** is applied to `products.stock_qty`, with `FOR UPDATE` and `stock_qty + net >= 0` so on-hand stock cannot go negative. Full negative `purchase_edit` movements are still written for every old line and positive movements for every new line, so the ledger keeps a complete reversal/replacement history. Create still uses `purchase`. Cancel still uses `adjustment` / `purchase_cancel` and rejects a second cancel. Header, items, product cost/sell/tax updates, net stock, and movements share one transaction.

### Validation

Vendor, invoice number, date, tenant-owned product, quantity (positive, 3 dp), money, GST, MRP, selling price, and 0–100% discount are parsed with Decimal helpers. Medicine shops require batch and expiry on the server. Historical edit may keep the same inactive vendor; new purchases still require an active vendor. `ValueError` is flashed; unexpected errors do not dump a 500 traceback to the user.

### Purchase number and vendor invoice

- Number: `GET_LOCK('vera_purchase_{tenant}')`, then `PUR` + sequence from tenant `purchase_no` (`FOR UPDATE`). Concurrent reuse of a previewed number allocates the next free value. Tenant unique index `uq_purchases_tenant_no` remains.
- Vendor invoice: check under the same lock; `IntegrityError` becomes a controlled error. Composite unique `uq_purchases_tenant_vendor_invoice` on `(tenant_id, vendor_id, vendor_invoice_no)` is created **only if data is clean**. Duplicates are reported and never deleted or merged.
- Schema also adds missing `vendor_invoice_no` / `subtotal` and creates `purchase_items` when absent (idempotent).

### Form preservation and listing

Failed Add/Edit re-render submitted header fields and every posted line, including product lookup labels when the product is in the current tenant. Qty inputs allow three decimal places. List pages use `parse_page`, clamp to `1…total_pages`, and keep `q` on pagination links (`urlencode`).

## Files changed

- `models/purchase_model.py`
- `controllers/purchase_controller.py`
- `models/purchase_cancel.py` (unchanged behaviour; still the cancel path)
- `utils/totals.py`
- `utils/schema.py`
- `templates/purchases/add.html`
- `templates/purchases/edit.html`
- `templates/purchases/_line.html`
- `templates/purchases/list.html`
- `tests/test_purchases.py` (new)
- `docs/purchases/Purchase_Enhancement_Report.md`

Quick-add vendor/product, CSRF, permissions, and tenant session context were not redesigned.

## Tests executed

```text
DB_HOST=127.0.0.1 DB_PORT=61064 DB_USER=db DB_PASSWORD=db DB_NAME=db
./venv/bin/python -m pytest tests/test_purchases.py -q --tb=short
```

**Result: 10 passed in 4.09s.**

```text
./venv/bin/python -m pytest tests/test_purchases.py tests/test_totals.py tests/test_purchase_quick_add.py -q --tb=line
```

**Result: 18 passed in 4.35s.**

Coverage includes GST-inclusive create/edit, net stock adjustment after partial consumption (same qty / +2 / −1 / rejected −3), duplicate lines for one SKU, stock and movement reconciliation, cancel idempotency, rollback on movement failure, fractional qty, NaN/Inf/negative/discount, tenant isolation, inactive vendor on historical edit, duplicate invoice, purchase-number allocation, medicine batch/expiry, form qty preservation, and page parsing.

## Unresolved

- If historical `(tenant_id, vendor_id, vendor_invoice_no)` duplicates exist, the composite invoice index stays `blocked_by_duplicates` until they are resolved manually. Runtime lock + SELECT still rejects new duplicates.
- This DDEV database previously lacked `purchase_items` and `vendor_invoice_no`; ensure_schema now creates/adds them. Existing rows are not rewritten except copying `invoice_no` → `vendor_invoice_no` when that legacy column exists and the new column is empty.
- Sales invoice GST remains pre-discount (unchanged business rule).
