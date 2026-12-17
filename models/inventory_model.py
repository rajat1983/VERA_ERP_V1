from decimal import Decimal, ROUND_HALF_UP

from db import get_db_connection
from utils.audit import write_audit_on_cursor
from utils.product_validate import effective_stock_threshold_sql, low_stock_predicate_sql
from utils.tenant import tid

_MONEY = Decimal("0.01")


def _movement_like(search):
    text = search or ""
    text = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + text + "%"


_MOVEMENT_FROM = """
    FROM stock_movements m
    JOIN products p ON p.id = m.product_id AND p.tenant_id = m.tenant_id
    WHERE m.tenant_id=%s
      AND (p.name LIKE %s ESCAPE '\\\\' OR p.sku LIKE %s ESCAPE '\\\\' OR m.movement_type LIKE %s ESCAPE '\\\\')
"""

_MOVEMENT_LABEL = """
    CASE m.movement_type
        WHEN 'opening' THEN 'Opening stock'
        WHEN 'purchase' THEN 'Purchase'
        WHEN 'purchase_edit' THEN 'Purchase edit'
        WHEN 'purchase_delete' THEN 'Purchase delete'
        WHEN 'sale' THEN 'Sale'
        WHEN 'adjustment' THEN 'Adjustment'
        WHEN 'refund' THEN 'Refund'
        WHEN 'credit_note' THEN 'Credit note'
        ELSE REPLACE(m.movement_type, '_', ' ')
    END AS movement_label
"""

_LEDGER_QTY = """
    (
        SELECT IFNULL(SUM(sm.quantity), 0)
        FROM stock_movements sm
        WHERE sm.tenant_id = products.tenant_id AND sm.product_id = products.id
    )
"""


def get_movements(search="", limit=50, offset=0):
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 50
    if limit < 1:
        limit = 50
    try:
        offset = int(offset)
    except (TypeError, ValueError):
        offset = 0
    if offset < 0:
        offset = 0
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        like = _movement_like(search)
        cur.execute(
            """
            SELECT m.*, p.name AS product_name, p.sku, """
            + _MOVEMENT_LABEL
            + """
            """
            + _MOVEMENT_FROM
            + """
            ORDER BY m.id DESC
            LIMIT %s OFFSET %s
            """,
            (tid(), like, like, like, limit, offset),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def get_movement_count(search=""):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        like = _movement_like(search)
        cur.execute(
            "SELECT COUNT(*) AS total " + _MOVEMENT_FROM,
            (tid(), like, like, like),
        )
        return int(cur.fetchone()["total"] or 0)
    finally:
        cur.close()
        conn.close()


def _like(search):
    return "%" + (search or "") + "%"


def _stock_select():
    return (
        """
        SELECT
            id,
            sku,
            name,
            stock_qty,
            reorder_level,
            """
        + effective_stock_threshold_sql()
        + """ AS threshold,
            cost_price,
            selling_price,
            status,
            """
        + _LEDGER_QTY
        + """ AS ledger_qty,
            (IFNULL(stock_qty, 0) * IFNULL(cost_price, 0)) AS stock_value
        FROM products
        WHERE tenant_id=%s AND (name LIKE %s OR sku LIKE %s)
        """
    )


def get_stock_on_hand(search="", limit=25, offset=0):
    limit = int(limit)
    offset = int(offset)
    if limit < 1:
        limit = 25
    if offset < 0:
        offset = 0
    conn = get_db_connection()
    cur = conn.cursor()
    like = _like(search)
    cur.execute(
        _stock_select()
        + """
        ORDER BY name
        LIMIT %s OFFSET %s
        """,
        (tid(), like, like, limit, offset),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def get_stock_count(search=""):
    conn = get_db_connection()
    cur = conn.cursor()
    like = _like(search)
    cur.execute(
        """
        SELECT COUNT(*) AS total
        FROM products
        WHERE tenant_id=%s AND (name LIKE %s OR sku LIKE %s)
        """,
        (tid(), like, like),
    )
    total = int(cur.fetchone()["total"] or 0)
    cur.close()
    conn.close()
    return total


def get_stock_kpis():
    """Tenant-wide totals. Search and pagination do not change these figures."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            COUNT(*) AS total,
            IFNULL(SUM("""
        + low_stock_predicate_sql()
        + """), 0) AS low_stock,
            IFNULL(SUM(IFNULL(stock_qty, 0) <= 0), 0) AS out_of_stock,
            IFNULL(SUM(IFNULL(stock_qty, 0) * IFNULL(cost_price, 0)), 0) AS inventory_value
        FROM products
        WHERE tenant_id=%s
        """,
        (tid(),),
    )
    row = cur.fetchone() or {}
    cur.close()
    conn.close()
    value = Decimal(str(row.get("inventory_value") or 0)).quantize(_MONEY, rounding=ROUND_HALF_UP)
    return {
        "total": int(row.get("total") or 0),
        "low_stock": int(row.get("low_stock") or 0),
        "out_of_stock": int(row.get("out_of_stock") or 0),
        "inventory_value": value,
    }


def get_low_stock(search=""):
    conn = get_db_connection()
    cur = conn.cursor()
    like = _like(search)
    cur.execute(
        _stock_select()
        + " AND "
        + low_stock_predicate_sql()
        + """
        ORDER BY name
        """,
        (tid(), like, like),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def _adjustment_detail(product, direction, quantity, previous, new_qty, reason):
    name = (product.get("name") or "")[:80]
    detail = "id=%s name=%s direction=%s qty=%s previous=%s new=%s reason=%s" % (
        product["id"],
        name,
        direction.upper(),
        quantity,
        previous,
        new_qty,
        reason[:180],
    )
    return detail[:500]


def adjust_stock(product_id, direction, quantity, reason):
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        raise ValueError("Quantity must be a whole number greater than zero.") from None
    if quantity <= 0:
        raise ValueError("Quantity must be greater than zero.")
    if direction not in ("in", "out"):
        raise ValueError("Direction must be in or out.")
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("Reason is required.")

    delta = quantity if direction == "in" else -quantity
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, name, stock_qty FROM products WHERE id=%s AND tenant_id=%s FOR UPDATE",
            (product_id, tid()),
        )
        product = cur.fetchone()
        if not product:
            raise ValueError("Product not found.")
        previous = int(product["stock_qty"] or 0)
        new_qty = previous + delta
        if new_qty < 0:
            raise ValueError("Adjustment would make stock negative.")
        cur.execute(
            "UPDATE products SET stock_qty=%s WHERE id=%s AND tenant_id=%s",
            (new_qty, product_id, tid()),
        )
        cur.execute(
            """
            INSERT INTO stock_movements
            (tenant_id, product_id, movement_type, quantity, reference_id, reference_type, remarks)
            VALUES (%s, %s, 'adjustment', %s, %s, 'adjustment', %s)
            """,
            (tid(), product_id, delta, product_id, reason[:255]),
        )
        write_audit_on_cursor(
            cur,
            "STOCK_ADJUSTMENT",
            "inventory",
            "product",
            product["id"],
            _adjustment_detail(product, direction, quantity, previous, new_qty, reason),
        )
        conn.commit()
        return new_qty
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
