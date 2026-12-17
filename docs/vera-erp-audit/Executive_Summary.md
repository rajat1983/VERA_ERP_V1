# VERA ERP — Executive Summary

Audit date: 17 December 2026  
Revision inspected: `163b5a2` on branch `VERA_ERP_V5`  
Method: static review of the application that `app.py` actually registers. The `python-mysql-ddev/` tree is a legacy copy and is not the running app.  
This audit did not change code or data, did not query the live database, did not re-run the test suite, and did not walk the UI in a browser.

## Where the product stands

VERA ERP is a multi-shop retail operations system with a separate Super Admin platform. A shop can maintain products, services, stock, vendors, purchases, customers, invoices, POS bills, payments, and operational reports. Super Admin can create shops, assign plans, suspend a shop, sell extra seats, take Razorpay payments when keys are configured, and send one live email event when a shop is registered.

It is not yet a full commercial ERP. There is no general ledger, no expense book, no GST return, no payroll, and no backup or monitoring product. Production is switched off in code. The medicine shop type only adds batch and expiry on purchases. A GenAI chat route stores history without a shop id.

## Answers

### 1. What is working correctly?

These areas are implemented in the registered controllers and models, with tenant filters on the business queries that were read, and with automated tests already in the repository (those tests were not re-run for this audit):

- Shop login by shop code, username, and password, with failed-attempt lockout, idle timeout, and a session that is dropped when the user or shop is no longer allowed (`controllers/auth_controller.py`, `app.py`).
- Public signup creates a shop and a pending subscription. ERP use stays blocked until the plan allows access (`controllers/auth_controller.py`, `models/subscription_model.py`).
- Roles `admin`, `manager`, and `staff`, with server-side path checks (`utils/permissions.py`). User seats follow the plan (`models/user_model.py`).
- Shop details are validated and saved for the signed-in shop only (`models/company_model.py`).
- Products, masters, bulk upload, and services (`controllers/product_controller.py`, `controllers/service_controller.py`).
- Stock list, low stock, adjustments, and movements (`controllers/inventory_controller.py`).
- Purchases, including medicine batch and expiry when the shop type requires it (`controllers/purchase_controller.py`).
- Sales invoices with stock checks, cancellation, and POS bills in the same sales list (`controllers/sales_controller.py`).
- POS checkout with a shop-scoped request id, so a repeated checkout does not create a second bill (`models/pos_model.py`).
- Customer and vendor payments that refuse cancelled documents and overpayment (`models/payment_model.py`).
- Reports for sales, purchases, stock, low stock, payments, receivables, and payables, with tenant joins and CSV formula handling (`models/report_model.py`).
- Super Admin shops, plans, subscription actions, and email log (`controllers/platform_controller.py`, `controllers/notification_controller.py`).
- Razorpay order, signature check, webhook signature check, and duplicate fulfillment (`controllers/billing_controller.py`).

### 2. What is partially implemented?

- Dashboard profit is useful, and it labels estimated cost when a line has no captured unit cost (`models/dashboard_model.py`). It is an operational view, not accounts.
- Payments cover invoice and purchase balances. POS takings are stored on the bill and are not a refundable ledger.
- Notifications have templates, a delivery log, and resend for failed mail. Only `SHOP_REGISTERED` is live (`services/notifications/engine.py`).
- Employees are a name-and-email directory (`controllers/employee_controller.py`). There is no attendance or payroll.
- Shop type `medicine` changes purchase entry. It does not add dispensing, schedules, or expiry-led selling.
- Legal pages exist. They are static content, not a compliance workflow.
- Billing works when Razorpay is configured. Without keys, Super Admin still activates plans by hand.

### 3. What is broken or incomplete?

- Production routes redirect away because `PRODUCTION_ENABLED = False` (`utils/entitlements.py`, `controllers/production_controller.py`).
- Accounting and expenses do not exist as modules.
- `/genai` chat writes `ai_chat_history` with no `tenant_id` and reads every row (`genai/controllers/ai_controller.py`). Any manager or admin who can open it can read other shops' prompts if the table has rows.
- Shop logout is a GET (`controllers/auth_controller.py`). A third-party page can log a signed-in browser out.
- Payment amounts are handled as `float` (`models/payment_model.py`), which is weaker than the `Decimal` path used for POS and sales totals.
- Admin utilities can delete the current shop's transactions or master data. The delete is tenant-scoped (`models/admin_model.py`). The only guard is a browser confirm.
- Cancelled POS bills restore stock and leave the original payment rows in place. There is no refund document.

### 4. Which modules need enhancement?

Immediate: GenAI isolation or removal from the shop menu path, logout method, payment decimals, and a safer admin wipe. Next: notifications beyond one event, employee depth or removal from the main nav, medicine expiry through to sale, and POS refunds if the business requires them. Production should stay off until its tables and stock rules are finished.

### 5. Which new modules must be developed?

Essential before calling this a commercial ERP: general ledger and expenses, GST working papers, backup and restore, and operational monitoring. Required for a retail SaaS launch that stops short of full accounting: a clearer subscription dunning trail and import/export for opening stock. Future: multi-branch, payroll, ticketing, e-invoice, and a real manufacturing module.

### 6. What is the maturity score of each module?

Scores are 0–5. Module overall is the average of functional, UI/UX, business logic, and security. Evidence and the arithmetic are in `Module_Wise_Maturity_Scorecard.md`.

| Module | Overall |
| --- | ---: |
| Point of Sale | 4.0 |
| Dashboard, authentication, users, shop details, products, services, inventory, purchases, sales, reports, subscriptions, Super Admin | 3.8 |
| Vendors | 3.5 |
| Customers, payments, notifications | 3.3 |
| Legal pages | 2.8 |
| Admin utilities | 2.5 |
| Employees | 2.3 |
| Production | 1.8 |
| GenAI chat | 1.5 |
| Accounting, expenses | 0.0 |

### 7. What is the overall commercial readiness score?

- Maturity of modules that exist: **67%** (73.9 / 22 modules / 5).
- Maturity of the commercial catalog, counting accounting and expenses as zero: **62%** (73.9 / 24 / 5).
- Commercial launch readiness: **54%**.

The 54% figure starts from the 62% catalog score and subtracts gaps that a paying customer would hit before go-live: no backup product, no GST return, production and pharmacy depth still unfinished, and this audit did not re-run tests or certify screens in a browser. The subtraction is documented in `Commercial_Readiness_Assessment.md`. It is a judgment on top of the code scores, not a measured uptime number.

### 8. What should be developed first, and why?

1. Close the GenAI data leak or disable the route, and change shop logout to POST. These are security defects in code that is already reachable.
2. Keep the retail loop stable: POS, sales, purchases, stock, and reports. Do not rebuild multi-tenant support. It already exists.
3. Decide whether admin data wipe stays in the shop UI.
4. Add the finance layer the product name implies: expenses and a ledger that ties invoices, POS, purchases, and payments.
5. Extend notifications and dunning only after the money documents are trustworthy.
6. Turn production on only after its stock movements match purchases and sales.

Do not start that development until these findings are reviewed.

## How to read the rest

| Document | Contents |
| --- | --- |
| `Complete_Module_Inventory.md` | Routes, models, tables |
| `Function_Wise_Audit.md` | Function status, score, gap, priority |
| `Module_Wise_Maturity_Scorecard.md` | Scoring method and numbers |
| `UI_UX_Audit.md` | Screen and design findings |
| `Business_Logic_Audit.md` | Money, stock, and document rules |
| `Security_Audit.md` | Confirmed issues and residual risks |
| `Database_Architecture_Audit.md` | Tables and relationship gaps |
| `Missing_Modules_Recommendations.md` | What to add, and what not to duplicate |
| `Enhancement_Roadmap.md` | Sequenced work |
| `Commercial_Readiness_Assessment.md` | Launch judgment |
