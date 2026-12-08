"""CSV cells that Excel will not treat as formulas."""

from decimal import Decimal, InvalidOperation


_FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def _numeric_text(text):
    try:
        Decimal(text)
    except (InvalidOperation, ValueError):
        return False
    return True


def csv_cell(value):
    """Return a CSV value. Numbers stay numeric. Formula-like text is quoted for Excel."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if text[:1] in _FORMULA_PREFIX and not _numeric_text(text):
        return "'" + text
    return text
