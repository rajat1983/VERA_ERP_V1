import time

import pytest
from werkzeug.security import generate_password_hash

from app import app
from db import get_db_connection
from models import notification_model, platform_user_model, subscription_model, tenant_model, user_model
from services.notifications.engine import notify_shop_registered, render_text, tokens_for, unknown_tokens
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

CODE = "NTFA1"
PLATFORM_EMAIL = "notify-admin@vera.local"


def _conn():
    return get_db_connection()


def _cleanup():
    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM tenants WHERE shop_code=%s", (CODE,))
        row = cur.fetchone()
        if row:
            tenant_id = row["id"]
            for table in (
                "notification_logs",
                "subscription_events",
                "subscriptions",
                "users",
                "company",
            ):
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
                    """,
                    (table,),
                )
                if cur.fetchone()["c"]:
                    cur.execute("DELETE FROM `%s` WHERE tenant_id=%%s" % table, (tenant_id,))
            cur.execute("DELETE FROM tenants WHERE id=%s", (tenant_id,))
        cur.execute("DELETE FROM platform_users WHERE email=%s", (PLATFORM_EMAIL,))
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def shop(monkeypatch):
    monkeypatch.setenv("VERA_AUTH", "1")
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", "vera-test-settings-encryption-key")
    ensure_schema()
    _cleanup()
    platform_id = _insert_platform()
    tenant = tenant_model.create_tenant("Notify Shop", shop_code=CODE)
    roles = {row["name"]: row["id"] for row in user_model.list_roles()}
    owner_id = user_model.create_user(
        "notifyowner",
        "Shoppass1",
        roles["admin"],
        full_name="Asha Rao",
        email="asha-notify@vera.local",
        tenant_id=tenant["id"],
    )
    plans = subscription_model.list_plans()
    subscription_model.ensure_pending(tenant["id"], plans[0]["id"])
    subscription_model.activate(tenant["id"], plans[0]["id"])
    yield {"tenant": tenant, "owner_id": owner_id, "platform_id": platform_id, "plan": plans[0]}
    _cleanup()


def _insert_platform():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_users (email, username, password_hash, full_name, mobile, is_active)
            VALUES (%s, %s, %s, %s, %s, 1)
            """,
            (PLATFORM_EMAIL, "notifyadmin", generate_password_hash("NotifyPass123"), "Platform Nia", "9876543210"),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        cur.close()
        conn.close()


def test_tokens_escape_user_values_and_reject_unknown():
    allowed = tokens_for("shop_admin")
    rendered = render_text("Hello {{admin_name}}", {"admin_name": "<script>"}, allowed)
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    with pytest.raises(ValueError, match="Unsupported"):
        unknown = unknown_tokens("{{password}}", allowed)
        assert unknown == ["password"]
        render_text("{{password}}", {"password": "secret"}, allowed)
    assert "activation_url" not in tokens_for("super_admin")
    assert "username" not in tokens_for("super_admin")


def test_shop_registration_emails_are_split_and_not_duplicated(shop, monkeypatch):
    sent = []

    def fake(to_email, subject, html, smtp):
        sent.append({"to": to_email, "subject": subject, "html": html, "smtp": smtp})
        return True, ""

    monkeypatch.setattr("services.notifications.engine.deliver", fake)
    notify_shop_registered(shop["tenant"]["id"], shop["platform_id"])
    assert len(sent) == 2
    shop_mail = next(item for item in sent if item["to"] == "asha-notify@vera.local")
    admin_mail = next(item for item in sent if item["to"] == PLATFORM_EMAIL)
    assert "Notify Shop" in shop_mail["html"]
    assert "notifyowner" in shop_mail["html"]
    assert "/setup/" in shop_mail["html"]
    assert "Shoppass1" not in shop_mail["html"]
    assert "Notify Shop" in admin_mail["html"]
    assert CODE in admin_mail["html"]
    assert "Asha Rao" in admin_mail["html"]
    assert "asha-notify@vera.local" in admin_mail["html"]
    assert "/setup/" not in admin_mail["html"]
    assert "notifyowner" not in admin_mail["html"]
    assert "Shoppass1" not in admin_mail["html"]
    notify_shop_registered(shop["tenant"]["id"], shop["platform_id"])
    assert len(sent) == 2
    logs = notification_model.list_logs()
    assert sum(1 for row in logs if row["shop_code"] == CODE and row["status"] == "sent") == 2


def test_failed_delivery_is_logged_and_retryable(shop, monkeypatch):
    calls = {"n": 0}

    def fake(to_email, subject, html, smtp):
        calls["n"] += 1
        if calls["n"] <= 2:
            return False, "mailbox busy"
        return True, ""

    monkeypatch.setattr("services.notifications.engine.deliver", fake)
    notify_shop_registered(shop["tenant"]["id"], shop["platform_id"])
    failed = [row for row in notification_model.list_logs() if row["shop_code"] == CODE]
    assert failed and all(row["status"] == "failed" for row in failed)
    from services.notifications.engine import retry_log

    retry_log(failed[0]["id"])
    again = [row for row in notification_model.list_logs() if row["shop_code"] == CODE]
    assert len(again) == 2
    assert all(row["status"] == "sent" for row in again)


def test_setup_link_is_single_use(shop):
    token = user_model.issue_setup_token(shop["owner_id"])
    user_model.complete_password_setup(token, "Newpass99")
    with pytest.raises(ValueError, match="already been used"):
        user_model.complete_password_setup(token, "Newpass99")


def _platform_client(platform_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["platform_user_id"] = platform_id
        sess["platform_email"] = PLATFORM_EMAIL
        sess["platform_session_version"] = 1
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    return client


def test_email_log_shows_status_and_resends_a_failure(shop, monkeypatch):
    calls = {"n": 0}

    def fake(to_email, subject, html, smtp):
        calls["n"] += 1
        if calls["n"] <= 2:
            return False, "mailbox busy"
        return True, ""

    monkeypatch.setattr("services.notifications.engine.deliver", fake)
    notify_shop_registered(shop["tenant"]["id"], shop["platform_id"])
    client = _platform_client(shop["platform_id"])
    page = client.get("/platform/notifications/history")
    body = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Email log" in body
    assert "asha-notify@vera.local" in body
    assert "Failed" in body
    assert "Resend" in body
    failed_only = client.get("/platform/notifications/history?status=failed&q=asha-notify")
    failed_html = failed_only.get_data(as_text=True)
    assert "asha-notify@vera.local" in failed_html
    assert "Page 1 of 1" in failed_html
    sent_only = client.get("/platform/notifications/history?status=sent")
    assert "No emails match this filter." in sent_only.get_data(as_text=True)
    logs = [row for row in notification_model.list_logs() if row["shop_code"] == CODE]
    shop_log = next(row for row in logs if row["recipient"] == "asha-notify@vera.local")
    detail = client.get("/platform/notifications/history/%s" % shop_log["id"])
    assert detail.status_code == 200
    assert b"mailbox busy" in detail.data
    assert b"Resend to asha-notify@vera.local" in detail.data
    resent = client.post(
        "/platform/notifications/history/%s/retry" % shop_log["id"],
        data={"csrf_token": "tok"},
        follow_redirects=True,
    )
    resent_html = resent.get_data(as_text=True)
    assert "Mail resent to asha-notify@vera.local." in resent_html
    assert "Sent" in resent_html
    assert "Resend to asha-notify@vera.local" not in resent_html
    sent_again = client.post(
        "/platform/notifications/history/%s/retry" % notification_model.find_log(
            "SHOP_REGISTERED", shop_log["template_id"], shop["tenant"]["id"]
        )["id"],
        data={"csrf_token": "tok"},
        follow_redirects=True,
    )
    assert "already sent" in sent_again.get_data(as_text=True)
    guest = app.test_client()
    blocked = guest.get("/platform/notifications/history")
    assert blocked.status_code in (302, 401)
    assert "/platform/login" in blocked.headers.get("Location", "")


def test_profile_and_template_pages(shop):
    updated = platform_user_model.update_profile(
        shop["platform_id"],
        "Nia Platform",
        "notifyadmin",
        PLATFORM_EMAIL,
        "9876543210",
    )
    assert updated["full_name"] == "Nia Platform"
    assert updated["mobile"] == "9876543210"
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["platform_user_id"] = shop["platform_id"]
        sess["platform_email"] = PLATFORM_EMAIL
        sess["platform_session_version"] = 1
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    page = client.get("/platform/notifications")
    assert page.status_code == 200
    assert b"SHOP_REGISTERED" in page.data
    assert b"SUBSCRIPTION_EXPIRED" in page.data
    templates = notification_model.list_templates(event_code="SHOP_REGISTERED")
    edit = client.get("/platform/notifications/%s" % templates[0]["id"])
    assert edit.status_code == 200
    assert b"activation_url" in edit.data or b"super_admin_name" in edit.data
    bad = client.post(
        "/platform/notifications/%s" % templates[0]["id"],
        data={
            "csrf_token": "tok",
            "action": "save",
            "name": templates[0]["name"],
            "subject": templates[0]["subject"],
            "body_html": templates[0]["body_html"] + "{{password}}",
            "is_enabled": "1",
        },
    )
    assert b"Unsupported token" in bad.data
    profile = client.get("/platform/profile")
    assert profile.status_code == 200
    assert b"Nia Platform" in profile.data
