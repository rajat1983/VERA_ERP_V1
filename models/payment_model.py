from decimal import Decimal

from pymysql.err import IntegrityError

from db import get_db_connection
from utils.idempotency import parse_request_id
from utils.product_validate import MONEY, parse_money
from utils.tenant import tid

_PAY_TOLERANCE = Decimal("0.01")


def _money(value):
    amount = parse_money(value, "Payment amount")
    return amount.quantize(MONEY)


def _find_payment_request(cur, request_id):
    cur.execute(
        "SELECT id FROM payments WHERE tenant_id=%s AND client_request_id=%s LIMIT 1",
        (tid(), request_id),
    )
    return cur.fetchone()


def add_payment(sale_id, payment_date, amount, payment_mode, reference_no, notes, request_id=None):
    request_id = parse_request_id(request_id, required=False)
    amount = _money(amount)
    if amount <= 0:
        raise ValueError("Payment amount must be greater than zero.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if request_id:
            existing = _find_payment_request(cur, request_id)
            if existing:
                return existing["id"]
        cur.execute(
            """
            SELECT id, total_amount, paid_amount, sale_status
            FROM sales WHERE id=%s AND tenant_id=%s FOR UPDATE
            """,
            (sale_id, tid()),
        )
        sale = cur.fetchone()
        if not sale:
            raise ValueError("Sale not found.")
        if sale["sale_status"] == "Cancelled":
            raise ValueError("Cannot record payment for a cancelled sale.")
        paid = _money(sale["paid_amount"] or 0) + amount
        total = _money(sale["total_amount"] or 0)
        if paid > total + _PAY_TOLERANCE:
            raise ValueError("Paid amount cannot exceed invoice total.")
        cur.execute(
            """
            INSERT INTO payments
            (tenant_id, sale_id, payment_date, amount, payment_mode, reference_no, notes, client_request_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (tid(), sale_id, payment_date, amount, payment_mode, reference_no, notes, request_id),
        )
        payment_id = cur.lastrowid
        status = "Paid" if paid + _PAY_TOLERANCE >= total else "Partial"
        cur.execute(
            "UPDATE sales SET paid_amount=%s, payment_status=%s WHERE id=%s AND tenant_id=%s",
            (paid, status, sale_id, tid()),
        )
        conn.commit()
        return payment_id
    except IntegrityError as exc:
        conn.rollback()
        if request_id and exc.args and exc.args[0] == 1062 and "client_request" in str(exc).lower():
            existing = _find_payment_request(cur, request_id)
            if existing:
                return existing["id"]
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def reverse_customer_payment(payment_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, sale_id, amount, reverses_payment_id
            FROM payments WHERE id=%s AND tenant_id=%s FOR UPDATE
            """,
            (payment_id, tid()),
        )
        payment = cur.fetchone()
        if not payment:
            raise ValueError("Payment not found.")
        if payment.get("reverses_payment_id") or _money(payment["amount"]) <= 0:
            raise ValueError("This payment cannot be reversed.")
        cur.execute(
            """
            SELECT id FROM payments
            WHERE tenant_id=%s AND reverses_payment_id=%s LIMIT 1
            """,
            (tid(), payment_id),
        )
        if cur.fetchone():
            raise ValueError("This payment is already reversed.")
        cur.execute(
            """
            SELECT id, total_amount, paid_amount FROM sales
            WHERE id=%s AND tenant_id=%s FOR UPDATE
            """,
            (payment["sale_id"], tid()),
        )
        sale = cur.fetchone()
        if not sale:
            raise ValueError("Sale not found.")
        amount = _money(payment["amount"])
        paid = _money(sale["paid_amount"] or 0) - amount
        if paid < 0:
            paid = Decimal("0.00")
        total = _money(sale["total_amount"] or 0)
        cur.execute(
            """
            INSERT INTO payments
            (tenant_id, sale_id, payment_date, amount, payment_mode, reference_no, notes, reverses_payment_id)
            VALUES (%s, %s, CURDATE(), %s, 'Reversal', %s, %s, %s)
            """,
            (tid(), payment["sale_id"], -amount, "reversal", "Reversal of receipt %s" % payment_id, payment_id),
        )
        if paid <= _PAY_TOLERANCE:
            status = "Pending"
        elif paid + _PAY_TOLERANCE >= total:
            status = "Paid"
        else:
            status = "Partial"
        cur.execute(
            "UPDATE sales SET paid_amount=%s, payment_status=%s WHERE id=%s AND tenant_id=%s",
            (paid, status, sale["id"], tid()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def list_reversible_receipts():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT p.id, p.amount, p.payment_date, s.invoice_no
            FROM payments p
            INNER JOIN sales s ON s.id = p.sale_id AND s.tenant_id = p.tenant_id
            WHERE p.tenant_id=%s
              AND p.amount > 0
              AND p.reverses_payment_id IS NULL
              AND NOT EXISTS (
                SELECT 1 FROM payments r
                WHERE r.tenant_id=p.tenant_id AND r.reverses_payment_id=p.id
              )
            ORDER BY p.id DESC
            LIMIT 100
            """,
            (tid(),),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def get_payments(sale_id=None):
    conn = get_db_connection()
    cur = conn.cursor()
    if sale_id:
        cur.execute(
            """
            SELECT p.*, s.invoice_no, c.name AS customer_name
            FROM payments p
            JOIN sales s ON s.id = p.sale_id
            JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
            WHERE p.sale_id=%s AND s.tenant_id=%s
            ORDER BY p.id DESC
            """,
            (sale_id, tid()),
        )
        rows = cur.fetchall()
        cur.close()
        conn.close()
        return rows
    return get_recent_receipts()


def get_recent_receipts(limit=200):
    """Ledger receipts, fully paid invoices with no payment row, and POS receipts."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT payment_date, amount, payment_mode, reference_no, invoice_no,
                   sale_id, pos_sale_id, customer_name, source, payment_status
            FROM (
                SELECT
                    p.payment_date AS payment_date,
                    p.id AS sort_id,
                    p.amount AS amount,
                    CONVERT(p.payment_mode USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_mode,
                    CONVERT(IFNULL(p.reference_no, '') USING utf8mb4) COLLATE utf8mb4_unicode_ci AS reference_no,
                    CONVERT(s.invoice_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
                    s.id AS sale_id,
                    CAST(NULL AS SIGNED) AS pos_sale_id,
                    CONVERT(c.name USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name,
                    CONVERT('Sale' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS source,
                    CONVERT(IFNULL(s.payment_status, '') USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_status
                FROM payments p
                INNER JOIN sales s ON s.id = p.sale_id AND s.tenant_id = p.tenant_id
                INNER JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
                WHERE p.tenant_id=%s
                  AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
                UNION ALL
                SELECT
                    DATE(s.sale_date),
                    s.id,
                    IFNULL(s.paid_amount, s.total_amount),
                    CONVERT('Completed' USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT('Payment completed' USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT(s.invoice_no USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    s.id,
                    CAST(NULL AS SIGNED),
                    CONVERT(c.name USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT('Sale' USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT(IFNULL(s.payment_status, 'Paid') USING utf8mb4) COLLATE utf8mb4_unicode_ci
                FROM sales s
                INNER JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
                WHERE s.tenant_id=%s
                  AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
                  AND s.total_amount > 0
                  AND (
                    LOWER(IFNULL(s.payment_status, '')) = 'paid'
                    OR IFNULL(s.paid_amount, 0) >= s.total_amount - 0.01
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM payments p
                    WHERE p.sale_id = s.id AND p.tenant_id = s.tenant_id
                  )
                UNION ALL
                SELECT
                    DATE(pp.created_at),
                    pp.id,
                    pp.amount,
                    CONVERT(pp.payment_mode USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT('' USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT(ps.bill_no USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CAST(NULL AS SIGNED),
                    ps.id,
                    CONVERT(IFNULL(c.name, 'Walk-in') USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT('POS' USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT(IFNULL(ps.payment_status, 'Paid') USING utf8mb4) COLLATE utf8mb4_unicode_ci
                FROM pos_payments pp
                INNER JOIN pos_sales ps
                    ON ps.id = pp.pos_sale_id AND ps.tenant_id = pp.tenant_id
                LEFT JOIN customers c
                    ON c.id = ps.customer_id AND c.tenant_id = ps.tenant_id
                WHERE pp.tenant_id=%s
                  AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
                UNION ALL
                SELECT
                    DATE(ps.sale_date),
                    ps.id,
                    IFNULL(ps.paid_amount, ps.total_amount),
                    CONVERT(IFNULL(ps.payment_mode, 'Completed') USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT('Payment completed' USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT(ps.bill_no USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CAST(NULL AS SIGNED),
                    ps.id,
                    CONVERT(IFNULL(c.name, 'Walk-in') USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT('POS' USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    CONVERT(IFNULL(ps.payment_status, 'Paid') USING utf8mb4) COLLATE utf8mb4_unicode_ci
                FROM pos_sales ps
                LEFT JOIN customers c
                    ON c.id = ps.customer_id AND c.tenant_id = ps.tenant_id
                WHERE ps.tenant_id=%s
                  AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
                  AND ps.total_amount > 0
                  AND (
                    LOWER(IFNULL(ps.payment_status, '')) = 'paid'
                    OR IFNULL(ps.paid_amount, 0) >= ps.total_amount - 0.01
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM pos_payments pp
                    WHERE pp.pos_sale_id = ps.id AND pp.tenant_id = ps.tenant_id
                  )
            ) x
            ORDER BY payment_date DESC, sort_id DESC
            LIMIT %s
            """,
            (tid(), tid(), tid(), tid(), int(limit)),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def get_unpaid_sales():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT s.id, s.invoice_no, s.total_amount, s.paid_amount, s.payment_status, c.name AS customer_name
        FROM sales s
        JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
        WHERE s.tenant_id=%s
          AND s.sale_status='Confirmed'
          AND IFNULL(s.paid_amount,0) < s.total_amount
        ORDER BY s.id DESC
        """,
        (tid(),),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def _find_vendor_request(cur, request_id):
    cur.execute(
        "SELECT id FROM vendor_payments WHERE tenant_id=%s AND client_request_id=%s LIMIT 1",
        (tid(), request_id),
    )
    return cur.fetchone()


def add_vendor_payment(purchase_id, payment_date, amount, payment_mode, reference_no, notes, request_id=None):
    request_id = parse_request_id(request_id, required=False)
    amount = _money(amount)
    if amount <= 0:
        raise ValueError("Payment amount must be greater than zero.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if request_id:
            existing = _find_vendor_request(cur, request_id)
            if existing:
                return existing["id"]
        cur.execute(
            """
            SELECT id, total_amount, IFNULL(paid_amount,0) AS paid_amount, status
            FROM purchases WHERE id=%s AND tenant_id=%s FOR UPDATE
            """,
            (purchase_id, tid()),
        )
        purchase = cur.fetchone()
        if not purchase:
            raise ValueError("Purchase not found.")
        if str(purchase["status"]).lower() == "cancelled":
            raise ValueError("Cannot record payment for a cancelled purchase.")
        paid = _money(purchase["paid_amount"] or 0) + amount
        total = _money(purchase["total_amount"] or 0)
        if paid > total + _PAY_TOLERANCE:
            raise ValueError("Paid amount cannot exceed purchase total.")
        cur.execute(
            """
            INSERT INTO vendor_payments
            (tenant_id, purchase_id, payment_date, amount, payment_mode, reference_no, notes, client_request_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (tid(), purchase_id, payment_date, amount, payment_mode, reference_no, notes, request_id),
        )
        payment_id = cur.lastrowid
        status = "Paid" if paid + _PAY_TOLERANCE >= total else "Partial"
        cur.execute(
            "UPDATE purchases SET paid_amount=%s, payment_status=%s WHERE id=%s AND tenant_id=%s",
            (paid, status, purchase_id, tid()),
        )
        conn.commit()
        return payment_id
    except IntegrityError as exc:
        conn.rollback()
        if request_id and exc.args and exc.args[0] == 1062 and "client_request" in str(exc).lower():
            existing = _find_vendor_request(cur, request_id)
            if existing:
                return existing["id"]
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def get_vendor_payments():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT vp.*, p.purchase_no, v.name AS vendor_name
        FROM vendor_payments vp
        JOIN purchases p ON p.id = vp.purchase_id
        JOIN vendors v ON v.id = p.vendor_id AND v.tenant_id = p.tenant_id
        WHERE p.tenant_id=%s
        ORDER BY vp.id DESC
        LIMIT 200
        """,
        (tid(),),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def get_unpaid_purchases():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT p.id, p.purchase_no, p.total_amount, IFNULL(p.paid_amount,0) AS paid_amount,
               p.payment_status, v.name AS vendor_name
        FROM purchases p
        JOIN vendors v ON v.id = p.vendor_id AND v.tenant_id = p.tenant_id
        WHERE p.tenant_id=%s
          AND LOWER(p.status) = 'confirmed'
          AND IFNULL(p.paid_amount,0) < p.total_amount
        ORDER BY p.id DESC
        """,
        (tid(),),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return rows


def payables_outstanding():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT IFNULL(SUM(total_amount - IFNULL(paid_amount,0)), 0) AS outstanding
        FROM purchases
        WHERE tenant_id=%s
          AND LOWER(status)='confirmed'
          AND IFNULL(paid_amount,0) < total_amount
        """,
        (tid(),),
    )
    total = float(cur.fetchone()["outstanding"])
    cur.close()
    conn.close()
    return total
