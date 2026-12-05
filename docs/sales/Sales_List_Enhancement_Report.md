# Sales List Enhancement Report

**Scope:** `/sales` listing only (pagination, filters, query strings, list/count/KPI consistency).  
**Branch:** `VERA_ERP_V4`  
**Date:** 5 December 2026  
**Status:** Listed pagination, filter, and query-string items are resolved. Invoice create/edit/cancel, stock, payments, and totals were not changed.

## Findings

| ID | Severity | Issue |
|---|---|---|
| S1 | High | `page = int(request.args.get("page", 1))` 500s on blank/non-numeric pages. |
| S2 | High | `total_pages` was 0 when there were no sales; oversized `page` used a large OFFSET and returned an empty list while rows existed. |
| S3 | Medium | Pagination rendered every page number and built query strings by concatenation, which breaks on special characters in `q`. |
| S4 | Medium | `from_date` / `to_date` / `created_by` were passed to SQL without format or tenant checks. |
| S5 | Low | Date filters wrapped `sale_date` in `DATE()`, which blocks a range index on a DATE column. User JOIN was not tenant-scoped on list/count/KPI. |

## Fixes

- `parse_page` for invalid, blank, zero, and negative pages (minimum 1). `total_pages` is at least 1. Requested pages clamp to the last page before OFFSET.
- Compact `page_window` (first/last, nearby pages, ellipses) with Previous/Next. Links use `url_for('sales.list_sales', page=…, **filter_args)`.
- Dates must be `YYYY-MM-DD` and real calendar days. Start after end is rejected. Invalid `created_by` (non-positive, non-integer, or not a current-tenant user) is rejected and not applied. Posted filter text is kept on the form.
- List, count, and KPI share `_sale_filters`. `sale_date >= / <=` without `DATE()`. Today KPI uses `s.sale_date = CURDATE()` (same meaning for DATE). User join on list/count/KPI is `u.tenant_id = s.tenant_id`.

## Files changed

- `controllers/sales_controller.py`
- `models/sales_model.py`
- `templates/sales/sale_list.html`
- `tests/test_sales_list.py` (new)
- `docs/sales/Sales_List_Enhancement_Report.md` (new)

## Tests executed

```text
DB_HOST=127.0.0.1 DB_PORT=61064 DB_USER=db DB_PASSWORD=db DB_NAME=db
./venv/bin/python -m pytest tests/test_sales_list.py -q --tb=short
```

**Result: 4 passed in 1.33s.**

Coverage: normal pagination, invalid/zero/negative/oversized pages, empty tenant list, invalid and inverted dates, invalid and cross-tenant `created_by`, search with `&`, filter args on page URLs, KPI vs list filters, tenant isolation.
