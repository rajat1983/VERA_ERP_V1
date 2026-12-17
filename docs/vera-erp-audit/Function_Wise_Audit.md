# Function-wise Audit

Revision: `163b5a2`. Scores follow the scale in `Module_Wise_Maturity_Scorecard.md`. "Requires verification" means the code path exists and this audit did not execute it.

Priority: P0 security or data-loss, P1 launch blocker for the stated commercial ERP, P2 important gap, P3 later.

## Dashboard

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| `GET /dashboard` | Implemented | 4 | Profit uses captured cost when present and live cost otherwise. GST is not a ledger. Date filters wrap columns in `DATE()`, which is heavier than a range on the date column. | Keep the quality label. Add a link from each KPI to the matching report with the same dates. | P2 |
| Date warning and load error | Implemented | 4 | Flash only. No persistent empty-state explanation if the query fails after the flash. | Keep the generic flash. Log the exception, which the service already should. Requires verification of the service file's log line. | P3 |

## Authentication

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| `POST /login` | Implemented | 4 | Lockout is coded. This audit did not submit bad passwords. | Keep shop code + username. Add login audit review in Super Admin. | P2 |
| `POST /register` | Implemented | 3 | Joins an existing shop and waits for approval. Email delivery depends on SMTP. | Show the shop admin who must approve, without exposing other shops. | P2 |
| `POST /signup` | Implemented | 4 | Creates an active shop admin before the plan is paid. Access is then blocked by subscription status. | Keep pending-plan block. Rate-limit signup so empty shops cannot be created in bulk. | P1 |
| `POST /setup/<token>` | Implemented | 4 | Token handling is in the user model. Expiry rules were not re-read line by line. | Confirm single use and expiry in a test run before launch. | P1 |
| `GET /activate/<token>` | Implemented | 3 | GET changes account state. A mail-scanner can activate a link. | Move activation to POST, or accept GET only as a one-time token with a short life. | P2 |
| `GET /logout` | Partially implemented | 2 | Any site can request the logout URL while the browser is signed in. | Change to POST with CSRF, matching platform logout. | P0 |

## Users and roles

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| `/users` list and seats | Implemented | 4 | Three fixed roles. No field-level permissions. | Enough for retail launch. Custom roles are later. | P3 |
| Add / edit / approve / reject | Implemented | 4 | Approval mail uses the mailer. Failure behavior requires verification. | Surface a flash when mail fails and keep the user row. | P2 |
| `/profile` | Implemented | 4 | Photo upload path is guarded in `app.py` for `/static/uploads/`. | Keep tenant prefix checks. Scan file type on save. Requires verification of `utils/uploads.py`. | P2 |
| Staff and manager gates | Implemented | 4 | Staff may read financial reports and payment pages. | Decide if staff should see receivables. The code currently allows GET. | P2 |

## Shop details

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| `GET/POST /settings` | Implemented | 4 | GSTIN check is a pattern, not the checksum. One address block. | State the pattern in the form help. Checksum can wait. | P3 |

## Products

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| CRUD and view | Implemented | 4 | Delete is blocked when history exists in the model paths that were previously hardened. This audit did not re-test every delete branch. | Re-run `tests/test_products_catalogue.py` before release. | P1 |
| Masters | Implemented | 4 | Tenant-scoped names. | Keep. | P3 |
| Bulk upload | Implemented | 3 | Error report quality was not opened in this audit. | Show row-level errors and import nothing when the file is invalid. Requires verification. | P2 |
| Quick add API | Implemented | 4 | Used from purchases. CSRF applies when auth is on. | Keep tenant on the insert. | P2 |

## Services

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| CRUD | Implemented | 4 | Inactive services leave POS history. That is intended. | Keep. | P3 |
| Plan flag | Implemented | 4 | Hidden when `allow_services` is false. Direct URL is also gated by `feature_for_path`. | Keep. | P3 |

## Inventory

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| `/stock`, `/stock/low` | Implemented | 4 | Low stock includes zero quantity. | Label zero as out of stock on the low-stock page if buyers find the mix confusing. | P3 |
| `/stock/adjust` | Implemented | 4 | Adjustment, movement, and audit are written together in the model used by the stock work. Requires verification against the current function body if it has drifted. | Re-run `tests/test_inventory.py`. | P1 |
| `/stock-movements` | Implemented | 4 | Movement type names are technical (`sale` on both issue and POS restore). | Show a human label: sold, restored, purchased, adjusted. | P2 |

## Purchases and vendors

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| Purchase create, edit, view | Implemented | 4 | Edit of a received purchase must keep stock consistent. Tests exist and were not re-run. | Re-run `tests/test_purchases.py`. | P1 |
| Cancel and delete | Implemented | 3 | Admin only. Delete versus cancel is easy to confuse. | Prefer cancel. Keep delete only when no payments exist, and say so on the button. | P2 |
| Medicine batch and expiry | Partially implemented | 3 | Required on purchase for shop type `medicine`. Selling and POS do not enforce FEFO or block expired batches. | Either finish batch-level stock or stop offering medicine as a shop type. | P1 |
| Vendor CRUD and quick add | Implemented | 4 | No vendor statement PDF. Payables report exists. | A printable vendor statement is P2, not a new module. | P2 |

## Sales and POS

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| Invoice create and update | Implemented | 4 | Price override is allowed for staff. Discount and GST go through shared totals. | Keep the server as the source of tax. | P2 |
| Invoice cancel | Implemented | 4 | Restores stock. Admin only. | Record a credit note when accounting is added. | P2 |
| Sales list with POS | Implemented | 4 | Two document types in one list. | Keep the source column. | P3 |
| POS catalog and checkout | Implemented | 4 | Request id is unique per shop. Raw materials and services-as-products are excluded. Service lines are a separate catalog. | Keep. | P3 |
| POS cancel | Implemented | 3 | Stock returns. `payment_status` stays Paid. No refund row. | Document this in the shop UI. Add a refund only if finance agrees. | P1 |
| Split cash and UPI | Implemented | 4 | Tolerance is 0.05. | Keep. | P3 |
| Day session | Implemented | 3 | No closing cash count or variance. | Add a day-close count before calling POS commercially complete. | P2 |

## Customers

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| CRUD and search | Implemented | 3 | No outstanding balance on the customer page was confirmed in this read. Receivables are a report. | Show open invoices on the customer view. | P2 |
| Delete | Implemented | 3 | History protection requires verification. | Refuse delete when sales exist. | P1 |

## Payments

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| `POST /payments/add` | Implemented | 3 | Amount uses `float`. No edit or reverse of a receipt. | Use `Decimal`. Add a reversing entry instead of editing history. | P1 |
| `POST /payments/vendor` | Implemented | 3 | Same float path. | Same change. | P1 |
| Payment list | Implemented | 3 | Mixes invoice receipts, paid invoices without a receipt row, and POS. The query is long and collation-specific. | Split the screen: receipts, POS takings, vendor payments. | P2 |

## Accounting and expenses

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| Ledger, journals, GST return | Not implemented | 0 | No tables or routes. | New module. See Missing Modules. | P1 |
| Expenses | Not implemented | 0 | No tables or routes. | New module. | P1 |

## Production

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| All `/production` routes | Not working (turned off) | 1 | Flag redirects before create or cancel. Templates still exist. | Leave off. Remove the nav until stock rules are proven. The nav is already hidden when the flag is false. | P2 |

## Reports

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| Seven reports and CSV | Implemented | 4 | No charts, no saved views, no scheduled email. Range max 365 days. | Enough for operations. Analytics is a later module. | P3 |
| Receivables and payables | Implemented | 4 | Aging uses document date, not a due date. There is no due-date column. | Add optional due days on customer and vendor before promising aging. | P2 |

## Notifications

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| Template editor | Implemented | 3 | Only registration is sent. | Add plan activated, plan expiring, and payment received as explicit events. | P1 |
| Email log and resend | Implemented | 4 | Body is not stored, so old setup links cannot leak from the log. | Keep that. | P3 |
| SMTP settings | Implemented | 4 | Wrong encryption against Mailpit fails. The form allows none. | Document local versus live SMTP in the settings help. | P3 |

## Subscriptions and Super Admin

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| Shop list, create, suspend | Implemented | 4 | Overview is counts, not a revenue chart. | Add collected-versus-due from `platform_payments` before calling it a SaaS dashboard. | P2 |
| Plan edit | Implemented | 4 | Changing a plan must not rewrite a shop's purchased snapshot. Tests exist for this and were not re-run. | Re-run `tests/test_platform_plans.py`. | P1 |
| Manual activate and seats | Implemented | 4 | Depends on the operator. | Keep for shops that pay offline. | P3 |
| Razorpay order, verify, webhook | Implemented | 4 | Fulfillment trusts notes on the webhook after the signature check. | Keep signature verification. Alert when fulfill raises. | P1 |
| Expired wall | Implemented | 4 | Shop admin can pay. Staff cannot. | Keep. | P3 |

## Employees

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| List, add, edit, delete | Partially implemented | 2 | Page size 5. No phone, role, or join date. Routes are `/list` and `/add`, which do not match the rest of the URL style. | Either expand it into HR or rename the nav to "Directory" and paginate at 25. | P2 |

## Admin utilities

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| Clear transactions | Implemented | 3 | Tenant-scoped. No typed confirmation. Audit is written after the delete, so a failed audit still leaves data gone. | Require the shop code typed in. Write the audit in the same transaction, or accept that the audit can be missing. | P1 |
| Reset shop data | Implemented | 2 | Same pattern, wider delete. | Hide in production until a backup exists. | P0 |

## Legal

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| Terms, privacy, refund | Implemented | 3 | Static. Refund page does not drive POS or subscription refunds. | Align the refund page with actual POS and Razorpay behavior. | P1 |

## GenAI

| Function / page | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| `POST /genai/chat` | Partially implemented | 2 | No shop column. External web calls. No user-facing error if Ollama is down beyond an exception. | Disable the blueprint until history is tenant-scoped and prompts are not stored in the clear across shops. | P0 |
| `GET /genai/history` | Not working as a shop feature | 1 | Returns every chat row. | Same as above. | P0 |

## Cross-cutting functions

| Function | Current status | Score | Identified gap | Recommended improvement | Priority |
| --- | --- | ---: | --- | --- | --- |
| CSRF | Implemented when `VERA_AUTH` is on | 4 | Webhook and public GET activation are exceptions. Dev without auth skips checks. | Production must set `VERA_ENV=production` and `VERA_AUTH=1`. | P0 |
| Audit log | Partially implemented | 3 | Some actions are inside the business transaction (POS, shop details). Admin wipe and some older writes are after commit. | Move financial audits into the same transaction as the document. | P1 |
| Health check | Implemented | 3 | `GET /healthz` reports database up or down. No queue, disk, or mail check. | Extend before production monitoring. | P2 |
| Backup | Not implemented | 0 | No in-app backup. | Operator runbook plus a tested restore. See roadmap. | P0 |
