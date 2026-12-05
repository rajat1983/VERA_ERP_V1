from datetime import date, timedelta
from decimal import Decimal

import pytest
from flask import g, session

from utils.dashboard_dates import resolve_date_scope
from services.dashboard.business_health_service import stock_health_deductions
from utils.dashboard_finance import (
    allocated_discount,
    line_gross_profit,
    period_delta,
    unit_cost_on_invoice_edit,
)
from utils.tenant import tid
from config.business_health_rules import BUSINESS_HEALTH


def test_date_preset_inclusive_days():
    today = date(2026, 12, 5)
    scope = resolve_date_scope(range_key="7", today=today)
    assert scope["from_date"] == "2026-11-29"
    assert scope["to_date"] == "2026-12-05"
    assert scope["days"] == 7
    assert scope["prev_from"] == "2026-11-22"
    assert scope["prev_to"] == "2026-11-28"


def test_date_invalid_and_swap():
    today = date(2026, 12, 5)
    bad = resolve_date_scope("not-a-date", "also-bad", "custom", today=today)
    assert bad["preset"] == "30"
    assert bad["warning"]
    swapped = resolve_date_scope("2026-12-05", "2026-12-01", "custom", today=today)
    assert swapped["from_date"] == "2026-12-01"
    assert swapped["to_date"] == "2026-12-05"
    assert "swapped" in swapped["warning"].lower()


def test_date_span_cap():
    today = date(2026, 12, 5)
    wide = resolve_date_scope("2024-01-01", "2026-12-05", "custom", today=today)
    assert wide["preset"] == "30"
    assert "366" in wide["warning"]


def test_profit_discount_and_gst_excluded():
    # Two lines: 2x100 and 1x50, 10% document discount (25), costs 40 and 20
    d1 = allocated_discount(200, 250, 25)
    d2 = allocated_discount(50, 250, 25)
    assert d1 + d2 == Decimal("25.00")
    p1 = line_gross_profit(2, 100, 40, 250, 25)
    p2 = line_gross_profit(1, 50, 20, 250, 25)
    # net 180-80=100 and 45-20=25
    assert p1 == Decimal("100.00")
    assert p2 == Decimal("25.00")


def test_invoice_edit_unit_cost_policy():
    kept = unit_cost_on_invoice_edit(
        {"unit_cost": 40, "unit_cost_origin": "captured"}, 999
    )
    assert kept == (40.0, "captured")
    backfill = unit_cost_on_invoice_edit(
        {"unit_cost": 12, "unit_cost_origin": "backfill"}, 50
    )
    assert backfill == (12.0, "backfill")
    added = unit_cost_on_invoice_edit(None, 77)
    assert added == (77.0, "revised")
    missing_cost = unit_cost_on_invoice_edit({"unit_cost": None, "unit_cost_origin": "captured"}, 9)
    assert missing_cost == (9.0, "revised")


def test_period_delta():
    up = period_delta(150, 100)
    assert up["direction"] == "up"
    assert up["pct"] == 50.0
    flat = period_delta(0, 0)
    assert flat["pct"] is None
    new = period_delta(10, 0)
    assert new["pct"] == 100.0


def test_health_does_not_double_count_low_stock_and_inventory():
    # 5 on-hand low + 5 stockouts of 10 SKUs must not apply both weights to all 10
    low, inv, low_w, inv_w = stock_health_deductions(5, 5, 10)
    assert low == 10
    assert inv == 18
    assert low + inv < low_w + inv_w
    empty_low, empty_inv, _, _ = stock_health_deductions(0, 0, 0)
    assert empty_low == 0
    assert empty_inv == inv_w


def test_health_weights_complete():
    assert set(BUSINESS_HEALTH) == {
        "LOW_STOCK_WEIGHT",
        "PENDING_PAYMENT_WEIGHT",
        "SALES_ACTIVITY_WEIGHT",
        "PURCHASE_ACTIVITY_WEIGHT",
        "INVENTORY_WEIGHT",
    }
    assert sum(BUSINESS_HEALTH.values()) == 100


def test_tid_rejects_frontend_tenant():
    with pytest.raises(RuntimeError):
        tid(99)


def _flask_ctx(tenant_id):
    from flask import Flask

    app = Flask(__name__)
    app.secret_key = "dashboard-test"
    ctx = app.test_request_context("/dashboard")
    ctx.push()
    session["tenant_id"] = tenant_id
    g.tenant_id = tenant_id
    return ctx


def _table_exists(cur, name):
    cur.execute(
        """
        SELECT COUNT(*) AS c FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
        """,
        (name,),
    )
    return cur.fetchone()["c"] > 0


def _ensure_core_tables(cur):
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS customers (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            tenant_id INT NOT NULL,
            customer_code VARCHAR(40) DEFAULT NULL,
            name VARCHAR(200) NOT NULL,
            status VARCHAR(20) DEFAULT 'Active'
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS products (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            tenant_id INT NOT NULL,
            name VARCHAR(200) NOT NULL,
            sku VARCHAR(80) DEFAULT NULL,
            cost_price DECIMAL(12,2) DEFAULT 0,
            selling_price DECIMAL(12,2) DEFAULT 0,
            stock_qty DECIMAL(12,3) DEFAULT 0,
            status VARCHAR(20) DEFAULT 'active',
            low_stock_threshold INT NOT NULL DEFAULT 0
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sales (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            tenant_id INT NOT NULL,
            invoice_no VARCHAR(40) DEFAULT NULL,
            customer_id INT DEFAULT NULL,
            sale_date DATE NOT NULL,
            discount_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
            gst_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
            total_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
            sale_status VARCHAR(20) NOT NULL DEFAULT 'Confirmed',
            payment_status VARCHAR(20) NOT NULL DEFAULT 'Pending',
            paid_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
            discount DECIMAL(10,2) NOT NULL DEFAULT 0
        )
        """
    )
    cur.execute("SHOW COLUMNS FROM sales LIKE 'discount'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE sales ADD COLUMN discount DECIMAL(10,2) NOT NULL DEFAULT 0"
        )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sale_items (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            tenant_id INT NOT NULL,
            sale_id INT NOT NULL,
            product_id INT DEFAULT NULL,
            qty DECIMAL(12,3) NOT NULL,
            price DECIMAL(12,2) NOT NULL,
            line_total DECIMAL(12,2) NOT NULL,
            unit_cost DECIMAL(12,4) DEFAULT NULL,
            unit_cost_origin VARCHAR(20) DEFAULT NULL
        )
        """
    )
    for table in ("sale_items", "pos_sale_items"):
        if not _table_exists(cur, table):
            continue
        cur.execute("SHOW COLUMNS FROM `%s` LIKE 'unit_cost'" % table)
        if not cur.fetchone():
            cur.execute(
                "ALTER TABLE `%s` ADD COLUMN unit_cost DECIMAL(12,4) DEFAULT NULL" % table
            )
        cur.execute("SHOW COLUMNS FROM `%s` LIKE 'unit_cost_origin'" % table)
        if not cur.fetchone():
            cur.execute(
                "ALTER TABLE `%s` ADD COLUMN unit_cost_origin VARCHAR(20) DEFAULT NULL" % table
            )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS purchases (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            tenant_id INT NOT NULL,
            purchase_no VARCHAR(40) DEFAULT NULL,
            vendor_id INT DEFAULT NULL,
            purchase_date DATE NOT NULL,
            total_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
            paid_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
            status VARCHAR(20) NOT NULL DEFAULT 'confirmed',
            payment_status VARCHAR(20) NOT NULL DEFAULT 'Pending'
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS stock_movements (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            tenant_id INT NOT NULL,
            product_id INT NOT NULL,
            movement_type VARCHAR(40) NOT NULL,
            quantity DECIMAL(12,3) NOT NULL,
            reference_id INT DEFAULT NULL,
            reference_type VARCHAR(40) DEFAULT NULL
        )
        """
    )


def _cleanup_dash(codes):
    from db import get_db_connection
    from utils.test_db import assert_test_database

    assert_test_database()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if not _table_exists(cur, "tenants"):
            return
        cur.execute(
            "SELECT id FROM tenants WHERE shop_code IN (%s, %s)" % ("%s", "%s"),
            codes,
        )
        ids = [row["id"] for row in cur.fetchall()]
        if ids:
            fmt = ",".join(["%s"] * len(ids))
            for table in (
                "stock_movements",
                "pos_payments",
                "pos_sale_items",
                "pos_sales",
                "payments",
                "sale_items",
                "sales",
                "purchases",
                "products",
                "customers",
                "users",
                "company",
            ):
                if _table_exists(cur, table):
                    cur.execute(f"DELETE FROM {table} WHERE tenant_id IN ({fmt})", ids)
            cur.execute(f"DELETE FROM tenants WHERE id IN ({fmt})", ids)
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def dash_tenants():
    from models import tenant_model

    codes = ("DSHA", "DSHB")
    from db import get_db_connection

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        _ensure_core_tables(cur)
        conn.commit()
    finally:
        cur.close()
        conn.close()
    _cleanup_dash(codes)
    a = tenant_model.create_tenant("Dash A", shop_code=codes[0])
    b = tenant_model.create_tenant("Dash B", shop_code=codes[1])
    yield a, b
    _cleanup_dash(codes)


def _seed_sale(
    cur, tenant_id, invoice, total, status, unit_cost, price, qty, discount_amount=0, origin="captured"
):
    cur.execute(
        """
        INSERT INTO customers (tenant_id, customer_code, name, status)
        VALUES (%s, %s, %s, 'Active')
        """,
        (tenant_id, invoice + "C", "Cust " + invoice),
    )
    customer_id = cur.lastrowid
    cur.execute(
        """
        INSERT INTO products (tenant_id, name, sku, cost_price, selling_price, stock_qty, status, low_stock_threshold)
        VALUES (%s, %s, %s, 999, %s, 50, 'active', 0)
        """,
        (tenant_id, "Prod " + invoice, invoice + "SKU", price),
    )
    product_id = cur.lastrowid
    today = date.today().isoformat()
    cur.execute(
        """
        INSERT INTO sales
        (tenant_id, invoice_no, customer_id, sale_date, discount_amount, gst_amount, total_amount,
         sale_status, payment_status, paid_amount)
        VALUES (%s, %s, %s, %s, %s, 0, %s, %s, 'Pending', 0)
        """,
        (tenant_id, invoice, customer_id, today, discount_amount, total, status),
    )
    sale_id = cur.lastrowid
    cur.execute(
        """
        INSERT INTO sale_items (tenant_id, sale_id, product_id, qty, price, line_total, unit_cost, unit_cost_origin)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (tenant_id, sale_id, product_id, qty, price, qty * price, unit_cost, origin),
    )
    return sale_id


def test_tenant_isolation_and_profit_uses_unit_cost(dash_tenants):
    from db import get_db_connection
    from models.dashboard_model import DashboardQueries

    tenant_a, tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        _seed_sale(cur, tenant_a["id"], "DA-1", 100, "Confirmed", unit_cost=40, price=100, qty=1)
        _seed_sale(cur, tenant_a["id"], "DA-X", 500, "Cancelled", unit_cost=1, price=500, qty=1)
        _seed_sale(cur, tenant_b["id"], "DB-1", 800, "Confirmed", unit_cost=10, price=800, qty=1)
        conn.commit()
    finally:
        cur.close()
        conn.close()

    today = date.today().isoformat()
    ctx = _flask_ctx(tenant_a["id"])
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            q = DashboardQueries(cur)
            totals = q.range_totals(today, today)
            profit = q.gross_profit(today, today)
            assert totals["invoice_sales"] == 100.0
            assert totals["sales"] == 100.0
            assert profit["amount"] == 60.0
            assert profit["quality"] == "verified"
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()

    ctx = _flask_ctx(tenant_b["id"])
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            q = DashboardQueries(cur)
            totals = q.range_totals(today, today)
            assert totals["invoice_sales"] == 800.0
            assert totals["sales"] == 800.0
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()


def test_collections_use_payment_date_not_sale_date(dash_tenants):
    from db import get_db_connection
    from models.dashboard_model import DashboardQueries

    tenant_a, _tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sale_id = _seed_sale(
            cur, tenant_a["id"], "DA-PAY", 100, "Confirmed", unit_cost=40, price=100, qty=1
        )
        old = (date.today() - timedelta(days=10)).isoformat()
        cur.execute(
            """
            INSERT INTO payments (tenant_id, sale_id, payment_date, amount, payment_mode)
            VALUES (%s, %s, %s, 40, 'Cash')
            """,
            (tenant_a["id"], sale_id, old),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    today = date.today().isoformat()
    ctx = _flask_ctx(tenant_a["id"])
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            q = DashboardQueries(cur)
            assert q.collections(today, today) == 0.0
            assert q.collections(old, old) == 40.0
            cur.execute(
                "UPDATE sales SET sale_status='Cancelled' WHERE id=%s AND tenant_id=%s",
                (sale_id, tenant_a["id"]),
            )
            conn.commit()
            assert q.collections(old, old) == 0.0
            cancelled = q.cancelled_document_totals(today, today)
            assert cancelled["invoice_amount"] == 100.0
            assert cancelled["amount"] == 100.0
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()


def test_cancel_sale_restores_all_lines_and_drops_collections(dash_tenants):
    from db import get_db_connection
    from models import sales_model
    from models.dashboard_model import DashboardQueries

    tenant_a, _tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sale_id = _seed_sale(
            cur, tenant_a["id"], "DA-CAN", 150, "Confirmed", unit_cost=10, price=50, qty=1
        )
        cur.execute(
            "SELECT id AS product_id, stock_qty FROM products WHERE tenant_id=%s AND sku=%s",
            (tenant_a["id"], "DA-CANSKU"),
        )
        first = cur.fetchone()
        cur.execute(
            """
            INSERT INTO products (tenant_id, name, sku, cost_price, selling_price, stock_qty, status, low_stock_threshold)
            VALUES (%s, 'Prod DA-CAN-2', 'DA-CAN2SKU', 8, 100, 20, 'active', 0)
            """,
            (tenant_a["id"],),
        )
        second_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO sale_items (tenant_id, sale_id, product_id, qty, price, line_total, unit_cost, unit_cost_origin)
            VALUES (%s, %s, %s, 1, 100, 100, 8, 'captured')
            """,
            (tenant_a["id"], sale_id, second_id),
        )
        cur.execute(
            "UPDATE sales SET total_amount=150, paid_amount=150, payment_status='Paid' WHERE id=%s",
            (sale_id,),
        )
        cur.execute(
            """
            INSERT INTO payments (tenant_id, sale_id, payment_date, amount, payment_mode)
            VALUES (%s, %s, %s, 150, 'Cash')
            """,
            (tenant_a["id"], sale_id, date.today().isoformat()),
        )
        conn.commit()
        start_stock_first = float(first["stock_qty"])
        first_id = first["product_id"]
    finally:
        cur.close()
        conn.close()

    ctx = _flask_ctx(tenant_a["id"])
    try:
        sales_model.cancel_sale(sale_id)
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute("SELECT sale_status FROM sales WHERE id=%s", (sale_id,))
            assert cur.fetchone()["sale_status"] == "Cancelled"
            cur.execute("SELECT stock_qty FROM products WHERE id=%s", (first_id,))
            assert float(cur.fetchone()["stock_qty"]) == start_stock_first + 1
            cur.execute("SELECT stock_qty FROM products WHERE id=%s", (second_id,))
            assert float(cur.fetchone()["stock_qty"]) == 21
            cur.execute(
                "SELECT COUNT(*) AS c FROM stock_movements WHERE tenant_id=%s AND reference_id=%s AND reference_type='sale'",
                (tenant_a["id"], sale_id),
            )
            assert cur.fetchone()["c"] == 2
            q = DashboardQueries(cur)
            today = date.today().isoformat()
            assert q.collections(today, today) == 0.0
            cancelled = q.cancelled_document_totals(today, today)
            assert cancelled["invoice_amount"] == 150.0
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()


def test_backfilled_cost_is_estimated_profit(dash_tenants):
    from db import get_db_connection
    from models.dashboard_model import DashboardQueries

    tenant_a, _tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        _seed_sale(
            cur,
            tenant_a["id"],
            "DA-EST",
            100,
            "Confirmed",
            unit_cost=40,
            price=100,
            qty=1,
            origin="backfill",
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    today = date.today().isoformat()
    ctx = _flask_ctx(tenant_a["id"])
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            profit = DashboardQueries(cur).gross_profit(today, today)
            assert profit["amount"] == 60.0
            assert profit["quality"] == "estimated"
            assert profit["estimated_lines"] == 1
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()


def test_top_products_allocate_document_discount(dash_tenants):
    from db import get_db_connection
    from models.dashboard_model import DashboardQueries

    tenant_a, _tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        _seed_sale(
            cur,
            tenant_a["id"],
            "DA-DISC",
            90,
            "Confirmed",
            unit_cost=10,
            price=100,
            qty=1,
            discount_amount=10,
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    today = date.today().isoformat()
    ctx = _flask_ctx(tenant_a["id"])
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            rows = DashboardQueries(cur).top_products(today, today)
            assert rows
            assert rows[0]["revenue"] == 90.0
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()


def test_recent_payments_include_pos(dash_tenants):
    from db import get_db_connection
    from models.dashboard_model import DashboardQueries

    tenant_a, _tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sale_id = _seed_sale(
            cur, tenant_a["id"], "DA-RP", 100, "Confirmed", unit_cost=40, price=100, qty=1
        )
        today = date.today().isoformat()
        cur.execute(
            """
            INSERT INTO payments (tenant_id, sale_id, payment_date, amount, payment_mode)
            VALUES (%s, %s, %s, 25, 'Cash')
            """,
            (tenant_a["id"], sale_id, today),
        )
        cur.execute(
            """
            INSERT INTO pos_sales
            (tenant_id, bill_no, session_id, sale_date, subtotal, discount_amount,
             gst_amount, total_amount, payment_mode, paid_amount)
            VALUES (%s, %s, 1, %s, 50, 0, 0, 50, 'UPI', 50)
            """,
            (tenant_a["id"], "POS-DA-RP", today),
        )
        pos_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO pos_payments (tenant_id, pos_sale_id, payment_mode, amount)
            VALUES (%s, %s, 'UPI', 50)
            """,
            (tenant_a["id"], pos_id),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    ctx = _flask_ctx(tenant_a["id"])
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            rows = DashboardQueries(cur).recent_payments()
            sources = {r["source"] for r in rows}
            assert "Sale" in sources
            assert "POS" in sources
            pos_row = next(r for r in rows if r["source"] == "POS")
            assert pos_row["payment_mode"] == "UPI"
            assert pos_row["invoice_no"] == "POS-DA-RP"
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()


def test_paid_invoice_without_ledger_is_collection_and_receipt(dash_tenants):
    from db import get_db_connection
    from models import payment_model
    from models.dashboard_model import DashboardQueries

    tenant_a, tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sale_id = _seed_sale(
            cur, tenant_a["id"], "DA-PAID", 120, "Confirmed", unit_cost=40, price=120, qty=1
        )
        cur.execute(
            "UPDATE sales SET paid_amount=120, payment_status='Paid' WHERE id=%s",
            (sale_id,),
        )
        other = _seed_sale(
            cur, tenant_b["id"], "DB-PAID", 999, "Confirmed", unit_cost=1, price=999, qty=1
        )
        cur.execute(
            "UPDATE sales SET paid_amount=999, payment_status='Paid' WHERE id=%s",
            (other,),
        )
        ledger = _seed_sale(
            cur, tenant_a["id"], "DA-LED", 80, "Confirmed", unit_cost=10, price=80, qty=1
        )
        today = date.today().isoformat()
        cur.execute(
            "UPDATE sales SET paid_amount=80, payment_status='Paid' WHERE id=%s",
            (ledger,),
        )
        cur.execute(
            """
            INSERT INTO payments (tenant_id, sale_id, payment_date, amount, payment_mode)
            VALUES (%s, %s, %s, 80, 'Cash')
            """,
            (tenant_a["id"], ledger, today),
        )
        cur.execute(
            """
            INSERT INTO pos_sales
            (tenant_id, bill_no, session_id, sale_date, subtotal, discount_amount,
             gst_amount, total_amount, payment_mode, paid_amount)
            VALUES (%s, %s, 1, %s, 45, 0, 0, 45, 'Cash', 45)
            """,
            (tenant_a["id"], "POS-DA-PAID", today),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    ctx = _flask_ctx(tenant_a["id"])
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            q = DashboardQueries(cur)
            today = date.today().isoformat()
            assert q.collections(today, today) == 245.0
            by_date = {row["date"]: row["total"] for row in q.collections_by_date(today, today)}
            assert by_date[today] == 245.0
            recent = q.recent_payments()
            invoices = {row["invoice_no"] for row in recent}
            assert "DA-PAID" in invoices
            assert "DA-LED" in invoices
            assert "POS-DA-PAID" in invoices
            assert "DB-PAID" not in invoices
            assert sum(row["amount"] for row in recent if row["invoice_no"] == "DA-LED") == 80.0
        finally:
            cur.close()
            conn.close()
        receipts = payment_model.get_recent_receipts()
        numbers = {row["invoice_no"] for row in receipts}
        assert "DA-PAID" in numbers
        assert "POS-DA-PAID" in numbers
        assert "DB-PAID" not in numbers
        paid_row = next(row for row in receipts if row["invoice_no"] == "DA-PAID")
        assert (paid_row.get("payment_status") or "").lower() == "paid"
        assert float(paid_row["amount"]) == 120.0
    finally:
        ctx.pop()


def test_update_sale_keeps_captured_cost_after_product_cost_change(dash_tenants):
    from db import get_db_connection
    from models.dashboard_model import DashboardQueries
    from models.sales_model import update_sale

    tenant_a, tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sale_id = _seed_sale(
            cur,
            tenant_a["id"],
            "DA-EDIT",
            100,
            "Confirmed",
            unit_cost=40,
            price=100,
            qty=1,
            origin="captured",
        )
        cur.execute(
            "SELECT customer_id FROM sales WHERE id=%s AND tenant_id=%s",
            (sale_id, tenant_a["id"]),
        )
        customer_id = cur.fetchone()["customer_id"]
        cur.execute(
            "SELECT product_id FROM sale_items WHERE sale_id=%s AND tenant_id=%s",
            (sale_id, tenant_a["id"]),
        )
        product_id = cur.fetchone()["product_id"]
        cur.execute(
            "UPDATE products SET cost_price=5 WHERE id=%s AND tenant_id=%s",
            (product_id, tenant_a["id"]),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    ctx = _flask_ctx(tenant_a["id"])
    try:
        update_sale(
            sale_id,
            customer_id,
            0,
            [{"product_id": product_id, "qty": 1, "price": 100}],
        )
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT unit_cost, unit_cost_origin
                FROM sale_items
                WHERE sale_id=%s AND tenant_id=%s
                """,
                (sale_id, tenant_a["id"]),
            )
            line = cur.fetchone()
            assert float(line["unit_cost"]) == 40.0
            assert line["unit_cost_origin"] == "captured"
            today = date.today().isoformat()
            profit = DashboardQueries(cur).gross_profit(today, today)
            assert profit["amount"] == 60.0
            assert profit["quality"] == "verified"
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()

    ctx = _flask_ctx(tenant_b["id"])
    try:
        with pytest.raises(ValueError, match="Sale not found"):
            update_sale(
                sale_id,
                customer_id,
                0,
                [{"product_id": product_id, "qty": 1, "price": 100}],
            )
    finally:
        ctx.pop()


def test_update_sale_new_line_is_revised_not_captured(dash_tenants):
    from db import get_db_connection
    from models.sales_model import update_sale

    tenant_a, _tenant_b = dash_tenants
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sale_id = _seed_sale(
            cur,
            tenant_a["id"],
            "DA-NEWL",
            100,
            "Confirmed",
            unit_cost=40,
            price=100,
            qty=1,
            origin="captured",
        )
        cur.execute(
            "SELECT customer_id FROM sales WHERE id=%s AND tenant_id=%s",
            (sale_id, tenant_a["id"]),
        )
        customer_id = cur.fetchone()["customer_id"]
        cur.execute(
            "SELECT product_id FROM sale_items WHERE sale_id=%s AND tenant_id=%s",
            (sale_id, tenant_a["id"]),
        )
        old_product = cur.fetchone()["product_id"]
        cur.execute(
            """
            INSERT INTO products (tenant_id, name, sku, cost_price, selling_price, stock_qty, status, low_stock_threshold)
            VALUES (%s, 'New line SKU', 'DA-NEWL-2', 22, 50, 20, 'active', 0)
            """,
            (tenant_a["id"],),
        )
        new_product = cur.lastrowid
        conn.commit()
    finally:
        cur.close()
        conn.close()

    ctx = _flask_ctx(tenant_a["id"])
    try:
        update_sale(
            sale_id,
            customer_id,
            0,
            [
                {"product_id": old_product, "qty": 2, "price": 100},
                {"product_id": new_product, "qty": 1, "price": 50},
            ],
        )
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT product_id, qty, unit_cost, unit_cost_origin
                FROM sale_items
                WHERE sale_id=%s AND tenant_id=%s
                ORDER BY id
                """,
                (sale_id, tenant_a["id"]),
            )
            rows = {int(r["product_id"]): r for r in cur.fetchall()}
            old_line = rows[int(old_product)]
            new_line = rows[int(new_product)]
            assert float(old_line["qty"]) == 2
            assert float(old_line["unit_cost"]) == 40.0
            assert old_line["unit_cost_origin"] == "captured"
            assert float(new_line["unit_cost"]) == 22.0
            assert new_line["unit_cost_origin"] == "revised"
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()
