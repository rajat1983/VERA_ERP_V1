import logging
from datetime import datetime

from pymysql.err import IntegrityError

from db import get_db_connection
from models import subscription_model
from utils.razorpay import quote_plan

logger = logging.getLogger(__name__)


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


def _payment_lock_name(payment_id):
    return ("vera_pf_" + str(payment_id))[:64]


def _has_payment_applied_col(cur):
    cur.execute(
        """
        SELECT COUNT(*) AS c FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME='platform_payments'
          AND COLUMN_NAME='subscription_applied'
        """
    )
    return cur.fetchone()["c"] > 0


def _load_payment(cur, payment_id):
    cur.execute(
        """
        SELECT p.id, p.invoice_id, p.tenant_id, p.gateway_order_id, p.amount_paise,
               IFNULL(p.subscription_applied, 1) AS subscription_applied,
               i.invoice_no, i.tenant_id AS invoice_tenant_id,
               i.plan_id AS invoice_plan_id, i.total_paise AS invoice_total_paise
        FROM platform_payments p
        LEFT JOIN platform_invoices i ON i.id = p.invoice_id
        WHERE p.gateway_payment_id=%s
        LIMIT 1
        """,
        (payment_id,),
    )
    return cur.fetchone()


def _assert_existing_payment_matches(existing, tenant_id, order_id, amount_paise, plan_id, quote):
    """Reject reuse of a captured payment against a different shop, order, amount, or plan."""
    if int(existing.get("tenant_id") or 0) != int(tenant_id):
        raise ValueError("Payment does not belong to this shop.")
    stored_order = existing.get("gateway_order_id") or ""
    incoming_order = order_id or ""
    if stored_order != incoming_order:
        raise ValueError("Payment does not match this order.")
    if int(existing.get("amount_paise") or 0) != int(amount_paise):
        raise ValueError("Payment amount does not match the original capture.")
    inv_tenant = existing.get("invoice_tenant_id")
    if inv_tenant is not None and int(inv_tenant) != int(tenant_id):
        raise ValueError("Invoice does not belong to this shop.")
    expected_plan = int(quote["plan_id"]) if quote else int(plan_id)
    inv_plan = existing.get("invoice_plan_id")
    if inv_plan is not None and int(inv_plan) != expected_plan:
        raise ValueError("Invoice does not match this plan.")
    if quote:
        if int(existing.get("tenant_id") or 0) != int(quote["tenant_id"]):
            raise ValueError("Payment does not belong to this shop.")
        quote_order = quote.get("gateway_order_id") or incoming_order
        if stored_order and stored_order != quote_order:
            raise ValueError("Payment does not match this order.")
        if int(existing.get("amount_paise") or 0) != int(quote["total_paise"]):
            raise ValueError("Payment amount does not match the original capture.")
        if inv_plan is not None and int(inv_plan) != int(quote["plan_id"]):
            raise ValueError("Invoice does not match this plan.")
        inv_total = existing.get("invoice_total_paise")
        if inv_total is not None and int(inv_total) != int(quote["total_paise"]):
            raise ValueError("Invoice does not match this order.")


def _mark_subscription_applied(cur, payment_row_id):
    if not payment_row_id:
        return
    if not _has_payment_applied_col(cur):
        return
    cur.execute(
        "UPDATE platform_payments SET subscription_applied=1 WHERE id=%s",
        (payment_row_id,),
    )


def _activation_note_candidates(payment_id, source=""):
    pid = str(payment_id)
    notes = []
    if source:
        notes.append("%s %s" % (source, pid))
    for prefix in ("razorpay", "test"):
        notes.append("%s %s" % (prefix, pid))
    notes.append(pid)
    unique = []
    for note in notes:
        if note not in unique:
            unique.append(note)
    return unique


def _activation_event_exists(cur, tenant_id, payment_id, source=""):
    pid = str(payment_id)
    notes = _activation_note_candidates(pid, source)
    placeholders = ",".join(["%s"] * len(notes))
    if subscription_model._has_event_payment_ref(cur):
        cur.execute(
            """
            SELECT id FROM subscription_events
            WHERE tenant_id=%s
              AND (
                payment_ref=%s
                OR (payment_ref IS NULL AND notes IN ("""
            + placeholders
            + """))
              )
            LIMIT 1
            """,
            (tenant_id, pid) + tuple(notes),
        )
    else:
        cur.execute(
            """
            SELECT id FROM subscription_events
            WHERE tenant_id=%s AND notes IN ("""
            + placeholders
            + """)
            LIMIT 1
            """,
            (tenant_id,) + tuple(notes),
        )
    return cur.fetchone() is not None


def _apply_paid_once(cur, conn, tenant_id, plan_id, payment_id, source, quote, plan, payment_row_id):
    if not _activation_event_exists(cur, tenant_id, payment_id, source=source):
        try:
            subscription_model.apply_paid(
                tenant_id,
                plan_id,
                note="%s %s" % (source, payment_id),
                quote=_terms_from_quote(quote, plan),
                payment_ref=str(payment_id)[:80],
            )
        except Exception:
            logger.exception("Subscription activation failed after payment %s", payment_id)
            raise ValueError(
                "Payment was recorded. Subscription is not active yet. Retry."
            ) from None
        try:
            from services.notifications.engine import notify_payment_received, notify_plan_activated, notify_shop_registered
            notify_shop_registered(tenant_id)
            notify_plan_activated(tenant_id)
            cur.execute("SELECT amount_paise FROM platform_payments WHERE id=%s", (payment_row_id,))
            paid_row = cur.fetchone() or {}
            notify_payment_received(tenant_id, int(paid_row.get("amount_paise") or 0) / 100)
        except Exception:
            logger.exception("Subscription email failed for tenant %s", tenant_id)
    _mark_subscription_applied(cur, payment_row_id)
    conn.commit()


def _duplicate_or_recover(
    cur, conn, existing, tenant_id, order_id, paid, plan_id, payment_id, source, quote, plan, total
):
    _assert_existing_payment_matches(existing, tenant_id, order_id, paid, plan_id, quote)
    recovered = not int(existing.get("subscription_applied") or 0)
    if recovered:
        _apply_paid_once(
            cur, conn, tenant_id, plan_id, payment_id, source, quote, plan, existing["id"]
        )
    return {
        "duplicate": True,
        "invoice_id": existing.get("invoice_id"),
        "invoice_no": existing.get("invoice_no"),
        "total_paise": total,
        "recovered": recovered,
    }


def _next_invoice_no_unlocked(cur):
    year = datetime.now().strftime("%Y")
    cur.execute(
        """
        SELECT invoice_no FROM platform_invoices
        WHERE invoice_no LIKE %s
        ORDER BY invoice_no DESC
        LIMIT 1
        """,
        (f"PL{year}%",),
    )
    row = cur.fetchone()
    seq = int(str(row["invoice_no"])[-5:]) + 1 if row and row["invoice_no"] else 1
    return f"PL{year}{seq:05d}"


def fulfill(tenant_id, plan, payment_id, order_id, amount_paise, source="razorpay"):
    if not payment_id:
        raise ValueError("Missing payment id.")
    try:
        tenant_id = int(tenant_id)
    except (TypeError, ValueError):
        raise ValueError("Shop is required.") from None
    quote = get_order(order_id)
    if quote:
        if int(quote["tenant_id"]) != tenant_id:
            raise ValueError("Payment does not belong to this shop.")
        ex = int(quote["amount_ex_paise"])
        gst = int(quote["gst_paise"])
        total = int(quote["total_paise"])
        gst_rate = quote["gst_rate"]
        plan_id = int(quote["plan_id"])
        paid = int(amount_paise or 0)
        if paid != total:
            raise ValueError("Paid amount does not match the order total.")
    else:
        # Legacy checkout: no platform_orders row. Amount is checked against the
        # live catalog quote. A plan edit after that checkout can still change
        # the expected total; tenant is taken from the caller, not a stored order.
        if not plan:
            raise ValueError("Plan not found.")
        ex, gst, total = quote_plan(plan)
        gst_rate = plan["gst_rate"]
        plan_id = plan["id"]
        paid = int(amount_paise or 0)
        if paid != total:
            raise ValueError("Paid amount does not match the plan total.")
    conn = get_db_connection()
    cur = conn.cursor()
    pay_lock = _payment_lock_name(payment_id)
    pay_locked = False
    invoice_no = None
    invoice_id = None
    payment_row_id = None
    recovered = False
    duplicate = False
    try:
        cur.execute("SELECT GET_LOCK(%s, 10) AS locked", (pay_lock,))
        lock = cur.fetchone()
        if not lock or not int(lock["locked"]):
            raise ValueError("Could not record this payment. Try again.")
        pay_locked = True
        existing = _load_payment(cur, payment_id)
        if existing:
            return _duplicate_or_recover(
                cur,
                conn,
                existing,
                tenant_id,
                order_id,
                paid,
                plan_id,
                payment_id,
                source,
                quote,
                plan,
                total,
            )
        else:
            inserted = False
            last_integrity = None
            for _ in range(8):
                invoice_no = _next_invoice_no_unlocked(cur)
                try:
                    cur.execute(
                        """
                        INSERT INTO platform_invoices
                        (tenant_id, invoice_no, plan_id, amount_ex_paise, gst_paise, total_paise, gst_rate)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (tenant_id, invoice_no, plan_id, ex, gst, total, gst_rate),
                    )
                    inserted = True
                    break
                except IntegrityError as exc:
                    last_integrity = exc
                    conn.rollback()
                    existing = _load_payment(cur, payment_id)
                    if existing:
                        break
            if not inserted:
                existing = _load_payment(cur, payment_id)
                if existing:
                    return _duplicate_or_recover(
                        cur,
                        conn,
                        existing,
                        tenant_id,
                        order_id,
                        paid,
                        plan_id,
                        payment_id,
                        source,
                        quote,
                        plan,
                        total,
                    )
                raise ValueError("Could not allocate a platform invoice number.") from last_integrity
            else:
                invoice_id = cur.lastrowid
                applied_col = _has_payment_applied_col(cur)
                if applied_col:
                    cur.execute(
                        """
                        INSERT INTO platform_payments
                        (tenant_id, invoice_id, gateway, gateway_order_id, gateway_payment_id,
                         amount_paise, status, subscription_applied)
                        VALUES (%s, %s, %s, %s, %s, %s, 'captured', 0)
                        """,
                        (tenant_id, invoice_id, source, order_id, payment_id, paid),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO platform_payments
                        (tenant_id, invoice_id, gateway, gateway_order_id, gateway_payment_id,
                         amount_paise, status)
                        VALUES (%s, %s, %s, %s, %s, %s, 'captured')
                        """,
                        (tenant_id, invoice_id, source, order_id, payment_id, paid),
                    )
                payment_row_id = cur.lastrowid
            conn.commit()

        _apply_paid_once(cur, conn, tenant_id, plan_id, payment_id, source, quote, plan, payment_row_id)
        return {
            "duplicate": duplicate,
            "invoice_id": invoice_id,
            "invoice_no": invoice_no,
            "total_paise": total,
            "recovered": recovered,
        }
    except IntegrityError:
        conn.rollback()
        existing = _load_payment(cur, payment_id)
        if existing:
            return _duplicate_or_recover(
                cur,
                conn,
                existing,
                tenant_id,
                order_id,
                paid,
                plan_id,
                payment_id,
                source,
                quote,
                plan,
                total,
            )
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        if pay_locked:
            try:
                cur.execute("SELECT RELEASE_LOCK(%s)", (pay_lock,))
            except Exception:
                logger.exception("Could not release payment lock.")
        cur.close()
        conn.close()
