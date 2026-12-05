import time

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
