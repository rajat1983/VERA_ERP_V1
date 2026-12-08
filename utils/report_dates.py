"""Strict report date ranges. A range may cover at most one year."""

from datetime import date, datetime, timedelta

MAX_RANGE_DAYS = 365


class ReportDateError(ValueError):
    def __init__(self, message, from_date, to_date):
        super().__init__(message)
        self.from_date = from_date
        self.to_date = to_date


def _default_range(today):
    return today - timedelta(days=30), today


def _parse_one(raw, label):
    text = (raw or "").strip()
    if not text:
        return None
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ValueError("%s is not a valid date." % label)
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("%s is not a valid date." % label) from exc
    if parsed.isoformat() != text:
        raise ValueError("%s is not a valid date." % label)
    return parsed


def parse_report_range(from_raw, to_raw, today=None):
    """Return (from_date, to_date). Invalid input raises ReportDateError.

    Valid dates are kept. An invalid date falls back to the default for that side.
    """
    today = today or date.today()
    default_from, default_to = _default_range(today)
    problems = []
    try:
        from_date = _parse_one(from_raw, "From")
    except ValueError as exc:
        problems.append(str(exc))
        from_date = None
    try:
        to_date = _parse_one(to_raw, "To")
    except ValueError as exc:
        problems.append(str(exc))
        to_date = None
    if from_date is None:
        from_date = default_from
    if to_date is None:
        to_date = default_to
    if not problems and from_date > to_date:
        problems.append("From date cannot be after the to date.")
    if not problems and (to_date - from_date).days > MAX_RANGE_DAYS:
        problems.append("Choose a date range of one year or less.")
    if problems:
        raise ReportDateError(" ".join(problems), from_date, to_date)
    return from_date, to_date
