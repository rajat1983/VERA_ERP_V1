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

from flask import session

from app import app
from db import get_db_connection
from models import subscription_model, tenant_model
from utils.schema import ensure_schema
from utils.test_db import assert_test_database


CODES = ("PLOVA", "PLOVB")
PLATFORM_EMAIL = "platform-overview-test@vera.local"


def _conn():
    return get_db_connection()


def _cleanup():
    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM tenants WHERE shop_code IN (%s, %s)", CODES)
        ids = [row["id"] for row in cur.fetchall()]
        if ids:
            fmt = ",".join(["%s"] * len(ids))
            for table in (
                "subscription_events",
                "platform_payments",
                "platform_invoices",
                "subscriptions",
                "product_categories",
                "product_units",
                "product_types",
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
                    cur.execute(f"DELETE FROM `{table}` WHERE tenant_id IN ({fmt})", ids)
            cur.execute("DELETE FROM tenants WHERE shop_code IN (%s, %s)", CODES)
        cur.execute("DELETE FROM platform_users WHERE email=%s", (PLATFORM_EMAIL,))
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _platform_user():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_users (email, username, password_hash, full_name, is_active)
            VALUES (%s, %s, %s, %s, 1)
            """,
            (
                PLATFORM_EMAIL,
                "plovtest",
                generate_password_hash("overview-test-pass"),
                "Overview Tester",
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("VERA_AUTH", "1")
    ensure_schema()
    _cleanup()
    user_id = _platform_user()
    yield user_id
    _cleanup()


def _client():
    return app.test_client()


def test_unauthenticated_overview_redirects_to_platform_login(env):
    client = _client()
    resp = client.get("/platform/", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/platform/login" in (resp.headers.get("Location") or "")


def test_shop_user_session_cannot_open_platform(env):
    client = _client()
    with client.session_transaction() as sess:
        sess["user_id"] = 99
        sess["tenant_id"] = 1
        sess["role"] = "admin"
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    resp = client.get("/platform/", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/platform/login" in (resp.headers.get("Location") or "")


def test_platform_session_reaches_overview_without_shop_subscription(env):
    client = _client()
    with client.session_transaction() as sess:
        sess["platform_user_id"] = env
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    resp = client.get("/platform/", follow_redirects=False)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Total shops" in body
    assert "Plan pending" in body
    assert "integrity=" in body
    assert "crossorigin=" in body
    assert "method=\"post\"" in body.lower() or "method=post" in body.lower()
    assert "/platform/logout" in body


def test_shop_counts_total_active_suspended(env):
    before = tenant_model.counts()
    a = tenant_model.create_tenant("Overview A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Overview B", shop_code=CODES[1])
    after_create = tenant_model.counts()
    assert after_create["total"] == before["total"] + 2
    assert after_create["active"] == before["active"] + 2
    tenant_model.set_status(b["id"], "suspended")
    after_suspend = tenant_model.counts()
    assert after_suspend["total"] == before["total"] + 2
    assert after_suspend["active"] == before["active"] + 1
    assert after_suspend["suspended"] == before["suspended"] + 1
    assert a["id"] and b["id"]


def test_subscription_overview_counts_match_stored_plans(env):
    before = subscription_model.overview_counts()
    tenant = tenant_model.create_tenant("Overview Sub", shop_code=CODES[0])
    after_shop = subscription_model.overview_counts()
    assert after_shop["none"] == before["none"] + 1
    plans = subscription_model.list_plans()
    assert plans
    subscription_model.ensure_pending(tenant["id"], plans[0]["id"])
    after_pending = subscription_model.overview_counts()
    assert after_pending["pending"] == before["pending"] + 1
    assert after_pending["none"] == before["none"]
    subscription_model.activate(tenant["id"], plans[0]["id"], note="test")
    after_active = subscription_model.overview_counts()
    assert after_active["active"] == before["active"] + 1
    assert after_active["pending"] == before["pending"]


def test_get_logout_is_rejected_and_post_logout_needs_csrf(env):
    client = _client()
    with client.session_transaction() as sess:
        sess["platform_user_id"] = env
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    get_resp = client.get("/platform/logout", follow_redirects=False)
    assert get_resp.status_code == 405
    with client.session_transaction() as sess:
        assert sess.get("platform_user_id") == env
    missing = client.post("/platform/logout", follow_redirects=False)
    assert missing.status_code == 400
    with client.session_transaction() as sess:
        assert sess.get("platform_user_id") == env
    ok = client.post(
        "/platform/logout",
        data={"csrf_token": "tok"},
        follow_redirects=False,
    )
    assert ok.status_code in (302, 303)
    assert "/platform/login" in (ok.headers.get("Location") or "")
    with client.session_transaction() as sess:
        assert not sess.get("platform_user_id")


def test_layout_uses_sri_and_post_logout():
    html = open("templates/platform/layout.html", encoding="utf-8").read()
    assert "integrity=\"sha384-QWTKZyjpPEjISv5WaRU9OFeRpok6YctnYmDr5pNlyT2bRjXh0JMhjY6hW+ALEwIH\"" in html
    assert "integrity=\"sha384-YvpcrYf0tY3lHB60NNkmXc5s9fDVZLESaAA55NDzOxhy9GkcIdslK1eN7N6jIeHz\"" in html
    assert "integrity=\"sha384-XGjxtQfXaH2tnPFa9x+ruJTuLE3Aa6LhHSWRr1XeTyhezb4abCG4ccI5AkVDxqC+\"" in html
    assert html.count("crossorigin=\"anonymous\"") >= 3
    assert 'method="post"' in html
    assert "platform.logout" in html
    controller = open("controllers/platform_controller.py", encoding="utf-8").read()
    assert '@platform_bp.route("/logout", methods=["POST"])' in controller
    assert '@platform_bp.route("/logout", methods=["GET"' not in controller
    assert '@platform_bp.route("/logout", methods=["GET", "POST"])' not in controller
