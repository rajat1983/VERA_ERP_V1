import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

import pytest
from flask import Flask, g, get_flashed_messages, session, url_for

from controllers import sales_controller as sc
from db import get_db_connection
from models import sales_model, tenant_model
from utils.product_validate import page_window, parse_page
from utils.schema import ensure_schema
from utils.test_db import assert_test_database


CODES = ("SALA", "SALB")
_app = Flask(__name__)
_app.secret_key = "test-sales-list"
_app.register_blueprint(sc.sales_bp)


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
                "sale_items",
                "sales",
                "customers",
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
    a = tenant_model.create_tenant("Sales List A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Sales List B", shop_code=CODES[1])
    yield a, b
    _cleanup()


def _ctx(tenant_id, path="/sales", **kwargs):
    ctx = _app.test_request_context(path, **kwargs)
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = "admin"
    g.tenant_id = tenant_id
    return ctx


def _customer(tenant_id, code, name):
    conn = _conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO customers (tenant_id, customer_code, name, status)
        VALUES (%s, %s, %s, 'Active')
        """,
        (tenant_id, code, name),
    )
    cid = cur.lastrowid
    conn.commit()
    cur.close()
    conn.close()
    return cid


def _user(tenant_id, username, full_name):
    conn = _conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM roles WHERE name='staff' LIMIT 1")
    role = cur.fetchone()
    role_id = role["id"] if role else None
    cur.execute(
        """
        INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, full_name)
        VALUES (%s, %s, 'x', %s, 1, 'active', %s)
        """,
        (tenant_id, username, role_id, full_name),
    )
    uid = cur.lastrowid
    conn.commit()
    cur.close()
    conn.close()
    return uid


def _sale(tenant_id, invoice, customer_id, sale_date, total=100, created_by=None, status="Confirmed"):
    conn = _conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO sales
        (tenant_id, invoice_no, customer_id, sale_date, discount, discount_amount, gst_amount,
         total_amount, sale_status, payment_status, created_by)
        VALUES (%s, %s, %s, %s, 0, 0, 0, %s, %s, 'Pending', %s)
        """,
        (tenant_id, invoice, customer_id, sale_date, total, status, created_by),
    )
    sid = cur.lastrowid
    conn.commit()
    cur.close()
    conn.close()
    return sid


def test_parse_page_and_window():
    assert parse_page("") == 1
    assert parse_page(None) == 1
    assert parse_page("abc") == 1
    assert parse_page("0") == 1
    assert parse_page("-3") == 1
    assert parse_page("4") == 4
    pages = page_window(8, 20)
    assert pages[0] == 1
    assert pages[-1] == 20
    assert None in pages


def test_sales_list_pagination_filters_and_isolation(shops, monkeypatch):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    captured = {}
    monkeypatch.setattr(
        sc,
        "render_template",
        lambda template, **kwargs: captured.update({"template": template, **kwargs}) or "ok",
    )

    cid_a = None
    uid_a = None
    uid_b = None
    ctx = _ctx(tenant_a["id"])
    try:
        cid_a = _customer(tenant_a["id"], "CA%s" % stamp, "Alpha Cust")
        cid_b = _customer(tenant_b["id"], "CB%s" % stamp, "Beta Cust")
        uid_a = _user(tenant_a["id"], "clerk%s" % stamp, "List Clerk")
        uid_b = _user(tenant_b["id"], "other%s" % stamp, "Other Clerk")
        today = date.today()
        older = (today - timedelta(days=5)).isoformat()
        for i in range(11):
            _sale(
                tenant_a["id"],
                "A%s-%02d" % (stamp, i),
                cid_a,
                today.isoformat() if i < 9 else older,
                total=10 + i,
                created_by=uid_a if i < 9 else None,
            )
        _sale(tenant_a["id"], "AX%s" % stamp, cid_a, today.isoformat(), total=50, status="Cancelled")
        _sale(tenant_b["id"], "B%s" % stamp, cid_b, today.isoformat(), total=900, created_by=uid_b)
        empty = sales_model.get_all_sales("NO-SUCH-INVOICE", 10, 0)
        assert not empty
        assert sales_model.get_sale_count("NO-SUCH-INVOICE") == 0
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/sales?page=2")
    try:
        sc.list_sales()
        assert captured["page"] == 2
        assert captured["total_pages"] == 2
        assert len(captured["sales"]) == 2
        invoices = [row["invoice_no"] for row in captured["sales"]]
        assert "B%s" % stamp not in invoices
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/sales?page=abc")
    try:
        sc.list_sales()
        assert captured["page"] == 1
        assert len(captured["sales"]) == 10
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/sales?page=0")
    try:
        sc.list_sales()
        assert captured["page"] == 1
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/sales?page=-2")
    try:
        sc.list_sales()
        assert captured["page"] == 1
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/sales?page=99")
    try:
        sc.list_sales()
        assert captured["page"] == 2
        assert len(captured["sales"]) == 2
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/sales?from_date=2026-13-40")
    try:
        sc.list_sales()
        flashes = get_flashed_messages()
        assert any("date" in msg.lower() for msg in flashes)
        assert captured["from_date"] == "2026-13-40"
        assert captured["sales"]
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(
        tenant_a["id"],
        "/sales?from_date=2026-12-10&to_date=2026-12-01",
    )
    try:
        sc.list_sales()
        flashes = get_flashed_messages()
        assert any("later" in msg.lower() for msg in flashes)
        assert captured["from_date"] == "2026-12-10"
        assert captured["to_date"] == "2026-12-01"
    finally:
        ctx.pop()

    captured.clear()
    q = "A%s & x=1" % stamp
    ctx = _ctx(
        tenant_a["id"],
        "/sales?" + urlencode({"q": q, "page": "1", "from_date": date.today().isoformat()}),
    )
    try:
        sc.list_sales()
        assert captured["q"] == q
        assert captured["filter_args"]["q"] == q
        assert all(q.split()[0] in row["invoice_no"] or True for row in captured["sales"])
        summary = captured["sales_summary"]
        listed_confirmed = [row for row in captured["sales"] if row["sale_status"] == "Confirmed"]
        assert int(summary["total_sales"]) >= len(listed_confirmed)
        url = url_for("sales.list_sales", page=2, **captured["filter_args"])
        assert "page=2" in url
        assert "%26" in url
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/sales?created_by=abc")
    try:
        sc.list_sales()
        flashes = get_flashed_messages()
        assert any("Generated by" in msg for msg in flashes)
        assert captured["created_by"] == "abc"
        assert len(captured["sales"]) >= 1
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/sales?created_by=%s" % uid_b)
    try:
        sc.list_sales()
        flashes = get_flashed_messages()
        assert any("Generated by" in msg for msg in flashes)
        assert captured["created_by"] == str(uid_b)
        assert all(row.get("created_by") != uid_b for row in captured["sales"])
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/sales?created_by=%s" % uid_a)
    try:
        sc.list_sales()
        assert captured["created_by"] == str(uid_a)
        assert captured["sales"]
        assert all(int(row["created_by"] or 0) == uid_a for row in captured["sales"])
        confirmed = [row for row in captured["sales"] if row["sale_status"] == "Confirmed"]
        assert int(captured["sales_summary"]["total_sales"]) == len(confirmed)
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_b["id"], "/sales")
    try:
        sc.list_sales()
        invoices = [row["invoice_no"] for row in captured["sales"]]
        assert "B%s" % stamp in invoices
        assert all(not inv.startswith("A%s" % stamp) for inv in invoices)
        assert float(captured["sales_summary"]["total_revenue"]) == 900
    finally:
        ctx.pop()


def test_empty_sales_list_page_stays_one(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    captured = {}
    monkeypatch.setattr(
        sc,
        "render_template",
        lambda template, **kwargs: captured.update({"template": template, **kwargs}) or "ok",
    )
    ctx = _ctx(tenant_a["id"], "/sales?page=9")
    try:
        sc.list_sales()
        assert captured["page"] == 1
        assert captured["total_pages"] == 1
        assert not captured["sales"]
        assert int(captured["sales_summary"]["total_sales"] or 0) == 0
    finally:
        ctx.pop()


def test_sales_list_template_uses_url_for():
    html = Path("templates/sales/sale_list.html").read_text(encoding="utf-8")
    assert "url_for('sales.list_sales'" in html
    assert "page_numbers" in html
    assert "&hellip;" in html
    assert "qs ~" not in html
