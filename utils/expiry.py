import calendar
from datetime import date, datetime


def parse_date(value):
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def add_months(day, months):
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def expiry_status(value, today=None):
    exp = parse_date(value)
    if exp is None:
        return "empty"
    today = today or date.today()
    if exp < today:
        return "expired"
    if exp < add_months(today, 6):
        return "near"
    return "ok"
