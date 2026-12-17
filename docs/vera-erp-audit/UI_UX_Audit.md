# UI/UX Audit

Revision: `163b5a2`. Screens were read from templates. They were not clicked in a browser during this audit, so spacing, contrast, and mobile overflow are **requires verification**.

## What is consistent

`templates/base.html` is the shop shell: sidebar from the `lg` breakpoint, offcanvas below it, skip link, flash alerts, user name, and logout. Bootstrap 5.3 and Bootstrap Icons are loaded from a CDN. Shop pages that extend `base.html` share that chrome. Platform pages extend `templates/platform/layout.html`. Auth pages extend `templates/auth/layout.html`.

POS is the only shop workflow with its own layout density: `templates/pos/index.html`, `static/css/vera-pos.css`, and `static/js/pos.js`. The script keeps a checkout request id across a failed connection and ignores an older catalog response when a newer search has started.

## Findings

| Screen | Evidence | Gap | Change | Priority |
| --- | --- | --- | --- | --- |
| Shop nav | `templates/base.html` | Employees sit under People with no hint that payroll is absent. Production is hidden while the flag is off, which is correct. | Rename Employees to Directory until HR exists. | P2 |
| Dashboard | `templates/dashboard.html`, `static/css/vera-dashboard.css` | The page explains document dates versus payment dates, shows a prior-period delta, and loads `vendor/chart.umd.min.js`. KPI cards were not confirmed to link into `/reports`. | Add report links that keep the same from/to dates. Chart rendering was not executed in a browser. | P2 |
| Sales and purchases | `templates/sales/`, `templates/purchases/` | Document screens are the operational core and already have list, form, and view templates. | Do not restyle them in the stabilization phase. | P3 |
| Payments | `templates/payments/list.html` | One page mixes customer receipts, POS, and vendor payments. | Three headings or tabs, same data. | P2 |
| Customer and vendor | `templates/customer/`, `templates/vendor/` | Master data forms. Open balance is not confirmed on the view templates in this pass. | Show open documents on the view page. | P2 |
| Employees | `templates/index.html`, `add.html`, `edit.html` | Legacy names. List route is `/list`. Page size is 5 in the controller. | Use the same page header and a page size of 25, or remove the item from the main nav. | P2 |
| Admin utilities | `templates/admin/utilities.html` | Copy correctly says the action hits this shop only. Confirm is a JavaScript `confirm`. | Ask the user to type the shop code. | P1 |
| Billing | `templates/billing/status.html`, `expired.html` | Shop admin sees plans and invoices. | State whether Razorpay is configured, which the controller already passes as `razorpay_ready`. | P3 |
| Platform home | `templates/platform/home.html` | Counts for shops and subscription status. No revenue. | Add collected amount from platform payments when that report is trusted. | P2 |
| Email log | `templates/platform/notifications/history.html` | Status filters and resend for failed mail. | Keep the body out of the page. | P3 |
| Legal refund | `templates/legal/refund.html` | A public policy page. It can disagree with POS, which does not refund. | Rewrite the page to match the product: subscription refunds via the operator, POS cancellation restores stock and keeps the payment. | P1 |
| Errors | `templates/errors/403_bounce.html` | Permission denial is a page, not a raw stack. | Keep. | P3 |
| GenAI | `genai/templates/ai_chat.html` | Not in the shop nav. Still a URL. | Remove the link and the route until the data model is safe. | P0 |

## Accessibility

The shell has a skip link, `aria-label` on the menu button, and `aria-current` on the active nav item. Form errors on shop details use field messages from the settings work. A full keyboard and screen-reader pass was not done. Score this as partial: structure is present, certification is not.

## Responsive design

The shell hides the desktop sidebar below the `lg` breakpoint and uses an offcanvas. POS has its own CSS. No viewport was measured in this audit. Treat mobile POS as requires verification before a tablet rollout.

## Design maturity

UI/UX column average is 53% of the commercial scale (`Module_Wise_Maturity_Scorecard.md`). That reflects shared chrome plus several legacy or policy-mismatched screens, not a failed visual system.
