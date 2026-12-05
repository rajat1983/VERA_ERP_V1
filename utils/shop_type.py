SHOP_TYPES = (
    ("medicine", "Medicine"),
    ("grocery", "Grocery store"),
    ("bookstore", "Book store"),
    ("general", "General store"),
)

CODES = {code for code, _label in SHOP_TYPES}
LABELS = dict(SHOP_TYPES)
DEFAULT = "general"


def normalize(value):
    code = (value or "").strip().lower()
    if code in CODES:
        return code
    return DEFAULT


def require(value):
    code = (value or "").strip().lower()
    if code not in CODES:
        raise ValueError("Choose a valid shop type.")
    return code


def label(value):
    return LABELS.get(normalize(value), LABELS[DEFAULT])


def requires_batch_expiry(value):
    return normalize(value) == "medicine"
