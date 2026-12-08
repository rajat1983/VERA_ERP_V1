"""Server-side shop details validation. Limits match the company columns."""

import re

# vera_erp.company column sizes. Invalid values are rejected, not truncated.
COMPANY_NAME_MAX = 150
ADDRESS_MAX = 255
CITY_MAX = 100
STATE_MAX = 100
PINCODE_MAX = 20
GSTIN_MAX = 20
PHONE_MAX = 20
EMAIL_MAX = 100
PREFIX_MAX = 20

GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")
PIN_RE = re.compile(r"^\d{6}$")
PREFIX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,19}$")
PHONE_CHARS = set("0123456789 +()-.")

FIELDS = (
    "company_name",
    "address1",
    "address2",
    "city",
    "state",
    "pincode",
    "gstin",
    "phone",
    "email",
    "product_prefix",
)


class CompanyValidationError(ValueError):
    def __init__(self, errors):
        self.errors = dict(errors)
        super().__init__("Shop details are not valid.")


def _text(value):
    if value is None:
        return ""
    return str(value).strip()


def _limited(errors, key, label, value, limit):
    text = _text(value)
    if len(text) > limit:
        errors[key] = "%s cannot exceed %s characters." % (label, limit)
    return text


def validate_company_settings(data):
    """Return cleaned shop details or raise CompanyValidationError."""
    data = data or {}
    errors = {}
    name = _limited(errors, "company_name", "Shop name", data.get("company_name"), COMPANY_NAME_MAX)
    if not name and "company_name" not in errors:
        errors["company_name"] = "Shop name is required."

    address1 = _limited(errors, "address1", "Address 1", data.get("address1"), ADDRESS_MAX)
    address2 = _limited(errors, "address2", "Address 2", data.get("address2"), ADDRESS_MAX)
    city = _limited(errors, "city", "City", data.get("city"), CITY_MAX)
    state = _limited(errors, "state", "State", data.get("state"), STATE_MAX)

    pincode = _limited(errors, "pincode", "Pincode", data.get("pincode"), PINCODE_MAX)
    if pincode and "pincode" not in errors and not PIN_RE.match(pincode):
        errors["pincode"] = "Pincode must be 6 digits."

    gstin = _limited(errors, "gstin", "GSTIN", data.get("gstin"), GSTIN_MAX).upper()
    if gstin and "gstin" not in errors and not GSTIN_RE.match(gstin):
        errors["gstin"] = "Enter a valid 15-character GSTIN."

    phone = _limited(errors, "phone", "Phone", data.get("phone"), PHONE_MAX)
    if phone and "phone" not in errors:
        if any(ch not in PHONE_CHARS for ch in phone):
            errors["phone"] = "Phone can contain only digits, spaces, and + - ( )."
        else:
            digits = sum(1 for ch in phone if ch.isdigit())
            if digits < 8 or digits > 15:
                errors["phone"] = "Phone must contain 8 to 15 digits."

    email = _limited(errors, "email", "Email", data.get("email"), EMAIL_MAX)
    if email and "email" not in errors and not EMAIL_RE.match(email):
        errors["email"] = "Enter a valid email address."

    prefix = _limited(errors, "product_prefix", "Product prefix", data.get("product_prefix"), PREFIX_MAX)
    if prefix and "product_prefix" not in errors and not PREFIX_RE.match(prefix):
        errors["product_prefix"] = (
            "Product prefix can use letters, numbers, hyphen, and underscore, up to 20 characters."
        )

    if errors:
        raise CompanyValidationError(errors)
    return {
        "company_name": name,
        "address1": address1,
        "address2": address2,
        "city": city,
        "state": state,
        "pincode": pincode,
        "gstin": gstin,
        "phone": phone,
        "email": email,
        "product_prefix": prefix,
    }
