# Product Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 5 Dec 2026  
**Scope:** `/products` list, add, edit, view, masters, CSV import, product search, catalogue KPIs.

## Issues identified

1. Catalogue KPIs used the current page only; low stock used a hardcoded `20`; inventory value was “Coming Soon”.
2. `get_product_count()` did not JOIN vendors, so vendor search pagination was wrong.
3. Monetary and quantity fields accepted negatives, non-finite values, and import truncated stock to integers.
4. SKU/barcode uniqueness was incomplete (no edit exclude, no in-file barcode set, SKU unique index not gated on duplicate data).
5. Product images used timestamp-only names; failed saves and replacements left orphan files.
6. Pagination `int(page)` could raise; footer assumed 10 rows.
7. `/product-search` returned inactive products (sales/POS must not offer them).
8. Product writes were not consistently gated with `_require_product_write` (CSRF already applied globally when auth is on).

## Changes implemented

- Tenant-wide KPIs: total, active, low stock (Minimum Stock, else Reorder Level), inventory value `SUM(stock_qty × cost_price)`.
- Shared list WHERE for `get_all_products` and `get_product_count` (name, SKU, vendor).
- `utils/product_validate.py`: finite non-negative money, 3-decimal quantities, page/limit clamps.
- Tenant SKU/barcode uniqueness on add, edit, quick-create, and CSV import; unique indexes only via `_ensure_unique_if_clean`. Empty barcodes stored as NULL before the barcode unique index.
- Image names include a UUID fragment; cleanup on failed add/edit and after successful replace/delete.
- Add/edit pricing unchanged: purchase prices still come from purchases; add form still opening stock only.
- `product_search(active_only=True)` by default; purchases pass `include_inactive=1`. POS catalog and `get_products()` remain active-only.
- `_require_product_write` on add, edit, delete, bulk import, quick-add, and master JSON writes.

## Files changed

| File | Change |
| --- | --- |
| `models/product_model.py` | KPIs, matched count, validation, uniqueness, active search |
| `controllers/product_controller.py` | Pagination, KPIs, RBAC, image lifecycle, search flag |
| `utils/product_validate.py` | New validators |
| `utils/product_import.py` | Money/qty/barcode checks |
| `utils/uploads.py` | UUID filenames, `delete_product_image` |
| `utils/schema.py` | Safe unique SKU/barcode; blank barcode → NULL |
| `templates/products/list.html` | Catalogue KPIs, `url_for`, per-page footer |
| `templates/products/add.html` | Fractional opening stock (`step="any"`) |
| `static/js/purchase-lookup.js` | `include_inactive=1` |
| `tests/test_products_catalogue.py` | Regression coverage |
| `docs/products/Product_Enhancement_Report.md` | This file |

## Database / schema

- `uq_products_tenant_sku` and `uq_products_tenant_barcode` are created only when no duplicate groups exist for that tenant+column pair.
- Blank barcodes are normalised to `NULL` (multiple NULLs remain allowed).
- Existing duplicate SKUs/barcodes are **not** auto-merged; the unique index is skipped until data is cleaned.

## Security

- Session `tid()` only; vendor JOIN is tenant-scoped.
- CSRF: existing `before_request` `validate_csrf()` on POST when auth is enabled.
- Staff cannot create/edit/delete products (`can()` + `enforce_request` + explicit `_require_product_write`).

## Test results

```
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db ./venv/bin/python -m pytest \
  tests/test_products_catalogue.py tests/test_product_schema_uniques.py \
  tests/test_purchase_quick_add.py tests/test_product_masters.py -q
33 passed in 4.84s
```

Full `tests/` with `--ignore=tests/test_isolation.py` (module-level `from app import app` needs `requests`, missing from the venv): **71 passed, 14 failed**. Failures: Flask app tests (`ModuleNotFoundError: requests`) and `test_schema_versions` tenant default. Product catalogue, schema unique, masters, and purchase quick-add tests pass.

## Follow-up (final review)

- `_duplicate_groups` ignores NULL unique-key columns so multiple empty barcodes no longer block `uq_products_tenant_barcode`.
- Compact pagination window (ellipsis) keeps `q` and `limit`.
- DECIMAL(12,2) / DECIMAL(12,3) / INT upper bounds on product numbers.
- Extra tests: schema unique NULL vs duplicate barcodes, CSV barcode isolation, controller image lifecycle.

## Add Product (`/products/add`)

- Opening qty &gt; 0 writes `stock_movements` (`opening` / `product`) in the same transaction as the product insert; qty 0 writes no movement; failure rolls back both.
- Server-side required fields: name, SKU, status, category, unit, product type (resolved via tenant masters).
- Failed create re-renders posted values, lookup labels, and the same SKU; uploaded images are deleted.
- Intro copy: master data here; purchase price and GST on Add Purchase.
- `product.js` is add-page only: image preview, required lookup checks, submit lock. Vendor/price helpers removed (unused on this page). Create / Create & create another are native submit buttons.

## Product Edit (`/products/edit/<id>`)

- Required name, category, unit, product type and status; lookups must already exist for the tenant (no silent `pcs` / `finished_goods` fallback, no post-commit master insert).
- Failed update re-renders submitted values and lookup labels; stock and prices stay the stored values; new image is deleted; existing image is kept until a successful replace.
- `product-edit.js` handles preview, lookup errors and submit lock. `calculateMargin` removed from this page.
- Update SQL does not write stock, cost, selling price, MRP or tax. Tenant `WHERE` plus `FOR UPDATE`. Back link uses `url_for`.

## Product Details (`/products/view/<id>`)

- `_safe_return_path()` percent-decodes until the string is stable (max 32 passes) and rejects the URL if decoding has not settled. Residual `%2e` / `%2f` / `%5c` and leftover `%HH` octets in the path are rejected so a browser cannot apply a further decode. Allowed destinations remain `/products`, `/stock`, `/stock/...`, and `/stock-movements`, with safe query strings. Protocol-relative URLs, backslashes, control characters, schemes, external hosts, and `.` / `..` segments (including nested encodings) fall back to `/products`. Back button labels stay “Back to products / stock / movements”.
- Stock badge uses the catalogue KPI rule: `low_stock_threshold` when greater than zero, otherwise `reorder_level`. States: Out of Stock (`qty <= 0`), Low Stock (`qty <= threshold`), In Stock. Quantities and movements are not changed.
- Type is shown via `type_display_name()` (lookup name, not the internal code). HSN and GST/tax rate are shown. Empty unit is `—` (no silent `pcs`). Money/qty/tax use Decimal-safe formatters; missing values are `—`.
- Edit uses `url_for('product.edit_product', id=...)` and remains gated by `can('edit', 'product')`. History stays “Coming Soon” (no fabricated tenant history).
- Add/edit lookup errors stay `hidden` until a failed submit (Bootstrap `d-block` is applied only then).

## Test results (this change)

```
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db ./venv/bin/python -m pytest \
  tests/test_products_catalogue.py tests/test_product_schema_uniques.py \
  tests/test_purchase_quick_add.py tests/test_product_masters.py -q
36 passed in 3.01s
```

Includes: valid/invalid `next` paths (external URL, `//host`, `\`, encoded `\`, control characters, `.` / `..` traversal, encoding depth 5 and 8, nested `%2e` / `%2f`, mixed-case encodings, and combined traversal); allowed `/products`, `/stock/low`, and `/stock-movements`; tenant 404 for another shop’s product; stock status at 0 / below / at / above threshold (and threshold 0 → reorder); type label, missing HSN/unit, tax `5.00`; Edit flag true/false.
