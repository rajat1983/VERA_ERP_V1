import threading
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


def _product_id(tenant_id, sku):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, stock_qty FROM products WHERE tenant_id=%s AND sku=%s",
            (tenant_id, sku),
        )
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def _movements(tenant_id, product_id):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT movement_type, quantity, remarks
            FROM stock_movements
            WHERE tenant_id=%s AND product_id=%s
            ORDER BY id
            """,
            (tenant_id, product_id),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _audits(tenant_id, product_id):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT action, module, entity, detail
            FROM audit_log
            WHERE tenant_id=%s AND entity='product' AND entity_id=%s AND action='STOCK_ADJUSTMENT'
            ORDER BY id
            """,
            (tenant_id, product_id),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def test_adjust_in_and_out_commit_stock_movement_and_audit(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        product = _product_id(tenant_a["id"], "STK-FALL")
        pid = product["id"]
        new_qty = inventory_model.adjust_stock(pid, "in", "5", "received recount")
        assert new_qty == 7
        saved = _product_id(tenant_a["id"], "STK-FALL")
        assert int(saved["stock_qty"]) == 7
        movements = _movements(tenant_a["id"], pid)
        assert len(movements) == 1
        assert movements[0]["movement_type"] == "adjustment"
        assert int(movements[0]["quantity"]) == 5
        assert movements[0]["remarks"] == "received recount"
        audits = _audits(tenant_a["id"], pid)
        assert len(audits) == 1
        detail = audits[0]["detail"]
        assert audits[0]["module"] == "inventory"
        assert "direction=IN" in detail
        assert "qty=5" in detail
        assert "previous=2" in detail
        assert "new=7" in detail
        assert "Aaa Fallback" in detail
        assert "id=%s" % pid in detail
        assert "received recount" in detail
        assert len(detail) <= 500

        new_qty = inventory_model.adjust_stock(pid, "out", 3, "damaged")
        assert new_qty == 4
        assert int(_product_id(tenant_a["id"], "STK-FALL")["stock_qty"]) == 4
        movements = _movements(tenant_a["id"], pid)
        assert len(movements) == 2
        assert int(movements[1]["quantity"]) == -3
        out_detail = _audits(tenant_a["id"], pid)[1]["detail"]
        assert "direction=OUT" in out_detail
        assert "previous=7" in out_detail
        assert "new=4" in out_detail
        assert "damaged" in out_detail
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"])
    try:
        with pytest.raises(ValueError, match="not found"):
            inventory_model.adjust_stock(pid, "out", 1, "other shop")
        assert int(_product_id(tenant_a["id"], "STK-FALL")["stock_qty"]) == 4
        assert not _movements(tenant_b["id"], pid)
    finally:
        ctx.pop()


def test_adjust_rejects_bad_quantity_negative_stock_and_missing_product(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        product = _product_id(tenant_a["id"], "STK-FALL")
        pid = product["id"]
        for bad in (0, -2, "0", "-4", "abc", None, ""):
            with pytest.raises(ValueError):
                inventory_model.adjust_stock(pid, "in", bad, "bad qty")
        with pytest.raises(ValueError, match="negative"):
            inventory_model.adjust_stock(pid, "out", 3, "too many")
        with pytest.raises(ValueError, match="Reason"):
            inventory_model.adjust_stock(pid, "in", 1, "   ")
        with pytest.raises(ValueError, match="not found"):
            inventory_model.adjust_stock(999999321, "in", 1, "missing")
        assert int(_product_id(tenant_a["id"], "STK-FALL")["stock_qty"]) == 2
        assert not _movements(tenant_a["id"], pid)
        assert not _audits(tenant_a["id"], pid)
    finally:
        ctx.pop()


def test_adjust_audit_failure_rolls_back_stock_and_movement(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        product = _product_id(tenant_a["id"], "STK-EOK")
        pid = product["id"]

        def boom(*_args, **_kwargs):
            raise RuntimeError("audit down")

        monkeypatch.setattr(inventory_model, "write_audit_on_cursor", boom)
        with pytest.raises(RuntimeError, match="audit down"):
            inventory_model.adjust_stock(pid, "in", 4, "should vanish")
        assert int(_product_id(tenant_a["id"], "STK-EOK")["stock_qty"]) == 5
        assert not _movements(tenant_a["id"], pid)
        assert not _audits(tenant_a["id"], pid)
    finally:
        ctx.pop()


def test_concurrent_adjustments_do_not_overwrite(shops):
    tenant_a, _tenant_b = shops
    product = _product_id(tenant_a["id"], "STK-H01")
    pid = product["id"]
    errors = []

    def _add(label):
        local = _ctx(tenant_a["id"])
        try:
            inventory_model.adjust_stock(pid, "in", 1, label)
        except Exception as exc:
            errors.append(exc)
        finally:
            local.pop()

    first = threading.Thread(target=_add, args=("parallel-a",))
    second = threading.Thread(target=_add, args=("parallel-b",))
    first.start()
    second.start()
    first.join(8)
    second.join(8)
    assert errors == []
    assert int(_product_id(tenant_a["id"], "STK-H01")["stock_qty"]) == 22
    quantities = sorted(int(row["quantity"]) for row in _movements(tenant_a["id"], pid))
    assert quantities == [1, 1]
    assert len(_audits(tenant_a["id"], pid)) == 2


def test_staff_cannot_open_or_submit_adjustment(shops, monkeypatch):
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
    product = _product_id(tenant_a["id"], "STK-OUT1")
    conn = _conn()
    cur = conn.cursor()
    try:
        staff_id = _user(cur, tenant_a["id"], "stk_staff_only", "staff")
        conn.commit()
    finally:
        cur.close()
        conn.close()
    staff = _client(tenant_a["id"], staff_id, "staff")
    assert staff.get("/stock/adjust").status_code == 403
    denied = staff.post(
        "/stock/adjust",
        data={
            "csrf_token": "tok",
            "product_id": str(product["id"]),
            "direction": "in",
            "quantity": "4",
            "reason": "staff should not",
        },
    )
    assert denied.status_code == 403
    assert int(_product_id(tenant_a["id"], "STK-OUT1")["stock_qty"]) == 0
    assert not _movements(tenant_a["id"], product["id"])
    assert not _audits(tenant_a["id"], product["id"])


def _move(cur, tenant_id, product_id, movement_type, qty, remarks):
    cur.execute(
        """
        INSERT INTO stock_movements
            (tenant_id, product_id, movement_type, quantity, reference_id, reference_type, remarks)
        VALUES (%s, %s, %s, %s, %s, 'movement-test', %s)
        """,
        (tenant_id, product_id, movement_type, qty, product_id, remarks),
    )


def test_movement_history_is_tenant_safe_paginated_and_read_only(shops, monkeypatch):
    tenant_a, tenant_b = shops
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
    fallback = _product_id(tenant_a["id"], "STK-FALL")
    other = _product_id(tenant_b["id"], "STK-FALL")
    before_qty = int(fallback["stock_qty"])
    conn = _conn()
    cur = conn.cursor()
    try:
        for role_name, username in (
            ("admin", "stk_mv_admin"),
            ("manager", "stk_mv_manager"),
            ("staff", "stk_mv_staff"),
        ):
            _user(cur, tenant_a["id"], username, role_name)
        conn.commit()
        cur.execute("SELECT id FROM users WHERE username='stk_mv_admin'")
        admin_id = cur.fetchone()["id"]
    finally:
        cur.close()
        conn.close()
    empty_history = _client(tenant_a["id"], admin_id, "admin").get("/stock-movements")
    assert empty_history.status_code == 200
    assert "No movements." in empty_history.get_data(as_text=True)
    assert "Page 1 of 1" in empty_history.get_data(as_text=True)
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO products
                (tenant_id, name, sku, stock_qty, cost_price, selling_price, reorder_level, low_stock_threshold, status)
            VALUES (%s, %s, %s, 4, 1, 1, 0, 0, 'active')
            """,
            (tenant_a["id"], "Ink & Toner 100%", "SK&U_1"),
        )
        special_id = cur.lastrowid
        for n in range(21):
            _move(cur, tenant_a["id"], fallback["id"], "opening", 1, "ledger %02d" % n)
        _move(cur, tenant_a["id"], special_id, "purchase", 2, "special buy")
        _move(cur, tenant_a["id"], other["id"], "adjustment", 9, "cross tenant product")
        _move(cur, tenant_b["id"], other["id"], "sale", -1, "shop b only")
        conn.commit()
        cur.execute("SELECT id FROM users WHERE username='stk_mv_manager'")
        manager_id = cur.fetchone()["id"]
        cur.execute("SELECT id FROM users WHERE username='stk_mv_staff'")
        staff_id = cur.fetchone()["id"]
    finally:
        cur.close()
        conn.close()

    ctx = _ctx(tenant_a["id"])
    try:
        assert inventory_model.get_movement_count("") == 22
        assert inventory_model.get_movement_count("Aaa Fallback") == 21
        assert inventory_model.get_movement_count("STK-FALL") == 21
        assert inventory_model.get_movement_count("opening") == 21
        assert inventory_model.get_movement_count("purchase") == 1
        assert inventory_model.get_movement_count("Ink & Toner") == 1
        assert inventory_model.get_movement_count("100%") == 1
        assert inventory_model.get_movement_count("SK&U_1") == 1
        assert inventory_model.get_movement_count("shop b only") == 0
        assert inventory_model.get_movement_count("no-such-movement") == 0
        visible = inventory_model.get_movements("", 50, 0)
        assert len(visible) == 22
        assert all(row["product_name"] != other["id"] for row in visible)
        names = {row["product_name"] for row in visible}
        assert names == {"Aaa Fallback", "Ink & Toner 100%"}
        assert "cross tenant product" not in {row["remarks"] for row in visible}
        page_one = inventory_model.get_movements("", 20, 0)
        page_two = inventory_model.get_movements("", 20, 20)
        assert len(page_one) == 20
        assert len(page_two) == 2
        assert page_one[0]["product_name"] == "Ink & Toner 100%"
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"])
    try:
        rows = inventory_model.get_movements("", 50, 0)
        assert inventory_model.get_movement_count("") == 1
        assert len(rows) == 1
        assert rows[0]["product_name"] == "Aaa Fallback"
        assert rows[0]["remarks"] == "shop b only"
        assert rows[0]["sku"] == "STK-FALL"
    finally:
        ctx.pop()

    admin = _client(tenant_a["id"], admin_id, "admin")
    loaded = admin.get("/stock-movements")
    assert loaded.status_code == 200
    body = loaded.get_data(as_text=True)
    assert "Page 1 of 2" in body
    assert "22 matching" in body
    assert "Ink &amp; Toner 100%" in body
    assert "shop b only" not in body
    assert "cross tenant product" not in body
    assert '<span class="page-link" aria-disabled="true">Previous</span>' in body
    assert "Next</a>" in body

    second = admin.get("/stock-movements?page=2").get_data(as_text=True)
    assert "Page 2 of 2" in second
    assert '<span class="page-link" aria-disabled="true">Next</span>' in second
    assert "Previous</a>" in second

    for raw in ("abc", "0", "-3"):
        page = admin.get("/stock-movements?page=" + raw)
        assert page.status_code == 200
        assert "Page 1 of 2" in page.get_data(as_text=True)

    far = admin.get("/stock-movements?page=999").get_data(as_text=True)
    assert "Page 2 of 2" in far

    special = admin.get("/stock-movements?q=Ink+%26+Toner+100%25")
    assert special.status_code == 200
    special_body = special.get_data(as_text=True)
    assert "Page 1 of 1" in special_body
    assert "1 matching" in special_body
    assert "Ink &amp; Toner 100%" in special_body
    assert "Aaa Fallback" not in special_body
    assert 'value="Ink &amp; Toner 100%"' in special_body
    typed = admin.get("/stock-movements?q=opening&page=2")
    typed_body = typed.get_data(as_text=True)
    assert "Page 2 of 2" in typed_body
    assert "q=opening" in typed_body

    empty = admin.get("/stock-movements?q=no-such-movement")
    empty_body = empty.get_data(as_text=True)
    assert empty.status_code == 200
    assert "No movements match your search." in empty_body
    assert "Page 1 of 1" in empty_body
    assert "0 matching" in empty_body

    for user_id, role in ((admin_id, "admin"), (manager_id, "manager"), (staff_id, "staff")):
        client = _client(tenant_a["id"], user_id, role)
        response = client.get("/stock-movements")
        assert response.status_code == 200
        assert "Page 1 of 2" in response.get_data(as_text=True)

    assert int(_product_id(tenant_a["id"], "STK-FALL")["stock_qty"]) == before_qty

    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, email)
            SELECT %s, 'stk_mv_b', password_hash, role_id, 1, 'active', 'stk_mv_b@vera.local'
            FROM users WHERE id=%s
            """,
            (tenant_b["id"], admin_id),
        )
        b_user = cur.lastrowid
        conn.commit()
    finally:
        cur.close()
        conn.close()
    shop_b = _client(tenant_b["id"], b_user, "admin")
    b_page = shop_b.get("/stock-movements")
    assert b_page.status_code == 200
    b_body = b_page.get_data(as_text=True)
    assert "shop b only" in b_body
    assert "Ink &amp; Toner" not in b_body
    assert "Page 1 of 1" in b_body
    assert "No movements match your search." in shop_b.get("/stock-movements?q=missing").get_data(as_text=True)
