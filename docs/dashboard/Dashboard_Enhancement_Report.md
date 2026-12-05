# Dashboard Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 5 Dec 2026  
**Scope:** `/dashboard` only. Not committed or pushed.

## Date scope (canonical)

| Metric | Date used | Window |
| --- | --- | --- |
| Revenue, purchases, gross profit, sales charts, top products/customers/vendor | Document date (`sales.sale_date`, `pos_sales.sale_date`, `purchases.purchase_date`) | Selected range |
| Collections and collections chart | Payment date (`payments.payment_date`, `DATE(pos_payments.created_at)`) | Selected range |
| Receivables, payables, invoice status, inventory, low stock, business health | Current snapshot | Not ranged |

Presets **7 / 30 / 90** are inclusive calendar days ending today. Custom uses `from_date` / `to_date`. Invalid values, inverted ranges, and spans over 366 days fall back with a flash warning. Previous-period deltas use the immediately preceding window of the same length.

## Issues identified

1. KPI copy said “date range” while queries used **today only**; charts used the filter.
2. Recent documents mapped every non-Sale row to **Purchase**, hiding **POS**.
3. Gross profit used live `products.cost_price`, ignored document discounts, and included cancelled sales.
4. POS collections used **sale_date**, not payment `created_at`.
5. Business health used 3 of 5 configured weights.
6. Date inputs were not validated.
7. Unused `get_stock_levels` plus extra DB connections per widget.
8. Several JOINs omitted `tenant_id` on child tables.
9. `vera-dashboard.css` loaded globally and contained unscoped `body` / `.card` / `.table` rules.
10. Chart.js loaded unpinned from the CDN; POS quick action ignored subscription `plan_allows('pos')`.

## Changes implemented

- Single-connection `DashboardQueries` + `DashboardService.load_dashboard`.
- Range KPIs with previous-period growth chips; POS vs invoice split.
- Gross profit: exclusive of GST, allocated document discount, `COALESCE(unit_cost, cost_price)`, cancelled documents excluded.
- `unit_cost` captured on sale and POS line insert; one-time backfill from current product cost for existing rows.
- Collections by payment date; outstanding AR and AP lists.
- Business health uses all five `BUSINESS_HEALTH` weights with explainable factor lines.
- Tenant isolation: session `tid()` only; JOINs require matching `tenant_id`. No frontend tenant parameter.
- Quick actions and document links gated with `can()` and `plan_allows()`.
- Scoped dashboard CSS; Chart.js 4.4.7; JSON chart payload + visually hidden data tables (shown under `prefers-reduced-motion`).
- Loading/error: server error banner; empty states; last-refreshed timestamp.

## Files modified

| File | Change |
| --- | --- |
| `controllers/dashboard_controller.py` | Range query arg, flashes |
| `services/dashboard/dashboard_service.py` | Orchestration, one connection, deltas |
| `services/dashboard/business_health_service.py` | Five factors, cursor lifecycle |
| `models/dashboard_model.py` | Tenant-scoped query object |
| `utils/dashboard_dates.py` | New |
| `utils/dashboard_finance.py` | New |
| `utils/schema.py` | `unit_cost` columns + backfill |
| `models/sales_model.py` | Capture `unit_cost` |
| `models/pos_model.py` | Capture `unit_cost` |
| `templates/dashboard.html` | UI |
| `templates/base.html` | Stop global dashboard CSS |
| `static/css/vera-dashboard.css` | Scoped rewrite |
| `static/js/dashboard-charts.js` | New |
| `tests/test_dashboard.py` | New |
| `utils/test_db.py` | Allow DDEV database name `db` |

## Database / schema

- `sale_items.unit_cost DECIMAL(12,4) NULL`
- `pos_sale_items.unit_cost DECIMAL(12,4) NULL`
- Backfill: existing NULL costs copy **current** `products.cost_price` (not true historical cost). New documents store cost at insert time.

No other migrations.

## Security and performance

- Tenant id never read from query string or form.
- Child-table JOINs include `tenant_id`.
- RBAC + subscription on dashboard links (POS, production, payments, views).
- One DB connection per dashboard load; unused stock-level query removed; insights reused from top lists.
- Dashboard CSS no longer leaks onto other pages.

## Test results

Command (DDEV MariaDB on `127.0.0.1:61064`, `DB_NAME=db`):

```
./venv/bin/python -m pytest tests/test_dashboard.py tests/test_totals.py -q
```

**14 passed** (9 dashboard + 5 totals).

Covered:

- Inclusive 7-day preset and previous window
- Invalid / swapped / >366-day ranges
- Discount allocation and ex-GST gross profit (`Decimal`)
- Period delta
- All five health weights sum to 100
- `tid(explicit)` rejected
- Two tenants: tenant A sales (100) do not appear for tenant B (800); cancelled invoice excluded
- Profit uses historical `unit_cost` 40, not live product cost 999 (profit 60)
- Collections keyed by payment date, not sale date

## Browser and layout

Shop `/dashboard` redirected to login. No shop session was used, so **desktop/mobile layout, console, and network were not verified in the browser**. Platform `/platform/settings` was already open in a separate session and was not used for shop data.

## Remaining limitations

1. **Historical cost** for rows created before this change is backfilled from **today’s** product cost.
2. This DDEV `db` catalog is missing several core ERP tables (`sales` was created only by tests). A shop database that already has the full schema is required for a live dashboard. That gap is environmental, not introduced by the dashboard queries.
3. POS collections require `pos_payments.tenant_id` (present after tenant mapping).
4. Business health “activity” factors still use **today**, not the selected range (by design: snapshot health).
5. Chart.js is loaded from jsDelivr (pinned 4.4.7) without Subresource Integrity.
6. Browser UI, console, and responsive checks remain unverified until a shop user opens `/dashboard`.

## What was not claimed

Layout, accessibility in a real browser, and live-shop financial reconciliation against a full production dataset were **not** completed in this pass. Automated tests cover date filters, profit math, payment-date collections, and two-tenant isolation.
