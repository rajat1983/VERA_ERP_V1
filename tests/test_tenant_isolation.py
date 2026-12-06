import pytest
from werkzeug.security import generate_password_hash

from db import get_db_connection
from models import product_model, tenant_model, user_model
from utils.schema import ensure_schema
from utils.totals import calculate_document_totals


def _conn():
    return get_db_connection()


def _cleanup():
    from utils.test_db import assert_test_database

    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM tenants WHERE shop_code IN ('TESTA', 'TESTB')")
        ids = [row["id"] for row in cur.fetchall()]
        if ids:
            fmt = ",".join(["%s"] * len(ids))
            cur.execute(f"DELETE FROM sale_items WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM sales WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM subscription_events WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM platform_payments WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM platform_invoices WHERE tenant_id IN ({fmt})", ids)
            cur.execute(
                """
                SELECT COUNT(*) AS c FROM information_schema.TABLES
                WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='platform_orders'
                """
            )
            if cur.fetchone()["c"]:
                cur.execute(f"DELETE FROM platform_orders WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM subscriptions WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM products WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM product_categories WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM product_units WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM product_types WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM customers WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM vendors WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM users WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM company WHERE tenant_id IN ({fmt})", ids)
            cur.execute("DELETE FROM tenants WHERE shop_code IN ('TESTA', 'TESTB')")
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture(scope="module")
def isolation():
    ensure_schema()
    _cleanup()
    tenant_a = tenant_model.create_tenant("Isolation A", shop_code="TESTA")
    tenant_b = tenant_model.create_tenant("Isolation B", shop_code="TESTB")
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM roles WHERE name='admin' LIMIT 1")
        role = cur.fetchone()
        rid = role["id"] if role else 1
        for tenant, username, email in (
            (tenant_a, "iso_a", "iso_a@example.com"),
            (tenant_b, "iso_b", "iso_b@example.com"),
        ):
            cur.execute(
                """
                INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, email)
                VALUES (%s, %s, %s, %s, 1, 'active', %s)
                """,
                (tenant["id"], username, generate_password_hash("secret12"), rid, email),
            )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    yield tenant_a, tenant_b
    _cleanup()


def test_login_requires_shop_code(isolation):
    assert user_model.authenticate("", "iso_a", "secret12") is None
    assert user_model.authenticate("TESTA", "iso_a", "wrong") is None


def test_login_username_and_email(isolation):
    tenant_a, _tenant_b = isolation
    by_user = user_model.authenticate("TESTA", "iso_a", "secret12")
    by_email = user_model.authenticate("TESTA", "iso_a@example.com", "secret12")
    assert by_user and by_user["username"] == "iso_a"
    assert by_email and by_email["id"] == by_user["id"]
    assert by_user["tenant"]["id"] == tenant_a["id"]


def test_login_wrong_shop(isolation):
    assert user_model.authenticate("TESTB", "iso_a", "secret12") is None


def test_product_isolation(isolation):
    from app import app

    tenant_a, tenant_b = isolation
    with app.test_request_context("/"):
        from flask import g, session

        session["tenant_id"] = tenant_a["id"]
        g.tenant_id = tenant_a["id"]
        product_model.add_product(
            {
                "tenant_id": tenant_a["id"],
                "vendor_id": None,
                "name": "ZTISO Alpha Widget",
                "sku": "ZTISO-A-1",
                "image": None,
                "cost_price": 1,
                "selling_price": 2,
                "stock_qty": 0,
                "reorder_level": 0,
                "status": "active",
            }
        )
        product_model.add_category("ZTISO-Cat-A")
        product_model.add_unit("ZTISO-jar")
        product_model.add_type("ZTISO Custom")

    with app.test_request_context("/"):
        from flask import g, session

        session["tenant_id"] = tenant_b["id"]
        g.tenant_id = tenant_b["id"]
        rows = product_model.get_all_products("ZTISO", 20, 0)
        assert all("Alpha" not in (r.get("name") or "") for r in rows)
        assert not product_model.product_search("ZTISO-A-1")
        assert not product_model.search_categories("ZTISO-Cat")
        assert not product_model.search_units("ZTISO-jar")
        assert not product_model.search_types("ZTISO Custom")
        found = product_model.get_product_by_id(0)
        assert found is None

    with app.test_request_context("/"):
        from flask import g, session

        session["tenant_id"] = tenant_a["id"]
        g.tenant_id = tenant_a["id"]
        found = product_model.product_search("ZTISO-A-1")
        assert len(found) == 1
        cats = product_model.search_categories("ZTISO-Cat")
        assert any(c["name"] == "ZTISO-Cat-A" for c in cats)
        assert any(u["name"] == "ZTISO-jar" for u in product_model.search_units("ZTISO-jar"))
        types = product_model.search_types("ZTISO Custom")
        assert any(t["name"] == "ZTISO Custom" for t in types)


def test_product_bulk_import_creates_lookups(isolation):
    from app import app
    from utils.product_import import import_rows

    tenant_a, tenant_b = isolation
    rows = [
        (
            2,
            {
                "name": "ZTBLK Bulk One",
                "category": "ZTBLK-Cat",
                "product_type": "ZTBLK Type",
                "unit": "ZTBLK-bag",
                "vendor": "ZTBLK Vendor",
                "vendor_mobile": "9000011111",
                "cost_price": "10",
                "selling_price": "15",
                "sku": "ZTBLK-SKU-1",
                "status": "active",
                "stock_qty": "3",
            },
        )
    ]
    with app.test_request_context("/"):
        from flask import g, session

        session["tenant_id"] = tenant_a["id"]
        g.tenant_id = tenant_a["id"]
        result = import_rows(rows)
        assert result["created"] == 1
        assert result["lookups"]["category"] == 1
        assert result["lookups"]["unit"] == 1
        assert result["lookups"]["product_type"] == 1
        assert result["lookups"]["vendor"] == 1
        assert product_model.sku_exists("ZTBLK-SKU-1")
        from db import get_db_connection
        from utils.tenant import current_tenant_id

        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            "SELECT phone FROM vendors WHERE tenant_id=%s AND name=%s LIMIT 1",
            (current_tenant_id(), "ZTBLK Vendor"),
        )
        vendor = cur.fetchone()
        cur.close()
        conn.close()
        assert vendor and vendor["phone"] == "9000011111"

    with app.test_request_context("/"):
        from flask import g, session

        session["tenant_id"] = tenant_b["id"]
        g.tenant_id = tenant_b["id"]
        assert not product_model.sku_exists("ZTBLK-SKU-1")
        assert not product_model.search_categories("ZTBLK-Cat")
        assert not product_model.search_units("ZTBLK-bag")
        assert not product_model.search_types("ZTBLK Type")


def test_customer_sale_isolation(isolation):
    from app import app
    from models import customer_model, sales_model

    tenant_a, tenant_b = isolation
    with app.test_request_context("/"):
        from flask import g, session

        session["tenant_id"] = tenant_a["id"]
        g.tenant_id = tenant_a["id"]
        cid = customer_model.add_customer(
            customer_model.generate_customer_code(),
            "ZTISO Cust A",
            "ztiso-a@example.com",
            "9999999999",
            "",
            "",
            "",
            "",
            "",
            "Active",
        )
        rows = customer_model.get_all_customers("ZTISO", 20, 0)
        assert any(r["id"] == cid for r in rows)
        sales = sales_model.get_all_sales("", 20, 0)
        assert all(r.get("customer_name") != "Parida" for r in sales)

    with app.test_request_context("/"):
        from flask import g, session

        session["tenant_id"] = tenant_b["id"]
        g.tenant_id = tenant_b["id"]
        assert customer_model.get_customer_by_id(cid) is None
        rows = customer_model.get_all_customers("ZTISO", 20, 0)
        assert all(r["id"] != cid for r in rows)
        assert not sales_model.get_all_sales("ZTISO Cust A", 20, 0)


def test_payment_fulfill_idempotent(isolation):
    from models import platform_billing_model, subscription_model

    tenant_a, _tenant_b = isolation
    from utils.razorpay import quote_plan

    plan = subscription_model.list_plans()[0]
    _ex, _gst, total = quote_plan(plan)
    first = platform_billing_model.fulfill(
        tenant_a["id"], plan, "pay_test_1", "order_test_1", total, source="test"
    )
    second = platform_billing_model.fulfill(
        tenant_a["id"], plan, "pay_test_1", "order_test_1", total, source="test"
    )
    assert first["duplicate"] is False
    assert second["duplicate"] is True


def test_subscription_gate(isolation):
    from models import subscription_model

    tenant_a, _tenant_b = isolation
    plans = subscription_model.list_plans()
    assert plans
    subscription_model.ensure_pending(tenant_a["id"], plans[0]["id"])
    pending = subscription_model.access(tenant_a["id"])
    assert pending["allowed"] is False
    subscription_model.activate(tenant_a["id"], plans[0]["id"])
    active = subscription_model.access(tenant_a["id"])
    assert active["allowed"] is True
    assert active["status"] == "active"


def test_suspend_blocks_login(isolation):
    tenant_a, _tenant_b = isolation
    tenant_model.set_status(tenant_a["id"], "suspended")
    assert user_model.authenticate("TESTA", "iso_a", "secret12") is None
    tenant_model.set_status(tenant_a["id"], "active")
    assert user_model.authenticate("TESTA", "iso_a", "secret12")


def test_platform_shop_counts(isolation):
    counts = tenant_model.counts()
    assert counts["total"] >= 2
    shops = tenant_model.list_tenants(search="TESTA")
    assert shops and shops[0]["shop_code"] == "TESTA"


def test_platform_vs_shop_routes():
    from app import app

    ensure_schema()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_users (email, username, password_hash, full_name, is_active)
            VALUES (%s, %s, %s, %s, 1)
            """,
            ("iso-platform@vera.local", "isoplat", generate_password_hash("secret12secret"), "Iso Platform"),
        )
        conn.commit()
        user_id = cur.lastrowid
        client = app.test_client()
        shop_hit = client.get("/platform/", follow_redirects=False)
        assert shop_hit.status_code in (302, 403)
        with client.session_transaction() as sess:
            sess["platform_user_id"] = user_id
            sess["platform_session_version"] = 1
            sess["_csrf"] = "x"
        home = client.get("/platform/", follow_redirects=False)
        assert home.status_code == 200
        shops = client.get("/platform/shops", follow_redirects=False)
        assert shops.status_code == 200
        erp = client.get("/products", follow_redirects=False)
        assert erp.status_code in (302, 403)
    finally:
        cur.execute("DELETE FROM platform_users WHERE email=%s", ("iso-platform@vera.local",))
        conn.commit()
        cur.close()
        conn.close()


def test_totals_still_pass():
    items = [{"qty": 1, "price": 10, "tax_rate": 0}]
    totals = calculate_document_totals(items, 0)
    assert totals["grand_total"] == 10
