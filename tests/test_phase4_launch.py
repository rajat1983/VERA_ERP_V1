import time
from datetime import date

import pytest
from flask import g, session
from werkzeug.security import generate_password_hash

from app import app
from db import get_db_connection
from models import credit_note_model, customer_model, expense_model, report_model, tenant_model
from scripts.backup_restore_drill import run_drill
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

CODE = "PH4GATE"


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
                "credit_notes",
                "expense_lines",
                "expenses",
                "stock_movements",
                "sale_items",
                "sales",
                "pos_sale_items",
                "pos_sales",
                "products",
                "customers",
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
    tenant = tenant_model.create_tenant("Phase Four", shop_code=CODE)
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


def _user(cur, tenant_id, username, role_name):
    cur.execute("SELECT id FROM roles WHERE name=%s LIMIT 1", (role_name,))
    role = cur.fetchone()
    cur.execute(
        """
        INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, email)
        VALUES (%s, %s, %s, %s, 1, 'active', %s)
        """,
        (tenant_id, username, generate_password_hash("secret12"), role["id"], username + "@vera.local"),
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


def _seed_sale(cur, tenant_id, today):
    cur.execute(
        "INSERT INTO products (tenant_id, name, sku, stock_qty, cost_price, selling_price, tax_rate, status) VALUES (%s, 'Credit Item', 'CN-1', 10, 1, 2, 18, 'active')",
        (tenant_id,),
    )
    product_id = cur.lastrowid
    cur.execute(
        "INSERT INTO customers (tenant_id, customer_code, name, status) VALUES (%s, 'CN-C', 'Credit Customer', 'Active')",
        (tenant_id,),
    )
    customer_id = cur.lastrowid
    cur.execute(
        """
        INSERT INTO sales
        (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount, sale_status, payment_status, paid_amount)
        VALUES (%s, 'CN-INV', %s, %s, 0, 18, 118, 'Confirmed', 'Pending', 0)
        """,
        (tenant_id, customer_id, today),
    )
    sale_id = cur.lastrowid
    cur.execute(
        """
        INSERT INTO sale_items (tenant_id, sale_id, product_id, qty, price, line_total, tax_rate)
        VALUES (%s, %s, %s, 2, 50, 100, 18)
        """,
        (tenant_id, sale_id, product_id),
    )
    return product_id, customer_id, sale_id


def test_expense_feeds_tax_summary_and_page(shop, monkeypatch):
    _allow(monkeypatch)
    ctx = _ctx(shop["id"])
    try:
        expense_id = expense_model.create_expense(
            date.today(),
            "Cash",
            "Rent",
            [{"description": "Shop rent", "amount": "100", "tax_rate": "18"}],
            1,
        )
        header, lines = expense_model.get_expense(expense_id)
        assert header["expense_no"].startswith("EXP")
        assert header["paid_from"] == "Cash"
        assert float(lines[0]["line_gst"]) == 18.0
        rows = report_model.tax_summary(date.today(), date.today())
        expense = [row for row in rows if row["source"] == "Expense"]
        assert expense and float(expense[0]["tax_amount"]) == 18.0
    finally:
        ctx.pop()
    conn = _conn()
    cur = conn.cursor()
    try:
        user_id = _user(cur, shop["id"], "ph4admin", "admin")
        staff_id = _user(cur, shop["id"], "ph4staff", "staff")
        conn.commit()
    finally:
        cur.close()
        conn.close()
    admin = _client(shop["id"], user_id, "admin")
    page = admin.get("/expenses")
    assert page.status_code == 200
    assert b"EXP" in page.data
    staff = _client(shop["id"], staff_id, "staff")
    assert staff.get("/expenses").status_code == 200
    blocked = staff.post("/expenses/add", data={"csrf_token": "tok", "description": "X", "amount": "1", "paid_from": "Cash", "expense_date": "2026-12-17"})
    assert blocked.status_code == 403


def test_credit_note_reduces_due_and_restores_stock_once(shop, monkeypatch):
    _allow(monkeypatch)
    today = date.today()
    conn = _conn()
    cur = conn.cursor()
    try:
        product_id, customer_id, _sale_id = _seed_sale(cur, shop["id"], today)
        user_id = _user(cur, shop["id"], "ph4credit", "admin")
        conn.commit()
    finally:
        cur.close()
        conn.close()
    ctx = _ctx(shop["id"])
    try:
        first, replayed = credit_note_model.create_credit_note(
            "sale", "CN-INV", "50", True, "Return", "cn-req-1", user_id, today
        )
        assert replayed is False
        again, replayed = credit_note_model.create_credit_note(
            "sale", "CN-INV", "50", True, "Return", "cn-req-1", user_id, today
        )
        assert again == first and replayed is True
        second, replayed = credit_note_model.create_credit_note(
            "sale", "CN-INV", "20", True, "Allowance", "cn-req-2", user_id, today
        )
        assert replayed is False and second != first
        with pytest.raises(ValueError):
            credit_note_model.create_credit_note(
                "sale", "CN-INV", "100", False, "Too much", "cn-req-3", user_id, today
            )
        rows = customer_model.get_all_customers("", 10, 0)
        match = [row for row in rows if row["id"] == customer_id][0]
        assert float(match["outstanding"]) == 48.0
        report = report_model.open_invoices_for_customer(customer_id)
        assert float(report[0]["due"]) == 48.0
        tax = [row for row in report_model.tax_summary(today, today) if row["source"] == "Credit note"]
        assert tax and float(tax[0]["tax_amount"]) < 0
        conn = _conn()
        cur = conn.cursor()
        cur.execute("SELECT stock_qty FROM products WHERE id=%s AND tenant_id=%s", (product_id, shop["id"]))
        assert float(cur.fetchone()["stock_qty"]) == 12.0
        cur.execute(
            "SELECT COUNT(*) AS c FROM stock_movements WHERE tenant_id=%s AND movement_type='credit_note'",
            (shop["id"],),
        )
        assert int(cur.fetchone()["c"]) == 1
        cur.close()
        conn.close()
    finally:
        ctx.pop()
    client = _client(shop["id"], user_id, "admin")
    page = client.get("/credit-notes")
    assert page.status_code == 200
    assert b"CN" in page.data
    staff_conn = _conn()
    staff_cur = staff_conn.cursor()
    staff_id = _user(staff_cur, shop["id"], "ph4cnstaff", "staff")
    staff_conn.commit()
    staff_cur.close()
    staff_conn.close()
    staff = _client(shop["id"], staff_id, "staff")
    assert staff.get("/credit-notes").status_code == 403


def test_healthz_keeps_status_when_mail_is_down(monkeypatch):
    monkeypatch.setattr("utils.health.check_mail", lambda: "down")
    client = app.test_client()
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok"
    assert body["db"] == "up"
    assert body["mail"] == "down"
    assert body["disk"] == "up"


def test_healthz_reports_low_disk(monkeypatch):
    monkeypatch.setattr("utils.health.check_disk", lambda path=None: {"free_mb": 1, "status": "low"})
    client = app.test_client()
    response = client.get("/healthz")
    assert response.status_code == 503
    assert response.get_json()["disk"] == "low"


def test_backup_restore_drill_uses_a_throwaway_database(monkeypatch):
    monkeypatch.setenv("DB_NAME", "db")
    monkeypatch.setenv("DRILL_DB_NAME", "vera_restore_drill")
    monkeypatch.setenv("DRILL_DB_USER", "root")
    monkeypatch.setenv("DRILL_DB_PASSWORD", "root")
    monkeypatch.setenv("DB_HOST", "db")
    conn = _conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT COUNT(*) AS c FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'"
    )
    before = int(cur.fetchone()["c"])
    tables = run_drill()
    assert tables == before
    cur.execute(
        "SELECT COUNT(*) AS c FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'"
    )
    assert int(cur.fetchone()["c"]) == before
    cur.execute(
        "SELECT COUNT(*) AS c FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='vera_restore_drill'"
    )
    assert int(cur.fetchone()["c"]) == 0
    cur.close()
    conn.close()
