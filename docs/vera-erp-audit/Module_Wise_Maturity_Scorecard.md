# Module-wise Maturity Scorecard

Revision: `163b5a2`. Audit date: 17 December 2026.

## Scale

| Score | Maturity | How it was awarded |
| --- | --- | --- |
| 0 | Not available | No route and no table. |
| 1 | Initial | File or screen exists and the user cannot complete the job, or a flag turns it off. |
| 2 | Basic | A narrow path works and important rules are missing. |
| 3 | Functional | The main job works and a named gap remains. |
| 4 | Advanced | Main job, tenant scope, and validation are in the registered code, with tests in the repo. |
| 5 | Commercial ready | Would be awarded only with a re-run test suite, a browser pass, and no open P0 in that module. None of those conditions were met in this audit, so no module is a 5. |

## Method

Each module has four scores from the code that was read:

- Functional: can a shop finish the job the menu promises?
- UI/UX: is there a dedicated screen consistent with `templates/base.html`? Browser layout was not measured, so UI scores stay at 3 when the screen exists and uses the shared shell, and lower when the screen is sparse or legacy.
- Business logic: are money, stock, and status rules in the model rather than only in the template?
- Security: tenant filter, role check, and CSRF on the write path. A known cross-shop read drops the score.

Module overall = (Functional + UI/UX + Business logic + Security) / 4, shown to one decimal.

A 4 means "strong in code, not certified in this audit." Tests cited elsewhere were not executed on this date.

## Scorecard

| Module | Functional | UI/UX | Business logic | Security | Overall |
| --- | ---: | ---: | ---: | ---: | ---: |
| Dashboard | 4 | 3 | 4 | 4 | 3.8 |
| Authentication | 4 | 3 | 4 | 4 | 3.8 |
| Users and roles | 4 | 3 | 4 | 4 | 3.8 |
| Shop details | 4 | 3 | 4 | 4 | 3.8 |
| Products | 4 | 3 | 4 | 4 | 3.8 |
| Services | 4 | 3 | 4 | 4 | 3.8 |
| Inventory | 4 | 3 | 4 | 4 | 3.8 |
| Purchases | 4 | 3 | 4 | 4 | 3.8 |
| Vendors | 4 | 3 | 3 | 4 | 3.5 |
| Sales | 4 | 3 | 4 | 4 | 3.8 |
| Point of Sale | 4 | 4 | 4 | 4 | 4.0 |
| Customers | 3 | 3 | 3 | 4 | 3.3 |
| Payments | 3 | 3 | 3 | 4 | 3.3 |
| Accounting | 0 | 0 | 0 | 0 | 0.0 |
| Expenses | 0 | 0 | 0 | 0 | 0.0 |
| Production | 1 | 2 | 1 | 3 | 1.8 |
| Reports | 4 | 3 | 4 | 4 | 3.8 |
| Notifications | 3 | 3 | 3 | 4 | 3.3 |
| Subscriptions | 4 | 3 | 4 | 4 | 3.8 |
| Super Admin | 4 | 3 | 4 | 4 | 3.8 |
| Employees | 2 | 2 | 2 | 3 | 2.3 |
| Admin utilities | 3 | 2 | 2 | 3 | 2.5 |
| Legal pages | 3 | 3 | 2 | 3 | 2.8 |
| GenAI chat | 2 | 2 | 1 | 1 | 1.5 |

POS UI is 4 because `templates/pos/index.html` and `static/js/pos.js` are a dedicated register, not only a Bootstrap form. That score is still not a visual certification.

Authentication security stays 4, not 5, because logout is GET. The rest of the login design is the strongest auth in the app. GenAI security is 1 because history is global.

Production security is 3 because the flag blocks use, while the underlying models were not re-audited as live paths.

## Dimension averages

Twenty-four rows in the scorecard. Each percent is the column sum divided by 24, then divided by 5.

| Dimension | How the sum is built | Sum | Mean | Percent of 5 |
| --- | --- | ---: | ---: | ---: |
| Functional | 14 modules at 4, five at 3 (customers, payments, notifications, legal, admin utilities), two at 2 (employees, GenAI), production at 1, accounting and expenses at 0 | 76 | 3.17 | 63% |
| UI/UX | 17 modules at 3, POS at 4, four at 2 (production, employees, admin utilities, GenAI), accounting and expenses at 0 | 63 | 2.63 | 53% |
| Business logic | 13 modules at 4, four at 3 (vendors, customers, payments, notifications), three at 2 (employees, admin utilities, legal), two at 1 (production, GenAI), two at 0 | 72 | 3.00 | 60% |
| Security | 17 modules at 4, four at 3 (production, employees, admin utilities, legal), GenAI at 1, accounting and expenses at 0 | 81 | 3.38 | 68% |
| Module overall | 12 modules at 3.8, vendors 3.5, POS 4.0, three at 3.3, legal 2.8, admin 2.5, employees 2.3, production 1.8, GenAI 1.5, two at 0 | 73.9 | 3.08 | 62% |

Check on the overall sum: (12 × 3.8) + 3.5 + 4.0 + (3 × 3.3) + 2.8 + 2.5 + 2.3 + 1.8 + 1.5 = 45.6 + 3.5 + 4.0 + 9.9 + 2.8 + 2.5 + 2.3 + 1.8 + 1.5 = 73.9.

- Catalog maturity, all 24 rows: 73.9 / 24 / 5 = **62%**.
- Maturity of modules that exist, dropping accounting and expenses: 73.9 / 22 / 5 = **67%**.

## Reading the numbers

Strongest overall: Point of Sale at 4.0, then the retail and platform modules tied at 3.8.

Weakest: accounting and expenses at 0, GenAI at 1.5, production at 1.8, employees at 2.3.

No score is 5. A 5 would need this audit's tests re-run, a signed-in browser pass, and no open P0 in that module. POS is the closest and still has no cash-up and no refund document.

UI at 53% means screens exist inside one shell. It does not mean the product has been checked on a phone in this audit. `templates/base.html` has a desktop sidebar and a mobile offcanvas, which is the evidence for a responsive structure.

Let me fix with StrReplace.