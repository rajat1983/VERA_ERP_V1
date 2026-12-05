import time
from decimal import Decimal

import pytest
from flask import Flask, g, session

from db import get_db_connection
from models import product_model, tenant_model, vendor_model
from utils.schema import ensure_schema
from utils.test_db import assert_test_database


CODES = ("PQA1", "PQA2")
_app = Flask(__name__)
_app.secret_key = "test-purchase-quick-add"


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
                "purchase_items",
                "purchases",
                "stock_movements",
                "products",
                "product_categories",
                "product_units",
                "product_types",
                "vendors",
                "users",
                "subscriptions",
                "subscription_events",
                "company",
            ):
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
                    """,
                    (table,),
                )
                if not cur.fetchone()["c"]:
                    continue
                cur.execute(f"DELETE FROM `{table}` WHERE tenant_id IN ({fmt})", ids)
            cur.execute("DELETE FROM tenants WHERE shop_code IN (%s, %s)", CODES)
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def shops():
    ensure_schema()
    _cleanup()
    a = tenant_model.create_tenant("Quick Add A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Quick Add B", shop_code=CODES[1])
    yield a, b
    _cleanup()


def _ctx(tenant_id):
    ctx = _app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    g.tenant_id = tenant_id
    return ctx


def test_vendor_search_by_phone_is_tenant_scoped(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("98" + stamp + "0000")[:10]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = vendor_model.add_vendor(
            "VENQA%s" % stamp,
            "Alpha Vendor",
            "",
            phone,
            "",
            "",
            "",
            "",
            "",
            "active",
        )
        assert vid
        matches = vendor_model.search_vendors(phone[-4:])
        assert any(row["id"] == vid for row in matches)
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        matches = vendor_model.search_vendors(phone[-4:])
        assert all(row["id"] != vid for row in matches)
    finally:
        ctx.pop()


def test_product_quick_add_duplicate_and_search(shops):
    from controllers import product_controller

    tenant_a, _tenant_b = shops
    name = "QA Product %s" % str(int(time.time()))[-5:]
    ctx = _app.test_request_context(
        "/api/products/quick-add",
        method="POST",
        json={
            "name": name,
            "category": "General",
            "unit": "pcs",
            "product_type": "finished_goods",
        },
    )
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        created = product_controller.api_quick_add_product()
        body = created.get_json()
        assert created.status_code == 200
        assert body["ok"] is True
        assert body["id"]
        dup = product_controller.api_quick_add_product()
        dup_body, dup_status = dup if isinstance(dup, tuple) else (dup, dup.status_code)
        assert dup_status == 400
        rows = product_model.product_search(name)
        assert any(row["id"] == body["id"] for row in rows)
        assert "tax_rate" in rows[0]
        assert "mrp" in rows[0]
    finally:
        ctx.pop()


def test_vendor_quick_add_duplicate_phone(shops):
    from controllers import vendor_controller

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("97" + stamp + "0000")[:10]
    payload = {"name": "QA Vendor %s" % stamp, "phone": phone}
    ctx = _app.test_request_context(
        "/api/vendors/add",
        method="POST",
        json=payload,
    )
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        first = vendor_controller.api_add_vendor()
        body = first.get_json()
        assert first.status_code == 200
        assert body["ok"] is True
        assert body["id"]
        second = vendor_controller.api_add_vendor()
        _body, second_status = second if isinstance(second, tuple) else (second, second.status_code)
        assert second_status == 400
        rows = vendor_model.search_vendors(phone)
        assert any(row["id"] == body["id"] for row in rows)
    finally:
        ctx.pop()


def _count_rows(table, tenant_id):
    conn = _conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) AS c FROM `%s` WHERE tenant_id=%%s" % table, (tenant_id,))
    total = int(cur.fetchone()["c"])
    cur.close()
    conn.close()
    return total


def test_quick_add_vendor_forces_active_and_rejects_invalid(shops):
    from controllers import vendor_controller

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("96" + stamp + "0000")[:10]
    ctx = _app.test_request_context(
        "/api/vendors/add",
        method="POST",
        json={
            "name": "Inactive Attempt %s" % stamp,
            "phone": phone,
            "status": "inactive",
        },
    )
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        created = vendor_controller.api_add_vendor()
        body = created.get_json()
        assert created.status_code == 200
        assert body["ok"] is True
        assert body["status"] == "active"
        vendor = vendor_model.get_vendor_by_id(body["id"])
        assert vendor["status"] == "active"
        matches = vendor_model.search_vendors(phone, active_only=True)
        assert any(row["id"] == body["id"] for row in matches)
        vendor_count = _count_rows("vendors", tenant_a["id"])
    finally:
        ctx.pop()

    bad = _app.test_request_context(
        "/api/vendors/add",
        method="POST",
        json={"name": "No Phone %s" % stamp, "phone": "123", "status": "active"},
    )
    bad.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        result = vendor_controller.api_add_vendor()
        _body, status = result if isinstance(result, tuple) else (result, result.status_code)
        assert status == 400
        assert _count_rows("vendors", tenant_a["id"]) == vendor_count
    finally:
        bad.pop()


def test_quick_add_product_zero_opening_then_purchase_qty(shops):
    from controllers import product_controller
    from models import purchase_model

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    name = "QA Open %s" % stamp
    ctx = _app.test_request_context(
        "/api/products/quick-add",
        method="POST",
        json={
            "name": name,
            "category": "General",
            "unit": "pcs",
            "product_type": "finished_goods",
            "status": "inactive",
            "stock_qty": 25,
        },
    )
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        product_model.ensure_unit("pcs")
        product_model.resolve_product_type("finished_goods")
        product_model.ensure_category("General")
        created = product_controller.api_quick_add_product()
        body = created.get_json()
        assert created.status_code == 200
        assert body["status"] == "active"
        assert float(body["stock_qty"] or 0) == 0
        pid = body["id"]
        product = product_model.get_product(pid)
        assert product["status"] == "active"
        assert Decimal(str(product["stock_qty"])) == Decimal("0")
        vid = vendor_model.add_vendor(
            "VQ%s" % stamp, "Quick Vendor", "", ("95" + stamp + "0000")[:10],
            "", "", "", "", "", "active",
        )
        purchase_id = purchase_model.create_purchase(
            None, vid, "INV-QA-%s" % stamp, "2026-09-04",
            [{"product_id": pid, "qty": 7, "price": 10, "tax_rate": 0}],
        )
        product = product_model.get_product(pid)
        assert Decimal(str(product["stock_qty"])) == Decimal("7")
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT movement_type, quantity
            FROM stock_movements
            WHERE tenant_id=%s AND product_id=%s
            ORDER BY id
            """,
            (tenant_a["id"], pid),
        )
        moves = cur.fetchall()
        cur.close()
        conn.close()
        assert [(row["movement_type"], float(row["quantity"])) for row in moves] == [("purchase", 7.0)]
        assert purchase_id
    finally:
        ctx.pop()

    service_ctx = _app.test_request_context(
        "/api/products/quick-add",
        method="POST",
        json={
            "name": "QA Service %s" % stamp,
            "category": "General",
            "unit": "pcs",
            "product_type": "service",
        },
    )
    service_ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        product_model.resolve_product_type("service")
        before_products = _count_rows("products", tenant_a["id"])
        before_moves = _count_rows("stock_movements", tenant_a["id"])
        result = product_controller.api_quick_add_product()
        _body, status = result if isinstance(result, tuple) else (result, result.status_code)
        assert status == 400
        assert _count_rows("products", tenant_a["id"]) == before_products
        assert _count_rows("stock_movements", tenant_a["id"]) == before_moves
    finally:
        service_ctx.pop()
