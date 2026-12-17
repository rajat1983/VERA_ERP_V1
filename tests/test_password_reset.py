import pytest
from werkzeug.security import check_password_hash

from app import app
from db import get_db_connection
from models import subscription_model, tenant_model, user_model
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

CODE = "PWRST1"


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
            for table in ("subscription_events", "subscriptions", "users", "audit_log", "company"):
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
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def shop():
    ensure_schema()
    _cleanup()
    tenant = tenant_model.create_tenant("Reset Shop", shop_code=CODE)
    roles = {row["name"]: row["id"] for row in user_model.list_roles()}
    plans = subscription_model.list_plans()
    subscription_model.ensure_pending(tenant["id"], plans[0]["id"])
    subscription_model.activate(tenant["id"], plans[0]["id"])
    user_id = user_model.create_user(
        "resetuser",
        "Oldpass1",
        roles["admin"],
        full_name="Reset User",
        email="reset-user@vera.local",
        tenant_id=tenant["id"],
    )
    yield {"tenant": tenant, "user_id": user_id}
    _cleanup()


def test_login_page_links_to_forgot_password():
    client = app.test_client()
    response = client.get("/login")
    assert response.status_code == 200
    assert b"Forgot password?" in response.data
    assert b"/login/forgot" in response.data


def test_reset_changes_password_once_and_hides_unknown_accounts(shop):
    assert user_model.find_shop_user_for_reset(CODE, "missing") is None
    assert user_model.find_shop_user_for_reset("NOSUCH", "resetuser") is None
    found = user_model.find_shop_user_for_reset(CODE, "reset-user@vera.local")
    assert found["id"] == shop["user_id"]
    token = user_model.issue_setup_token(found["id"])
    user_model.reset_password_with_token(token, "Newpass99")
    with pytest.raises(ValueError, match="already been used"):
        user_model.reset_password_with_token(token, "Newpass99")
    signed = user_model.authenticate(CODE, "resetuser", "Newpass99")
    assert signed is not None
    assert user_model.authenticate(CODE, "resetuser", "Oldpass1") is None
    conn = _conn()
    cur = conn.cursor()
    cur.execute("SELECT password_hash, status, is_active FROM users WHERE id=%s", (shop["user_id"],))
    row = cur.fetchone()
    cur.close()
    conn.close()
    assert check_password_hash(row["password_hash"], "Newpass99")
    assert row["status"] == "active"
    assert row["is_active"] == 1


def test_direct_reset_matches_username_and_email(shop):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "tok"
    wrong = client.post(
        "/login/forgot",
        data={
            "csrf_token": "tok",
            "intent": "direct",
            "shop_code": CODE,
            "username": "resetuser",
            "email": "other@vera.local",
            "password": "Newpass99",
            "confirm_password": "Newpass99",
        },
    )
    assert wrong.status_code == 200
    assert b"do not match an active account" in wrong.data
    assert user_model.authenticate(CODE, "resetuser", "Oldpass1") is not None
    ok = client.post(
        "/login/forgot",
        data={
            "csrf_token": "tok",
            "intent": "direct",
            "shop_code": CODE,
            "username": "resetuser",
            "email": "reset-user@vera.local",
            "password": "Newpass99",
            "confirm_password": "Newpass99",
        },
        follow_redirects=True,
    )
    assert ok.status_code == 200
    assert b"Your password is updated" in ok.data
    assert user_model.authenticate(CODE, "resetuser", "Newpass99") is not None
    assert user_model.authenticate(CODE, "resetuser", "Oldpass1") is None


def test_forgot_form_does_not_reveal_whether_the_account_exists(shop, monkeypatch):
    monkeypatch.setattr(
        "services.notifications.delivery.deliver",
        lambda *_args, **_kwargs: (True, None),
    )
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "tok"
    missing = client.post(
        "/login/forgot",
        data={"csrf_token": "tok", "shop_code": CODE, "username": "nobody"},
        follow_redirects=True,
    )
    known = client.post(
        "/login/forgot",
        data={"csrf_token": "tok", "shop_code": CODE, "username": "resetuser"},
        follow_redirects=True,
    )
    assert missing.status_code == 200
    assert known.status_code == 200
    assert b"If that shop account has an email" in missing.data
    assert b"If that shop account has an email" in known.data
    assert b"reset-user@vera.local" not in known.data
