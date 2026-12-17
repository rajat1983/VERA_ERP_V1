import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from pymysql.err import IntegrityError

from db import get_db_connection
from utils.dashboard_finance import unit_cost_on_invoice_edit
from utils.expiry import parse_date
from utils.ownership import require_customer, require_product
from utils.product_validate import INT_MAX, QTY, QTY_MAX, parse_decimal, parse_money
from utils.idempotency import parse_request_id
from utils.tenant import tid
from utils.totals import calculate_document_totals

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NON_FINITE = ("nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity")


def _parse_positive_id(value, label):
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError("%s is required." % label)
    if text.lower() in _NON_FINITE:
        raise ValueError("%s is not valid." % label)
    try:
        number = Decimal(text.replace(",", ""))
    except Exception as exc:
        raise ValueError("%s is not valid." % label) from exc
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError("%s is not valid." % label)
    as_int = int(number)
    if as_int <= 0 or as_int > INT_MAX:
        raise ValueError("%s is not valid." % label)
    return as_int


def _parse_sale_date(value):
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError("Sale date is required.")
    if not _DATE_RE.match(text):
        raise ValueError("Sale date must be a valid date (YYYY-MM-DD).")
    parsed = parse_date(text)
    if parsed is None:
        raise ValueError("Sale date is not a valid calendar date.")
    return parsed.isoformat()


def _parse_sale_qty(value):
    """Sales-only: reject more than 3 decimal places instead of rounding."""
    qty = parse_decimal(value, "Quantity", required=True, places=None)
    if qty is None or not qty.is_finite():
        raise ValueError("Quantity must be a finite number.")
    if qty < 0:
        raise ValueError("Quantity cannot be negative.")
    if qty > QTY_MAX:
        raise ValueError("Quantity cannot exceed %s." % QTY_MAX)
    if qty <= 0:
        raise ValueError("Quantity must be greater than zero.")
    exponent = qty.normalize().as_tuple().exponent
    if not isinstance(exponent, int):
        raise ValueError("Quantity must be a finite number.")
    if exponent < -3:
        raise ValueError("Quantity cannot have more than 3 decimal places.")
    try:
        return qty.quantize(QTY)
    except InvalidOperation as exc:
        raise ValueError("Quantity cannot exceed %s." % QTY_MAX) from exc


def _normalize_sale_items(items):
    normalized = []
    seen = set()
    for item in items or []:
        raw_pid = item.get("product_id")
        if raw_pid is None or str(raw_pid).strip() == "":
            continue
        product_id = _parse_positive_id(raw_pid, "Product")
        if product_id in seen:
            raise ValueError(
                "Same product cannot be added more than once in the same invoice."
            )
        seen.add(product_id)
        qty = _parse_sale_qty(item.get("qty"))
        price = parse_money(item.get("price"), "Price", required=True)
        normalized.append({"product_id": product_id, "qty": qty, "price": price})
    if not normalized:
        raise ValueError("At least one product is required.")
    return normalized


def _next_invoice_number(cur):
    year = datetime.now().strftime("%Y")
    lock_name = f"vera_invoice_{tid()}_{year}"
    cur.execute("SELECT GET_LOCK(%s, 10) AS locked", (lock_name,))
    lock = cur.fetchone()
    if not lock or not int(lock["locked"]):
        raise ValueError("Could not allocate invoice number. Please retry.")

    cur.execute(
        """
        SELECT invoice_no
        FROM sales
        WHERE tenant_id=%s AND invoice_no LIKE %s
        ORDER BY invoice_no DESC
        LIMIT 1
        FOR UPDATE
        """,
        (tid(), year + "%"),
    )
    row = cur.fetchone()
    if row and row["invoice_no"]:
        last_seq = int(str(row["invoice_no"])[-5:])
        next_seq = last_seq + 1
    else:
        next_seq = 1
    return f"{year}{next_seq:05d}", lock_name


def get_next_invoice_number():
    conn = get_db_connection()
    cur = conn.cursor()
    lock_name = None
    try:
        invoice, lock_name = _next_invoice_number(cur)
        return invoice
    finally:
        if lock_name:
            cur.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
        cur.close()
        conn.close()


def _sale_user_label():
    return "IFNULL(NULLIF(TRIM(u.full_name), ''), u.username)"


def _utf8(expr):
    return "CONVERT((%s) USING utf8mb4) COLLATE utf8mb4_unicode_ci" % expr


def _sale_filters(search, from_date, to_date, created_by, alias="s"):
    where = [
        "%s.tenant_id=%%s" % alias,
        (
            "(%s.invoice_no LIKE %%s OR c.name LIKE %%s OR IFNULL(u.full_name,'') LIKE %%s "
            "OR IFNULL(u.username,'') LIKE %%s)" % alias
        ),
    ]
    like = f"%{search or ''}%"
    params = [tid(), like, like, like, like]
    if from_date:
        where.append("%s.sale_date >= %%s" % alias)
        params.append(from_date)
    if to_date:
        where.append("%s.sale_date <= %%s" % alias)
        params.append(to_date)
    if created_by:
        where.append("%s.created_by = %%s" % alias)
        params.append(int(created_by))
    return " AND ".join(where), params


def _pos_list_available(cur):
    cur.execute(
        """
        SELECT COUNT(*) AS c FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='pos_sales'
        """
    )
    return cur.fetchone()["c"] > 0


def _pos_list_sql(search, from_date, to_date, created_by):
    like = f"%{search or ''}%"
    where = [
        "ps.tenant_id=%s",
        (
            "(ps.bill_no LIKE %s OR IFNULL(c.name, 'Walk-in') LIKE %s "
            "OR IFNULL(u.full_name,'') LIKE %s OR IFNULL(u.username,'') LIKE %s)"
        ),
    ]
    params = [tid(), like, like, like, like]
    if from_date:
        where.append("ps.sale_date >= %s")
        params.append(from_date)
    if to_date:
        where.append("ps.sale_date <= %s")
        params.append(to_date)
    if created_by:
        where.append("ps.created_by = %s")
        params.append(int(created_by))
    sql = """
        SELECT ps.id,
               %s AS invoice_no,
               %s AS sale_status,
               ps.sale_date,
               ps.total_amount,
               CAST(0 AS DECIMAL(10,2)) AS discount,
               ps.discount_amount,
               %s AS payment_status,
               %s AS customer_name,
               ps.created_by,
               %s AS generated_by,
               %s AS source
        FROM pos_sales ps
        LEFT JOIN customers c ON ps.customer_id = c.id AND c.tenant_id = ps.tenant_id
        LEFT JOIN users u ON u.id = ps.created_by AND u.tenant_id = ps.tenant_id
        WHERE %s
    """ % (
        _utf8("ps.bill_no"),
        _utf8("IFNULL(ps.sale_status, 'Confirmed')"),
        _utf8("ps.payment_status"),
        _utf8("IFNULL(c.name, 'Walk-in')"),
        _utf8(_sale_user_label()),
        _utf8("'pos'"),
        " AND ".join(where),
    )
    return sql, params


def _invoice_list_sql(search, from_date, to_date, created_by):
    where, params = _sale_filters(search, from_date, to_date, created_by, alias="s")
    sql = f"""
        SELECT s.id,
               {_utf8("s.invoice_no")} AS invoice_no,
               {_utf8("IFNULL(s.sale_status, 'Confirmed')")} AS sale_status,
               s.sale_date,
               s.total_amount,
               s.discount,
               s.discount_amount,
               {_utf8("s.payment_status")} AS payment_status,
               {_utf8("c.name")} AS customer_name,
               s.created_by,
               {_utf8(_sale_user_label())} AS generated_by,
               {_utf8("'invoice'")} AS source
        FROM sales s
        JOIN customers c ON s.customer_id = c.id AND c.tenant_id = s.tenant_id
        LEFT JOIN users u ON u.id = s.created_by AND u.tenant_id = s.tenant_id
        WHERE {where}
    """
    return sql, params


def _combined_sales_sql(cur, search, from_date, to_date, created_by):
    invoice_sql, invoice_params = _invoice_list_sql(search, from_date, to_date, created_by)
    if not _pos_list_available(cur):
        return invoice_sql, invoice_params
    pos_sql, pos_params = _pos_list_sql(search, from_date, to_date, created_by)
    sql = "SELECT * FROM (%s UNION ALL %s) AS listed" % (invoice_sql, pos_sql)
    return sql, invoice_params + pos_params


def get_all_sales(search, limit, offset, from_date=None, to_date=None, created_by=None):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sql, params = _combined_sales_sql(cur, search, from_date, to_date, created_by)
        params = list(params)
        params.extend([limit, offset])
        cur.execute(
            sql + " ORDER BY sale_date DESC, id DESC LIMIT %s OFFSET %s",
            params,
        )
        data = cur.fetchall()
        return list(data) if data else []
    finally:
        cur.close()
        conn.close()

def _find_sale_request(cur, request_id):
    cur.execute(
        """
        SELECT id FROM sales
        WHERE tenant_id=%s AND client_request_id=%s
        LIMIT 1
        """,
        (tid(), request_id),
    )
    return cur.fetchone()


def create_sale(customer_id, sale_date, remarks, discount, items, created_by=None, request_id=None):
    customer_id = _parse_positive_id(customer_id, "Customer")
    sale_date = _parse_sale_date(sale_date)
    lines = _normalize_sale_items(items)
    request_id = parse_request_id(request_id, required=False)

    conn = get_db_connection()
    cur = conn.cursor()
    lock_name = None

    try:
        if request_id:
            existing = _find_sale_request(cur, request_id)
            if existing:
                return existing["id"]
        require_customer(cur, customer_id, for_update=True, require_active=True)

        for item in lines:
            prod = require_product(
                cur,
                item["product_id"],
                for_update=True,
                require_active=True,
            )
            on_hand = Decimal(str(prod.get("stock_qty") or 0))
            if on_hand < item["qty"]:
                raise ValueError(
                    "Not enough stock for '%s'. Requested Qty: %s"
                    % (prod.get("name") or item["product_id"], item["qty"])
                )
            item["tax_rate"] = prod.get("tax_rate") or 0
            item["unit_cost"] = (
                prod["cost_price"] if prod.get("cost_price") is not None else 0
            )
            item["product_name"] = prod.get("name")
            item["product_description"] = prod.get("description")
            item["hsn_code"] = prod.get("hsn_code")
            item["unit"] = prod.get("unit")

        totals = calculate_document_totals(lines, discount)
        invoice_no, lock_name = _next_invoice_number(cur)

        cur.execute(
            """
            INSERT INTO sales
            (
                tenant_id,
                invoice_no,
                customer_id,
                sale_date,
                remarks,
                discount,
                discount_amount,
                gst_amount,
                total_amount,
                sale_status,
                payment_status,
                created_by,
                client_request_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Confirmed', 'Pending', %s, %s)
            """,
            (
                tid(),
                invoice_no,
                customer_id,
                sale_date,
                remarks,
                totals["discount_percent"],
                totals["discount_amount"],
                totals["gst_amount"],
                totals["grand_total"],
                created_by,
                request_id,
            ),
        )

        sale_id = cur.lastrowid

        for item in lines:
            cur.execute(
                """
                INSERT INTO sale_items
                (
                    tenant_id,
                    sale_id,
                    product_id,
                    qty,
                    price,
                    line_total,
                    unit_cost,
                    unit_cost_origin,
                    product_name,
                    product_description,
                    hsn_code,
                    unit,
                    tax_rate
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'captured', %s, %s, %s, %s, %s)
                """,
                (
                    tid(),
                    sale_id,
                    item["product_id"],
                    item["qty"],
                    item["price"],
                    item["line_total"],
                    item.get("unit_cost"),
                    item.get("product_name"),
                    item.get("product_description"),
                    item.get("hsn_code"),
                    item.get("unit"),
                    item.get("tax_rate"),
                ),
            )

            cur.execute(
                """
                UPDATE products
                SET stock_qty = stock_qty - %s
                WHERE id = %s
                  AND tenant_id = %s
                  AND stock_qty >= %s
                """,
                (item["qty"], item["product_id"], tid(), item["qty"]),
            )
            if cur.rowcount == 0:
                raise ValueError(
                    "Insufficient stock for Product ID %s." % item["product_id"]
                )

            cur.execute(
                """
                INSERT INTO stock_movements
                (
                    tenant_id,
                    product_id,
                    movement_type,
                    quantity,
                    reference_id,
                    reference_type
                )
                VALUES (%s, %s, 'sale', %s, %s, 'sale')
                """,
                (tid(), item["product_id"], -item["qty"], sale_id),
            )

        conn.commit()
        return sale_id

    except IntegrityError as exc:
        conn.rollback()
        text = str(exc).lower()
        if request_id and exc.args and exc.args[0] == 1062 and "client_request" in text:
            existing = _find_sale_request(cur, request_id)
            if existing:
                return existing["id"]
        raise
    except Exception:
        conn.rollback()
        raise

    finally:
        if lock_name:
            try:
                cur.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
            except Exception:
                pass
        cur.close()
        conn.close()

def get_product(id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT name FROM products WHERE id=%s AND tenant_id=%s", (id, tid()))
    pname = cur.fetchone()
    cur.close()
    conn.close()
    return pname


def get_sale_by_id(sale_id):

    conn = get_db_connection()
    cur = conn.cursor()

    # ============================
    # Sale Header
    # ============================

    cur.execute("""
        SELECT
            s.*,
            c.name AS customer_name,
            c.address,
            c.phone,
            c.email,
            c.gst_no AS customer_gstin,
            c.city AS customer_city,
            c.state AS customer_state,
            c.pincode AS customer_pincode,
            IFNULL(NULLIF(TRIM(u.full_name), ''), u.username) AS generated_by
        FROM sales s
        JOIN customers c
            ON s.customer_id = c.id AND c.tenant_id = s.tenant_id
        LEFT JOIN users u ON u.id = s.created_by
        WHERE s.id = %s AND s.tenant_id = %s
    """, (sale_id, tid()))

    sale = cur.fetchone()

    # ============================
    # Sale Items
    # ============================

    cur.execute("""
        SELECT
            si.id,
            si.tenant_id,
            si.sale_id,
            si.product_id,
            si.qty,
            si.price,
            si.line_total,
            si.unit_cost,
            si.unit_cost_origin,
            COALESCE(si.product_name, p.name) AS product_name,
            COALESCE(si.product_description, p.description) AS product_description,
            COALESCE(si.hsn_code, p.hsn_code) AS hsn_code,
            COALESCE(si.unit, p.unit) AS unit,
            COALESCE(si.tax_rate, p.tax_rate) AS tax_rate
        FROM sale_items si
        LEFT JOIN products p
            ON si.product_id = p.id AND p.tenant_id = si.tenant_id
        WHERE si.sale_id = %s AND si.tenant_id = %s
    """, (sale_id, tid()))

    items = cur.fetchall()

    cur.close()
    conn.close()

    return sale, items

def get_sale_items(sale_id):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT si.*, p.name AS product_name
        FROM sale_items si
        JOIN products p ON p.id = si.product_id AND p.tenant_id = si.tenant_id
        WHERE sale_id=%s AND si.tenant_id=%s
    """, (sale_id, tid()))

    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows

from db import get_db_connection
def update_sale(sale_id, customer_id, discount, items):

    conn = get_db_connection()
    cur = conn.cursor()
    
    try:
        cur.execute("SELECT sale_status FROM sales WHERE id=%s AND tenant_id=%s", (sale_id, tid()))
        existing = cur.fetchone()
        if not existing:
            raise ValueError("Sale not found.")
        if existing["sale_status"] == "Cancelled":
            raise ValueError("Cancelled sale cannot be edited.")

        require_customer(cur, customer_id)

        # ==========================================
        # Validate Duplicate Products
        # ==========================================

        product_ids = set()

        for item in items:

            product_id = str(item["product_id"])

            if product_id in product_ids:
                raise ValueError(
                    "Same product cannot be added more than once "
                    "in the same invoice."
                )

            product_ids.add(product_id)

        for item in items:
            cur.execute(
                "SELECT tax_rate, cost_price FROM products WHERE id=%s AND tenant_id=%s",
                (item["product_id"], tid()),
            )
            prod = cur.fetchone()
            item["tax_rate"] = float(prod["tax_rate"] if prod else 0)
            item["_current_cost"] = float(prod["cost_price"] if prod and prod["cost_price"] is not None else 0)

        totals = calculate_document_totals(items, discount)

        # ==========================================
        # 1. Get Existing Sale Items
        # ==========================================

        cur.execute("""
            SELECT product_id, qty, unit_cost, unit_cost_origin
            FROM sale_items
            WHERE sale_id = %s AND tenant_id = %s
        """, (sale_id, tid()))

        old_items = cur.fetchall()
        old_by_product = {int(row["product_id"]): row for row in old_items}

        for item in items:
            cost, origin = unit_cost_on_invoice_edit(
                old_by_product.get(int(item["product_id"])),
                item["_current_cost"],
            )
            item["unit_cost"] = cost
            item["unit_cost_origin"] = origin

        # ==========================================
        # 2. Restore Old Stock
        # ==========================================

        for item in old_items:

            cur.execute("""
                UPDATE products
                SET stock_qty = stock_qty + %s
                WHERE id = %s AND tenant_id = %s
            """, (
                item["qty"],
                item["product_id"],
                tid(),
            ))

            if cur.rowcount == 0:
                raise ValueError(
                    f"Unable to restore stock for "
                    f"Product ID {item['product_id']}"
                )

            # Stock Movement - Reverse Old Sale
            cur.execute("""
                INSERT INTO stock_movements
                (
                    tenant_id,
                    product_id,
                    movement_type,
                    quantity,
                    reference_id,
                    reference_type
                )
                VALUES
                (
                    %s,
                    %s,
                    'sale',
                    %s,
                    %s,
                    'sale'
                )
            """, (
                tid(),
                item["product_id"],
                item["qty"],
                sale_id
            ))

        # ==========================================
        # 3. Remove Existing Sale Items
        # ==========================================

        cur.execute("""
            DELETE FROM sale_items
            WHERE sale_id = %s AND tenant_id = %s
        """, (sale_id, tid()))

        # ==========================================
        # 4. Update Sale Header
        # ==========================================

        cur.execute("""
            UPDATE sales
            SET customer_id = %s,
                discount = %s,
                discount_amount = %s,
                gst_amount = %s,
                total_amount = %s
            WHERE id = %s AND tenant_id = %s
        """, (
            customer_id,
            totals["discount_percent"],
            totals["discount_amount"],
            totals["gst_amount"],
            totals["grand_total"],
            sale_id,
            tid(),
        ))

        if cur.rowcount == 0:
            cur.execute(
                """
                SELECT invoice_no
                FROM sales
                WHERE id = %s AND tenant_id = %s
                """,
                (sale_id, tid()),
            )
            sale = cur.fetchone()
            if not sale:
                raise ValueError(f"Invoice #{sale_id} could not be updated.")
            # Unchanged header values yield rowcount 0; the invoice still belongs to this tenant.

        # ==========================================
        # 5. Insert New Sale Items
        #    + Reduce Stock
        # ==========================================

        for item in items:

            # Reduce stock atomically
            cur.execute("""
                UPDATE products
                SET stock_qty = stock_qty - %s
                WHERE id = %s
                  AND tenant_id = %s
                  AND stock_qty >= %s
            """, (
                item["qty"],
                item["product_id"],
                tid(),
                item["qty"]
            ))

            if cur.rowcount == 0:
                raise ValueError(
                    f"Insufficient stock for "
                    f"Product ID {item['product_id']}."
                )

            # Insert Sale Item
            cur.execute("""
                INSERT INTO sale_items
                (
                    tenant_id,
                    sale_id,
                    product_id,
                    qty,
                    price,
                    line_total,
                    unit_cost,
                    unit_cost_origin
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                tid(),
                sale_id,
                item["product_id"],
                item["qty"],
                item["price"],
                item["line_total"],
                item.get("unit_cost"),
                item.get("unit_cost_origin"),
            ))

            # Stock Movement - New Sale Quantity
            cur.execute("""
                INSERT INTO stock_movements
                (
                    tenant_id,
                    product_id,
                    movement_type,
                    quantity,
                    reference_id,
                    reference_type
                )
                VALUES
                (
                    %s,
                    %s,
                    'sale',
                    %s,
                    %s,
                    'sale'
                )
            """, (
                tid(),
                item["product_id"],
                -item["qty"],
                sale_id
            ))

        # ==========================================
        # 6. Commit Everything
        # ==========================================

        conn.commit()

    except Exception:

        # ==========================================
        # Rollback Everything
        # ==========================================

        conn.rollback()
        raise

    finally:

        cur.close()
        conn.close()

def get_sale_count(search, from_date=None, to_date=None, created_by=None):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sql, params = _combined_sales_sql(cur, search, from_date, to_date, created_by)
        cur.execute("SELECT COUNT(*) AS total FROM (%s) AS listed" % sql, params)
        return int(cur.fetchone()["total"] or 0)
    finally:
        cur.close()
        conn.close()

def sale_search(q):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, invoice_no, customer_id , sale_date,total_amount,discount FROM sales WHERE tenant_id=%s AND invoice_no LIKE %s """, (tid(), f"%{q}%"))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows

def reduce_stock(product_id, qty):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
    UPDATE products
    SET stock_qty = stock_qty - %s
    WHERE id=%s AND tenant_id=%s AND stock_qty >= %s
    """, (qty, product_id, tid(), qty))

    if cur.rowcount == 0:
        raise Exception("Insufficient stock!")

    conn.commit()
    cur.close()
    conn.close()
def check_stock(product_id, qty):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT stock_qty 
        FROM products 
        WHERE id=%s AND tenant_id=%s
    """, (product_id, tid()))

    row = cur.fetchone()

    cur.close()
    conn.close()

    if not row:
        return False
    
    return row["stock_qty"] >= qty

def cancel_sale(sale_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT sale_status
            FROM sales
            WHERE id = %s AND tenant_id = %s
            FOR UPDATE
            """,
            (sale_id, tid()),
        )
        sale = cur.fetchone()
        if not sale:
            raise ValueError("Sale not found.")
        if (sale.get("sale_status") or "Confirmed") == "Cancelled":
            raise ValueError("Sale is already cancelled.")

        cur.execute(
            """
            SELECT product_id, qty
            FROM sale_items
            WHERE sale_id = %s AND tenant_id = %s
            """,
            (sale_id, tid()),
        )
        items = cur.fetchall() or []
        if not items:
            raise ValueError("Sale has no items to cancel.")

        for item in items:
            if not item.get("product_id"):
                continue
            cur.execute(
                """
                UPDATE products
                SET stock_qty = stock_qty + %s
                WHERE id = %s AND tenant_id = %s
                """,
                (item["qty"], item["product_id"], tid()),
            )
            if cur.rowcount == 0:
                raise ValueError(
                    "Unable to restore stock for Product ID %s." % item["product_id"]
                )
            cur.execute(
                """
                INSERT INTO stock_movements
                (tenant_id, product_id, movement_type, quantity, reference_id, reference_type)
                VALUES (%s, %s, 'sale', %s, %s, 'sale')
                """,
                (tid(), item["product_id"], item["qty"], sale_id),
            )

        cur.execute(
            """
            UPDATE sales
            SET sale_status = 'Cancelled'
            WHERE id = %s AND tenant_id = %s
              AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled'
            """,
            (sale_id, tid()),
        )
        if cur.rowcount == 0:
            raise ValueError("Unable to cancel Sale ID %s." % sale_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

def get_sales_summary(from_date=None, to_date=None, created_by=None, search=""):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sql, params = _combined_sales_sql(cur, search, from_date, to_date, created_by)
        cur.execute(
            """
            SELECT
                COUNT(CASE WHEN listed.sale_status = 'Confirmed' THEN 1 END) AS total_sales,
                COUNT(CASE WHEN listed.sale_status = 'Confirmed' AND listed.sale_date = CURDATE() THEN 1 END) AS today_sales,
                COALESCE(SUM(CASE WHEN listed.sale_status = 'Confirmed' THEN listed.total_amount ELSE 0 END), 0) AS total_revenue,
                COUNT(CASE WHEN listed.sale_status = 'Cancelled' THEN 1 END) AS cancelled_sales,
                COALESCE(SUM(CASE WHEN listed.sale_status = 'Cancelled' THEN listed.total_amount ELSE 0 END), 0) AS cancelled_amount
            FROM (%s) AS listed
            """
            % sql,
            params,
        )
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()