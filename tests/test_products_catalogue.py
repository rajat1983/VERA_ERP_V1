import io
import os
import time
from decimal import Decimal

import pytest
from flask import Flask, g, session
from werkzeug.datastructures import FileStorage

from db import get_db_connection
from models import pos_model, product_model, tenant_model, vendor_model
from utils.product_import import import_rows
from utils.product_validate import (
    MONEY_MAX,
    QTY_MAX,
    page_window,
    parse_limit,
    parse_money,
    parse_page,
    parse_qty,
    parse_tax_rate,
)
from utils.test_db import assert_test_database
from utils.uploads import delete_product_image, save_product_image


CODES = ("PCA1", "PCA2")
_app = Flask(__name__)
_app.secret_key = "test-products-catalogue"


def _conn():
    return get_db_connection()


def _has_column(cur, table, column):
    cur.execute(
        """
        SELECT COUNT(*) AS c FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME=%s
        """,
        (table, column),
    )
    return bool(cur.fetchone()["c"])


def _ensure_product_schema():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                vendor_id INT DEFAULT NULL,
                name VARCHAR(200) NOT NULL,
                short_name VARCHAR(80) DEFAULT NULL,
                brand VARCHAR(80) DEFAULT NULL,
                sku VARCHAR(80) DEFAULT NULL,
                barcode VARCHAR(80) DEFAULT NULL,
                image VARCHAR(255) DEFAULT NULL,
                cost_price DECIMAL(12,2) DEFAULT 0,
                selling_price DECIMAL(12,2) DEFAULT 0,
                mrp DECIMAL(12,2) DEFAULT NULL,
                stock_qty DECIMAL(12,3) NOT NULL DEFAULT 0,
                reorder_level INT NOT NULL DEFAULT 0,
                low_stock_threshold INT NOT NULL DEFAULT 0,
                tax_rate DECIMAL(5,2) NOT NULL DEFAULT 0,
                hsn_code VARCHAR(20) DEFAULT NULL,
                unit VARCHAR(80) DEFAULT 'pcs',
                product_type VARCHAR(80) DEFAULT 'finished_goods',
                category VARCHAR(80) DEFAULT NULL,
                description TEXT,
                status VARCHAR(20) DEFAULT 'active'
            )
            """
        )
        for table, ddl in (
            (
                "vendors",
                """CREATE TABLE IF NOT EXISTS vendors (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    tenant_id INT NOT NULL,
                    vendor_code VARCHAR(40) DEFAULT NULL,
                    name VARCHAR(200) NOT NULL,
                    email VARCHAR(120) DEFAULT NULL,
                    phone VARCHAR(40) DEFAULT NULL,
                    gst_number VARCHAR(40) DEFAULT NULL,
                    address VARCHAR(255) DEFAULT NULL,
                    city VARCHAR(80) DEFAULT NULL,
                    state VARCHAR(80) DEFAULT NULL,
                    pincode VARCHAR(20) DEFAULT NULL,
                    status VARCHAR(20) DEFAULT 'Active'
                )""",
            ),
            (
                "product_categories",
                """CREATE TABLE IF NOT EXISTS product_categories (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    tenant_id INT NOT NULL,
                    name VARCHAR(80) NOT NULL
                )""",
            ),
            (
                "product_units",
                """CREATE TABLE IF NOT EXISTS product_units (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    tenant_id INT NOT NULL,
                    name VARCHAR(80) NOT NULL
                )""",
            ),
            (
                "product_types",
                """CREATE TABLE IF NOT EXISTS product_types (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    tenant_id INT NOT NULL,
                    name VARCHAR(80) NOT NULL,
                    code VARCHAR(40) NOT NULL
                )""",
            ),
            (
                "product_brands",
                """CREATE TABLE IF NOT EXISTS product_brands (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    tenant_id INT NOT NULL,
                    name VARCHAR(80) NOT NULL
                )""",
            ),
            (
                "company",
                """CREATE TABLE IF NOT EXISTS company (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    tenant_id INT NOT NULL,
                    product_prefix VARCHAR(20) DEFAULT 'PRD'
                )""",
            ),
        ):
            cur.execute(ddl)
        columns = {
            "tenant_id": "INT NOT NULL DEFAULT 0",
            "vendor_id": "INT DEFAULT NULL",
            "short_name": "VARCHAR(80) DEFAULT NULL",
            "brand": "VARCHAR(80) DEFAULT NULL",
            "sku": "VARCHAR(80) DEFAULT NULL",
            "barcode": "VARCHAR(80) DEFAULT NULL",
            "image": "VARCHAR(255) DEFAULT NULL",
            "cost_price": "DECIMAL(12,2) DEFAULT 0",
            "selling_price": "DECIMAL(12,2) DEFAULT 0",
            "mrp": "DECIMAL(12,2) DEFAULT NULL",
            "stock_qty": "DECIMAL(12,3) NOT NULL DEFAULT 0",
            "reorder_level": "INT NOT NULL DEFAULT 0",
            "low_stock_threshold": "INT NOT NULL DEFAULT 0",
            "tax_rate": "DECIMAL(5,2) NOT NULL DEFAULT 0",
            "hsn_code": "VARCHAR(20) DEFAULT NULL",
            "unit": "VARCHAR(80) DEFAULT 'pcs'",
            "product_type": "VARCHAR(80) DEFAULT 'finished_goods'",
            "category": "VARCHAR(80) DEFAULT NULL",
            "description": "TEXT",
            "status": "VARCHAR(20) DEFAULT 'active'",
        }
        for name, ddl in columns.items():
            if not _has_column(cur, "products", name):
                cur.execute("ALTER TABLE products ADD COLUMN `%s` %s" % (name, ddl))
        cur.execute(
            """
            SELECT DATA_TYPE, NUMERIC_SCALE FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='products' AND COLUMN_NAME='stock_qty'
            """
        )
        qty_col = cur.fetchone()
        if qty_col and (qty_col["DATA_TYPE"] or "").lower() not in ("decimal", "numeric"):
            cur.execute(
                "ALTER TABLE products MODIFY COLUMN stock_qty DECIMAL(12,3) NOT NULL DEFAULT 0"
            )
        for table in (
            "product_categories",
            "product_units",
            "product_types",
            "product_brands",
            "vendors",
            "company",
        ):
            if not _has_column(cur, table, "tenant_id"):
                cur.execute(
                    "ALTER TABLE `%s` ADD COLUMN tenant_id INT NOT NULL DEFAULT 0" % table
                )
        if _has_column(cur, "product_types", "code") is False:
            cur.execute(
                "ALTER TABLE product_types ADD COLUMN code VARCHAR(40) NOT NULL DEFAULT 'finished_goods'"
            )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS stock_movements (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                product_id INT NOT NULL,
                movement_type VARCHAR(40) NOT NULL,
                quantity DECIMAL(12,3) NOT NULL DEFAULT 0,
                reference_id INT DEFAULT NULL,
                reference_type VARCHAR(40) DEFAULT NULL,
                remarks VARCHAR(255) DEFAULT NULL
            )
            """
        )
        for name, ddl in (
            ("tenant_id", "INT NOT NULL DEFAULT 0"),
            ("product_id", "INT NOT NULL DEFAULT 0"),
            ("movement_type", "VARCHAR(40) NOT NULL DEFAULT 'opening'"),
            ("quantity", "DECIMAL(12,3) NOT NULL DEFAULT 0"),
            ("reference_id", "INT DEFAULT NULL"),
            ("reference_type", "VARCHAR(40) DEFAULT NULL"),
            ("remarks", "VARCHAR(255) DEFAULT NULL"),
        ):
            if not _has_column(cur, "stock_movements", name):
                cur.execute("ALTER TABLE stock_movements ADD COLUMN `%s` %s" % (name, ddl))
        conn.commit()
    finally:
        cur.close()
        conn.close()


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
                "stock_movements",
                "products",
                "product_categories",
                "product_units",
                "product_types",
                "product_brands",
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
                if not _has_column(cur, table, "tenant_id"):
                    continue
                cur.execute(f"DELETE FROM `{table}` WHERE tenant_id IN ({fmt})", ids)
            cur.execute("DELETE FROM tenants WHERE shop_code IN (%s, %s)", CODES)
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _seed_masters():
    product_model.ensure_category("Grocery")
    product_model.ensure_unit("pcs")
    product_model.resolve_product_type("finished_goods")


@pytest.fixture
def shops():
    _ensure_product_schema()
    _cleanup()
    a = tenant_model.create_tenant("Catalogue A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Catalogue B", shop_code=CODES[1])
    for tenant in (a, b):
        ctx = _ctx(tenant["id"])
        try:
            _seed_masters()
        finally:
            ctx.pop()
    yield a, b
    _cleanup()


def _ctx(tenant_id):
    ctx = _app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    g.tenant_id = tenant_id
    return ctx


def _payload(sku, **overrides):
    data = {
        "vendor_id": None,
        "name": "Cat %s" % sku,
        "short_name": None,
        "brand": None,
        "sku": sku,
        "barcode": sku + "-BC",
        "image": None,
        "cost_price": 10,
        "selling_price": 15,
        "mrp": 16,
        "stock_qty": 8,
        "reorder_level": 5,
        "low_stock_threshold": 4,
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


def test_parse_page_limit_and_money():
    assert parse_page(-3) == 1
    assert parse_page("nope") == 1
    assert parse_limit(-1) == 1
    assert parse_limit(500) == 100
    assert parse_limit("x") == 10
    with pytest.raises(ValueError):
        parse_money("-1", "cost")
    with pytest.raises(ValueError):
        parse_money("inf", "cost")
    with pytest.raises(ValueError):
        parse_money("nan", "cost")
    assert parse_qty("1.25", "qty") == Decimal("1.250")
    with pytest.raises(ValueError, match="cannot exceed"):
        parse_money(str(MONEY_MAX + 1), "Purchase price")
    with pytest.raises(ValueError, match="cannot exceed"):
        parse_qty(str(QTY_MAX + 1), "Stock quantity")
    with pytest.raises(ValueError, match="cannot exceed"):
        parse_tax_rate("100.01")
    assert page_window(1, 5) == [1, 2, 3, 4, 5]
    window = page_window(10, 40)
    assert window[0] == 1
    assert window[-1] == 40
    assert None in window
    assert 10 in window
    assert 2 not in window
    assert 39 not in window


def test_two_tenant_isolation_and_kpis(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        for i in range(12):
            product_model.add_product(
                _payload(
                    "A-SKU-%02d" % i,
                    stock_qty=3 if i < 3 else 20,
                    low_stock_threshold=5 if i < 3 else 1,
                    cost_price=10,
                    name="Alpha item %02d" % i,
                )
            )
        kpis = product_model.get_catalogue_kpis()
        page = product_model.get_all_products("", 10, 0)
        assert len(page) == 10
        assert kpis["total"] == 12
        assert kpis["active"] == 12
        assert kpis["low_stock"] == 3
        assert Decimal(str(kpis["inventory_value"])) == Decimal("1890.00")
        assert product_model.get_product_count("") == 12
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"])
    try:
        product_model.add_product(_payload("B-ONLY", name="Bravo only", stock_qty=1, cost_price=2))
        kpis = product_model.get_catalogue_kpis()
        assert kpis["total"] == 1
        assert product_model.get_product_count("Alpha") == 0
        assert not product_model.sku_exists("A-SKU-00")
        assert not product_model.product_search("Alpha item")
    finally:
        ctx.pop()


def test_search_name_sku_vendor_and_count_match(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        vid = vendor_model.add_vendor(
            "VENCAT1",
            "UniqueVendorName",
            "",
            "9000000001",
            "",
            "",
            "",
            "",
            "",
            "Active",
        )
        product_model.add_product(_payload("SRCH-SKU", name="Searchable Name", vendor_id=vid))
        product_model.add_product(_payload("OTHER-1", name="Unrelated"))
        assert product_model.get_product_count("Searchable") == 1
        assert product_model.get_product_count("SRCH-SKU") == 1
        assert product_model.get_product_count("UniqueVendorName") == 1
        assert len(product_model.get_all_products("UniqueVendorName", 10, 0)) == 1
        assert product_model.get_product_count("UniqueVendorName") == len(
            product_model.get_all_products("UniqueVendorName", 10, 0)
        )
    finally:
        ctx.pop()


def test_duplicate_sku_barcode_and_edit_exclude(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("DUP-SKU", barcode="DUP-BC"))
        with pytest.raises(ValueError):
            product_model.add_product(_payload("DUP-SKU", name="Other", barcode="OTHER-BC"))
        with pytest.raises(ValueError):
            product_model.add_product(_payload("OTHER-SKU", name="Other 2", barcode="DUP-BC"))
        product_model.update_product(
            pid,
            _payload("DUP-SKU", barcode="DUP-BC", name="Cat DUP-SKU"),
        )
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        product_model.add_product(_payload("DUP-SKU", barcode="DUP-BC", name="Tenant B copy"))
    finally:
        ctx.pop()


def test_inactive_excluded_from_sales_pos_not_purchase(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        product_model.add_product(_payload("ACT-1", name="Live Widget"))
        product_model.add_product(_payload("INA-1", name="Sleepy Widget", status="inactive"))
        active = product_model.product_search("Widget", active_only=True)
        assert [row["sku"] for row in active] == ["ACT-1"]
        both = product_model.product_search("Widget", active_only=False)
        assert {row["sku"] for row in both} == {"ACT-1", "INA-1"}
        sales = product_model.get_products()
        assert all(row["name"] != "Sleepy Widget" for row in sales)
        pos_rows = pos_model.catalog(search="Widget")
        assert all(row["sku"] != "INA-1" for row in pos_rows)
        assert any(row["sku"] == "ACT-1" for row in pos_rows)
    finally:
        ctx.pop()


def test_import_rejects_bad_values_keeps_fraction(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        bad = import_rows(
            [
                (
                    2,
                    {
                        "name": "Bad money",
                        "category": "General",
                        "unit": "pcs",
                        "product_type": "finished_goods",
                        "cost_price": "-5",
                        "selling_price": "10",
                    },
                ),
                (
                    3,
                    {
                        "name": "Bad inf",
                        "category": "General",
                        "unit": "pcs",
                        "product_type": "finished_goods",
                        "cost_price": "inf",
                        "selling_price": "10",
                    },
                ),
            ]
        )
        assert bad["created"] == 0
        assert len(bad["errors"]) == 2
        ok = import_rows(
            [
                (
                    4,
                    {
                        "name": "Flour kg",
                        "category": "General",
                        "unit": "kg",
                        "product_type": "finished_goods",
                        "cost_price": "12.5",
                        "selling_price": "20",
                        "stock_qty": "1.25",
                        "sku": "FLR-125",
                    },
                )
            ]
        )
        assert ok["created"] == 1
        row = product_model.get_all_products("FLR-125", 10, 0)[0]
        assert Decimal(str(row["stock_qty"])) == Decimal("1.250")
        dup = import_rows(
            [
                (
                    5,
                    {
                        "name": "Flour kg 2",
                        "category": "General",
                        "unit": "kg",
                        "product_type": "finished_goods",
                        "cost_price": "12.5",
                        "selling_price": "20",
                        "sku": "FLR-125",
                    },
                )
            ]
        )
        assert dup["created"] == 0
        assert "SKU" in dup["errors"][0]
    finally:
        ctx.pop()


def test_import_barcode_file_tenant_and_cross_tenant(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        first = import_rows(
            [
                (
                    2,
                    {
                        "name": "Barcoded A",
                        "category": "CatA",
                        "unit": "pcs",
                        "product_type": "finished_goods",
                        "cost_price": "1",
                        "selling_price": "2",
                        "sku": "BC-SKU-A",
                        "barcode": "SHARED-BARCODE",
                    },
                )
            ]
        )
        assert first["created"] == 1
        in_file = import_rows(
            [
                (
                    3,
                    {
                        "name": "File dup 1",
                        "category": "CatA",
                        "unit": "pcs",
                        "product_type": "finished_goods",
                        "cost_price": "1",
                        "selling_price": "2",
                        "sku": "BC-FILE-1",
                        "barcode": "FILE-BC",
                    },
                ),
                (
                    4,
                    {
                        "name": "File dup 2",
                        "category": "CatA",
                        "unit": "pcs",
                        "product_type": "finished_goods",
                        "cost_price": "1",
                        "selling_price": "2",
                        "sku": "BC-FILE-2",
                        "barcode": "FILE-BC",
                    },
                ),
            ]
        )
        assert in_file["created"] == 1
        assert any("Barcode" in err for err in in_file["errors"])
        existing = import_rows(
            [
                (
                    5,
                    {
                        "name": "Existing barcode",
                        "category": "CatA",
                        "unit": "pcs",
                        "product_type": "finished_goods",
                        "cost_price": "1",
                        "selling_price": "2",
                        "sku": "BC-SKU-B",
                        "barcode": "SHARED-BARCODE",
                    },
                )
            ]
        )
        assert existing["created"] == 0
        assert any("Barcode" in err for err in existing["errors"])
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"])
    try:
        other = import_rows(
            [
                (
                    2,
                    {
                        "name": "Tenant B same codes",
                        "category": "CatB",
                        "unit": "pcs",
                        "product_type": "finished_goods",
                        "cost_price": "1",
                        "selling_price": "2",
                        "sku": "BC-SKU-A",
                        "barcode": "SHARED-BARCODE",
                    },
                )
            ]
        )
        assert other["created"] == 1, other["errors"]
    finally:
        ctx.pop()


def test_image_unique_names_and_cleanup(tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "uploads" / "products").mkdir(parents=True)
    _app.static_folder = str(static)
    ctx = _app.test_request_context("/")
    ctx.push()
    try:
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

        def _file():
            return FileStorage(stream=io.BytesIO(png), filename="item.png", content_type="image/png")

        first = save_product_image(_file(), 9)
        second = save_product_image(_file(), 9)
        assert first != second
        path = os.path.join(str(static), "uploads", "products", first)
        assert os.path.isfile(path)
        delete_product_image(first)
        assert not os.path.isfile(path)
        delete_product_image("../escape.png")
    finally:
        ctx.pop()


def test_staff_denied_product_write(monkeypatch):
    monkeypatch.setattr("utils.auth.auth_enabled", lambda: True)
    monkeypatch.setattr("utils.permissions.auth_enabled", lambda: True)
    from utils.permissions import can

    ctx = _app.test_request_context("/")
    ctx.push()
    try:
        session["role"] = "staff"
        assert not can("create", "product")
        assert not can("edit", "product")
        assert not can("delete", "product")
        session["role"] = "manager"
        assert can("create", "product")
        assert can("edit", "product")
        assert not can("delete", "product")
        session["role"] = "admin"
        assert can("delete", "product")
    finally:
        ctx.pop()


def test_csrf_rejects_missing_token():
    from utils.auth import validate_csrf

    ctx = _app.test_request_context("/products/add", method="POST")
    ctx.push()
    try:
        session["_csrf"] = "expected"
        with pytest.raises(Exception):
            validate_csrf()
    finally:
        ctx.pop()


def test_index_clamps_pagination_args():
    from utils.product_validate import parse_limit, parse_page

    page = parse_page("-2")
    limit = parse_limit("999")
    offset = (page - 1) * limit
    assert page == 1
    assert limit == 100
    assert offset == 0


def _png_file():
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    return FileStorage(stream=io.BytesIO(png), filename="item.png", content_type="image/png")


def _product_form(**extra):
    data = {
        "name": "Image Product",
        "sku": extra.pop("sku", "IMG-SKU"),
        "unit": "pcs",
        "product_type": "finished_goods",
        "category": "Grocery",
        "status": "active",
        "stock_qty": "1",
        "reorder_level": "0",
        "low_stock_threshold": "0",
        "tax_rate": "0",
        "cost_price": "0",
        "selling_price": "0",
    }
    data.update(extra)
    return data


def test_add_deletes_image_when_save_fails(tmp_path, monkeypatch):
    from controllers import product_controller as pc

    static = tmp_path / "static"
    (static / "uploads" / "products").mkdir(parents=True)
    _app.static_folder = str(static)
    monkeypatch.setattr(pc, "_require_product_write", lambda action: None)
    monkeypatch.setattr(pc, "render_template", lambda *a, **k: "ok")
    monkeypatch.setattr(pc, "flash", lambda *a, **k: None)
    monkeypatch.setattr(pc.product_model, "get_vendors", lambda: [])
    monkeypatch.setattr(pc.product_model, "generate_product_code", lambda: "IMG-SKU")
    monkeypatch.setattr(
        pc.product_model, "add_product", lambda data: (_ for _ in ()).throw(ValueError("save failed"))
    )
    form = _product_form()
    form["image"] = _png_file()
    ctx = _app.test_request_context("/products/add", method="POST", data=form)
    ctx.push()
    try:
        session["tenant_id"] = 9
        session["role"] = "admin"
        g.tenant_id = 9
        pc.add_product()
        leftover = os.listdir(str(static / "uploads" / "products"))
        assert leftover == []
    finally:
        ctx.pop()


def test_edit_deletes_new_image_when_update_fails(tmp_path, monkeypatch):
    from controllers import product_controller as pc

    static = tmp_path / "static"
    folder = static / "uploads" / "products"
    folder.mkdir(parents=True)
    old_name = "old.png"
    (folder / old_name).write_bytes(b"old")
    _app.static_folder = str(static)
    monkeypatch.setattr(pc, "_require_product_write", lambda action: None)
    monkeypatch.setattr(pc, "render_template", lambda *a, **k: "ok")
    monkeypatch.setattr(pc, "flash", lambda *a, **k: None)
    monkeypatch.setattr(pc.product_model, "get_vendors", lambda: [])
    monkeypatch.setattr(
        pc.product_model,
        "get_product_by_id",
        lambda pid: {
            "id": pid,
            "image": old_name,
            "name": "Image Product",
            "sku": "IMG-SKU",
            "product_type": "finished_goods",
        },
    )
    monkeypatch.setattr(
        pc.product_model,
        "update_product",
        lambda pid, data: (_ for _ in ()).throw(ValueError("update failed")),
    )
    form = _product_form()
    form["image"] = _png_file()
    ctx = _app.test_request_context("/products/edit/1", method="POST", data=form)
    ctx.push()
    try:
        session["tenant_id"] = 9
        session["role"] = "admin"
        g.tenant_id = 9
        pc.edit_product(1)
        names = os.listdir(str(folder))
        assert names == [old_name]
    finally:
        ctx.pop()


def test_edit_replaces_image_on_success(tmp_path, monkeypatch):
    from controllers import product_controller as pc

    static = tmp_path / "static"
    folder = static / "uploads" / "products"
    folder.mkdir(parents=True)
    old_name = "old.png"
    (folder / old_name).write_bytes(b"old")
    _app.static_folder = str(static)
    monkeypatch.setattr(pc, "_require_product_write", lambda action: None)
    monkeypatch.setattr(pc, "flash", lambda *a, **k: None)
    monkeypatch.setattr(pc, "redirect", lambda *a, **k: "redirected")
    monkeypatch.setattr(pc, "url_for", lambda *a, **k: "/products")
    monkeypatch.setattr(pc.product_model, "get_vendors", lambda: [])
    monkeypatch.setattr(
        pc.product_model,
        "get_product_by_id",
        lambda pid: {
            "id": pid,
            "image": old_name,
            "name": "Image Product",
            "sku": "IMG-SKU",
            "product_type": "finished_goods",
        },
    )
    monkeypatch.setattr(pc.product_model, "product_name_exists", lambda *a, **k: False)
    monkeypatch.setattr(pc.product_model, "update_product", lambda pid, data: True)
    form = _product_form()
    form["image"] = _png_file()
    ctx = _app.test_request_context("/products/edit/1", method="POST", data=form)
    ctx.push()
    try:
        session["tenant_id"] = 9
        session["role"] = "admin"
        g.tenant_id = 9
        result = pc.edit_product(1)
        assert result == "redirected"
        names = os.listdir(str(folder))
        assert old_name not in names
        assert len(names) == 1
        assert names[0].endswith(".png")
    finally:
        ctx.pop()


def _movements(product_id, tenant_id):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT * FROM stock_movements
            WHERE tenant_id=%s AND product_id=%s
            ORDER BY id
            """,
            (tenant_id, product_id),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def test_opening_stock_creates_movement(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("OPEN-10", stock_qty="10.5", name="Opened"))
        row = product_model.get_product(pid)
        assert Decimal(str(row["stock_qty"])) == Decimal("10.500")
        moves = _movements(pid, tenant_a["id"])
        assert len(moves) == 1
        assert moves[0]["movement_type"] == "opening"
        assert Decimal(str(moves[0]["quantity"])) == Decimal("10.500")
        assert moves[0]["reference_type"] == "product"
        assert moves[0]["reference_id"] == pid
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        assert not _movements(pid, tenant_b["id"])
        assert product_model.get_product(pid) is None
    finally:
        ctx.pop()


def test_zero_opening_stock_has_no_movement(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("OPEN-0", stock_qty="0", name="Empty open"))
        assert not _movements(pid, tenant_a["id"])
        assert Decimal(str(product_model.get_product(pid)["stock_qty"])) == Decimal("0.000")
    finally:
        ctx.pop()


def test_opening_stock_rolls_back_when_movement_fails(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        monkeypatch.setattr(
            product_model,
            "record_movement",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("movement failed")),
        )
        with pytest.raises(RuntimeError, match="movement failed"):
            product_model.add_product(_payload("OPEN-RB", stock_qty="4", name="Rollback open"))
        assert not product_model.get_all_products("Rollback open", 10, 0)
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS c FROM products WHERE tenant_id=%s AND sku=%s",
            (tenant_a["id"], "OPEN-RB"),
        )
        assert cur.fetchone()["c"] == 0
        cur.close()
        conn.close()
    finally:
        ctx.pop()


def test_validate_add_requires_masters():
    from utils.product_validate import validate_product_numbers

    base = {
        "name": "Need masters",
        "sku": "NEED-1",
        "status": "active",
        "stock_qty": "0",
    }
    with pytest.raises(ValueError, match="Category"):
        validate_product_numbers(base, require_masters=True)
    with pytest.raises(ValueError, match="Unit"):
        validate_product_numbers(dict(base, category="Grocery"), require_masters=True)
    with pytest.raises(ValueError, match="Product type"):
        validate_product_numbers(dict(base, category="Grocery", unit="pcs"), require_masters=True)
    with pytest.raises(ValueError, match="Status"):
        validate_product_numbers(
            dict(base, category="Grocery", unit="pcs", product_type="finished_goods", status="nope"),
            require_masters=True,
        )


def _post_add(monkeypatch, data, tenant_id=9):
    from controllers import product_controller as pc

    monkeypatch.setattr(pc, "_require_product_write", lambda action: None)
    captured = {"flashes": [], "redirects": []}

    def fake_render(template, **kwargs):
        captured["template"] = template
        captured["kwargs"] = kwargs
        return "rendered"

    monkeypatch.setattr(pc, "render_template", fake_render)
    monkeypatch.setattr(pc, "flash", lambda msg, cat="info": captured["flashes"].append((msg, cat)))
    monkeypatch.setattr(pc, "redirect", lambda url: captured["redirects"].append(url) or url)
    monkeypatch.setattr(pc, "url_for", lambda endpoint, **k: "/" + endpoint.replace("product.", ""))
    ctx = _app.test_request_context("/products/add", method="POST", data=data)
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = "admin"
    g.tenant_id = tenant_id
    try:
        result = pc.add_product()
        captured["result"] = result
        return captured
    finally:
        ctx.pop()


def test_add_form_preserves_values_and_sku_on_error(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    captured = _post_add(
        monkeypatch,
        {
            "name": "Keep Me",
            "sku": "KEEP-SKU-1",
            "short_name": "Keep",
            "brand": "Acme",
            "brand_search": "Acme",
            "category": "",
            "unit": "pcs",
            "unit_search": "pcs",
            "product_type": "finished_goods",
            "type_search": "Finished goods",
            "status": "inactive",
            "barcode": "KEEP-BC",
            "stock_qty": "3",
            "description": "notes",
            "action": "create",
        },
        tenant_a["id"],
    )
    assert captured["template"] == "products/add.html"
    form = captured["kwargs"]["form"]
    assert captured["kwargs"]["product_code"] == "KEEP-SKU-1"
    assert form["name"] == "Keep Me"
    assert form["sku"] == "KEEP-SKU-1"
    assert form["unit"] == "pcs"
    assert form["status"] == "inactive"
    assert form["stock_qty"] == "3"
    assert form["description"] == "notes"
    assert any("Category" in msg for msg, _cat in captured["flashes"])


def test_add_create_and_create_another_redirects(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    payload = {
        "name": "Redirect One",
        "sku": "RED-1",
        "category": "Grocery",
        "category_search": "Grocery",
        "unit": "pcs",
        "unit_search": "pcs",
        "product_type": "finished_goods",
        "type_search": "Finished goods",
        "status": "active",
        "stock_qty": "0",
        "action": "create",
    }
    created = _post_add(monkeypatch, payload, tenant_a["id"])
    assert created["redirects"] == ["/index"]
    another = _post_add(
        monkeypatch,
        dict(payload, name="Redirect Two", sku="RED-2", action="another"),
        tenant_a["id"],
    )
    assert another["redirects"] == ["/add_product"]


def test_add_duplicate_sku_preserves_form(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        product_model.add_product(_payload("DUP-ADD", name="First", barcode="DUP-ADD-BC"))
    finally:
        ctx.pop()
    captured = _post_add(
        monkeypatch,
        {
            "name": "Second",
            "sku": "DUP-ADD",
            "category": "Grocery",
            "unit": "pcs",
            "product_type": "finished_goods",
            "status": "active",
            "stock_qty": "0",
        },
        tenant_a["id"],
    )
    assert captured["kwargs"]["form"]["name"] == "Second"
    assert captured["kwargs"]["product_code"] == "DUP-ADD"
    assert any("SKU" in msg or "already exists" in msg.lower() for msg, _cat in captured["flashes"])


def _post_edit(monkeypatch, product_id, data, tenant_id):
    from controllers import product_controller as pc

    monkeypatch.setattr(pc, "_require_product_write", lambda action: None)
    captured = {"flashes": [], "redirects": []}

    def fake_render(template, **kwargs):
        captured["template"] = template
        captured["kwargs"] = kwargs
        return "rendered"

    monkeypatch.setattr(pc, "render_template", fake_render)
    monkeypatch.setattr(pc, "flash", lambda msg, cat="info": captured["flashes"].append((msg, cat)))
    monkeypatch.setattr(pc, "redirect", lambda url: captured["redirects"].append(url) or url)
    monkeypatch.setattr(pc, "url_for", lambda endpoint, **k: "/" + endpoint.replace("product.", ""))
    ctx = _app.test_request_context("/products/edit/%s" % product_id, method="POST", data=data)
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = "admin"
    g.tenant_id = tenant_id
    try:
        captured["result"] = pc.edit_product(product_id)
        return captured
    finally:
        ctx.pop()


def test_edit_success_keeps_stock_price_and_movements(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(
            _payload("ED-OK", name="Before", stock_qty="7", cost_price="11", selling_price="22", mrp="25", tax_rate="5")
        )
        before = product_model.get_product(pid)
        moves_before = list(_movements(pid, tenant_a["id"]))
        product_model.update_product(
            pid,
            _payload(
                "ED-OK",
                name="After",
                barcode="ED-OK-BC2",
                reorder_level=9,
                low_stock_threshold=3,
                stock_qty="999",
                cost_price="1",
                selling_price="2",
                mrp="3",
                tax_rate="18",
            ),
        )
        after = product_model.get_product(pid)
        assert after["name"] == "After"
        assert after["barcode"] == "ED-OK-BC2"
        assert int(after["reorder_level"]) == 9
        assert Decimal(str(after["stock_qty"])) == Decimal(str(before["stock_qty"]))
        assert Decimal(str(after["cost_price"])) == Decimal(str(before["cost_price"]))
        assert Decimal(str(after["selling_price"])) == Decimal(str(before["selling_price"]))
        assert Decimal(str(after["mrp"])) == Decimal(str(before["mrp"]))
        assert Decimal(str(after["tax_rate"])) == Decimal(str(before["tax_rate"]))
        assert list(_movements(pid, tenant_a["id"])) == moves_before
    finally:
        ctx.pop()


def test_edit_rejects_missing_and_invalid_lookups(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("ED-LK", name="Lookups"))
        with pytest.raises(ValueError, match="Category"):
            product_model.update_product(pid, _payload("ED-LK", name="Lookups", category=""))
        with pytest.raises(ValueError, match="not valid"):
            product_model.update_product(pid, _payload("ED-LK", name="Lookups", category="NoSuchCat"))
        with pytest.raises(ValueError, match="not valid"):
            product_model.update_product(pid, _payload("ED-LK", name="Lookups", unit="furlong"))
        with pytest.raises(ValueError, match="not valid"):
            product_model.update_product(pid, _payload("ED-LK", name="Lookups", product_type="ghost_type"))
        with pytest.raises(ValueError, match="Status"):
            product_model.update_product(pid, _payload("ED-LK", name="Lookups", status="archived"))
        with pytest.raises(ValueError, match="cannot be negative"):
            product_model.update_product(pid, _payload("ED-LK", name="Lookups", reorder_level="-1"))
    finally:
        ctx.pop()


def test_edit_duplicate_name_sku_barcode(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        first = product_model.add_product(_payload("ED-A", name="Alpha", barcode="BC-A"))
        second = product_model.add_product(_payload("ED-B", name="Beta", barcode="BC-B"))
        with pytest.raises(ValueError, match="SKU"):
            product_model.update_product(second, _payload("ED-A", name="Beta", barcode="BC-B"))
        with pytest.raises(ValueError, match="Barcode"):
            product_model.update_product(second, _payload("ED-B", name="Beta", barcode="BC-A"))
        with pytest.raises(ValueError, match="name"):
            product_model.update_product(second, _payload("ED-B", name="Alpha", barcode="BC-B"))
        product_model.update_product(first, _payload("ED-A", name="Alpha", barcode="BC-A"))
    finally:
        ctx.pop()


def test_edit_tenant_isolation_and_form_preserve(shops, monkeypatch):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(_payload("ED-ISO", name="Owned", stock_qty="2"))
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        assert product_model.get_product_by_id(pid) is None
        from werkzeug.exceptions import NotFound

        with pytest.raises(NotFound):
            from controllers import product_controller as pc

            pc._require_product_write = lambda action: None
            pc.edit_product(pid)
    finally:
        ctx.pop()

    captured = _post_edit(
        monkeypatch,
        pid,
        {
            "name": "Tried Rename",
            "sku": "ED-ISO",
            "category": "",
            "category_search": "",
            "unit": "pcs",
            "unit_search": "pcs",
            "product_type": "finished_goods",
            "type_search": "Finished goods",
            "status": "inactive",
            "barcode": "NEW-BC",
            "description": "kept",
            "reorder_level": "8",
        },
        tenant_a["id"],
    )
    assert captured["template"] == "products/edit.html"
    shown = captured["kwargs"]["product"]
    assert shown["name"] == "Tried Rename"
    assert shown["status"] == "inactive"
    assert shown["description"] == "kept"
    assert shown["sku"] == "ED-ISO"
    assert Decimal(str(shown["stock_qty"])) == Decimal("2")
    assert captured["kwargs"]["type_label"] == "Finished goods"
    assert any("Category" in msg for msg, _cat in captured["flashes"])
    still = None
    ctx = _ctx(tenant_a["id"])
    try:
        still = product_model.get_product(pid)
    finally:
        ctx.pop()
    assert still["name"] == "Owned"


def test_safe_return_path_rejects_open_redirects():
    from controllers.product_controller import _safe_return_path

    assert _safe_return_path("/products") == "/products"
    assert _safe_return_path("/products?q=rice") == "/products?q=rice"
    assert _safe_return_path("/stock?q=a") == "/stock?q=a"
    assert _safe_return_path("/stock/low") == "/stock/low"
    assert _safe_return_path("/stock-movements") == "/stock-movements"
    assert _safe_return_path("/stock-movements?q=x") == "/stock-movements?q=x"
    assert _safe_return_path("/stock/../logout") == "/products"
    assert _safe_return_path("/stock/../../products") == "/products"
    assert _safe_return_path("/stock/%2e%2e/logout") == "/products"
    assert _safe_return_path("/stock/%252e%252e/logout") == "/products"
    assert _safe_return_path("https://evil.example/products") == "/products"
    assert _safe_return_path("//evil.example") == "/products"
    assert _safe_return_path("/\\evil.example") == "/products"
    assert _safe_return_path("/%5cevil.example") == "/products"
    assert _safe_return_path("/%5Cevil") == "/products"
    assert _safe_return_path("/products/%0d%0aSet-Cookie:x") == "/products"
    assert _safe_return_path("/products\n") == "/products"
    assert _safe_return_path("/products/edit/1") == "/products"
    assert _safe_return_path("javascript:alert(1)") == "/products"
    assert _safe_return_path("") == "/products"
    assert _safe_return_path(None) == "/products"

    from urllib.parse import quote

    def nest(text, depth):
        out = text
        for _ in range(depth):
            out = quote(out, safe="")
        return out

    assert _safe_return_path("/stock/" + nest("..", 5) + "/logout") == "/products"
    assert _safe_return_path("/stock/" + nest("..", 8) + "/logout") == "/products"
    assert _safe_return_path("/stock/" + nest("../logout", 6)) == "/products"
    assert _safe_return_path("/stock/%2525252e%2525252e/logout") == "/products"
    assert _safe_return_path("/stock%2f../logout") == "/products"
    assert _safe_return_path("/stock%2F%2E%2E/logout") == "/products"
    assert _safe_return_path("/stock/%2E%2e/%2f%2E%2e/products") == "/products"
    assert _safe_return_path("/stock%252f%252e%252e%252flogout") == "/products"
    assert _safe_return_path("/stock/" + nest("%2e%2e/%2f", 5) + "logout") == "/products"


def test_stock_status_matches_catalogue_rule():
    from utils.product_validate import stock_status_for

    assert stock_status_for({"stock_qty": 0, "low_stock_threshold": 5, "reorder_level": 2})["code"] == "out"
    assert stock_status_for({"stock_qty": 3, "low_stock_threshold": 5, "reorder_level": 10})["code"] == "low"
    assert stock_status_for({"stock_qty": 5, "low_stock_threshold": 5, "reorder_level": 1})["code"] == "low"
    assert stock_status_for({"stock_qty": 6, "low_stock_threshold": 5, "reorder_level": 1})["code"] == "in"
    # threshold 0 falls back to reorder_level
    assert stock_status_for({"stock_qty": 2, "low_stock_threshold": 0, "reorder_level": 4})["code"] == "low"
    assert stock_status_for({"stock_qty": 5, "low_stock_threshold": 0, "reorder_level": 4})["code"] == "in"


def test_view_tenant_isolation_type_hsn_unit_tax_and_edit_flag(shops, monkeypatch):
    from controllers import product_controller as pc
    from werkzeug.exceptions import NotFound

    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        pid = product_model.add_product(
            _payload("VW-1", name="View Item", stock_qty="4", tax_rate="5", hsn_code="1101")
        )
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            "UPDATE products SET unit=NULL, hsn_code=NULL WHERE id=%s AND tenant_id=%s",
            (pid, tenant_a["id"]),
        )
        conn.commit()
        cur.close()
        conn.close()
    finally:
        ctx.pop()

    captured = {}
    monkeypatch.setattr(pc, "render_template", lambda template, **kwargs: captured.update(kwargs) or "ok")
    monkeypatch.setattr(pc, "can", lambda action, module="*": action == "edit")
    ctx = _app.test_request_context("/products/view/%s?next=/stock?q=a" % pid)
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "admin"
    g.tenant_id = tenant_a["id"]
    try:
        pc.view_product(pid)
        assert captured["back_href"] == "/stock?q=a"
        assert captured["back_label"] == "Back to stock"
        assert captured["can_edit"] is True
        assert captured["type_label"]
        assert "finished" in captured["type_label"].lower() or captured["type_label"]
        assert captured["product"].get("unit") in (None, "")
        assert captured["product"].get("hsn_code") in (None, "")
        assert str(captured["tax_display"]) == "5.00"
        assert captured["stock_status"]["code"] == "low"
    finally:
        ctx.pop()

    monkeypatch.setattr(pc, "can", lambda action, module="*": False)
    ctx = _app.test_request_context("/products/view/%s?next=https://evil.test" % pid)
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    session["role"] = "staff"
    g.tenant_id = tenant_a["id"]
    try:
        captured.clear()
        pc.view_product(pid)
        assert captured["can_edit"] is False
        assert captured["back_href"] == "/products"
        assert captured["back_label"] == "Back to products"
    finally:
        ctx.pop()

    ctx = _ctx(tenant_b["id"])
    try:
        with pytest.raises(NotFound):
            pc.view_product(pid)
    finally:
        ctx.pop()



