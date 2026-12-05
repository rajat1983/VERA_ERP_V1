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
- Vendor codes generated at insert with retry on duplicate `vendor_code`. Unique indexes are created only when data is clean: `uq_vendors_tenant_phone`, `uq_vendors_tenant_email`, `uq_vendors_tenant_gst`. Duplicate groups are logged with tenant, field, value and count; records are never auto-merged. If an index is missing, vendor writes take a tenant `GET_LOCK` and re-check duplicates in that session so uniqueness does not depend on a racy check-then-insert.
- `create_purchase()` / `update_purchase()` call `assert_purchase_vendor()`: new purchases and vendor changes require an active vendor; editing may keep the same inactive vendor. Phone input allows ` +()-.'` separators only; letters are rejected.
- Delete selects `FOR UPDATE` and re-checks purchases/products in the same transaction.
- List: `parse_page`, clamp to `total_pages`, preserve `q`, compact page window. AJAX list search debounces to `/vendors?q=`. `/vendor-search` limited to 50. Purchase search is active-only, max 15. Historical purchase edit still shows the saved vendor on the form.
- `_require_vendor_write` on add POST, edit POST, delete, and quick-add. `can('delete', 'vendor')` on the list. Staff can view; they cannot write.
- `vendor.js` uses `textContent` / DOM nodes; no `innerHTML` interpolation of vendor data. Purchase `purchase-lookup.js` unchanged (already `escapeHtml`).

## Files modified

| File | Change |
| --- | --- |
| `utils/vendor_validate.py` | New shared validators |
| `controllers/vendor_controller.py` | Validation, form values, pagination, RBAC |
| `models/vendor_model.py` | Codes, uniqueness, GET_LOCK when indexes missing, transactional delete |
| `models/purchase_model.py` | Active-vendor rule on create/update |
| `utils/ownership.py` | `assert_purchase_vendor()` |
| `utils/schema.py` | Vendor unique diagnostics; skip index if duplicates |
| `templates/vendor/add.html` | Auto code message; tel phone without maxlength |
| `templates/vendor/edit.html` | Tel phone without maxlength; `type="email"` |
| `templates/vendor/view.html` | Grouped details, badges, balanced markup, honest audit timestamps |
| `templates/vendor/list.html` | Search `q`, pagination links, delete permission |
| `static/js/vendor.js` | Safe DOM; debounced search navigation |
| `tests/test_vendors.py` | Dedicated vendor regression tests |
| `tests/test_purchase_quick_add.py` | Admin role on vendor quick-add |
| `docs/vendors/Vendor_Enhancement_Report.md` | This file |

Purchase templates and `static/js/purchase-lookup.js` were not changed.

## P1 follow-up (inactive vendors, uniqueness, phone)

- Purchases: `assert_purchase_vendor()` in `utils/ownership.py` is used by `create_purchase()` and `update_purchase()`. New bills and vendor changes require `status=active`. The existing inactive vendor on a historical bill may be kept only when `vendor_id` is unchanged.
- Uniqueness: `ensure_vendor_contact_uniques()` reports `present`, `blocked_by_duplicates`, or `missing`. Duplicate diagnostics include `tenant_id`, field, value and count. Nothing is deleted or merged automatically.
- When a contact unique index is absent, `add_vendor` / `update_vendor` take `GET_LOCK('vera_vendor_uq_<tenant_id>')` and re-check duplicates on that connection before write.
- Phone: digits plus ` +()-.` only.

### Unique-index remediation

1. Inspect `ensure_vendor_contact_uniques()` / application logs for `Skipping unique index ... tenant_id=... field=... value=... count=...`.
2. For that tenant, locate the vendor rows sharing the phone, email or GSTIN. Decide which record to keep; update or clear the others (do not bulk-delete).
3. Re-run schema ensure. When each duplicate group is gone, `uq_vendors_tenant_phone`, `uq_vendors_tenant_email` and `uq_vendors_tenant_gst` are created.
4. Confirm `vendor_contact_unique_status()` shows `index_present=True` and `status=present` for all three. Until then, uniqueness is serialized by `GET_LOCK`, not by a database unique constraint.

## Add vendor page (`/vendors/add`)

- Phone field is `type="tel"` with `inputmode="tel"` and no `maxlength="10"`, so formatted numbers are not truncated in the browser. Server-side `normalize_phone()` / `validate_vendor_payload()` remain the source of truth.
- GET no longer calls `generate_vendor_code()`. The page shows “Vendor code will be generated automatically on save.” The stored code is still created in `add_vendor()` with collision retry.
- List template was not changed.

## Edit vendor page (`/vendors/edit/<id>`)

- Phone is `type="tel"` with `inputmode="tel"` and `autocomplete="tel"`. `maxlength="10"` is removed so formatted numbers are not truncated. Server `normalize_phone()` / `validate_vendor_payload()` remain authoritative.
- Email is `type="email"` with existing `form.email` binding and `maxlength="100"`.
- Vendor code stays read-only. Add and list pages were not changed in this pass.

## View vendor page (`/vendors/view/<id>`)

- Extra closing `</div>` removed. Layout matches product details: identity, contact, address, GSTIN, status badges, Back to List, Edit when `can('edit', 'vendor')`.
- Optional blanks render as `-`. Tenant-scoped `get_vendor_by_id`; other shops get 404.
- `created_at` / `updated_at` added as nullable columns (no backfill of “now” onto existing rows). New vendors set `created_at` on insert; updates set `updated_at`. Missing values display `-`, never a fabricated time.

## Test results (executed)

Targeted (add/edit/view + vendor module):

```
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db ./venv/bin/python -m pytest \
  tests/test_vendors.py tests/test_purchase_quick_add.py \
  tests/test_product_schema_uniques.py -q
22 passed in 5.97s
```

Coverage for `/vendors/add`: GET does not pre-generate a code; template has no phone `maxlength="10"`; formatted phone saves 10 digits and a `VEN…` code; invalid name/phone/email/GSTIN/PIN/status re-render posted values; duplicate phone/email/GSTIN re-render the form; staff POST is 403.

Coverage for `/vendors/edit/<id>`: GET keeps stored email; formatted phone updates without truncation; persisted name/email/address/status/PIN; duplicate phone/email/GSTIN rejected with submitted values preserved; invalid POST preserves all editable fields and does not overwrite; other-tenant 404; staff POST 403; vendor code unchanged. Template has `type="tel"`, no phone `maxlength="10"`, `type="email"`, and CSRF input.

Coverage for `/vendors/view/<id>`: same-tenant details; other-tenant and missing ID 404; empty optional fields; active/inactive; `created_display` after insert and `updated_display` after update; Edit flag true/false. Template `div` tags are balanced.
