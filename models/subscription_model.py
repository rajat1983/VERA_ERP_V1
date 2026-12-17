from datetime import date, timedelta
from decimal import Decimal

from db import get_db_connection
from utils.plan_validate import parse_plan_form


def _grace_days(cur, override=None):
    if override is not None:
        return int(override)
    cur.execute(
        "SELECT setting_value FROM platform_settings WHERE setting_key='default_grace_days' LIMIT 1"
    )
    row = cur.fetchone()
    try:
        return int(row["setting_value"]) if row else 7
    except (TypeError, ValueError):
        return 7


def overview_counts():
    """Subscription status snapshot for the platform overview. Does not change rows or money."""
    counts = {
        "pending": 0,
        "active": 0,
        "grace": 0,
        "expired": 0,
        "suspended": 0,
        "cancelled": 0,
        "none": 0,
    }
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT COUNT(*) AS c FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='subscriptions'
            """
        )
        if not cur.fetchone()["c"]:
            return counts
        cur.execute("SELECT status, ends_on, grace_days FROM subscriptions")
        for row in cur.fetchall() or []:
            stored = (row.get("status") or "pending").strip().lower()
            status, _allowed = evaluate_status(stored, row.get("ends_on"), row.get("grace_days"))
            if status not in counts:
                counts[status] = 0
            counts[status] += 1
        cur.execute(
            """
            SELECT COUNT(*) AS c
            FROM tenants t
            LEFT JOIN subscriptions s ON s.tenant_id = t.id
            WHERE s.id IS NULL
            """
        )
        counts["none"] = int((cur.fetchone() or {}).get("c") or 0)
        return counts
    finally:
        cur.close()
        conn.close()


def collected_cash():
    """Captured subscription payments. Amount is rupees."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT COUNT(*) AS c FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='platform_payments'
            """
        )
        if not cur.fetchone()["c"]:
            return {"amount": Decimal("0.00"), "count": 0}
        cur.execute(
            """
            SELECT COUNT(*) AS c, IFNULL(SUM(amount_paise), 0) AS paise
            FROM platform_payments
            WHERE status='captured'
            """
        )
        row = cur.fetchone() or {}
        rupees = (Decimal(str(row.get("paise") or 0)) / Decimal("100")).quantize(Decimal("0.01"))
        return {"amount": rupees, "count": int(row.get("c") or 0)}
    finally:
        cur.close()
        conn.close()


def recent_webhook_failures(limit=5):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT COUNT(*) AS c FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='audit_log'
            """
        )
        if not cur.fetchone()["c"]:
            return []
        cur.execute(
            """
            SELECT created_at, detail
            FROM audit_log
            WHERE module='billing' AND action='FAIL' AND entity='webhook'
            ORDER BY id DESC
            LIMIT %s
            """,
            (int(limit),),
        )
        return cur.fetchall() or []
    finally:
        cur.close()
        conn.close()


def list_plans(public_only=False, include_inactive=False):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        sql = "SELECT * FROM subscription_plans WHERE 1=1"
        if not include_inactive:
            sql += " AND is_active=1"
        if public_only:
            sql += " AND is_public=1"
        sql += " ORDER BY duration_days"
        cur.execute(sql)
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def get_plan(plan_id):
    try:
        plan_id = int(plan_id)
    except (TypeError, ValueError):
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM subscription_plans WHERE id=%s", (plan_id,))
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


_SUBSCRIPTION_SELECT = """
            SELECT s.*, p.code AS plan_code, p.name AS plan_name,
                   IFNULL(s.purchased_duration_days, p.duration_days) AS duration_days,
                   IFNULL(s.purchased_price_paise, p.price_paise) AS price_paise,
                   IFNULL(s.purchased_gst_rate, p.gst_rate) AS gst_rate,
                   IFNULL(s.purchased_max_users, p.max_users) AS included_users,
                   IFNULL(s.purchased_allow_pos, p.allow_pos) AS allow_pos,
                   IFNULL(s.purchased_allow_production, p.allow_production) AS allow_production,
                   IFNULL(s.purchased_allow_services, p.allow_services) AS allow_services,
                   IFNULL(s.purchased_extra_user_price_paise, p.extra_user_price_paise)
                       AS plan_extra_user_price_paise
            FROM subscriptions s
            JOIN subscription_plans p ON p.id = s.plan_id
            WHERE s.tenant_id=%s
            LIMIT 1
"""


def backfill_purchased_terms_on_cursor(cur):
    """Copy current catalog terms onto existing non-pending subscriptions.

    Only fills NULL purchased_* columns. Pending rows stay NULL until activation.
    Safe to run more than once.
    """
    cur.execute(
        """
        SELECT COUNT(*) AS c FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME='subscriptions'
          AND COLUMN_NAME='purchased_max_users'
        """
    )
    if not cur.fetchone()["c"]:
        return 0
    cur.execute(
        """
        UPDATE subscriptions s
        INNER JOIN subscription_plans p ON p.id = s.plan_id
        SET
            s.purchased_max_users = IFNULL(s.purchased_max_users, p.max_users),
            s.purchased_duration_days = IFNULL(s.purchased_duration_days, p.duration_days),
            s.purchased_price_paise = IFNULL(s.purchased_price_paise, p.price_paise),
            s.purchased_gst_rate = IFNULL(s.purchased_gst_rate, p.gst_rate),
            s.purchased_extra_user_price_paise = IFNULL(
                s.purchased_extra_user_price_paise, p.extra_user_price_paise
            ),
            s.purchased_allow_pos = IFNULL(s.purchased_allow_pos, p.allow_pos),
            s.purchased_allow_production = IFNULL(
                s.purchased_allow_production, p.allow_production
            ),
            s.purchased_allow_services = IFNULL(s.purchased_allow_services, p.allow_services)
        WHERE LOWER(IFNULL(s.status, '')) <> 'pending'
          AND (
              s.purchased_max_users IS NULL
              OR s.purchased_duration_days IS NULL
              OR s.purchased_price_paise IS NULL
              OR s.purchased_gst_rate IS NULL
              OR s.purchased_extra_user_price_paise IS NULL
              OR s.purchased_allow_pos IS NULL
              OR s.purchased_allow_production IS NULL
              OR s.purchased_allow_services IS NULL
          )
        """
    )
    return cur.rowcount


def backfill_purchased_terms():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        changed = backfill_purchased_terms_on_cursor(cur)
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def update_plan(plan_id, payload):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        backfill_purchased_terms_on_cursor(cur)
        cur.execute("SELECT id, code FROM subscription_plans WHERE id=%s", (plan_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError("Plan not found.")
        cur.execute(
            """
            UPDATE subscription_plans
            SET name=%s, duration_days=%s, price_paise=%s, gst_rate=%s,
                max_users=%s, is_public=%s, is_active=%s,
                allow_pos=%s, allow_production=%s, allow_services=%s,
                extra_user_price_paise=%s
            WHERE id=%s
            """,
            (
                payload["name"],
                payload["duration_days"],
                payload["price_paise"],
                payload["gst_rate"],
                payload["max_users"],
                1 if payload["is_public"] else 0,
                1 if payload["is_active"] else 0,
                1 if payload["allow_pos"] else 0,
                1 if payload["allow_production"] else 0,
                1 if payload["allow_services"] else 0,
                payload["extra_user_price_paise"],
                plan_id,
            ),
        )
        conn.commit()
        return get_plan(plan_id)
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _flag(value, default=1):
    if value is None:
        return 1 if default else 0
    return 1 if value else 0


def snapshot_terms_from_plan(plan, quote=None):
    src = quote or plan or {}
    duration = src.get("duration_days")
    if duration is None:
        duration = (plan or {}).get("duration_days") or 365
    max_users = src.get("max_users")
    if max_users is None:
        max_users = (plan or {}).get("max_users") or 5
    price = src.get("amount_ex_paise")
    if price is None:
        price = src.get("price_paise")
    if price is None:
        price = (plan or {}).get("price_paise") or 0
    gst = src.get("gst_rate")
    if gst is None:
        gst = (plan or {}).get("gst_rate") or 0
    extra = src.get("extra_user_price_paise")
    if extra is None:
        extra = (plan or {}).get("extra_user_price_paise") or 0
    return {
        "purchased_duration_days": int(duration),
        "purchased_max_users": int(max_users),
        "purchased_price_paise": int(price),
        "purchased_gst_rate": Decimal(str(gst)),
        "purchased_extra_user_price_paise": int(extra),
        "purchased_allow_pos": _flag(src.get("allow_pos", (plan or {}).get("allow_pos", 1))),
        "purchased_allow_production": _flag(
            src.get("allow_production", (plan or {}).get("allow_production", 1))
        ),
        "purchased_allow_services": _flag(
            src.get("allow_services", (plan or {}).get("allow_services", 1))
        ),
    }


def _write_purchased_terms(cur, subscription_id, terms):
    cur.execute(
        """
        UPDATE subscriptions
        SET purchased_max_users=%s,
            purchased_duration_days=%s,
            purchased_price_paise=%s,
            purchased_gst_rate=%s,
            purchased_extra_user_price_paise=%s,
            purchased_allow_pos=%s,
            purchased_allow_production=%s,
            purchased_allow_services=%s
        WHERE id=%s
        """,
        (
            terms["purchased_max_users"],
            terms["purchased_duration_days"],
            terms["purchased_price_paise"],
            terms["purchased_gst_rate"],
            terms["purchased_extra_user_price_paise"],
            terms["purchased_allow_pos"],
            terms["purchased_allow_production"],
            terms["purchased_allow_services"],
            subscription_id,
        ),
    )


def get_for_tenant(tenant_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(_SUBSCRIPTION_SELECT, (tenant_id,))
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def list_events(tenant_id, limit=20):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT event_type, notes, created_at
            FROM subscription_events
            WHERE tenant_id=%s
            ORDER BY id DESC
            LIMIT %s
            """,
            (tenant_id, int(limit)),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _has_event_payment_ref(cur):
    cur.execute(
        """
        SELECT COUNT(*) AS c FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME='subscription_events'
          AND COLUMN_NAME='payment_ref'
        """
    )
    return cur.fetchone()["c"] > 0


def _add_event(cur, tenant_id, subscription_id, event_type, notes="", payment_ref=None):
    ref = (payment_ref or "")[:80] or None
    if _has_event_payment_ref(cur):
        cur.execute(
            """
            INSERT INTO subscription_events
            (tenant_id, subscription_id, event_type, notes, payment_ref)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (tenant_id, subscription_id, event_type, (notes or "")[:255], ref),
        )
        return
    cur.execute(
        """
        INSERT INTO subscription_events (tenant_id, subscription_id, event_type, notes)
        VALUES (%s, %s, %s, %s)
        """,
        (tenant_id, subscription_id, event_type, (notes or "")[:255]),
    )


def ensure_pending_on_cursor(cur, tenant_id, plan):
    """Create a pending subscription on an open provisioning cursor. Does not commit or activate."""
    if not plan or not plan.get("is_active"):
        raise ValueError("Choose a valid plan.")
    if not plan.get("id"):
        raise ValueError("Choose a valid plan.")
    grace = _grace_days(cur)
    cur.execute(
        """
        INSERT INTO subscriptions (tenant_id, plan_id, status, grace_days)
        VALUES (%s, %s, 'pending', %s)
        ON DUPLICATE KEY UPDATE plan_id=VALUES(plan_id), status='pending'
        """,
        (tenant_id, plan["id"], grace),
    )
    cur.execute("SELECT id, status FROM subscriptions WHERE tenant_id=%s", (tenant_id,))
    sub = cur.fetchone()
    if not sub:
        raise ValueError("Could not create a pending subscription.")
    if (sub.get("status") or "").lower() != "pending":
        cur.execute(
            "UPDATE subscriptions SET status='pending', plan_id=%s WHERE id=%s AND tenant_id=%s",
            (plan["id"], sub["id"], tenant_id),
        )
    _add_event(cur, tenant_id, sub["id"], "pending", "Plan %s" % plan.get("code"))
    return sub["id"]


def ensure_pending(tenant_id, plan_id):
    plan = get_plan(plan_id)
    if not plan or not plan.get("is_active"):
        raise ValueError("Choose a valid plan.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        ensure_pending_on_cursor(cur, tenant_id, plan)
        conn.commit()
        return get_for_tenant(tenant_id)
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def activate(tenant_id, plan_id=None, note="Activated", quote=None, payment_ref=None):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM subscriptions WHERE tenant_id=%s LIMIT 1", (tenant_id,))
        sub = cur.fetchone()
        plan_id = int(plan_id or (sub["plan_id"] if sub else 0))
        cur.execute("SELECT * FROM subscription_plans WHERE id=%s", (plan_id,))
        plan = cur.fetchone()
        if not plan:
            raise ValueError("Plan not found.")
        terms = snapshot_terms_from_plan(plan, quote)
        today = date.today()
        ends = today + timedelta(days=terms["purchased_duration_days"])
        grace = _grace_days(cur, sub["grace_days"] if sub else None)
        if sub:
            cur.execute(
                """
                UPDATE subscriptions
                SET plan_id=%s, status='active', starts_on=%s, ends_on=%s, grace_days=%s
                WHERE id=%s
                """,
                (plan_id, today, ends, grace, sub["id"]),
            )
            sub_id = sub["id"]
        else:
            cur.execute(
                """
                INSERT INTO subscriptions (tenant_id, plan_id, status, starts_on, ends_on, grace_days)
                VALUES (%s, %s, 'active', %s, %s, %s)
                """,
                (tenant_id, plan_id, today, ends, grace),
            )
            sub_id = cur.lastrowid
        _write_purchased_terms(cur, sub_id, terms)
        _add_event(cur, tenant_id, sub_id, "activate", note, payment_ref=payment_ref)
        conn.commit()
        return get_for_tenant(tenant_id)
    except ValueError:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def apply_paid(tenant_id, plan_id, note="Payment", quote=None, payment_ref=None):
    current = access(tenant_id)
    if current.get("allowed") and current.get("status") in ("active", "grace"):
        return extend(tenant_id, note=note, plan_id=plan_id, quote=quote, payment_ref=payment_ref)
    return activate(tenant_id, plan_id, note=note, quote=quote, payment_ref=payment_ref)


def extend(tenant_id, note="Extended", plan_id=None, quote=None, payment_ref=None):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT s.*, IFNULL(s.purchased_duration_days, p.duration_days) AS duration_days
            FROM subscriptions s
            JOIN subscription_plans p ON p.id = s.plan_id
            WHERE s.tenant_id=%s
            LIMIT 1
            """,
            (tenant_id,),
        )
        sub = cur.fetchone()
        if not sub:
            raise ValueError("No subscription to extend.")
        if plan_id:
            cur.execute("SELECT * FROM subscription_plans WHERE id=%s", (plan_id,))
            plan = cur.fetchone()
            if not plan:
                raise ValueError("Plan not found.")
        else:
            cur.execute("SELECT * FROM subscription_plans WHERE id=%s", (sub["plan_id"],))
            plan = cur.fetchone()
            plan_id = sub["plan_id"]
        terms = snapshot_terms_from_plan(plan, quote)
        duration = terms["purchased_duration_days"]
        today = date.today()
        current_end = sub.get("ends_on") or today
        base = current_end if current_end and current_end > today else today
        ends = base + timedelta(days=duration)
        cur.execute(
            """
            UPDATE subscriptions
            SET plan_id=%s, status='active', ends_on=%s, starts_on=IFNULL(starts_on, %s)
            WHERE id=%s
            """,
            (plan_id, ends, today, sub["id"]),
        )
        _write_purchased_terms(cur, sub["id"], terms)
        _add_event(cur, tenant_id, sub["id"], "extend", note, payment_ref=payment_ref)
        conn.commit()
        return get_for_tenant(tenant_id)
    except ValueError:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def set_subscription_status(tenant_id, status, note=""):
    status = (status or "").strip().lower()
    if status not in ("pending", "active", "grace", "expired", "suspended", "cancelled"):
        raise ValueError("Invalid subscription status.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM subscriptions WHERE tenant_id=%s LIMIT 1", (tenant_id,))
        sub = cur.fetchone()
        if not sub:
            raise ValueError("No subscription.")
        cur.execute("UPDATE subscriptions SET status=%s WHERE id=%s", (status, sub["id"]))
        _add_event(cur, tenant_id, sub["id"], status, note)
        conn.commit()
    except ValueError:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def extra_seat_charge_paise(extra_users, price_paise):
    extra_users = max(0, int(extra_users or 0))
    return extra_users * max(0, int(price_paise or 0))


def effective_user_limit(included_users, extra_users):
    return max(0, int(included_users or 0)) + max(0, int(extra_users or 0))


def resolve_extra_user_price(shop_price_paise, plan_price_paise):
    if shop_price_paise is None or shop_price_paise == "":
        return max(0, int(plan_price_paise or 0))
    return max(0, int(shop_price_paise))


def set_extra_seats(tenant_id, extra_users, extra_user_price_paise=None):
    extra_users = int(extra_users)
    if extra_users < 0:
        raise ValueError("Extra users cannot be negative.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM subscriptions WHERE tenant_id=%s LIMIT 1", (tenant_id,))
        sub = cur.fetchone()
        if not sub:
            raise ValueError("Activate a plan for this shop before adding extra users.")
        if extra_user_price_paise is None or extra_user_price_paise == "":
            price = None
        else:
            price = max(0, int(round(float(extra_user_price_paise))))
        cur.execute(
            """
            UPDATE subscriptions
            SET extra_users=%s, extra_user_price_paise=%s
            WHERE id=%s
            """,
            (extra_users, price, sub["id"]),
        )
        _add_event(
            cur,
            tenant_id,
            sub["id"],
            "seats",
            f"Extra users {extra_users}" + ("" if price is None else f", ₹{price / 100:.0f}/user"),
        )
        conn.commit()
        return access(tenant_id)
    except ValueError:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def evaluate_status(status, ends_on, grace_days, today=None):
    today = today or date.today()
    status = (status or "pending").lower()
    grace = int(grace_days or 7)
    if status in ("suspended", "cancelled", "pending"):
        return status, False
    if ends_on is None:
        return status, status == "active"
    if today <= ends_on:
        return "active", True
    if today <= ends_on + timedelta(days=grace):
        return "grace", True
    return "expired", False


def access(tenant_id):
    """Return access dict. Mutates expired/grace based on dates."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT status FROM tenants WHERE id=%s", (tenant_id,))
        tenant = cur.fetchone()
        tenant_status = ((tenant or {}).get("status") or "active").lower()
        cur.execute(_SUBSCRIPTION_SELECT, (tenant_id,))
        sub = cur.fetchone()
        if not sub:
            return {
                "allowed": False,
                "status": "pending",
                "plan_name": None,
                "ends_on": None,
                "included_users": 5,
                "extra_users": 0,
                "extra_user_price_paise": 0,
                "extra_charge_paise": 0,
                "max_users": 5,
                "allow_pos": True,
                "allow_production": True,
                "allow_services": True,
                "message": "No subscription. Ask Super Admin to activate a plan.",
                "tenant_status": tenant_status,
            }
        today = date.today()
        ends = sub.get("ends_on")
        grace = int(sub.get("grace_days") or 7)
        stored = (sub.get("status") or "pending").lower()
        status, allowed = evaluate_status(stored, ends, grace, today)
        if status != stored and stored not in ("suspended", "cancelled", "pending"):
            cur.execute("UPDATE subscriptions SET status=%s WHERE id=%s", (status, sub["id"]))
            conn.commit()
        messages = {
            "pending": "This shop is waiting for Super Admin to activate a plan.",
            "grace": f"Subscription ended {ends}. ERP stays open until {ends + timedelta(days=grace) if ends else ''} (grace).",
            "expired": "Subscription has ended. Ask Super Admin to extend or mark paid.",
            "suspended": "Subscription is suspended.",
            "cancelled": "Subscription is cancelled.",
            "active": None,
        }
        included = int(sub.get("included_users") or 5)
        extra = int(sub.get("extra_users") or 0)
        extra_price = resolve_extra_user_price(
            sub.get("extra_user_price_paise"),
            sub.get("plan_extra_user_price_paise"),
        )
        if tenant_status != "active":
            allowed = False
        return {
            "allowed": allowed,
            "status": status,
            "tenant_status": tenant_status,
            "plan_name": sub.get("plan_name"),
            "plan_code": sub.get("plan_code"),
            "starts_on": sub.get("starts_on"),
            "ends_on": ends,
            "grace_days": grace,
            "message": messages.get(status),
            "subscription_id": sub["id"],
            "included_users": included,
            "extra_users": extra,
            "extra_user_price_paise": extra_price,
            "plan_extra_user_price_paise": int(sub.get("plan_extra_user_price_paise") or 0),
            "extra_charge_paise": extra_seat_charge_paise(extra, extra_price),
            "max_users": effective_user_limit(included, extra),
            "allow_pos": bool(sub.get("allow_pos", 1)),
            "allow_production": bool(sub.get("allow_production", 1)),
            "allow_services": bool(sub.get("allow_services", 1)),
        }
    finally:
        cur.close()
        conn.close()


def format_price(paise):
    rupees = int(paise or 0) / 100.0
    return f"₹{rupees:,.0f}"
