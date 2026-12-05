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
from utils.product_validate import parse_limit, parse_money, parse_page, parse_qty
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


@pytest.fixture
def shops():
    _ensure_product_schema()
    _cleanup()
    a = tenant_model.create_tenant("Catalogue A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Catalogue B", shop_code=CODES[1])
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
        "category": None,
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
