# Shop Creation Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 5 Dec 2026  
**Scope:** `/platform/shops/add` provisioning, shop-code allocation, server-side validation, compensating cleanup. Platform overview, shop list, shop details, and subscription activate/extend flows were not redesigned.

## Root causes

1. Tenant insert, lookup seed, first admin, and pending subscription were not one database transaction on one connection. A failure after commit left orphan tenants, users, subscriptions, events, company rows, or tenant-scoped lookups.
2. `next_shop_code()` could release `GET_LOCK('vera_shop_code')` before `INSERT`, so two requests could read the same `SHOP####` and collide. Duplicate handling treated many IntegrityError cases as “duplicate shop code.”
3. Invalid shop types were normalized to General. Required fields, email format, password policy, and custom shop-code format were not enforced on POST. Password could be echoed on a failed re-render.
4. Unexpected MariaDB errors could surface internally or be mislabeled. Cleanup that deleted by id without matching shop code could remove the wrong tenant. The live `company` table has `tenant_id` and `product_prefix` only (`company_name` is absent), so a hard-coded `company_name` insert aborted provisioning.

## Fixes

- `provision_shop()` uses one connection: `GET_LOCK` is held through auto/custom code allocation, tenant insert, lookup seed, company insert, first admin, and pending subscription, then `COMMIT`. Any error `ROLLBACK`s that connection. Unique `shop_code` remains in force; auto-code IntegrityError retries up to 8 times; custom duplicates raise “already in use”; other IntegrityError maps to username/email in use.
- `create_tenant()` uses the same lock-through-insert pattern for auth/register and tests. `next_shop_code()` still uses the named lock for the MAX+1 read; shop creation no longer allocates a code then inserts on a second connection.
- Blank/whitespace custom codes become auto-allocated. Custom codes must match `^[A-Z0-9]{3,16}$`.
- `parse_shop_create_form()` requires shop name, owner name, username, email, password; length limits match columns; email regex; password 8–128 characters with a letter and a digit and no leading/trailing spaces. `shop_type.require()` rejects unknown types instead of defaulting to general.
- `shop_add` flashes `ValueError` text, logs unexpected exceptions without exposing SQL, re-renders submitted fields except password. Company insert only writes columns that exist on the database.
- `abort_new_tenant(id, shop_code)` deletes provision rows only when the stored code matches and there is no sales/purchases/pos_sales data. Cleanup failures are logged and re-raised. Existing tenants with another code are left alone.

## Files modified

| File | Change |
| --- | --- |
| `models/tenant_model.py` | Lock, `provision_shop`, validation, schema-aware company insert, safe abort |
| `models/user_model.py` | `insert_shop_owner()` on open cursor, no seat check, no commit |
| `models/subscription_model.py` | `ensure_pending_on_cursor()`; `ensure_pending()` commits after that |
| `utils/shop_type.py` | `require()` |
| `controllers/platform_controller.py` | Validate then provision; generic unexpected error flash |
| `templates/platform/shop_form.html` | Password min 8 / max 128, `autocomplete=new-password` |
| `tests/test_platform_shop_create.py` | Dedicated shop-create regression tests |
| `docs/platform/Shop_Creation_Enhancement_Report.md` | This file |

Unrelated modules (POS, sales, dashboard, overview templates) were not changed.

## Test commands (DDEV MariaDB)

From `/home/rajat/vera-erp`:

```bash
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db DB_USER=db DB_PASSWORD=db \
SECRET_KEY=ddev-local-only-not-for-production \
./venv/bin/python -m pytest tests/test_platform_shop_create.py tests/test_platform_overview.py -q --tb=short
```

**Result (executed):** `16 passed in 8.28s`

```bash
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db DB_USER=db DB_PASSWORD=db \
SECRET_KEY=ddev-local-only-not-for-production \
./venv/bin/python -m pytest tests/test_platform_shop_create.py tests/test_platform_overview.py \
  tests/test_tenant_isolation.py tests/test_isolation.py -q --tb=line
```

**Result (executed):** `28 passed, 2 failed in 7.74s`

The two failures are in `tests/test_tenant_isolation.py` and are not shop-add regressions:

- `test_customer_sale_isolation` — `customers.created_at` is selected by `customer_model` and is missing on this database.
- `test_platform_vs_shop_routes` — GET `/platform/` with `platform_user_id=1` (no such platform user in the fixture) returns 302 to login. Overview tests that create a real platform session still pass.

Shop-create coverage that passed includes: successful tenant + admin, pending (not active) subscription, missing/invalid fields, invalid email, weak password, invalid shop type, invalid custom code with field preservation and empty password, duplicate custom code, concurrent auto codes, owner insert failure rollback, subscription insert failure rollback, abort refusing a mismatched shop code, tenant isolation of owners/subscriptions, CSRF 400, shop-user vs platform session.
