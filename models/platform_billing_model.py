from datetime import datetime

from db import get_db_connection
from models import subscription_model
from utils.razorpay import quote_plan


def _next_invoice_no(cur):
    year = datetime.now().strftime("%Y")
    lock_name = f"vera_platform_inv_{year}"
    cur.execute("SELECT GET_LOCK(%s, 10) AS locked", (lock_name,))
    lock = cur.fetchone()
    if not lock or not int(lock["locked"]):
        raise ValueError("Could not allocate a platform invoice number.")
    cur.execute(
        """
        SELECT invoice_no FROM platform_invoices
        WHERE invoice_no LIKE %s
        ORDER BY invoice_no DESC
        LIMIT 1
        FOR UPDATE
        """,
        (f"PL{year}%",),
    )
    row = cur.fetchone()
    seq = int(str(row["invoice_no"])[-5:]) + 1 if row and row["invoice_no"] else 1
    return f"PL{year}{seq:05d}", lock_name


def list_for_tenant(tenant_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT i.invoice_no, i.total_paise, i.gst_paise, i.created_at,
                   p.gateway, p.gateway_payment_id, p.status
            FROM platform_invoices i
            LEFT JOIN platform_payments p ON p.invoice_id = i.id
            WHERE i.tenant_id=%s
            ORDER BY i.id DESC
            LIMIT 50
            """,
            (tenant_id,),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def record_order(gateway_order_id, tenant_id, plan, ex_paise, gst_paise, total_paise):
    if not gateway_order_id:
        raise ValueError("Missing order id.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_orders
            (gateway_order_id, tenant_id, plan_id, amount_ex_paise, gst_paise, total_paise,
             gst_rate, duration_days, max_users, extra_user_price_paise,
             allow_pos, allow_production, allow_services, plan_name)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                gateway_order_id,
                int(tenant_id),
                plan["id"],
                int(ex_paise),
                int(gst_paise),
                int(total_paise),
                plan.get("gst_rate") or 0,
                int(plan.get("duration_days") or 0),
                int(plan.get("max_users") or 5),
                int(plan.get("extra_user_price_paise") or 0),
                1 if plan.get("allow_pos", 1) else 0,
                1 if plan.get("allow_production", 1) else 0,
                1 if plan.get("allow_services", 1) else 0,
                (plan.get("name") or plan.get("code") or "Plan")[:80],
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def get_order(gateway_order_id):
    if not gateway_order_id:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM platform_orders WHERE gateway_order_id=%s",
            (gateway_order_id,),
        )
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def _terms_from_quote(quote, plan):
    if quote:
        return {
            "duration_days": quote["duration_days"],
            "max_users": quote["max_users"],
            "amount_ex_paise": quote["amount_ex_paise"],
            "price_paise": quote["amount_ex_paise"],
            "gst_rate": quote["gst_rate"],
            "extra_user_price_paise": quote["extra_user_price_paise"],
            "allow_pos": quote["allow_pos"],
            "allow_production": quote["allow_production"],
            "allow_services": quote["allow_services"],
        }
    return plan


def fulfill(tenant_id, plan, payment_id, order_id, amount_paise, source="razorpay"):
    if not payment_id:
        raise ValueError("Missing payment id.")
    quote = get_order(order_id)
    if quote:
        ex = int(quote["amount_ex_paise"])
        gst = int(quote["gst_paise"])
        total = int(quote["total_paise"])
        gst_rate = quote["gst_rate"]
        plan_id = int(quote["plan_id"])
        tenant_id = int(quote["tenant_id"])
    else:
        ex, gst, total = quote_plan(plan)
        gst_rate = plan["gst_rate"]
        plan_id = plan["id"]
    conn = get_db_connection()
    cur = conn.cursor()
    lock_name = None
    try:
        cur.execute(
            "SELECT id, invoice_id FROM platform_payments WHERE gateway_payment_id=%s",
            (payment_id,),
        )
        existing = cur.fetchone()
        if existing:
            return {"duplicate": True, "invoice_id": existing.get("invoice_id")}
        if int(amount_paise or 0) < total:
            raise ValueError("Paid amount is less than the quoted plan total.")
        invoice_no, lock_name = _next_invoice_no(cur)
        cur.execute(
            """
            INSERT INTO platform_invoices
            (tenant_id, invoice_no, plan_id, amount_ex_paise, gst_paise, total_paise, gst_rate)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (tenant_id, invoice_no, plan_id, ex, gst, total, gst_rate),
        )
        invoice_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO platform_payments
            (tenant_id, invoice_id, gateway, gateway_order_id, gateway_payment_id, amount_paise, status)
            VALUES (%s, %s, %s, %s, %s, %s, 'captured')
            """,
            (tenant_id, invoice_id, source, order_id, payment_id, total),
        )
        conn.commit()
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
    subscription_model.apply_paid(
        tenant_id,
        plan_id,
        note=f"{source} {payment_id}",
        quote=_terms_from_quote(quote, plan),
    )
    return {"duplicate": False, "invoice_no": invoice_no, "invoice_id": invoice_id, "total_paise": total}
