# Complete Module Inventory

Revision: `163b5a2`. Source of truth is `app.py` blueprint registration. Paths below are the routes those blueprints declare.

Status words used here:

- Implemented: controller and model exist and the main path is coded.
- Partially implemented: the screen exists and a narrower rule is coded.
- Not implemented: no route, model, or table for the business function.
- Turned off: code exists and a flag sends the user away.

Tests named in this file were present in the tree. They were not executed during this audit.

## Application shell

| Piece | Evidence |
| --- | --- |
| Entry | `app.py` routes `/` and `/healthz` |
| Shop session | `session["user_id"]`, `session["tenant_id"]`, `g.tenant_id` set in `app.py` `_guard` |
| Platform session | `session["platform_user_id"]` on `/platform/*` |
| CSRF | `validate_csrf()` on authenticated POST, PUT, PATCH, DELETE when auth is enabled |
| Plan gate | `subscription_model.access` plus `utils/entitlements.py` for `/pos`, `/services`, `/production` |
| Navigation | `templates/base.html` |

## 1. Dashboard — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Shop home | `GET /dashboard` | `controllers/dashboard_controller.py`, `services/dashboard/dashboard_service.py`, `models/dashboard_model.py` |
| Screen | `templates/dashboard.html` | Date range, sales, POS, purchases, counts, low stock, inventory value, gross profit |

Queries filter `tenant_id` and exclude cancelled sales, POS, and purchases. Tests: `tests/test_dashboard.py` (not re-run).

## 2. Authentication — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Shop login | `GET/POST /login` | `controllers/auth_controller.py` |
| Join a shop | `GET/POST /register` | Pending approval via `user_model.register_user` |
| Create a shop | `GET/POST /signup` | `tenant_model.create_tenant`, pending subscription |
| Password setup | `GET/POST /setup/<token>` | Token from shop-registration mail |
| Activation link | `GET /activate/<token>` | |
| Logout | `GET /logout` | Clears the session. GET is a defect; see Security Audit |

Lockout lives in `utils/audit.py` (`is_locked`, `record_failure`). Tests include `tests/test_root_login.py` and `tests/test_phase1_security.py` (not re-run).

## 3. Users and roles — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Profile and password | `GET/POST /profile` | `controllers/user_controller.py` |
| List, view, add, edit | `/users`, `/users/<id>`, `/users/add`, `/users/<id>/edit` | Admin only |
| Approve, reject | `POST /users/<id>/approve`, `/reject` | |
| Seat limit | `user_model.assert_seat_available` | Plan `max_users` |

Roles in `utils/permissions.py`: admin (all), manager (no delete, cancel, users, settings, admin), staff (read plus sales and POS checkout). There is no custom role builder.

## 4. Shop details — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Shop profile | `GET/POST /settings` | `controllers/settings_controller.py`, `models/company_model.py` |

One company row per shop. Unique index intent: `uq_company_tenant` in `utils/schema.py`. Tests: `tests/test_company_settings.py` (not re-run).

## 5. Products and masters — Implemented

| Function | Route | Code |
| --- | --- | --- |
| List, add, edit, view, delete | `/products`, `/products/add`, `/products/edit/<id>`, `/products/view/<id>`, `POST /products/delete/<id>` | `controllers/product_controller.py`, `models/product_model.py` |
| Bulk template and upload | `/products/bulk-template.csv`, `POST /products/bulk-upload` | |
| Categories, units, types, brands | `/products/categories`, `/units`, `/types`, `/brands` and quick-add | |
| Masters screen | `/products/masters` and update/delete | |
| Search and quick add | `/product-search`, `POST /api/products/quick-add` | |

Tables: `products`, `product_categories`, `product_units`, `product_types`, `product_brands`. Tests: `tests/test_products_catalogue.py`, `tests/test_product_masters.py`, `tests/test_product_schema_uniques.py` (not re-run).

## 6. Services — Implemented

| Function | Route | Code |
| --- | --- | --- |
| List, add, edit, delete | `/services`, `/services/add`, `/services/<id>/edit`, `POST /services/<id>/delete` | `controllers/service_controller.py`, `models/service_model.py` |
| Name check and categories | `/services/name-available`, `/services/categories` | |

Plan feature `services` can hide the nav item. Tests: `tests/test_services.py` (not re-run).

## 7. Inventory — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Stock | `GET /stock` | `controllers/inventory_controller.py`, `models/inventory_model.py` |
| Low stock | `GET /stock/low` | Threshold from `utils/product_validate.py` |
| Adjustment | `GET/POST /stock/adjust` | Manager and admin |
| Movements | `GET /stock-movements` | |

Table: `stock_movements`. Quantity on `products.stock_qty` is updated by purchases, sales, POS, and adjustments. Tests: `tests/test_inventory.py` (not re-run).

## 8. Purchases and vendors — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Purchase list, add, view, edit | `/purchases`, `/purchases/add`, `/purchases/view/<id>`, `/purchases/edit/<id>` | `controllers/purchase_controller.py`, `models/purchase_model.py` |
| Cancel, delete | `POST /purchases/cancel/<id>`, `POST /purchases/delete/<id>` | Admin; cancel path also in `models/purchase_cancel.py` |
| Vendor list, add, edit, view, delete | `/vendors` and nested routes | `controllers/vendor_controller.py`, `models/vendor_model.py` |
| Vendor search and quick add | `/vendor-search`, `/api/vendors/search`, `POST /api/vendors/add` | |

Medicine shops set `require_batch` from `utils/shop_type.py`. Tests: `tests/test_purchases.py`, `tests/test_purchase_quick_add.py`, `tests/test_vendors.py`, `tests/test_expiry.py`, `tests/test_shop_type.py` (not re-run).

## 9. Sales — Implemented

| Function | Route | Code |
| --- | --- | --- |
| List | `GET /sales` | Includes POS rows in `models/sales_model.py` |
| Add, edit, update | `/sales/add`, `/sales/<id>/edit`, `POST /sales/<id>/update` | Staff may use these |
| View and PDF-related POS view | `/sales/view/<id>`, `/sales/pos/<id>`, `/sales/pos/<id>/pdf` | `controllers/sales_controller.py` |
| Cancel invoice | `POST /sales/cancel/<id>` | Admin |
| Cancel POS | `POST /sales/pos/<id>/cancel` | Admin. Stock restored. Payments kept |
| Customer search and quick add | `/sales/customer-search`, `POST /sales/quick-customer` | |

Hard delete of a sale is commented out in the controller. Tests: `tests/test_sales.py`, `tests/test_sales_list.py` (not re-run).

## 10. Point of Sale — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Register | `GET /pos` | `controllers/pos_controller.py`, `templates/pos/index.html`, `static/js/pos.js` |
| Catalog | `GET /pos/catalog` | Excludes product types `raw`, `raw_material`, `service` |
| Day session | `GET /pos/session`, `POST /pos/session/start` | `pos_sessions` |
| Checkout | `POST /pos/complete` | `checkout_request_id`, unique per shop |

Tables: `pos_sessions`, `pos_sales`, `pos_sale_items`, `pos_payments`. Tests: `tests/test_pos.py` (not re-run).

## 11. Customers — Implemented, narrow

| Function | Route | Code |
| --- | --- | --- |
| List, add, edit, view, delete | `/customers`, `/customer/add`, `/customer/edit/<id>`, `/customer/view/<id>`, `POST /customer/delete/<id>` | `controllers/customer_controller.py`, `models/customer_model.py` |
| Auto search | `/customer/auto-search` | |

No pipeline, tickets, or loyalty. This is a customer master, not a CRM.

## 12. Invoices and payments — Partially implemented

| Function | Route | Code |
| --- | --- | --- |
| Payment desk | `GET /payments` | `controllers/payment_controller.py`, `templates/payments/list.html` |
| Customer receipt | `POST /payments/add` | Updates `sales.paid_amount` and `payment_status` |
| Vendor payment | `POST /payments/vendor` | Updates `purchases` the same way |

Invoice layout is the sales view and POS PDF, not a separate invoice module. Tables: `payments`, `vendor_payments`. POS receipts live in `pos_payments`.

There is no credit note, debit note, or write-off document.

## 13. Accounting — Not implemented

No chart of accounts, journals, trial balance, or ledger routes. The word "ledger" in inventory and payment code means stock movements and receipt lists, not double entry.

## 14. Expenses — Not implemented

No expense controller, template, or table in `utils/schema.py`.

## 15. Production — Turned off

| Function | Route | Code |
| --- | --- | --- |
| List, add, cancel | `/production`, `/production/add`, `POST /production/cancel/<id>` | `controllers/production_controller.py` |

`PRODUCTION_ENABLED = False` redirects every production request to the dashboard before the handler runs. Models `production_model.py` and `production_extra.py` remain in the tree. Do not treat the screens as available.

## 16. Reports — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Index | `GET /reports` | `controllers/report_controller.py` |
| Sales, purchases, stock, low stock, payments, receivables, payables | `/reports/<name>` | `models/report_model.py` |
| CSV | `export=csv` on those routes | Streaming, formula-prefixed text |

Staff may open reports. Date window is at most one year. Tests: `tests/test_reports.py` (not re-run).

## 17. Notifications — Partially implemented

| Function | Route | Code |
| --- | --- | --- |
| Templates | `/platform/notifications`, edit | `controllers/notification_controller.py` |
| Email log, detail, resend | `/platform/notifications/history` | Resend only when status is failed and the event is `SHOP_REGISTERED` |
| SMTP settings | `/platform/notifications/email` | |

Tables: `notification_events`, `notification_templates`, `notification_logs`, `email_settings`. Live send path: `services/notifications/engine.py` `notify_shop_registered`. Tests: `tests/test_notifications.py` (not re-run).

## 18. Subscriptions and billing — Implemented

| Function | Route | Code |
| --- | --- | --- |
| Shop billing page | `GET /billing` | `controllers/billing_controller.py` |
| Expired wall | `GET /billing/expired` | |
| Razorpay order and verify | `POST /billing/razorpay/order`, `/verify` | Shop admin |
| Webhook | `POST /billing/razorpay/webhook` | Signature checked. CSRF skipped for this path only |

Tables: `subscription_plans`, `subscriptions`, `subscription_events`, `platform_invoices`, `platform_orders`, `platform_payments`. Tests: `tests/test_razorpay.py`, `tests/test_platform_plans.py`, `tests/test_entitlements.py` (not re-run).

## 19. Super Admin — Implemented

Prefix `/platform`. Login is separate from shop login.

| Function | Route | Code |
| --- | --- | --- |
| Overview counts | `GET /platform/` | `templates/platform/home.html` |
| Shops | `/platform/shops`, add, view | `controllers/platform_controller.py`, `models/tenant_model.py` |
| Shop type, status, subscription, seats | POST routes under `/platform/shops/<id>/` | |
| Plans | `/platform/plans`, `/platform/plans/<id>` | |
| Profile and platform settings | `/platform/profile`, `/platform/settings` | `models/platform_settings_model.py` |

Tests: `tests/test_platform_overview.py`, `tests/test_platform_shop_create.py`, `tests/test_platform_settings.py` (not re-run).

## 20. Employees — Partially implemented

| Function | Route | Code |
| --- | --- | --- |
| List | `GET /list` | Page size 5. Template `templates/index.html` |
| Add, create, edit, update, delete | `/add`, `POST /create`, `/edit/<id>`, `POST /update`, `POST /delete/<id>` | Name and email only |
| Search | `GET /auto-search` | |

`models/employee_model.py` filters `tenant_id`. No link to users, attendance, or pay.

## 21. Admin utilities — Implemented, destructive

| Function | Route | Code |
| --- | --- | --- |
| Page | `GET /admin` | `templates/admin/utilities.html` |
| Clear this shop's transactions | `POST /admin/clear-transactions` | `models/admin_model.py` |
| Reset this shop's masters and transactions | `POST /admin/reset-database` | Re-seeds product lookups |

Both are limited to `tid()` when the table has `tenant_id`.

## 22. Legal — Implemented as static pages

`GET /legal/terms`, `/legal/privacy`, `/legal/refund` in `controllers/legal_controller.py`. Public. No version acceptance record was found.

## 23. GenAI — Partially implemented, unsafe

| Function | Route | Code |
| --- | --- | --- |
| Chat page | `GET /genai/` | `genai/routes/ai_routes.py` |
| Send | `POST /genai/chat` | Inserts into `ai_chat_history` with no shop column |
| History | `GET /genai/history` | `SELECT * FROM ai_chat_history` |

Not in the main nav in `templates/base.html`. Still registered. Calls Ollama at `host.docker.internal:11434` and, for some keywords, Wikipedia and DuckDuckGo (`genai/services/ai_service.py`, `genai/services/realtime_service.py`).

## 24. Platform settings and secrets

`platform_settings` holds Razorpay and mail-related values. `utils/schema.py` and `models/platform_settings_model.py` encrypt selected secrets. Production boot calls `assert_production_secrets_migrated()`.

## Tables created or altered by `utils/schema.py`

Business: `roles`, `users`, `products` and master tables, `customers`, `vendors`, `employees`, `sales`, `sale_items`, `purchases`, `purchase_items`, `payments`, `vendor_payments`, `stock_movements`, `pos_sessions`, `pos_sales`, `pos_sale_items`, `pos_payments`, `services`, `service_categories`, `company`, `audit_log`.

Platform: `tenants`, `platform_users`, `subscription_plans`, `subscriptions`, `subscription_events`, `platform_settings`, `platform_invoices`, `platform_orders`, `platform_payments`, `notification_events`, `notification_templates`, `notification_logs`, `email_settings`.

`ai_chat_history` is not created in the schema helper that was read. The chat code assumes the table exists.

## What was not inspected at runtime

- Live row counts, index presence on `vera_erp`, and Mailpit or Razorpay credentials.
- Pixel-level responsive behavior.
- Whether Ollama is running in this environment.
