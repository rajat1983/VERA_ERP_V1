import time
from datetime import date, timedelta
from decimal import Decimal

import pytest
from flask import g, session
from werkzeug.security import generate_password_hash

from app import app
from db import get_db_connection
from models import report_model, subscription_model, tenant_model
from services.notifications.engine import notify_plan_activated, send_expiry_reminders
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

CODE = "PH3OPS"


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
                "notification_logs",
                "pos_sale_items",
                "pos_sales",
                "sale_items",
                "sales",
                "purchase_items",
                "purchases",
                "platform_payments",
                "subscriptions",
                "products",
                "vendors",
                "customers",
                "users",
                "audit_log",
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
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.COLUMNS
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME='tenant_id'
                    """,
                    (table,),
                )
                if cur.fetchone()["c"]:
                    cur.execute("DELETE FROM `%s` WHERE tenant_id IN (%s)" % (table, fmt), ids)
            cur.execute("DELETE FROM tenants WHERE id IN (%s)" % fmt, ids)
        cur.execute("DELETE FROM audit_log WHERE module='billing' AND entity='webhook' AND detail='Invalid webhook signature'")
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def shop():
    ensure_schema()
    _cleanup()
    tenant = tenant_model.create_tenant("Phase 3 Shop", shop_code=CODE)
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


def _user(cur, tenant_id, username, role_name):
    cur.execute("SELECT id FROM roles WHERE name=%s LIMIT 1", (role_name,))
    role = cur.fetchone()
    cur.execute(
        """
        INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, email, full_name)
        VALUES (%s, %s, %s, %s, 1, 'active', %s, %s)
        """,
        (tenant_id, username, generate_password_hash("secret12"), role["id"], username + "@vera.local", username),
    )
    return cur.lastrowid


def _client(tenant_id, user_id, role):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["username"] = role
        sess["role"] = role
        sess["tenant_id"] = tenant_id
        sess["shop_code"] = CODE
        sess["shop_type"] = "general"
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    return client


def _allow(monkeypatch):
    monkeypatch.setattr(
        "models.subscription_model.access",
        lambda _tid: {"allowed": True, "status": "active", "tenant_status": "active"},
    )


def test_tax_summary_includes_invoices_pos_and_purchases(shop):
    today = date.today()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO products (tenant_id, name, sku, stock_qty, cost_price, selling_price, tax_rate, status) VALUES (%s, 'Tax Item', 'TAX-1', 10, 1, 2, 18, 'active')",
            (shop["id"],),
        )
        product_id = cur.lastrowid
        cur.execute(
            "INSERT INTO customers (tenant_id, customer_code, name, status) VALUES (%s, 'TC', 'Tax Customer', 'Active')",
            (shop["id"],),
        )
        customer_id = cur.lastrowid
        cur.execute(
            "INSERT INTO vendors (tenant_id, vendor_code, name, status) VALUES (%s, 'TV', 'Tax Vendor', 'active')",
            (shop["id"],),
        )
        vendor_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount, sale_status, payment_status, paid_amount)
            VALUES (%s, 'TAX-INV', %s, %s, 0, 18, 118, 'Confirmed', 'Pending', 0)
            """,
            (shop["id"], customer_id, today),
        )
        sale_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO sale_items (tenant_id, sale_id, product_id, qty, price, line_total, tax_rate)
            VALUES (%s, %s, %s, 1, 100, 100, 18)
            """,
            (shop["id"], sale_id, product_id),
        )
        cur.execute(
            """
            INSERT INTO pos_sales
            (tenant_id, bill_no, session_id, sale_date, subtotal, discount_amount, gst_amount,
             total_amount, payment_mode, paid_amount, payment_status, sale_status)
            VALUES (%s, 'TAX-POS', 1, %s, 50, 0, 2.50, 52.50, 'Cash', 52.50, 'Paid', 'Confirmed')
            """,
            (shop["id"], today),
        )
        pos_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO pos_sale_items
            (tenant_id, pos_sale_id, product_id, item_type, name, qty, price, tax_rate, line_total, line_gst)
            VALUES (%s, %s, %s, 'product', 'Tax Item', 1, 50, 5, 50, 2.50)
            """,
            (shop["id"], pos_id, product_id),
        )
        cur.execute(
            """
            INSERT INTO purchases
            (tenant_id, purchase_no, vendor_id, purchase_date, total_amount, paid_amount, status, payment_status, discount, gst_amount, discount_amount)
            VALUES (%s, 'TAX-PO', %s, %s, 22.40, 0, 'confirmed', 'unpaid', 0, 2.40, 0)
            """,
            (shop["id"], vendor_id, today),
        )
        purchase_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO purchase_items
            (tenant_id, purchase_id, product_id, quantity, price, line_total, tax_rate)
            VALUES (%s, %s, %s, 2, 10, 22.40, 12)
            """,
            (shop["id"], purchase_id, product_id),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    ctx = _ctx(shop["id"])
    try:
        rows = {(row["side"], row["source"], Decimal(str(row["tax_rate"]))): row for row in report_model.tax_summary(today, today)}
        assert Decimal(str(rows[("Output", "Sales invoice", Decimal("18.00"))]["tax_amount"])) == Decimal("18.00")
        assert Decimal(str(rows[("Output", "POS", Decimal("5.00"))]["tax_amount"])) == Decimal("2.50")
        assert Decimal(str(rows[("Input", "Purchase", Decimal("12.00"))]["tax_amount"])) == Decimal("2.40")
    finally:
        ctx.pop()


def test_staff_cannot_open_receivables_or_payments(shop, monkeypatch):
    _allow(monkeypatch)
    conn = _conn()
    cur = conn.cursor()
    try:
        staff_id = _user(cur, shop["id"], "ph3_staff", "staff")
        manager_id = _user(cur, shop["id"], "ph3_manager", "manager")
        conn.commit()
    finally:
        cur.close()
        conn.close()
    staff = _client(shop["id"], staff_id, "staff")
    manager = _client(shop["id"], manager_id, "manager")
    assert staff.get("/payments").status_code == 403
    assert staff.get("/reports/receivables").status_code == 403
    assert staff.get("/reports/payments").status_code == 403
    assert manager.get("/reports/receivables").status_code == 200
    page = staff.get("/reports")
    assert page.status_code == 200
    assert b"Tax summary" in page.data
    assert b"Receivables aging" not in page.data
    dashboard = staff.get("/dashboard").get_data(as_text=True)
    assert 'href="/payments"' not in dashboard
    assert "Outstanding receivables" not in dashboard


def test_collected_cash_and_webhook_failure_are_visible(shop):
    before = subscription_model.collected_cash()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_payments
            (tenant_id, gateway, gateway_payment_id, amount_paise, status)
            VALUES (%s, 'razorpay', 'pay_ph3_ok', 15000, 'captured'),
                   (%s, 'razorpay', 'pay_ph3_bad', 9000, 'failed')
            """,
            (shop["id"], shop["id"]),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    after = subscription_model.collected_cash()
    assert after["amount"] - before["amount"] == Decimal("150.00")
    assert after["count"] == before["count"] + 1
    client = app.test_client()
    denied = client.post("/billing/razorpay/webhook", data=b"{}", headers={"Content-Type": "application/json"})
    assert denied.status_code == 400
    failures = subscription_model.recent_webhook_failures()
    assert any("Invalid webhook signature" in (row.get("detail") or "") for row in failures)


def test_expiry_reminder_is_logged(shop, monkeypatch):
    sent = []
    monkeypatch.setattr(
        "services.notifications.engine.deliver",
        lambda to, subject, html, smtp: sent.append(subject) or (True, ""),
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        _user(cur, shop["id"], "ph3_admin", "admin")
        plans = subscription_model.list_plans()
        subscription_model.ensure_pending(shop["id"], plans[0]["id"])
        ends = date.today() + timedelta(days=7)
        cur.execute(
            "UPDATE subscriptions SET status='active', starts_on=%s, ends_on=%s WHERE tenant_id=%s",
            (date.today(), ends, shop["id"]),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    assert send_expiry_reminders() == 1
    assert sent
    assert send_expiry_reminders() == 1
    assert len(sent) == 1
    notify_plan_activated(shop["id"])
    assert any("plan is active" in subject.lower() or "Plan" in subject for subject in sent)


def test_legal_pages_match_pos_and_subscription_refunds():
    client = app.test_client()
    refund = client.get("/legal/refund").get_data(as_text=True)
    assert "Point of sale" in refund
    assert "does not refund the shop" in refund
    assert "no button that refunds a subscription" in refund
    terms = client.get("/legal/terms").get_data(as_text=True)
    assert "grace period" in terms
    assert "not a refund of the VERA subscription" in terms
    privacy = client.get("/legal/privacy").get_data(as_text=True)
    assert "seven days" in privacy
    assert "not the card number" in privacy
