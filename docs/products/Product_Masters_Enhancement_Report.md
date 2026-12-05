# Product Masters Enhancement Report

**Scope:** `/products/masters` (units, categories, product types, brands) and the `product_categories` uniqueness migration.  
**Branch:** `VERA_ERP_V4`  
**Date:** 5 December 2026  
**Status:** P1 tenant uniqueness, backfill, validation, and system-type protections are resolved for this module.

## Live schema inspection

Inspected DDEV MariaDB `db` (`SHOW CREATE TABLE product_categories`) on 5 December 2026 after ensure:

```text
UNIQUE KEY uq_product_categories_tenant_name (tenant_id, name)
KEY idx_product_categories_tenant (tenant_id)
```

- No leftover single-column `UNIQUE(name)`.
- `tenant_id` is `INT NOT NULL` (this installation still shows `DEFAULT 0` from the original ALTER; new tables are created `NOT NULL` without that default).
- Zero rows with `tenant_id` NULL/0.
- No product category names missing a matching `product_categories` row for the same tenant.

Fresh installs create the table with `uq_product_categories_tenant_name` already present.

## Findings

| ID | Severity | Issue |
|---|---|---|
| P1-1 | Critical | `product_categories.name` was created as a **global** `UNIQUE` key, so two shops could not share a name such as Grocery. |
| P1-2 | High | Schema ensure dropped the single-column unique **before** creating the composite index, and did not refuse the new index when duplicate `(tenant_id, name)` groups existed. |
| P1-3 | High | Category backfill `INSERT IGNORE (name) SELECT DISTINCT category FROM products` ignored `tenant_id`. A second shop using the same product category never received its own master row. Seeding while `UNIQUE(name)` still existed also blocked that insert. |
| P2-1 | Medium | Blank, 80-character, and IntegrityError handling were inconsistent across units, categories, types, and brands. |
| P2-2 | Medium | Seeded types `finished_goods`, `raw_material`, and `service` could be deleted when unused. |

## Fixes

### P1 — Category uniqueness and backfill (`utils/schema.py`)

`ensure_product_category_uniques()` (idempotent):

1. Detect duplicate `(tenant_id, name)` groups, including row **ids**, and log them. Rows are **not** deleted, merged, or rewritten.
2. Create `uq_product_categories_tenant_name` only when those groups are empty (`_ensure_unique_if_clean`).
3. Drop leftover single-column unique indexes on `name` **only after** the composite index is present.
4. Backfill with `INSERT IGNORE INTO product_categories (tenant_id, name) SELECT DISTINCT tenant_id, TRIM(category) FROM products` so each shop gets a master row for names it already uses. Existing rows keep their ids and tenant_id.

If a global `UNIQUE(name)` is still present, early seed is skipped so the second shop is not silently blocked; seed runs again after that index is dropped.

Status values: `present`, `blocked_by_duplicates`, `waiting_for_tenant_id`, `missing`.

### P2 — Validation (`models/product_model.py`)

`_clean_master_name()` trims, rejects blanks, and enforces 80 characters on create/update for units, categories, types, and brands. Duplicates are rejected case-insensitively within the current tenant. `IntegrityError` becomes `ValueError` (no unexpected 500). Failed updates roll back.

`ensure_*` helpers remain get-or-create for Product Add/Edit. Explicit `add_*` from Product Masters rejects duplicates.

### P2 — System product types

`finished_goods`, `raw_material`, and `service` cannot be deleted. Display names may change; **codes are not updated**, so existing `products.product_type` values stay valid. The masters delete button is disabled for those codes (layout unchanged).

## Tenant isolation

List/search/get/add/update/delete are scoped by `tid()`. Category/unit/brand rename updates `products` only for the current tenant. Cross-tenant ids raise “not found”.

## Files changed

- `utils/schema.py`
- `models/product_model.py`
- `controllers/product_controller.py`
- `templates/products/masters.html`
- `tests/test_product_masters.py`
- `docs/products/Product_Masters_Enhancement_Report.md`

No Product Add/Edit rule changes. No new dependencies.

## Tests executed

```text
DB_HOST=127.0.0.1 DB_PORT=61064 DB_USER=db DB_PASSWORD=db DB_NAME=db
./venv/bin/python -m pytest tests/test_product_masters.py -q --tb=short
```

**Result: 10 passed in 4.63s.**

Coverage:

- Same category name in two tenants; duplicate (including case) in one tenant rejected.
- Tenant-scoped unique index present; leftover global `UNIQUE(name)` absent.
- Category rename updates only that tenant’s products; delete blocked when used; cross-tenant update/delete rejected.
- Unit and brand rename stay tenant-scoped.
- System type codes cannot be deleted; display-name update keeps `finished_goods`.
- Empty and 81-character names rejected; failed duplicate rename leaves the original row.
- Concurrent duplicate category create: one insert, one `ValueError`.
- Migration idempotency; backfill copies a product category to the shop that uses it without rewriting the original row; duplicate groups are reported with ids, index is not created, and both rows remain until a test-only cleanup restores the index.

Related suites:

```text
./venv/bin/python -m pytest tests/test_product_masters.py tests/test_pos.py tests/test_totals.py tests/test_purchase_quick_add.py -q --tb=line
```

**Result: 24 passed in 6.84s.**

## Unresolved

- Installations that already have duplicate `(tenant_id, name)` rows stay on `blocked_by_duplicates` until those rows are resolved **manually**. Schema ensure only reports ids.
- This DDEV table still has `tenant_id ... DEFAULT 0` from the original ALTER. New CREATE TABLE statements do not add that default. Changing the existing default is not required for uniqueness or backfill.
- Product Add/Edit still stores category/unit/brand as denormalized names on `products` (existing design).
