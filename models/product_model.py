import re

from db import get_db_connection
from utils.tenant import current_tenant_id


def _tid(explicit=None):
    return current_tenant_id()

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

    like = f"%{search}%"

    cur.execute(""" SELECT 
    p.id,
    p.vendor_id,
    p.name,
    p.image,
    p.sku,
    p.cost_price,
    p.selling_price,
    p.stock_qty,
    p.reorder_level,
    p.status,

    v.name AS vendor_name

FROM products p

LEFT JOIN vendors v
ON p.vendor_id = v.id AND v.tenant_id = p.tenant_id

WHERE p.tenant_id=%s
    AND (p.name LIKE %s OR p.sku LIKE %s OR v.name LIKE %s)

ORDER BY p.id DESC

LIMIT %s OFFSET %s

""",

(
    tid,
    like,
    like,
    like,
    limit,
    offset
))

    data = cur.fetchall()

    cur.close()
    conn.close()

    return data

def get_product_count(search):
    conn = get_db_connection()
    cur = conn.cursor()
    like = f"%{search}%"

    tid = _tid()
    cur.execute("""
        SELECT COUNT(*) AS total
        FROM products
        WHERE tenant_id=%s AND (name LIKE %s OR sku LIKE %s)
    """, (tid, like, like))

    total = cur.fetchone()["total"]
    cur.close()
    conn.close()
    return total

def add_product(data):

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
            _blank(data.get("barcode")) or data["sku"],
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
        conn.commit()

        return product_id

    except Exception as e:

        conn.rollback()

        print("Database Error :", e)

        raise e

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
def update_product(id, data):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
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
    """, (
        data["name"],
        _blank(data.get("short_name")),
        _blank(data.get("brand")),
        data["sku"],
        _blank(data.get("barcode")),
        data["image"],
        data["reorder_level"],
        _num(data.get("low_stock_threshold"), 0),
        _blank(data.get("hsn_code")),
        ensure_unit(data.get("unit")) or "pcs",
        resolve_product_type(data.get("product_type")),
        _blank(data.get("category")),
        _blank(data.get("description")),
        data["status"],
        id,
        _tid(),
    ))
    conn.commit()
    cur.close()
    conn.close()
    ensure_category(data.get("category"))
    ensure_brand(data.get("brand"))
    return True


def delete_product(id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM products WHERE id=%s AND tenant_id=%s", (id, _tid()))
    conn.commit()
    cur.close()
    conn.close()

def product_search(q):
    conn = get_db_connection()
    cur = conn.cursor()
    like = f"%{(q or '').strip().lower()}%"
    cur.execute(
        """
        SELECT id, name, cost_price, selling_price, mrp, tax_rate, stock_qty, sku, barcode, unit
        FROM products
        WHERE tenant_id=%s AND (
            LOWER(name) LIKE %s
            OR LOWER(IFNULL(sku, '')) LIKE %s
            OR LOWER(IFNULL(barcode, '')) LIKE %s
            OR LOWER(IFNULL(short_name, '')) LIKE %s
        )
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

    cur.close()
    conn.close()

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


def sku_exists(sku):
    sku = (sku or "").strip()
    if not sku:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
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


def barcode_exists(barcode):
    barcode = (barcode or "").strip()
    if not barcode:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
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
    name = (name or "").strip()
    if not name:
        raise ValueError("Category name is required.")
    tid = _tid(tenant_id)
    if category_exists(name, tenant_id=tid):
        raise ValueError("This category already exists.")
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("INSERT INTO product_categories (tenant_id, name) VALUES (%s, %s)", (tid, name))
    conn.commit()
    category_id = cur.lastrowid
    cur.close()
    conn.close()
    return {"id": category_id, "name": name}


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
    name = (name or "").strip()
    if not name:
        raise ValueError("Unit name is required.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, name FROM product_units WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
            (_tid(), name),
        )
        row = cur.fetchone()
        if row:
            return row
        cur.execute(
            "INSERT INTO product_units (tenant_id, name) VALUES (%s, %s)",
            (_tid(), name),
        )
        conn.commit()
        return {"id": cur.lastrowid, "name": name}
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def ensure_unit(name):
    name = (name or "").strip()
    if not name:
        return None
    return add_unit(name)["name"]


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
    name = (name or "").strip()
    if not name:
        raise ValueError("Product type is required.")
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
        row = cur.fetchone()
        if row:
            return row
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
    except Exception:
        conn.rollback()
        raise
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
    return add_type(value)["code"]


def ensure_category(name, tenant_id=None):
    name = (name or "").strip()
    if not name:
        return None
    tid = _tid(tenant_id)
    if category_exists(name, tenant_id=tid):
        return name
    add_category(name, tenant_id=tid)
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
    name = (name or "").strip()
    if not name:
        raise ValueError("Category name is required.")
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
        cur.execute(
            "UPDATE products SET category=%s WHERE tenant_id=%s AND category=%s",
            (name, _tid(), row["name"]),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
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
    name = (name or "").strip()
    if not name:
        raise ValueError("Unit name is required.")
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
        cur.execute(
            "UPDATE products SET unit=%s WHERE tenant_id=%s AND unit=%s",
            (name, _tid(), row["name"]),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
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
    name = (name or "").strip()
    if not name:
        raise ValueError("Product type is required.")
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
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return {"id": type_id, "name": name, "code": row["code"]}


def delete_type(type_id):
    row = get_type(type_id)
    if not row:
        raise ValueError("Product type not found.")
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
    name = (name or "").strip()
    if not name:
        raise ValueError("Brand name is required.")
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
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def ensure_brand(name):
    name = (name or "").strip()
    if not name:
        return None
    if brand_exists(name):
        return name
    add_brand(name)
    return name


def update_brand(brand_id, name):
    name = (name or "").strip()
    if not name:
        raise ValueError("Brand name is required.")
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
        cur.execute(
            "UPDATE products SET brand=%s WHERE tenant_id=%s AND brand=%s",
            (name, _tid(), row["name"]),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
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