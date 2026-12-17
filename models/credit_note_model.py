from datetime import date
from decimal import Decimal

from db import get_db_connection
from utils.idempotency import parse_request_id
from utils.product_validate import parse_money
from utils.tenant import tid
from utils.totals import _money


def list_credit_notes(limit=25, offset=0):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, credit_no, credit_date, source_type, source_id, amount, goods_returned, stock_restored
            FROM credit_notes
            WHERE tenant_id=%s
            ORDER BY id DESC
            LIMIT %s OFFSET %s
            """,
            (tid(), int(limit), int(offset)),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _next_no(cur):
    cur.execute(
        "SELECT credit_no FROM credit_notes WHERE tenant_id=%s ORDER BY id DESC LIMIT 1",
        (tid(),),
    )
    row = cur.fetchone()
    seq = 1
    if row and str(row["credit_no"]).startswith("CN"):
        try:
            seq = int(str(row["credit_no"])[2:]) + 1
        except ValueError:
            seq = 1
    return "CN%06d" % seq


def _credits_so_far(cur, source_type, source_id):
    cur.execute(
        """
        SELECT IFNULL(SUM(amount), 0) AS amount,
               IFNULL(SUM(stock_restored), 0) AS restored
        FROM credit_notes
        WHERE tenant_id=%s AND source_type=%s AND source_id=%s
        """,
        (tid(), source_type, source_id),
    )
    row = cur.fetchone() or {}
    return Decimal(str(row.get("amount") or 0)), int(row.get("restored") or 0) > 0


def _load_source(cur, source_type, document_no):
    document_no = (document_no or "").strip()
    if source_type == "sale":
        cur.execute(
            """
            SELECT id, invoice_no AS doc_no, total_amount, IFNULL(paid_amount,0) AS paid_amount,
                   IFNULL(gst_amount,0) AS gst_amount, sale_status AS status
            FROM sales
            WHERE tenant_id=%s AND invoice_no=%s
            LIMIT 1
            FOR UPDATE
            """,
            (tid(), document_no),
        )
    elif source_type == "pos":
        cur.execute(
            """
            SELECT id, bill_no AS doc_no, total_amount, IFNULL(paid_amount,0) AS paid_amount,
                   IFNULL(gst_amount,0) AS gst_amount, IFNULL(sale_status, 'Confirmed') AS status
            FROM pos_sales
            WHERE tenant_id=%s AND bill_no=%s
            LIMIT 1
            FOR UPDATE
            """,
            (tid(), document_no),
        )
    else:
        raise ValueError("Choose an invoice or a POS bill.")
    row = cur.fetchone()
    if not row:
        raise ValueError("That document was not found in this shop.")
    if str(row.get("status") or "").lower() == "cancelled":
        raise ValueError("A cancelled bill cannot be credited.")
    return row


def _restore_stock(cur, source_type, source_id, credit_id):
    if source_type == "sale":
        cur.execute(
            "SELECT product_id, qty FROM sale_items WHERE sale_id=%s AND tenant_id=%s",
            (source_id, tid()),
        )
        qty_key = "qty"
    else:
        cur.execute(
            """
            SELECT product_id, qty FROM pos_sale_items
            WHERE pos_sale_id=%s AND tenant_id=%s AND item_type='product' AND product_id IS NOT NULL
            """,
            (source_id, tid()),
        )
        qty_key = "qty"
    for item in cur.fetchall() or []:
        if not item.get("product_id"):
            continue
        cur.execute(
            "UPDATE products SET stock_qty = stock_qty + %s WHERE id=%s AND tenant_id=%s",
            (item[qty_key], item["product_id"], tid()),
        )
        cur.execute(
            """
            INSERT INTO stock_movements
            (tenant_id, product_id, movement_type, quantity, reference_id, reference_type)
            VALUES (%s, %s, 'credit_note', %s, %s, 'credit_note')
            """,
            (tid(), item["product_id"], item[qty_key], credit_id),
        )


def create_credit_note(source_type, document_no, amount, goods_returned, reason, request_id=None, created_by=None, credit_date=None):
    source_type = (source_type or "").strip().lower()
    amount = parse_money(amount, "Credit amount")
    if amount <= 0:
        raise ValueError("Credit amount must be greater than zero.")
    request_id = parse_request_id(request_id, required=False)
    goods_returned = 1 if goods_returned else 0
    if credit_date in (None, ""):
        credit_date = date.today().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if request_id:
            cur.execute(
                "SELECT id FROM credit_notes WHERE tenant_id=%s AND client_request_id=%s LIMIT 1",
                (tid(), request_id),
            )
            existing = cur.fetchone()
            if existing:
                return existing["id"], True
        source = _load_source(cur, source_type, document_no)
        already, restored = _credits_so_far(cur, source_type, source["id"])
        total = Decimal(str(source["total_amount"] or 0))
        room = _money(total - already, "Remaining")
        if amount > room:
            raise ValueError("Credit cannot be more than the remaining %s." % room)
        gst = Decimal(str(source["gst_amount"] or 0))
        tax_amount = _money(amount * gst / total, "Tax") if total else Decimal("0.00")
        taxable = _money(total - gst, "Taxable") if total else Decimal("0.00")
        rate = _money(gst / taxable * Decimal("100"), "Rate") if taxable else Decimal("0.00")
        number = _next_no(cur)
        will_restore = 1 if goods_returned and not restored else 0
        cur.execute(
            """
            INSERT INTO credit_notes
            (tenant_id, credit_no, credit_date, source_type, source_id, amount, tax_amount, tax_rate,
             goods_returned, stock_restored, reason, client_request_id, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                tid(),
                number,
                credit_date,
                source_type,
                source["id"],
                amount,
                tax_amount,
                rate,
                goods_returned,
                will_restore,
                (reason or "").strip()[:255] or None,
                request_id,
                created_by,
            ),
        )
        credit_id = cur.lastrowid
        if will_restore:
            _restore_stock(cur, source_type, source["id"], credit_id)
        conn.commit()
        return credit_id, False
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
