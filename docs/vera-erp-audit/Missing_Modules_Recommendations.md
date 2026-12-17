# Missing Modules and Recommendations

Revision: `163b5a2`. Items already present are listed so they are not built again.

## Already present — do not duplicate

| Requested area | What exists |
| --- | --- |
| Super Admin | `/platform` overview, shops, plans, settings, profile |
| Tenant / shop management | `tenants`, signup, shop create, suspend, shop type |
| Subscription and billing | Plans, grace, expiry wall, seats, Razorpay, platform invoices |
| Payment gateway | Razorpay for subscriptions only. Not for shop POS. |
| Notification management | Templates, SMTP, log, resend. One live event. |
| Audit trail | `audit_log` and `write_audit` / `write_audit_on_cursor` |
| Reports | Seven operational reports and CSV |
| Shop profile | `/settings` |
| Legal pages | Terms, privacy, refund text |

## Missing or too thin

| Module | Class | Why | Depends on |
| --- | --- | --- | --- |
| General ledger | Essential for an ERP label. Optional if the product is sold only as retail POS. | Invoices, POS, purchases, and payments never become debits and credits. | Stable document totals. |
| Expenses | Essential for ERP. Required for retail launch if shops ask where rent and wages go. | No table and no route. | Ledger, or a simple cash book first. |
| GST working papers | Required for commercial launch in India | Tax is calculated on documents and not filed. GSTIN is stored on the shop. | Ledger or at least output and input tax totals by rate. |
| Credit and debit notes | Required for commercial launch | Cancel restores stock and does not explain the money. | Sales and purchase cancel. |
| Backup and restore | Essential for MVP of a hosted SaaS | Admin reset is irreversible in the app. | Host access. Not a tenant screen at first. |
| System monitoring | Required for commercial launch | Only `/healthz`. | Process manager and log shipping. |
| Opening stock and master import | Required for commercial launch | Product bulk upload exists. Customers, vendors, and opening balances do not have a matched importer. | Product bulk-upload patterns. |
| Dunning and lifecycle mail | Required for commercial launch | Registration mail exists. Expiry and payment receipts are not a live event set. | Notification engine. |
| Day close for POS | Recommended enhancement | Session start exists. Counted cash does not. | POS sessions. |
| Batch and expiry stock | Required only if medicine shops are sold | Purchase fields exist. Sale does not consume a batch. | New `product_batches` or equivalent. Do not fake this with the current column. |
| Payroll and attendance | Future | Employees are a directory. | Users can stay separate. |
| Multi-branch | Future | Would touch every stock and money table. | Explicit product decision. |
| Customer tickets | Future | No support desk. | Not required to bill a shop. |
| E-invoice and e-way | Future for small retail. Required later for larger GST taxpayers. | No IRN fields were found. | GST totals. |
| Manufacturing | Future | Routes exist and are off. | Bill of materials and stock proof. |
| In-app subscription refunds | Future | Webhook and fulfill exist. Refund API was not found. | Razorpay refund API and the legal page. |
| Analytics warehouse | Future | Operational reports are enough for the current shops. | — |

## GenAI

Do not add an AI module. The current one should be removed from the running app or rebuilt with a tenant key. It is not a missing feature.

## Suggested first finance slice

If the business wants "ERP" rather than "retail POS":

1. Expense header and lines with tax rate, paid-from (cash or bank), and tenant id.
2. A tax summary report by rate for sales, POS, purchases, and expenses.
3. Credit note that references a cancelled or reduced invoice and posts stock only when goods return.

That slice is smaller than a full ledger and answers the questions shop owners ask first. A full chart of accounts can follow.
