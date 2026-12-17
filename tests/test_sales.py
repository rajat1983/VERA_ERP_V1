import time
from decimal import Decimal
from pathlib import Path

import pytest
from flask import Flask, g, session
from werkzeug.exceptions import BadRequest

from controllers import sales_controller as sc
from db import get_db_connection
from models import customer_model, payment_model, pos_model, product_model, sales_model, tenant_model
from utils.schema import ensure_sale_item_snapshots, ensure_schema
from utils.test_db import assert_test_database


CODES = ("SALA", "SALB")
_app = Flask(__name__)
_app.secret_key = "test-sales"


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
                "pos_sale_items",
                "pos_sales",
                "pos_sessions",
                "payments",
                "sale_items",
                "sales",
                "stock_movements",
                "products",
                "product_categories",
                "product_units",
                "product_types",
                "customers",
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


def _payload(sku, **overrides):
    data = {
        "vendor_id": None,
        "name": "SALE %s" % sku,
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
        "tax_rate": 18,
        "hsn_code": "1234",
        "unit": "pcs",
        "product_type": "finished_goods",
        "category": "Grocery",
        "description": "Original desc",
        "status": "active",
    }
    data.update(overrides)
    return data


def _ctx(tenant_id, role="admin"):
    ctx = _app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = role
    session["user_id"] = 1
    g.tenant_id = tenant_id
    g.shop_type = "general"
    return ctx


@pytest.fixture
def shops():
    ensure_schema()
    _cleanup()
    a = tenant_model.create_tenant("Sales A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Sales B", shop_code=CODES[1])
    for tenant in (a, b):
        ctx = _ctx(tenant["id"])
        try:
            product_model.ensure_unit("pcs")
            product_model.resolve_product_type("finished_goods")
            product_model.ensure_category("Grocery")
        finally:
            ctx.pop()
    yield a, b
    _cleanup()


def _customer(stamp, name="Buyer", status="Active"):
    return customer_model.add_customer(
        customer_model.generate_customer_code(),
        name,
        None,
        "9" + str(stamp).zfill(9)[-9:],
        None,
        None,
        None,
        None,
        None,
        status,
    )


def _stock(product_id):
    row = product_model.get_product(product_id)
    return Decimal(str(row["stock_qty"]))


def _moves(sale_id):
    conn = _conn()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT movement_type, quantity, reference_type, product_id
        FROM stock_movements
        WHERE reference_id=%s AND reference_type='sale'
        ORDER BY id
        """,
        (sale_id,),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def _count_sales(tenant_id):
    conn = _conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) AS c FROM sales WHERE tenant_id=%s", (tenant_id,))
    count = cur.fetchone()["c"]
    cur.close()
    conn.close()
    return count


def _sale_kwargs(customer_id, product_id, **overrides):
    data = {
        "customer_id": customer_id,
        "sale_date": "2026-04-01",
        "remarks": "note",
        "discount": 0,
        "items": [{"product_id": product_id, "qty": 1, "price": 20}],
        "created_by": 1,
    }
    data.update(overrides)
    return data


def test_snapshot_migration_is_idempotent(shops):
    conn = _conn()
    cur = conn.cursor()
    try:
        first = ensure_sale_item_snapshots(cur)
        second = ensure_sale_item_snapshots(cur)
        assert first["status"] in ("ok", "no_table")
        assert second["status"] == first["status"]
        conn.commit()
    finally:
        cur.close()
        conn.close()


def test_active_product_and_customer_create_sale(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("1" + stamp)
        pid = product_model.add_product(_payload("A%s" % stamp, stock_qty=10, tax_rate=18))
        sale_id = sales_model.create_sale(**_sale_kwargs(cid, pid, items=[
            {"product_id": pid, "qty": 2, "price": 100}
        ]))
        sale, items = sales_model.get_sale_by_id(sale_id)
        assert sale["customer_id"] == cid
        assert float(items[0]["line_total"]) == 200.0
        assert float(sale["gst_amount"]) == 36.0
        assert _stock(pid) == Decimal("8")
        moves = _moves(sale_id)
        assert len(moves) == 1
        assert moves[0]["movement_type"] == "sale"
        assert Decimal(str(moves[0]["quantity"])) == Decimal("-2")
    finally:
        ctx.pop()


def test_inactive_missing_and_cross_tenant_products(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx_a = _ctx(tenant_a["id"])
    try:
        cid = _customer("2" + stamp)
        active_id = product_model.add_product(_payload("P%s" % stamp, stock_qty=5))
        inactive_id = product_model.add_product(_payload("I%s" % stamp, stock_qty=5))
        conn = _conn()
        cur = conn.cursor()
        cur.execute("UPDATE products SET status='inactive' WHERE id=%s", (inactive_id,))
        conn.commit()
        cur.close()
        conn.close()
        before = _count_sales(tenant_a["id"])
        with pytest.raises(ValueError, match="Inactive"):
            sales_model.create_sale(**_sale_kwargs(cid, inactive_id))
        with pytest.raises(ValueError, match="Product"):
            sales_model.create_sale(**_sale_kwargs(cid, 999999001))
        assert _count_sales(tenant_a["id"]) == before
        assert _stock(inactive_id) == Decimal("5")
        assert _stock(active_id) == Decimal("5")
    finally:
        ctx_a.pop()

    ctx_b = _ctx(tenant_b["id"])
    try:
        foreign_id = product_model.add_product(_payload("B%s" % stamp, stock_qty=8))
    finally:
        ctx_b.pop()

    ctx_a = _ctx(tenant_a["id"])
    try:
        cid = _customer("3" + stamp)
        with pytest.raises(ValueError, match="Product"):
            sales_model.create_sale(**_sale_kwargs(cid, foreign_id))
    finally:
        ctx_a.pop()
    ctx_b = _ctx(tenant_b["id"])
    try:
        assert _stock(foreign_id) == Decimal("8")
    finally:
        ctx_b.pop()


def test_inactive_and_cross_tenant_customers(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx_a = _ctx(tenant_a["id"])
    try:
        inactive_id = _customer("4" + stamp, status="Inactive")
        pid = product_model.add_product(_payload("C%s" % stamp, stock_qty=4))
        with pytest.raises(ValueError, match="Inactive customer"):
            sales_model.create_sale(**_sale_kwargs(inactive_id, pid))
    finally:
        ctx_a.pop()

    ctx_b = _ctx(tenant_b["id"])
    try:
        foreign_customer = _customer("5" + stamp, name="Foreign")
    finally:
        ctx_b.pop()

    ctx_a = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("D%s" % stamp, stock_qty=4))
        with pytest.raises(ValueError, match="Customer"):
            sales_model.create_sale(**_sale_kwargs(foreign_customer, pid))
    finally:
        ctx_a.pop()


def test_invalid_dates_and_malformed_ids(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("6" + stamp)
        pid = product_model.add_product(_payload("E%s" % stamp, stock_qty=4))
        with pytest.raises(ValueError, match="calendar date"):
            sales_model.create_sale(**_sale_kwargs(cid, pid, sale_date="2026-02-31"))
        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            sales_model.create_sale(**_sale_kwargs(cid, pid, sale_date="01-04-2026"))
        with pytest.raises(ValueError, match="Customer"):
            sales_model.create_sale(**_sale_kwargs("abc", pid))
        with pytest.raises(ValueError, match="Customer"):
            sales_model.create_sale(**_sale_kwargs(0, pid))
        with pytest.raises(ValueError, match="Product"):
            sales_model.create_sale(**_sale_kwargs(cid, pid, items=[
                {"product_id": "nope", "qty": 1, "price": 10}
            ]))
    finally:
        ctx.pop()


def test_duplicate_product_ids_canonicalized(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("7" + stamp)
        pid = product_model.add_product(_payload("F%s" % stamp, stock_qty=6))
        with pytest.raises(ValueError, match="more than once"):
            sales_model.create_sale(
                cid,
                "2026-04-01",
                "",
                0,
                [
                    {"product_id": str(pid), "qty": 1, "price": 10},
                    {"product_id": "0%s" % pid, "qty": 1, "price": 10},
                ],
            )
        with pytest.raises(ValueError, match="more than once"):
            sales_model.create_sale(
                cid,
                "2026-04-01",
                "",
                0,
                [
                    {"product_id": pid, "qty": 1, "price": 10},
                    {"product_id": "%s.0" % pid, "qty": 1, "price": 10},
                ],
            )
        assert _stock(pid) == Decimal("6")
    finally:
        ctx.pop()


def test_parse_sale_qty_rejects_over_max_and_extreme_exponents():
    from utils.product_validate import QTY_MAX

    parse = sales_model._parse_sale_qty
    assert parse("1") == Decimal("1.000")
    assert parse("1.2") == Decimal("1.200")
    assert parse("1.25") == Decimal("1.250")
    assert parse("1.234") == Decimal("1.234")
    over_max = QTY_MAX + Decimal("0.001")
    with pytest.raises(ValueError, match="cannot exceed"):
        parse(str(over_max))
    with pytest.raises(ValueError, match="cannot exceed"):
        parse("1000000000")
    with pytest.raises(ValueError, match="cannot exceed"):
        parse("1e50")
    with pytest.raises(ValueError):
        parse("1e999999")
    with pytest.raises(ValueError):
        parse("1e-999999")
    with pytest.raises(ValueError, match="3 decimal places"):
        parse("1.2345")


def test_quantity_decimal_places_accepted_and_rejected(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("81" + stamp)
        pid = product_model.add_product(_payload("Q%s" % stamp, stock_qty=20, tax_rate=18))
        for qty in ("1.2", "1.25", "1.234"):
            sale_id = sales_model.create_sale(
                **_sale_kwargs(cid, pid, items=[{"product_id": pid, "qty": qty, "price": "10"}])
            )
            _sale, items = sales_model.get_sale_by_id(sale_id)
            assert Decimal(str(items[0]["qty"])) == Decimal(qty).quantize(Decimal("0.001"))
        with pytest.raises(ValueError, match="3 decimal places"):
            sales_model.create_sale(
                **_sale_kwargs(
                    cid,
                    pid,
                    items=[{"product_id": pid, "qty": "1.2345", "price": "10"}],
                )
            )
        assert _count_sales(tenant_a["id"]) == 3
        assert _stock(pid) == Decimal("20") - Decimal("1.2") - Decimal("1.25") - Decimal("1.234")
    finally:
        ctx.pop()


def test_zero_price_line_allowed_negative_rejected(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("82" + stamp)
        pid = product_model.add_product(_payload("Z%s" % stamp, stock_qty=5, tax_rate=18))
        with pytest.raises(ValueError, match="negative"):
            sales_model.create_sale(
                **_sale_kwargs(cid, pid, items=[{"product_id": pid, "qty": 1, "price": "-0.01"}])
            )
        sale_id = sales_model.create_sale(
            **_sale_kwargs(
                cid,
                pid,
                discount=10,
                items=[{"product_id": pid, "qty": 2, "price": "0"}],
            )
        )
        sale, items = sales_model.get_sale_by_id(sale_id)
        assert float(items[0]["price"]) == 0.0
        assert float(items[0]["line_total"]) == 0.0
        assert float(sale["gst_amount"]) == 0.0
        assert float(sale["discount_amount"]) == 0.0
        assert float(sale["total_amount"]) == 0.0
        assert _stock(pid) == Decimal("3")
        assert Decimal(str(_moves(sale_id)[0]["quantity"])) == Decimal("-2")
    finally:
        ctx.pop()


def test_sale_create_template_does_not_use_dict_items_method():
    from jinja2 import Environment

    form = {
        "items": [{"product_id": "9", "qty": "1.2", "price": "0.00"}],
        "customer_id": "1",
    }
    env = Environment()
    with pytest.raises(TypeError, match="not iterable"):
        env.from_string("{% for item in form.items %}{{ item.qty }}{% endfor %}").render(
            form=form
        )
    assert (
        env.from_string("{% for item in form['items'] %}{{ item.qty }}{% endfor %}").render(
            form=form
        )
        == "1.2"
    )
    source = Path("templates/sales/sale_create.html").read_text(encoding="utf-8")
    assert "form['items']" in source
    assert "for item in form.items %}" not in source


def test_add_sale_js_allows_zero_price_and_rejects_excess_qty_decimals():
    js = Path("static/js/sales.js").read_text(encoding="utf-8")
    html = Path("templates/sales/sale_create.html").read_text(encoding="utf-8")
    assert "price < 0" in js
    assert "price <= 0" not in js
    assert "saleQtyHasExcessDecimals" in js
    assert 'min="0"' in html
    assert 'step="0.001"' in html


def test_fractional_quantity_precision(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("8" + stamp)
        pid = product_model.add_product(_payload("G%s" % stamp, stock_qty=10))
        sale_id = sales_model.create_sale(
            **_sale_kwargs(
                cid,
                pid,
                items=[{"product_id": pid, "qty": "1.250", "price": "20"}],
            )
        )
        _sale, items = sales_model.get_sale_by_id(sale_id)
        assert Decimal(str(items[0]["qty"])) == Decimal("1.250")
        assert _stock(pid) == Decimal("8.750")
        assert Decimal(str(_moves(sale_id)[0]["quantity"])) == Decimal("-1.250")
    finally:
        ctx.pop()


def test_nan_infinity_negative_and_excessive_values(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("9" + stamp)
        pid = product_model.add_product(_payload("H%s" % stamp, stock_qty=10))
        for qty in ("NaN", "Infinity", "-1", "10000000000"):
            with pytest.raises(ValueError):
                sales_model.create_sale(
                    **_sale_kwargs(cid, pid, items=[{"product_id": pid, "qty": qty, "price": 10}])
                )
        for price in ("NaN", "Infinity", "-0.01", "10000000000"):
            with pytest.raises(ValueError):
                sales_model.create_sale(
                    **_sale_kwargs(cid, pid, items=[{"product_id": pid, "qty": 1, "price": price}])
                )
        with pytest.raises(ValueError, match="Discount"):
            sales_model.create_sale(**_sale_kwargs(cid, pid, discount="101"))
        with pytest.raises(ValueError):
            sales_model.create_sale(**_sale_kwargs(cid, pid, discount="NaN"))
        assert _stock(pid) == Decimal("10")
        assert _count_sales(tenant_a["id"]) == 0
    finally:
        ctx.pop()


def test_staff_may_override_price_and_apply_discount(shops):
    """Current policy: any role that can create a sale may post price and 0–100% discount."""
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"], role="staff")
    try:
        cid = _customer("0" + stamp)
        pid = product_model.add_product(
            _payload("J%s" % stamp, stock_qty=5, selling_price=50)
        )
        sale_id = sales_model.create_sale(
            cid,
            "2026-04-02",
            "staff override",
            "12.5",
            [{"product_id": pid, "qty": 1, "price": "40"}],
            created_by=1,
        )
        sale, items = sales_model.get_sale_by_id(sale_id)
        assert float(items[0]["price"]) == 40.0
        assert float(sale["discount"]) == 12.5
        assert float(sale["discount_amount"]) == 5.0
        assert float(sale["gst_amount"]) == 7.2
        assert float(sale["total_amount"]) == 42.2
    finally:
        ctx.pop()


def test_invoice_line_snapshots_survive_master_changes(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("11" + stamp)
        pid = product_model.add_product(
            _payload(
                "K%s" % stamp,
                stock_qty=5,
                tax_rate=18,
                hsn_code="1234",
                unit="pcs",
                name="Snap Name",
            )
        )
        sale_id = sales_model.create_sale(
            **_sale_kwargs(cid, pid, items=[{"product_id": pid, "qty": 1, "price": 100}])
        )
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE products
            SET name='Changed', description='New desc', hsn_code='9999', unit='kg', tax_rate=5
            WHERE id=%s
            """,
            (pid,),
        )
        conn.commit()
        cur.close()
        conn.close()
        _sale, items = sales_model.get_sale_by_id(sale_id)
        assert items[0]["product_name"] == "Snap Name"
        assert items[0]["hsn_code"] == "1234"
        assert items[0]["unit"] == "pcs"
        assert float(items[0]["tax_rate"]) == 18.0
        assert items[0]["product_description"] == "Original desc"
    finally:
        ctx.pop()


def test_legacy_invoice_falls_back_to_live_master(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("12" + stamp)
        pid = product_model.add_product(_payload("L%s" % stamp, stock_qty=5, tax_rate=18, hsn_code="1111"))
        sale_id = sales_model.create_sale(
            **_sale_kwargs(cid, pid, items=[{"product_id": pid, "qty": 1, "price": 50}])
        )
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE sale_items
            SET product_name=NULL, product_description=NULL, hsn_code=NULL, unit=NULL, tax_rate=NULL
            WHERE sale_id=%s
            """,
            (sale_id,),
        )
        cur.execute(
            "UPDATE products SET name='Live Name', hsn_code='2222', unit='box', tax_rate=12 WHERE id=%s",
            (pid,),
        )
        conn.commit()
        cur.close()
        conn.close()
        _sale, items = sales_model.get_sale_by_id(sale_id)
        assert items[0]["product_name"] == "Live Name"
        assert items[0]["hsn_code"] == "2222"
        assert float(items[0]["tax_rate"]) == 12.0
    finally:
        ctx.pop()


def test_insufficient_stock_rolls_back_entire_sale(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("13" + stamp)
        first = product_model.add_product(_payload("M%s" % stamp, stock_qty=5))
        second = product_model.add_product(_payload("N%s" % stamp, stock_qty=1))
        before_moves = _count_moves(tenant_a["id"])
        with pytest.raises(ValueError, match="stock"):
            sales_model.create_sale(
                cid,
                "2026-04-01",
                "",
                0,
                [
                    {"product_id": first, "qty": 2, "price": 10},
                    {"product_id": second, "qty": 5, "price": 10},
                ],
            )
        assert _stock(first) == Decimal("5")
        assert _stock(second) == Decimal("1")
        assert _count_sales(tenant_a["id"]) == 0
        assert _count_moves(tenant_a["id"]) == before_moves
    finally:
        ctx.pop()


def _count_moves(tenant_id):
    conn = _conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) AS c FROM stock_movements WHERE tenant_id=%s", (tenant_id,))
    count = cur.fetchone()["c"]
    cur.close()
    conn.close()
    return count


def test_quick_add_customer_validation_csrf_and_tenant_isolation(shops, monkeypatch):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    html = Path("static/js/sales.js").read_text(encoding="utf-8")
    assert "X-CSRF-Token" in html
    assert "csrf_token" in html
    assert 'dataset.busy' in html

    ctx = _app.test_request_context(
        "/sales/quick-customer",
        method="POST",
        json={"name": "", "phone": "9876543210"},
    )
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    g.tenant_id = tenant_a["id"]
    try:
        response, status = sc.quick_customer()
        assert status == 400
        assert response.get_json()["ok"] is False
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"])
    try:
        request_ctx = _app.test_request_context(
            "/sales/quick-customer",
            method="POST",
            json={"name": "Quick %s" % stamp, "phone": "8%s" % stamp.zfill(9)[-9:]},
        )
        request_ctx.push()
        session["tenant_id"] = tenant_a["id"]
        g.tenant_id = tenant_a["id"]
        try:
            result = sc.quick_customer()
            payload = result.get_json()
            assert payload["ok"] is True
            customer_id = payload["id"]
            row = customer_model.get_customer_by_id(customer_id)
            assert row["tenant_id"] == tenant_a["id"]
            assert row["status"] == "Active"
        finally:
            request_ctx.pop()
    finally:
        ctx.pop()

    ctx_b = _ctx(tenant_b["id"])
    try:
        matches = customer_model.search_customers_for_sale("Quick %s" % stamp)
        assert not matches
    finally:
        ctx_b.pop()

    from utils.auth import validate_csrf

    csrf_app = Flask(__name__)
    csrf_app.secret_key = "sale-csrf"

    @csrf_app.before_request
    def _csrf():
        validate_csrf()

    @csrf_app.post("/sales/quick-customer")
    def _quick():
        return "ok"

    client = csrf_app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "tok"
    missing = client.post("/sales/quick-customer", json={"name": "A", "phone": "9876543210"})
    assert missing.status_code == 400
    ok = client.post(
        "/sales/quick-customer",
        headers={"X-CSRF-Token": "tok"},
        json={"name": "A", "phone": "9876543210"},
    )
    assert ok.status_code == 200


def test_form_values_preserved_after_failed_submit(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    captured = {}
    monkeypatch.setattr(
        sc,
        "render_template",
        lambda template, **kwargs: captured.update({"template": template, **kwargs}) or "ok",
    )
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("14" + stamp, name="Keep Me")
        pid = product_model.add_product(_payload("O%s" % stamp, stock_qty=3))
        request_ctx = _app.test_request_context(
            "/sales/add",
            method="POST",
            data={
                "customer_id": str(cid),
                "customer_search": "Keep Me",
                "sale_date": "2026-02-31",
                "discount": "7.5",
                "remarks": "keep remarks",
                "product_id[]": [str(pid)],
                "qty[]": ["1.5"],
                "price[]": ["33.25"],
            },
        )
        request_ctx.push()
        session["tenant_id"] = tenant_a["id"]
        session["role"] = "admin"
        g.tenant_id = tenant_a["id"]
        try:
            sc.add_sale()
        finally:
            request_ctx.pop()
        form = captured["form"]
        assert form["customer_id"] == str(cid)
        assert form["customer_search"] == "Keep Me"
        assert form["sale_date"] == "2026-02-31"
        assert form["discount"] == "7.5"
        assert form["remarks"] == "keep remarks"
        assert form["items"][0]["product_id"] == str(pid)
        assert form["items"][0]["qty"] == "1.5"
        assert form["items"][0]["price"] == "33.25"
        assert captured["template"] == "sales/sale_create.html"
    finally:
        ctx.pop()


def test_sales_list_includes_pos_bills_and_isolates_tenants(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx_a = _ctx(tenant_a["id"])
    try:
        cid = _customer("91" + stamp)
        pid = product_model.add_product(_payload("POSL%s" % stamp, stock_qty=10, selling_price=20, tax_rate=5))
        invoice_id = sales_model.create_sale(
            **_sale_kwargs(cid, pid, items=[{"product_id": pid, "qty": 1, "price": 20}])
        )
        pos_model.start_session(session.get("user_id"))
        pos = pos_model.complete_sale(
            session.get("user_id"),
            None,
            [{"item_type": "product", "product_id": pid, "qty": 1}],
            0,
            "cash",
            [],
            request_id="sales-pos-%s" % stamp,
        )
        rows = sales_model.get_all_sales("", 20, 0)
        sources = {row["source"]: row for row in rows}
        assert sources["invoice"]["id"] == invoice_id
        assert sources["pos"]["id"] == pos["id"]
        assert sources["pos"]["invoice_no"] == pos["bill_no"]
        assert sources["pos"]["customer_name"] == "Walk-in"
        found = sales_model.get_all_sales(pos["bill_no"], 20, 0)
        assert len(found) == 1
        assert found[0]["source"] == "pos"
        sale, items = pos_model.get_pos_sale_by_id(pos["id"])
        assert sale["source"] == "pos"
        assert items[0]["product_name"]
        assert _stock(pid) == Decimal("8")
        pos_model.cancel_pos_sale(pos["id"])
        assert _stock(pid) == Decimal("9")
        cancelled = sales_model.get_all_sales(pos["bill_no"], 20, 0)[0]
        assert cancelled["sale_status"] == "Cancelled"
        with pytest.raises(ValueError, match="already cancelled"):
            pos_model.cancel_pos_sale(pos["id"])
    finally:
        ctx_a.pop()

    ctx_b = _ctx(tenant_b["id"])
    try:
        assert sales_model.get_all_sales(pos["bill_no"], 20, 0) == []
        missing, _items = pos_model.get_pos_sale_by_id(pos["id"])
        assert missing is None
    finally:
        ctx_b.pop()


def test_same_sale_request_creates_one_invoice(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("92" + stamp)
        pid = product_model.add_product(_payload("IDEM%s" % stamp, stock_qty=4, selling_price=20, tax_rate=0))
        kwargs = _sale_kwargs(cid, pid, request_id="sale-request-%s" % stamp)
        first = sales_model.create_sale(**kwargs)
        second = sales_model.create_sale(**kwargs)
        assert first == second
        assert _stock(pid) == Decimal("3")
    finally:
        ctx.pop()


def test_payment_replay_and_reversal_use_decimal(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        cid = _customer("93" + stamp)
        pid = product_model.add_product(_payload("PAY%s" % stamp, stock_qty=4, selling_price=20, tax_rate=0))
        sale_id = sales_model.create_sale(**_sale_kwargs(cid, pid))
        request_id = "pay-request-%s" % stamp
        first = payment_model.add_payment(sale_id, "2026-04-02", "10.10", "Cash", "", "", request_id=request_id)
        second = payment_model.add_payment(sale_id, "2026-04-02", "10.10", "Cash", "", "", request_id=request_id)
        assert first == second
        payment_model.reverse_customer_payment(first)
        with pytest.raises(ValueError, match="already reversed"):
            payment_model.reverse_customer_payment(first)
        conn = _conn()
        cur = conn.cursor()
        cur.execute("SELECT paid_amount, payment_status FROM sales WHERE id=%s AND tenant_id=%s", (sale_id, tenant_a["id"]))
        row = cur.fetchone()
        cur.execute("SELECT amount FROM payments WHERE tenant_id=%s AND sale_id=%s ORDER BY id", (tenant_a["id"], sale_id))
        amounts = [Decimal(str(item["amount"])) for item in cur.fetchall()]
        cur.close()
        conn.close()
        assert Decimal(str(row["paid_amount"])) == Decimal("0.00")
        assert row["payment_status"] == "Pending"
        assert amounts == [Decimal("10.10"), Decimal("-10.10")]
    finally:
        ctx.pop()

