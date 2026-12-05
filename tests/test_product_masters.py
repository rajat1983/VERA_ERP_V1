import threading
import time

import pytest
from flask import Flask, g, session

from db import get_db_connection
from models import product_model, tenant_model
from utils.schema import (
    _drop_index,
    _index_exists,
    _single_column_unique_index_names,
    ensure_product_category_uniques,
    ensure_schema,
)
from utils.test_db import assert_test_database


CODES = ("PMA1", "PMA2")
_app = Flask(__name__)
_app.secret_key = "test-product-masters"


def _conn():
    return get_db_connection()


def _ensure_brands_table():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS product_brands (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                name VARCHAR(80) NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_product_brands_tenant_name (tenant_id, name),
                KEY idx_product_brands_tenant (tenant_id)
            )
            """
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
        "name": "PM %s" % sku,
        "short_name": None,
        "brand": None,
        "sku": sku,
        "barcode": sku + "-BC",
        "image": None,
        "cost_price": 8,
        "selling_price": 20,
        "mrp": 22,
        "stock_qty": 0,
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


@pytest.fixture
def shops():
    ensure_schema()
    _ensure_brands_table()
    _cleanup()
    a = tenant_model.create_tenant("Masters A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Masters B", shop_code=CODES[1])
    for tenant in (a, b):
        ctx = _ctx(tenant["id"])
        try:
            product_model.ensure_unit("pcs")
            product_model.resolve_product_type("finished_goods")
            product_model.resolve_product_type("raw_material")
            product_model.resolve_product_type("service")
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


def test_brand_and_unit_are_tenant_scoped(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    brand = "Brand %s" % stamp
    unit = "strip-%s" % stamp
    ctx = _ctx(tenant_a["id"])
    try:
        saved = product_model.add_brand(brand)
        product_model.add_unit(unit)
        names = [row["name"] for row in product_model.list_brands()]
        units = [row["name"] for row in product_model.list_units()]
        assert saved["name"] == brand
        assert brand in names
        assert unit in units
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        assert brand not in [row["name"] for row in product_model.list_brands()]
        assert unit not in [row["name"] for row in product_model.list_units()]
        product_model.add_brand(brand)
        assert brand in [row["name"] for row in product_model.list_brands()]
    finally:
        ctx.pop()


def test_duplicate_brand_same_shop(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        name = "DupBrand %s" % str(int(time.time()))[-5:]
        product_model.add_brand(name)
        with pytest.raises(ValueError):
            product_model.add_brand(name)
    finally:
        ctx.pop()


def test_category_unique_index_is_tenant_scoped(shops):
    conn = _conn()
    cur = conn.cursor()
    try:
        report = ensure_product_category_uniques(cur)
        conn.commit()
        assert report["status"] == "present"
        assert report["index_present"] is True
        cur.execute(
            """
            SELECT INDEX_NAME, NON_UNIQUE, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) AS cols
            FROM information_schema.STATISTICS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='product_categories'
            GROUP BY INDEX_NAME, NON_UNIQUE
            """
        )
        indexes = {row["INDEX_NAME"]: row for row in cur.fetchall()}
        tenant_idx = indexes.get("uq_product_categories_tenant_name")
        assert tenant_idx
        assert int(tenant_idx["NON_UNIQUE"]) == 0
        assert tenant_idx["cols"].replace(" ", "") == "tenant_id,name"
        for row in indexes.values():
            if int(row["NON_UNIQUE"]) == 0 and row["INDEX_NAME"] != "PRIMARY":
                cols = (row["cols"] or "").replace(" ", "")
                assert cols != "name"
    finally:
        cur.close()
        conn.close()


def test_same_category_name_two_tenants_and_same_tenant_duplicate(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        saved = product_model.add_category("Shared Grocery")
        with pytest.raises(ValueError, match="already exists"):
            product_model.add_category("shared grocery")
        with pytest.raises(ValueError, match="already exists"):
            product_model.add_category("Shared Grocery")
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        other = product_model.add_category("Shared Grocery")
        assert other["name"] == "Shared Grocery"
        assert other["id"] != saved["id"]
    finally:
        ctx.pop()


def test_category_update_and_delete_are_tenant_scoped(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    ctx = _ctx(tenant_a["id"])
    try:
        cat_a = product_model.add_category("Dairy %s" % stamp)
        product_model.add_product(_payload("CA%s" % stamp, category="Dairy %s" % stamp))
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        cat_b = product_model.add_category("Dairy %s" % stamp)
        pid_b = product_model.add_product(_payload("CB%s" % stamp, category="Dairy %s" % stamp))
    finally:
        ctx.pop()
    ctx = _ctx(tenant_a["id"])
    try:
        product_model.update_category(cat_a["id"], "Dairy Renamed %s" % stamp)
        with pytest.raises(ValueError, match="products use"):
            product_model.delete_category(cat_a["id"])
        products = product_model.search_categories("Dairy Renamed %s" % stamp)
        assert any(row["id"] == cat_a["id"] for row in products)
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT category FROM products WHERE tenant_id=%s AND sku=%s",
            (tenant_a["id"], "CA%s" % stamp),
        )
        assert cur.fetchone()["category"] == "Dairy Renamed %s" % stamp
        cur.close()
        conn.close()
        with pytest.raises(ValueError, match="not found"):
            product_model.update_category(cat_b["id"], "Hijack")
        with pytest.raises(ValueError, match="not found"):
            product_model.delete_category(cat_b["id"])
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        still = product_model.get_category(cat_b["id"])
        assert still["name"] == "Dairy %s" % stamp
        conn = _conn()
        cur = conn.cursor()
        cur.execute("SELECT category FROM products WHERE id=%s", (pid_b,))
        assert cur.fetchone()["category"] == "Dairy %s" % stamp
        cur.close()
        conn.close()
    finally:
        ctx.pop()


def test_unit_and_brand_update_propagation_is_tenant_scoped(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    unit_name = "jar-%s" % stamp
    brand_name = "Acme %s" % stamp
    ctx = _ctx(tenant_a["id"])
    try:
        unit_a = product_model.add_unit(unit_name)
        brand_a = product_model.add_brand(brand_name)
        product_model.add_product(_payload("UA%s" % stamp, unit=unit_name, brand=brand_name, category="Grocery"))
        product_model.ensure_category("Grocery")
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        unit_b = product_model.add_unit(unit_name)
        brand_b = product_model.add_brand(brand_name)
        pid_b = product_model.add_product(
            _payload("UB%s" % stamp, unit=unit_name, brand=brand_name, category="Grocery")
        )
        product_model.ensure_category("Grocery")
    finally:
        ctx.pop()
    ctx = _ctx(tenant_a["id"])
    try:
        product_model.update_unit(unit_a["id"], "jar-new-%s" % stamp)
        product_model.update_brand(brand_a["id"], "Acme New %s" % stamp)
        conn = _conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT unit, brand FROM products WHERE tenant_id=%s AND sku=%s",
            (tenant_a["id"], "UA%s" % stamp),
        )
        row = cur.fetchone()
        assert row["unit"] == "jar-new-%s" % stamp
        assert row["brand"] == "Acme New %s" % stamp
        cur.close()
        conn.close()
        with pytest.raises(ValueError, match="not found"):
            product_model.update_unit(unit_b["id"], "stolen")
        with pytest.raises(ValueError, match="not found"):
            product_model.update_brand(brand_b["id"], "stolen")
        with pytest.raises(ValueError, match="not found"):
            product_model.delete_unit(unit_b["id"])
        with pytest.raises(ValueError, match="not found"):
            product_model.delete_brand(brand_b["id"])
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        assert product_model.get_unit(unit_b["id"])["name"] == unit_name
        assert product_model.get_brand(brand_b["id"])["name"] == brand_name
        conn = _conn()
        cur = conn.cursor()
        cur.execute("SELECT unit, brand FROM products WHERE id=%s", (pid_b,))
        row = cur.fetchone()
        assert row["unit"] == unit_name
        assert row["brand"] == brand_name
        cur.close()
        conn.close()
    finally:
        ctx.pop()


def test_system_product_types_protected_and_display_name_keeps_code(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        types = {row["code"]: row for row in product_model.list_types()}
        for code in ("finished_goods", "raw_material", "service"):
            assert code in types
            with pytest.raises(ValueError, match="cannot be deleted"):
                product_model.delete_type(types[code]["id"])
        updated = product_model.update_type(types["finished_goods"]["id"], "Finished stock")
        assert updated["code"] == "finished_goods"
        assert product_model.get_type(types["finished_goods"]["id"])["code"] == "finished_goods"
        custom = product_model.add_type("Custom pack %s" % str(int(time.time()))[-5:])
        product_model.delete_type(custom["id"])
        assert product_model.get_type(custom["id"]) is None
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        with pytest.raises(ValueError, match="not found"):
            product_model.update_type(types["finished_goods"]["id"], "Hijack")
        with pytest.raises(ValueError, match="not found"):
            product_model.delete_type(types["finished_goods"]["id"])
        assert product_model.get_type(
            {row["code"]: row for row in product_model.list_types()}["finished_goods"]["id"]
        )["code"] == "finished_goods"
    finally:
        ctx.pop()


def test_empty_overlength_and_failed_update_leave_records(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        cat = product_model.add_category("Keep Me")
        unit = product_model.add_unit("keep-u")
        brand = product_model.add_brand("Keep Brand")
        kind = product_model.add_type("Keep Type")
        too_long = "x" * 81
        for fn, args in (
            (product_model.add_category, ("",)),
            (product_model.add_unit, ("   ",)),
            (product_model.add_brand, (too_long,)),
            (product_model.add_type, (too_long,)),
            (product_model.update_category, (cat["id"], "")),
            (product_model.update_unit, (unit["id"], too_long)),
            (product_model.update_brand, (brand["id"], "  ")),
            (product_model.update_type, (kind["id"], too_long)),
        ):
            with pytest.raises(ValueError):
                fn(*args)
        assert product_model.get_category(cat["id"])["name"] == "Keep Me"
        assert product_model.get_unit(unit["id"])["name"] == "keep-u"
        assert product_model.get_brand(brand["id"])["name"] == "Keep Brand"
        still = product_model.get_type(kind["id"])
        assert still["name"] == "Keep Type"
        assert still["code"] == kind["code"]
        product_model.add_category("Other")
        with pytest.raises(ValueError, match="already exists"):
            product_model.update_category(cat["id"], "other")
        assert product_model.get_category(cat["id"])["name"] == "Keep Me"
    finally:
        ctx.pop()


def test_concurrent_duplicate_category_is_safe(shops):
    tenant_a, _tenant_b = shops
    name = "Race Cat %s" % str(int(time.time()))[-5:]
    results = []

    def worker():
        ctx = _ctx(tenant_a["id"])
        try:
            results.append(product_model.add_category(name))
        except ValueError as exc:
            results.append(str(exc))
        finally:
            ctx.pop()

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    saved = [row for row in results if isinstance(row, dict)]
    errors = [row for row in results if not isinstance(row, dict)]
    assert len(saved) == 1
    assert len(errors) == 1
    ctx = _ctx(tenant_a["id"])
    try:
        names = [row["name"] for row in product_model.list_categories() if row["name"] == name]
        assert len(names) == 1
    finally:
        ctx.pop()


def _restore_category_uniques(cur, conn, extra_ids=None):
    if extra_ids:
        fmt = ",".join(["%s"] * len(extra_ids))
        cur.execute(f"DELETE FROM product_categories WHERE id IN ({fmt})", extra_ids)
    report = ensure_product_category_uniques(cur)
    conn.commit()
    return report


def test_category_migration_idempotent_backfill_and_duplicate_report(shops):
    tenant_a, tenant_b = shops
    stamp = str(int(time.time()))[-5:]
    shared = "Migrate %s" % stamp
    dup_name = "DupMig %s" % stamp
    extra_ids = []
    conn = _conn()
    cur = conn.cursor()
    try:
        first = ensure_product_category_uniques(cur)
        second = ensure_product_category_uniques(cur)
        conn.commit()
        assert first["status"] == "present"
        assert second["status"] == "present"
        assert first["index_present"] and second["index_present"]
        assert second["duplicates"] == []

        cur.execute(
            """
            SELECT name, COUNT(*) AS n FROM product_categories
            GROUP BY name HAVING n > 1
            """
        )
        global_dups = cur.fetchall()
        if not global_dups:
            _drop_index(cur, "product_categories", "uq_product_categories_tenant_name")
            cur.execute("ALTER TABLE product_categories ADD UNIQUE KEY name (name)")
            conn.commit()
            assert "name" in _single_column_unique_index_names(cur, "product_categories", "name")
            after_global = ensure_product_category_uniques(cur)
            conn.commit()
            assert after_global["status"] == "present"
            assert after_global["index_present"] is True
            assert _single_column_unique_index_names(cur, "product_categories", "name") == []
            assert _index_exists(cur, "product_categories", "uq_product_categories_tenant_name")

        cur.execute(
            "INSERT INTO product_categories (tenant_id, name) VALUES (%s, %s)",
            (tenant_a["id"], shared),
        )
        original_id = cur.lastrowid
        conn.commit()
        ctx = _ctx(tenant_b["id"])
        try:
            product_model.add_product(_payload("MG%s" % stamp, category=shared))
        finally:
            ctx.pop()
        seeded = ensure_product_category_uniques(cur)
        conn.commit()
        assert seeded["status"] == "present"
        cur.execute(
            "SELECT id, tenant_id, name FROM product_categories WHERE name=%s ORDER BY tenant_id, id",
            (shared,),
        )
        rows = cur.fetchall()
        tenants = {row["tenant_id"] for row in rows}
        assert tenant_a["id"] in tenants
        assert tenant_b["id"] in tenants
        assert any(row["id"] == original_id and row["tenant_id"] == tenant_a["id"] for row in rows)

        _drop_index(cur, "product_categories", "uq_product_categories_tenant_name")
        conn.commit()
        cur.execute(
            "INSERT INTO product_categories (tenant_id, name) VALUES (%s, %s)",
            (tenant_a["id"], dup_name),
        )
        first_dup = cur.lastrowid
        cur.execute(
            "INSERT INTO product_categories (tenant_id, name) VALUES (%s, %s)",
            (tenant_a["id"], dup_name),
        )
        second_dup = cur.lastrowid
        extra_ids.extend([first_dup, second_dup])
        conn.commit()
        blocked = ensure_product_category_uniques(cur)
        conn.commit()
        assert blocked["status"] == "blocked_by_duplicates"
        assert blocked["index_present"] is False
        assert not _index_exists(cur, "product_categories", "uq_product_categories_tenant_name")
        match = [row for row in blocked["duplicates"] if row["name"] == dup_name]
        assert match
        assert set(match[0]["ids"]) == {first_dup, second_dup}
        cur.execute("SELECT id FROM product_categories WHERE id IN (%s, %s)", (first_dup, second_dup))
        remaining = {row["id"] for row in cur.fetchall()}
        assert remaining == {first_dup, second_dup}
    finally:
        try:
            restored = _restore_category_uniques(cur, conn, extra_ids)
            assert restored["status"] == "present"
        finally:
            cur.close()
            conn.close()
