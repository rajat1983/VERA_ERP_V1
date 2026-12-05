import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest
from flask import Flask, g, session
from werkzeug.exceptions import NotFound

from controllers import purchase_controller as pc
from db import get_db_connection
from models import product_model, purchase_model, tenant_model, vendor_model
from models.purchase_cancel import cancel_purchase
from utils.ownership import bump_stock, record_movement
from utils.product_validate import parse_page
from utils.schema import (
    backfill_exclusive_purchase_line_totals,
    ensure_purchase_invoice_uniques,
    ensure_schema,
)
from utils.test_db import assert_test_database


CODES = ("PURA", "PURB")
_app = Flask(__name__)
_app.secret_key = "test-purchases"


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
        "name": "PUR %s" % sku,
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
        "hsn_code": None,
        "unit": "pcs",
        "product_type": "finished_goods",
        "category": "Grocery",
        "description": None,
        "status": "active",
    }
    data.update(overrides)
    return data


def _ctx(tenant_id, shop_type="general"):
    ctx = _app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = "admin"
    g.tenant_id = tenant_id
    g.shop_type = shop_type
    return ctx


@pytest.fixture
def shops():
    ensure_schema()
    _cleanup()
    a = tenant_model.create_tenant("Purchase A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Purchase B", shop_code=CODES[1])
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


def _vendor(stamp, name="Vendor"):
    return vendor_model.add_vendor(
        "V%s" % stamp,
        name,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        "active",
    )


def _stock(product_id):
    row = product_model.get_product(product_id)
    return Decimal(str(row["stock_qty"]))


def _moves(purchase_id):
    conn = _conn()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT movement_type, quantity, reference_type
        FROM stock_movements
        WHERE reference_id=%s AND reference_type IN ('purchase', 'purchase_cancel')
        ORDER BY id
        """,
        (purchase_id,),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def test_create_and_edit_gst_inclusive_line_totals(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("A" + stamp)
        pid = product_model.add_product(_payload("A%s" % stamp, stock_qty=10, tax_rate=18))
        purchase_id = purchase_model.create_purchase(
            None,
            vid,
            "INV-A-%s" % stamp,
            "2026-01-15",
            [{"product_id": pid, "qty": 2, "price": 100, "tax_rate": 18}],
            discount=10,
        )
        purchase, items = purchase_model.get_purchase_by_id(purchase_id)
        assert float(items[0]["line_total"]) == 236.0
        assert float(purchase["subtotal"]) == 200.0
        assert float(purchase["gst_amount"]) == 36.0
        assert float(purchase["discount_amount"]) == 20.0
        assert float(purchase["total_amount"]) == 216.0
        assert _stock(pid) == Decimal("12")
        purchase_model.update_purchase(
            purchase_id,
            vid,
            "INV-A-%s" % stamp,
            "2026-01-16",
            [{"product_id": pid, "qty": 1, "price": 100, "tax_rate": 18}],
            discount=0,
        )
        purchase, items = purchase_model.get_purchase_by_id(purchase_id)
        assert float(items[0]["line_total"]) == 118.0
        assert float(purchase["subtotal"]) == 100.0
        assert float(purchase["gst_amount"]) == 18.0
        assert float(purchase["total_amount"]) == 118.0
        assert _stock(pid) == Decimal("11")
        moves = _moves(purchase_id)
        types = [(row["movement_type"], float(row["quantity"])) for row in moves]
        assert ("purchase", 2.0) in types
        assert ("purchase_edit", -2.0) in types
        assert ("purchase_edit", 1.0) in types
    finally:
        ctx.pop()


def test_cancel_is_idempotent_and_tenant_scoped(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("C" + stamp)
        pid = product_model.add_product(_payload("C%s" % stamp, stock_qty=5, tax_rate=0))
        purchase_id = purchase_model.create_purchase(
            None, vid, "INV-C-%s" % stamp, "2026-02-01",
            [{"product_id": pid, "qty": 3, "price": 10, "tax_rate": 0}],
        )
        assert _stock(pid) == Decimal("8")
        cancel_purchase(purchase_id)
        assert _stock(pid) == Decimal("5")
        with pytest.raises(ValueError, match="already cancelled"):
            cancel_purchase(purchase_id)
        assert _stock(pid) == Decimal("5")
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        with pytest.raises(ValueError, match="not found"):
            cancel_purchase(purchase_id)
    finally:
        ctx.pop()


def test_fractional_qty_and_invalid_numbers(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("F" + stamp)
        pid = product_model.add_product(_payload("F%s" % stamp, stock_qty=10, tax_rate=0))
        purchase_id = purchase_model.create_purchase(
            None, vid, "INV-F-%s" % stamp, "2026-03-01",
            [{"product_id": pid, "qty": "1.250", "price": "10.00", "tax_rate": 0}],
        )
        assert _stock(pid) == Decimal("11.250")
        _, items = purchase_model.get_purchase_by_id(purchase_id)
        assert float(items[0]["quantity"]) == 1.25
        with pytest.raises(ValueError):
            purchase_model.create_purchase(
                None, vid, "INV-F2-%s" % stamp, "2026-03-01",
                [{"product_id": pid, "qty": "nan", "price": 10, "tax_rate": 0}],
            )
        with pytest.raises(ValueError):
            purchase_model.create_purchase(
                None, vid, "INV-F3-%s" % stamp, "2026-03-01",
                [{"product_id": pid, "qty": 1, "price": "inf", "tax_rate": 0}],
            )
        with pytest.raises(ValueError):
            purchase_model.create_purchase(
                None, vid, "INV-F4-%s" % stamp, "2026-03-01",
                [{"product_id": pid, "qty": -1, "price": 10, "tax_rate": 0}],
            )
        with pytest.raises(ValueError, match="Discount"):
            purchase_model.create_purchase(
                None, vid, "INV-F5-%s" % stamp, "2026-03-01",
                [{"product_id": pid, "qty": 1, "price": 10, "tax_rate": 0}],
                discount=101,
            )
        with pytest.raises(ValueError):
            purchase_model.create_purchase(
                None, vid, "INV-F6-%s" % stamp, "2026-03-01",
                [{"product_id": pid, "qty": 1, "price": 10, "tax_rate": -5}],
            )
        with pytest.raises(ValueError, match="date"):
            purchase_model.create_purchase(
                None, vid, "INV-F7-%s" % stamp, "not-a-date",
                [{"product_id": pid, "qty": 1, "price": 10, "tax_rate": 0}],
            )
        assert _stock(pid) == Decimal("11.250")
    finally:
        ctx.pop()


def test_tenant_isolation_and_inactive_vendor_edit(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid_a = _vendor("IA" + stamp, "Shop A")
        pid_a = product_model.add_product(_payload("IA%s" % stamp, stock_qty=4, tax_rate=0))
        purchase_id = purchase_model.create_purchase(
            None, vid_a, "INV-IA-%s" % stamp, "2026-04-01",
            [{"product_id": pid_a, "qty": 1, "price": 9, "tax_rate": 0}],
        )
        conn = _conn()
        cur = conn.cursor()
        cur.execute("UPDATE vendors SET status='inactive' WHERE id=%s", (vid_a,))
        conn.commit()
        cur.close()
        conn.close()
        purchase_model.update_purchase(
            purchase_id, vid_a, "INV-IA-%s" % stamp, "2026-04-02",
            [{"product_id": pid_a, "qty": 2, "price": 9, "tax_rate": 0}],
        )
        purchase, _items = purchase_model.get_purchase_by_id(purchase_id)
        assert float(purchase["subtotal"]) == 18
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        vid_b = _vendor("IB" + stamp, "Shop B")
        pid_b = product_model.add_product(_payload("IB%s" % stamp, stock_qty=4, tax_rate=0))
        with pytest.raises(ValueError):
            purchase_model.create_purchase(
                None, vid_a, "INV-XB-%s" % stamp, "2026-04-01",
                [{"product_id": pid_b, "qty": 1, "price": 9, "tax_rate": 0}],
            )
        with pytest.raises(ValueError):
            purchase_model.create_purchase(
                None, vid_b, "INV-XB2-%s" % stamp, "2026-04-01",
                [{"product_id": pid_a, "qty": 1, "price": 9, "tax_rate": 0}],
            )
        other = purchase_model.get_purchase_by_id(purchase_id)
        assert other[0] is None
        with pytest.raises(ValueError, match="not found"):
            purchase_model.update_purchase(
                purchase_id, vid_b, "INV-HACK", "2026-04-01",
                [{"product_id": pid_b, "qty": 1, "price": 1, "tax_rate": 0}],
            )
        conn = _conn()
        cur = conn.cursor()
        cur.execute("UPDATE vendors SET status='inactive' WHERE id=%s", (vid_b,))
        conn.commit()
        cur.close()
        conn.close()
        with pytest.raises(ValueError, match="Inactive"):
            purchase_model.create_purchase(
                None, vid_b, "INV-NEW-%s" % stamp, "2026-04-01",
                [{"product_id": pid_b, "qty": 1, "price": 9, "tax_rate": 0}],
            )
    finally:
        ctx.pop()


def test_duplicate_numbers_invoices_and_rollback(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("D" + stamp)
        pid = product_model.add_product(_payload("D%s" % stamp, stock_qty=10, tax_rate=0))
        first = purchase_model.create_purchase(
            "PURD%s" % stamp, vid, "INV-DUP-%s" % stamp, "2026-05-01",
            [{"product_id": pid, "qty": 1, "price": 5, "tax_rate": 0}],
        )
        second = purchase_model.create_purchase(
            "PURD%s" % stamp, vid, "INV-DUP2-%s" % stamp, "2026-05-01",
            [{"product_id": pid, "qty": 1, "price": 5, "tax_rate": 0}],
        )
        no1 = purchase_model.get_purchase_by_id(first)[0]["purchase_no"]
        no2 = purchase_model.get_purchase_by_id(second)[0]["purchase_no"]
        assert no1 != no2
        with pytest.raises(ValueError, match="Invoice"):
            purchase_model.create_purchase(
                None, vid, "INV-DUP-%s" % stamp, "2026-05-01",
                [{"product_id": pid, "qty": 1, "price": 5, "tax_rate": 0}],
            )
        stock_before = _stock(pid)
        count_before = purchase_model.get_purchase_count()

        def _boom(*_args, **_kwargs):
            raise ValueError("movement write failed")

        original_move = purchase_model.record_movement
        purchase_model.record_movement = _boom
        try:
            with pytest.raises(ValueError, match="movement write failed"):
                purchase_model.update_purchase(
                    first,
                    vid,
                    "INV-DUP-%s" % stamp,
                    "2026-05-01",
                    [{"product_id": pid, "qty": 2, "price": 5, "tax_rate": 0}],
                )
        finally:
            purchase_model.record_movement = original_move
        assert _stock(pid) == stock_before
        assert purchase_model.get_purchase_count() == count_before
        _, items = purchase_model.get_purchase_by_id(first)
        assert float(items[0]["quantity"]) == 1
        conn = _conn()
        cur = conn.cursor()
        report = ensure_purchase_invoice_uniques(cur)
        conn.commit()
        cur.close()
        conn.close()
        assert report["status"] in ("present", "blocked_by_duplicates")
        conn = _conn()
        cur = conn.cursor()
        second_report = ensure_purchase_invoice_uniques(cur)
        conn.commit()
        cur.close()
        conn.close()
        assert second_report["status"] == report["status"]
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        vid_b = _vendor("DB" + stamp)
        pid_b = product_model.add_product(_payload("DB%s" % stamp, stock_qty=3, tax_rate=0))
        purchase_model.create_purchase(
            no1, vid_b, "INV-DUP-%s" % stamp, "2026-05-01",
            [{"product_id": pid_b, "qty": 1, "price": 5, "tax_rate": 0}],
        )
    finally:
        ctx.pop()


def test_medicine_batch_and_form_preservation(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"], shop_type="medicine")
    try:
        vid = _vendor("M" + stamp)
        pid = product_model.add_product(_payload("M%s" % stamp, stock_qty=6, tax_rate=5))
        with pytest.raises(ValueError, match="Batch"):
            purchase_model.create_purchase(
                None, vid, "INV-M-%s" % stamp, "2026-06-01",
                [{"product_id": pid, "qty": 1, "price": 10, "tax_rate": 5}],
            )
        with pytest.raises(ValueError, match="Expiry"):
            purchase_model.create_purchase(
                None, vid, "INV-M2-%s" % stamp, "2026-06-01",
                [{"product_id": pid, "qty": 1, "price": 10, "tax_rate": 5, "batch_no": "B1", "expiry_date": "2000-01-01"}],
            )
        purchase_model.create_purchase(
            None, vid, "INV-M3-%s" % stamp, "2026-06-01",
            [{
                "product_id": pid,
                "qty": 1,
                "price": 10,
                "tax_rate": 5,
                "batch_no": "B1",
                "expiry_date": "2099-01-01",
            }],
        )
    finally:
        ctx.pop()
    form_ctx = _app.test_request_context(
        "/purchases/add",
        method="POST",
        data={
            "vendor_id": "9",
            "vendor_invoice_no": "KEEP-ME",
            "purchase_date": "2026-06-02",
            "discount": "3.5",
            "product_id[]": "12",
            "qty[]": "1.250",
            "price[]": "9.99",
            "tax_rate[]": "18",
            "mrp[]": "12",
            "selling_price[]": "11",
            "batch_no[]": "LOT",
            "expiry_date[]": "2099-02-02",
        },
    )
    form_ctx.push()
    try:
        items = pc._items_from_form()
        assert items[0]["qty"] == "1.250"
        assert items[0]["price"] == "9.99"
        assert items[0]["batch_no"] == "LOT"
    finally:
        form_ctx.pop()


def test_pagination_invalid_pages():
    assert parse_page("abc") == 1
    assert parse_page("0") == 1
    assert parse_page("-4") == 1
    page = parse_page("99")
    total_pages = 3
    if page > total_pages:
        page = total_pages
    assert page == 3


def test_edit_keeps_submitted_lines_on_failure(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("E" + stamp)
        pid = product_model.add_product(_payload("E%s" % stamp, stock_qty=8, tax_rate=0))
        purchase_id = purchase_model.create_purchase(
            None, vid, "INV-E-%s" % stamp, "2026-07-01",
            [{"product_id": pid, "qty": 1, "price": 8, "tax_rate": 0}],
        )
        with pytest.raises(ValueError):
            purchase_model.update_purchase(
                purchase_id, vid, "INV-E-%s" % stamp, "2026-07-01",
                [{"product_id": pid, "qty": "nan", "price": "77.77", "tax_rate": 0}],
            )
        purchase, items = purchase_model.get_purchase_by_id(purchase_id)
        assert float(items[0]["price"]) == 8
        assert float(purchase["subtotal"]) == 8
        assert _stock(pid) == Decimal("9")
    finally:
        ctx.pop()


def _consume(product_id, qty):
    conn = _conn()
    cur = conn.cursor()
    try:
        bump_stock(cur, product_id, -qty)
        record_movement(cur, product_id, "sale", -qty, product_id, "sale", "test consume")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _ledger(product_id):
    conn = _conn()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT COALESCE(SUM(quantity), 0) AS q
        FROM stock_movements
        WHERE tenant_id=%s AND product_id=%s
        """,
        (g.tenant_id, product_id),
    )
    total = Decimal(str(cur.fetchone()["q"]))
    cur.close()
    conn.close()
    return total


def _purchase_lines(pid, *qtys):
    return [{"product_id": pid, "qty": qty, "price": 10, "tax_rate": 0} for qty in qtys]


def test_edit_uses_net_stock_after_partial_consumption(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("N" + stamp)
        pid = product_model.add_product(_payload("N%s" % stamp, stock_qty=0, tax_rate=0))
        purchase_id = purchase_model.create_purchase(
            None, vid, "INV-N-%s" % stamp, "2026-08-01",
            _purchase_lines(pid, 10),
        )
        assert _stock(pid) == Decimal("10")
        _consume(pid, 8)
        assert _stock(pid) == Decimal("2")

        purchase_model.update_purchase(
            purchase_id, vid, "INV-N-%s" % stamp, "2026-08-01",
            _purchase_lines(pid, 10),
        )
        assert _stock(pid) == Decimal("2")
        assert float(purchase_model.get_purchase_by_id(purchase_id)[1][0]["quantity"]) == 10
        assert _ledger(pid) == _stock(pid)

        purchase_model.update_purchase(
            purchase_id, vid, "INV-N-%s" % stamp, "2026-08-01",
            _purchase_lines(pid, 12),
        )
        assert _stock(pid) == Decimal("4")
        assert _ledger(pid) == _stock(pid)

        purchase_model.update_purchase(
            purchase_id, vid, "INV-N-%s" % stamp, "2026-08-01",
            _purchase_lines(pid, 9),
        )
        assert _stock(pid) == Decimal("1")
        assert _ledger(pid) == _stock(pid)

        before_items = purchase_model.get_purchase_by_id(purchase_id)[1]
        moves_before = _moves(purchase_id)
        with pytest.raises(ValueError, match="stock"):
            purchase_model.update_purchase(
                purchase_id, vid, "INV-N-%s" % stamp, "2026-08-01",
                _purchase_lines(pid, 7),
            )
        assert _stock(pid) == Decimal("1")
        after_items = purchase_model.get_purchase_by_id(purchase_id)[1]
        assert float(after_items[0]["quantity"]) == float(before_items[0]["quantity"]) == 9
        assert len(_moves(purchase_id)) == len(moves_before)
        assert _ledger(pid) == _stock(pid)
    finally:
        ctx.pop()


def test_edit_net_stock_aggregates_duplicate_product_lines(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("L" + stamp)
        pid = product_model.add_product(_payload("L%s" % stamp, stock_qty=0, tax_rate=0))
        purchase_id = purchase_model.create_purchase(
            None, vid, "INV-L-%s" % stamp, "2026-08-02",
            _purchase_lines(pid, 4, 6),
        )
        assert _stock(pid) == Decimal("10")
        _consume(pid, 8)
        purchase_model.update_purchase(
            purchase_id, vid, "INV-L-%s" % stamp, "2026-08-02",
            _purchase_lines(pid, 3, 7),
        )
        assert _stock(pid) == Decimal("2")
        _, items = purchase_model.get_purchase_by_id(purchase_id)
        assert sorted(float(row["quantity"]) for row in items) == [3.0, 7.0]
        moves = _moves(purchase_id)
        reversals = [float(row["quantity"]) for row in moves if row["movement_type"] == "purchase_edit" and float(row["quantity"]) < 0]
        replacements = [float(row["quantity"]) for row in moves if row["movement_type"] == "purchase_edit" and float(row["quantity"]) > 0]
        assert sorted(reversals) == [-6.0, -4.0]
        assert sorted(replacements) == [3.0, 7.0]
        assert _ledger(pid) == _stock(pid)
    finally:
        ctx.pop()


def _set_product_status(product_id, status):
    conn = _conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE products SET status=%s WHERE id=%s AND tenant_id=%s",
        (status, product_id, g.tenant_id),
    )
    conn.commit()
    cur.close()
    conn.close()


def _count_rows(table, tenant_id):
    conn = _conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) AS c FROM `%s` WHERE tenant_id=%%s" % table, (tenant_id,))
    total = int(cur.fetchone()["c"])
    cur.close()
    conn.close()
    return total


def test_inactive_product_new_purchase_and_historical_edit(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("IP" + stamp)
        pid = product_model.add_product(_payload("IP%s" % stamp, stock_qty=4, tax_rate=0))
        extra = product_model.add_product(_payload("IX%s" % stamp, stock_qty=2, tax_rate=0))
        _set_product_status(pid, "inactive")
        purchases_before = _count_rows("purchases", tenant_a["id"])
        moves_before = _count_rows("stock_movements", tenant_a["id"])
        stock_before = _stock(pid)
        with pytest.raises(ValueError, match="Inactive"):
            purchase_model.create_purchase(
                None, vid, "INV-IP-%s" % stamp, "2026-09-01",
                [{"product_id": pid, "qty": 1, "price": 8, "tax_rate": 0}],
            )
        assert _count_rows("purchases", tenant_a["id"]) == purchases_before
        assert _count_rows("stock_movements", tenant_a["id"]) == moves_before
        assert _stock(pid) == stock_before

        _set_product_status(pid, "active")
        purchase_id = purchase_model.create_purchase(
            None, vid, "INV-IP-%s" % stamp, "2026-09-01",
            [{"product_id": pid, "qty": 1, "price": 8, "tax_rate": 0}],
        )
        _set_product_status(pid, "inactive")
        _set_product_status(extra, "inactive")
        purchase_model.update_purchase(
            purchase_id, vid, "INV-IP-%s" % stamp, "2026-09-02",
            [{"product_id": pid, "qty": 1, "price": 8, "tax_rate": 0}],
        )
        _, items = purchase_model.get_purchase_by_id(purchase_id)
        assert int(items[0]["product_id"]) == pid
        with pytest.raises(ValueError, match="Inactive"):
            purchase_model.update_purchase(
                purchase_id, vid, "INV-IP-%s" % stamp, "2026-09-02",
                [{"product_id": extra, "qty": 1, "price": 8, "tax_rate": 0}],
            )
        _, items = purchase_model.get_purchase_by_id(purchase_id)
        assert int(items[0]["product_id"]) == pid
        assert float(items[0]["quantity"]) == 1
    finally:
        ctx.pop()


def test_edit_purchase_autocomplete_active_only_retains_existing_inactive(shops):
    from controllers import product_controller as prod_c

    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    token = "Look%s" % stamp
    js = Path("static/js/purchase-lookup.js").read_text(encoding="utf-8")
    assert "include_inactive" not in js
    assert "/product-search?q=" in js

    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("PS" + stamp)
        kept = product_model.add_product(_payload("KA%s" % stamp, name="%s Keep" % token, stock_qty=4, tax_rate=0))
        live = product_model.add_product(_payload("LA%s" % stamp, name="%s Live" % token, stock_qty=4, tax_rate=0))
        other = product_model.add_product(_payload("OA%s" % stamp, name="%s Other" % token, stock_qty=4, tax_rate=0))
        purchase_id = purchase_model.create_purchase(
            None, vid, "INV-PS-%s" % stamp, "2026-12-01",
            [{"product_id": kept, "qty": 1, "price": 8, "tax_rate": 0}],
        )
        _set_product_status(kept, "inactive")
        _set_product_status(other, "inactive")
        purchase, items = purchase_model.get_purchase_by_id(purchase_id)
        assert int(items[0]["product_id"]) == kept
        assert items[0]["product_name"] == "%s Keep" % token
        purchase_model.update_purchase(
            purchase_id, vid, "INV-PS-%s" % stamp, "2026-12-01",
            [{"product_id": kept, "qty": 1, "price": 8, "tax_rate": 0}],
        )
        _, items = purchase_model.get_purchase_by_id(purchase_id)
        assert int(items[0]["product_id"]) == kept
        with pytest.raises(ValueError, match="Inactive"):
            purchase_model.update_purchase(
                purchase_id, vid, "INV-PS-%s" % stamp, "2026-12-01",
                [{"product_id": other, "qty": 1, "price": 8, "tax_rate": 0}],
            )
    finally:
        ctx.pop()

    search_ctx = _app.test_request_context("/product-search?q=%s&include_inactive=1" % token)
    search_ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        payload = prod_c.product_search().get_json()
        found_ids = [int(row["id"]) for row in payload]
        assert live in found_ids
        assert kept not in found_ids
        assert other not in found_ids
        assert all(str(row.get("status") or "active").lower() == "active" for row in payload)
    finally:
        search_ctx.pop()

    add_ctx = _app.test_request_context("/product-search?q=%s" % token)
    add_ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        payload = prod_c.product_search().get_json()
        found_ids = [int(row["id"]) for row in payload]
        assert found_ids == [live]
    finally:
        add_ctx.pop()

    other_ctx = _app.test_request_context("/product-search?q=%s&include_inactive=1" % token)
    other_ctx.push()
    session["tenant_id"] = tenant_b["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_b["id"]
    try:
        payload = prod_c.product_search().get_json()
        found_ids = [int(row["id"]) for row in payload]
        assert live not in found_ids
        assert kept not in found_ids
        assert other not in found_ids
    finally:
        other_ctx.pop()


def test_service_rejected_raw_material_and_finished_goods_ok(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        product_model.resolve_product_type("service")
        product_model.resolve_product_type("raw_material")
        vid = _vendor("PT" + stamp)
        service_id = product_model.add_product(
            _payload("SV%s" % stamp, stock_qty=0, tax_rate=0, product_type="service")
        )
        raw_id = product_model.add_product(
            _payload("RM%s" % stamp, stock_qty=3, tax_rate=0, product_type="raw_material")
        )
        fg_id = product_model.add_product(
            _payload("FG%s" % stamp, stock_qty=3, tax_rate=0, product_type="finished_goods")
        )
        purchases_before = _count_rows("purchases", tenant_a["id"])
        moves_before = _count_rows("stock_movements", tenant_a["id"])
        with pytest.raises(ValueError, match="Service"):
            purchase_model.create_purchase(
                None, vid, "INV-SV-%s" % stamp, "2026-09-03",
                [{"product_id": service_id, "qty": 2, "price": 50, "tax_rate": 0}],
            )
        assert _count_rows("purchases", tenant_a["id"]) == purchases_before
        assert _count_rows("stock_movements", tenant_a["id"]) == moves_before
        assert _stock(service_id) == Decimal("0")

        purchase_model.create_purchase(
            None, vid, "INV-RM-%s" % stamp, "2026-09-03",
            [{"product_id": raw_id, "qty": 2, "price": 12, "tax_rate": 0}],
        )
        purchase_model.create_purchase(
            None, vid, "INV-FG-%s" % stamp, "2026-09-03",
            [{"product_id": fg_id, "qty": 2, "price": 12, "tax_rate": 0}],
        )
        assert _stock(raw_id) == Decimal("5")
        assert _stock(fg_id) == Decimal("5")
    finally:
        ctx.pop()


def test_purchase_view_isolation_permissions_and_historical_gst(shops, monkeypatch):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    html = Path("templates/purchases/view.html").read_text(encoding="utf-8")
    assert html.count("</div>") == html.count("<div")
    assert "Line total (incl. GST)" in html
    assert "Discount %" in html
    assert "can_edit" in html
    assert "no-print" in html

    captured = {}
    monkeypatch.setattr(
        pc,
        "render_template",
        lambda template, **kwargs: captured.update({"template": template, **kwargs}) or "ok",
    )
    monkeypatch.setattr(pc, "can", lambda action, module="*": True)

    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("VW" + stamp)
        pid = product_model.add_product(
            _payload("VW%s" % stamp, stock_qty=1, tax_rate=18, mrp=None)
        )
        purchase_id = purchase_model.create_purchase(
            None,
            vid,
            "INV-VW-%s" % stamp,
            "2026-10-01",
            [{"product_id": pid, "qty": 2, "price": 100, "tax_rate": 18}],
            discount=10,
        )
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            "UPDATE purchase_items SET line_total=200, mrp=NULL, batch_no=NULL, expiry_date=NULL WHERE purchase_id=%s",
            (purchase_id,),
        )
        conn.commit()
        cur.close()
        conn.close()
        stored_header = purchase_model.get_purchase_by_id(purchase_id)[0]
        header_gst = float(stored_header["gst_amount"])
        header_total = float(stored_header["total_amount"])
        header_sub = float(stored_header["subtotal"])
        assert header_gst == 36.0
        assert header_sub == 200.0
        assert header_total == 216.0
        _, stored_items = purchase_model.get_purchase_by_id(purchase_id)
        assert float(stored_items[0]["line_total"]) == 200.0
        presented, presented_items = purchase_model.present_purchase_view(stored_header, stored_items)
        assert presented_items[0]["display_line_total"] == 236.0
        assert presented_items[0]["line_total_source"] == "stored_exclusive"
        assert presented_items[0]["needs_review"] is False
        assert presented["item_count"] == 1
        assert presented["needs_review"] is False
        assert float(presented["gst_amount"]) == header_gst
        assert float(presented["total_amount"]) == header_total
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/purchases/view/%s" % purchase_id)
    try:
        pc.view_purchase(purchase_id)
        assert captured["template"] == "purchases/view.html"
        assert captured["can_edit"] is True
        assert captured["purchase"]["purchase_no"]
        assert captured["purchase"]["vendor_name"]
        assert captured["purchase"]["vendor_invoice_no"] == "INV-VW-%s" % stamp
        assert captured["purchase"]["item_count"] == 1
        assert captured["purchase"]["display_date"] == "01-10-2026"
        assert float(captured["purchase"]["discount"]) == 10.0
        assert float(captured["purchase"]["discount_amount"]) == 20.0
        assert float(captured["purchase"]["gst_amount"]) == 36.0
        assert float(captured["purchase"]["total_amount"]) == 216.0
        line = captured["items"][0]
        assert line["display_line_total"] == 236.0
        assert line["mrp"] is None
        assert not line.get("batch_no")
        assert not line.get("expiry_date")
    finally:
        ctx.pop()

    conn = _conn()
    cur = conn.cursor()
    try:
        first = backfill_exclusive_purchase_line_totals(cur)
        conn.commit()
        assert first["updated"] >= 1
        second = backfill_exclusive_purchase_line_totals(cur)
        conn.commit()
        assert second["updated"] == 0
    finally:
        cur.close()
        conn.close()

    ctx = _ctx(tenant_a["id"])
    try:
        purchase, items = purchase_model.get_purchase_by_id(purchase_id)
        assert float(items[0]["line_total"]) == 236.0
        assert float(purchase["gst_amount"]) == 36.0
        assert float(purchase["subtotal"]) == 200.0
        assert float(purchase["total_amount"]) == 216.0
        cancel_purchase(purchase_id)
    finally:
        ctx.pop()

    captured.clear()
    ctx = _ctx(tenant_a["id"], "/purchases/view/%s" % purchase_id)
    try:
        pc.view_purchase(purchase_id)
        assert str(captured["purchase"]["status"]).lower() == "cancelled"
        assert captured["can_edit"] is False
    finally:
        ctx.pop()

    monkeypatch.setattr(pc, "can", lambda action, module="*": False)
    ctx = _ctx(tenant_a["id"])
    try:
        vid2 = _vendor("VE" + stamp)
        pid2 = product_model.add_product(_payload("VE%s" % stamp, stock_qty=1, tax_rate=0))
        open_id = purchase_model.create_purchase(
            None, vid2, "INV-VE-%s" % stamp, "2026-10-02",
            [{"product_id": pid2, "qty": 1, "price": 9, "tax_rate": 0}],
        )
    finally:
        ctx.pop()
    captured.clear()
    ctx = _ctx(tenant_a["id"], "/purchases/view/%s" % open_id)
    session["role"] = "staff"
    try:
        pc.view_purchase(open_id)
        assert captured["can_edit"] is False
        assert captured["items"][0]["display_line_total"] == 9.0
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"], "/purchases/view/%s" % purchase_id)
    try:
        with pytest.raises(NotFound):
            pc.view_purchase(purchase_id)
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/purchases/view/999999999")
    try:
        with pytest.raises(NotFound):
            pc.view_purchase(999999999)
    finally:
        ctx.pop()


def test_purchase_view_line_total_four_cases_and_backfill_ids(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    html = Path("templates/purchases/view.html").read_text(encoding="utf-8")
    assert "Needs review" in html
    assert "display_line_total" in html
    assert "stored_line_total" in html

    captured = {}
    monkeypatch.setattr(
        pc,
        "render_template",
        lambda template, **kwargs: captured.update({"template": template, **kwargs}) or "ok",
    )
    monkeypatch.setattr(pc, "can", lambda action, module="*": True)

    ctx = _ctx(tenant_a["id"])
    try:
        vid = _vendor("LT" + stamp)
        pid = product_model.add_product(_payload("LT%s" % stamp, stock_qty=8, tax_rate=18))
        purchase_id = purchase_model.create_purchase(
            None,
            vid,
            "INV-LT-%s" % stamp,
            "2026-11-01",
            [
                {"product_id": pid, "qty": 2, "price": 100, "tax_rate": 18},
                {"product_id": pid, "qty": 2, "price": 100, "tax_rate": 18},
                {"product_id": pid, "qty": 2, "price": 100, "tax_rate": 18},
            ],
            discount=0,
        )
        purchase, items = purchase_model.get_purchase_by_id(purchase_id)
        header_gst = float(purchase["gst_amount"])
        header_sub = float(purchase["subtotal"])
        header_total = float(purchase["total_amount"])
        assert header_sub == 600.0
        assert header_gst == 108.0
        assert header_total == 708.0
        ids = [int(row["id"]) for row in items]
        conn = _conn()
        cur = conn.cursor()
        try:
            cur.execute("UPDATE purchase_items SET line_total=236 WHERE id=%s", (ids[0],))
            cur.execute("UPDATE purchase_items SET line_total=200 WHERE id=%s", (ids[1],))
            cur.execute("UPDATE purchase_items SET line_total=150 WHERE id=%s", (ids[2],))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

        null_case = purchase_model.classify_purchase_line_total(2, 100, 18, None)
        assert null_case["source"] == "calculated_from_null"
        assert null_case["display_line_total"] == 236.0
        assert null_case["needs_review"] is False
        invalid_null = purchase_model.classify_purchase_line_total(2, 100, None, None)
        assert invalid_null["needs_review"] is True
        assert invalid_null["display_line_total"] is None

        purchase, items = purchase_model.get_purchase_by_id(purchase_id)
        memory_items = [dict(row) for row in items]
        memory_items.append(
            {
                "id": 0,
                "quantity": 2,
                "price": 100,
                "tax_rate": 18,
                "line_total": None,
                "product_name": "Null line",
            }
        )
        presented, presented_items = purchase_model.present_purchase_view(purchase, memory_items)
        by_id = {int(row["id"]): row for row in presented_items}
        assert by_id[ids[0]]["line_total_source"] == "stored_inclusive"
        assert by_id[ids[0]]["display_line_total"] == 236.0
        assert by_id[ids[0]]["needs_review"] is False
        assert by_id[ids[1]]["line_total_source"] == "stored_exclusive"
        assert by_id[ids[1]]["display_line_total"] == 236.0
        assert by_id[ids[1]]["needs_review"] is False
        assert by_id[0]["line_total_source"] == "calculated_from_null"
        assert by_id[0]["display_line_total"] == 236.0
        assert by_id[0]["needs_review"] is False
        assert by_id[ids[2]]["line_total_source"] == "needs_review"
        assert by_id[ids[2]]["display_line_total"] is None
        assert by_id[ids[2]]["stored_line_total"] == 150.0
        assert by_id[ids[2]]["needs_review"] is True
        assert presented["needs_review"] is True
        assert float(presented["gst_amount"]) == header_gst
        assert float(presented["total_amount"]) == header_total
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/purchases/view/%s" % purchase_id)
    try:
        pc.view_purchase(purchase_id)
        assert captured["purchase"]["needs_review"] is True
        assert float(captured["purchase"]["gst_amount"]) == 108.0
        assert float(captured["purchase"]["total_amount"]) == 708.0
        review_lines = [row for row in captured["items"] if row["needs_review"]]
        assert len(review_lines) == 1
        assert review_lines[0]["display_line_total"] is None
        assert review_lines[0]["stored_line_total"] == 150.0
    finally:
        ctx.pop()

    conn = _conn()
    cur = conn.cursor()
    try:
        report = backfill_exclusive_purchase_line_totals(cur)
        conn.commit()
        assert ids[1] in report["updated_ids"]
        assert ids[0] not in report["updated_ids"]
        assert ids[2] not in report["updated_ids"]
        assert ids[2] in report["skipped_other_ids"]
        assert any(ref.endswith(":%s" % ids[2]) for ref in report["skipped_other_refs"])
        assert any(":%s:%s" % (purchase_id, ids[1]) in ref for ref in report["updated_refs"])
        again = backfill_exclusive_purchase_line_totals(cur)
        conn.commit()
        assert ids[2] in again["skipped_other_ids"]
        assert ids[1] not in again["updated_ids"]
    finally:
        cur.close()
        conn.close()

    ctx = _ctx(tenant_a["id"])
    try:
        purchase, items = purchase_model.get_purchase_by_id(purchase_id)
        assert float(purchase["gst_amount"]) == 108.0
        assert float(purchase["subtotal"]) == 600.0
        assert float(purchase["total_amount"]) == 708.0
        by_id = {int(row["id"]): row for row in items}
        assert float(by_id[ids[0]]["line_total"]) == 236.0
        assert float(by_id[ids[1]]["line_total"]) == 236.0
        assert float(by_id[ids[2]]["line_total"]) == 150.0
        presented, presented_items = purchase_model.present_purchase_view(purchase, items)
        review = [row for row in presented_items if row["needs_review"]][0]
        assert review["display_line_total"] is None
        assert review["stored_line_total"] == 150.0
    finally:
        ctx.pop()
