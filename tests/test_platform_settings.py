import hashlib
import hmac
import logging
import os
import sys
import time
from types import ModuleType

import pytest
from werkzeug.security import generate_password_hash

if "requests" not in sys.modules:
    dummy = ModuleType("requests")
    dummy.get = dummy.post = lambda *args, **kwargs: None
    sys.modules["requests"] = dummy
if "bs4" not in sys.modules:
    dummy_bs4 = ModuleType("bs4")
    dummy_bs4.BeautifulSoup = object
    sys.modules["bs4"] = dummy_bs4

from app import app
from db import get_db_connection
from models import platform_settings_model, platform_user_model
from utils.razorpay import verify_checkout_signature, verify_webhook_signature
from utils.schema import ensure_schema
from utils.security import assert_production_safe
from utils.settings_crypto import ENC_PREFIX, decrypt_secret, is_encrypted
from utils.test_db import assert_test_database

PLATFORM_EMAIL = "platform-settings-test@vera.local"
OTHER_EMAIL = "platform-settings-other@vera.local"
PASSWORD = "settings-test-pass"
NEW_PASSWORD = "CorrectHorseBattery1"
ENC_KEY = "vera-test-settings-encryption-key"
GSTIN_OK = "27AAPFU0939F1ZV"


def _conn():
    return get_db_connection()


def _cleanup():
    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "DELETE FROM platform_users WHERE email IN (%s, %s, %s, %s)",
            (PLATFORM_EMAIL, OTHER_EMAIL, "alpha@vera.local", "alpha2@vera.local"),
        )
        cur.execute("DELETE FROM audit_log WHERE username=%s", (PLATFORM_EMAIL,))
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _snapshot_settings():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT setting_key, setting_value FROM platform_settings")
        return {row["setting_key"]: row["setting_value"] for row in cur.fetchall()}
    finally:
        cur.close()
        conn.close()


def _restore_settings(snapshot):
    conn = _conn()
    cur = conn.cursor()
    try:
        for key, value in snapshot.items():
            cur.execute(
                """
                INSERT INTO platform_settings (setting_key, setting_value)
                VALUES (%s, %s)
                ON DUPLICATE KEY UPDATE setting_value=VALUES(setting_value)
                """,
                (key, value),
            )
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _insert_user(email, username, password=PASSWORD):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_users (email, username, password_hash, full_name, is_active)
            VALUES (%s, %s, %s, %s, 1)
            """,
            (email, username, generate_password_hash(password), "Settings Tester"),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("VERA_AUTH", "1")
    snapshot = _snapshot_settings()
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", ENC_KEY)
    ensure_schema()
    _cleanup()
    user_id = _insert_user(PLATFORM_EMAIL, "platset")
    yield {"user_id": user_id, "snapshot": snapshot}
    os.environ["VERA_ENV"] = "development"
    _restore_settings(snapshot)
    _cleanup()


def _client():
    return app.test_client()


def _session(client, user_id, version=1):
    with client.session_transaction() as sess:
        sess["platform_user_id"] = user_id
        sess["platform_email"] = PLATFORM_EMAIL
        sess["platform_session_version"] = version
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()


def _settings_payload(**overrides):
    data = {
        "csrf_token": "tok",
        "intent": "settings",
        "default_grace_days": "7",
        "support_email": "help@vera.local",
        "platform_gstin": GSTIN_OK,
        "razorpay_key_id": "rzp_test_settings1",
        "razorpay_key_secret": "",
        "razorpay_webhook_secret": "",
    }
    data.update(overrides)
    return data


def test_invalid_grace_gstin_and_support_email(env):
    client = _client()
    _session(client, env["user_id"])
    grace = client.post("/platform/settings", data=_settings_payload(default_grace_days="-1"), follow_redirects=False)
    assert grace.status_code == 200
    assert b"Grace days" in grace.get_data()
    fractional = client.post("/platform/settings", data=_settings_payload(default_grace_days="7.5"), follow_redirects=False)
    assert b"whole number" in fractional.get_data()
    huge = client.post("/platform/settings", data=_settings_payload(default_grace_days="9999"), follow_redirects=False)
    assert b"between 0 and 365" in huge.get_data()
    gstin = client.post("/platform/settings", data=_settings_payload(platform_gstin="GSTIN123"), follow_redirects=False)
    assert b"GSTIN" in gstin.get_data()
    email = client.post("/platform/settings", data=_settings_payload(support_email="not-an-email"), follow_redirects=False)
    assert b"support email" in email.get_data()


def test_valid_settings_save_and_blank_secret_preservation(env):
    client = _client()
    _session(client, env["user_id"])
    first = client.post(
        "/platform/settings",
        data=_settings_payload(razorpay_key_secret="rzp_secret_value", razorpay_webhook_secret="whsec_value_ok"),
        follow_redirects=False,
    )
    assert first.status_code in (302, 303)
    assert platform_settings_model.get_value("razorpay_key_secret") == "rzp_secret_value"
    assert platform_settings_model.get_value("razorpay_webhook_secret") == "whsec_value_ok"
    second = client.post(
        "/platform/settings",
        data=_settings_payload(default_grace_days="14", razorpay_key_secret="", razorpay_webhook_secret=""),
        follow_redirects=False,
    )
    assert second.status_code in (302, 303)
    assert platform_settings_model.get_value("default_grace_days") == "14"
    assert platform_settings_model.get_value("razorpay_key_secret") == "rzp_secret_value"
    assert platform_settings_model.get_value("razorpay_webhook_secret") == "whsec_value_ok"


def test_encrypted_storage_and_credential_retrieval(env):
    platform_settings_model.save(
        platform_settings_model.parse_settings_form(
            {
                "default_grace_days": "7",
                "support_email": "",
                "platform_gstin": "",
                "razorpay_key_id": "rzp_test_enc",
                "razorpay_key_secret": "plain-secret-99",
                "razorpay_webhook_secret": "plain-webhook-99",
            }
        )
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT setting_value FROM platform_settings WHERE setting_key='razorpay_key_secret'"
        )
        stored = cur.fetchone()["setting_value"]
    finally:
        cur.close()
        conn.close()
    assert stored.startswith(ENC_PREFIX)
    assert "plain-secret-99" not in stored
    assert platform_settings_model.get_value("razorpay_key_secret") == "plain-secret-99"
    public = platform_settings_model.get_all()
    assert "plain-secret-99" not in str(public)
    assert public["has_key_secret"] is True
    assert "razorpay_key_secret" not in public


def test_plaintext_credential_migration(env):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_settings (setting_key, setting_value)
            VALUES ('razorpay_key_secret', 'legacy-plain-secret')
            ON DUPLICATE KEY UPDATE setting_value='legacy-plain-secret'
            """
        )
        conn.commit()
        migrated = platform_settings_model.migrate_plaintext_secrets_on_cursor(cur)
        conn.commit()
    finally:
        cur.close()
        conn.close()
    assert migrated >= 1
    assert platform_settings_model.get_value("razorpay_key_secret") == "legacy-plain-secret"
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT setting_value FROM platform_settings WHERE setting_key='razorpay_key_secret'"
        )
        stored = cur.fetchone()["setting_value"]
    finally:
        cur.close()
        conn.close()
    assert is_encrypted(stored)
    assert "legacy-plain-secret" not in stored


def test_no_secret_values_in_html_or_logs(env, caplog):
    platform_settings_model.save(
        platform_settings_model.parse_settings_form(
            {
                "default_grace_days": "7",
                "support_email": "",
                "platform_gstin": "",
                "razorpay_key_id": "rzp_test_html",
                "razorpay_key_secret": "html-secret-should-hide",
                "razorpay_webhook_secret": "",
            }
        )
    )
    client = _client()
    _session(client, env["user_id"])
    page = client.get("/platform/settings")
    html = page.get_data(as_text=True)
    assert "html-secret-should-hide" not in html
    assert "enc:v1:" not in html
    caplog.set_level(logging.ERROR)

    def boom(*args, **kwargs):
        raise RuntimeError("forced-fail")

    from controllers import platform_controller

    original = platform_controller.platform_settings_model.save
    platform_controller.platform_settings_model.save = boom
    try:
        with caplog.at_level(logging.ERROR):
            client.post(
                "/platform/settings",
                data=_settings_payload(razorpay_key_secret="posted-secret-xyz"),
                follow_redirects=False,
            )
    finally:
        platform_controller.platform_settings_model.save = original
    assert "posted-secret-xyz" not in caplog.text
    assert "html-secret-should-hide" not in caplog.text


def test_unknown_intent_rejected(env):
    client = _client()
    _session(client, env["user_id"])
    resp = client.post(
        "/platform/settings",
        data=_settings_payload(intent="wipe", default_grace_days="21"),
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    follow = client.get("/platform/settings")
    assert b"not allowed" in follow.get_data()
    assert platform_settings_model.get_value("default_grace_days") != "21"


def test_missing_and_invalid_csrf(env):
    client = _client()
    _session(client, env["user_id"])
    missing = client.post("/platform/settings", data={"intent": "settings", "default_grace_days": "9"}, follow_redirects=False)
    assert missing.status_code == 400
    bad = client.post(
        "/platform/settings",
        data=_settings_payload(csrf_token="wrong"),
        follow_redirects=False,
    )
    assert bad.status_code == 400


def test_password_change_rejects_wrong_current_and_weak(env):
    client = _client()
    _session(client, env["user_id"])
    wrong = client.post(
        "/platform/settings",
        data={
            "csrf_token": "tok",
            "intent": "password",
            "current_password": "nope",
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
        follow_redirects=True,
    )
    assert b"Current password is incorrect" in wrong.get_data()
    weak = client.post(
        "/platform/settings",
        data={
            "csrf_token": "tok",
            "intent": "password",
            "current_password": PASSWORD,
            "new_password": "password1234",
            "confirm_password": "password1234",
        },
        follow_redirects=True,
    )
    assert b"stronger password" in weak.get_data()
    mismatch = client.post(
        "/platform/settings",
        data={
            "csrf_token": "tok",
            "intent": "password",
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": "DifferentPass12",
        },
        follow_redirects=True,
    )
    assert b"confirmation do not match" in mismatch.get_data()
    short = client.post(
        "/platform/settings",
        data={
            "csrf_token": "tok",
            "intent": "password",
            "current_password": PASSWORD,
            "new_password": "short",
            "confirm_password": "short",
        },
        follow_redirects=True,
    )
    assert b"at least 12" in short.get_data()


def test_session_revoked_after_password_change(env):
    client = _client()
    _session(client, env["user_id"], version=1)
    other = _client()
    _session(other, env["user_id"], version=1)
    resp = client.post(
        "/platform/settings",
        data={
            "csrf_token": "tok",
            "intent": "password",
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    assert "/platform/login" in (resp.headers.get("Location") or "")
    blocked = other.get("/platform/settings", follow_redirects=False)
    assert blocked.status_code in (302, 303)
    assert "/platform/login" in (blocked.headers.get("Location") or "")
    assert platform_user_model.authenticate(PLATFORM_EMAIL, NEW_PASSWORD)


def test_duplicate_email_and_username_collision(env):
    other_id = _insert_user(OTHER_EMAIL, "platset-other")
    client = _client()
    _session(client, env["user_id"])
    dup = client.post(
        "/platform/settings",
        data={"csrf_token": "tok", "intent": "account", "email": OTHER_EMAIL},
        follow_redirects=True,
    )
    assert b"already in use" in dup.get_data()
    _insert_user("alpha@vera.local", "alpha")
    taken_name = "alpha-%s" % env["user_id"]
    _insert_user("alpha2@vera.local", taken_name)
    collided = client.post(
        "/platform/settings",
        data={"csrf_token": "tok", "intent": "account", "email": "alpha@example.com"},
        follow_redirects=True,
    )
    body = collided.get_data()
    assert b"already in use" in body or b"sign-in name" in body
    saved = platform_user_model.get_by_id(env["user_id"])
    assert saved["email"] == PLATFORM_EMAIL
    assert saved["username"] == "platset"


def test_audit_records_without_sensitive_values(env):
    client = _client()
    _session(client, env["user_id"])
    client.post(
        "/platform/settings",
        data=_settings_payload(razorpay_key_secret="audit-secret-never-store", default_grace_days="10"),
        follow_redirects=False,
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT action, module, entity, detail, username FROM audit_log
            WHERE username=%s AND module='platform' AND entity='settings'
            ORDER BY id DESC LIMIT 1
            """,
            (PLATFORM_EMAIL,),
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    assert row
    assert row["action"] == "UPDATE"
    assert "default_grace_days" in (row["detail"] or "")
    assert "audit-secret-never-store" not in (row["detail"] or "")
    assert "enc:v1:" not in (row["detail"] or "")


def test_settings_save_rollback_on_database_failure(env, monkeypatch):
    platform_settings_model.save(
        platform_settings_model.parse_settings_form(_settings_payload(default_grace_days="7", support_email="old@vera.local"))
    )
    from db import get_db_connection as real_conn

    def failing_conn():
        conn = real_conn()
        orig_cursor = conn.cursor

        def cursor(*args, **kwargs):
            cur = orig_cursor(*args, **kwargs)
            orig_execute = cur.execute

            def execute(sql, args=None):
                if args and args[0] == "support_email":
                    raise RuntimeError("forced db failure")
                if args is None:
                    return orig_execute(sql)
                return orig_execute(sql, args)

            cur.execute = execute
            return cur

        conn.cursor = cursor
        return conn

    monkeypatch.setattr(platform_settings_model, "get_db_connection", failing_conn)
    with pytest.raises(RuntimeError):
        platform_settings_model.save(
            platform_settings_model.parse_settings_form(
                _settings_payload(default_grace_days="30", support_email="new@vera.local")
            )
        )
    monkeypatch.undo()
    assert platform_settings_model.get_value("default_grace_days") == "7"
    assert platform_settings_model.get_value("support_email") == "old@vera.local"


def test_encrypted_secrets_work_with_razorpay_signatures(env):
    platform_settings_model.save(
        platform_settings_model.parse_settings_form(
            {
                "default_grace_days": "7",
                "support_email": "",
                "platform_gstin": GSTIN_OK,
                "razorpay_key_id": "rzp_test_sig",
                "razorpay_key_secret": "checkout-secret",
                "razorpay_webhook_secret": "webhook-secret",
            }
        )
    )
    order_id = "order_settings"
    payment_id = "pay_settings"
    sig = hmac.new(
        b"checkout-secret",
        ("%s|%s" % (order_id, payment_id)).encode(),
        hashlib.sha256,
    ).hexdigest()
    assert verify_checkout_signature(order_id, payment_id, sig)
    body = b'{"event":"payment.captured"}'
    wh = hmac.new(b"webhook-secret", body, hashlib.sha256).hexdigest()
    assert verify_webhook_signature(body, wh)
    assert not verify_webhook_signature(body, "nope")


def _production_env(monkeypatch, enc_key="vera-prod-settings-encryption-key"):
    monkeypatch.setenv("VERA_ENV", "production")
    monkeypatch.setenv("VERA_AUTH", "1")
    monkeypatch.setenv("FLASK_DEBUG", "0")
    monkeypatch.setenv("SECRET_KEY", "a-long-unique-production-secret")
    if not (os.environ.get("DB_HOST") or "").strip():
        monkeypatch.setenv("DB_HOST", "db")
    if not (os.environ.get("DB_USER") or "").strip():
        monkeypatch.setenv("DB_USER", "db")
    if not (os.environ.get("DB_PASSWORD") or "").strip():
        monkeypatch.setenv("DB_PASSWORD", "db")
    if not (os.environ.get("DB_NAME") or "").strip():
        monkeypatch.setenv("DB_NAME", "db")
    if enc_key is None:
        monkeypatch.delenv("SETTINGS_ENCRYPTION_KEY", raising=False)
    else:
        monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", enc_key)


def test_production_startup_without_encryption_key(monkeypatch):
    _production_env(monkeypatch, enc_key=None)
    with pytest.raises(SystemExit) as exc:
        assert_production_safe()
    assert "SETTINGS_ENCRYPTION_KEY" in str(exc.value)


def test_production_startup_with_invalid_encryption_key(monkeypatch):
    _production_env(monkeypatch, enc_key="short")
    with pytest.raises(SystemExit):
        assert_production_safe()
    _production_env(monkeypatch, enc_key="x" * 44)
    with pytest.raises(SystemExit):
        assert_production_safe()
    _production_env(monkeypatch, enc_key="ddev-local-only-settings-encryption-key")
    with pytest.raises(SystemExit):
        assert_production_safe()


def test_production_rejects_plaintext_credential_fallback(env, monkeypatch):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_settings (setting_key, setting_value)
            VALUES ('razorpay_key_secret', 'prod-plain-secret')
            ON DUPLICATE KEY UPDATE setting_value='prod-plain-secret'
            """
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    monkeypatch.setenv("VERA_ENV", "production")
    monkeypatch.setenv("DB_HOST", os.environ.get("DB_HOST") or "db")
    monkeypatch.setenv("DB_PORT", os.environ.get("DB_PORT") or "3306")
    monkeypatch.setenv("DB_USER", os.environ.get("DB_USER") or "db")
    monkeypatch.setenv("DB_PASSWORD", os.environ.get("DB_PASSWORD") or "db")
    monkeypatch.setenv("DB_NAME", os.environ.get("DB_NAME") or "db")
    with pytest.raises(ValueError):
        decrypt_secret("prod-plain-secret")
    with pytest.raises(ValueError):
        platform_settings_model.get_value("razorpay_key_secret")
    with pytest.raises(SystemExit) as exc:
        platform_settings_model.assert_production_secrets_migrated()
    assert "Plaintext Razorpay" in str(exc.value)


def test_local_development_configuration(env, monkeypatch):
    monkeypatch.setenv("VERA_ENV", "development")
    monkeypatch.delenv("SETTINGS_ENCRYPTION_KEY", raising=False)
    assert_production_safe()
    assert decrypt_secret("dev-plain-secret") == "dev-plain-secret"
    with pytest.raises(ValueError):
        platform_settings_model.save(
            platform_settings_model.parse_settings_form(
                _settings_payload(razorpay_key_secret="new-dev-secret")
            )
        )


def test_encrypted_credentials_readable_after_restart_same_key(env, monkeypatch):
    platform_settings_model.save(
        platform_settings_model.parse_settings_form(
            _settings_payload(razorpay_key_secret="restart-secret-ok", razorpay_webhook_secret="restart-wh-ok")
        )
    )
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", ENC_KEY)
    assert platform_settings_model.get_value("razorpay_key_secret") == "restart-secret-ok"
    assert platform_settings_model.get_value("razorpay_webhook_secret") == "restart-wh-ok"
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", "a-different-settings-key-xx")
    with pytest.raises(ValueError):
        platform_settings_model.get_value("razorpay_key_secret")
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", ENC_KEY)
    assert platform_settings_model.get_value("razorpay_key_secret") == "restart-secret-ok"


def test_audit_failure_rolls_back_security_sensitive_updates(env, monkeypatch):
    from db import get_db_connection as real_conn

    def failing_audit_conn():
        conn = real_conn()
        orig_cursor = conn.cursor

        def cursor(*args, **kwargs):
            cur = orig_cursor(*args, **kwargs)
            orig_execute = cur.execute

            def execute(sql, args=None):
                text = " ".join(sql.split())
                if "INSERT INTO audit_log" in text:
                    raise RuntimeError("audit down")
                if args is None:
                    return orig_execute(sql)
                return orig_execute(sql, args)

            cur.execute = execute
            return cur

        conn.cursor = cursor
        return conn

    monkeypatch.setattr(platform_settings_model, "get_db_connection", failing_audit_conn)
    monkeypatch.setattr(platform_user_model, "get_db_connection", failing_audit_conn)
    client = _client()
    _session(client, env["user_id"])
    before_grace = platform_settings_model.get_value("default_grace_days")
    settings_resp = client.post(
        "/platform/settings",
        data=_settings_payload(default_grace_days="33"),
        follow_redirects=True,
    )
    assert b"Could not save settings" in settings_resp.get_data()
    assert platform_settings_model.get_value("default_grace_days") == before_grace
    email_resp = client.post(
        "/platform/settings",
        data={"csrf_token": "tok", "intent": "account", "email": "new-audit@vera.local"},
        follow_redirects=True,
    )
    assert b"Could not update the email" in email_resp.get_data()
    saved = platform_user_model.get_by_id(env["user_id"])
    assert saved["email"] == PLATFORM_EMAIL
    pw_resp = client.post(
        "/platform/settings",
        data={
            "csrf_token": "tok",
            "intent": "password",
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
        follow_redirects=True,
    )
    assert b"Could not update the password" in pw_resp.get_data()
    assert platform_user_model.authenticate(PLATFORM_EMAIL, PASSWORD)
    assert not platform_user_model.authenticate(PLATFORM_EMAIL, NEW_PASSWORD)
