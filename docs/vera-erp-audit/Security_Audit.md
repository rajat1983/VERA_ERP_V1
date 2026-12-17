# Security Audit

Revision: `163b5a2`. Findings are split into issues confirmed from code and risks that still need a runtime test.

## Confirmed from code

### P0 — GenAI history is not shop-scoped

`genai/controllers/ai_controller.py` inserts `user_input` and `ai_response` into `ai_chat_history` with no `tenant_id`. `chat_history` runs `SELECT * FROM ai_chat_history ORDER BY id DESC`.

The route is registered in `app.py`. It is not in the public allow-list, so a shop session is required. `utils/permissions.py` lets a manager POST anywhere that is not a delete, cancel, user, settings, or admin path. A manager in shop A can read chat rows written by shop B if the table contains them.

The handler also calls the public web (`genai/services/realtime_service.py`) and an Ollama server (`genai/services/ai_service.py`). Prompts can leave the deployment.

This is an actual data-isolation defect, not a theoretical one. It depends on the table existing and on someone using the route.

### P0 — Shop data reset is one confirm away

`POST /admin/reset-database` deletes the current shop's transactions and masters (`models/admin_model.py`). The SQL is parameterized and filtered by `tenant_id` when that column exists. Other shops are not the target. The risk is destructive action by a shop admin, or by anyone who has stolen that session. CSRF is required when auth is enabled. There is no second factor and no typed confirmation.

### P0 — Logout is a GET

`controllers/auth_controller.py` `logout` is `GET /logout`. Platform logout is POST. A cross-site image or redirect can clear the shop session. Impact is nuisance and loss of an unsaved form, not data theft.

### P1 — Payment and some joins use weaker patterns

`models/payment_model.py` `add_payment` casts money with `float`. That is an integrity issue more than an exploit.

`get_payments` joins `sales` on `sale_id` and then filters `s.tenant_id`. That is safe while sale ids are globally unique. It is safer to also require `p.tenant_id = s.tenant_id` on every branch. One branch does; the single-sale branch relies on the sales filter.

### P1 — Public signup creates shops

`POST /signup` creates a tenant and an active admin user, then a pending subscription. The ERP gate blocks use until the plan is allowed. The gap is unbounded tenant creation, not immediate access to other shops.

### P1 — Activation by GET

`GET /activate/<token>` changes state. Mail security scanners can consume one-time links.

## Controls that are in place

| Control | Where | Note |
| --- | --- | --- |
| Shop login | `user_model.authenticate` with shop code | Password check was not re-read in this pass. Lockout helpers exist in `utils/audit.py`. |
| Session binding | `app.py` `_shop_session_ok`, `_platform_session_ok` | User must still belong to the tenant. Platform session version can invalidate cookies. |
| CSRF | `app.py` `_guard` | POST, PUT, PATCH, DELETE when auth is enabled. Webhook is excluded and checks `X-Razorpay-Signature`. |
| RBAC | `utils/permissions.py` `enforce_request` | Admin, manager, staff. Delete and cancel paths are admin. |
| Tenant on POS, sales, purchases, stock, reports, settings | Models reviewed in this and prior work | Form `tenant_id` is not the source for shop details. |
| Upload paths | `app.py` `_guard_upload_path` | Another shop's `/static/uploads/` file returns 404. |
| Secrets | `SECRET_KEY` required when `VERA_ENV=production`. Settings encryption for selected platform secrets. | Dev key `insecure-dev-key` is used only when production mode is off and `SECRET_KEY` is unset. |
| Cookie flags | `SESSION_COOKIE_HTTPONLY`, `SAMESITE=Lax` | `Secure` only when `VERA_COOKIE_SECURE=1`. |
| Razorpay | Signature on verify and webhook | Amount for fulfillment comes from the stored order when the order row exists. |
| SQL | Business queries reviewed use `%s` placeholders. `admin_model.py` interpolates table names from a fixed tuple, not from the request. | Dynamic table names elsewhere should stay on allow-lists. A full injection sweep of every file was not done. |
| Plan gate | Expired shops cannot POST business routes | They can open billing and profile. |

## Not confirmed (do not treat as vulnerabilities yet)

- XSS in Jinja templates. Default autoescape was not proven for every `|safe` use. Search for `|safe` before launch.
- IDOR on every numeric id. The modules read in this audit check `tenant_id`. Employee, customer, and vendor handlers were sampled, not exhaustively called.
- Rate limits on login beyond the coded lockout window. The lockout implementation was not executed.
- Dependency CVEs in Flask, PyMySQL, and Razorpay libraries.
- Whether `ai_chat_history` exists on the live database. The schema helper that was read does not create it. If the table is missing, the route errors instead of leaking. The code is still unsafe if the table is created later without a tenant column.
- Staff access to `/reports` and `/payments` is authorized by the current policy. It is a business exposure choice, not a bypass.

## Auth bypass in non-production

`utils/permissions.py` returns `can() == True` when the app is not in production and auth is disabled. `app.py` also skips the login redirect when auth is disabled. A mis-set production flag would open the app. `assert_production_safe()` runs at import. Treat a correct `VERA_ENV` as a launch checklist item.

## Backup and recovery

No application feature exports a consistent snapshot or restores one. Admin reset cannot be undone from the UI. This is an operational vulnerability for a SaaS host.

## What to do first

1. Unregister the GenAI blueprint or require a tenant column and stop the global select.
2. Change shop logout to POST with CSRF.
3. Remove or harden shop data reset before real customer data is hosted.
4. Re-run `tests/test_phase1_security.py`, `tests/test_isolation.py`, and `tests/test_tenant_isolation.py` and record the output. They were not run for this audit.
