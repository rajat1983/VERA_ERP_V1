import time

import pytest
from flask import Flask, g, session

from db import get_db_connection
from models import product_model, tenant_model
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


@pytest.fixture
def shops():
    _ensure_brands_table()
    _cleanup()
    a = tenant_model.create_tenant("Masters A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Masters B", shop_code=CODES[1])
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
