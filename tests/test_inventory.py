import time
from decimal import Decimal

import pytest
from flask import g, session
from werkzeug.security import generate_password_hash

from db import get_db_connection
from models import inventory_model, tenant_model
from utils.schema import ensure_schema
from utils.test_db import assert_test_database


CODES = ("STKA", "STKB")
_HEALTHY = 25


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
            for table in ("stock_movements", "products", "users", "audit_log"):
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
                    """,
                    (table,),
                )
                if cur.fetchone()["c"]:
                    cur.execute("DELETE FROM `%s` WHERE tenant_id IN (%s)" % (table, fmt), ids)
            cur.execute("DELETE FROM tenants WHERE shop_code IN (%s, %s)", CODES)
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def shops():
    ensure_schema()
    _cleanup()
    tenant_a = tenant_model.create_tenant("Stock A", shop_code=CODES[0])
    tenant_b = tenant_model.create_tenant("Stock B", shop_code=CODES[1])
    conn = _conn()
    cur = conn.cursor()
    try:
        _insert(cur, tenant_a["id"], "Aaa Fallback", "STK-FALL", 2, "1.50", 4, 0)
        _insert(cur, tenant_a["id"], "Aaa Explicit Low", "STK-ELOW", 3, "2.00", 1, 10)
        _insert(cur, tenant_a["id"], "Aaa Explicit Ok", "STK-EOK", 5, "4.00", 20, 2)
        _insert(cur, tenant_a["id"], "Aaa Out Zero", "STK-OUT0", 0, "9.00", 0, 0)
        _insert(cur, tenant_a["id"], "Aaa Out Set", "STK-OUT1", 0, "9.00", 1, 8)
        for n in range(1, _HEALTHY + 1):
            _insert(
                cur,
                tenant_a["id"],
                "Bbb Healthy %02d" % n,
                "STK-H%02d" % n,
                20,
                "10.00",
                0,
                0,
            )
        _insert(cur, tenant_b["id"], "Aaa Fallback", "STK-FALL", 1, "99.00", 1, 0)
        conn.commit()
    finally:
        cur.close()
        conn.close()
    yield tenant_a, tenant_b
    _cleanup()


def _insert(cur, tenant_id, name, sku, qty, cost, reorder, threshold):
    cur.execute(
        """
        INSERT INTO products
            (tenant_id, name, sku, stock_qty, cost_price, selling_price, reorder_level, low_stock_threshold, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'active')
        """,
        (tenant_id, name, sku, qty, cost, cost, reorder, threshold),
    )


def _ctx(tenant_id, role="admin"):
    from flask import Flask

    app = Flask(__name__)
    app.secret_key = "inventory-test"
    ctx = app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = role
    g.tenant_id = tenant_id
    return ctx


def _expected_kpis():
    return {
        "total": 5 + _HEALTHY,
        "low_stock": 4,
        "out_of_stock": 2,
        "inventory_value": Decimal("5029.00"),
    }


def test_threshold_fallback_explicit_and_out_of_stock(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        rows = {row["name"]: row for row in inventory_model.get_low_stock()}
        assert rows["Aaa Fallback"]["threshold"] == 4
        assert rows["Aaa Explicit Low"]["threshold"] == 10
        assert "Aaa Explicit Ok" not in rows
        assert rows["Aaa Out Zero"]["threshold"] == 0
        assert rows["Aaa Out Set"]["threshold"] == 8
        assert set(rows) == {
            "Aaa Fallback",
            "Aaa Explicit Low",
            "Aaa Out Zero",
            "Aaa Out Set",
        }
        kpis = inventory_model.get_stock_kpis()
        assert kpis == _expected_kpis()
        from models.dashboard_model import DashboardQueries
        from models.report_model import low_stock_report
        from services.dashboard.business_health_service import BusinessHealthService

        conn = get_db_connection()
        cur = conn.cursor()
        try:
            snap = DashboardQueries(cur).snapshot_counts()
            listed = DashboardQueries(cur).low_stock_products(limit=20)
            health = BusinessHealthService._score(cur)
        finally:
            cur.close()
            conn.close()
        assert snap["products"] == 30
        assert snap["low_stock"] == 4
        listed_by_name = {row["name"]: row for row in listed}
        assert set(listed_by_name) == set(rows)
        assert listed_by_name["Aaa Fallback"]["low_stock_threshold"] == 4
        assert listed_by_name["Aaa Explicit Low"]["low_stock_threshold"] == 10
        report = {row["name"]: row["threshold"] for row in low_stock_report()}
        assert report["Aaa Fallback"] == 4
        assert "Aaa Explicit Ok" not in report
        assert health["score"] <= 100
    finally:
        ctx.pop()


def test_kpis_ignore_search_and_page_and_stay_tenant_scoped(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        first = inventory_model.get_stock_kpis()
        page_rows = inventory_model.get_stock_on_hand("", 25, 0)
        next_rows = inventory_model.get_stock_on_hand("", 25, 25)
        searched = inventory_model.get_stock_on_hand("Aaa Fallback", 25, 0)
        assert inventory_model.get_stock_kpis() == first
        assert inventory_model.get_stock_count("") == 30
        assert inventory_model.get_stock_count("Aaa Fallback") == 1
        assert len(page_rows) == 25
        assert len(next_rows) == 5
        assert page_rows[0]["name"] == "Aaa Explicit Low"
        assert next_rows[-1]["name"] == "Bbb Healthy 25"
        assert [row["name"] for row in searched] == ["Aaa Fallback"]
        assert Decimal(str(searched[0]["cost_price"])) == Decimal("1.50")
        assert inventory_model.get_stock_kpis() == _expected_kpis()
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"])
    try:
        assert inventory_model.get_stock_count("") == 1
        assert inventory_model.get_stock_count("Aaa Fallback") == 1
        assert inventory_model.get_stock_count("Bbb Healthy") == 0
        other = inventory_model.get_stock_on_hand("", 25, 0)
        assert len(other) == 1
        assert Decimal(str(other[0]["cost_price"])) == Decimal("99.00")
        kpis = inventory_model.get_stock_kpis()
        assert kpis["total"] == 1
        assert kpis["low_stock"] == 1
        assert kpis["out_of_stock"] == 0
        assert kpis["inventory_value"] == Decimal("99.00")
        assert inventory_model.get_low_stock()[0]["name"] == "Aaa Fallback"
    finally:
        ctx.pop()


def _user(cur, tenant_id, username, role_name):
    cur.execute("SELECT id FROM roles WHERE name=%s LIMIT 1", (role_name,))
    role = cur.fetchone()
    cur.execute(
        """
        INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, email)
        VALUES (%s, %s, %s, %s, 1, 'active', %s)
        """,
        (
            tenant_id,
            username,
            generate_password_hash("secret12"),
            role["id"],
            username + "@vera.local",
        ),
    )
    return cur.lastrowid


def _client(tenant_id, user_id, role):
    from app import app

    client = app.test_client()
    with client.session_transaction() as sess:
        sess["tenant_id"] = tenant_id
        sess["user_id"] = user_id
        sess["role"] = role
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    return client


def test_stock_page_pagination_empty_search_and_staff_cannot_adjust(shops, monkeypatch):
    from app import app

    tenant_a, _tenant_b = shops
    monkeypatch.setattr(
        "models.subscription_model.access",
        lambda _tid: {
            "allowed": True,
            "status": "active",
            "tenant_status": "active",
            "allow_pos": True,
            "allow_production": True,
            "allow_services": True,
        },
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        admin_id = _user(cur, tenant_a["id"], "stk_admin", "admin")
        staff_id = _user(cur, tenant_a["id"], "stk_staff", "staff")
        conn.commit()
    finally:
        cur.close()
        conn.close()

    admin = _client(tenant_a["id"], admin_id, "admin")
    page_one = admin.get("/stock")
    assert page_one.status_code == 200
    body = page_one.get_data(as_text=True)
    assert "Page 1 of 2" in body
    assert "5,029.00" in body
    assert "Aaa Explicit Low" in body
    assert "Bbb Healthy 25" not in body

    page_two = admin.get("/stock?page=2")
    assert page_two.status_code == 200
    second = page_two.get_data(as_text=True)
    assert "Page 2 of 2" in second
    assert "5,029.00" in second
    assert "Bbb Healthy 25" in second
    assert "Aaa Explicit Low" not in second
    assert "href=\"/stock?page=1&amp;q=\"" in second or "href=\"/stock?q=&amp;page=1\"" in second

    invalid = admin.get("/stock?page=-8")
    assert "Page 1 of 2" in invalid.get_data(as_text=True)
    garbage = admin.get("/stock?page=abc")
    assert "Page 1 of 2" in garbage.get_data(as_text=True)

    far = admin.get("/stock?page=999")
    far_body = far.get_data(as_text=True)
    assert "Page 2 of 2" in far_body
    assert "5,029.00" in far_body

    filtered = admin.get("/stock?q=Aaa+Fallback&page=4")
    filtered_body = filtered.get_data(as_text=True)
    assert "Page 1 of 1" in filtered_body
    assert "Aaa Fallback" in filtered_body
    assert "Bbb Healthy 01" not in filtered_body
    assert "5,029.00" in filtered_body
    assert "q=Aaa+Fallback" in filtered_body or "q=Aaa%20Fallback" in filtered_body or "q=Aaa Fallback" in filtered_body

    empty = admin.get("/stock?q=no-such-stock-item")
    empty_body = empty.get_data(as_text=True)
    assert "No products match your search." in empty_body
    assert "Page 1 of 1" in empty_body
    assert "5,029.00" in empty_body

    staff = _client(tenant_a["id"], staff_id, "staff")
    view = staff.get("/stock")
    assert view.status_code == 200
    assert "Adjust stock" not in view.get_data(as_text=True)
    assert staff.get("/stock/adjust").status_code == 403
    denied = staff.post(
        "/stock/adjust",
        data={"csrf_token": "tok", "product_id": "1", "direction": "in", "quantity": "1", "reason": "nope"},
    )
    assert denied.status_code == 403
