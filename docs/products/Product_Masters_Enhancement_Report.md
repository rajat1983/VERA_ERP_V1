# Product Masters Enhancement Report

**Scope:** `/products/masters` (units, categories, product types, brands) plus the `product_categories` uniqueness migration.  
**Branch:** `VERA_ERP_V4`  
**Date:** 5 December 2026  
**Status:** P1 category tenant uniqueness and listed P2 validation/system-type protections are resolved.

## Findings

| ID | Severity | Issue |
|---|---|---|
| P1-1 | Critical | `product_categories.name` was created as a **global** `UNIQUE` key. Two shops could not share a category name such as Grocery. |
| P1-2 | High | Schema ensure **dropped** the single-column unique index **before** creating `uq_product_categories_tenant_name`, leaving a window with no uniqueness, and did not refuse the new index when duplicate `(tenant_id, name)` groups existed. |
| P1-3 | High | Category seed `INSERT IGNORE INTO product_categories (name) SELECT DISTINCT category FROM products` ignored `tenant_id`, so names could not be copied per shop after the global unique was removed. |
| P2-1 | Medium | Length (80), blank, and IntegrityError handling were inconsistent across units, categories, types, and brands. Duplicate units/types were sometimes returned instead of rejected on explicit add. |
| P2-2 | Medium | Seeded product types `finished_goods`, `raw_material`, and `service` could be deleted when unused, which breaks product and POS eligibility rules. |

## Fixes

### P1 — Category uniqueness (`utils/schema.py`)

- New `product_categories` tables are created with `tenant_id` and `UNIQUE KEY uq_product_categories_tenant_name (tenant_id, name)`.
- `ensure_product_category_uniques()`:
  1. Detects duplicate `(tenant_id, name)` groups.
  2. Logs them and **does not delete, merge, or rewrite** those rows.
  3. Creates the composite unique index only when the data is clean (`_ensure_unique_if_clean`).
  4. Drops the legacy single-column unique on `name` **only after** the composite index is present.
- Category seed from products uses `(tenant_id, name)` and runs after the tenant-scoped unique index is in place (so the same category can exist on two shops).
- The migration is idempotent: re-running `ensure_schema()` is a no-op when the composite index already exists.

### P2 — Validation (`models/product_model.py`)

Shared `_clean_master_name()` trims, rejects blanks, and enforces 80 characters for units, categories, types, and brands. Duplicate names are rejected case-insensitively within the tenant. `IntegrityError` from the unique index is converted to `ValueError` so masters POST and quick-add return a flash/JSON error instead of HTTP 500. Failed updates roll back, so the previous name and related product fields stay unchanged.

`ensure_unit` / `ensure_category` / `ensure_brand` remain get-or-create for product add/edit. Explicit `add_*` used by Product Masters rejects duplicates.

### P2 — System product types

`finished_goods`, `raw_material`, and `service` cannot be deleted, even with zero products. Display names may be edited; **codes are not changed**. The masters table disables delete for those codes (layout unchanged).

## Tenant isolation

- List/search/get/add/update/delete for all four masters filter by `tid()`.
- Category/unit/brand rename updates `products` only for the current tenant.
- Cross-tenant ids raise “not found” and do not mutate the other shop.

## Files changed

- `utils/schema.py`
- `models/product_model.py`
- `controllers/product_controller.py` (masters add uses model uniqueness only)
- `templates/products/masters.html` (disable delete on system type codes)
- `tests/test_product_masters.py`
- `docs/products/Product_Masters_Enhancement_Report.md` (this file)

Product Add/Edit business rules were not changed. No new dependencies.

## Tests executed

```text
DB_HOST=127.0.0.1 DB_PORT=61064 DB_USER=db DB_PASSWORD=db DB_NAME=db
./venv/bin/python -m pytest tests/test_product_masters.py -q --tb=short
```

**Result: 9 passed in 2.98s.**

Coverage:

- Same category name in two tenants; duplicate (including case variants) in one tenant rejected.
- Tenant-scoped unique index present; leftover global `UNIQUE(name)` absent.
- Category rename updates only that tenant’s products; delete blocked when used; cross-tenant update/delete rejected.
- Unit and brand rename stay tenant-scoped; cross-tenant ids rejected.
- System type codes cannot be deleted; display-name update keeps `finished_goods`.
- Empty and 81-character names rejected; failed duplicate rename leaves the original row.
- Concurrent duplicate category create: one insert, one `ValueError`, one remaining row.

Related suites:

```text
./venv/bin/python -m pytest tests/test_product_masters.py tests/test_pos.py tests/test_totals.py tests/test_purchase_quick_add.py -q --tb=line
```

**Result: 23 passed in 7.11s.**

## Unresolved

- If an existing database already has duplicate `(tenant_id, name)` category rows, the composite unique index is **not** created until those rows are resolved **manually**. Schema ensure logs the groups; it does not merge them.
- Case-insensitive uniqueness relies on application `LOWER()` checks plus the database unique index (collation-dependent for `Foo` vs `foo` races). Explicit add still rejects case variants via SQL `LOWER(name)`.
- Product Add/Edit still stores category/unit/brand as denormalized names on `products` (existing design).
