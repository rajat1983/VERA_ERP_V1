# Database and Architecture Audit

Revision: `163b5a2`. Schema evidence is `utils/schema.py` and the models that read those tables. This audit did not run `SHOW TABLES` or `SHOW INDEX`.

## Shape

One MariaDB database holds every shop. Isolation is a `tenant_id` column plus session checks, not a database per shop. Platform tables (`tenants`, `platform_users`, `subscription_*`, `platform_invoices`, `platform_orders`, `platform_payments`, `notification_*`, `email_settings`, `platform_settings`) sit beside shop tables.

`app.py` calls `ensure_schema()` on startup. Migrations are idempotent helpers (`_add_column`, `_ensure_unique`) rather than a linear migration history. `utils/schema_versions.py` exists as a named ledger. How many versions have been applied on the live database was not checked.

## Relationship map

| Parent | Child | Link used in code | Gap |
| --- | --- | --- | --- |
| `tenants` | Almost every shop table | `tenant_id` | A few legacy child tables gained `tenant_id` later. Admin delete skips child tables that still lack the column (`models/admin_model.py`). |
| `sales` | `sale_items`, `payments` | `sale_id` and, on the hardened queries, matching `tenant_id` | Not every payment read joins both. |
| `pos_sales` | `pos_sale_items`, `pos_payments` | `pos_sale_id`, `tenant_id` | `checkout_request_id` unique with `tenant_id`. |
| `purchases` | `purchase_items`, `vendor_payments` | Purchase id and tenant | Batch columns are attributes, not a `batches` balance table. |
| `products` | Stock quantity and `stock_movements` | Product id and tenant | On-hand is a column, not the sum of movements. Drift is possible if a writer updates one and not the other. Purchase tests compare them; they were not re-run. |
| `customers` / `vendors` | Sales / purchases | Id plus tenant on the joins that were hardened | Delete rules were not re-read for every foreign key. |
| `users` | `roles` | Role id | Roles are global names, not per shop. That is acceptable while only three roles exist. |
| `subscriptions` | `tenants`, `subscription_plans` | Tenant id, plan id | Purchased seats and price can be snapshotted on the subscription so later plan edits do not rewrite history. Tests cover this and were not re-run. |
| `company` | `tenants` | One row, unique tenant when the index was added | |
| `ai_chat_history` | None | No tenant column in the insert | Confirmed code defect. Table creation is not in the schema section that was read. |

## Integrity choices

- Money on POS and document totals is `DECIMAL` in the create statements that were read (`DECIMAL(12,2)` on POS amounts).
- Payment insert code passes Python `float`. The column can still be decimal; the application rounds before the database sees the value.
- Platform prices are stored in paise (`price_paise`), which avoids rupee floats on the subscription side.
- POS bill numbers use a named lock in the POS model (`GET_LOCK`) so two checkouts do not share a number.
- Unique helpers skip the index when duplicate groups already exist, and they log a warning. A skipped index is a silent weakness. Startup logs need to be checked on each environment.

## Performance

- Report filters were changed to use the date column directly, with composite indexes requested from `ensure_schema` (`idx_sales_tenant_date` and the purchase, payment, and POS equivalents). Presence on the live database was not re-checked in this audit.
- Dashboard sales and profit queries still use `DATE(sale_date)` (`models/dashboard_model.py`). Those predicates will not use a plain date index as effectively.
- Several list pages load a fixed limit (payments recent list is 200 in `get_recent_receipts`). Large shops will need keyset or offset pagination everywhere, not only on reports.
- `healthz` opens a connection per probe. Fine for a single instance. It will not show pool exhaustion if no pool exists. `db.py` connection pooling was not re-read.

## Architecture boundaries

| Layer | Observed |
| --- | --- |
| HTTP | Flask blueprints in `controllers/` |
| Rules | Mostly in `models/` and `utils/` |
| Dashboard | `services/dashboard/` is one of the few service objects |
| Notifications | `services/notifications/engine.py` |
| AI | `genai/` talks to HTTP from the request |
| Background jobs | None found. Mail send is inline with the request that activates a subscription. A slow SMTP server holds that request. |
| Cache | GenAI has a small cache. Business reads do not. |

## Multi-tenant readiness

The column strategy matches a single-region SaaS with a modest number of shops. It does not match a future where one shop has branches: there is no `branch_id` on sales, stock, or users. Adding branches later means a second isolation key on every stock and money table. Do that before large customers ask for it, or explicitly sell one stock pool per shop.

## Backup

Schema startup can add columns. It cannot restore rows deleted by `/admin/reset-database`. Host-level `mysqldump` is outside the app and was not verified.
