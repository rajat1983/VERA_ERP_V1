# Dashboard Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 5 Dec 2026  
**Scope:** `/dashboard` and supporting sale/POS cost capture.

## Date scope (canonical)

| Metric | Date used | Window |
| --- | --- | --- |
| Revenue, purchases, gross profit, sales charts, top products/customers/vendor | Document date (`sales.sale_date`, `pos_sales.sale_date`, `purchases.purchase_date`) | Selected range |
| Collections and collections chart | Payment date (`payments.payment_date`, `DATE(pos_payments.created_at)`) | Selected range |
| Receivables, payables, invoice status, inventory, low stock, business health | Current snapshot | Not ranged |

Presets **7 / 30 / 90** are inclusive calendar days ending today. Custom uses `from_date` / `to_date`. Invalid values, inverted ranges, and spans over 366 days fall back with a flash warning. Previous-period deltas use the immediately preceding window of the same length.

## Issues identified (original + this review)

1. KPI copy said “date range” while queries used today only.
2. Recent documents hid POS as Purchase.
3. Gross profit used live cost, ignored discounts, included cancelled sales.
4. POS collections used sale date.
5. Health used 3 of 5 weights; Low stock and Inventory scored the same SKUs twice.
6. Recent payments listed invoice receipts only (no POS).
7. Backfilled `unit_cost` was shown as verified historical profit.
8. Top products revenue ignored document discounts.
9. Hardcoded dashboard URLs.
10. Chart.js from CDN without SRI; charts hidden from mobile users (fallback clipped).

## Changes implemented

- Single-connection `DashboardQueries` + range KPIs with prior-period deltas.
- Gross profit: ex-GST, allocated discount, cancelled excluded; `unit_cost_origin` `captured` vs `backfill`.
- KPI labels **Verified** vs **Estimated** when any line in range is backfilled or missing capture.
- Collections and **Recent payments** include POS via tenant-safe `UNION ALL` (POS badge, bill no, mode).
- Business health: Low stock = on-hand at reorder (`0 < qty ≤ threshold`); Inventory = stockout share (`qty ≤ 0`). Weights still all five.
- Top products net revenue allocates document discount by line share.
- All dashboard links use `url_for()`; RBAC and `plan_allows()` unchanged.
- Chart.js 4.4.7 vendored at `static/vendor/chart.umd.min.js`.
- Chart captions wired with `aria-labelledby`; data tables visible on viewports &lt; 768px and `prefers-reduced-motion`.

## Files modified (this review + prior dashboard work)

| File | Change |
| --- | --- |
| `controllers/dashboard_controller.py` | Range query arg, flashes |
| `services/dashboard/dashboard_service.py` | Profit quality fields |
| `services/dashboard/business_health_service.py` | Partitioned stock factors |
| `models/dashboard_model.py` | POS payments union, discount top products, profit quality |
| `utils/dashboard_dates.py` | Date scope |
| `utils/dashboard_finance.py` | Decimal helpers |
| `utils/schema.py` | `unit_cost`, `unit_cost_origin`, backfill origin |
| `models/sales_model.py` / `models/pos_model.py` | Capture cost with origin `captured` |
| `templates/dashboard.html` | UI, `url_for`, profit quality, POS payments |
| `templates/base.html` | Dashboard CSS not global |
| `static/css/vera-dashboard.css` | Scoped + mobile table fallback |
| `static/js/dashboard-charts.js` | Tooltips, reduced-motion skip |
| `static/vendor/chart.umd.min.js` | Local Chart.js 4.4.7 |
| `tests/test_dashboard.py` | Isolation, dates, profit quality, POS payments, health split |
| `utils/test_db.py` | Allow DDEV database name `db` |
| `docs/dashboard/Dashboard_Enhancement_Report.md` | This file |

## Database / schema

- `sale_items.unit_cost`, `sale_items.unit_cost_origin` (`captured` \| `backfill`)
- `pos_sale_items.unit_cost`, `pos_sale_items.unit_cost_origin`
- Existing non-null costs without origin are marked **`backfill`** (conservative). New documents set **`captured`**.

## Security and performance

- Session `tid()` only; JOINs include `tenant_id`.
- RBAC + subscription on links.
- One connection per dashboard load.

## Test results

```
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db ./venv/bin/python -m pytest tests/test_dashboard.py tests/test_totals.py -q
```

**18 passed.**

Includes: date filters; Decimal profit/discount; two-tenant isolation; captured vs backfill profit quality; payment-date collections; POS+Sale recent payments; top-product net revenue after 10% document discount; health factors not double-counting the same SKU.

## Browser and layout

Shop `/dashboard` still requires login. Mobile layout is implemented in CSS (tables unclipped below 768px; filter/actions wrap). Visual confirmation in a shop session was **not** completed in this pass.

## Remaining limitations

1. Lines marked `backfill` (including costs captured before `unit_cost_origin` existed) are **estimated**, not verified historical cost.
2. DDEV `db` is missing some core ERP tables in this environment; tests create the minimum needed. A full shop schema is required for a live dashboard.
3. Health “activity” factors still use **today**.
4. POS recent-payment links go to `pos.index` (no per-bill view route).
5. Chart.js is local; keep `static/vendor/chart.umd.min.js` in version control.
6. Live shop UI, console, and device lab checks remain unverified without a shop login.
