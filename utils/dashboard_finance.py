"""Decimal helpers for dashboard profit, GST-excluded net, and period deltas."""

from decimal import Decimal, ROUND_HALF_UP

TWOPLACE = Decimal("0.01")
ZERO = Decimal("0.00")

ORIGIN_CAPTURED = "captured"
ORIGIN_BACKFILL = "backfill"
ORIGIN_REVISED = "revised"


def unit_cost_on_invoice_edit(existing_line, current_product_cost):
    """
    Policy when an invoice is edited and lines are rewritten.

    - Product already on this invoice: keep stored unit_cost and origin
      (qty/price changes do not rewrite historical cost).
    - New product on this invoice: store current product cost with origin
      'revised' (edit-time cost). Never labelled captured.
    - Existing line with no stored cost: treat as new (revised).
    """
    current = money(current_product_cost)
    if not existing_line:
        return float(current), ORIGIN_REVISED
    stored = existing_line.get("unit_cost")
    if stored is None:
        return float(current), ORIGIN_REVISED
    origin = (existing_line.get("unit_cost_origin") or "").strip() or ORIGIN_BACKFILL
    if origin == ORIGIN_CAPTURED:
        kept_origin = ORIGIN_CAPTURED
    elif origin == ORIGIN_REVISED:
        kept_origin = ORIGIN_REVISED
    else:
        kept_origin = ORIGIN_BACKFILL
    return float(money(stored)), kept_origin


def money(value):
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value.quantize(TWOPLACE, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(TWOPLACE, rounding=ROUND_HALF_UP)


def allocated_discount(line_revenue, document_subtotal, document_discount):
    """Allocate document-level discount by exclusive-of-GST line share."""
    line_revenue = money(line_revenue)
    document_subtotal = money(document_subtotal)
    document_discount = money(document_discount)
    if document_subtotal <= ZERO or document_discount <= ZERO:
        return ZERO
    share = (line_revenue / document_subtotal) * document_discount
    return money(share)


def line_gross_profit(qty, price, unit_cost, document_subtotal, document_discount):
    """
    Gross profit on a product line (exclusive of GST).

    net_line = qty * price - allocated discount
    cost     = qty * historical unit_cost
    """
    qty = Decimal(str(qty or 0))
    price = money(price)
    unit_cost = money(unit_cost)
    line_revenue = money(qty * price)
    discount = allocated_discount(line_revenue, document_subtotal, document_discount)
    return money(line_revenue - discount - money(qty * unit_cost))


def period_delta(current, previous):
    current = money(current)
    previous = money(previous)
    change = money(current - previous)
    if previous == ZERO:
        pct = None if current == ZERO else Decimal("100.00")
    else:
        pct = money((change / previous) * Decimal("100"))
    return {
        "current": float(current),
        "previous": float(previous),
        "change": float(change),
        "pct": None if pct is None else float(pct),
        "direction": "up" if change > ZERO else ("down" if change < ZERO else "flat"),
    }
