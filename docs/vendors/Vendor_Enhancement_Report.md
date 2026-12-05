# Vendor Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 5 Dec 2026  
**Scope:** `/vendors`, add, edit, view, delete, `/api/vendors/search`, `/api/vendors/add`, purchase autocomplete integration.

## Findings

1. Edit form email used `request.form.get('email','')`, so stored email was blank on GET. PIN, city and state were not preserved after a failed POST.
2. Add validated phone/email/PIN/GST length; edit only checked name and duplicates. Quick-add GST was length-only. Status accepted any string.
3. `static/js/vendor.js` `searchVendor()` interpolated vendor name/code into `innerHTML`. List AJAX built table HTML from vendor fields (escaped in some cells, still `innerHTML`).
4. List pagination used `int(page)` (can raise), did not clamp, and dropped `q` from page links. `/vendor-search` loaded every match. Purchase `/api/vendors/search` was capped at 15 but included inactive vendors.
5. Vendor codes used `MAX(id)` without retry; email/phone/GST uniqueness was check-then-insert only. `UPDATE` referenced `updated_at`, which is not on the live `vendors` table.
6. Write routes relied on global `enforce_request` without explicit `can()` on the vendor API. Delete checked links then deleted in a separate connection.

## Changes

- Shared `utils/vendor_validate.py`: required name, 10-digit phone, email format, GSTIN pattern, 6-digit PIN, status `active`/`inactive` only.
- Add, edit and `/api/vendors/add` use the same validator, tenant-scoped duplicate checks, and IntegrityError mapping. Empty email/GST stored as `NULL`.
- Edit GET/POST values flow through `form`; email uses `request.form.get('email', vendor.email or '')`. Failed validation re-renders submitted fields; the stored row is not overwritten.
- Vendor codes generated at insert with retry on duplicate `vendor_code`. Unique indexes (if data is clean): `uq_vendors_tenant_phone`, `uq_vendors_tenant_email`, `uq_vendors_tenant_gst`.
- Delete selects `FOR UPDATE` and re-checks purchases/products in the same transaction.
- List: `parse_page`, clamp to `total_pages`, preserve `q`, compact page window. AJAX list search debounces to `/vendors?q=`. `/vendor-search` limited to 50. Purchase search is active-only, max 15. Historical purchase edit still shows the saved vendor on the form.
- `_require_vendor_write` on add POST, edit POST, delete, and quick-add. `can('delete', 'vendor')` on the list. Staff can view; they cannot write.
- `vendor.js` uses `textContent` / DOM nodes; no `innerHTML` interpolation of vendor data. Purchase `purchase-lookup.js` unchanged (already `escapeHtml`).

## Files modified

| File | Change |
| --- | --- |
| `utils/vendor_validate.py` | New shared validators |
| `controllers/vendor_controller.py` | Validation, form values, pagination, RBAC |
| `models/vendor_model.py` | Codes, uniqueness, active search, transactional delete |
| `utils/schema.py` | NULL empty unique columns; tenant unique indexes if clean |
| `templates/vendor/add.html` | Form dict, status `active`/`inactive` |
| `templates/vendor/edit.html` | Email and all fields from `form` |
| `templates/vendor/list.html` | Search `q`, pagination links, delete permission |
| `static/js/vendor.js` | Safe DOM; debounced search navigation |
| `tests/test_vendors.py` | Dedicated vendor regression tests |
| `tests/test_purchase_quick_add.py` | Admin role on vendor quick-add |
| `docs/vendors/Vendor_Enhancement_Report.md` | This file |

Purchase templates and `static/js/purchase-lookup.js` were not changed.

## Test results (executed)

Targeted:

```
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db ./venv/bin/python -m pytest \
  tests/test_vendors.py tests/test_purchase_quick_add.py -q
12 passed in 2.02s
```

Relevant suite (vendors, purchase quick-add, product catalogue/uniques/masters, totals):

```
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db ./venv/bin/python -m pytest \
  tests/test_vendors.py tests/test_purchase_quick_add.py \
  tests/test_products_catalogue.py tests/test_product_schema_uniques.py \
  tests/test_product_masters.py tests/test_totals.py -q
50 passed in 5.80s
```

`tests/test_phase1_security.py` was also run in a broader pass: **8 failed**, all `ModuleNotFoundError: requests` from `genai/services/ai_service.py` (pre-existing venv gap; not vendor regressions).

Coverage in `tests/test_vendors.py`: CRUD, validation, duplicates, form preservation, pagination clamp + search `q`, XSS-safe JS (no `innerHTML`), permissions, inactive purchase search, deletion with purchase dependency, concurrent phone uniqueness, tenant 404.
