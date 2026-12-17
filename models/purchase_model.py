from decimal import Decimal

from flask import g
from pymysql.err import IntegrityError

from db import get_db_connection
from utils.expiry import expiry_status, parse_date
from utils.ownership import assert_purchase_vendor, bump_stock, record_movement, require_product
from utils.product_validate import parse_money, parse_qty, parse_tax_rate
from utils.schema import purchase_invoice_uniques_ready
from utils.shop_type import requires_batch_expiry
from utils.tenant import tid
from utils.totals import (
    calculate_document_totals,
    exclusive_purchase_line_amount,
    purchase_inclusive_line_total,
)

PURCHASE_STOCK_INELIGIBLE_TYPES = frozenset(("service",))


def _parse_vendor_id(value):
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError("Vendor is required.")
    try:
        vendor_id = int(text)
    except (TypeError, ValueError) as exc:
        raise ValueError("Vendor is not valid.") from exc
    if vendor_id <= 0:
        raise ValueError("Vendor is not valid.")
    return vendor_id


def _parse_product_id(value):
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError("Product is required.")
    try:
        product_id = int(text)
    except (TypeError, ValueError) as exc:
        raise ValueError("Product is not valid.") from exc
    if product_id <= 0:
        raise ValueError("Product is not valid.")
    return product_id


def _parse_purchase_date(value):
    parsed = parse_date(value)
    if parsed is None:
        raise ValueError("Purchase date is not valid.")
    return parsed.isoformat()


def _clean_invoice_no(value):
    invoice = (value or "").strip()
    if not invoice:
        raise ValueError("Vendor invoice number is required.")
    if len(invoice) > 80:
        raise ValueError("Vendor invoice number cannot exceed 80 characters.")
    return invoice


def _shop_requires_batch():
    return requires_batch_expiry(getattr(g, "shop_type", None))


def _acquire_purchase_lock(cur):
    lock_name = "vera_purchase_%s" % tid()
    cur.execute("SELECT GET_LOCK(%s, 10) AS locked", (lock_name,))
    row = cur.fetchone()
    if not row or not int(row["locked"]):
        raise ValueError("Could not save this purchase. Please retry.")
    return lock_name


def _next_purchase_no(cur):
    cur.execute(
        """
        SELECT purchase_no FROM purchases
        WHERE tenant_id=%s AND purchase_no LIKE %s
        ORDER BY purchase_no DESC
        LIMIT 1
        FOR UPDATE
        """,
        (tid(), "PUR%"),
    )
    row = cur.fetchone()
    if row and row["purchase_no"]:
        digits = "".join(ch for ch in str(row["purchase_no"]) if ch.isdigit())
        last_seq = int(digits[-6:]) if digits else 0
        next_seq = last_seq + 1
    else:
        next_seq = 1
    return "PUR%06d" % next_seq


def _allocate_purchase_no(cur, requested=None):
    requested = (requested or "").strip()
    if requested:
        cur.execute(
            "SELECT id FROM purchases WHERE tenant_id=%s AND purchase_no=%s LIMIT 1",
            (tid(), requested),
        )
        if not cur.fetchone():
            return requested
    return _next_purchase_no(cur)


def _assert_invoice_unique(cur, vendor_id, vendor_invoice_no, exclude_purchase_id=None):
    query = """
        SELECT id FROM purchases
        WHERE tenant_id=%s AND vendor_id=%s AND vendor_invoice_no=%s
    """
    params = [tid(), vendor_id, vendor_invoice_no]
    if exclude_purchase_id is not None:
        query += " AND id<>%s"
        params.append(exclude_purchase_id)
    query += " LIMIT 1"
    cur.execute(query, tuple(params))
    if cur.fetchone():
        raise ValueError("This Vendor Invoice Number already exists.")


def _assert_purchase_product(prod, allowed_inactive_ids=None):
    allowed_inactive_ids = allowed_inactive_ids or set()
    product_id = int(prod["id"])
    status = str(prod.get("status") or "active").strip().lower()
    if status != "active" and product_id not in allowed_inactive_ids:
        raise ValueError("Inactive products cannot be added to a purchase.")
    ptype = str(prod.get("product_type") or "finished_goods").strip().lower()
    if ptype in PURCHASE_STOCK_INELIGIBLE_TYPES:
        raise ValueError("Service products cannot be received on a purchase.")


def _prepare_purchase_item(cur, item, allowed_inactive_ids=None):
    product_id = _parse_product_id(item.get("product_id"))
    prod = require_product(cur, product_id)
    _assert_purchase_product(prod, allowed_inactive_ids)
    qty = parse_qty(item.get("qty"), "Quantity", required=True)
    if qty <= 0:
        raise ValueError("Each line needs a quantity greater than zero.")
    cost = parse_money(item.get("price"), "Purchase price", required=True)
    tax_raw = item.get("tax_rate")
    if tax_raw is None or str(tax_raw).strip() == "":
        tax = parse_tax_rate(prod.get("tax_rate") if prod else 0, "GST %")
    else:
        tax = parse_tax_rate(tax_raw, "GST %")
    selling_raw = item.get("selling_price")
    if selling_raw is None or str(selling_raw).strip() == "":
        selling = parse_money((cost * 11) / 10, "Selling price")
    else:
        selling = parse_money(selling_raw, "Selling price", required=True)
    mrp_raw = item.get("mrp")
    if mrp_raw is None or str(mrp_raw).strip() == "":
        mrp = parse_money(prod.get("mrp"), "MRP", allow_none=True) if prod else None
    else:
        mrp = parse_money(mrp_raw, "MRP", allow_none=True)
    batch_no = (item.get("batch_no") or "").strip() or None
    expiry = (item.get("expiry_date") or "").strip() or None
    if expiry:
        parsed_expiry = parse_date(expiry)
        if parsed_expiry is None:
            raise ValueError("Expiry date is not valid.")
        expiry = parsed_expiry.isoformat()
        if expiry_status(expiry) == "expired":
            raise ValueError("Expiry date cannot be earlier than today. That product cannot be added.")
    if _shop_requires_batch() and (not batch_no or not expiry):
        raise ValueError("Batch number and expiry date are required for medicine shops.")
    item["product_id"] = product_id
    item["qty"] = qty
    item["price"] = cost
    item["tax_rate"] = tax
    item["selling_price"] = selling
    item["mrp"] = mrp
    item["batch_no"] = batch_no
    item["expiry_date"] = expiry
    return item


def _insert_purchase_item(cur, purchase_id, item):
    cur.execute(
        """
        INSERT INTO purchase_items
        (
            tenant_id,
            purchase_id,
            product_id,
            quantity,
            price,
            line_total,
            tax_rate,
            mrp,
            selling_price,
            batch_no,
            expiry_date
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            tid(),
            purchase_id,
            item["product_id"],
            item["qty"],
            item["price"],
            item["line_total"],
            item.get("tax_rate") or 0,
            item.get("mrp"),
            item.get("selling_price"),
            item.get("batch_no"),
            item.get("expiry_date"),
        ),
    )


def _sync_product_from_purchase_line(cur, item):
    cur.execute(
        """
        UPDATE products
        SET cost_price=%s,
            selling_price=%s,
            mrp=COALESCE(%s, mrp),
            tax_rate=%s
        WHERE id=%s AND tenant_id=%s
        """,
        (
            item["price"],
            item["selling_price"],
            item.get("mrp"),
            item.get("tax_rate") or 0,
            item["product_id"],
            tid(),
        ),
    )


def _qty_by_product(rows, qty_key):
    totals = {}
    for row in rows:
        product_id = int(row["product_id"])
        qty = Decimal(str(row.get(qty_key) or 0))
        totals[product_id] = totals.get(product_id, Decimal("0")) + qty
    return totals


def _apply_net_stock_adjustments(cur, old_items, new_items):
    old_map = _qty_by_product(old_items, "quantity")
    new_map = _qty_by_product(new_items, "qty")
    for product_id in sorted(set(old_map) | set(new_map)):
        net = new_map.get(product_id, Decimal("0")) - old_map.get(product_id, Decimal("0"))
        if net == 0:
            continue
        cur.execute(
            """
            SELECT id, name, stock_qty
            FROM products
            WHERE id=%s AND tenant_id=%s
            FOR UPDATE
            """,
            (product_id, tid()),
        )
        product = cur.fetchone()
        if not product:
            raise ValueError("Product not found.")
        current = Decimal(str(product.get("stock_qty") or 0))
        if current + net < 0:
            raise ValueError("Cannot update stock for this product.")
        cur.execute(
            """
            UPDATE products
            SET stock_qty = stock_qty + %s
            WHERE id=%s AND tenant_id=%s AND stock_qty + %s >= 0
            """,
            (net, product_id, tid(), net),
        )
        if cur.rowcount == 0:
            raise ValueError("Cannot update stock for this product.")


def _prepare_lines_and_totals(cur, items, discount, allowed_inactive_ids=None):
    if not items:
        raise ValueError("Please add at least one product.")
    prepared = []
    for raw in items:
        prepared.append(_prepare_purchase_item(cur, dict(raw), allowed_inactive_ids))
    totals = calculate_document_totals(prepared, discount, inclusive_line_total=True)
    return prepared, totals


def create_purchase(
    purchase_no,
    vendor_id,
    vendor_invoice_no,
    purchase_date,
    items,
    discount=0,
):
    vendor_id = _parse_vendor_id(vendor_id)
    vendor_invoice_no = _clean_invoice_no(vendor_invoice_no)
    purchase_date = _parse_purchase_date(purchase_date)

    conn = get_db_connection()
    cur = conn.cursor()
    lock_name = None
    try:
        lock_name = _acquire_purchase_lock(cur)
        assert_purchase_vendor(cur, vendor_id)
        prepared, totals = _prepare_lines_and_totals(cur, items, discount)
        _assert_invoice_unique(cur, vendor_id, vendor_invoice_no)
        purchase_no = _allocate_purchase_no(cur, purchase_no)

        cur.execute(
            """
            INSERT INTO purchases
            (
                tenant_id,
                purchase_no,
                vendor_id,
                vendor_invoice_no,
                purchase_date,
                discount,
                discount_amount,
                gst_amount,
                subtotal,
                total_amount,
                status
            )
            VALUES
            (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'confirmed'
            )
            """,
            (
                tid(),
                purchase_no,
                vendor_id,
                vendor_invoice_no,
                purchase_date,
                totals["discount_percent"],
                totals["discount_amount"],
                totals["gst_amount"],
                totals["subtotal"],
                totals["grand_total"],
            ),
        )
        purchase_id = cur.lastrowid

        for item in prepared:
            _insert_purchase_item(cur, purchase_id, item)
            _sync_product_from_purchase_line(cur, item)
            bump_stock(cur, item["product_id"], item["qty"])
            record_movement(
                cur, item["product_id"], "purchase", item["qty"], purchase_id, "purchase"
            )

        conn.commit()
        return purchase_id
    except Exception as exc:
        conn.rollback()
        if isinstance(exc, IntegrityError):
            raise ValueError("This purchase could not be saved because a number or invoice is already used.") from exc
        raise
    finally:
        if lock_name:
            try:
                cur.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
            except Exception:
                pass
        cur.close()
        conn.close()


def get_all_purchases(search="", limit=10, offset=0):
    conn = get_db_connection()
    cur = conn.cursor()
    like = f"%{search}%"
    cur.execute(
        """
        SELECT p.*,
               v.name AS vendor_name,
               IFNULL(p.paid_amount, 0) AS paid_amount,
               CASE
                 WHEN LOWER(p.status)='confirmed' AND IFNULL(p.paid_amount, 0) < p.total_amount
                 THEN (p.total_amount - IFNULL(p.paid_amount, 0))
                 ELSE 0
               END AS due
        FROM purchases p
        JOIN vendors v ON p.vendor_id = v.id AND v.tenant_id = p.tenant_id
        WHERE p.tenant_id=%s
          AND (p.purchase_no LIKE %s
           OR p.vendor_invoice_no LIKE %s
           OR v.name LIKE %s)
        ORDER BY p.id DESC
        LIMIT %s OFFSET %s
        """,
        (tid(), like, like, like, limit, offset),
    )
    purchases = cur.fetchall()
    cur.close()
    conn.close()
    return purchases


def get_purchase_count(search=""):
    conn = get_db_connection()
    cur = conn.cursor()
    like = f"%{search}%"
    cur.execute(
        """
        SELECT COUNT(*) AS total
        FROM purchases p
        JOIN vendors v ON p.vendor_id = v.id AND v.tenant_id = p.tenant_id
        WHERE p.tenant_id=%s
          AND (p.purchase_no LIKE %s
           OR p.vendor_invoice_no LIKE %s
           OR v.name LIKE %s)
        """,
        (tid(), like, like, like),
    )
    total = cur.fetchone()["total"]
    cur.close()
    conn.close()
    return total


def get_purchase_by_id(purchase_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT p.*, v.name AS vendor_name
        FROM purchases p
        JOIN vendors v ON p.vendor_id = v.id AND v.tenant_id = p.tenant_id
        WHERE p.id = %s AND p.tenant_id = %s
        """,
        (purchase_id, tid()),
    )
    purchase = cur.fetchone()
    cur.execute(
        """
        SELECT pi.*, pr.name AS product_name
        FROM purchase_items pi
        JOIN products pr ON pi.product_id = pr.id AND pr.tenant_id = pi.tenant_id
        WHERE pi.purchase_id = %s AND pi.tenant_id = %s
        """,
        (purchase_id, tid()),
    )
    items = cur.fetchall()
    cur.close()
    conn.close()
    return purchase, items


def _format_view_date(value):
    if value in (None, ""):
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%d-%m-%Y")
    text = str(value).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return "%s-%s-%s" % (text[8:10], text[5:7], text[0:4])
    return text


def _format_view_qty(value):
    if value in (None, ""):
        return None
    quantized = Decimal(str(value)).quantize(Decimal("0.001"))
    text = format(quantized.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _blank(value):
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _money_or_none(value):
    if _blank(value):
        return None
    try:
        return exclusive_purchase_line_amount(1, value)
    except ValueError:
        return None


def _exclusive_inclusive_or_none(qty, price, tax_rate):
    if _blank(qty) or _blank(price) or _blank(tax_rate):
        return None, None
    try:
        exclusive = exclusive_purchase_line_amount(qty, price)
        inclusive = purchase_inclusive_line_total(qty, price, tax_rate)
        return exclusive, inclusive
    except ValueError:
        return None, None


def classify_purchase_line_total(qty, price, tax_rate, stored_line_total):
    """Classify a stored purchase line total without changing header amounts.

    Returns source, display amount, stored amount, and needs_review.
    """
    exclusive, inclusive = _exclusive_inclusive_or_none(qty, price, tax_rate)
    stored = _money_or_none(stored_line_total)
    inputs_valid = exclusive is not None and inclusive is not None

    if stored is None and _blank(stored_line_total):
        if inputs_valid:
            return {
                "source": "calculated_from_null",
                "display_line_total": float(inclusive),
                "stored_line_total": None,
                "needs_review": False,
            }
        return {
            "source": "needs_review",
            "display_line_total": None,
            "stored_line_total": None,
            "needs_review": True,
        }

    if inputs_valid and stored == inclusive:
        return {
            "source": "stored_inclusive",
            "display_line_total": float(stored),
            "stored_line_total": float(stored),
            "needs_review": False,
        }
    if inputs_valid and stored == exclusive:
        return {
            "source": "stored_exclusive",
            "display_line_total": float(inclusive),
            "stored_line_total": float(stored),
            "needs_review": False,
        }
    return {
        "source": "needs_review",
        "display_line_total": None,
        "stored_line_total": float(stored) if stored is not None else None,
        "needs_review": True,
    }


def present_purchase_view(purchase, items):
    """Add display fields. Header totals stay as stored."""
    purchase = dict(purchase or {})
    presented = []
    needs_review = False
    for raw in items or []:
        item = dict(raw)
        qty = item.get("quantity")
        if qty in (None, ""):
            qty = item.get("qty")
        item["display_qty"] = _format_view_qty(qty) if not _blank(qty) else None
        classified = classify_purchase_line_total(
            qty, item.get("price"), item.get("tax_rate"), item.get("line_total")
        )
        item["line_total_source"] = classified["source"]
        item["display_line_total"] = classified["display_line_total"]
        item["stored_line_total"] = classified["stored_line_total"]
        item["needs_review"] = classified["needs_review"]
        needs_review = needs_review or classified["needs_review"]
        presented.append(item)
    purchase["item_count"] = len(presented)
    purchase["display_date"] = _format_view_date(purchase.get("purchase_date"))
    purchase["needs_review"] = needs_review
    return purchase, presented


def delete_purchase(purchase_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, status FROM purchases WHERE id=%s AND tenant_id=%s FOR UPDATE",
            (purchase_id, tid()),
        )
        purchase = cur.fetchone()
        if not purchase:
            raise ValueError("Purchase not found.")
        cur.execute(
            """
            SELECT COUNT(*) AS c
            FROM vendor_payments
            WHERE purchase_id=%s AND tenant_id=%s
            """,
            (purchase_id, tid()),
        )
        if int(cur.fetchone()["c"] or 0):
            raise ValueError("Cannot delete a purchase that has a vendor payment. Cancel the bill instead.")
        cur.execute(
            """
            SELECT product_id, quantity
            FROM purchase_items
            WHERE purchase_id = %s AND tenant_id = %s
            """,
            (purchase_id, tid()),
        )
        items = cur.fetchall()
        for item in items:
            bump_stock(cur, item["product_id"], -item["quantity"])
            record_movement(
                cur,
                item["product_id"],
                "adjustment",
                -item["quantity"],
                purchase_id,
                "purchase_delete",
            )
        cur.execute(
            "DELETE FROM purchase_items WHERE purchase_id = %s AND tenant_id = %s",
            (purchase_id, tid()),
        )
        cur.execute("DELETE FROM purchases WHERE id = %s AND tenant_id = %s", (purchase_id, tid()))
        if cur.rowcount == 0:
            raise ValueError("Purchase not found.")
        conn.commit()
    except Exception as exc:
        conn.rollback()
        raise exc
    finally:
        cur.close()
        conn.close()


def generate_purchase_number():
    conn = get_db_connection()
    cur = conn.cursor()
    lock_name = None
    try:
        lock_name = _acquire_purchase_lock(cur)
        return _next_purchase_no(cur)
    finally:
        if lock_name:
            try:
                cur.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
            except Exception:
                pass
        cur.close()
        conn.close()


def purchase_invoice_exists(vendor_id, vendor_invoice_no, exclude_purchase_id=None):
    try:
        vendor_id = _parse_vendor_id(vendor_id)
        vendor_invoice_no = _clean_invoice_no(vendor_invoice_no)
    except ValueError:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        query = """
            SELECT id
            FROM purchases
            WHERE tenant_id = %s
              AND vendor_id = %s
              AND vendor_invoice_no = %s
        """
        params = [tid(), vendor_id, vendor_invoice_no]
        if exclude_purchase_id is not None:
            query += " AND id <> %s"
            params.append(exclude_purchase_id)
        query += " LIMIT 1"
        cur.execute(query, tuple(params))
        return cur.fetchone() is not None
    finally:
        cur.close()
        conn.close()


def invoice_unique_index_ready():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        return purchase_invoice_uniques_ready(cur)
    finally:
        cur.close()
        conn.close()


def update_purchase(
    purchase_id,
    vendor_id,
    vendor_invoice_no,
    purchase_date,
    items,
    discount=0,
):
    vendor_id = _parse_vendor_id(vendor_id)
    vendor_invoice_no = _clean_invoice_no(vendor_invoice_no)
    purchase_date = _parse_purchase_date(purchase_date)

    conn = get_db_connection()
    cur = conn.cursor()
    lock_name = None
    try:
        lock_name = _acquire_purchase_lock(cur)
        cur.execute(
            "SELECT status, vendor_id FROM purchases WHERE id=%s AND tenant_id=%s FOR UPDATE",
            (purchase_id, tid()),
        )
        existing = cur.fetchone()
        if not existing:
            raise ValueError("Purchase not found.")
        if str(existing["status"]).lower() == "cancelled":
            raise ValueError("Cancelled purchase cannot be edited.")

        assert_purchase_vendor(cur, vendor_id, existing.get("vendor_id"))
        cur.execute(
            """
            SELECT product_id, quantity
            FROM purchase_items
            WHERE purchase_id = %s AND tenant_id = %s
            """,
            (purchase_id, tid()),
        )
        old_items = cur.fetchall()
        allowed_inactive_ids = {int(row["product_id"]) for row in old_items}
        prepared, totals = _prepare_lines_and_totals(
            cur, items, discount, allowed_inactive_ids=allowed_inactive_ids
        )
        _assert_invoice_unique(cur, vendor_id, vendor_invoice_no, exclude_purchase_id=purchase_id)
        _apply_net_stock_adjustments(cur, old_items, prepared)
        for item in old_items:
            record_movement(
                cur,
                item["product_id"],
                "purchase_edit",
                -item["quantity"],
                purchase_id,
                "purchase",
                "edit reversal",
            )

        cur.execute(
            "DELETE FROM purchase_items WHERE purchase_id = %s AND tenant_id = %s",
            (purchase_id, tid()),
        )

        cur.execute(
            """
            UPDATE purchases
            SET
                vendor_id = %s,
                vendor_invoice_no = %s,
                purchase_date = %s,
                subtotal = %s,
                discount = %s,
                discount_amount = %s,
                gst_amount = %s,
                total_amount = %s
            WHERE id = %s AND tenant_id = %s
            """,
            (
                vendor_id,
                vendor_invoice_no,
                purchase_date,
                totals["subtotal"],
                totals["discount_percent"],
                totals["discount_amount"],
                totals["gst_amount"],
                totals["grand_total"],
                purchase_id,
                tid(),
            ),
        )

        for item in prepared:
            _insert_purchase_item(cur, purchase_id, item)
            _sync_product_from_purchase_line(cur, item)
            record_movement(
                cur,
                item["product_id"],
                "purchase_edit",
                item["qty"],
                purchase_id,
                "purchase",
                "edit replacement",
            )

        conn.commit()
        return True
    except Exception as exc:
        conn.rollback()
        if isinstance(exc, IntegrityError):
            raise ValueError("This purchase could not be saved because a number or invoice is already used.") from exc
        raise
    finally:
        if lock_name:
            try:
                cur.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
            except Exception:
                pass
        cur.close()
        conn.close()
