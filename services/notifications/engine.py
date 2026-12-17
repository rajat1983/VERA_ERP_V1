"""Render notification templates and record each delivery attempt."""

import logging
import os
import re
from html import escape

from db import get_db_connection
from services.notifications.delivery import deliver

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
TOKEN_RE = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")

SHOP_ADMIN_TOKENS = (
    "shop_name",
    "shop_code",
    "admin_name",
    "admin_email",
    "username",
    "login_url",
    "activation_url",
    "plan_name",
    "plan_start_date",
    "plan_end_date",
    "super_admin_name",
    "payment_amount",
)
SUPER_ADMIN_TOKENS = (
    "shop_name",
    "shop_code",
    "admin_name",
    "admin_email",
    "plan_name",
    "plan_start_date",
    "plan_end_date",
    "super_admin_name",
    "payment_amount",
)
TOKENS_FOR_KIND = {
    "shop_admin": SHOP_ADMIN_TOKENS,
    "super_admin": SUPER_ADMIN_TOKENS,
}
FUTURE_EVENTS = (
    "SUBSCRIPTION_EXPIRED",
    "SUBSCRIPTION_RENEWED",
    "PAYMENT_FAILED",
    "PASSWORD_RESET",
    "NEW_USER_CREATED",
)
LIVE_EVENTS = (
    "SHOP_REGISTERED",
    "SUBSCRIPTION_ACTIVATED",
    "SUBSCRIPTION_EXPIRY_REMINDER",
    "PAYMENT_SUCCESS",
)


def tokens_for(recipient_kind):
    return TOKENS_FOR_KIND.get(recipient_kind) or ()


def unknown_tokens(text, allowed):
    allowed = set(allowed)
    found = []
    for name in TOKEN_RE.findall(text or ""):
        if name not in allowed and name not in found:
            found.append(name)
    return found


def render_text(text, values, allowed):
    missing = unknown_tokens(text, allowed)
    if missing:
        raise ValueError("Unsupported token: %s." % ", ".join(missing))
    used = TOKEN_RE.findall(text or "")
    absent = [name for name in used if name not in values or values.get(name) in (None, "")]
    if absent:
        raise ValueError("Missing value for {{%s}}." % absent[0])

    def replace(match):
        return escape(str(values.get(match.group(1), "")), quote=True)

    return TOKEN_RE.sub(replace, text or "")


def _base_url():
    configured = (os.environ.get("APP_BASE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    try:
        from flask import has_request_context, request

        if has_request_context():
            return request.url_root.rstrip("/")
    except RuntimeError:
        pass
    return "http://localhost:5000"


def notify_shop_registered(tenant_id, platform_user_id=None):
    """Send SHOP_REGISTERED templates. Failures are logged and never raised."""
    try:
        _dispatch_shop_registered(int(tenant_id), platform_user_id)
    except Exception:
        logger.exception("Shop registration notification failed for tenant %s", tenant_id)


def _dispatch_shop_registered(tenant_id, platform_user_id):
    from models import notification_model, user_model

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT code FROM notification_events WHERE code='SHOP_REGISTERED' AND is_live=1"
        )
        if not cur.fetchone():
            return
        cur.execute(
            """
            SELECT t.name AS shop_name, t.shop_code, u.id AS user_id, u.username,
                   u.full_name, u.email, p.name AS plan_name, s.starts_on, s.ends_on
            FROM tenants t
            JOIN users u ON u.tenant_id = t.id
            JOIN roles r ON r.id = u.role_id AND r.name = 'admin'
            LEFT JOIN subscriptions s ON s.tenant_id = t.id
            LEFT JOIN subscription_plans p ON p.id = s.plan_id
            WHERE t.id=%s
            ORDER BY u.id
            LIMIT 1
            """,
            (tenant_id,),
        )
        shop = cur.fetchone()
        if not shop or not shop.get("email"):
            return
        if platform_user_id:
            cur.execute(
                """
                SELECT id, full_name, email FROM platform_users
                WHERE id=%s AND is_active=1
                """,
                (platform_user_id,),
            )
        else:
            cur.execute(
                """
                SELECT id, full_name, email FROM platform_users
                WHERE is_active=1 AND email <> ''
                ORDER BY id
                LIMIT 1
                """
            )
        admin = cur.fetchone() or {}
        templates = notification_model.list_templates(cur, "SHOP_REGISTERED", enabled_only=True)
    finally:
        cur.close()
        conn.close()

    pending = [item for item in templates if notification_model.needs_send(item["id"], tenant_id)]
    if not pending:
        return
    base = _base_url()
    token = ""
    if any(item["recipient_kind"] == "shop_admin" for item in pending):
        token = user_model.issue_setup_token(shop["user_id"])
    shared = {
        "shop_name": shop.get("shop_name") or "",
        "shop_code": shop.get("shop_code") or "",
        "admin_name": shop.get("full_name") or "",
        "admin_email": shop.get("email") or "",
        "username": shop.get("username") or "",
        "login_url": base + "/login",
        "activation_url": base + "/setup/" + token,
        "plan_name": shop.get("plan_name") or "",
        "plan_start_date": _date_text(shop.get("starts_on")),
        "plan_end_date": _date_text(shop.get("ends_on")),
        "super_admin_name": admin.get("full_name") or "Super Admin",
        "payment_amount": "",
    }
    for template in pending:
        kind = template["recipient_kind"]
        if kind == "shop_admin":
            recipient = shop["email"]
            values = shared
        elif kind == "super_admin":
            recipient = (admin.get("email") or "").strip()
            values = {key: shared[key] for key in SUPER_ADMIN_TOKENS}
        else:
            continue
        if not recipient:
            notification_model.record_result(
                template, tenant_id, "", "", "failed", "Super Admin profile has no email address.", False
            )
            continue
        try:
            allowed = tokens_for(kind)
            subject = render_text(template["subject"], values, allowed)
            body = render_text(template["body_html"], values, allowed)
        except ValueError as exc:
            notification_model.record_result(
                template, tenant_id, recipient, template["subject"][:200], "failed", str(exc), False
            )
            continue
        if kind == "super_admin" and _leaks_credentials(subject + body, token, shared.get("username")):
            notification_model.record_result(
                template, tenant_id, recipient, _redact(subject, token), "failed",
                "Template exposed shop admin credentials.", False,
            )
            continue
        safe_subject = _redact(subject, token)
        ok, error = deliver(recipient, subject, body, notification_model.smtp_for_delivery())
        notification_model.record_result(
            template, tenant_id, recipient, safe_subject, "sent" if ok else "failed", error, ok
        )


def notify_plan_activated(tenant_id, platform_user_id=None):
    """Tell the shop and Super Admin that a plan is active. Failures stay in the email log."""
    try:
        _dispatch_event("SUBSCRIPTION_ACTIVATED", int(tenant_id), platform_user_id, {})
    except Exception:
        logger.exception("Plan activation email failed for tenant %s", tenant_id)


def notify_payment_received(tenant_id, amount_rupees, platform_user_id=None):
    """Tell the shop a subscription payment was captured."""
    try:
        amount = "₹ %.2f" % float(amount_rupees or 0)
        _dispatch_event(
            "PAYMENT_SUCCESS",
            int(tenant_id),
            platform_user_id,
            {"payment_amount": amount},
        )
    except Exception:
        logger.exception("Payment email failed for tenant %s", tenant_id)


def send_expiry_reminders():
    """Email shops whose active plan ends seven days from today. One send per plan end date."""
    from datetime import date, timedelta

    target = date.today() + timedelta(days=7)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT tenant_id, ends_on
            FROM subscriptions
            WHERE status='active' AND ends_on=%s
            """,
            (target,),
        )
        rows = cur.fetchall() or []
    except Exception:
        logger.exception("Could not list plans ending on %s", target)
        return 0
    finally:
        cur.close()
        conn.close()
    for row in rows:
        _reopen_reminder_for_new_end(row["tenant_id"], row.get("ends_on"))
        notify_plan_expiring(row["tenant_id"])
    return len(rows)


def notify_plan_expiring(tenant_id, platform_user_id=None):
    try:
        _dispatch_event("SUBSCRIPTION_EXPIRY_REMINDER", int(tenant_id), platform_user_id, {})
    except Exception:
        logger.exception("Expiry reminder failed for tenant %s", tenant_id)


def _reopen_reminder_for_new_end(tenant_id, ends_on):
    end_text = _date_text(ends_on)
    if not end_text:
        return
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            UPDATE notification_logs
            SET status='failed', attempts=0, error_message='Plan end date changed'
            WHERE event_code='SUBSCRIPTION_EXPIRY_REMINDER'
              AND tenant_id=%s
              AND status='sent'
              AND subject NOT LIKE %s
            """,
            (tenant_id, "%" + end_text + "%"),
        )
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        cur.close()
        conn.close()


def _dispatch_event(event_code, tenant_id, platform_user_id, extra):
    from models import notification_model

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT code FROM notification_events WHERE code=%s AND is_live=1",
            (event_code,),
        )
        if not cur.fetchone():
            return
        shop, admin = _shop_and_admin(cur, tenant_id, platform_user_id)
        templates = notification_model.list_templates(cur, event_code, enabled_only=True)
    finally:
        cur.close()
        conn.close()
    if not shop or not shop.get("email"):
        return
    pending = [
        item
        for item in templates
        if notification_model.needs_send(item["id"], tenant_id, event_code)
    ]
    if not pending:
        return
    base = _base_url()
    shared = {
        "shop_name": shop.get("shop_name") or "",
        "shop_code": shop.get("shop_code") or "",
        "admin_name": shop.get("full_name") or "",
        "admin_email": shop.get("email") or "",
        "username": shop.get("username") or "",
        "login_url": base + "/login",
        "activation_url": base + "/login",
        "plan_name": shop.get("plan_name") or "",
        "plan_start_date": _date_text(shop.get("starts_on")),
        "plan_end_date": _date_text(shop.get("ends_on")),
        "super_admin_name": admin.get("full_name") or "Super Admin",
        "payment_amount": (extra or {}).get("payment_amount") or "",
    }
    for template in pending:
        kind = template["recipient_kind"]
        if kind == "shop_admin":
            recipient = shop["email"]
            values = shared
        elif kind == "super_admin":
            recipient = (admin.get("email") or "").strip()
            values = {key: shared.get(key, "") for key in tokens_for(kind)}
        else:
            continue
        if not recipient:
            notification_model.record_result(
                template, tenant_id, "", "", "failed", "Super Admin profile has no email address.", False
            )
            continue
        try:
            allowed = tokens_for(kind)
            subject = render_text(template["subject"], values, allowed)
            body = render_text(template["body_html"], values, allowed)
        except ValueError as exc:
            notification_model.record_result(
                template, tenant_id, recipient, template["subject"][:200], "failed", str(exc), False
            )
            continue
        if kind == "super_admin" and _leaks_credentials(subject + body, "", shared.get("username")):
            notification_model.record_result(
                template, tenant_id, recipient, subject[:200], "failed",
                "Template exposed shop admin credentials.", False,
            )
            continue
        ok, error = deliver(recipient, subject, body, notification_model.smtp_for_delivery())
        notification_model.record_result(
            template, tenant_id, recipient, subject[:200], "sent" if ok else "failed", error, ok
        )


def _shop_and_admin(cur, tenant_id, platform_user_id):
    cur.execute(
        """
        SELECT t.name AS shop_name, t.shop_code, u.id AS user_id, u.username,
               u.full_name, u.email, p.name AS plan_name, s.starts_on, s.ends_on
        FROM tenants t
        JOIN users u ON u.tenant_id = t.id
        JOIN roles r ON r.id = u.role_id AND r.name = 'admin'
        LEFT JOIN subscriptions s ON s.tenant_id = t.id
        LEFT JOIN subscription_plans p ON p.id = s.plan_id
        WHERE t.id=%s
        ORDER BY u.id
        LIMIT 1
        """,
        (tenant_id,),
    )
    shop = cur.fetchone()
    if platform_user_id:
        cur.execute(
            "SELECT id, full_name, email FROM platform_users WHERE id=%s AND is_active=1",
            (platform_user_id,),
        )
    else:
        cur.execute(
            """
            SELECT id, full_name, email FROM platform_users
            WHERE is_active=1 AND email <> ''
            ORDER BY id
            LIMIT 1
            """
        )
    admin = cur.fetchone() or {}
    return shop, admin


def retry_log(log_id):
    from models import notification_model

    row = notification_model.get_log(log_id)
    if not row:
        raise ValueError("Notification not found.")
    if row["status"] == "sent":
        raise ValueError("This notification was already sent.")
    if row["event_code"] not in LIVE_EVENTS or not row.get("tenant_id"):
        raise ValueError("This notification cannot be retried.")
    template_id = row["template_id"]
    tenant_id = row["tenant_id"]
    event_code = row["event_code"]
    notification_model.delete_log(log_id)
    if event_code == "SHOP_REGISTERED":
        notify_shop_registered(tenant_id)
    elif event_code == "SUBSCRIPTION_ACTIVATED":
        notify_plan_activated(tenant_id)
    elif event_code == "SUBSCRIPTION_EXPIRY_REMINDER":
        notify_plan_expiring(tenant_id)
    elif event_code == "PAYMENT_SUCCESS":
        notify_payment_received(tenant_id, _latest_payment_rupees(tenant_id))
    fresh = notification_model.find_log(event_code, template_id, tenant_id)
    if not fresh:
        raise ValueError("The message was not sent again.")
    return fresh


def _latest_payment_rupees(tenant_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT amount_paise FROM platform_payments
            WHERE tenant_id=%s AND status='captured'
            ORDER BY id DESC
            LIMIT 1
            """,
            (tenant_id,),
        )
        row = cur.fetchone()
        if not row:
            return 0
        return int(row["amount_paise"] or 0) / 100
    finally:
        cur.close()
        conn.close()


def _date_text(value):
    if not value:
        return ""
    return str(value)


def _redact(text, token):
    if token:
        text = (text or "").replace(token, "[redacted]")
    return (text or "")[:200]


def _leaks_credentials(text, token, username):
    del username
    lowered = (text or "").lower()
    if token and token in (text or ""):
        return True
    if "/setup/" in lowered or "password" in lowered:
        return True
    return False
