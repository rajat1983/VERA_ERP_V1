from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

NAME_MAX = 80
DURATION_MIN = 1
DURATION_MAX = 3650
USERS_MIN = 1
USERS_MAX = 500
GST_MIN = Decimal("0")
GST_MAX = Decimal("100")
PAISE_MAX = 2_147_483_647
_TWO_PLACES = Decimal("0.01")
_HUNDRED = Decimal(100)
_MAX_RUPEES = Decimal(PAISE_MAX) / _HUNDRED


def _reject_non_finite_text(raw, label):
    text = "" if raw is None else str(raw).strip()
    if not text:
        raise ValueError("%s is required." % label)
    lowered = text.lower().replace("+", "").replace("-", "", 1)
    if lowered in ("nan", "inf", "infinity"):
        raise ValueError("Enter a valid %s." % label.lower())
    return text


def _decimal_from_text(text, label):
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Enter a valid %s." % label.lower()) from exc
    try:
        if not value.is_finite():
            raise ValueError("Enter a valid %s." % label.lower())
    except (InvalidOperation, OverflowError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("Enter a valid"):
            raise
        raise ValueError("Enter a valid %s." % label.lower()) from exc
    return value


def _assert_at_most_two_decimals(value, label):
    try:
        quantized = value.quantize(_TWO_PLACES)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("Enter a valid %s." % label.lower()) from exc
    if quantized != value:
        raise ValueError("%s can have at most two decimal places." % label)


def parse_int(raw, label, minimum, maximum):
    text = _reject_non_finite_text(raw, label)
    value = _decimal_from_text(text, label)
    try:
        if value != value.to_integral_value():
            raise ValueError("Enter a whole number for %s." % label.lower())
        if value < minimum or value > maximum:
            raise ValueError("%s must be between %s and %s." % (label, minimum, maximum))
        return int(value)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("Enter a valid %s." % label.lower()) from exc


def parse_gst_rate(raw):
    text = _reject_non_finite_text(raw, "GST rate")
    value = _decimal_from_text(text, "GST rate")
    _assert_at_most_two_decimals(value, "GST rate")
    if value < GST_MIN or value > GST_MAX:
        raise ValueError("GST rate must be between 0 and 100.")
    try:
        return value.quantize(_TWO_PLACES)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("Enter a valid GST rate.") from exc


def rupees_to_paise(raw, label):
    text = _reject_non_finite_text(raw, label)
    value = _decimal_from_text(text, label)
    _assert_at_most_two_decimals(value, label)
    if value < 0:
        raise ValueError("%s cannot be negative." % label)
    if value > _MAX_RUPEES:
        raise ValueError("%s is too large." % label)
    try:
        paise = value * _HUNDRED
        if paise != paise.to_integral_value():
            raise ValueError("%s can have at most two decimal places." % label)
        if paise > Decimal(PAISE_MAX):
            raise ValueError("%s is too large." % label)
        return int(paise)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("Enter a valid %s." % label.lower()) from exc


def paise_to_rupees_str(paise):
    amount = (Decimal(int(paise or 0)) / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return format(amount, "f")


def plan_form_from_plan(plan):
    plan = plan or {}
    return {
        "name": plan.get("name") or "",
        "duration_days": plan.get("duration_days") if plan.get("duration_days") is not None else "",
        "price_rupees": paise_to_rupees_str(plan.get("price_paise")),
        "gst_rate": ""
        if plan.get("gst_rate") is None
        else format(Decimal(str(plan.get("gst_rate"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"),
        "max_users": plan.get("max_users") if plan.get("max_users") is not None else "",
        "extra_user_price_rupees": paise_to_rupees_str(plan.get("extra_user_price_paise")),
        "allow_pos": bool(plan.get("allow_pos")),
        "allow_production": bool(plan.get("allow_production")),
        "allow_services": bool(plan.get("allow_services")),
        "is_public": bool(plan.get("is_public")),
        "is_active": bool(plan.get("is_active")),
    }


def plan_form_from_request(form):
    return {
        "name": form.get("name") or "",
        "duration_days": form.get("duration_days") or "",
        "price_rupees": form.get("price_rupees") or "",
        "gst_rate": form.get("gst_rate") or "",
        "max_users": form.get("max_users") or "",
        "extra_user_price_rupees": form.get("extra_user_price_rupees") or "",
        "allow_pos": bool(form.get("allow_pos")),
        "allow_production": bool(form.get("allow_production")),
        "allow_services": bool(form.get("allow_services")),
        "is_public": bool(form.get("is_public")),
        "is_active": bool(form.get("is_active")),
    }


def parse_plan_form(form):
    name = (form.get("name") or "").strip()
    if not name:
        raise ValueError("Plan name is required.")
    if len(name) > NAME_MAX:
        raise ValueError("Plan name must be %s characters or fewer." % NAME_MAX)
    return {
        "name": name,
        "duration_days": parse_int(form.get("duration_days"), "Duration", DURATION_MIN, DURATION_MAX),
        "price_paise": rupees_to_paise(form.get("price_rupees"), "Price"),
        "gst_rate": parse_gst_rate(form.get("gst_rate")),
        "max_users": parse_int(form.get("max_users"), "Included users", USERS_MIN, USERS_MAX),
        "extra_user_price_paise": rupees_to_paise(form.get("extra_user_price_rupees"), "Extra user price"),
        "is_public": bool(form.get("is_public")),
        "is_active": bool(form.get("is_active")),
        "allow_pos": bool(form.get("allow_pos")),
        "allow_production": bool(form.get("allow_production")),
        "allow_services": bool(form.get("allow_services")),
    }
