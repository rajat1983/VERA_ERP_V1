import re

from decimal import Decimal

from pymysql.err import IntegrityError

from db import get_db_connection
from utils.ownership import record_movement
from utils.product_validate import validate_product_numbers
from utils.tenant import current_tenant_id


def _tid(explicit=None):
    return current_tenant_id()


MASTER_NAME_MAX = 80
SYSTEM_PRODUCT_TYPE_CODES = frozenset(("finished_goods", "raw_material", "service"))


def _clean_master_name(value, label, required_message=None):
    name = (value or "").strip()
    if not name:
        raise ValueError(required_message or ("%s name is required." % label))
    if len(name) > MASTER_NAME_MAX:
        raise ValueError("%s name cannot exceed %s characters." % (label, MASTER_NAME_MAX))
    return name


def _raise_if_integrity(exc, message):
    if isinstance(exc, IntegrityError):
        raise ValueError(message) from exc
    raise exc


UNITS = (
    ("pcs", "Pieces"),
    ("pack", "Pack"),
    ("box", "Box"),
    ("kg", "Kg"),
    ("ltr", "Litre"),
    ("dozen", "Dozen"),
    ("set", "Set"),
)


def _blank(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _num(value, default=0):
    if value is None or str(value).strip() == "":
        return default
    return value


def _search_like(search):
    return "%%%s%%" % (search or "")


def _product_list_where_sql():
    return """
        p.tenant_id=%s
        AND (p.name LIKE %s OR p.sku LIKE %s OR IFNULL(v.name, '') LIKE %s)
    """


def _low_stock_sql(alias=""):
    prefix = ("%s." % alias) if alias else ""
    return (
        "{p}stock_qty <= IFNULL(NULLIF({p}low_stock_threshold, 0), IFNULL({p}reorder_level, 0))"
    ).format(p=prefix)

# created for Sale entry
def get_products(tenant_id=None):

    conn = get_db_connection()
    cur = conn.cursor()
    tid = _tid(tenant_id)

    cur.execute("""
            SELECT
            id,
            name,
            cost_price,
            selling_price,
            mrp,
            stock_qty,
            tax_rate
        FROM products
        WHERE status='active' AND tenant_id=%s
        ORDER BY name
    """, (tid,))

    products = cur.fetchall()

    cur.close()
    conn.close()

    return products
# created for fetch all vendors
def get_vendors():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
    SELECT id, name
    FROM vendors
    WHERE status = 'Active' AND tenant_id=%s
    ORDER BY name ASC
""", (current_tenant_id(),))
    vendors = cur.fetchall()
    cur.close()
    conn.close()
    return vendors

def get_all_products(search, limit, offset, tenant_id=None):

    conn = get_db_connection()
    cur = conn.cursor()
    tid = _tid(tenant_id)
    like = _search_like(search)

    cur.execute(
        """
        SELECT
            p.id,
            p.vendor_id,
            p.name,
            p.image,
            p.sku,
            p.cost_price,
            p.selling_price,
            p.stock_qty,
            p.reorder_level,
            p.low_stock_threshold,
            p.status,
            v.name AS vendor_name
        FROM products p
        LEFT JOIN vendors v
            ON p.vendor_id = v.id AND v.tenant_id = p.tenant_id
        WHERE """
        + _product_list_where_sql()
        + """
        ORDER BY p.id DESC
        LIMIT %s OFFSET %s
        """,
        (tid, like, like, like, limit, offset),
    )

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data

def get_product_count(search):
    conn = get_db_connection()
    cur = conn.cursor()
    like = _search_like(search)
    tid = _tid()
    cur.execute(
        """
        SELECT COUNT(*) AS total
        FROM products p
        LEFT JOIN vendors v
            ON p.vendor_id = v.id AND v.tenant_id = p.tenant_id
        WHERE """
        + _product_list_where_sql(),
        (tid, like, like, like),
    )
    total = cur.fetchone()["total"]
    cur.close()
    conn.close()
    return total


def get_catalogue_kpis(tenant_id=None):
    """Tenant-wide catalogue totals, independent of search and pagination."""
    conn = get_db_connection()
    cur = conn.cursor()
    tid = _tid(tenant_id)
    cur.execute(
        """
        SELECT
            COUNT(*) AS total,
            IFNULL(SUM(LOWER(IFNULL(status, 'active')) = 'active'), 0) AS active,
            IFNULL(SUM("""
        + _low_stock_sql()
        + """), 0) AS low_stock,
            IFNULL(SUM(IFNULL(stock_qty, 0) * IFNULL(cost_price, 0)), 0) AS inventory_value
        FROM products
        WHERE tenant_id=%s
        """,
        (tid,),
    )
    row = cur.fetchone() or {}
    cur.close()
    conn.close()
    return {
        "total": int(row.get("total") or 0),
        "active": int(row.get("active") or 0),
        "low_stock": int(row.get("low_stock") or 0),
        "inventory_value": row.get("inventory_value") or 0,
    }

def add_product(data):
    data = validate_product_numbers(data, opening_stock=True)
    barcode = _blank(data.get("barcode")) or data["sku"]
    assert_sku_barcode_unique(data["sku"], barcode)

    conn = get_db_connection()
    cur = conn.cursor()

    try:

        cur.execute("""
            INSERT INTO products
            (
                tenant_id,
                vendor_id,
                name,
                short_name,
                brand,
                sku,
                barcode,
                image,
                cost_price,
                selling_price,
                mrp,
                stock_qty,
                reorder_level,
                low_stock_threshold,
                tax_rate,
                hsn_code,
                unit,
                product_type,
                category,
                description,
                status
            )
            VALUES
            (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
        """, (

            _tid(data.get("tenant_id")),
            _blank(data.get("vendor_id")),
            data["name"],
            _blank(data.get("short_name")),
            _blank(data.get("brand")),
            data["sku"],
            barcode,
            data["image"],
            _num(data.get("cost_price"), 0),
            _num(data.get("selling_price"), 0),
            _num(data.get("mrp"), None),
            data["stock_qty"],
            data["reorder_level"],
            _num(data.get("low_stock_threshold"), 0),
            data.get("tax_rate") or 0,
            _blank(data.get("hsn_code")),
            ensure_unit(data.get("unit")) or "pcs",
            resolve_product_type(data.get("product_type")),
            _blank(data.get("category")),
            _blank(data.get("description")),
            data["status"]

        ))
        ensure_category(data.get("category"))
        ensure_brand(data.get("brand"))

        product_id = cur.lastrowid
        opening_qty = data.get("stock_qty") or Decimal("0")
        if Decimal(str(opening_qty)) > 0:
            record_movement(
                cur,
                product_id,
                "opening",
                opening_qty,
                product_id,
                "product",
                "Opening stock",
            )
        conn.commit()

        return product_id

    except Exception as e:

        conn.rollback()

        print("Database Error :", e)

        if isinstance(e, IntegrityError):
            raise ValueError("SKU or barcode already exists for this shop.") from e
        raise

    finally:

        cur.close()
        conn.close()


def get_product(id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM products WHERE id=%s AND tenant_id=%s", (id, _tid()))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row
#Displaying Vendor name on Edit page
def get_product_by_id(id):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT p.*, v.name AS vendor_name
        FROM products p
        LEFT JOIN vendors v ON p.vendor_id = v.id AND v.tenant_id = p.tenant_id
        WHERE p.id=%s AND p.tenant_id=%s
    """, (id, _tid()))

    row = cur.fetchone()
    cur.close()
    conn.close()
    return row
def unit_exists(name):
    name = (name or "").strip()
    if not name:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM product_units WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
        (_tid(), name),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return bool(row)


def require_existing_category(name):
    name = (name or "").strip()
    if not name:
        raise ValueError("Category is required.")
    if not category_exists(name):
        raise ValueError("Category is not valid for this shop.")
    return name


def require_existing_unit(name):
    name = (name or "").strip()
    if not name:
        raise ValueError("Unit is required.")
    if not unit_exists(name):
        raise ValueError("Unit is not valid for this shop.")
    return name


def require_existing_product_type(value):
    value = (value or "").strip()
    if not value:
        raise ValueError("Product type is required.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT code, name FROM product_types
            WHERE tenant_id=%s AND (code=%s OR LOWER(name)=LOWER(%s))
            LIMIT 1
            """,
            (_tid(), value, value),
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    if not row:
        raise ValueError("Product type is not valid for this shop.")
    return row["code"]


def require_existing_brand(name):
    name = (name or "").strip()
    if not name:
        return None
    if not brand_exists(name):
        raise ValueError("Brand is not valid for this shop.")
    return name


def update_product(id, data):
    data = validate_product_numbers(data, opening_stock=False, require_masters=True)
    data["category"] = require_existing_category(data.get("category"))
    data["unit"] = require_existing_unit(data.get("unit"))
    data["product_type"] = require_existing_product_type(data.get("product_type"))
    data["brand"] = require_existing_brand(data.get("brand"))
    if product_name_exists(data["name"], exclude_id=id):
        raise ValueError("Product name already exists.")
    barcode = _blank(data.get("barcode"))
    assert_sku_barcode_unique(data["sku"], barcode, exclude_id=id)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, cost_price, selling_price, mrp, tax_rate, stock_qty
            FROM products
            WHERE id=%s AND tenant_id=%s
            FOR UPDATE
            """,
            (id, _tid()),
        )
        existing = cur.fetchone()
        if not existing:
            raise ValueError("Product not found.")
        cur.execute(
            """
            UPDATE products SET
                name=%s,
                short_name=%s,
                brand=%s,
                sku=%s,
                barcode=%s,
                image=%s,
                reorder_level=%s,
                low_stock_threshold=%s,
                hsn_code=%s,
                unit=%s,
                product_type=%s,
                category=%s,
                description=%s,
                status=%s
            WHERE id=%s AND tenant_id=%s
            """,
            (
                data["name"],
                _blank(data.get("short_name")),
                _blank(data.get("brand")),
                data["sku"],
                barcode,
                data["image"],
                data["reorder_level"],
                _num(data.get("low_stock_threshold"), 0),
                _blank(data.get("hsn_code")),
                data["unit"],
                data["product_type"],
                data["category"],
                _blank(data.get("description")),
                data["status"],
                id,
                _tid(),
            ),
        )
        conn.commit()
    except IntegrityError as e:
        conn.rollback()
        raise ValueError("SKU or barcode already exists for this shop.") from e
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return True


def delete_product(id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM products WHERE id=%s AND tenant_id=%s", (id, _tid()))
    conn.commit()
    cur.close()
    conn.close()

def product_search(q, active_only=True):
    conn = get_db_connection()
    cur = conn.cursor()
    like = f"%{(q or '').strip().lower()}%"
    status_sql = " AND LOWER(IFNULL(status, 'active')) = 'active'" if active_only else ""
    cur.execute(
        """
        SELECT id, name, cost_price, selling_price, mrp, tax_rate, stock_qty, sku, barcode, unit, status
        FROM products
        WHERE tenant_id=%s AND (
            LOWER(name) LIKE %s
            OR LOWER(IFNULL(sku, '')) LIKE %s
            OR LOWER(IFNULL(barcode, '')) LIKE %s
            OR LOWER(IFNULL(short_name, '')) LIKE %s
        )"""
        + status_sql
        + """
        ORDER BY name
        LIMIT 15
        """,
        (_tid(), like, like, like, like),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows

def reduce_stock(product_id, qty):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT stock_qty FROM products WHERE id=%s AND tenant_id=%s", (product_id, _tid()))
    row = cur.fetchone()

    if not row:
        raise Exception("Product not found")

    current_stock = row["stock_qty"]

    if current_stock < qty:
        raise Exception("Not enough stock available")

    new_stock = current_stock - qty

    cur.execute("UPDATE products SET stock_qty=%s WHERE id=%s AND tenant_id=%s",
                (new_stock, product_id, _tid()))

    conn.commit()
    cur.close()
    conn.close()
    
def increase_stock(product_id, qty):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        UPDATE products
        SET stock_qty = stock_qty + %s
        WHERE id=%s AND tenant_id=%s
    """, (qty, product_id, _tid()))

    conn.commit()
    cur.close()
    conn.close()
    
def get_products_by_type(product_type):

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT *
        FROM products
        WHERE product_type = %s AND tenant_id=%s
    """, (product_type, _tid()))

    products = cur.fetchall()

    cur.close()
    conn.close()

    return products

def generate_product_code():

    conn = get_db_connection()
    cur = conn.cursor()

    # Get Product Prefix
    tid = _tid()
    cur.execute("""
        SELECT product_prefix
        FROM company
        WHERE tenant_id=%s
        LIMIT 1
    """, (tid,))

    company = cur.fetchone()

    prefix = company["product_prefix"] if company else "PRD"

    # Get Last Product ID
    cur.execute("""
        SELECT IFNULL(MAX(id),0) + 1 AS next_id
        FROM products
        WHERE tenant_id=%s
    """, (tid,))

    next_id = cur.fetchone()["next_id"]

    product_code = f"{prefix}{next_id:06d}"
    n = int(next_id)
    cur.close()
    conn.close()
    while sku_exists(product_code):
        n += 1
        product_code = f"{prefix}{n:06d}"
    return product_code
def product_name_exists(name, exclude_id=None):

    conn = get_db_connection()
    cur = conn.cursor()

    if exclude_id:

        cur.execute("""
            SELECT id
            FROM products
            WHERE tenant_id=%s
            AND LOWER(name)=LOWER(%s)
            AND id<>%s
        """, (_tid(), name, exclude_id))

    else:

        cur.execute("""
            SELECT id
            FROM products
            WHERE tenant_id=%s
            AND LOWER(name)=LOWER(%s)
        """, (_tid(), name,))

    product = cur.fetchone()

    cur.close()
    conn.close()

    return product is not None


def sku_exists(sku, exclude_id=None):
    sku = (sku or "").strip()
    if not sku:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    if exclude_id:
        cur.execute(
            """
            SELECT id FROM products
            WHERE tenant_id=%s AND LOWER(sku)=LOWER(%s) AND id<>%s
            LIMIT 1
            """,
            (_tid(), sku, exclude_id),
        )
    else:
        cur.execute(
            """
            SELECT id FROM products
            WHERE tenant_id=%s AND LOWER(sku)=LOWER(%s)
            LIMIT 1
            """,
            (_tid(), sku),
        )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row is not None


def barcode_exists(barcode, exclude_id=None):
    barcode = (barcode or "").strip()
    if not barcode:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    if exclude_id:
        cur.execute(
            """
            SELECT id FROM products
            WHERE tenant_id=%s AND barcode=%s AND id<>%s
            LIMIT 1
            """,
            (_tid(), barcode, exclude_id),
        )
    else:
        cur.execute(
            """
            SELECT id FROM products
            WHERE tenant_id=%s AND barcode=%s
            LIMIT 1
            """,
            (_tid(), barcode),
        )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row is not None


def assert_sku_barcode_unique(sku, barcode=None, exclude_id=None):
    if sku_exists(sku, exclude_id=exclude_id):
        raise ValueError("SKU already exists for this shop.")
    code = (barcode or "").strip()
    if code and barcode_exists(code, exclude_id=exclude_id):
        raise ValueError("Barcode already exists for this shop.")


def search_categories(q=""):
    conn = get_db_connection()
    cur = conn.cursor()
    q = (q or "").strip()
    if q:
        cur.execute(
            """
            SELECT id, name FROM product_categories
            WHERE tenant_id=%s AND name LIKE %s
            ORDER BY name
            LIMIT 20
            """,
            (_tid(), f"%{q}%"),
        )
    else:
        cur.execute(
            """
            SELECT id, name FROM product_categories
            WHERE tenant_id=%s
            ORDER BY name
            LIMIT 50
            """,
            (_tid(),),
        )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def category_exists(name, exclude_id=None, tenant_id=None):
    conn = get_db_connection()
    cur = conn.cursor()
    tid = _tid(tenant_id)
    if exclude_id:
        cur.execute(
            "SELECT id FROM product_categories WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) AND id<>%s LIMIT 1",
            (tid, name, exclude_id),
        )
    else:
        cur.execute(
            "SELECT id FROM product_categories WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
            (tid, name),
        )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return bool(row)


def add_category(name, tenant_id=None):
    name = _clean_master_name(name, "Category")
    tid = _tid(tenant_id)
    if category_exists(name, tenant_id=tid):
        raise ValueError("This category already exists.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO product_categories (tenant_id, name) VALUES (%s, %s)", (tid, name))
        conn.commit()
        return {"id": cur.lastrowid, "name": name}
    except Exception as exc:
        conn.rollback()
        _raise_if_integrity(exc, "This category already exists.")
    finally:
        cur.close()
        conn.close()


def _slug(name):
    slug = re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")
    return (slug or "type")[:40]


def search_units(q=""):
    conn = get_db_connection()
    cur = conn.cursor()
    q = (q or "").strip()
    if q:
        cur.execute(
            """
            SELECT id, name FROM product_units
            WHERE tenant_id=%s AND name LIKE %s
            ORDER BY name
            LIMIT 20
            """,
            (_tid(), f"%{q}%"),
        )
    else:
        cur.execute(
            """
            SELECT id, name FROM product_units
            WHERE tenant_id=%s
            ORDER BY name
            LIMIT 50
            """,
            (_tid(),),
        )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def add_unit(name):
    name = _clean_master_name(name, "Unit")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, name FROM product_units WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
            (_tid(), name),
        )
        if cur.fetchone():
            raise ValueError("This unit already exists.")
        cur.execute(
            "INSERT INTO product_units (tenant_id, name) VALUES (%s, %s)",
            (_tid(), name),
        )
        conn.commit()
        return {"id": cur.lastrowid, "name": name}
    except Exception as exc:
        conn.rollback()
        _raise_if_integrity(exc, "This unit already exists.")
    finally:
        cur.close()
        conn.close()


def ensure_unit(name):
    name = (name or "").strip()
    if not name:
        return None
    name = _clean_master_name(name, "Unit")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, name FROM product_units WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
            (_tid(), name),
        )
        row = cur.fetchone()
        if row:
            return row["name"]
        cur.execute(
            "INSERT INTO product_units (tenant_id, name) VALUES (%s, %s)",
            (_tid(), name),
        )
        conn.commit()
        return name
    except Exception as exc:
        conn.rollback()
        if isinstance(exc, IntegrityError):
            cur.execute(
                "SELECT name FROM product_units WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
                (_tid(), name),
            )
            row = cur.fetchone()
            if row:
                return row["name"]
        _raise_if_integrity(exc, "This unit already exists.")
    finally:
        cur.close()
        conn.close()


def search_types(q=""):
    conn = get_db_connection()
    cur = conn.cursor()
    q = (q or "").strip()
    if q:
        cur.execute(
            """
            SELECT id, name, code FROM product_types
            WHERE tenant_id=%s AND (name LIKE %s OR code LIKE %s)
            ORDER BY name
            LIMIT 20
            """,
            (_tid(), f"%{q}%", f"%{q}%"),
        )
    else:
        cur.execute(
            """
            SELECT id, name, code FROM product_types
            WHERE tenant_id=%s
            ORDER BY name
            LIMIT 50
            """,
            (_tid(),),
        )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def type_display_name(code):
    code = (code or "").strip()
    if not code:
        return ""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT name FROM product_types
        WHERE tenant_id=%s AND code=%s
        LIMIT 1
        """,
        (_tid(), code),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return (row["name"] if row else code)


def add_type(name):
    name = _clean_master_name(name, "Product type", required_message="Product type is required.")
    code = _slug(name)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, name, code FROM product_types
            WHERE tenant_id=%s AND (LOWER(name)=LOWER(%s) OR code=%s)
            LIMIT 1
            """,
            (_tid(), name, code),
        )
        if cur.fetchone():
            raise ValueError("This product type already exists.")
        suffix = 2
        unique_code = code
        while True:
            cur.execute(
                "SELECT id FROM product_types WHERE tenant_id=%s AND code=%s LIMIT 1",
                (_tid(), unique_code),
            )
            if not cur.fetchone():
                break
            unique_code = ("%s_%s" % (code[:36], suffix))[:40]
            suffix += 1
        cur.execute(
            "INSERT INTO product_types (tenant_id, name, code) VALUES (%s, %s, %s)",
            (_tid(), name, unique_code),
        )
        conn.commit()
        return {"id": cur.lastrowid, "name": name, "code": unique_code}
    except Exception as exc:
        conn.rollback()
        _raise_if_integrity(exc, "This product type already exists.")
    finally:
        cur.close()
        conn.close()


def resolve_product_type(value):
    value = (value or "").strip()
    if not value:
        return "finished_goods"
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT code FROM product_types
            WHERE tenant_id=%s AND (code=%s OR LOWER(name)=LOWER(%s))
            LIMIT 1
            """,
            (_tid(), value, value),
        )
        row = cur.fetchone()
        if row:
            return row["code"]
    finally:
        cur.close()
        conn.close()
    try:
        return add_type(value)["code"]
    except ValueError:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT code FROM product_types
                WHERE tenant_id=%s AND (code=%s OR LOWER(name)=LOWER(%s))
                LIMIT 1
                """,
                (_tid(), value, value),
            )
            row = cur.fetchone()
            if row:
                return row["code"]
        finally:
            cur.close()
            conn.close()
        raise


def ensure_category(name, tenant_id=None):
    name = (name or "").strip()
    if not name:
        return None
    name = _clean_master_name(name, "Category")
    tid = _tid(tenant_id)
    if category_exists(name, tenant_id=tid):
        return name
    try:
        add_category(name, tenant_id=tid)
    except ValueError:
        if category_exists(name, tenant_id=tid):
            return name
        raise
    return name


def list_categories():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT c.id, c.name,
          (SELECT COUNT(*) FROM products p
           WHERE p.tenant_id=c.tenant_id
             AND p.category COLLATE utf8mb4_unicode_ci = c.name COLLATE utf8mb4_unicode_ci) AS used_count
        FROM product_categories c
        WHERE c.tenant_id=%s
        ORDER BY c.name
        """,
        (_tid(),),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def get_category(category_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, name FROM product_categories WHERE id=%s AND tenant_id=%s",
        (category_id, _tid()),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row


def update_category(category_id, name):
    name = _clean_master_name(name, "Category")
    row = get_category(category_id)
    if not row:
        raise ValueError("Category not found.")
    if category_exists(name, exclude_id=category_id):
        raise ValueError("This category already exists.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE product_categories SET name=%s WHERE id=%s AND tenant_id=%s",
            (name, category_id, _tid()),
        )
        if cur.rowcount == 0:
            raise ValueError("Category not found.")
        cur.execute(
            "UPDATE products SET category=%s WHERE tenant_id=%s AND category=%s",
            (name, _tid(), row["name"]),
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _raise_if_integrity(exc, "This category already exists.")
    finally:
        cur.close()
        conn.close()
    return {"id": category_id, "name": name}


def delete_category(category_id):
    row = get_category(category_id)
    if not row:
        raise ValueError("Category not found.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM products WHERE tenant_id=%s AND category=%s",
            (_tid(), row["name"]),
        )
        if cur.fetchone()["c"]:
            raise ValueError("Cannot delete: products use this category.")
        cur.execute(
            "DELETE FROM product_categories WHERE id=%s AND tenant_id=%s",
            (category_id, _tid()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def list_units():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT u.id, u.name,
          (SELECT COUNT(*) FROM products p
           WHERE p.tenant_id=u.tenant_id
             AND p.unit COLLATE utf8mb4_unicode_ci = u.name COLLATE utf8mb4_unicode_ci) AS used_count
        FROM product_units u
        WHERE u.tenant_id=%s
        ORDER BY u.name
        """,
        (_tid(),),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def get_unit(unit_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, name FROM product_units WHERE id=%s AND tenant_id=%s",
        (unit_id, _tid()),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row


def update_unit(unit_id, name):
    name = _clean_master_name(name, "Unit")
    row = get_unit(unit_id)
    if not row:
        raise ValueError("Unit not found.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id FROM product_units WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) AND id<>%s LIMIT 1",
            (_tid(), name, unit_id),
        )
        if cur.fetchone():
            raise ValueError("This unit already exists.")
        cur.execute(
            "UPDATE product_units SET name=%s WHERE id=%s AND tenant_id=%s",
            (name, unit_id, _tid()),
        )
        if cur.rowcount == 0:
            raise ValueError("Unit not found.")
        cur.execute(
            "UPDATE products SET unit=%s WHERE tenant_id=%s AND unit=%s",
            (name, _tid(), row["name"]),
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _raise_if_integrity(exc, "This unit already exists.")
    finally:
        cur.close()
        conn.close()
    return {"id": unit_id, "name": name}


def delete_unit(unit_id):
    row = get_unit(unit_id)
    if not row:
        raise ValueError("Unit not found.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM products WHERE tenant_id=%s AND unit=%s",
            (_tid(), row["name"]),
        )
        if cur.fetchone()["c"]:
            raise ValueError("Cannot delete: products use this unit.")
        cur.execute(
            "DELETE FROM product_units WHERE id=%s AND tenant_id=%s",
            (unit_id, _tid()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def list_types():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT t.id, t.name, t.code,
          (SELECT COUNT(*) FROM products p
           WHERE p.tenant_id=t.tenant_id
             AND p.product_type COLLATE utf8mb4_unicode_ci = t.code COLLATE utf8mb4_unicode_ci) AS used_count
        FROM product_types t
        WHERE t.tenant_id=%s
        ORDER BY t.name
        """,
        (_tid(),),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def get_type(type_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, name, code FROM product_types WHERE id=%s AND tenant_id=%s",
        (type_id, _tid()),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row


def update_type(type_id, name):
    name = _clean_master_name(name, "Product type", required_message="Product type is required.")
    row = get_type(type_id)
    if not row:
        raise ValueError("Product type not found.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id FROM product_types WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) AND id<>%s LIMIT 1",
            (_tid(), name, type_id),
        )
        if cur.fetchone():
            raise ValueError("This product type already exists.")
        cur.execute(
            "UPDATE product_types SET name=%s WHERE id=%s AND tenant_id=%s",
            (name, type_id, _tid()),
        )
        if cur.rowcount == 0:
            raise ValueError("Product type not found.")
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _raise_if_integrity(exc, "This product type already exists.")
    finally:
        cur.close()
        conn.close()
    return {"id": type_id, "name": name, "code": row["code"]}


def delete_type(type_id):
    row = get_type(type_id)
    if not row:
        raise ValueError("Product type not found.")
    code = (row.get("code") or "").strip().lower()
    if code in SYSTEM_PRODUCT_TYPE_CODES:
        raise ValueError("This product type is required and cannot be deleted.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM products WHERE tenant_id=%s AND product_type=%s",
            (_tid(), row["code"]),
        )
        if cur.fetchone()["c"]:
            raise ValueError("Cannot delete: products use this product type.")
        cur.execute(
            "DELETE FROM product_types WHERE id=%s AND tenant_id=%s",
            (type_id, _tid()),
        )
        if cur.rowcount == 0:
            raise ValueError("Product type not found.")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def search_brands(q=""):
    conn = get_db_connection()
    cur = conn.cursor()
    q = (q or "").strip()
    if q:
        cur.execute(
            """
            SELECT id, name FROM product_brands
            WHERE tenant_id=%s AND name LIKE %s
            ORDER BY name
            LIMIT 20
            """,
            (_tid(), f"%{q}%"),
        )
    else:
        cur.execute(
            """
            SELECT id, name FROM product_brands
            WHERE tenant_id=%s
            ORDER BY name
            LIMIT 50
            """,
            (_tid(),),
        )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def list_brands():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT b.id, b.name,
          (SELECT COUNT(*) FROM products p
           WHERE p.tenant_id=b.tenant_id
             AND p.brand COLLATE utf8mb4_unicode_ci = b.name COLLATE utf8mb4_unicode_ci) AS used_count
        FROM product_brands b
        WHERE b.tenant_id=%s
        ORDER BY b.name
        """,
        (_tid(),),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def get_brand(brand_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, name FROM product_brands WHERE id=%s AND tenant_id=%s",
        (brand_id, _tid()),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row


def brand_exists(name, exclude_id=None):
    conn = get_db_connection()
    cur = conn.cursor()
    if exclude_id:
        cur.execute(
            "SELECT id FROM product_brands WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) AND id<>%s LIMIT 1",
            (_tid(), name, exclude_id),
        )
    else:
        cur.execute(
            "SELECT id FROM product_brands WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
            (_tid(), name),
        )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return bool(row)


def add_brand(name):
    name = _clean_master_name(name, "Brand")
    if brand_exists(name):
        raise ValueError("This brand already exists.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO product_brands (tenant_id, name) VALUES (%s, %s)",
            (_tid(), name),
        )
        conn.commit()
        return {"id": cur.lastrowid, "name": name}
    except Exception as exc:
        conn.rollback()
        _raise_if_integrity(exc, "This brand already exists.")
    finally:
        cur.close()
        conn.close()


def ensure_brand(name):
    name = (name or "").strip()
    if not name:
        return None
    name = _clean_master_name(name, "Brand")
    if brand_exists(name):
        return name
    try:
        add_brand(name)
    except ValueError:
        if brand_exists(name):
            return name
        raise
    return name


def update_brand(brand_id, name):
    name = _clean_master_name(name, "Brand")
    row = get_brand(brand_id)
    if not row:
        raise ValueError("Brand not found.")
    if brand_exists(name, exclude_id=brand_id):
        raise ValueError("This brand already exists.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE product_brands SET name=%s WHERE id=%s AND tenant_id=%s",
            (name, brand_id, _tid()),
        )
        if cur.rowcount == 0:
            raise ValueError("Brand not found.")
        cur.execute(
            "UPDATE products SET brand=%s WHERE tenant_id=%s AND brand=%s",
            (name, _tid(), row["name"]),
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _raise_if_integrity(exc, "This brand already exists.")
    finally:
        cur.close()
        conn.close()
    return {"id": brand_id, "name": name}


def delete_brand(brand_id):
    row = get_brand(brand_id)
    if not row:
        raise ValueError("Brand not found.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM products WHERE tenant_id=%s AND brand=%s",
            (_tid(), row["name"]),
        )
        if cur.fetchone()["c"]:
            raise ValueError("Cannot delete: products use this brand.")
        cur.execute(
            "DELETE FROM product_brands WHERE id=%s AND tenant_id=%s",
            (brand_id, _tid()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _table_exists(cur, table):
    cur.execute(
        """
        SELECT COUNT(*) AS c
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
        """,
        (table,),
    )
    return bool(cur.fetchone()["c"])


def can_delete_product(id):
    row = get_product_by_id(id)
    if not row:
        return False, "Product not found."
    conn = get_db_connection()
    cur = conn.cursor()
    tenant_id = _tid()
    checks = (
        ("sale_items", "product_id", "sales invoices"),
        ("purchase_items", "product_id", "purchase orders"),
        ("pos_sale_items", "product_id", "POS bills"),
        ("production_batches", "product_id", "production batches"),
        ("production_materials", "raw_material_id", "production recipes"),
    )
    try:
        for table, column, label in checks:
            if not _table_exists(cur, table):
                continue
            cur.execute(
                f"SELECT COUNT(*) AS c FROM `{table}` WHERE tenant_id=%s AND `{column}`=%s",
                (tenant_id, id),
            )
            if cur.fetchone()["c"]:
                return False, f"Cannot delete: this product is used on {label}."
    finally:
        cur.close()
        conn.close()
    return True, ""