from datetime import date
from decimal import Decimal

from db import get_db_connection
from utils.product_validate import parse_money, parse_tax_rate
from utils.tenant import tid
from utils.totals import _money


def list_expenses(limit=25, offset=0):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, expense_no, expense_date, paid_from, total_amount, gst_amount
            FROM expenses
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


def count_expenses():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS c FROM expenses WHERE tenant_id=%s", (tid(),))
        return int(cur.fetchone()["c"] or 0)
    finally:
        cur.close()
        conn.close()


def get_expense(expense_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM expenses WHERE id=%s AND tenant_id=%s",
            (expense_id, tid()),
        )
        header = cur.fetchone()
        if not header:
            return None, []
        cur.execute(
            """
            SELECT description, amount, tax_rate, line_gst, line_total
            FROM expense_lines
            WHERE expense_id=%s AND tenant_id=%s
            ORDER BY id
            """,
            (expense_id, tid()),
        )
        return header, cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _next_no(cur):
    cur.execute(
        "SELECT expense_no FROM expenses WHERE tenant_id=%s ORDER BY id DESC LIMIT 1",
        (tid(),),
    )
    row = cur.fetchone()
    seq = 1
    if row and str(row["expense_no"]).startswith("EXP"):
        try:
            seq = int(str(row["expense_no"])[3:]) + 1
        except ValueError:
            seq = 1
    return "EXP%06d" % seq


def create_expense(expense_date, paid_from, notes, lines, created_by=None):
    paid_from = (paid_from or "").strip().title()
    if paid_from not in ("Cash", "Bank"):
        raise ValueError("Choose Cash or Bank.")
    if hasattr(expense_date, "isoformat"):
        expense_date = expense_date.isoformat()
    else:
        expense_date = (expense_date or "").strip()
    if not expense_date:
        expense_date = date.today().isoformat()
    prepared = []
    for raw in lines or []:
        description = (raw.get("description") or "").strip()
        if not description:
            continue
        amount = parse_money(raw.get("amount"), "Amount")
        if amount <= 0:
            raise ValueError("Each expense amount must be greater than zero.")
        rate = parse_tax_rate(raw.get("tax_rate") or 0, "Tax rate")
        line_gst = _money(Decimal(str(amount)) * Decimal(str(rate)) / Decimal("100"), "GST")
        line_total = _money(Decimal(str(amount)) + line_gst, "Line total")
        prepared.append(
            {
                "description": description[:200],
                "amount": amount,
                "tax_rate": rate,
                "line_gst": line_gst,
                "line_total": line_total,
            }
        )
    if not prepared:
        raise ValueError("Add at least one expense line.")
    subtotal = _money(sum(Decimal(str(row["amount"])) for row in prepared), "Subtotal")
    gst_amount = _money(sum(Decimal(str(row["line_gst"])) for row in prepared), "GST")
    total = _money(subtotal + gst_amount, "Total")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        number = _next_no(cur)
        cur.execute(
            """
            INSERT INTO expenses
            (tenant_id, expense_no, expense_date, paid_from, notes, subtotal, gst_amount, total_amount, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                tid(),
                number,
                expense_date,
                paid_from,
                (notes or "").strip()[:255] or None,
                subtotal,
                gst_amount,
                total,
                created_by,
            ),
        )
        expense_id = cur.lastrowid
        for row in prepared:
            cur.execute(
                """
                INSERT INTO expense_lines
                (tenant_id, expense_id, description, amount, tax_rate, line_gst, line_total)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tid(),
                    expense_id,
                    row["description"],
                    row["amount"],
                    row["tax_rate"],
                    row["line_gst"],
                    row["line_total"],
                ),
            )
        conn.commit()
        return expense_id
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
