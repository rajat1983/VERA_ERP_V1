import secrets
import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest
from flask import Flask, g, session
from werkzeug.exceptions import Forbidden

from db import get_db_connection
from models import pos_model, product_model, service_model, tenant_model
from utils.tenant import tid
from utils.schema import ensure_schema
from utils.test_db import assert_test_database


CODES = ("POSA", "POSB")
_app = Flask(__name__)
_app.secret_key = "test-pos"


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
                "pos_refunds",
                "pos_payments",
                "pos_sale_items",
                "pos_sales",
                "pos_sessions",
                "stock_movements",
                "products",
                "product_categories",
                "product_units",
                "product_types",
                "services",
                "customers",
                "audit_log",
                "service_categories",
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
    a = tenant_model.create_tenant("POS A", shop_code=CODES[0])
    b = tenant_model.create_tenant("POS B", shop_code=CODES[1])
    for tenant in (a, b):
        ctx = _ctx(tenant["id"])
        try:
            product_model.ensure_category("Grocery")
            product_model.ensure_unit("pcs")
            product_model.resolve_product_type("finished_goods")
            product_model.resolve_product_type("raw_material")
        finally:
            ctx.pop()
    yield a, b
    _cleanup()


def _ctx(tenant_id):
    ctx = _app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = "admin"
    session["user_id"] = 900 + int(tenant_id)
    g.tenant_id = tenant_id
    return ctx


def _uid(tenant):
    return 900 + int(tenant["id"])


def _payload(sku, **overrides):
    data = {
        "vendor_id": None,
        "name": "POS %s" % sku,
        "short_name": None,
        "brand": None,
        "sku": sku,
        "barcode": sku + "-BC",
        "image": None,
        "cost_price": 8,
        "selling_price": 20,
        "mrp": 22,
        "stock_qty": 10,
        "reorder_level": 0,
        "low_stock_threshold": 0,
        "tax_rate": 5,
        "hsn_code": None,
        "unit": "pcs",
        "product_type": "finished_goods",
        "category": "Grocery",
        "description": None,
        "status": "active",
    }
    data.update(overrides)
    return data


def _add_customer(code, name):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO customers (tenant_id, customer_code, name, status) VALUES (%s, %s, %s, %s)",
            (tid(), code, name, "active"),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        cur.close()
        conn.close()


def _start(tenant):
    return pos_model.start_session(_uid(tenant))


def _sale(tenant, items, **kwargs):
    return pos_model.complete_sale(
        kwargs.get("user_id", _uid(tenant)),
        kwargs.get("customer_id"),
        items,
        kwargs.get("discount_amount", 0),
        kwargs.get("payment_mode", "cash"),
        kwargs.get("payments") or [],
        kwargs.get("request_id") or secrets.token_hex(16),
    )


def test_product_checkout_uses_database_price_and_ignores_client(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("P%s" % stamp, selling_price=20, tax_rate=5, stock_qty=10, cost_price=8))
        _start(tenant_a)
        result = _sale(
            tenant_a,
            [{"item_type": "product", "product_id": pid, "qty": 2, "price": 1, "tax_rate": 99, "name": "Hacked"}],
        )
        assert result["bill_no"].startswith("POS")
        assert float(result["subtotal"]) == 40.0
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT name, price, tax_rate, unit_cost, unit_cost_origin FROM pos_sale_items WHERE pos_sale_id=%s",
            (result["id"],),
        )
        line = cur.fetchone()
        cur.execute("SELECT stock_qty FROM products WHERE id=%s", (pid,))
        stock = cur.fetchone()["stock_qty"]
        cur.execute(
            "SELECT COUNT(*) AS c FROM stock_movements WHERE tenant_id=%s AND reference_id=%s AND reference_type='pos'",
            (tenant_a["id"], result["id"]),
        )
        moves = cur.fetchone()["c"]
        cur.close()
        conn.close()
        assert line["name"] == "POS P%s" % stamp
        assert float(line["price"]) == 20
        assert float(line["tax_rate"]) == 5
        assert float(line["unit_cost"]) == 8
        assert line["unit_cost_origin"] == "captured"
        assert float(stock) == 8
        assert moves == 1
        sale, items = pos_model.get_pos_sale_by_id(result["id"])
        assert sale["invoice_no"] == result["bill_no"]
        assert len(items) == 1
        assert items[0]["product_name"] == "POS P%s" % stamp
        assert float(items[0]["qty"]) == 2
        assert float(items[0]["price"]) == 20
        assert float(items[0]["tax_rate"]) == 5
        assert float(items[0]["line_total"]) == 40
        assert items[0]["unit"] == "pcs"
        from controllers.sales_controller import _invoice_line

        mapped = _invoice_line(items[0])
        assert mapped["product_name"] == items[0]["product_name"]
        view_src = Path("templates/sales/sale_view.html").read_text(encoding="utf-8")
        assert "i.product_name" in view_src
        assert "invoice-items" in view_src
        assert "Shop Details" in view_src
        assert "Company Details" not in view_src
        assert "invoice-totals" in view_src
        assert "display: table-footer-group" not in view_src
        assert "page-break-inside: auto" in view_src
    finally:
        ctx.pop()


def test_inactive_raw_and_cross_tenant_products_rejected(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        inactive = product_model.add_product(_payload("I%s" % stamp, status="inactive"))
        raw = product_model.add_product(_payload("R%s" % stamp, product_type="raw_material"))
        _start(tenant_a)
        with pytest.raises(ValueError, match="Inactive"):
            _sale(tenant_a, [{"item_type": "product", "product_id": inactive, "qty": 1, "price": 20}])
        with pytest.raises(ValueError, match="cannot be sold"):
            _sale(tenant_a, [{"item_type": "product", "product_id": raw, "qty": 1, "price": 20}])
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        foreign = product_model.add_product(_payload("B%s" % stamp))
        _start(tenant_b)
    finally:
        ctx.pop()
    ctx = _ctx(tenant_a["id"])
    try:
        with pytest.raises(ValueError, match="no longer available"):
            _sale(tenant_a, [{"item_type": "product", "product_id": foreign, "qty": 1, "price": 20}])
    finally:
        ctx.pop()


def test_service_checkout_and_rejections(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        cat = "POSDocs%s" % stamp
        sid = service_model.add_service("Print %s" % stamp, cat, "page", 12.5, 1)
        inactive = service_model.add_service("Old %s" % stamp, cat, "page", 9, 0)
        _start(tenant_a)
        result = _sale(
            tenant_a,
            [{"item_type": "service", "product_id": sid, "qty": 2, "price": 1, "name": "Hacked"}],
        )
        assert float(result["subtotal"]) == 25.0
        with pytest.raises(ValueError, match="Inactive"):
            _sale(tenant_a, [{"item_type": "service", "product_id": inactive, "qty": 1, "price": 9}])
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        other = service_model.add_service("Other %s" % stamp, "POSBDocs%s" % stamp, "page", 4, 1)
    finally:
        ctx.pop()
    ctx = _ctx(tenant_a["id"])
    try:
        with pytest.raises(ValueError, match="no longer available"):
            _sale(tenant_a, [{"item_type": "service", "product_id": other, "qty": 1, "price": 4}])
    finally:
        ctx.pop()


def test_quick_sale_validation_and_nonfinite(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        _start(tenant_a)
        ok = _sale(
            tenant_a,
            [{"item_type": "quick", "name": "Bag", "qty": 1, "price": "15.50"}],
        )
        assert float(ok["subtotal"]) == 15.5
        with pytest.raises(ValueError):
            _sale(tenant_a, [{"item_type": "quick", "name": "", "qty": 1, "price": 5}])
        with pytest.raises(ValueError):
            _sale(tenant_a, [{"item_type": "quick", "product_id": 1, "name": "Bag", "qty": 1, "price": 5}])
        with pytest.raises(ValueError):
            _sale(tenant_a, [{"item_type": "product", "product_id": 1, "qty": "nan", "price": 5}])
        with pytest.raises(ValueError):
            _sale(tenant_a, [{"item_type": "quick", "name": "Bag", "qty": -1, "price": 5}])
        with pytest.raises(ValueError):
            _sale(tenant_a, [{"item_type": "quick", "name": "Bag", "qty": 1, "price": "inf"}])
        with pytest.raises(ValueError):
            _sale(tenant_a, [{"item_type": "widget", "name": "X", "qty": 1, "price": 1}])
    finally:
        ctx.pop()


def test_customer_payments_stock_and_rollback(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("S%s" % stamp, stock_qty=4, selling_price=10, tax_rate=0))
        pid2 = product_model.add_product(_payload("T%s" % stamp, stock_qty=2, selling_price=10, tax_rate=0))
        cid = _add_customer("C%s" % stamp, "Buyer")
        _start(tenant_a)
        cash = _sale(tenant_a, [{"item_type": "product", "product_id": pid, "qty": 1, "price": 99}], payment_mode="cash")
        assert cash["bill_no"]
        upi = _sale(tenant_a, [{"item_type": "product", "product_id": pid, "qty": 1, "price": 99}], payment_mode="upi")
        assert upi["bill_no"] != cash["bill_no"]
        split = _sale(
            tenant_a,
            [{"item_type": "product", "product_id": pid, "qty": 1, "price": 99}],
            payment_mode="split",
            payments=[{"mode": "cash", "amount": 6}, {"mode": "upi", "amount": 4}],
        )
        assert float(split["grand_total"]) == 10
        with pytest.raises(ValueError, match="Payment"):
            _sale(
                tenant_a,
                [{"item_type": "product", "product_id": pid, "qty": 1, "price": 10}],
                payment_mode="split",
                payments=[{"mode": "cash", "amount": 1}, {"mode": "upi", "amount": 1}],
            )
        with pytest.raises(ValueError, match="Customer"):
            _sale(tenant_a, [{"item_type": "product", "product_id": pid2, "qty": 1, "price": 10}], customer_id="abc")
        _sale(tenant_a, [{"item_type": "product", "product_id": pid2, "qty": 1, "price": 10}], customer_id=cid)
        with pytest.raises(ValueError, match="Insufficient"):
            _sale(
                tenant_a,
                [
                    {"item_type": "product", "product_id": pid2, "qty": 3, "price": 10},
                    {"item_type": "product", "product_id": pid2, "qty": 3, "price": 10},
                ],
            )
        conn = _conn()
        cur = conn.cursor()
        cur.execute("SELECT stock_qty FROM products WHERE id=%s", (pid2,))
        left = float(cur.fetchone()["stock_qty"])
        cur.close()
        conn.close()
        assert left == 1
        with pytest.raises(ValueError, match="Insufficient"):
            _sale(
                tenant_a,
                [
                    {"item_type": "product", "product_id": pid2, "qty": 1, "price": 10},
                    {"item_type": "product", "product_id": pid, "qty": 99, "price": 10}],
            )
        conn = _conn()
        cur = conn.cursor()
        cur.execute("SELECT stock_qty FROM products WHERE id=%s", (pid2,))
        assert float(cur.fetchone()["stock_qty"]) == 1
        cur.close()
        conn.close()
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        other_c = _add_customer("CX%s" % stamp, "Other")
    finally:
        ctx.pop()
    ctx = _ctx(tenant_a["id"])
    try:
        with pytest.raises(ValueError):
            _sale(
                tenant_a,
                [{"item_type": "product", "product_id": pid2, "qty": 1, "price": 10}],
                customer_id=other_c,
            )
        with pytest.raises(ValueError, match="business day"):
            _sale(tenant_a, [{"item_type": "quick", "name": "X", "qty": 1, "price": 1}], user_id=1)
        with pytest.raises(ValueError, match="Discount"):
            _sale(
                tenant_a,
                [{"item_type": "product", "product_id": pid2, "qty": 1, "price": 10}],
                discount_amount=999,
            )
        conn = _conn()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS c FROM pos_sales WHERE tenant_id=%s", (tenant_a["id"],))
        before_fail = cur.fetchone()["c"]
        cur.execute("SELECT stock_qty FROM products WHERE id=%s", (pid2,))
        stock_before = float(cur.fetchone()["stock_qty"])
        cur.close()
        conn.close()

        real_get = pos_model.get_db_connection

        class _FailPayments:
            def __init__(self, conn):
                self._conn = conn

            def cursor(self):
                cur = self._conn.cursor()
                original = cur.execute

                def execute(sql, args=None):
                    if isinstance(sql, str) and "INSERT INTO pos_payments" in sql:
                        raise ValueError("payment write failed")
                    if args is None:
                        return original(sql)
                    return original(sql, args)

                cur.execute = execute
                return cur

            def commit(self):
                return self._conn.commit()

            def rollback(self):
                return self._conn.rollback()

            def close(self):
                return self._conn.close()

        pos_model.get_db_connection = lambda: _FailPayments(real_get())
        try:
            with pytest.raises(ValueError, match="payment write failed"):
                _sale(tenant_a, [{"item_type": "product", "product_id": pid2, "qty": 1, "price": 10}])
        finally:
            pos_model.get_db_connection = real_get
        conn = _conn()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS c FROM pos_sales WHERE tenant_id=%s", (tenant_a["id"],))
        after_fail = cur.fetchone()["c"]
        cur.execute("SELECT stock_qty FROM products WHERE id=%s", (pid2,))
        stock_after = float(cur.fetchone()["stock_qty"])
        cur.close()
        conn.close()
        assert after_fail == before_fail
        assert stock_after == stock_before
    finally:
        ctx.pop()


def test_concurrent_bill_numbers_and_permissions(shops, monkeypatch):
    from controllers import pos_controller as pc

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        p1 = product_model.add_product(_payload("U%s" % stamp, stock_qty=5, tax_rate=0))
        p2 = product_model.add_product(_payload("V%s" % stamp, stock_qty=5, tax_rate=0))
        _start(tenant_a)
        bills = []
        errors = []

        def worker(pid):
            c = _ctx(tenant_a["id"])
            try:
                row = _sale(tenant_a, [{"item_type": "product", "product_id": pid, "qty": 1, "price": 1}])
                bills.append(row["bill_no"])
            except Exception as exc:
                errors.append(str(exc))
            finally:
                c.pop()

        t1 = threading.Thread(target=worker, args=(p1,))
        t2 = threading.Thread(target=worker, args=(p2,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert not errors
        assert len(bills) == 2
        assert bills[0] != bills[1]
    finally:
        ctx.pop()

    monkeypatch.setattr(pc, "can", lambda action, module="*": False)
    ctx = _app.test_request_context("/pos/complete", method="POST", json={})
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "staff"
    g.tenant_id = tenant_a["id"]
    try:
        with pytest.raises(Forbidden):
            pc.complete()
        with pytest.raises(Forbidden):
            pc.session_start()
    finally:
        ctx.pop()

    js = Path("static/js/pos.js").read_text(encoding="utf-8")
    assert "X-CSRF-Token" in js
    assert "csrf_token" in js
    assert "checkoutBusy" in js
    assert "checkoutRequestId" in js
    assert "catalogSeq" in js
    assert "pdf_url" in js
    assert "suggestedName" in js
    assert "Print" in js
    from utils.invoice_pdf import build_invoice_pdf, invoice_pdf_filename

    assert invoice_pdf_filename("POS202600001") == "POS202600001.pdf"
    pdf_bytes, pdf_name = build_invoice_pdf(
        {
            "invoice_no": "POS202600001",
            "source": "pos",
            "customer_name": "Walk-in",
            "sale_date": None,
            "generated_by": "tester",
            "sale_status": "Confirmed",
            "payment_status": "Paid",
            "subtotal": 40,
            "discount": 0,
            "discount_amount": 0,
            "gst_amount": 2,
            "total_amount": 42,
            "amount_in_words": "Forty Two Only",
        },
        [{"product_name": "Soap", "hsn_code": "3401", "qty": 2, "unit": "pcs", "price": 20, "tax_rate": 5, "line_total": 40}],
        {"company_name": "NIROG"},
    )
    assert pdf_name == "POS202600001.pdf"
    assert pdf_bytes.startswith(b"%PDF")

    from utils.auth import validate_csrf

    csrf_app = Flask(__name__)
    csrf_app.secret_key = "pos-csrf"

    @csrf_app.before_request
    def _csrf():
        validate_csrf()

    @csrf_app.post("/pos/complete")
    def _complete():
        return "ok"

    client = csrf_app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "tok"
    missing = client.post("/pos/complete", json={"items": []})
    assert missing.status_code == 400
    ok = client.post("/pos/complete", headers={"X-CSRF-Token": "tok"}, json={"items": []})
    assert ok.status_code == 200


def _stock(product_id):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT stock_qty FROM products WHERE id=%s AND tenant_id=%s", (product_id, tid()))
        return Decimal(str(cur.fetchone()["stock_qty"]))
    finally:
        cur.close()
        conn.close()


def _sale_count(request_id):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM pos_sales WHERE tenant_id=%s AND checkout_request_id=%s",
            (tid(), request_id),
        )
        return cur.fetchone()["c"]
    finally:
        cur.close()
        conn.close()


def test_same_checkout_request_returns_the_existing_bill(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("IDEM%s" % stamp, stock_qty=5, selling_price=20, tax_rate=5))
        _start(tenant_a)
        request_id = "checkout-same-%s" % stamp
        items = [{"item_type": "product", "product_id": pid, "qty": 2, "price": 1}]
        first = _sale(tenant_a, items, request_id=request_id)
        second = _sale(tenant_a, items, request_id=request_id)
        assert second["id"] == first["id"]
        assert second["bill_no"] == first["bill_no"]
        assert _sale_count(request_id) == 1
        assert _stock(pid) == Decimal("3")
    finally:
        ctx.pop()


def test_new_checkout_request_creates_a_separate_bill(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("NEW%s" % stamp, stock_qty=6, selling_price=10, tax_rate=0))
        _start(tenant_a)
        items = [{"item_type": "product", "product_id": pid, "qty": 1}]
        first = _sale(tenant_a, items, request_id="checkout-a-%s" % stamp)
        second = _sale(tenant_a, items, request_id="checkout-b-%s" % stamp)
        assert first["id"] != second["id"]
        assert _stock(pid) == Decimal("4")
    finally:
        ctx.pop()


def test_concurrent_checkout_with_the_same_request_creates_one_bill(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("RACE%s" % stamp, stock_qty=4, selling_price=10, tax_rate=0))
        _start(tenant_a)
    finally:
        ctx.pop()
    request_id = "checkout-race-%s" % stamp
    items = [{"item_type": "product", "product_id": pid, "qty": 1}]
    results = []
    errors = []
    barrier = threading.Barrier(2)

    def worker():
        worker_ctx = _ctx(tenant_a["id"])
        try:
            barrier.wait(5)
            results.append(_sale(tenant_a, items, request_id=request_id))
        except Exception as exc:
            errors.append(exc)
        finally:
            worker_ctx.pop()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert errors == []
    assert len(results) == 2
    assert results[0]["id"] == results[1]["id"]
    ctx = _ctx(tenant_a["id"])
    try:
        assert _sale_count(request_id) == 1
        assert _stock(pid) == Decimal("3")
    finally:
        ctx.pop()


def test_checkout_retry_after_commit_does_not_sell_again(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("RETRY%s" % stamp, stock_qty=3, selling_price=10, tax_rate=0))
        _start(tenant_a)
        request_id = "checkout-retry-%s" % stamp
        items = [{"item_type": "product", "product_id": pid, "qty": 1}]
        first = _sale(tenant_a, items, request_id=request_id)
        assert _stock(pid) == Decimal("2")
        replay = _sale(tenant_a, [{"item_type": "product", "product_id": pid, "qty": 3}], request_id=request_id)
        assert replay["id"] == first["id"]
        assert _stock(pid) == Decimal("2")
    finally:
        ctx.pop()


def test_audit_failure_rolls_back_the_checkout(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("AUD%s" % stamp, stock_qty=5, selling_price=10, tax_rate=0))
        _start(tenant_a)
        request_id = "checkout-audit-%s" % stamp

        def fail_audit(*_args, **_kwargs):
            raise RuntimeError("audit table unavailable")

        monkeypatch.setattr(pos_model, "write_audit_on_cursor", fail_audit)
        with pytest.raises(RuntimeError, match="audit table unavailable"):
            _sale(tenant_a, [{"item_type": "product", "product_id": pid, "qty": 1}], request_id=request_id)
        assert _sale_count(request_id) == 0
        assert _stock(pid) == Decimal("5")
        monkeypatch.undo()
        saved = _sale(tenant_a, [{"item_type": "product", "product_id": pid, "qty": 1}], request_id=request_id)
        assert saved["bill_no"].startswith("POS")
        assert _stock(pid) == Decimal("4")
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT action FROM audit_log
            WHERE tenant_id=%s AND module='pos' AND entity='sale' AND entity_id=%s
            """,
            (tenant_a["id"], saved["id"]),
        )
        actions = [row["action"] for row in cur.fetchall()]
        cur.close()
        conn.close()
        assert "CREATE" in actions
    finally:
        ctx.pop()


def test_raw_products_are_excluded_from_catalog_and_checkout(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        product_model.resolve_product_type("raw")
        finished = product_model.add_product(_payload("FIN%s" % stamp, category="Saleable"))
        raw_material = product_model.add_product(_payload("RWM%s" % stamp, product_type="raw_material", category="HiddenRaw"))
        raw = product_model.add_product(_payload("RAW%s" % stamp, product_type="raw", category="HiddenRaw"))
        catalog_ids = {row["id"] for row in pos_model.catalog()}
        assert finished in catalog_ids
        assert raw_material not in catalog_ids
        assert raw not in catalog_ids
        assert "HiddenRaw" not in pos_model.categories()
        assert "Saleable" in pos_model.categories()
        _start(tenant_a)
        with pytest.raises(ValueError, match="cannot be sold"):
            _sale(tenant_a, [{"item_type": "product", "product_id": raw, "qty": 1}])
        assert _stock(raw) == Decimal("10")
    finally:
        ctx.pop()


def test_catalog_closes_connection_when_the_query_fails(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    closed = []

    class BrokenCursor:
        def execute(self, *_args, **_kwargs):
            raise RuntimeError("secret_column exploded")

        def close(self):
            closed.append("cursor")

    class BrokenConnection:
        def cursor(self):
            return BrokenCursor()

        def close(self):
            closed.append("connection")

    monkeypatch.setattr(pos_model, "get_db_connection", lambda: BrokenConnection())
    ctx = _ctx(tenant_a["id"])
    try:
        with pytest.raises(RuntimeError, match="secret_column"):
            pos_model.catalog()
        assert closed == ["cursor", "connection"]
        from controllers import pos_controller

        route = _app.test_request_context("/pos/catalog?q=soap")
        route.push()
        try:
            response, status = pos_controller.catalog()
        finally:
            route.pop()
        body = response.get_json()
        assert status == 500
        assert body["error"] == "Could not load the catalog."
        assert "secret_column" not in str(body)
    finally:
        ctx.pop()


def test_cancel_restores_stock_once_and_keeps_the_payment(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("CAN%s" % stamp, stock_qty=8, selling_price=20, tax_rate=5))
        _start(tenant_a)
        result = _sale(
            tenant_a,
            [{"item_type": "product", "product_id": pid, "qty": 2}],
            payments=[{"mode": "cash", "amount": 21}, {"mode": "upi", "amount": 21}],
            payment_mode="split",
        )
        assert _stock(pid) == Decimal("6")
        pos_model.cancel_pos_sale(result["id"])
        assert _stock(pid) == Decimal("8")
        with pytest.raises(ValueError, match="already cancelled"):
            pos_model.cancel_pos_sale(result["id"])
        assert _stock(pid) == Decimal("8")
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT sale_status, payment_status, paid_amount FROM pos_sales WHERE id=%s AND tenant_id=%s",
            (result["id"], tenant_a["id"]),
        )
        sale = cur.fetchone()
        cur.execute(
            "SELECT payment_mode, amount FROM pos_payments WHERE pos_sale_id=%s AND tenant_id=%s ORDER BY id",
            (result["id"], tenant_a["id"]),
        )
        payments = cur.fetchall()
        cur.execute(
            """
            SELECT action FROM audit_log
            WHERE tenant_id=%s AND module='pos' AND entity='sale' AND entity_id=%s AND action='CANCEL'
            """,
            (tenant_a["id"], result["id"]),
        )
        audits = cur.fetchall()
        cur.close()
        conn.close()
        assert sale["sale_status"] == "Cancelled"
        assert sale["payment_status"] == "Paid"
        assert float(sale["paid_amount"]) == 42
        assert [(row["payment_mode"], float(row["amount"])) for row in payments] == [("cash", 21.0), ("upi", 21.0)]
        assert len(audits) == 1
    finally:
        ctx.pop()


def test_pos_refund_records_money_and_restores_stock_once(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("RFD%s" % stamp, stock_qty=5, selling_price=10, tax_rate=0))
        _start(tenant_a)
        result = _sale(tenant_a, [{"item_type": "product", "product_id": pid, "qty": 2}])
        assert _stock(pid) == Decimal("3")
        first = pos_model.refund_pos_sale(result["id"], "refund-pos-%s" % result["id"], _uid(tenant_a))
        second = pos_model.refund_pos_sale(result["id"], "refund-pos-%s" % result["id"], _uid(tenant_a))
        assert second["id"] == first["id"]
        assert second["replayed"] is True
        assert _stock(pid) == Decimal("5")
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS c FROM pos_refunds WHERE tenant_id=%s AND pos_sale_id=%s",
            (tenant_a["id"], result["id"]),
        )
        assert cur.fetchone()["c"] == 1
        cur.close()
        conn.close()
    finally:
        ctx.pop()


def test_pos_day_close_records_cash_variance(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("DAY%s" % stamp, stock_qty=5, selling_price=10, tax_rate=0))
        _start(tenant_a)
        _sale(tenant_a, [{"item_type": "product", "product_id": pid, "qty": 1}])
        closed = pos_model.close_session(_uid(tenant_a), "100", "110")
        assert closed["expected_cash"] == Decimal("110.00")
        assert closed["variance"] == Decimal("0.00")
        assert pos_model.current_session(_uid(tenant_a)) is None
    finally:
        ctx.pop()
