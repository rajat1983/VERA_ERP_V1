import sys
import threading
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
from models import subscription_model, tenant_model, user_model
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

PLATFORM_EMAIL = "platform-shop-create@vera.local"
OWNER_PASS = "Secret9x"


def _conn():
    return get_db_connection()


def _cleanup():
    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id FROM tenants
            WHERE shop_code LIKE 'SHCR%%' OR shop_code LIKE 'SHCX%%'
            """
        )
        ids = [row["id"] for row in cur.fetchall()]
        cur.execute(
            """
            SELECT DISTINCT tenant_id AS id FROM users
            WHERE username LIKE 'shcr%%' OR email LIKE '%%@shcr.test'
            """
        )
        ids.extend(row["id"] for row in cur.fetchall() if row.get("id"))
        ids = list({int(i) for i in ids if i})
        if ids:
            fmt = ",".join(["%s"] * len(ids))
            for table in (
                "subscription_events",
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
            cur.execute(f"DELETE FROM tenants WHERE id IN ({fmt})", ids)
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
            (PLATFORM_EMAIL, "shcrplat", generate_password_hash("overview-test-pass"), "Shop Create Tester"),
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


def _platform_session(client, user_id):
    with client.session_transaction() as sess:
        sess["platform_user_id"] = user_id
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()


def _form(**overrides):
    data = {
        "name": "Create Shop",
        "shop_code": "SHCR01",
        "shop_type": "grocery",
        "owner_name": "Owner One",
        "owner_username": "shcradmin",
        "owner_email": "owner@shcr.test",
        "owner_password": OWNER_PASS,
        "csrf_token": "tok",
    }
    data.update(overrides)
    return data


def test_platform_session_required_and_csrf(env):
    client = _client()
    anon = client.get("/platform/shops/add", follow_redirects=False)
    assert anon.status_code in (302, 303)
    assert "/platform/login" in (anon.headers.get("Location") or "")
    with client.session_transaction() as sess:
        sess["user_id"] = 99
        sess["tenant_id"] = 1
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    shop_user = client.get("/platform/shops/add", follow_redirects=False)
    assert shop_user.status_code in (302, 303)
    _platform_session(client, env)
    ok = client.get("/platform/shops/add", follow_redirects=False)
    assert ok.status_code == 200
    denied = client.post("/platform/shops/add", data=_form(csrf_token="bad"), follow_redirects=False)
    assert denied.status_code == 400


def test_successful_shop_and_pending_subscription(env):
    client = _client()
    _platform_session(client, env)
    resp = client.post("/platform/shops/add", data=_form(), follow_redirects=False)
    assert resp.status_code in (302, 303)
    shop = tenant_model.get_by_shop_code("SHCR01")
    assert shop
    assert shop["shop_type"] == "grocery"
    users = tenant_model.list_shop_users(shop["id"])
    assert len(users) == 1
    assert users[0]["username"] == "shcradmin"
    assert users[0]["role"] == "admin"
    sub = subscription_model.get_for_tenant(shop["id"])
    assert sub
    assert (sub.get("status") or "").lower() == "pending"
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS c FROM product_units WHERE tenant_id=%s", (shop["id"],))
        assert cur.fetchone()["c"] >= 1
        cur.execute("SELECT COUNT(*) AS c FROM company WHERE tenant_id=%s", (shop["id"],))
        assert cur.fetchone()["c"] == 1
    finally:
        cur.close()
        conn.close()


def test_missing_and_invalid_fields(env):
    client = _client()
    _platform_session(client, env)
    missing = client.post("/platform/shops/add", data=_form(name=""), follow_redirects=False)
    assert missing.status_code == 200
    assert b"Shop name is required" in missing.get_data()
    assert tenant_model.get_by_shop_code("SHCR01") is None
    bad_email = client.post(
        "/platform/shops/add",
        data=_form(owner_email="not-an-email"),
        follow_redirects=False,
    )
    assert b"valid email" in bad_email.get_data()
    weak = client.post(
        "/platform/shops/add",
        data=_form(owner_password="short"),
        follow_redirects=False,
    )
    body = weak.get_data(as_text=True)
    assert "Password must be at least 8 characters" in body
    assert 'name="owner_password"' in body
    assert "short" not in body
    bad_type = client.post(
        "/platform/shops/add",
        data=_form(shop_type="not-a-type"),
        follow_redirects=False,
    )
    assert b"valid shop type" in bad_type.get_data()
    assert tenant_model.get_by_shop_code("SHCR01") is None
    bad_code = client.post(
        "/platform/shops/add",
        data=_form(shop_code="ab"),
        follow_redirects=False,
    )
    assert b"3 to 16" in bad_code.get_data()
    preserved = bad_code.get_data(as_text=True)
    assert "Create Shop" in preserved
    assert 'value="ab"' in preserved or 'value="AB"' in preserved


def test_duplicate_custom_shop_code(env):
    tenant_model.create_tenant("Existing", shop_code="SHCR01", shop_type="general")
    client = _client()
    _platform_session(client, env)
    resp = client.post("/platform/shops/add", data=_form(), follow_redirects=False)
    assert resp.status_code == 200
    assert b"already in use" in resp.get_data()
    users = tenant_model.list_shop_users(tenant_model.get_by_shop_code("SHCR01")["id"])
    assert users == [] or all(u["username"] != "shcradmin" for u in users)


def test_concurrent_automatic_shop_codes(env):
    results = []
    errors = []

    def worker(n):
        try:
            payload = tenant_model.parse_shop_create_form(
                {
                    "name": "Concurrent %s" % n,
                    "shop_code": "  ",
                    "shop_type": "general",
                    "owner_name": "Owner %s" % n,
                    "owner_username": "shcrconc%s" % n,
                    "owner_email": "conc%s@shcr.test" % n,
                    "owner_password": OWNER_PASS,
                }
            )
            results.append(tenant_model.provision_shop(payload)["shop_code"])
        except Exception as exc:
            errors.append(str(exc))

    t1 = threading.Thread(target=worker, args=(1,))
    t2 = threading.Thread(target=worker, args=(2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert not errors
    assert len(results) == 2
    assert results[0] != results[1]


def test_owner_creation_failure_rolls_back(env, monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("owner failed")

    monkeypatch.setattr(user_model, "insert_shop_owner", boom)
    payload = tenant_model.parse_shop_create_form(_form())
    with pytest.raises(ValueError, match="owner failed"):
        tenant_model.provision_shop(payload)
    assert tenant_model.get_by_shop_code("SHCR01") is None
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS c FROM product_units pu JOIN tenants t ON t.id=pu.tenant_id WHERE t.shop_code='SHCR01'")
        assert cur.fetchone()["c"] == 0
    finally:
        cur.close()
        conn.close()


def test_subscription_creation_failure_rolls_back(env, monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("subscription failed")

    monkeypatch.setattr(subscription_model, "ensure_pending_on_cursor", boom)
    payload = tenant_model.parse_shop_create_form(
        _form(shop_code="SHCR02", owner_username="shcradmin2", owner_email="two@shcr.test")
    )
    with pytest.raises(ValueError, match="subscription failed"):
        tenant_model.provision_shop(payload)
    assert tenant_model.get_by_shop_code("SHCR02") is None
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS c FROM users WHERE username='shcradmin2'")
        assert cur.fetchone()["c"] == 0
        cur.execute("SELECT COUNT(*) AS c FROM product_units pu JOIN tenants t ON t.id=pu.tenant_id WHERE t.shop_code='SHCR02'")
        assert cur.fetchone()["c"] == 0
    finally:
        cur.close()
        conn.close()


def test_abort_new_tenant_does_not_delete_unrelated(env):
    keep = tenant_model.create_tenant("Keep Me", shop_code="SHCR99")
    tenant_model.abort_new_tenant(keep["id"], "OTHERCODE")
    assert tenant_model.get_by_shop_code("SHCR99")
    tenant_model.abort_new_tenant(keep["id"], "SHCR99")
    assert tenant_model.get_by_shop_code("SHCR99") is None


def test_tenant_isolation_of_created_owners(env):
    a = tenant_model.provision_shop(
        tenant_model.parse_shop_create_form(_form(shop_code="SHCXA", owner_username="shcra", owner_email="a@shcr.test"))
    )
    b = tenant_model.provision_shop(
        tenant_model.parse_shop_create_form(
            _form(
                name="Shop B",
                shop_code="SHCXB",
                owner_username="shcrb",
                owner_email="b@shcr.test",
            )
        )
    )
    users_a = tenant_model.list_shop_users(a["id"])
    users_b = tenant_model.list_shop_users(b["id"])
    assert [u["username"] for u in users_a] == ["shcra"]
    assert [u["username"] for u in users_b] == ["shcrb"]
    assert users_a[0]["id"] != users_b[0]["id"]
    sub_a = subscription_model.get_for_tenant(a["id"])
    sub_b = subscription_model.get_for_tenant(b["id"])
    assert sub_a["id"] != sub_b["id"]
    assert sub_a["status"] == "pending"
    assert sub_b["status"] == "pending"
