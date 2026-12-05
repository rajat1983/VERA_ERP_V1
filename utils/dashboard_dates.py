"""Canonical dashboard date-scope parsing and previous-period windows."""

from datetime import date, datetime, timedelta

PRESETS = {"7": 7, "30": 30, "90": 90}
MAX_SPAN_DAYS = 366


def parse_iso_date(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _inclusive_window(end, days):
    return end - timedelta(days=days - 1), end


def resolve_date_scope(from_date=None, to_date=None, range_key=None, today=None):
    """
    Resolve a dashboard window.

    Presets 7/30/90 are inclusive calendar days ending today.
    Custom uses from_date/to_date (ISO). Invalid or inverted ranges fall back
    with a warning. Span is capped at 366 days.
    """
    today = today or date.today()
    warning = None
    key = (range_key or "").strip().lower()

    if key in PRESETS:
        start, end = _inclusive_window(today, PRESETS[key])
        preset = key
    else:
        start = parse_iso_date(from_date)
        end = parse_iso_date(to_date)
        wants_custom = key == "custom" or bool(from_date or to_date)
        if wants_custom:
            preset = "custom"
            if start is None and end is None:
                warning = "Invalid date range. Showing the last 30 days."
                start, end = _inclusive_window(today, 30)
                preset = "30"
            elif start is None:
                warning = "Start date was invalid. Using 29 days before the end date."
                start = end - timedelta(days=29)
            elif end is None:
                warning = "End date was invalid. Using 29 days after the start date."
                end = start + timedelta(days=29)
            if start > end:
                warning = "Start date was after end date. Dates were swapped."
                start, end = end, start
            if (end - start).days + 1 > MAX_SPAN_DAYS:
                warning = "Date range cannot exceed 366 days. Showing the last 30 days."
                start, end = _inclusive_window(today, 30)
                preset = "30"
        else:
            start, end = _inclusive_window(today, 30)
            preset = "30"

    length = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=length - 1)
    return {
        "from_date": start.isoformat(),
        "to_date": end.isoformat(),
        "start": start,
        "end": end,
        "prev_from": prev_start.isoformat(),
        "prev_to": prev_end.isoformat(),
        "preset": preset,
        "warning": warning,
        "days": length,
    }
