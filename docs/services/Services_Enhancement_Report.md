# Services Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 6 Dec 2026  
**Scope:** `/services`, `/services/add`, `/services/{ID}/edit`, `/services/{ID}/delete`, `/services/categories`, `/services/categories/quick-add`.

## Findings

1. `service_categories.name` was globally unique, so two shops could not share a category name. Seeding copied category names without `tenant_id`.
2. Services had no tenant-scoped unique name constraint. Duplicate checks were application-only (`LOWER(name)`), so concurrent inserts could race.
3. Default price used `float()` and treated invalid or blank values as `0`.
4. `add_service` committed the service, then created the category in a second transaction. Audit was written after commit, so audit failure left the row in place.
5. Listing used `int(page)` without clamping and built pagination query strings without `url_for`.
6. POS already excluded inactive services from the catalog and refused them at checkout. Line names are snapshotted on `pos_sale_items`.

## Fixes

- `services` and `service_categories` now migrate `tenant_id` (existing `apply_tenant_id_mapping`) and add `uq_services_tenant_name` / `uq_service_categories_tenant_name`. Global `UNIQUE(name)` on categories is dropped only after the tenant unique index exists.
- Duplicate `(tenant_id, LOWER(name))` groups are logged and left untouched. Schema ensure is idempotent.
- Prices use `Decimal`, reject NaN/Infinity/negatives/excess size/more than two decimal places, and require an explicit value (blank is not stored as zero). Zero is allowed.
- Name max 160, category max 80, units remain `page` / `piece` / `set`.
- Service create/update/delete and category quick-add insert audit on the same cursor before `commit`. Failures roll back.
- Duplicate names raise a controlled `ValueError` from `IntegrityError`.
- Listing uses `parse_page`, clamps to the last page, compact `page_window`, and `url_for` so search terms stay encoded.
- POS catalog and checkout logic were not changed. Inactive services still cannot be sold; historical POS lines keep the snapshotted name and price.

## Migration

`ensure_schema()` → `ensure_service_uniques()`:

| Object | Change |
| --- | --- |
| `services` | `tenant_id` (existing mapping), `uq_services_tenant_name (tenant_id, name)` |
| `service_categories` | `tenant_id`, `uq_service_categories_tenant_name (tenant_id, name)`, drop leftover global `UNIQUE(name)` |
| Seed | `INSERT IGNORE` per tenant from `services.category` after the global unique is gone |

On MariaDB `*_ci` collations the unique index is case-insensitive. Application checks still use `LOWER(name)`. Duplicate groups that block an index are reported in logs; rows are not deleted or merged.

## Files changed

| File | Change |
| --- | --- |
| `utils/schema.py` | Tenant unique indexes, duplicate reporting, tenant-scoped category seed |
| `models/service_model.py` | Decimal validation, transactional CRUD/quick-add, IntegrityError handling |
| `controllers/service_controller.py` | Authoritative validation, pagination clamp, in-transaction audit |
| `templates/services/list.html` | Compact pagination via `url_for` |
| `static/js/service-form.js` | Category length check; AJAX quick-add unchanged |
| `tests/test_services.py` | Focused regression tests |
| `docs/services/Services_Enhancement_Report.md` | This file |

## Test commands and results (executed)

DDEV MariaDB inside `ddev-vera-erp-web` (`DB_HOST=db`, `DB_PORT=3306`, database `db`).

```bash
docker exec -w /var/www/html \
  -e DB_HOST=db -e DB_PORT=3306 -e DB_NAME=db -e DB_USER=db -e DB_PASSWORD=db \
  -e SECRET_KEY=ddev-local-only-not-for-production \
  -e SETTINGS_ENCRYPTION_KEY=vera-test-settings-encryption-key \
  -e VERA_AUTH=1 \
  ddev-vera-erp-web \
  /var/www/html/.venv/bin/python3 -m pytest \
  tests/test_services.py tests/test_pos.py \
  tests/test_tenant_isolation.py::test_product_isolation \
  tests/test_tenant_isolation.py::test_platform_vs_shop_routes \
  -q --tb=short
```

**Result:** `28 passed in 7.48s`

## Remaining limitations

- If duplicate names already exist for one tenant, the unique index is skipped until they are resolved manually.
- POS receipt unit for a deleted service may be blank (LEFT JOIN); the snapshotted line name and price remain.
- Product, purchase, sales, and POS accounting logic were not changed.
