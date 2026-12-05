"""Server-side vendor field validation."""

import re

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
PHONE_RE = re.compile(r"^\d{10}$")
PHONE_SEPARATORS = set(" +()-.")
PIN_RE = re.compile(r"^\d{6}$")
ALLOWED_STATUS = ("active", "inactive")


def _text(value):
    if value is None:
        return ""
    return str(value).strip()


def normalize_phone(value):
    text = _text(value)
    if not text:
        return ""
    digits = []
    for ch in text:
        if ch.isdigit():
            digits.append(ch)
        elif ch in PHONE_SEPARATORS:
            continue
        else:
            raise ValueError("Mobile Number must contain exactly 10 digits.")
    return "".join(digits)


def normalize_status(value, default="active"):
    text = _text(value).lower()
    if not text:
        return default
    if text not in ALLOWED_STATUS:
        raise ValueError("Status must be active or inactive.")
    return text


def validate_vendor_payload(data, default_status="active"):
    """Return cleaned vendor fields or raise ValueError."""
    data = data or {}
    name = _text(data.get("name"))
    if not name:
        raise ValueError("Vendor Name is required.")

    phone = normalize_phone(data.get("phone"))
    if not PHONE_RE.match(phone):
        raise ValueError("Mobile Number must contain exactly 10 digits.")

    email = _text(data.get("email"))
    if email and not EMAIL_RE.match(email):
        raise ValueError("Please enter a valid Email Address.")

    gst_number = _text(data.get("gst_number")).upper()
    if gst_number and not GSTIN_RE.match(gst_number):
        raise ValueError("Please enter a valid GSTIN.")

    pincode = _text(data.get("pincode"))
    if pincode and not PIN_RE.match(pincode):
        raise ValueError("PIN Code must contain exactly 6 digits.")

    status = normalize_status(data.get("status"), default=default_status)

    return {
        "name": name,
        "email": email or None,
        "phone": phone,
        "gst_number": gst_number or None,
        "address": _text(data.get("address")) or None,
        "city": _text(data.get("city")) or None,
        "state": _text(data.get("state")) or None,
        "pincode": pincode or None,
        "status": status,
    }
