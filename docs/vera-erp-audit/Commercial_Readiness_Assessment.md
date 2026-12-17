# Commercial Readiness Assessment

Revision: Phase 4 launch gate. Date: 17 December 2026.

## Verdict

VERA ERP can be piloted as a **single-shop retail operations** product: catalog, stock, purchase, invoice, POS, expenses, credit notes, a tax summary, and a Super Admin who turns plans on. It should not be marketed as a finished commercial ERP, a pharmacy system, or a manufacturing system.

**Commercial launch readiness: 57%.**

This is not the 98% retail-SaaS bar. That bar needs the signed-in screens walked in a browser and a scheduled nightly dump. The restore drill ran once. The browser walk did not.

## How 57% is calculated

Start from catalog maturity in `Module_Wise_Maturity_Scorecard.md`: **62%** (73.9 points across 24 modules, divided by 24, divided by 5). The scorecard itself was not re-rated module by module.

Subtract the gaps that remain after Phase 4:

| Adjustment | Points | Reason |
| --- | ---: | --- |
| Tests re-run on database `db`; signed-in screens not walked | −1 | Phase 4, reports, dashboard, notifications, sales, and POS passed in pytest. The live site was not confirmed in a browser. |
| Restore drill passed once; no nightly schedule is installed | −1 | `scripts/backup_restore_drill.py` copied `db` into `vera_restore_drill`, checked the table count, and dropped that schema. It refuses `vera_erp`. Nothing installs a cron job. |
| Tax summary and credit notes exist; a filed return does not | −1 | Output, input, expense, and credit-note tax are on one report. E-invoice and a filed GST return are still out. |
| Production off and medicine stays off public signup | −2 | Shop-type labels still promise more than the rules do. Medicine batch-through-sale is not built. |

62 − 1 − 1 − 1 − 2 = **57%**. Use **57%** as the launch figure and **62%** as the unchanged code-catalog figure. Do not quote either as uptime.

Weighted cross-check, using the module overalls:

| Weight | Slice | Mean overall | Slice as % of 5 | Contribution |
| --- | --- | ---: | ---: | ---: |
| 35% | Products, services, inventory, purchases, sales, POS, customers, vendors | (3.8+3.8+3.8+3.8+3.8+4.0+3.3+3.5) / 8 = 3.725 | 75% | 26.1 |
| 25% | Auth, users, shop details, Super Admin, subscriptions, notifications | (3.8+3.8+3.8+3.8+3.8+3.3) / 6 = 3.717 | 74% | 18.6 |
| 20% | Payments, reports, accounting, expenses | (3.3+3.8+0+0) / 4 = 1.775 | 36% | 7.1 |
| 10% | UI column mean 2.63 | 2.63 | 53% | 5.3 |
| 10% | Security column mean 3.38 | 3.38 | 68% | 6.8 |

Sum of contributions = 26.1 + 18.6 + 7.1 + 5.3 + 6.8 = **63.9%** on the old scorecard, where expenses and accounting were both 0. Expenses now have a header, lines, tax, and cash or bank. Accounting is still absent, so that 20% slice is no longer a fair zero, and it is also not re-scored here. The published launch number stays the pessimistic subtraction: **57%**.

## Ready for a paid pilot

- A shop can be created by Super Admin or public signup and kept out of the app until the plan is active.
- Staff, manager, and admin permissions are enforced on the server.
- POS will not double-bill the same checkout request.
- Reports stay inside the signed-in shop.
- Subscription payment can be collected with Razorpay when keys exist, and activated by hand when they do not.

## Not ready for an open commercial launch

- There is still no general ledger.
- A filed GST return and e-invoice are not built.
- The restore drill is a script that passed once. It is not a scheduled nightly job.
- `/healthz` reports database, mail, and disk. Mail being down does not fail the check. A signed-in browser pass of expenses and credit notes was not done.
- Medicine and production labels are ahead of the software. Production stays off. Medicine stays off public signup.

## Strongest modules

Point of Sale (4.0). Then dashboard, authentication, users, shop details, products, services, inventory, purchases, sales, reports, subscriptions, and Super Admin (3.8).

## Weakest modules

Accounting (still no ledger). Production (1.8). Employees (2.3). Admin utilities (2.5). Expenses are no longer absent: a shop can record cash or bank lines with tax, and that tax appears on the tax summary.

## Launch recommendation

Pilot with a few shops that need retail stock, billing, expenses, and credit notes. Super Admin stays with the owner. GenAI stays unregistered. Production stays off. Call the product a retail SaaS, not a full ERP. Payroll, branches, manufacturing, e-invoice, and a full ledger stay out of this score.

## What the Phase 4 tests covered

Run on DDEV MariaDB database `db` on 17 December 2026:

- `tests/test_phase4_launch.py`: expense tax on the tax summary, staff blocked from posting an expense, credit note reduces customer due to the same figure as the receivables report, a second credit does not restore stock again, a replay of the same request does not create a second note, `/healthz` stays ok when mail is down and returns 503 when disk is low, restore drill table count matched and `vera_restore_drill` was dropped.
- `tests/test_reports.py`, `tests/test_dashboard.py`, `tests/test_notifications.py`, `tests/test_sales.py`, `tests/test_pos.py`: 68 passed after the due and tax changes.
