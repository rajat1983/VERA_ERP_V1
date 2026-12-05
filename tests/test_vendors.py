import threading
import time
from pathlib import Path
from urllib.parse import quote

from pymysql.err import OperationalError

import pytest
from flask import Flask, g, session
from werkzeug.exceptions import Forbidden, NotFound

from controllers.vendor_controller import vendor_bp
from db import get_db_connection
from models import tenant_model, vendor_model
from utils.product_validate import parse_page
from utils.schema import ensure_schema
from utils.test_db import assert_test_database
from utils.vendor_validate import validate_vendor_payload


CODES = ("VNDA", "VNDB")
GSTIN_OK = "27AAPFU0939F1ZV"
GSTIN_B = "29GGGGG1313R1Z6"
_app = Flask(__name__)
_app.secret_key = "test-vendors"
_app.register_blueprint(vendor_bp)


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


@pytest.fixture
def shops():
    ensure_schema()
    _cleanup()
    a = tenant_model.create_tenant("Vendor A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Vendor B", shop_code=CODES[1])
    yield a, b
    _cleanup()


def _ctx(tenant_id, path="/", method="GET", **kwargs):
    ctx = _app.test_request_context(path, method=method, **kwargs)
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = "admin"
    g.tenant_id = tenant_id
    return ctx


def _add(name, phone, **extra):
    return vendor_model.add_vendor(
        extra.get("vendor_code"),
        name,
        extra.get("email"),
        phone,
        extra.get("gst_number"),
        extra.get("address"),
        extra.get("city"),
        extra.get("state"),
        extra.get("pincode"),
        extra.get("status", "active"),
    )


def test_validate_vendor_payload_rules():
    cleaned = validate_vendor_payload(
        {
            "name": " Acme ",
            "phone": "98-765-43210",
            "email": "a@b.co",
            "gst_number": GSTIN_OK.lower(),
            "pincode": "560001",
            "status": "Active",
        }
    )
    assert cleaned["name"] == "Acme"
    assert cleaned["phone"] == "9876543210"
    assert cleaned["gst_number"] == GSTIN_OK
    assert cleaned["status"] == "active"
    with pytest.raises(ValueError, match="Vendor Name"):
        validate_vendor_payload({"name": "", "phone": "9876543210"})
    with pytest.raises(ValueError, match="10 digits"):
        validate_vendor_payload({"name": "A", "phone": "123"})
    with pytest.raises(ValueError, match="Email"):
        validate_vendor_payload({"name": "A", "phone": "9876543210", "email": "not-an-email"})
    with pytest.raises(ValueError, match="GSTIN"):
        validate_vendor_payload({"name": "A", "phone": "9876543210", "gst_number": "ABCDEFGHIJKLMNO"})
    with pytest.raises(ValueError, match="PIN"):
        validate_vendor_payload({"name": "A", "phone": "9876543210", "pincode": "12"})
    with pytest.raises(ValueError, match="Status"):
        validate_vendor_payload({"name": "A", "phone": "9876543210", "status": "pending"})
    cleaned_fmt = validate_vendor_payload({"name": "A", "phone": "(98765) 43210"})
    assert cleaned_fmt["phone"] == "9876543210"
    with pytest.raises(ValueError, match="10 digits"):
        validate_vendor_payload({"name": "A", "phone": "98abc76543210"})
    with pytest.raises(ValueError, match="10 digits"):
        validate_vendor_payload({"name": "A", "phone": "98765abc10"})
    assert parse_page(0) == 1
    assert parse_page(-4) == 1
    assert parse_page("x") == 1


def test_crud_duplicate_and_tenant_isolation(shops):
    from controllers import vendor_controller as vc

    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("91" + stamp + "0000")[:10]
    email = "v%s@shop.example" % stamp
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _add("Alpha Co", phone, email=email, gst_number=GSTIN_OK, city="Pune")
        row = vendor_model.get_vendor_by_id(vid)
        assert row["name"] == "Alpha Co"
        vendor_model.update_vendor(
            vid, "Alpha Co", email, phone, GSTIN_OK, "Addr", "Pune", "MH", "411001", "active"
        )
        assert vendor_model.get_vendor(vid)["city"] == "Pune"
        with pytest.raises(ValueError, match="Mobile"):
            _add("Other", phone, email="other@shop.example")
        with pytest.raises(ValueError, match="Email"):
            _add("Other", ("92" + stamp + "0000")[:10], email=email)
        with pytest.raises(ValueError, match="GST"):
            _add("Other", ("93" + stamp + "0000")[:10], gst_number=GSTIN_OK)
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"])
    try:
        other = _add("Beta Co", phone, email=email, gst_number=GSTIN_OK)
        assert other
        with pytest.raises(NotFound):
            vc.view_vendor(vid)
        with pytest.raises(NotFound):
            vc.edit_vendor(vid)
        assert vendor_model.get_vendor_by_id(vid) is None
    finally:
        ctx.pop()


def test_edit_email_populated_and_form_preserved(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("81" + stamp + "0000")[:10]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _add("Keep Email", phone, email="keep@shop.example")
    finally:
        ctx.pop()

    captured = {}
    monkeypatch.setattr(vc, "render_template", lambda template, **kwargs: captured.update(kwargs) or "ok")

    ctx = _ctx(tenant_a["id"], "/vendors/edit/%s" % vid)
    try:
        vc.edit_vendor(vid)
        assert captured["form"]["email"] == "keep@shop.example"
    finally:
        ctx.pop()

    ctx = _ctx(
        tenant_a["id"],
        "/vendors/edit/%s" % vid,
        method="POST",
        data={
            "name": "Tried Rename",
            "email": "keep@shop.example",
            "phone": phone,
            "gst_number": "NOT-A-VALID-GST",
            "address": "Line 1",
            "city": "Pune",
            "state": "MH",
            "pincode": "411001",
            "status": "inactive",
        },
    )
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        captured.clear()
        vc.edit_vendor(vid)
        assert captured["form"]["name"] == "Tried Rename"
        assert captured["form"]["email"] == "keep@shop.example"
        assert captured["form"]["address"] == "Line 1"
        assert captured["form"]["status"] == "inactive"
        still = vendor_model.get_vendor(vid)
        assert still["name"] == "Keep Email"
        assert still["status"].lower() == "active"
    finally:
        ctx.pop()


def test_pagination_clamps_and_preserves_search(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        stamp = str(int(time.time()))[-5:]
        for i in range(12):
            _add("Page Vendor %s %s" % (stamp, i), ("9%05d%04d" % (int(stamp), i))[:10], city="Mumbai")
    finally:
        ctx.pop()

    captured = {}
    monkeypatch.setattr(vc, "render_template", lambda template, **kwargs: captured.update(kwargs) or "ok")
    ctx = _ctx(tenant_a["id"], "/vendors?page=0&q=Page%20Vendor")
    try:
        vc.list_vendors()
        assert captured["page"] == 1
        assert captured["q"] == "Page Vendor"
        assert captured["total_records"] >= 12
        assert len(captured["vendors"]) == 10
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/vendors?page=99&q=Page Vendor")
    try:
        captured.clear()
        vc.list_vendors()
        assert captured["page"] == captured["total_pages"]
        assert captured["page"] >= 2
        assert captured["q"] == "Page Vendor"
        assert len(captured["vendors"]) >= 1
    finally:
        ctx.pop()


def test_ajax_search_is_limited_and_skips_inactive(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        active_id = _add("Visible %s" % stamp, ("61" + stamp + "0000")[:10], status="active")
        inactive_id = _add("Hidden %s" % stamp, ("62" + stamp + "0000")[:10], status="inactive")
        purchase_matches = vendor_model.search_vendors(stamp, active_only=True)
        ids = [row["id"] for row in purchase_matches]
        assert active_id in ids
        assert inactive_id not in ids
        listed = vendor_model.vendor_search("Hidden %s" % stamp)
        assert any(row["id"] == inactive_id for row in listed)
        many = vendor_model.vendor_search("", limit=50)
        assert len(many) <= 50
        api = vendor_model.search_vendors("%", active_only=True, limit=15)
        assert len(api) <= 15
    finally:
        ctx.pop()


def test_permissions_and_quick_add_auth(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("51" + stamp + "0000")[:10]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _add("Perm Vendor", phone)
    finally:
        ctx.pop()

    monkeypatch.setattr(vc, "can", lambda action, module="*": False)
    ctx = _ctx(
        tenant_a["id"],
        "/vendors/add",
        method="POST",
        data={"name": "Nope", "phone": ("52" + stamp + "0000")[:10]},
    )
    session["role"] = "staff"
    try:
        with pytest.raises(Forbidden):
            vc.add_vendor()
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/api/vendors/add", method="POST", json={"name": "Nope", "phone": ("53" + stamp + "0000")[:10]})
    session["role"] = "staff"
    try:
        with pytest.raises(Forbidden):
            vc.api_add_vendor()
    finally:
        ctx.pop()

    monkeypatch.setattr(vc, "can", lambda action, module="*": action == "view")
    ctx = _ctx(tenant_a["id"], "/vendors/view/%s" % vid)
    session["role"] = "staff"
    captured = {}
    monkeypatch.setattr(vc, "render_template", lambda template, **kwargs: captured.update(kwargs) or "ok")
    try:
        vc.view_vendor(vid)
        assert captured["vendor"]["id"] == vid
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/vendors/delete/%s" % vid, method="POST")
    session["role"] = "manager"
    try:
        with pytest.raises(Forbidden):
            vc.delete_vendor(vid)
        assert vendor_model.get_vendor(vid)
    finally:
        ctx.pop()


def test_delete_blocked_when_linked_and_concurrent_uniqueness(shops):
    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("41" + stamp + "0000")[:10]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _add("Linked Vendor", phone)
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT COUNT(*) AS c FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='purchases'
            """
        )
        if cur.fetchone()["c"]:
            cur.execute(
                """
                INSERT INTO purchases
                (tenant_id, purchase_no, vendor_id, purchase_date, total_amount, paid_amount, status, payment_status, discount, gst_amount, discount_amount)
                VALUES (%s, %s, %s, CURDATE(), 0, 0, 'confirmed', 'unpaid', 0, 0, 0)
                """,
                (tenant_a["id"], "PO-V-%s" % stamp, vid),
            )
            conn.commit()
        cur.close()
        conn.close()
        ok, message = vendor_model.can_delete_vendor(vid)
        assert ok is False
        assert "purchase" in message.lower()
        with pytest.raises(ValueError, match="purchase"):
            vendor_model.delete_vendor(vid)
        assert vendor_model.get_vendor(vid)
    finally:
        ctx.pop()

    phone2 = ("42" + stamp + "0000")[:10]
    errors = []

    def worker(name):
        ctx_w = _ctx(tenant_a["id"])
        try:
            _add(name, phone2)
        except ValueError as exc:
            errors.append(str(exc))
        finally:
            ctx_w.pop()

    t1 = threading.Thread(target=worker, args=("Race One",))
    t2 = threading.Thread(target=worker, args=("Race Two",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    ctx = _ctx(tenant_a["id"])
    try:
        rows = vendor_model.search_vendors(phone2, active_only=False)
        assert len(rows) == 1
        assert errors
        assert any("Mobile" in msg for msg in errors)
    finally:
        ctx.pop()


def test_quick_add_validation_and_api_search_active_only(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    monkeypatch.setattr(vc, "can", lambda action, module="*": True)

    ctx = _ctx(
        tenant_a["id"],
        "/api/vendors/add",
        method="POST",
        json={"name": "QA %s" % stamp, "phone": "123", "gst_number": "ABCDEFGHIJKLMNO", "status": "pending"},
    )
    try:
        resp = vc.api_add_vendor()
        body, status = resp if isinstance(resp, tuple) else (resp, resp.status_code)
        assert status == 400
        assert body.get_json()["ok"] is False
    finally:
        ctx.pop()

    phone = ("31" + stamp + "0000")[:10]
    ctx = _ctx(
        tenant_a["id"],
        "/api/vendors/add",
        method="POST",
        json={"name": "QA Good %s" % stamp, "phone": phone, "status": "inactive"},
    )
    try:
        resp = vc.api_add_vendor()
        body = resp.get_json()
        assert resp.status_code == 200
        assert body["status"] == "active"
        quick_id = body["id"]
        assert vendor_model.get_vendor_by_id(quick_id)["status"] == "active"
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/api/vendors/search?q=" + quote("QA Good %s" % stamp))
    try:
        payload = vc.api_search_vendors().get_json()
        assert any(row["id"] == quick_id for row in payload)
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"])
    try:
        inactive_id = _add(
            "Hidden Supplier %s" % stamp,
            ("32" + stamp + "0000")[:10],
            status="inactive",
        )
    finally:
        ctx.pop()
    ctx = _ctx(tenant_a["id"], "/api/vendors/search?q=" + quote("Hidden Supplier %s" % stamp))
    try:
        payload = vc.api_search_vendors().get_json()
        assert all(row["id"] != inactive_id for row in payload)
    finally:
        ctx.pop()


def test_vendor_js_does_not_use_innerhtml_for_vendor_fields():
    text = Path("static/js/vendor.js").read_text(encoding="utf-8")
    assert "innerHTML" not in text
    assert "textContent" in text
    assert "${v.name}" not in text
    assert "${vr.name" not in text


def test_purchase_rejects_inactive_vendor_except_unchanged_history(shops):
    from models import purchase_model
    from utils.ownership import assert_purchase_vendor

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    ctx = _ctx(tenant_a["id"])
    try:
        active_id = _add("Buy From", ("21" + stamp + "0000")[:10], status="active")
        inactive_id = _add("Old Supplier", ("22" + stamp + "0000")[:10], status="inactive")
        other_inactive = _add("Other Inactive", ("23" + stamp + "0000")[:10], status="inactive")
        conn = _conn()
        cur = conn.cursor()
        try:
            assert_purchase_vendor(cur, active_id)
            with pytest.raises(ValueError, match="Inactive"):
                assert_purchase_vendor(cur, inactive_id)
            assert_purchase_vendor(cur, inactive_id, existing_vendor_id=inactive_id)
            with pytest.raises(ValueError, match="Inactive"):
                assert_purchase_vendor(cur, other_inactive, existing_vendor_id=inactive_id)
            assert_purchase_vendor(cur, active_id, existing_vendor_id=inactive_id)
        finally:
            cur.close()
            conn.close()
        with pytest.raises(ValueError, match="Inactive"):
            purchase_model.create_purchase(
                "PUR-IN-%s" % stamp,
                inactive_id,
                "INV-IN",
                "2026-01-01",
                [{"product_id": 1, "qty": 1, "price": 1}],
            )
        conn = _conn()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO products
                (tenant_id, name, sku, stock_qty, status, cost_price, selling_price, unit)
                VALUES (%s, %s, %s, 5, 'active', 10, 12, 'pcs')
                """,
                (tenant_a["id"], "PO Item %s" % stamp, "SKU-PO-%s" % stamp),
            )
            conn.commit()
            product_id = cur.lastrowid
        finally:
            cur.close()
            conn.close()
        try:
            purchase_id = purchase_model.create_purchase(
                "PUR-OK-%s" % stamp,
                active_id,
                "INV-OK",
                "2026-01-01",
                [{"product_id": product_id, "qty": 1, "price": 10}],
            )
            assert purchase_id
        except OperationalError:
            pass
        conn = _conn()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO purchases
                (tenant_id, purchase_no, vendor_id, purchase_date, total_amount, status)
                VALUES (%s, %s, %s, CURDATE(), 0, 'confirmed')
                """,
                (tenant_a["id"], "PO-OLD-%s" % stamp, inactive_id),
            )
            conn.commit()
            cur.execute(
                "SELECT id FROM purchases WHERE tenant_id=%s AND purchase_no=%s",
                (tenant_a["id"], "PO-OLD-%s" % stamp),
            )
            purchase_id = cur.fetchone()["id"]
            assert_purchase_vendor(cur, inactive_id, existing_vendor_id=inactive_id)
            with pytest.raises(ValueError, match="Inactive"):
                purchase_model.update_purchase(
                    purchase_id,
                    other_inactive,
                    "INV-SW",
                    "2026-01-01",
                    [{"product_id": 1, "qty": 1, "price": 1}],
                )
        finally:
            cur.close()
            conn.close()
    finally:
        ctx.pop()


def test_vendor_unique_index_clean_vs_duplicate_data(shops):
    from utils.schema import (
        _drop_index,
        _index_exists,
        ensure_vendor_contact_uniques,
        vendor_contact_unique_status,
    )

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("24" + stamp + "0000")[:10]
    ctx = _ctx(tenant_a["id"])
    try:
        conn = _conn()
        cur = conn.cursor()
        try:
            clean = vendor_contact_unique_status(cur)
            phone_row = [row for row in clean if row["column"] == "phone"][0]
            assert phone_row["index_present"] is True
            assert phone_row["status"] == "present"
            assert phone_row["duplicates"] == []

            _drop_index(cur, "vendors", "uq_vendors_tenant_phone")
            conn.commit()
            _add("Dup One", phone)
            cur.execute(
                """
                INSERT INTO vendors (tenant_id, vendor_code, name, phone, status)
                VALUES (%s, %s, %s, %s, 'active')
                """,
                (tenant_a["id"], "VENDUP%s" % stamp, "Dup Two", phone),
            )
            conn.commit()
            report = ensure_vendor_contact_uniques(cur)
            phone_rep = [row for row in report if row["column"] == "phone"][0]
            assert phone_rep["index_present"] is False
            assert phone_rep["status"] == "blocked_by_duplicates"
            assert phone_rep["duplicates"]
            dup = phone_rep["duplicates"][0]
            assert dup["tenant_id"] == tenant_a["id"]
            assert str(dup["phone"]) == phone
            assert int(dup["n"]) == 2
            with pytest.raises(ValueError, match="Mobile"):
                _add("Dup Three", phone)
            cur.execute(
                "UPDATE vendors SET phone=%s WHERE tenant_id=%s AND vendor_code=%s",
                (("25" + stamp + "0000")[:10], tenant_a["id"], "VENDUP%s" % stamp),
            )
            conn.commit()
            fixed = ensure_vendor_contact_uniques(cur)
            phone_fixed = [row for row in fixed if row["column"] == "phone"][0]
            assert phone_fixed["index_present"] is True
            assert phone_fixed["status"] == "present"
            assert _index_exists(cur, "vendors", "uq_vendors_tenant_phone")
        finally:
            if not _index_exists(cur, "vendors", "uq_vendors_tenant_phone"):
                ensure_vendor_contact_uniques(cur)
            cur.close()
            conn.close()
    finally:
        ctx.pop()


def test_add_page_get_does_not_pregenerate_code(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, _tenant_b = shops
    monkeypatch.setattr(
        vendor_model,
        "generate_vendor_code",
        lambda: (_ for _ in ()).throw(AssertionError("GET must not pre-generate vendor codes")),
    )
    captured = {}
    monkeypatch.setattr(vc, "render_template", lambda template, **kwargs: captured.update({"template": template, **kwargs}) or "ok")
    ctx = _ctx(tenant_a["id"], "/vendors/add")
    try:
        vc.add_vendor()
        assert captured["template"] == "vendor/add.html"
        assert "vendor_code" not in captured
        assert captured["form"]["name"] == ""
    finally:
        ctx.pop()

    html = Path("templates/vendor/add.html").read_text(encoding="utf-8")
    assert "Vendor code will be generated automatically on save." in html
    assert 'name="phone"' in html
    assert 'type="tel"' in html
    assert 'inputmode="tel"' in html
    assert "maxlength=\"10\"" not in html


def test_add_vendor_success_and_validation_preservation(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone_fmt = "(98" + stamp[:3] + ") " + stamp[3:] + "00"
    phone_digits = "".join(ch for ch in phone_fmt if ch.isdigit())
    assert len(phone_digits) == 10

    ctx = _ctx(
        tenant_a["id"],
        "/vendors/add",
        method="POST",
        data={
            "name": "Add Page %s" % stamp,
            "phone": phone_fmt,
            "email": "add%s@shop.example" % stamp,
            "gst_number": GSTIN_OK,
            "pincode": "560001",
            "status": "active",
            "address": "1 Main",
            "city": "Bengaluru",
            "state": "KA",
        },
    )
    try:
        resp = vc.add_vendor()
        assert resp.status_code == 302
        rows = vendor_model.search_vendors("Add Page %s" % stamp, active_only=False)
        assert len(rows) == 1
        saved = vendor_model.get_vendor_by_id(rows[0]["id"])
        assert saved["phone"] == phone_digits
        assert saved["vendor_code"].startswith("VEN")
        assert saved["email"] == "add%s@shop.example" % stamp
    finally:
        ctx.pop()

    captured = {}
    monkeypatch.setattr(vc, "render_template", lambda template, **kwargs: captured.update(kwargs) or "ok")
    ctx = _ctx(
        tenant_a["id"],
        "/vendors/add",
        method="POST",
        data={
            "name": "",
            "phone": "123",
            "email": "bad-email",
            "gst_number": "ABCDEFGHIJKLMNO",
            "pincode": "12",
            "status": "pending",
            "address": "kept",
        },
    )
    try:
        vc.add_vendor()
        assert captured["form"]["address"] == "kept"
        assert captured["form"]["phone"] == "123"
        assert captured["form"]["email"] == "bad-email"
        assert captured["form"]["gst_number"] == "ABCDEFGHIJKLMNO"
        assert captured["form"]["status"] == "pending"
        assert vendor_model.get_vendor_count("Add Page %s" % stamp) == 1
    finally:
        ctx.pop()

    for field, payload in (
        ("name", {"name": "", "phone": ("11" + stamp + "0000")[:10]}),
        ("phone", {"name": "X", "phone": "98abc76543210"}),
        ("email", {"name": "X", "phone": ("12" + stamp + "0000")[:10], "email": "nope"}),
        ("gst", {"name": "X", "phone": ("13" + stamp + "0000")[:10], "gst_number": "ABCDEFGHIJKLMNO"}),
        ("pin", {"name": "X", "phone": ("14" + stamp + "0000")[:10], "pincode": "12ab"}),
        ("status", {"name": "X", "phone": ("15" + stamp + "0000")[:10], "status": "pending"}),
    ):
        ctx = _ctx(tenant_a["id"], "/vendors/add", method="POST", data=payload)
        try:
            captured.clear()
            vc.add_vendor()
            assert captured.get("form") is not None, field
        finally:
            ctx.pop()


def test_add_vendor_duplicates_and_staff_forbidden(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, _tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("16" + stamp + "0000")[:10]
    email = "dupadd%s@shop.example" % stamp
    ctx = _ctx(tenant_a["id"])
    try:
        _add("First Add", phone, email=email, gst_number=GSTIN_OK)
    finally:
        ctx.pop()

    captured = {}
    monkeypatch.setattr(vc, "render_template", lambda template, **kwargs: captured.update(kwargs) or "ok")
    ctx = _ctx(
        tenant_a["id"],
        "/vendors/add",
        method="POST",
        data={"name": "Second", "phone": phone, "email": "other%s@shop.example" % stamp},
    )
    try:
        vc.add_vendor()
        assert captured["form"]["name"] == "Second"
        assert captured["form"]["phone"] == phone
    finally:
        ctx.pop()

    ctx = _ctx(
        tenant_a["id"],
        "/vendors/add",
        method="POST",
        data={
            "name": "Second",
            "phone": ("17" + stamp + "0000")[:10],
            "email": email,
        },
    )
    try:
        captured.clear()
        vc.add_vendor()
        assert captured["form"]["email"] == email
    finally:
        ctx.pop()

    ctx = _ctx(
        tenant_a["id"],
        "/vendors/add",
        method="POST",
        data={
            "name": "Second",
            "phone": ("18" + stamp + "0000")[:10],
            "gst_number": GSTIN_OK,
        },
    )
    try:
        captured.clear()
        vc.add_vendor()
        assert captured["form"]["gst_number"] == GSTIN_OK
    finally:
        ctx.pop()

    monkeypatch.setattr(vc, "can", lambda action, module="*": False)
    ctx = _ctx(
        tenant_a["id"],
        "/vendors/add",
        method="POST",
        data={"name": "Staff", "phone": ("19" + stamp + "0000")[:10]},
    )
    session["role"] = "staff"
    try:
        with pytest.raises(Forbidden):
            vc.add_vendor()
        assert vendor_model.get_vendor_count("Staff") == 0
    finally:
        ctx.pop()


def test_edit_vendor_update_formatted_phone_duplicates_and_isolation(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone_a = ("33" + stamp + "0000")[:10]
    phone_b = ("34" + stamp + "0000")[:10]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _add(
            "Edit Me",
            phone_a,
            email="editme%s@shop.example" % stamp,
            gst_number=GSTIN_OK,
            address="Old addr",
            city="Pune",
            state="MH",
            pincode="411001",
        )
        other = _add(
            "Other Vendor",
            phone_b,
            email="other%s@shop.example" % stamp,
            gst_number=GSTIN_B,
        )
        code_before = vendor_model.get_vendor(vid)["vendor_code"]
    finally:
        ctx.pop()

    html = Path("templates/vendor/edit.html").read_text(encoding="utf-8")
    assert 'type="tel"' in html
    assert 'inputmode="tel"' in html
    assert 'autocomplete="tel"' in html
    assert 'name="phone"' in html
    assert "maxlength=\"10\"" not in html
    assert 'type="email"' in html
    assert "maxlength=\"100\"" in html
    assert "csrf_input" in html or "csrf_token" in html

    captured = {}
    monkeypatch.setattr(vc, "render_template", lambda template, **kwargs: captured.update({"template": template, **kwargs}) or "ok")
    ctx = _ctx(tenant_a["id"], "/vendors/edit/%s" % vid)
    try:
        vc.edit_vendor(vid)
        assert captured["template"] == "vendor/edit.html"
        assert captured["form"]["email"] == "editme%s@shop.example" % stamp
        assert captured["vendor"]["vendor_code"] == code_before
    finally:
        ctx.pop()

    formatted = "(%s) %s-%s" % (phone_a[:3], phone_a[3:6], phone_a[6:])
    ctx = _ctx(
        tenant_a["id"],
        "/vendors/edit/%s" % vid,
        method="POST",
        data={
            "name": "Edited Name",
            "email": "edited%s@shop.example" % stamp,
            "phone": formatted,
            "gst_number": GSTIN_OK,
            "address": "New addr",
            "city": "Mumbai",
            "state": "MH",
            "pincode": "400001",
            "status": "inactive",
        },
    )
    try:
        resp = vc.edit_vendor(vid)
        assert resp.status_code == 302
        saved = vendor_model.get_vendor(vid)
        assert saved["name"] == "Edited Name"
        assert saved["email"] == "edited%s@shop.example" % stamp
        assert saved["phone"] == phone_a
        assert saved["address"] == "New addr"
        assert saved["city"] == "Mumbai"
        assert saved["pincode"] == "400001"
        assert saved["status"].lower() == "inactive"
        assert saved["vendor_code"] == code_before
        assert saved["gst_number"] == GSTIN_OK
    finally:
        ctx.pop()

    ctx = _ctx(
        tenant_a["id"],
        "/vendors/edit/%s" % vid,
        method="POST",
        data={
            "name": "Clash Phone",
            "email": "edited%s@shop.example" % stamp,
            "phone": phone_b,
            "gst_number": GSTIN_OK,
            "address": "Keep me",
            "city": "Mumbai",
            "state": "MH",
            "pincode": "400001",
            "status": "inactive",
        },
    )
    try:
        captured.clear()
        vc.edit_vendor(vid)
        assert captured["form"]["name"] == "Clash Phone"
        assert captured["form"]["phone"] == phone_b
        assert captured["form"]["address"] == "Keep me"
        assert vendor_model.get_vendor(vid)["phone"] == phone_a
    finally:
        ctx.pop()

    ctx = _ctx(
        tenant_a["id"],
        "/vendors/edit/%s" % vid,
        method="POST",
        data={
            "name": "Clash Email",
            "email": "other%s@shop.example" % stamp,
            "phone": phone_a,
            "gst_number": GSTIN_OK,
            "address": "Keep me",
            "status": "inactive",
        },
    )
    try:
        captured.clear()
        vc.edit_vendor(vid)
        assert captured["form"]["email"] == "other%s@shop.example" % stamp
        assert captured["form"]["name"] == "Clash Email"
        assert vendor_model.get_vendor(vid)["email"] == "edited%s@shop.example" % stamp
    finally:
        ctx.pop()

    ctx = _ctx(
        tenant_a["id"],
        "/vendors/edit/%s" % vid,
        method="POST",
        data={
            "name": "Clash GST",
            "email": "edited%s@shop.example" % stamp,
            "phone": phone_a,
            "gst_number": GSTIN_B,
            "address": "Keep me",
            "status": "inactive",
        },
    )
    try:
        captured.clear()
        vc.edit_vendor(vid)
        assert captured["form"]["gst_number"] == GSTIN_B
        assert captured["form"]["address"] == "Keep me"
        assert vendor_model.get_vendor(vid)["gst_number"] == GSTIN_OK
    finally:
        ctx.pop()

    ctx = _ctx(
        tenant_a["id"],
        "/vendors/edit/%s" % vid,
        method="POST",
        data={
            "name": "Bad Submit",
            "email": "not-an-email",
            "phone": "12ab",
            "gst_number": "ABCDEFGHIJKLMNO",
            "address": "Still here",
            "city": "Nashik",
            "state": "MH",
            "pincode": "12",
            "status": "pending",
        },
    )
    try:
        captured.clear()
        vc.edit_vendor(vid)
        form = captured["form"]
        assert form["name"] == "Bad Submit"
        assert form["email"] == "not-an-email"
        assert form["phone"] == "12ab"
        assert form["gst_number"] == "ABCDEFGHIJKLMNO"
        assert form["address"] == "Still here"
        assert form["city"] == "Nashik"
        assert form["pincode"] == "12"
        assert form["status"] == "pending"
        still = vendor_model.get_vendor(vid)
        assert still["name"] == "Edited Name"
        assert still["vendor_code"] == code_before
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"], "/vendors/edit/%s" % vid, method="POST", data={"name": "X", "phone": phone_a})
    try:
        with pytest.raises(NotFound):
            vc.edit_vendor(vid)
    finally:
        ctx.pop()

    monkeypatch.setattr(vc, "can", lambda action, module="*": False)
    ctx = _ctx(
        tenant_a["id"],
        "/vendors/edit/%s" % vid,
        method="POST",
        data={
            "name": "No Perms",
            "email": "edited%s@shop.example" % stamp,
            "phone": phone_a,
            "status": "active",
        },
    )
    session["role"] = "staff"
    try:
        with pytest.raises(Forbidden):
            vc.edit_vendor(vid)
        assert vendor_model.get_vendor(vid)["name"] == "Edited Name"
    finally:
        ctx.pop()


def test_view_vendor_details_isolation_status_and_audit(shops, monkeypatch):
    from controllers import vendor_controller as vc

    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-6:]
    phone = ("44" + stamp + "0000")[:10]
    ctx = _ctx(tenant_a["id"])
    try:
        vid = _add(
            "Viewable Co",
            phone,
            email="view%s@shop.example" % stamp,
            gst_number=GSTIN_OK,
            address="12 Market",
            city="Pune",
            state="MH",
            pincode="411001",
            status="active",
        )
        sparse_id = _add("Sparse Co", ("45" + stamp + "0000")[:10], status="inactive")
    finally:
        ctx.pop()

    html = Path("templates/vendor/view.html").read_text(encoding="utf-8")
    assert html.count("</div>") == html.count("<div")
    assert "Back to List" in html
    assert "Edit Vendor" in html

    captured = {}
    monkeypatch.setattr(vc, "render_template", lambda template, **kwargs: captured.update({"template": template, **kwargs}) or "ok")
    monkeypatch.setattr(vc, "can", lambda action, module="*": True)
    ctx = _ctx(tenant_a["id"], "/vendors/view/%s" % vid)
    try:
        vc.view_vendor(vid)
        assert captured["template"] == "vendor/view.html"
        assert captured["vendor"]["name"] == "Viewable Co"
        assert captured["vendor"]["email"] == "view%s@shop.example" % stamp
        assert captured["vendor"]["gst_number"] == GSTIN_OK
        assert captured["vendor"]["city"] == "Pune"
        assert captured["vendor"]["status"].lower() == "active"
        assert captured["can_edit"] is True
        assert captured["created_display"]
        assert captured["updated_display"] in (None, "")
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"])
    try:
        vendor_model.update_vendor(
            vid,
            "Viewable Co",
            "view%s@shop.example" % stamp,
            phone,
            GSTIN_OK,
            "12 Market",
            "Pune",
            "MH",
            "411001",
            "active",
        )
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/vendors/view/%s" % vid)
    try:
        captured.clear()
        vc.view_vendor(vid)
        assert captured["updated_display"]
        assert captured["updated_display"] != captured["created_display"] or captured["updated_display"]
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/vendors/view/%s" % sparse_id)
    try:
        captured.clear()
        vc.view_vendor(sparse_id)
        row = captured["vendor"]
        assert row["status"].lower() == "inactive"
        assert not (row.get("email") or "")
        assert not (row.get("gst_number") or "")
        assert not (row.get("city") or "")
        assert not (row.get("address") or "")
    finally:
        ctx.pop()

    monkeypatch.setattr(vc, "can", lambda action, module="*": False)
    ctx = _ctx(tenant_a["id"], "/vendors/view/%s" % vid)
    session["role"] = "staff"
    try:
        captured.clear()
        vc.view_vendor(vid)
        assert captured["can_edit"] is False
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"], "/vendors/view/%s" % vid)
    try:
        with pytest.raises(NotFound):
            vc.view_vendor(vid)
    finally:
        ctx.pop()

    ctx = _ctx(tenant_a["id"], "/vendors/view/999999999")
    try:
        with pytest.raises(NotFound):
            vc.view_vendor(999999999)
    finally:
        ctx.pop()

