# Enhancement Roadmap

Revision: `163b5a2`. Sequence follows dependencies. Phases 2 and 3 in a greenfield SaaS plan are largely already built. Doing them again would throw away working tenant, plan, and shop-admin code.

## Phase 1 — Critical fixes and stabilization

Goal: stop data leaks and irreversible mistakes. No new modules.

| Item | Priority | Complexity | Depends on |
| --- | --- | --- | --- |
| Disable `/genai` or store chat with `tenant_id` and authorize the read | P0 | Low | None |
| Shop logout becomes POST plus CSRF | P0 | Low | `templates/base.html` link |
| Gate or remove `/admin/reset-database` until backups exist | P0 | Low | Operator decision |
| Typed confirm on clear-transactions | P1 | Low | Admin page |
| Re-run the existing suite on the test database and file the failures | P1 | Medium | DDEV MariaDB `db`, never production |
| Browser pass of POS, sales, purchase, billing, and platform shop create | P1 | Medium | A test shop |
| `Decimal` for customer and vendor payments | P1 | Medium | `models/payment_model.py` |
| Idempotency key for invoice save and payment post | P1 | Medium | Same pattern as POS `checkout_request_id` |

Do not change GST math, bill numbers, or tenant filters while doing this.

## Phase 2 — Multi-tenant architecture

Status: **already in place** for a single stock pool per shop.

Keep `tenant_id`, session binding, and unique keys that include the tenant. Remaining work is hardening, not a rewrite:

| Item | Priority | Complexity | Depends on |
| --- | --- | --- | --- |
| Confirm every unique index the schema helper may have skipped | P1 | Low | Read startup logs |
| Add `tenant_id` to any child row the admin wipe currently skips | P1 | Medium | Schema review |
| Signup rate limit | P1 | Low | Auth |
| Decide that branches are out of scope for this phase | P3 | — | Product |

## Phase 3 — Super Admin and shop management

Status: **already in place** at `/platform`.

| Item | Priority | Complexity | Depends on |
| --- | --- | --- | --- |
| Show subscription cash collected next to shop counts | P2 | Medium | `platform_payments` |
| Keep manual activation for offline payers | P3 | — | Current subscription POST |
| Align the public refund page with real cancel behavior | P1 | Low | Legal copy |

## Phase 4 — Subscription, billing, and payments

Status: Razorpay path exists. Lifecycle mail does not.

| Item | Priority | Complexity | Depends on |
| --- | --- | --- | --- |
| Live events: plan activated, expiring in 7 days, payment received | P1 | Medium | Notification engine |
| Alert when webhook fulfill fails | P1 | Low | Logging |
| Refund API only if finance will support it | P3 | High | Legal page and Razorpay |

Shop POS should keep recording cash and UPI locally. Do not force every counter sale through Razorpay.

## Phase 5 — Existing ERP module enhancements

| Item | Priority | Complexity | Depends on |
| --- | --- | --- | --- |
| Customer view shows open invoices | P2 | Medium | Sales list query |
| Payment page split into receipts, POS, vendors | P2 | Low | Template only |
| Employee directory pagination and honest nav label, or hide it | P2 | Low | None |
| POS day close: opening float, counted cash, variance | P2 | Medium | `pos_sessions` |
| Stock movement labels | P2 | Low | Inventory template |
| Due days on customer and vendor, then aging | P2 | Medium | Reports |
| Medicine: either batch balances through to sale, or drop the shop type from signup | P1 | High | New batch table if you keep it |

Leave production disabled.

## Phase 6 — Advanced features and commercial surface

| Item | Priority | Complexity | Depends on |
| --- | --- | --- | --- |
| Expenses | P1 | Medium | Tenant pattern from purchases |
| Output and input tax summary | P1 | Medium | Sales, POS, purchases, expenses |
| Credit notes | P1 | High | Cancel flows |
| Master import for customers, vendors, opening stock | P1 | Medium | Product bulk upload |
| Full ledger | P2 | High | The three items above |
| Payroll, branches, tickets, e-invoice, manufacturing | P3 | High | Explicit scope |

## Phase 7 — Security, performance, and production testing

| Item | Priority | Complexity | Depends on |
| --- | --- | --- | --- |
| Restore drill from a database dump | P0 | Medium | Host backups |
| `SESSION` cookie `Secure` on HTTPS | P0 | Low | Environment |
| Dashboard queries without `DATE()` wrappers | P2 | Low | Indexes already added for reports |
| Load check on sales list and payment list | P2 | Medium | A shop with realistic volume |
| Penetration pass focused on IDOR and file upload | P1 | Medium | Phase 1 fixes |

## Why this order

GenAI and reset can hurt a shop that already uses the product. Tenant and Super Admin work is done, so the next business value is trustworthy money (idempotent invoices, decimal payments, tax summary, expenses), not another admin shell. Production and branches multiply stock bugs if they start before the single-shop stock path is re-tested.
