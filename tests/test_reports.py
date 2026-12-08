import time
from datetime import date, timedelta
from decimal import Decimal

import pymysql
import pytest
from flask import g, session

from app import app
from db import get_db_connection
from models import report_model, tenant_model, user_model
from utils.csv_safe import csv_cell
from utils.report_dates import ReportDateError, parse_report_range
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

CODES = ("RPTA", "RPTB")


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
                "pos_payments",
                "payments",
                "pos_sales",
                "sales",
                "purchases",
                "customers",
                "vendors",
                "products",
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
def shops():
    ensure_schema()
    _cleanup()
    yield (
        tenant_model.create_tenant("Report A", shop_code=CODES[0]),
        tenant_model.create_tenant("Report B", shop_code=CODES[1]),
    )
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


def _client(tenant_id, user_id, role):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["username"] = "report-user"
        sess["role"] = role
        sess["tenant_id"] = tenant_id
        sess["shop_code"] = "RPTA"
        sess["shop_type"] = "general"
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    return client


def _user(tenant_id, username, role_name, full_name):
    roles = {row["name"]: row["id"] for row in user_model.list_roles()}
    return user_model.create_user(
        username,
        "Shoppass1",
        roles[role_name],
        full_name=full_name,
        email="%s@example.com" % username,
        tenant_id=tenant_id,
    )


def test_csv_cells_keep_numbers_and_neutralize_formulas():
    assert csv_cell(None) == ""
    assert csv_cell(Decimal("-12.50")) == "-12.50"
    assert csv_cell(-3) == "-3"
    assert csv_cell("-12.50") == "-12.50"
    assert csv_cell("+12") == "+12"
    for dangerous in ("=cmd", "+cmd", "-cmd", "@SUM(A1)", "\tcmd", "\rcmd"):
        assert csv_cell(dangerous) == "'" + dangerous


def test_date_range_rejects_invalid_order_and_long_spans():
    start, end = parse_report_range("", "2026-06-15", today=date(2026, 6, 15))
    assert end == date(2026, 6, 15)
    assert start == date(2026, 5, 16)
    with pytest.raises(ReportDateError, match="not a valid date") as bad_day:
        parse_report_range("2026-02-31", "2026-03-10", today=date(2026, 6, 15))
    assert bad_day.value.to_date == date(2026, 3, 10)
    assert bad_day.value.from_date == date(2026, 5, 16)
    with pytest.raises(ReportDateError, match="after the to date") as backwards:
        parse_report_range("2026-06-10", "2026-06-01", today=date(2026, 6, 15))
    assert backwards.value.from_date == date(2026, 6, 10)
    assert backwards.value.to_date == date(2026, 6, 1)
    with pytest.raises(ReportDateError, match="one year"):
        parse_report_range("2024-01-01", "2025-01-02", today=date(2026, 6, 15))
    kept, also = parse_report_range("2024-01-01", "2024-12-31", today=date(2026, 6, 15))
    assert (also - kept).days == 365


def test_reports_are_tenant_safe_and_totals_match(shops):
    tenant_a, tenant_b = shops
    today = date.today()
    conn = _conn()
    cur = conn.cursor()
    try:
        user_a = _user(tenant_a["id"], "rpt_admin_a", "admin", "Asha Report")
        user_b = _user(tenant_b["id"], "rpt_admin_b", "admin", "Other Shop")
        cur.execute(
            "INSERT INTO customers (tenant_id, customer_code, name, status) VALUES (%s, 'CA', '=cmd', 'Active')",
            (tenant_a["id"],),
        )
        customer_a = cur.lastrowid
        cur.execute(
            "INSERT INTO customers (tenant_id, customer_code, name, status) VALUES (%s, 'CB', 'Tenant B Customer', 'Active')",
            (tenant_b["id"],),
        )
        customer_b = cur.lastrowid
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
             sale_status, payment_status, paid_amount, created_by)
            VALUES (%s, 'INV-A', %s, %s, 0, 5, 100, 'Confirmed', 'Partial', 40, %s)
            """,
            (tenant_a["id"], customer_a, today, user_a),
        )
        sale_a = cur.lastrowid
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
             sale_status, payment_status, paid_amount, created_by)
            VALUES (%s, 'INV-CANCEL', %s, %s, 0, 0, 999, 'Cancelled', 'Pending', 0, %s)
            """,
            (tenant_a["id"], customer_a, today, user_a),
        )
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
             sale_status, payment_status, paid_amount, created_by)
            VALUES (%s, 'INV-OTHER-USER', %s, %s, 0, 0, 5, 'Confirmed', 'Pending', 0, %s)
            """,
            (tenant_a["id"], customer_a, today, user_b),
        )
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
             sale_status, payment_status, paid_amount)
            VALUES (%s, 'INV-OLD', %s, %s, 0, 0, 50, 'Confirmed', 'Pending', 0)
            """,
            (tenant_a["id"], customer_a, today - timedelta(days=400)),
        )
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
             sale_status, payment_status, paid_amount)
            VALUES (%s, 'INV-CROSS', %s, %s, 0, 0, 77, 'Confirmed', 'Pending', 0)
            """,
            (tenant_a["id"], customer_b, today),
        )
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
             sale_status, payment_status, paid_amount)
            VALUES (%s, 'INV-B', %s, %s, 0, 0, 80, 'Confirmed', 'Pending', 10)
            """,
            (tenant_b["id"], customer_b, today),
        )
        sale_b = cur.lastrowid
        cur.execute(
            """
            INSERT INTO pos_sales
            (tenant_id, bill_no, session_id, sale_date, subtotal, discount_amount, gst_amount,
             total_amount, payment_mode, paid_amount, payment_status, sale_status, created_by)
            VALUES (%s, 'POS-A', 1, %s, 40, 0, 2, 40, 'Cash', 40, 'Paid', 'Confirmed', %s)
            """,
            (tenant_a["id"], today, user_a),
        )
        pos_a = cur.lastrowid
        cur.execute(
            """
            INSERT INTO pos_sales
            (tenant_id, bill_no, session_id, sale_date, subtotal, discount_amount, gst_amount,
             total_amount, payment_mode, paid_amount, payment_status, sale_status)
            VALUES (%s, 'POS-X', 1, %s, 15, 0, 0, 15, 'Cash', 15, 'Paid', 'Cancelled')
            """,
            (tenant_a["id"], today),
        )
        cur.execute(
            """
            INSERT INTO payments (tenant_id, sale_id, payment_date, amount, payment_mode, reference_no)
            VALUES (%s, %s, %s, 40, 'Cash', 'RCPT-1')
            """,
            (tenant_a["id"], sale_a, today),
        )
        cur.execute(
            """
            INSERT INTO payments (tenant_id, sale_id, payment_date, amount, payment_mode)
            VALUES (%s, %s, %s, 10, 'UPI')
            """,
            (tenant_a["id"], sale_b, today),
        )
        cur.execute(
            "INSERT INTO pos_payments (tenant_id, pos_sale_id, payment_mode, amount) VALUES (%s, %s, 'Cash', 40)",
            (tenant_a["id"], pos_a),
        )
        cur.execute(
            """
            INSERT INTO vendors (tenant_id, vendor_code, name, status)
            VALUES (%s, 'VA', 'Vendor A', 'active'), (%s, 'VB', 'Vendor B', 'active')
            """,
            (tenant_a["id"], tenant_b["id"]),
        )
        cur.execute("SELECT id, tenant_id FROM vendors WHERE tenant_id IN (%s, %s)", (tenant_a["id"], tenant_b["id"]))
        vendors = {row["tenant_id"]: row["id"] for row in cur.fetchall()}
        cur.execute(
            """
            INSERT INTO purchases
            (tenant_id, purchase_no, vendor_id, purchase_date, total_amount, paid_amount, status, payment_status, discount, gst_amount, discount_amount)
            VALUES
            (%s, 'PO-OPEN', %s, %s, 100, 25, 'confirmed', 'partial', 0, 0, 0),
            (%s, 'PO-CANCEL', %s, %s, 500, 0, 'cancelled', 'unpaid', 0, 0, 0),
            (%s, 'PO-OTHER', %s, %s, 300, 0, 'confirmed', 'unpaid', 0, 0, 0)
            """,
            (
                tenant_a["id"], vendors[tenant_a["id"]], today - timedelta(days=45),
                tenant_a["id"], vendors[tenant_a["id"]], today,
                tenant_a["id"], vendors[tenant_b["id"]], today,
            ),
        )
        cur.execute(
            """
            INSERT INTO products
            (tenant_id, name, sku, stock_qty, reorder_level, low_stock_threshold, cost_price, selling_price, status)
            VALUES (%s, 'Ink', 'INK-1', 1, 4, 0, 2, 5, 'active')
            """,
            (tenant_a["id"],),
        )
        for offset, total, paid, invoice in (
            (10, 100, 0, "AGE-30"),
            (45, 100, 20, "AGE-60"),
            (75, 100, 0, "AGE-90"),
            (120, 100, 50, "AGE-OLD"),
        ):
            cur.execute(
                """
                INSERT INTO sales
                (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
                 sale_status, payment_status, paid_amount, created_by)
                VALUES (%s, %s, %s, %s, 0, 0, %s, 'Confirmed', 'Pending', %s, %s)
                """,
                (tenant_a["id"], invoice, customer_a, today - timedelta(days=offset), total, paid, user_a),
            )
        cur.execute(
            """
            INSERT INTO sales
            (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
             sale_status, payment_status, paid_amount)
            VALUES (%s, 'AGE-PAID', %s, %s, 0, 0, 20, 'Confirmed', 'Paid', 20)
            """,
            (tenant_a["id"], customer_a, today - timedelta(days=10)),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    ctx = _ctx(tenant_a["id"])
    try:
        sales = report_model.sales_report(today - timedelta(days=30), today)
        invoices = {row["invoice_no"] for row in sales}
        assert invoices == {"INV-A", "INV-OTHER-USER", "POS-A", "AGE-30", "AGE-PAID"}
        assert sum(Decimal(str(row["total_amount"])) for row in sales) == Decimal("265")
        generated = {row["invoice_no"]: row["generated_by"] for row in sales}
        assert generated["INV-A"] == "Asha Report"
        assert generated["INV-OTHER-USER"] == "—"
        purchases = report_model.purchase_report(today - timedelta(days=60), today)
        purchase_nos = {row["purchase_no"] for row in purchases}
        assert purchase_nos == {"PO-OPEN", "PO-CANCEL"}
        payments = report_model.payment_report(today - timedelta(days=30), today)
        assert len(payments) == 2
        assert sum(Decimal(str(row["amount"])) for row in payments) == Decimal("80")
        assert {row["invoice_no"] for row in payments} == {"INV-A", "POS-A"}
        aging = {row["invoice_no"]: row for row in report_model.receivables_aging()}
        assert "AGE-PAID" not in aging
        assert "INV-CANCEL" not in aging
        assert "INV-B" not in aging
        assert aging["AGE-30"]["bucket"] == "0-30"
        assert Decimal(str(aging["AGE-30"]["due"])) == Decimal("100")
        assert aging["AGE-60"]["bucket"] == "31-60"
        assert Decimal(str(aging["AGE-60"]["due"])) == Decimal("80")
        assert aging["AGE-90"]["bucket"] == "61-90"
        assert aging["AGE-OLD"]["bucket"] == "90+"
        assert Decimal(str(aging["AGE-OLD"]["due"])) == Decimal("50")
        payables = {row["purchase_no"]: row for row in report_model.payables_aging()}
        assert set(payables) == {"PO-OPEN"}
        assert Decimal(str(payables["PO-OPEN"]["due"])) == Decimal("75")
        assert payables["PO-OPEN"]["bucket"] == "31-60"
        low = report_model.low_stock_report()
        assert low and low[0]["sku"] == "INK-1"
        assert int(low[0]["threshold"]) == 4
    finally:
        ctx.pop()
    other = _ctx(tenant_b["id"])
    try:
        seen = {row["invoice_no"] for row in report_model.sales_report(today - timedelta(days=30), today)}
        assert seen == {"INV-B"}
        assert list(report_model.payment_report(today - timedelta(days=30), today)) == []
    finally:
        other.pop()


def test_sales_pagination_and_csv_export(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    _allow(monkeypatch)
    today = date.today()
    admin_id = _user(tenant_a["id"], "rpt_page_admin", "admin", "Page Admin")
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO customers (tenant_id, customer_code, name, status) VALUES (%s, 'CP', '=HYPERLINK(\"x\")', 'Active')",
            (tenant_a["id"],),
        )
        customer_id = cur.lastrowid
        for number in range(1, 27):
            cur.execute(
                """
                INSERT INTO sales
                (tenant_id, invoice_no, customer_id, sale_date, discount, gst_amount, total_amount,
                 sale_status, payment_status, paid_amount)
                VALUES (%s, %s, %s, %s, 0, 0, 1, 'Confirmed', 'Pending', 0)
                """,
                (tenant_a["id"], "PG-%02d" % number, customer_id, today),
            )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    ctx = _ctx(tenant_a["id"])
    try:
        assert report_model.sales_report_count(today, today) == 26
        assert len(report_model.sales_report(today, today, limit=25, offset=0)) == 25
        assert len(report_model.sales_report(today, today, limit=25, offset=25)) == 1
    finally:
        ctx.pop()
    client = _client(tenant_a["id"], admin_id, "admin")
    page = client.get("/reports/sales?from_date=%s&to_date=%s" % (today.isoformat(), today.isoformat()))
    body = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Page 1 of 2" in body
    assert "26 matching" in body
    later = client.get("/reports/sales?from_date=%s&to_date=%s&page=9" % (today.isoformat(), today.isoformat()))
    assert "Page 2 of 2" in later.get_data(as_text=True)
    exported = client.get(
        "/reports/sales?from_date=%s&to_date=%s&export=csv" % (today.isoformat(), today.isoformat())
    )
    text = exported.get_data(as_text=True)
    assert text.startswith("\ufeff")
    lines = [line for line in text.lstrip("\ufeff").splitlines() if line.strip()]
    assert len(lines) == 27
    assert "'=HYPERLINK" in text
    bad = client.get("/reports/sales?from_date=2026-02-31&to_date=%s" % today.isoformat())
    bad_html = bad.get_data(as_text=True)
    assert "not a valid date" in bad_html
    assert today.isoformat() in bad_html
    assert "text/csv" not in (bad.headers.get("Content-Type") or "")


def test_query_failure_closes_resources_and_hides_the_database_error(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    _allow(monkeypatch)
    admin_id = _user(tenant_a["id"], "rpt_fail_admin", "admin", "Fail Admin")
    closed = []

    class BrokenCursor:
        def execute(self, *_args, **_kwargs):
            raise pymysql.err.OperationalError(2013, "lost secret-db-host")

        def close(self):
            closed.append("cur")

    class BrokenConnection:
        def cursor(self):
            return BrokenCursor()

        def close(self):
            closed.append("conn")

    ctx = _ctx(tenant_a["id"])
    try:
        monkeypatch.setattr(report_model, "get_db_connection", lambda: BrokenConnection())
        with pytest.raises(pymysql.err.OperationalError):
            report_model.sales_report(date.today(), date.today())
        assert closed == ["cur", "conn"]
    finally:
        ctx.pop()

    def explode(*_args, **_kwargs):
        raise RuntimeError("SQL syntax near secret_column")

    monkeypatch.setattr(report_model, "sales_report_count", explode)
    page = _client(tenant_a["id"], admin_id, "admin").get("/reports/sales")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Could not load this report." in html
    assert "secret_column" not in html
    assert "secret-db-host" not in html


def test_admin_manager_and_staff_can_view_reports(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    _allow(monkeypatch)
    admin_id = _user(tenant_a["id"], "rpt_role_admin", "admin", "Role Admin")
    manager_id = _user(tenant_a["id"], "rpt_role_manager", "manager", "Role Manager")
    staff_id = _user(tenant_a["id"], "rpt_role_staff", "staff", "Role Staff")
    for user_id, role in ((admin_id, "admin"), (manager_id, "manager"), (staff_id, "staff")):
        page = _client(tenant_a["id"], user_id, role).get("/reports")
        assert page.status_code == 200
        assert b"Reports" in page.data
    guest = app.test_client().get("/reports")
    assert guest.status_code in (302, 401)
    assert "/login" in (guest.headers.get("Location") or "")
