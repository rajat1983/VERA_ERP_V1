# Business Logic Audit

Revision: `163b5a2`. Rules below were read from models and controllers. They were not replayed against a database in this audit.

## Document lifecycle

| Document | Create | Money | Stock | Cancel | Gap |
| --- | --- | --- | --- | --- | --- |
| Sales invoice | `models/sales_model.py` `create_sale` | Shared totals helper. Discount cannot be assumed from the client alone; tests assert server prices on POS and sales. | Decremented on confirm. Insufficient stock rolls the sale back in the tested design. | `cancel_sale` restores stock. Admin only. | No credit note. Edit exists (`update_sale`) and must keep stock aligned. Tests exist and were not re-run. |
| POS bill | `models/pos_model.py` `complete_sale` | Cash and UPI take the grand total. Split must match within 0.05. GST and discount use `utils/totals.py`. | Product lines only. Services do not move stock. Raw types cannot be sold. | `cancel_pos_sale` restores product stock, sets `sale_status` to Cancelled, leaves `payment_status` as Paid and keeps `pos_payments`. | No refund. A lost HTTP response with the same request id returns the original bill. |
| Purchase | `models/purchase_model.py` | Vendor bill totals. | Receipt increases stock. | Cancel path in `models/purchase_cancel.py`. | Medicine batch is captured. It is not a batch balance that POS can consume. |
| Customer payment | `models/payment_model.py` `add_payment` | Rejects cancelled sales and amounts above the invoice by 0.01. Sets Paid or Partial. | None. | No reverse document. | `float` math. |
| Vendor payment | `add_vendor_payment` | Same pattern on purchases. | None. | No reverse document. | `float` math. |
| Stock adjustment | Inventory model | Not a money document. | Writes quantity and a movement. | No documented undo except another adjustment. | Movement labels are technical. |
| Subscription payment | `models/platform_billing_model.py` | Paise integers and GST on the plan. Duplicate Razorpay payment does not extend twice when fulfillment marks the duplicate. | None. | No self-serve refund. | Offline activation remains a manual status change. |

## What the numbers mean

Dashboard sales add invoice totals and POS totals and exclude cancelled rows (`models/dashboard_model.py`). Gross profit subtracts discount allocated by line share and a unit cost. If `unit_cost_origin` is not `captured`, the profit is labelled estimated. That is an honest operational margin, not a profit-and-loss account. Tax collected is not separated into a GST payable account.

Receivables in reports are confirmed sales where paid is below total. POS is not a receivable because POS checkout records the bill as paid. Payables use purchase balance. Aging buckets use the document date because there is no due-date column (`models/report_model.py` as reviewed in the reports work).

## Shop type

`utils/shop_type.py` defines medicine, grocery, bookstore, and general. Only medicine changes a rule: purchases require batch and expiry. Grocery and bookstore do not change tax, units, or POS. Selling the four labels as different products overstates the difference.

## Multi-shop rules that already exist

- Business queries that were read take `tenant_id` from the session (`utils/tenant.py`), not from the form.
- A shop user whose row no longer matches the session tenant is signed out (`app.py` `_shop_session_ok`).
- Plan status blocks writes and redirects to `/billing/expired` when access is not allowed.
- Seats stop new users at `max_users`.
- POS request ids are unique per shop, so two shops can reuse the same client token.

## Cancelled POS money

Cancellation is a stock and status action. The cash or UPI lines remain. Reports that exclude cancelled POS (sales report and payment report, from the report model rules) will drop those takings from operational sales. The cash was still collected unless someone refunds it outside the system. The legal refund page must not promise an in-app refund.

## Employees and production

Employees do not affect pay, attendance, or user accounts. Production cannot create a batch while the flag is false, so it cannot currently distort stock.

## Duplication and idempotency

| Risk | Current behavior |
| --- | --- |
| Double POS click or lost response | Same `checkout_request_id` returns one bill. |
| Double invoice save | No client idempotency key was found on `create_sale`. A double POST can create two invoices. |
| Double payment POST | No idempotency key. A double submit can record two receipts if both fit under the total. |
| Razorpay replay | Fulfillment returns a duplicate result. |

Invoice and payment idempotency is the largest business-logic hole inside modules that otherwise score well.
