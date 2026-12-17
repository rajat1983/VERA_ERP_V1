import time
from datetime import date
from decimal import Decimal

import pytest
from flask import g, session
from werkzeug.security import generate_password_hash

from app import app
from db import get_db_connection
from models import customer_model, inventory_model, purchase_model, report_model, tenant_model, vendor_model
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

CODE = "DOCBAL"


def _conn():
    return get_db_connection()


def _cleanup():
    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM tenants WHERE shop_code=%s", (CODE,))
        ids = [row["id"] for row in cur.fetchall()]
        if ids:
            fmt = ",".join(["%s"] * len(ids))
            for table in (
                "vendor_payments",
                "stock_movements",
                "purchase_items",
                "purchases",
                "sales",
                "products",
                "customers",
                "vendors",
                "users",
            ):
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
                    """,
                    (table,),
                )
                if cur.fetchone()["c"]:
                    cur.execute("DELETE FROM `%s` WHERE tenant_id IN (%s)" % (table, fmt), ids)
            cur.execute("DELETE FROM tenants WHERE id IN (%s)" % fmt, ids)
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def shop():
    ensure_schema()
    _cleanup()
    tenant = tenant_model.create_tenant("Document Balance", shop_code=CODE)
    yield tenant
    _cleanup()


def _ctx(tenant_id):
    ctx = app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = "admin"
    session["user_id"] = 1
    g.tenant_id = tenant_id
    return ctx


def _allow(monkeypatch):
    monkeypatch.setattr(
        "models.subscription_model.access",
        lambda _tid: {"allowed": True, "status": "active", "tenant_status": "active"},
    )


def _client(tenant_id, user_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["username"] = "doc-balance"
        sess["role"] = "admin"
        sess["tenant_id"] = tenant_id
        sess["shop_code"] = CODE
        sess["shop_type"] = "general"
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    return client


def test_screens_match_report_balances(shop, monkeypatch):
    _allow(monkeypatch)
    today = date.today()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM roles WHERE name='admin' LIMIT 1")
        role_id = cur.fetchone()["id"]
        cur.execute(
            """
            INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, email)
            VALUES (%s, 'docbal_admin', %s, %s, 1, 'active', 'docbal@vera.local')
            """,
            (shop["id"], generate_password_hash("secret12"), role_id),
        )
        user_id = cur.lastrowid
        cur.execute(
            "INSERT INTO customers (tenant_id, customer_code, name, status) VALUES (%s, 'C1', 'Balance Customer', 'Active')",
            (shop["id"],),
        )
        customer_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
             sale_status, payment_status, paid_amount, created_by)
            VALUES
            (%s, 'INV-OPEN', %s, %s, 0, 0, 100, 'Confirmed', 'Partial', 40, %s),
            (%s, 'INV-CANCEL', %s, %s, 0, 0, 999, 'Cancelled', 'Pending', 0, %s)
            """,
            (shop["id"], customer_id, today, user_id, shop["id"], customer_id, today, user_id),
        )
        cur.execute(
            "INSERT INTO vendors (tenant_id, vendor_code, name, status) VALUES (%s, 'V1', 'Balance Vendor', 'active')",
            (shop["id"],),
        )
        vendor_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO purchases
            (tenant_id, purchase_no, vendor_id, purchase_date, total_amount, paid_amount, status, payment_status, discount, gst_amount, discount_amount)
            VALUES
            (%s, 'PO-OPEN', %s, %s, 100, 25, 'confirmed', 'partial', 0, 0, 0),
            (%s, 'PO-CANCEL', %s, %s, 500, 0, 'cancelled', 'unpaid', 0, 0, 0)
            """,
            (shop["id"], vendor_id, today, shop["id"], vendor_id, today),
        )
        cur.execute(
            "SELECT id FROM purchases WHERE tenant_id=%s AND purchase_no='PO-OPEN'",
            (shop["id"],),
        )
        purchase_id = cur.fetchone()["id"]
        cur.execute(
            """
            INSERT INTO products (tenant_id, name, sku, stock_qty, cost_price, selling_price, reorder_level, status)
            VALUES (%s, 'Matched Item', 'BAL-1', 5, 2, 4, 1, 'active'),
                   (%s, 'Drift Item', 'BAL-2', 4, 2, 4, 1, 'active')
            """,
            (shop["id"], shop["id"]),
        )
        cur.execute("SELECT id, sku FROM products WHERE tenant_id=%s", (shop["id"],))
        products = {row["sku"]: row["id"] for row in cur.fetchall()}
        cur.execute(
            """
            INSERT INTO stock_movements
            (tenant_id, product_id, movement_type, quantity, reference_id, reference_type)
            VALUES
            (%s, %s, 'opening', 3, %s, 'opening'),
            (%s, %s, 'purchase', 2, %s, 'purchase'),
            (%s, %s, 'opening', 1, %s, 'opening')
            """,
            (
                shop["id"], products["BAL-1"], products["BAL-1"],
                shop["id"], products["BAL-1"], products["BAL-1"],
                shop["id"], products["BAL-2"], products["BAL-2"],
            ),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    ctx = _ctx(shop["id"])
    try:
        aging = {row["invoice_no"]: Decimal(str(row["due"])) for row in report_model.receivables_aging()}
        customers = customer_model.get_all_customers("", 10, 0)
        assert Decimal(str(customers[0]["outstanding"])) == aging["INV-OPEN"] == Decimal("60")
        invoices = report_model.open_invoices_for_customer(customer_id)
        assert [row["invoice_no"] for row in invoices] == ["INV-OPEN"]
        assert Decimal(str(invoices[0]["due"])) == Decimal("60")

        payables = {row["purchase_no"]: Decimal(str(row["due"])) for row in report_model.payables_aging()}
        vendors = vendor_model.get_all_vendors("", 10, 0)
        assert Decimal(str(vendors[0]["outstanding"])) == payables["PO-OPEN"] == Decimal("75")
        bills = report_model.open_bills_for_vendor(vendor_id)
        assert [row["purchase_no"] for row in bills] == ["PO-OPEN"]

        purchases = {row["purchase_no"]: row for row in purchase_model.get_all_purchases("", 10, 0)}
        report_rows = {row["purchase_no"]: row for row in report_model.purchase_report(today, today)}
        assert Decimal(str(purchases["PO-OPEN"]["due"])) == Decimal(str(report_rows["PO-OPEN"]["due"])) == Decimal("75")
        assert Decimal(str(purchases["PO-CANCEL"]["due"])) == Decimal(str(report_rows["PO-CANCEL"]["due"])) == Decimal("0")

        screen = {row["sku"]: row for row in inventory_model.get_stock_on_hand("", 25, 0)}
        reported = {row["sku"]: row for row in report_model.stock_report()}
        assert Decimal(str(screen["BAL-1"]["stock_qty"])) == Decimal(str(reported["BAL-1"]["stock_qty"])) == Decimal("5")
        assert Decimal(str(screen["BAL-1"]["ledger_qty"])) == Decimal(str(reported["BAL-1"]["ledger_qty"])) == Decimal("5")
        assert Decimal(str(screen["BAL-2"]["ledger_qty"])) == Decimal(str(reported["BAL-2"]["ledger_qty"])) == Decimal("1")
        moves = inventory_model.get_movements("BAL-1", 10, 0)
        assert moves[0]["movement_label"] == "Purchase"
    finally:
        ctx.pop()

    client = _client(shop["id"], user_id)
    customer_page = client.get("/customers")
    assert customer_page.status_code == 200
    assert b"60.00" in customer_page.data
    view = client.get("/customer/view/%s" % customer_id)
    assert view.status_code == 200
    assert b"INV-OPEN" in view.data
    statement = client.get("/customer/view/%s/statement" % customer_id)
    assert statement.status_code == 200
    assert b"Receivables aging" in statement.data
    vendor_page = client.get("/vendors")
    assert b"75.00" in vendor_page.data
    vendor_statement = client.get("/vendors/view/%s/statement" % vendor_id)
    assert vendor_statement.status_code == 200
    assert b"Payables aging" in vendor_statement.data
    stock_page = client.get("/stock")
    assert b"Differs" in stock_page.data
    assert b"Opening stock" in client.get("/stock-movements").data

    ctx = _ctx(shop["id"])
    try:
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO vendor_payments
            (tenant_id, purchase_id, payment_date, amount, payment_mode)
            VALUES (%s, %s, %s, 25, 'Cash')
            """,
            (shop["id"], purchase_id, today),
        )
        conn.commit()
        cur.close()
        conn.close()
        with pytest.raises(ValueError, match="vendor payment"):
            purchase_model.delete_purchase(purchase_id)
    finally:
        ctx.pop()
