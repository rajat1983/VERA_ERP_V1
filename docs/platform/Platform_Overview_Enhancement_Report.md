# Platform Overview Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 5 Dec 2026  
**Scope:** `/platform/` Overview and shared `templates/platform/layout.html` (logout + Bootstrap SRI). Other platform pages unchanged except they inherit the layout logout/SRI fix.

## Issues identified

1. `/platform/logout` was reachable with GET, so a CSRF-style navigation or prefetch could clear a Super Admin session.
2. Overview showed shop totals only. Subscription status already exists (`subscriptions.status` plus `evaluate_status()` dates) but was not surfaced.
3. CDN Bootstrap CSS/JS and Bootstrap Icons had no Subresource Integrity / `crossorigin`.
4. Coverage did not assert unauthenticated vs shop vs platform session, shop count accuracy, or logout CSRF behaviour.

## Changes implemented

### POST-only logout

- `platform.logout` accepts **POST only**. GET returns **405** and does not clear the session.
- Layout logout is a POST form with hidden `csrf_token`. Public POST still runs `validate_csrf()` in `app.py` `_guard`.
- Shop `/logout` is unchanged (GET remains for ERP users).

### Overview KPIs

Shop cards still use `tenant_model.counts()` (`total` / `active` / `suspended` on `tenants.status`).

A second row uses `subscription_model.overview_counts()`:

| Card | Source |
| --- | --- |
| Plan pending | Stored `pending` (date rules do not promote pending) |
| Plan active | `evaluate_status()` snapshot of paid period |
| Grace | Snapshot: ended, still in grace days |
| Expired | Snapshot: past grace |
| Plan suspended | Stored `suspended` (Super Admin hold) |
| No plan | Tenants with no `subscriptions` row |

`overview_counts()` is **read-only**: it does not UPDATE subscriptions, does not call `access()`, and does not compute revenue, GST, Razorpay, or other money fields. Cancelled is counted internally but not shown as a card (same visual density).

### SRI

jsDelivr Bootstrap **5.3.3** official hashes plus `crossorigin="anonymous"`:

- CSS `sha384-QWTKZyjpPEjISv5WaRU9OFeRpok6YctnYmDr5pNlyT2bRjXh0JMhjY6hW+ALEwIH`
- JS bundle `sha384-YvpcrYf0tY3lHB60NNkmXc5s9fDVZLESaAA55NDzOxhy9GkcIdslK1eN7N6jIeHz`

Bootstrap Icons **1.11.3** `bootstrap-icons.min.css`:

- `sha384-XGjxtQfXaH2tnPFa9x+ruJTuLE3Aa6LhHSWRr1XeTyhezb4abCG4ccI5AkVDxqC+`

Local `vera-theme.css` is unchanged in layout (cache query `?v=6`). Logout button styled to match the previous text link (`#93c5fd`).

## Files modified

| File | Change |
| --- | --- |
| `controllers/platform_controller.py` | Logout POST-only; home passes `subscriptions` |
| `models/subscription_model.py` | Read-only `overview_counts()` |
| `templates/platform/layout.html` | SRI + `crossorigin`; CSRF POST logout |
| `templates/platform/home.html` | Subscription KPI row |
| `static/css/vera-theme.css` | `.platform-logout-form` / button |
| `tests/test_platform_overview.py` | Focused access, KPI, logout, SRI tests |
| `docs/platform/Platform_Overview_Enhancement_Report.md` | This file |

## Security checks

- GET `/platform/logout` cannot log out (405).
- POST without matching `csrf_token` is 400; session kept.
- POST with CSRF token clears session and redirects to `/platform/login`.
- Unauthenticated GET `/platform/` redirects to `/platform/login`.
- Shop `user_id` / `tenant_id` without `platform_user_id` cannot open Overview.
- Valid `platform_user_id` (active `platform_users` row) reaches Overview without depending on shop subscription state.
- Platform vs shop session bind (`session.clear` on bind) and `g.tenant_id` isolation were not changed.
- CSRF on other platform POSTs and shop login were not weakened.

## Test results

DDEV MariaDB (`DB_HOST=127.0.0.1`, `DB_PORT=61064`, `DB_NAME=db`):

```
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db DB_USER=db DB_PASSWORD=db \
  SECRET_KEY=ddev-local-only-not-for-production \
  ./venv/bin/python -m pytest tests/test_platform_overview.py -q --tb=short
.......                                                                  [100%]
7 passed in 3.30s
```

Cases:

1. Unauthenticated Overview → `/platform/login`
2. Shop-user session cannot open platform routes
3. Platform session opens Overview without a shop plan
4. Total / active / suspended shop counts (delta after create + suspend)
5. Subscription pending / active / none deltas from `ensure_pending` + `activate`
6. GET logout 405; POST missing CSRF 400; POST with CSRF logs out
7. Layout SRI hashes, `crossorigin`, POST logout route

`from app import app` in this venv needs stubs for `requests` and `bs4` (not in `requirements.txt`; used only by GenAI realtime). Stubs live in `tests/test_platform_overview.py` so collection can succeed.

## Remaining limitations

- **Cancelled** subscriptions are included in `overview_counts()["cancelled"]` but not a seventh card.
- Overview does not show MRR, collected fees, or Razorpay totals (those would invent or duplicate billing logic).
- `evaluate_status()` on the overview is a display snapshot; `subscription_model.access()` may still persist grace/expired on ERP entry.
- `tenant_model.set_status()` treats a no-op UPDATE (already `active`) as “Shop not found” because MariaDB `rowcount` is 0; tests avoid that call.
- Existing `tests/test_phase1_security.py::test_platform_not_gated_by_shop_subscription` and `tests/test_tenant_isolation.py::test_platform_vs_shop_routes` hardcode `platform_user_id = 1`. They 302 when id 1 is missing or inactive. They were not rewritten. New tests insert a dedicated `platform_users` row.
- Shop logout remains GET.
- CDN assets still load from jsDelivr; integrity fails closed if the file bytes change.

## Not changed

Shop login, tenant isolation, subscription activate/pay/suspend workflows, accounting, other platform pages beyond shared layout, Flask architecture.
