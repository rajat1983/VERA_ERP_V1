import logging
import re

from pymysql.err import IntegrityError

from db import get_db_connection
from utils.shop_type import DEFAULT as DEFAULT_SHOP_TYPE
from utils.shop_type import normalize as normalize_shop_type
from utils.shop_type import require as require_shop_type

logger = logging.getLogger(__name__)

_SHOP_CODE_LOCK = "vera_shop_code"
_AUTO_CODE_RETRIES = 8
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}$")
_SHOP_CODE_RE = re.compile(r"^[A-Z0-9]{3,16}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,80}$")
_PROVISION_TABLES = (
    "subscription_events",
    "subscriptions",
    "users",
    "company",
    "product_units",
    "product_types",
    "product_categories",
    "product_brands",
    "service_categories",
)
_OPERATIONAL_TABLES = ("sales", "purchases", "pos_sales")


def _has_table(cur, table):
    cur.execute(
        """
        SELECT COUNT(*) AS c
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s
        """,
        (table,),
    )
    return cur.fetchone()["c"] > 0


def _seed_product_lookups(cur, tenant_id):
    if _has_table(cur, "product_units"):
        for name in ("pcs", "pack", "box", "kg", "ltr", "dozen", "set"):
            cur.execute(
                "INSERT IGNORE INTO product_units (tenant_id, name) VALUES (%s, %s)",
                (tenant_id, name),
            )
    if _has_table(cur, "product_types"):
        for code, name in (
            ("finished_goods", "Finished goods"),
            ("raw_material", "Raw material"),
            ("service", "Service"),
        ):
            cur.execute(
                "INSERT IGNORE INTO product_types (tenant_id, name, code) VALUES (%s, %s, %s)",
                (tenant_id, name, code),
            )


def _has_column(cur, table, column):
    cur.execute(
        """
        SELECT COUNT(*) AS c
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s
        """,
        (table, column),
    )
    return cur.fetchone()["c"] > 0


def get_by_shop_code(shop_code):
    code = (shop_code or "").strip().upper()
    if not code:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, shop_code, name, slug, status, shop_type
            FROM tenants
            WHERE shop_code=%s
            LIMIT 1
            """,
            (code,),
        )
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def get_by_id(tenant_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, shop_code, name, slug, status, shop_type
            FROM tenants
            WHERE id=%s
            LIMIT 1
            """,
            (tenant_id,),
        )
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def _acquire_shop_code_lock(cur):
    cur.execute("SELECT GET_LOCK(%s, 10) AS locked", (_SHOP_CODE_LOCK,))
    row = cur.fetchone()
    if not row or not row["locked"]:
        raise RuntimeError("Could not allocate a shop code.")


def _release_shop_code_lock(cur):
    try:
        cur.execute("SELECT RELEASE_LOCK(%s)", (_SHOP_CODE_LOCK,))
    except Exception:
        logger.exception("Could not release shop-code lock.")


def _next_auto_shop_code(cur):
    cur.execute(
        """
        SELECT IFNULL(MAX(CAST(SUBSTRING(shop_code, 5) AS UNSIGNED)), 0) + 1 AS next_n
        FROM tenants
        WHERE shop_code LIKE 'SHOP%%'
        """
    )
    next_n = int((cur.fetchone() or {}).get("next_n") or 1)
    return "SHOP%04d" % next_n


def next_shop_code():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        _acquire_shop_code_lock(cur)
        return _next_auto_shop_code(cur)
    finally:
        _release_shop_code_lock(cur)
        cur.close()
        conn.close()


def normalize_shop_code_input(raw):
    text = (raw or "").strip().upper()
    if not text:
        return None
    if not _SHOP_CODE_RE.fullmatch(text):
        raise ValueError("Shop code must be 3 to 16 letters or numbers.")
    return text


def validate_shop_password(password):
    if password is None or password != str(password):
        raise ValueError("Password is required.")
    if password != password.strip():
        raise ValueError("Password cannot start or end with spaces.")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    if len(password) > 128:
        raise ValueError("Password is too long.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise ValueError("Password must include a letter and a number.")
    return password


def parse_shop_create_form(form):
    name = (form.get("name") or "").strip()
    if not name:
        raise ValueError("Shop name is required.")
    if len(name) > 160:
        raise ValueError("Shop name is too long.")
    owner_name = (form.get("owner_name") or "").strip()
    if not owner_name:
        raise ValueError("Owner name is required.")
    if len(owner_name) > 120:
        raise ValueError("Owner name is too long.")
    username = (form.get("owner_username") or "").strip()
    if not username:
        raise ValueError("Username is required.")
    if not _USERNAME_RE.fullmatch(username):
        raise ValueError("Username must be 3 to 80 letters, numbers, dots, hyphens or underscores.")
    email = (form.get("owner_email") or "").strip().lower()
    if not email:
        raise ValueError("Email is required.")
    if len(email) > 120 or not _EMAIL_RE.fullmatch(email):
        raise ValueError("Enter a valid email address.")
    password = validate_shop_password(form.get("owner_password"))
    shop_type = require_shop_type(form.get("shop_type"))
    shop_code = normalize_shop_code_input(form.get("shop_code"))
    return {
        "name": name,
        "shop_code": shop_code,
        "shop_type": shop_type,
        "owner_name": owner_name,
        "owner_username": username,
        "owner_email": email,
        "owner_password": password,
    }


def list_tenants(status=None, search=""):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        where = ["1=1"]
        params = []
        if status:
            where.append("t.status=%s")
            params.append(status)
        if search:
            where.append("(t.name LIKE %s OR t.shop_code LIKE %s)")
            like = f"%{search.strip()}%"
            params.extend([like, like])
        cur.execute(
            f"""
            SELECT t.id, t.shop_code, t.name, t.slug, t.status, t.shop_type, t.created_at,
                   (SELECT COUNT(*) FROM users u WHERE u.tenant_id=t.id) AS user_count,
                   s.status AS subscription_status, s.ends_on, p.name AS plan_name
            FROM tenants t
            LEFT JOIN subscriptions s ON s.tenant_id = t.id
            LEFT JOIN subscription_plans p ON p.id = s.plan_id
            WHERE {" AND ".join(where)}
            ORDER BY t.id DESC
            """,
            params,
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def counts():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT
              COUNT(*) AS total,
              SUM(status='active') AS active,
              SUM(status='suspended') AS suspended
            FROM tenants
            """
        )
        row = cur.fetchone() or {}
        return {
            "total": int(row.get("total") or 0),
            "active": int(row.get("active") or 0),
            "suspended": int(row.get("suspended") or 0),
        }
    finally:
        cur.close()
        conn.close()


def set_status(tenant_id, status):
    status = (status or "").strip().lower()
    if status not in ("active", "suspended"):
        raise ValueError("Status must be active or suspended.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("UPDATE tenants SET status=%s WHERE id=%s", (status, tenant_id))
        if cur.rowcount == 0:
            raise ValueError("Shop not found.")
        conn.commit()
    except ValueError:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def list_shop_users(tenant_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT u.id, u.username, u.full_name, u.email, u.status, u.is_active, r.name AS role
            FROM users u
            LEFT JOIN roles r ON r.id = u.role_id
            WHERE u.tenant_id=%s
            ORDER BY u.id
            """,
            (tenant_id,),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _tenant_has_operational_data(cur, tenant_id):
    for table in _OPERATIONAL_TABLES:
        if not _has_table(cur, table):
            continue
        cur.execute(
            "SELECT COUNT(*) AS c FROM `%s` WHERE tenant_id=%%s" % table,
            (tenant_id,),
        )
        if int((cur.fetchone() or {}).get("c") or 0) > 0:
            return True
    return False


def _delete_provision_rows(cur, tenant_id):
    for table in _PROVISION_TABLES:
        if not _has_table(cur, table):
            continue
        if table == "company" and not _has_column(cur, "company", "tenant_id"):
            continue
        cur.execute("DELETE FROM `%s` WHERE tenant_id=%%s" % table, (tenant_id,))
    cur.execute("DELETE FROM tenants WHERE id=%s", (tenant_id,))


def delete_tenant(tenant_id):
    """Remove a shop that has not taken operational data. Used if onboarding fails."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        _delete_provision_rows(cur, tenant_id)
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Failed to delete incomplete tenant %s", tenant_id)
        raise
    finally:
        cur.close()
        conn.close()


def abort_new_tenant(tenant_id, shop_code=None):
    """Compensating cleanup for a tenant created in this request. Never deletes a mismatched shop."""
    if not tenant_id:
        return
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id, shop_code FROM tenants WHERE id=%s", (tenant_id,))
        row = cur.fetchone()
        if not row:
            return
        expected = (shop_code or "").strip().upper()
        if expected and (row.get("shop_code") or "").upper() != expected:
            logger.error(
                "Refusing tenant cleanup: id %s code %s does not match %s",
                tenant_id,
                row.get("shop_code"),
                expected,
            )
            return
        if _tenant_has_operational_data(cur, tenant_id):
            logger.error("Refusing tenant cleanup: id %s has operational data", tenant_id)
            return
        _delete_provision_rows(cur, tenant_id)
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Compensating cleanup failed for tenant %s", tenant_id)
        raise
    finally:
        cur.close()
        conn.close()


def _is_duplicate_shop_code(exc):
    message = str(exc).lower()
    return "shop_code" in message or "uq_tenants_shop_code" in message or "slug" in message


def _insert_company_row(cur, tenant_id, name):
    if not _has_table(cur, "company") or not _has_column(cur, "company", "tenant_id"):
        return
    cols = ["tenant_id"]
    vals = [tenant_id]
    if _has_column(cur, "company", "company_name"):
        cols.append("company_name")
        vals.append(name)
    elif _has_column(cur, "company", "name"):
        cols.append("name")
        vals.append(name)
    if _has_column(cur, "company", "product_prefix"):
        cols.append("product_prefix")
        vals.append("PRD")
    placeholders = ", ".join(["%s"] * len(cols))
    cur.execute(
        "INSERT INTO company (%s) VALUES (%s)" % (", ".join(cols), placeholders),
        vals,
    )


def _insert_tenant_row(cur, code, name, status, shop_type):
    slug = code.lower()
    cur.execute(
        """
        INSERT INTO tenants (shop_code, name, slug, status, shop_type)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (code, name, slug, status, shop_type),
    )
    tenant_id = cur.lastrowid
    _seed_product_lookups(cur, tenant_id)
    _insert_company_row(cur, tenant_id, name)
    return {
        "id": tenant_id,
        "shop_code": code,
        "name": name,
        "slug": slug,
        "status": status,
        "shop_type": shop_type,
    }


def create_tenant(name, shop_code=None, status="active", shop_type=None):
    name = (name or "").strip() or "Shop"
    if len(name) > 160:
        raise ValueError("Shop name is too long.")
    custom = None if shop_code is None else normalize_shop_code_input(shop_code)
    shop_type = normalize_shop_type(shop_type or DEFAULT_SHOP_TYPE)
    conn = get_db_connection()
    cur = conn.cursor()
    locked = False
    try:
        _acquire_shop_code_lock(cur)
        locked = True
        attempts = _AUTO_CODE_RETRIES if custom is None else 1
        last_error = None
        for _ in range(attempts):
            code = custom or _next_auto_shop_code(cur)
            try:
                tenant = _insert_tenant_row(cur, code, name, status, shop_type)
                conn.commit()
                return tenant
            except IntegrityError as exc:
                conn.rollback()
                last_error = exc
                if _is_duplicate_shop_code(exc):
                    if custom:
                        raise ValueError("That shop code is already in use.") from exc
                    continue
                raise
        raise ValueError("Could not allocate a unique shop code.") from last_error
    except ValueError:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        if locked:
            _release_shop_code_lock(cur)
        cur.close()
        conn.close()


def provision_shop(payload):
    """Atomically create tenant, lookups, company, first admin and pending subscription."""
    from models import subscription_model, user_model

    name = payload["name"]
    custom = payload.get("shop_code")
    shop_type = payload["shop_type"]
    conn = get_db_connection()
    cur = conn.cursor()
    locked = False
    try:
        cur.execute("SELECT id FROM roles WHERE name='admin' LIMIT 1")
        role = cur.fetchone()
        if not role:
            raise ValueError("Admin role is missing.")
        plans = subscription_model.list_plans()
        default_plan = next((p for p in plans if p.get("code") == "Q12"), plans[0] if plans else None)
        if not default_plan:
            raise ValueError("No subscription plan is available.")
        _acquire_shop_code_lock(cur)
        locked = True
        attempts = _AUTO_CODE_RETRIES if custom is None else 1
        last_error = None
        for _ in range(attempts):
            code = custom or _next_auto_shop_code(cur)
            try:
                tenant = _insert_tenant_row(cur, code, name, "active", shop_type)
                user_model.insert_shop_owner(
                    cur,
                    tenant["id"],
                    payload["owner_username"],
                    payload["owner_password"],
                    role["id"],
                    payload["owner_name"],
                    payload["owner_email"],
                )
                subscription_model.ensure_pending_on_cursor(cur, tenant["id"], default_plan)
                conn.commit()
                tenant["owner_username"] = payload["owner_username"]
                return tenant
            except IntegrityError as exc:
                conn.rollback()
                last_error = exc
                if _is_duplicate_shop_code(exc):
                    if custom:
                        raise ValueError("That shop code is already in use.") from exc
                    continue
                raise ValueError("That username or email is already in use.") from exc
            except Exception:
                conn.rollback()
                raise
        raise ValueError("Could not allocate a unique shop code.") from last_error
    finally:
        if locked:
            _release_shop_code_lock(cur)
        cur.close()
        conn.close()


def set_shop_type(tenant_id, shop_type):
    shop_type = normalize_shop_type(shop_type)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE tenants SET shop_type=%s WHERE id=%s",
            (shop_type, tenant_id),
        )
        if cur.rowcount == 0:
            raise ValueError("Shop not found.")
        conn.commit()
        return shop_type
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
