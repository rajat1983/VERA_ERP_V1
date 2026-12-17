import re
from datetime import date, datetime
from decimal import Decimal

from pymysql.err import IntegrityError

from db import get_db_connection
from models import service_model
from utils.audit import write_audit_on_cursor
from utils.ownership import require_customer
from utils.product_validate import MONEY, MONEY_MAX, parse_money, parse_qty
from utils.tenant import tid
from utils.totals import calculate_document_totals

PAYMENT_TOLERANCE = Decimal("0.05")
QUICK_NAME_MAX = 200
INELIGIBLE_PRODUCT_TYPES = frozenset(("raw_material", "service", "raw"))
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _num(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _money_float(value):
    return float(Decimal(str(value)).quantize(MONEY))


def _parse_positive_qty(value):
    qty = parse_qty(value, "Quantity", required=True)
    if qty <= 0:
        raise ValueError("Each cart line needs a quantity greater than zero.")
    return qty


def _parse_customer_id(value):
    if value in (None, "", False):
        return None
    text = str(value).strip()
    if text == "":
        return None
    try:
        customer_id = int(text)
    except (TypeError, ValueError):
        raise ValueError("Customer is not valid.")
    if customer_id <= 0:
        raise ValueError("Customer is not valid.")
    return customer_id


def _parse_line_id(value, label):
    try:
        line_id = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("%s is not valid." % label)
    if line_id <= 0:
        raise ValueError("%s is not valid." % label)
    return line_id


def _saleable_type_sql(alias=""):
    prefix = ("%s." % alias) if alias else ""
    listed = ", ".join("'%s'" % name for name in sorted(INELIGIBLE_PRODUCT_TYPES))
    return "LOWER(IFNULL(%sproduct_type, 'finished_goods')) NOT IN (%s)" % (prefix, listed)


def _parse_request_id(value):
    text = (value or "").strip()
    if not REQUEST_ID_RE.fullmatch(text):
        raise ValueError("Checkout request is not valid.")
    return text


def _find_checkout(cur, request_id, lock=False):
    sql = """
        SELECT id, bill_no, subtotal, discount_amount, gst_amount, total_amount
        FROM pos_sales
        WHERE tenant_id=%s AND checkout_request_id=%s
        LIMIT 1
    """
    if lock:
        sql += " FOR UPDATE"
    cur.execute(sql, (tid(), request_id))
    return cur.fetchone()


def _sale_payload(row):
    return {
        "id": row["id"],
        "bill_no": row["bill_no"],
        "grand_total": float(row["total_amount"]),
        "gst_amount": float(row["gst_amount"]),
        "discount_amount": float(row["discount_amount"]),
        "subtotal": float(row["subtotal"]),
    }


def _duplicate_checkout(exc):
    code = exc.args[0] if exc.args else None
    text = str(exc).lower()
    return code == 1062 and ("checkout_request" in text or "uq_pos_sales_tenant_request" in text)


def catalog(kind="product", category="", search=""):
    kind = (kind or "product").lower()
    if kind == "service":
        rows = service_model.active_catalog(search, category)
        items = []
        for row in rows:
            items.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "sku": row.get("category") or "",
                    "image": "",
                    "price": _num(row["price"]),
                    "stock_qty": 99999,
                    "tax_rate": 0,
                    "unit": row["unit"] or "page",
                    "category": row.get("category") or "",
                    "product_type": "service",
                }
            )
        return items
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        where = ["p.tenant_id=%s", "LOWER(IFNULL(p.status, 'active')) = 'active'", _saleable_type_sql("p")]
        params = [tid()]
        if category:
            where.append("p.category = %s")
            params.append(category)
        search = (search or "").strip()
        if search:
            where.append("(p.name LIKE %s OR IFNULL(p.sku, '') LIKE %s)")
            like = f"%{search}%"
            params.extend([like, like])
        cur.execute(
            f"""
            SELECT p.id, p.name, p.sku, p.image, p.selling_price, p.stock_qty, p.tax_rate,
                   p.unit, p.category, p.product_type
            FROM products p
            WHERE {" AND ".join(where)}
            ORDER BY p.name
            LIMIT 200
            """,
            params,
        )
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    items = []
    for row in rows:
        items.append(
            {
                "id": row["id"],
                "name": row["name"],
                "sku": row["sku"] or "",
                "image": row["image"] or "",
                "price": _num(row["selling_price"]),
                "stock_qty": _num(row["stock_qty"]),
                "tax_rate": _num(row["tax_rate"]),
                "unit": row["unit"] or "pcs",
                "category": row.get("category") or "",
                "product_type": row.get("product_type") or "finished_goods",
            }
        )
    return items


def categories():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT DISTINCT category
            FROM products
            WHERE tenant_id=%s
              AND category IS NOT NULL AND TRIM(category) <> ''
              AND LOWER(IFNULL(status, 'active')) = 'active'
              AND """
            + _saleable_type_sql()
            + """
            ORDER BY category
            """,
            (tid(),),
        )
        return [r["category"] for r in cur.fetchall()]
    finally:
        cur.close()
        conn.close()


def current_session(user_id):
    if not user_id:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, user_id, business_date, started_at, status
            FROM pos_sessions
            WHERE user_id=%s AND tenant_id=%s AND status='open'
            ORDER BY id DESC
            LIMIT 1
            """,
            (user_id, tid()),
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    if not row:
        return None
    biz = row["business_date"]
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "business_date": biz.isoformat() if hasattr(biz, "isoformat") else str(biz),
        "started_at": row["started_at"].isoformat(sep=" ") if row["started_at"] else None,
        "status": row["status"],
    }


def start_session(user_id):
    today = date.today()
    existing = current_session(user_id)
    if existing:
        return existing
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO pos_sessions (tenant_id, user_id, business_date, started_at, status)
            VALUES (%s, %s, %s, %s, 'open')
            """,
            (tid(), user_id, today, datetime.now()),
        )
        conn.commit()
        session_id = cur.lastrowid
    except Exception:
        conn.rollback()
        existing = current_session(user_id)
        if existing:
            return existing
        raise
    finally:
        cur.close()
        conn.close()
    return current_session(user_id) or {
        "id": session_id,
        "user_id": user_id,
        "business_date": today.isoformat(),
        "status": "open",
    }


def _next_bill_no(cur):
    year = datetime.now().strftime("%Y")
    lock_name = f"vera_pos_bill_{tid()}_{year}"
    cur.execute("SELECT GET_LOCK(%s, 10) AS locked", (lock_name,))
    lock = cur.fetchone()
    if not lock or not int(lock["locked"]):
        raise ValueError("Could not allocate POS bill number. Please retry.")
    try:
        cur.execute(
            """
            SELECT bill_no FROM pos_sales
            WHERE tenant_id=%s AND bill_no LIKE %s
            ORDER BY bill_no DESC
            LIMIT 1
            FOR UPDATE
            """,
            (tid(), "POS" + year + "%"),
        )
        row = cur.fetchone()
        if row and row["bill_no"]:
            last_seq = int(str(row["bill_no"])[-5:])
            next_seq = last_seq + 1
        else:
            next_seq = 1
        return f"POS{year}{next_seq:05d}", lock_name
    except Exception:
        cur.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
        raise


def _prepare_cart_lines(cur, items):
    prepared = []
    needed_qty = {}
    for raw in items:
        item_type = (raw.get("item_type") or "").strip().lower()
        if item_type not in ("product", "service", "quick"):
            raise ValueError("Each cart line must be a product, service, or quick sale.")
        qty = _parse_positive_qty(raw.get("qty"))
        if item_type == "product":
            if raw.get("product_id") in (None, ""):
                raise ValueError("Product is required.")
            product_id = _parse_line_id(raw.get("product_id"), "Product")
            cur.execute(
                """
                SELECT id, name, stock_qty, tax_rate, selling_price, cost_price, status, product_type
                FROM products
                WHERE id=%s AND tenant_id=%s
                FOR UPDATE
                """,
                (product_id, tid()),
            )
            product = cur.fetchone()
            if not product:
                raise ValueError("A product in the cart is no longer available.")
            if str(product.get("status") or "active").strip().lower() != "active":
                raise ValueError("Inactive products cannot be sold on POS.")
            ptype = str(product.get("product_type") or "finished_goods").strip().lower()
            if ptype in INELIGIBLE_PRODUCT_TYPES:
                raise ValueError("This product type cannot be sold on POS.")
            price = parse_money(product.get("selling_price"), "Selling price", default=Decimal("0"))
            tax_rate = parse_money(product.get("tax_rate"), "Tax rate", default=Decimal("0"))
            needed_qty[product_id] = needed_qty.get(product_id, Decimal("0")) + qty
            prepared.append(
                {
                    "product_id": product_id,
                    "item_type": "product",
                    "name": product["name"],
                    "qty": qty,
                    "price": price,
                    "tax_rate": tax_rate,
                    "unit_cost": parse_money(product.get("cost_price"), "Cost price", default=Decimal("0")),
                    "unit_cost_origin": "captured",
                }
            )
        elif item_type == "service":
            if raw.get("product_id") in (None, ""):
                raise ValueError("Service is required.")
            service_id = _parse_line_id(raw.get("product_id"), "Service")
            cur.execute(
                """
                SELECT id, name, price, is_active
                FROM services
                WHERE id=%s AND tenant_id=%s
                FOR UPDATE
                """,
                (service_id, tid()),
            )
            service = cur.fetchone()
            if not service:
                raise ValueError("A service in the cart is no longer available.")
            if not service.get("is_active"):
                raise ValueError("Inactive services cannot be sold on POS.")
            prepared.append(
                {
                    "product_id": service_id,
                    "item_type": "service",
                    "name": service["name"],
                    "qty": qty,
                    "price": parse_money(service.get("price"), "Service price", default=Decimal("0")),
                    "tax_rate": Decimal("0"),
                    "unit_cost": None,
                    "unit_cost_origin": None,
                }
            )
        else:
            if raw.get("product_id") not in (None, "", 0, "0"):
                raise ValueError("Quick sale items cannot reference a product or service.")
            name = (raw.get("name") or "").strip()
            if not name:
                raise ValueError("Quick sale items need a name.")
            if len(name) > QUICK_NAME_MAX:
                raise ValueError("Quick sale name is too long.")
            price = parse_money(raw.get("price"), "Quick sale price", required=True)
            prepared.append(
                {
                    "product_id": None,
                    "item_type": "quick",
                    "name": name,
                    "qty": qty,
                    "price": price,
                    "tax_rate": Decimal("0"),
                    "unit_cost": None,
                    "unit_cost_origin": None,
                }
            )
    for product_id, total_qty in needed_qty.items():
        cur.execute(
            "SELECT name, stock_qty FROM products WHERE id=%s AND tenant_id=%s FOR UPDATE",
            (product_id, tid()),
        )
        product = cur.fetchone()
        if not product:
            raise ValueError("A product in the cart is no longer available.")
        stock = parse_qty(product["stock_qty"], "Stock", default=Decimal("0"))
        if stock < total_qty:
            raise ValueError("Insufficient stock for %s." % product["name"])
    return prepared


def _totals_for_prepared(prepared, discount_amount):
    lines = []
    for item in prepared:
        lines.append(
            {
                "qty": float(item["qty"]),
                "price": _money_float(item["price"]),
                "tax_rate": _money_float(item["tax_rate"]),
            }
        )
    subtotal = sum(Decimal(str(line["qty"])) * Decimal(str(line["price"])) for line in lines)
    discount_amount = parse_money(discount_amount, "Discount", default=Decimal("0"))
    if discount_amount > subtotal:
        raise ValueError("Discount cannot exceed subtotal.")
    percent = (float(discount_amount / subtotal * 100) if subtotal else 0)
    totals = calculate_document_totals(lines, percent)
    for src, item in zip(lines, prepared):
        item["line_total"] = src["line_total"]
        item["line_gst"] = src["line_gst"]
        item["qty"] = float(item["qty"])
        item["price"] = _money_float(item["price"])
        item["tax_rate"] = _money_float(item["tax_rate"])
        if item.get("unit_cost") is not None:
            item["unit_cost"] = _money_float(item["unit_cost"])
    return totals


def _clean_payments(payment_mode, payments, grand):
    payment_mode = (payment_mode or "cash").lower()
    if payment_mode not in ("cash", "upi", "split"):
        raise ValueError("Choose Cash, UPI, or split payment.")
    grand_dec = Decimal(str(grand)).quantize(MONEY)
    if payment_mode != "split":
        return payment_mode, [{"mode": payment_mode, "amount": float(grand_dec)}], float(grand_dec)
    cleaned = []
    paid = Decimal("0")
    for pay in payments or []:
        mode = (pay.get("mode") or pay.get("payment_mode") or "").lower()
        amount = parse_money(pay.get("amount"), "Payment amount", default=Decimal("0"))
        if amount <= 0:
            continue
        if mode not in ("cash", "upi"):
            raise ValueError("Split payments must be Cash or UPI.")
        cleaned.append({"mode": mode, "amount": float(amount)})
        paid += amount
    if abs(paid - grand_dec) > PAYMENT_TOLERANCE:
        raise ValueError("Payment total must match the grand total.")
    if not cleaned:
        raise ValueError("Payment total must match the grand total.")
    return payment_mode, cleaned, float(paid)


def complete_sale(user_id, customer_id, items, discount_amount, payment_mode, payments, request_id=None):
    if not user_id:
        raise ValueError("Sign in required.")
    request_id = _parse_request_id(request_id)
    session_row = current_session(user_id)
    if not session_row:
        raise ValueError("Start the business day first.")
    if not items:
        raise ValueError("Add at least one item to the cart.")
    customer_id = _parse_customer_id(customer_id)

    conn = get_db_connection()
    cur = conn.cursor()
    lock_name = None
    try:
        cur.execute(
            """
            SELECT id FROM pos_sessions
            WHERE id=%s AND user_id=%s AND tenant_id=%s AND status='open'
            FOR UPDATE
            """,
            (session_row["id"], user_id, tid()),
        )
        if not cur.fetchone():
            raise ValueError("Start the business day first.")
        existing = _find_checkout(cur, request_id, lock=True)
        if existing:
            return _sale_payload(existing)
        if customer_id:
            require_customer(cur, customer_id)
        prepared = _prepare_cart_lines(cur, items)
        totals = _totals_for_prepared(prepared, discount_amount)
        payment_mode, cleaned_payments, paid = _clean_payments(
            payment_mode, payments, totals["grand_total"]
        )

        bill_no, lock_name = _next_bill_no(cur)
        cur.execute(
            """
            INSERT INTO pos_sales
            (tenant_id, bill_no, session_id, customer_id, sale_date, subtotal, discount_amount,
             gst_amount, total_amount, payment_mode, paid_amount, payment_status, created_by,
             checkout_request_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'Paid', %s, %s)
            """,
            (
                tid(),
                bill_no,
                session_row["id"],
                customer_id,
                date.today(),
                totals["subtotal"],
                totals["discount_amount"],
                totals["gst_amount"],
                totals["grand_total"],
                payment_mode,
                paid,
                user_id,
                request_id,
            ),
        )
        sale_id = cur.lastrowid

        for item in prepared:
            cur.execute(
                """
                INSERT INTO pos_sale_items
                (tenant_id, pos_sale_id, product_id, item_type, name, qty, price, tax_rate, line_total, line_gst, unit_cost, unit_cost_origin)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tid(),
                    sale_id,
                    item["product_id"],
                    item["item_type"],
                    item["name"],
                    item["qty"],
                    item["price"],
                    item["tax_rate"],
                    item["line_total"],
                    item["line_gst"],
                    item.get("unit_cost") if item.get("item_type") == "product" else None,
                    "captured" if item.get("item_type") == "product" else None,
                ),
            )
            if item["item_type"] == "product" and item["product_id"]:
                cur.execute(
                    """
                    UPDATE products
                    SET stock_qty = stock_qty - %s
                    WHERE id = %s AND tenant_id = %s AND stock_qty >= %s
                    """,
                    (item["qty"], item["product_id"], tid(), item["qty"]),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"Insufficient stock for {item['name']}.")
                cur.execute(
                    """
                    INSERT INTO stock_movements
                    (tenant_id, product_id, movement_type, quantity, reference_id, reference_type)
                    VALUES (%s, %s, 'sale', %s, %s, 'pos')
                    """,
                    (tid(), item["product_id"], -item["qty"], sale_id),
                )

        for pay in cleaned_payments:
            cur.execute(
                """
                INSERT INTO pos_payments (tenant_id, pos_sale_id, payment_mode, amount)
                VALUES (%s, %s, %s, %s)
                """,
                (tid(), sale_id, pay["mode"], pay["amount"]),
            )

        write_audit_on_cursor(cur, "CREATE", "pos", "sale", sale_id, bill_no)
        conn.commit()
        return {
            "id": sale_id,
            "bill_no": bill_no,
            "grand_total": totals["grand_total"],
            "gst_amount": totals["gst_amount"],
            "discount_amount": totals["discount_amount"],
            "subtotal": totals["subtotal"],
        }
    except IntegrityError as exc:
        conn.rollback()
        if not _duplicate_checkout(exc):
            raise
        existing = _find_checkout(cur, request_id)
        if existing:
            return _sale_payload(existing)
        raise ValueError("Could not complete the sale. Please retry.")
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


def get_pos_sale_by_id(pos_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT
                ps.*,
                IFNULL(c.name, 'Walk-in') AS customer_name,
                c.address,
                c.phone,
                c.email,
                c.gst_no AS customer_gstin,
                c.city AS customer_city,
                c.state AS customer_state,
                c.pincode AS customer_pincode,
                IFNULL(NULLIF(TRIM(u.full_name), ''), u.username) AS generated_by
            FROM pos_sales ps
            LEFT JOIN customers c
                ON ps.customer_id = c.id AND c.tenant_id = ps.tenant_id
            LEFT JOIN users u ON u.id = ps.created_by AND u.tenant_id = ps.tenant_id
            WHERE ps.id = %s AND ps.tenant_id = %s
            """,
            (pos_id, tid()),
        )
        sale = cur.fetchone()
        if not sale:
            return None, []
        cur.execute(
            """
            SELECT
                psi.id,
                psi.pos_sale_id,
                psi.product_id,
                psi.item_type,
                psi.name AS product_name,
                psi.qty,
                psi.price,
                psi.tax_rate,
                psi.line_total,
                psi.line_gst,
                CASE
                    WHEN psi.item_type = 'product' THEN COALESCE(p.hsn_code, '')
                    ELSE ''
                END AS hsn_code,
                CASE
                    WHEN psi.item_type = 'product' THEN COALESCE(p.unit, '')
                    WHEN psi.item_type = 'service' THEN COALESCE(sv.unit, '')
                    ELSE ''
                END AS unit
            FROM pos_sale_items psi
            LEFT JOIN products p
                ON psi.item_type = 'product'
               AND psi.product_id = p.id
               AND p.tenant_id = psi.tenant_id
            LEFT JOIN services sv
                ON psi.item_type = 'service'
               AND psi.product_id = sv.id
               AND sv.tenant_id = psi.tenant_id
            WHERE psi.pos_sale_id = %s AND psi.tenant_id = %s
            ORDER BY psi.id
            """,
            (pos_id, tid()),
        )
        items = [dict(row) for row in (cur.fetchall() or [])]
        sale = dict(sale)
        sale["source"] = "pos"
        sale["invoice_no"] = sale.get("bill_no")
        sale["sale_status"] = sale.get("sale_status") or "Confirmed"
        subtotal = Decimal(str(sale.get("subtotal") or 0))
        discount_amount = Decimal(str(sale.get("discount_amount") or 0))
        if subtotal > 0:
            sale["discount"] = float(
                (discount_amount * Decimal("100") / subtotal).quantize(Decimal("0.01"))
            )
        else:
            sale["discount"] = 0
        return sale, list(items)
    finally:
        cur.close()
        conn.close()


def cancel_pos_sale(pos_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, sale_status
            FROM pos_sales
            WHERE id = %s AND tenant_id = %s
            FOR UPDATE
            """,
            (pos_id, tid()),
        )
        sale = cur.fetchone()
        if not sale:
            raise ValueError("POS bill not found.")
        if (sale.get("sale_status") or "Confirmed") == "Cancelled":
            raise ValueError("POS bill is already cancelled.")

        cur.execute(
            """
            SELECT product_id, qty, item_type
            FROM pos_sale_items
            WHERE pos_sale_id = %s AND tenant_id = %s
            """,
            (pos_id, tid()),
        )
        items = cur.fetchall() or []
        if not items:
            raise ValueError("POS bill has no items to cancel.")

        for item in items:
            if (item.get("item_type") or "product") != "product" or not item.get("product_id"):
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
                VALUES (%s, %s, 'sale', %s, %s, 'pos')
                """,
                (tid(), item["product_id"], item["qty"], pos_id),
            )

        cur.execute(
            """
            UPDATE pos_sales
            SET sale_status = 'Cancelled'
            WHERE id = %s AND tenant_id = %s
            """,
            (pos_id, tid()),
        )
        if cur.rowcount == 0:
            raise ValueError("Unable to cancel POS bill.")
        # Payment rows stay on the bill. Cancellation restores stock and marks the
        # bill cancelled. Refunds are a separate document.
        write_audit_on_cursor(cur, "CANCEL", "pos", "sale", pos_id, "cancelled")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _find_refund(cur, pos_id=None, request_id=None):
    if request_id:
        cur.execute(
            """
            SELECT id, pos_sale_id, amount FROM pos_refunds
            WHERE tenant_id=%s AND client_request_id=%s LIMIT 1
            """,
            (tid(), request_id),
        )
        row = cur.fetchone()
        if row:
            return row
    if pos_id:
        cur.execute(
            """
            SELECT id, pos_sale_id, amount FROM pos_refunds
            WHERE tenant_id=%s AND pos_sale_id=%s LIMIT 1
            """,
            (tid(), pos_id),
        )
        return cur.fetchone()
    return None


def refund_pos_sale(pos_id, request_id, user_id=None):
    """Restore stock when needed and record the money leaving the shop."""
    from utils.idempotency import parse_request_id

    request_id = parse_request_id(request_id, required=True)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        existing = _find_refund(cur, pos_id, request_id)
        if existing:
            return {"id": existing["id"], "amount": existing["amount"], "replayed": True}
        cur.execute(
            """
            SELECT id, sale_status, paid_amount, total_amount
            FROM pos_sales WHERE id=%s AND tenant_id=%s FOR UPDATE
            """,
            (pos_id, tid()),
        )
        sale = cur.fetchone()
        if not sale:
            raise ValueError("POS bill not found.")
        status = sale.get("sale_status") or "Confirmed"
        if status != "Cancelled":
            cur.execute(
                """
                SELECT product_id, qty, item_type FROM pos_sale_items
                WHERE pos_sale_id=%s AND tenant_id=%s
                """,
                (pos_id, tid()),
            )
            for item in cur.fetchall() or []:
                if (item.get("item_type") or "product") != "product" or not item.get("product_id"):
                    continue
                cur.execute(
                    """
                    UPDATE products SET stock_qty = stock_qty + %s
                    WHERE id=%s AND tenant_id=%s
                    """,
                    (item["qty"], item["product_id"], tid()),
                )
                cur.execute(
                    """
                    INSERT INTO stock_movements
                    (tenant_id, product_id, movement_type, quantity, reference_id, reference_type)
                    VALUES (%s, %s, 'sale', %s, %s, 'pos')
                    """,
                    (tid(), item["product_id"], item["qty"], pos_id),
                )
            cur.execute(
                """
                UPDATE pos_sales SET sale_status='Cancelled'
                WHERE id=%s AND tenant_id=%s
                """,
                (pos_id, tid()),
            )
        amount = sale.get("paid_amount")
        if amount is None:
            amount = sale.get("total_amount") or 0
        cur.execute(
            """
            INSERT INTO pos_refunds (tenant_id, pos_sale_id, amount, client_request_id, created_by)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (tid(), pos_id, amount, request_id, user_id),
        )
        refund_id = cur.lastrowid
        write_audit_on_cursor(cur, "REFUND", "pos", "sale", pos_id, "refund %s" % refund_id)
        conn.commit()
        return {"id": refund_id, "amount": amount, "replayed": False}
    except IntegrityError as exc:
        conn.rollback()
        if exc.args and exc.args[0] == 1062:
            existing = _find_refund(cur, pos_id, request_id)
            if existing:
                return {"id": existing["id"], "amount": existing["amount"], "replayed": True}
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def close_session(user_id, opening_float, counted_cash):
    from utils.product_validate import parse_money

    opening = parse_money(opening_float, "Opening float", default=Decimal("0"))
    counted = parse_money(counted_cash, "Counted cash")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id FROM pos_sessions
            WHERE user_id=%s AND tenant_id=%s AND status='open'
            ORDER BY id DESC LIMIT 1 FOR UPDATE
            """,
            (user_id, tid()),
        )
        session_row = cur.fetchone()
        if not session_row:
            raise ValueError("Start the business day first.")
        cur.execute(
            """
            SELECT IFNULL(SUM(pp.amount), 0) AS cash_in
            FROM pos_payments pp
            INNER JOIN pos_sales ps ON ps.id = pp.pos_sale_id AND ps.tenant_id = pp.tenant_id
            WHERE ps.session_id=%s AND ps.tenant_id=%s
              AND LOWER(pp.payment_mode)='cash'
              AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
            """,
            (session_row["id"], tid()),
        )
        cash_in = Decimal(str(cur.fetchone()["cash_in"] or 0))
        expected = (opening + cash_in).quantize(Decimal("0.01"))
        variance = (counted - expected).quantize(Decimal("0.01"))
        cur.execute(
            """
            UPDATE pos_sessions
            SET status='closed', ended_at=%s, opening_float=%s, counted_cash=%s,
                expected_cash=%s, variance_amount=%s
            WHERE id=%s AND tenant_id=%s
            """,
            (datetime.now(), opening, counted, expected, variance, session_row["id"], tid()),
        )
        write_audit_on_cursor(
            cur, "UPDATE", "pos", "session", session_row["id"], "day close variance %s" % variance
        )
        conn.commit()
        return {
            "id": session_row["id"],
            "expected_cash": expected,
            "counted_cash": counted,
            "variance": variance,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

