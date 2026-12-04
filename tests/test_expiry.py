from datetime import date

from utils.expiry import add_months, expiry_status


def test_expired_before_today_is_blocked():
    today = date(2026, 11, 28)
    assert expiry_status("2026-11-27", today=today) == "expired"
    assert expiry_status("2026-11-28", today=today) != "expired"


def test_near_expiry_within_six_months_is_warning_only():
    today = date(2026, 11, 28)
    assert expiry_status("2026-12-01", today=today) == "near"
    assert expiry_status(add_months(today, 6), today=today) == "ok"
    assert expiry_status("2027-12-01", today=today) == "ok"


def test_empty_expiry_is_empty():
    assert expiry_status("") == "empty"
    assert expiry_status(None) == "empty"
