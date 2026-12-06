"""Server-side product field validation. Rejects negative and non-finite values."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MONEY = Decimal("0.01")
QTY = Decimal("0.001")
ZERO = Decimal("0")
# Match MariaDB column definitions on products.
MONEY_MAX = Decimal("9999999999.99")  # DECIMAL(12,2)
QTY_MAX = Decimal("999999999.999")  # DECIMAL(12,3)
TAX_MAX = Decimal("100.00")  # business cap within DECIMAL(5,2)
INT_MAX = 2147483647  # INT signed


def effective_stock_threshold_sql(alias=""):
    """low_stock_threshold when it is set above zero; otherwise reorder_level; otherwise zero.

    A stored zero is the column default, not an explicit threshold of zero.
    """
    prefix = ("%s." % alias) if alias else ""
    return (
        "IFNULL(NULLIF({p}low_stock_threshold, 0), IFNULL({p}reorder_level, 0))"
    ).format(p=prefix)


def low_stock_predicate_sql(alias=""):
    prefix = ("%s." % alias) if alias else ""
    return "IFNULL({p}stock_qty, 0) <= {threshold}".format(
        p=prefix,
        threshold=effective_stock_threshold_sql(alias),
    )


def page_window(page, total_pages, radius=2):
    """Compact page list with None placeholders for ellipses."""
    total_pages = max(int(total_pages or 1), 1)
    page = min(max(int(page or 1), 1), total_pages)
    if total_pages <= 7:
        return list(range(1, total_pages + 1))
    pages = [1]
    start = max(2, page - radius)
    end = min(total_pages - 1, page + radius)
    if start > 2:
        pages.append(None)
    pages.extend(range(start, end + 1))
    if end < total_pages - 1:
        pages.append(None)
    pages.append(total_pages)
    return pages


def _as_text(value):
    if value is None:
        return ""
    return str(value).strip()


def parse_decimal(value, field, required=False, default=None, places=None):
    text = _as_text(value).replace(",", "")
    if text == "":
        if required:
            raise ValueError("%s is required." % field)
        if default is None:
            return None
        value = default
    else:
        lowered = text.lower()
        if lowered in ("nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"):
            raise ValueError("%s must be a finite number." % field)
        try:
            value = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError("%s is not a valid number." % field) from exc
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    if not value.is_finite():
        raise ValueError("%s must be a finite number." % field)
    if places is not None:
        value = value.quantize(places, rounding=ROUND_HALF_UP)
    return value


def _reject_over_max(value, field, maximum):
    if value is None:
        return value
    if value > maximum:
        raise ValueError("%s cannot exceed %s." % (field, maximum))
    return value


def parse_money(value, field, required=False, default=ZERO, allow_none=False):
    if allow_none and _as_text(value) == "":
        return None
    amount = parse_decimal(value, field, required=required, default=default, places=MONEY)
    if amount is None:
        return None
    if amount < ZERO:
        raise ValueError("%s cannot be negative." % field)
    return _reject_over_max(amount, field, MONEY_MAX)


def parse_qty(value, field, required=False, default=ZERO):
    qty = parse_decimal(value, field, required=required, default=default, places=QTY)
    if qty is None:
        qty = ZERO
    if qty < ZERO:
        raise ValueError("%s cannot be negative." % field)
    return _reject_over_max(qty, field, QTY_MAX)


def parse_nonneg_int(value, field, default=0):
    number = parse_decimal(value, field, required=False, default=default)
    if number != number.to_integral_value():
        raise ValueError("%s must be a whole number." % field)
    as_int = int(number)
    if as_int < 0:
        raise ValueError("%s cannot be negative." % field)
    if as_int > INT_MAX:
        raise ValueError("%s cannot exceed %s." % (field, INT_MAX))
    return as_int


def parse_tax_rate(value, field="tax_rate"):
    rate = parse_money(value, field, default=ZERO)
    if rate > TAX_MAX:
        raise ValueError("%s cannot exceed %s." % (field, TAX_MAX))
    return rate


def parse_page(value, default=1):
    try:
        page = int(str(value).strip() or default)
    except (TypeError, ValueError):
        page = default
    return max(page, 1)


def parse_limit(value, default=10, minimum=1, maximum=100):
    try:
        limit = int(str(value).strip() or default)
    except (TypeError, ValueError):
        limit = default
    return min(max(limit, minimum), maximum)


def validate_product_numbers(data, opening_stock=True, require_masters=False):
    """Return a copy with Decimal/int fields coerced and validated."""
    out = dict(data)
    out["cost_price"] = parse_money(data.get("cost_price"), "Purchase price", default=ZERO)
    out["selling_price"] = parse_money(data.get("selling_price"), "Selling price", default=ZERO)
    out["mrp"] = parse_money(data.get("mrp"), "MRP", allow_none=True)
    if opening_stock:
        out["stock_qty"] = parse_qty(data.get("stock_qty"), "Stock quantity", default=ZERO)
    out["reorder_level"] = parse_nonneg_int(data.get("reorder_level"), "Reorder level", 0)
    out["low_stock_threshold"] = parse_nonneg_int(
        data.get("low_stock_threshold"), "Minimum stock", 0
    )
    out["tax_rate"] = parse_tax_rate(data.get("tax_rate"))
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Product name is required.")
    out["name"] = name
    sku = (data.get("sku") or "").strip()
    if not sku:
        raise ValueError("SKU is required.")
    out["sku"] = sku
    barcode = (data.get("barcode") or "").strip()
    out["barcode"] = barcode or None
    status = (data.get("status") or "active").strip().lower()
    if status not in ("active", "inactive"):
        raise ValueError("Status must be active or inactive.")
    out["status"] = status
    if require_masters:
        category = (data.get("category") or "").strip()
        unit = (data.get("unit") or "").strip()
        product_type = (data.get("product_type") or "").strip()
        if not category:
            raise ValueError("Category is required.")
        if not unit:
            raise ValueError("Unit is required.")
        if not product_type:
            raise ValueError("Product type is required.")
        out["category"] = category
        out["unit"] = unit
        out["product_type"] = product_type
    return out


def format_money_display(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not amount.is_finite():
        return None
    return amount.quantize(MONEY, rounding=ROUND_HALF_UP)


def format_qty_display(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        qty = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not qty.is_finite():
        return None
    qty = qty.quantize(QTY, rounding=ROUND_HALF_UP)
    if qty == qty.to_integral_value():
        return str(int(qty))
    text = format(qty, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def catalogue_stock_threshold(low_stock_threshold, reorder_level):
    try:
        low = Decimal(str(low_stock_threshold if low_stock_threshold not in (None, "") else 0))
    except (InvalidOperation, ValueError, TypeError):
        low = ZERO
    if low > 0:
        return low
    try:
        reorder = Decimal(str(reorder_level if reorder_level not in (None, "") else 0))
    except (InvalidOperation, ValueError, TypeError):
        reorder = ZERO
    return reorder


def stock_status_for(product):
    """Match Products list / catalogue KPI: qty<=0 out; else qty<=threshold low."""
    try:
        qty = Decimal(str((product or {}).get("stock_qty") if product else 0) or 0)
    except (InvalidOperation, ValueError, TypeError):
        qty = ZERO
    if not qty.is_finite():
        qty = ZERO
    threshold = catalogue_stock_threshold(
        (product or {}).get("low_stock_threshold"),
        (product or {}).get("reorder_level"),
    )
    qty_label = format_qty_display(qty) or "0"
    if qty <= 0:
        return {
            "code": "out",
            "label": "Out of Stock",
            "qty_label": qty_label,
            "badge": "danger",
        }
    if qty <= threshold:
        return {
            "code": "low",
            "label": "Low Stock",
            "qty_label": qty_label,
            "badge": "warning",
        }
    return {
        "code": "in",
        "label": "In Stock",
        "qty_label": qty_label,
        "badge": "success",
    }
