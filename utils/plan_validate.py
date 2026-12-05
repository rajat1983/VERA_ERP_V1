from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

NAME_MAX = 80
DURATION_MIN = 1
DURATION_MAX = 3650
USERS_MIN = 1
USERS_MAX = 500
GST_MIN = Decimal("0")
GST_MAX = Decimal("100")
PAISE_MAX = 2_147_483_647


def _reject_non_finite_text(raw, label):
    text = "" if raw is None else str(raw).strip()
    if not text:
        raise ValueError("%s is required." % label)
    lowered = text.lower().replace("+", "").replace("-", "", 1)
    if lowered in ("nan", "inf", "infinity"):
        raise ValueError("Enter a valid %s." % label.lower())
    return text


def parse_int(raw, label, minimum, maximum):
    text = _reject_non_finite_text(raw, label)
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("Enter a valid %s." % label.lower()) from exc
    if not value.is_finite() or value != value.to_integral_value():
        raise ValueError("Enter a whole number for %s." % label.lower())
    number = int(value)
    if number < minimum or number > maximum:
        raise ValueError("%s must be between %s and %s." % (label, minimum, maximum))
    return number


def parse_gst_rate(raw):
    text = _reject_non_finite_text(raw, "GST rate")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("Enter a valid GST rate.") from exc
    if not value.is_finite():
        raise ValueError("Enter a valid GST rate.")
    if value < GST_MIN or value > GST_MAX:
        raise ValueError("GST rate must be between 0 and 100.")
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def rupees_to_paise(raw, label):
    text = _reject_non_finite_text(raw, label)
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("Enter a valid %s." % label.lower()) from exc
    if not value.is_finite():
        raise ValueError("Enter a valid %s." % label.lower())
    if value < 0:
        raise ValueError("%s cannot be negative." % label)
    paise = (value * Decimal(100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if paise > Decimal(PAISE_MAX):
        raise ValueError("%s is too large." % label)
    return int(paise)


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
