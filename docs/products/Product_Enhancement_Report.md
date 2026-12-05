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
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db ./venv/bin/python -m pytest tests/test_products_catalogue.py -q
..........                                                               [100%]
10 passed in 1.05s
```

## Remaining limitations

- Historical duplicate SKUs/barcodes inside a tenant still block the unique index until they are resolved manually.
- Purchase lookup still includes inactive products so restocking existing inactive items is possible; sales and POS do not.
- Inventory valuation uses current `cost_price`, not historical purchase lots (purchase workflow unchanged).
- Product list still renders every page number when the catalogue is large.
