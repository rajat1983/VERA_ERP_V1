# Platform Plans Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 6 Dec 2026  
**Scope:** `/platform/plans`, `/platform/plans/<id>`, purchased subscription terms, Razorpay order quotes. Activation, grace, expiry, and webhook signature checks are unchanged in behaviour except that paid periods keep the quoted terms.

## Findings

1. Plan POST used `float()` on rupees and GST. Blank names, `NaN`, `Infinity`, negatives, and oversized numbers were not rejected. HTML `min`/`required` was the only guard.
2. `update_plan()` treated MariaDB `rowcount == 0` as “Plan not found,” so an unchanged save failed.
3. Prices were loaded with `|int` (rupees), dropping paise.
4. Failed validation reloaded the plan from the database, so submitted values were lost. Password-style fields are not on this form.
5. `get_for_tenant()` and `access()` joined live `subscription_plans` for `max_users` and module flags. Editing a plan immediately changed entitlements for shops already on that plan.
6. `/billing/razorpay/verify` and `fulfill()` called `quote_plan()` on the **current** catalog. A price/GST change after `create_order` could reject a genuine payment or invoice a different amount. Duplicate detection ran after the live-plan amount check, so a later price increase could break webhook retries.
7. Plan save did not write an audit row.

## Fixes

- `utils/plan_validate.py`: required name (1–80), duration 1–3650 days, included users 1–500, GST 0–100 (2 dp), non-negative rupee amounts via `Decimal`, reject NaN/Infinity/non-finite and paise above signed INT.
- `update_plan()` loads the row first, never updates `code`, commits even when no column changed.
- Form re-renders submitted values on `ValueError`; unexpected errors are logged without SQL text.
- Subscriptions store `purchased_*` terms at activate/extend/payment. `access()` / `get_for_tenant()` use `IFNULL(purchased_*, plan.*)`. Catalog edits apply at the next activate/extend (renewal), not mid-period. Pending rows stay NULL until activation.
- `platform_orders` stores the Razorpay quote. `fulfill()` invoices and snapshots that quote. Duplicate `gateway_payment_id` is checked before the amount comparison. Checkout signature and webhook HMAC are unchanged.
- Plan save writes `write_audit("UPDATE", "platform", "plan", ...)`.

## Migration (backward compatible)

Applied by existing `ensure_schema()` / `_ensure_billing()`:

| Object | Change |
| --- | --- |
| `subscriptions.purchased_max_users` | INT NULL |
| `subscriptions.purchased_duration_days` | INT NULL |
| `subscriptions.purchased_price_paise` | INT NULL |
| `subscriptions.purchased_gst_rate` | DECIMAL(5,2) NULL |
| `subscriptions.purchased_extra_user_price_paise` | INT NULL |
| `subscriptions.purchased_allow_pos` | TINYINT NULL |
| `subscriptions.purchased_allow_production` | TINYINT NULL |
| `subscriptions.purchased_allow_services` | TINYINT NULL |
| `platform_orders` | New table keyed by `gateway_order_id` |

No plan rows deleted. Historical `platform_invoices` / `platform_payments` are not rewritten.

**Follow-up (6 Dec 2026):**

| Object | Change |
| --- | --- |
| `backfill_purchased_terms()` | Idempotent `UPDATE … IFNULL(purchased_*, plan.*)` for non-pending subscriptions. Runs in `ensure_schema` and again immediately before `update_plan`. Does not overwrite populated purchased values. Pending rows stay NULL. |
| `platform_payments.subscription_applied` | TINYINT NOT NULL DEFAULT **1** so existing captured payments are treated as already applied. New inserts use `0` until activation succeeds. |

## Files changed

| File | Change |
| --- | --- |
| `utils/plan_validate.py` | Parse/validate plan form; paise conversion |
| `utils/schema.py` | Purchased columns; `platform_orders` |
| `utils/razorpay.py` | Decimal GST quote |
| `models/subscription_model.py` | Snapshot terms; safe `update_plan`; purchased-term backfill |
| `models/platform_billing_model.py` | Record/get order; quote-based `fulfill`; recoverable activation; exact amount |
| `controllers/platform_controller.py` | Validate, preserve form, audit |
| `controllers/billing_controller.py` | Persist order; verify against quote |
| `templates/platform/plan_form.html` | Form values, `step="0.01"` |
| `tests/test_platform_plans.py` | Focused regression tests |
| `docs/platform/Platform_Plans_Enhancement_Report.md` | This file |

## Test commands and results (executed)

DDEV MariaDB `127.0.0.1:61064` database `db`.

```bash
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db DB_USER=db DB_PASSWORD=db \
SECRET_KEY=ddev-local-only-not-for-production \
./venv/bin/python -m pytest tests/test_platform_plans.py tests/test_razorpay.py \
  tests/test_entitlements.py tests/test_platform_overview.py tests/test_platform_shop_create.py \
  -q --tb=short
```

**Result:** `32 passed in 10.74s`

```bash
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db DB_USER=db DB_PASSWORD=db \
SECRET_KEY=ddev-local-only-not-for-production \
./venv/bin/python -m pytest tests/test_tenant_isolation.py::test_subscription_gate \
  tests/test_tenant_isolation.py::test_payment_fulfill_idempotent tests/test_schema_versions.py \
  -q --tb=short
```

**Result:** `5 passed, 1 failed`

- Passed: `test_subscription_gate`, `test_payment_fulfill_idempotent`, and the other schema-version tests in that run except the one below.
- Failed: `tests/test_schema_versions.py::test_tenant_id_default_matches_legacy_shop` — `COLUMN_DEFAULT` is `None` vs expected `1`. Unrelated to plans; not caused by this change.

`tests/test_platform_plans.py` coverage that passed: valid update and paise; unchanged save; blank/long name; invalid duration/GST/price/users; NaN/Infinity/overflow; extra-user price; form preservation; entitlement freeze then renewal; quote/invoice GST after plan edit; duplicate payment id; CSRF and platform session.

## Follow-up fixes (6 Dec 2026)

1. **Backfill.** Existing active/grace/expired/suspended subscriptions with NULL `purchased_*` are snapshotted from their current plan row before catalog edits. Idempotent; populated purchased values are left alone.
2. **Fulfill recovery.** Invoice/payment commit with `subscription_applied=0`. `apply_paid` runs next. Failure leaves the payment and raises so Razorpay/verify can retry. A duplicate webhook with `subscription_applied=0` retries activation. If a subscription event already mentions the payment id, activation is not applied again (no double extend). `GET_LOCK` per payment id serializes concurrent deliveries. Unique `gateway_payment_id` prevents duplicate payments.
3. **Exact amount.** Stored `platform_orders.total_paise` must equal the captured amount (under and over rejected). Quote tenant must match the caller. Amount written on the payment row is the captured amount.
4. **Legacy orders.** If `platform_orders` has no row, amount is checked against the **live** `quote_plan()`. A catalog edit after that unpaid checkout can still change the expected total. Tenant is taken from the caller/notes, not a stored order. Checkout and webhook HMAC verification are unchanged.

## Follow-up test results (executed)

```bash
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db DB_USER=db DB_PASSWORD=db \
SECRET_KEY=ddev-local-only-not-for-production \
./venv/bin/python -m pytest tests/test_platform_plans.py tests/test_razorpay.py \
  tests/test_entitlements.py tests/test_tenant_isolation.py::test_payment_fulfill_idempotent \
  tests/test_tenant_isolation.py::test_subscription_gate tests/test_platform_overview.py \
  tests/test_platform_shop_create.py -q --tb=short
```

**Result:** `39 passed in 18.42s`

New coverage: NULL purchased backfill; backfill does not overwrite 9 seats; entitlements after catalog edit; payment stored when `apply_paid` fails; webhook-style retry activates once; concurrent fulfill one invoice/payment; exact amount; under/over rejected; cross-tenant order rejected.

## Remaining risks

- Legacy checkouts without `platform_orders` still quote the **live** plan. Documented; new checkouts persist a quote.
- Super Admin “Activate / paid” without Razorpay snapshots **current** catalog terms (renewal).
- Shop-level `subscriptions.extra_user_price_paise` override still wins over purchased extra-user list price.
- Razorpay can still create a gateway order if `record_order` fails afterwards; checkout then returns 400 so the shop cannot pay an unquoted order.
- `GET_LOCK` timeout (10s) returns a retry error rather than inserting a second payment.
- Historical `platform_payments.subscription_applied` defaults to 1 so old rows are not re-activated on webhook replay.
- Duplicate/recovery used to skip identity checks: a captured `gateway_payment_id` could be replayed for another shop, order, or amount, including via `IntegrityError` recovery. Activation events used `notes LIKE '%' + payment_id[-80:]`, so overlapping suffixes (e.g. `pay_sfx_1` vs `pay_sfx_11`) could share an event.

## Payment identity follow-up (6 Dec 2026)

1. **Bind duplicates to the original capture.** Before returning a duplicate result or recovering activation, `fulfill()` compares the stored payment to the incoming tenant, `gateway_order_id`, `amount_paise`, and the linked invoice’s tenant/plan/total vs the stored quote. Mismatches raise `ValueError` and never call `apply_paid`. The same helper runs on the early existing-row path, invoice-allocation recovery, and the outer `IntegrityError` path.
2. **Exact activation-event match.** `subscription_events.payment_ref VARCHAR(80)` plus index `(tenant_id, payment_ref)`. New activate/extend rows from paid fulfill store the payment id. Lookup is `payment_ref = payment_id` or, for historical rows, `payment_ref IS NULL AND notes IN (...)` exact equality. Suffix overlap no longer matches.

Purchased-term backfill, Razorpay HMAC, exact order amount, duration/renewal/entitlements, historical invoice/payment amounts, tenant isolation, and CSRF are unchanged.

## Payment identity test results (executed)

```bash
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db DB_USER=db DB_PASSWORD=db \
SECRET_KEY=ddev-local-only-not-for-production \
./venv/bin/python -m pytest tests/test_platform_plans.py tests/test_razorpay.py \
  tests/test_entitlements.py tests/test_tenant_isolation.py::test_payment_fulfill_idempotent \
  tests/test_tenant_isolation.py::test_subscription_gate tests/test_platform_overview.py \
  tests/test_platform_shop_create.py -q --tb=short
```

**Result:** `46 passed in 16.10s`

New coverage: payment id reused with another tenant; reused with another order; stored amount mismatch; unapplied recovery cannot activate another tenant; `IntegrityError` recovery validates identity; overlapping payment-id suffixes do not share an activation event; legitimate duplicate webhook still activates once. Concurrent fulfill and apply_paid recovery tests still passed.
