from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_MONEY = Decimal("0.01")
_ZERO = Decimal("0")


def _as_decimal(value, field="Amount"):
    text = "" if value is None else str(value).strip()
    if text == "":
        return _ZERO
    lowered = text.lower()
    if lowered in ("nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"):
        raise ValueError("%s must be a finite number." % field)
    try:
        amount = Decimal(text.replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError("%s is not a valid number." % field) from exc
    if not amount.is_finite():
        raise ValueError("%s must be a finite number." % field)
    return amount


def _money(value, field="Amount"):
    return _as_decimal(value, field).quantize(_MONEY, rounding=ROUND_HALF_UP)


def exclusive_purchase_line_amount(qty, price):
    line_amount = _as_decimal(qty, "Quantity") * _as_decimal(price, "Price")
    return _money(line_amount, "Line total")


def purchase_inclusive_line_total(qty, price, tax_rate=0):
    """GST-inclusive line total. GST is on the pre-discount qty × price."""
    line_amount = _as_decimal(qty, "Quantity") * _as_decimal(price, "Price")
    tax_rate = _as_decimal(tax_rate or 0, "Tax rate")
    line_gst = _money(line_amount * tax_rate / Decimal("100"), "GST")
    return _money(line_amount + line_gst, "Line total")


def calculate_document_totals(items, discount_percent, inclusive_line_total=False):
    """GST uses each line tax_rate on the pre-discount line amount. No CGST/SGST split."""
    subtotal = _ZERO
    gst_amount = _ZERO

    for item in items:
        qty = _as_decimal(item["qty"], "Quantity")
        price = _as_decimal(item["price"], "Price")
        tax_rate = _as_decimal(item.get("tax_rate") or 0, "Tax rate")
        line_amount = qty * price
        item["line_gst"] = float(_money(line_amount * tax_rate / Decimal("100"), "GST"))
        if inclusive_line_total:
            item["line_total"] = float(purchase_inclusive_line_total(qty, price, tax_rate))
        else:
            item["line_total"] = float(_money(line_amount, "Line total"))
        subtotal += line_amount
        gst_amount += Decimal(str(item["line_gst"]))

    discount_percent = _as_decimal(discount_percent or 0, "Discount")
    if discount_percent < 0 or discount_percent > 100:
        raise ValueError("Discount must be between 0% and 100%.")

    discount_amount = _money(subtotal * discount_percent / Decimal("100"), "Discount")
    grand_total = _money(subtotal - discount_amount + gst_amount, "Grand total")
    if grand_total < _ZERO:
        raise ValueError("Grand total cannot be negative.")

    return {
        "subtotal": float(_money(subtotal, "Subtotal")),
        "discount_percent": float(discount_percent),
        "discount_amount": float(discount_amount),
        "gst_amount": float(_money(gst_amount, "GST")),
        "grand_total": float(grand_total),
    }
