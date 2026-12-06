from decimal import Decimal, InvalidOperation

from pymysql.err import IntegrityError

from db import get_db_connection
from utils.audit import write_audit_on_cursor
from utils.product_validate import MONEY_MAX, ZERO
from utils.tenant import tid


UNITS = ("page", "piece", "set")
NAME_MAX = 160
CATEGORY_MAX = 80
_TWO_PLACES = Decimal("0.01")


def parse_service_price(value):
    text = "" if value is None else str(value).strip().replace(",", "")
    if text == "":
        raise ValueError("Default price is required.")
    lowered = text.lower()
    if lowered in ("nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"):
        raise ValueError("Default price must be a finite number.")
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Default price is not a valid number.") from exc
    if not amount.is_finite():
        raise ValueError("Default price must be a finite number.")
    if amount < ZERO:
        raise ValueError("Default price cannot be negative.")
    if amount > MONEY_MAX:
        raise ValueError("Default price cannot exceed %s." % MONEY_MAX)
    try:
        quantized = amount.quantize(_TWO_PLACES)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("Default price is not a valid number.") from exc
    if quantized != amount:
        raise ValueError("Default price can have at most two decimal places.")
    return quantized


def validate_service_fields(name, category, unit, price, exclude_id=None):
    name = (name or "").strip()
    if not name:
        raise ValueError("Name is required.")
    if len(name) > NAME_MAX:
        raise ValueError("Name is too long.")
    category = (category or "").strip()
    if len(category) > CATEGORY_MAX:
        raise ValueError("Category name is too long.")
    unit = (unit or "").strip()
    if unit not in UNITS:
        raise ValueError("Select a unit.")
    amount = parse_service_price(price)
    if name_exists(name, exclude_id=exclude_id):
        raise ValueError("A service with this name already exists.")
    return {
        "name": name,
        "category": category,
        "unit": unit,
        "price": amount,
    }


def list_services(search="", limit=10, offset=0):
    conn = get_db_connection()
    cur = conn.cursor()
    like = f"%{search or ''}%"
    try:
        cur.execute(
            """
            SELECT id, name, category, unit, price, is_active, created_at
            FROM services
            WHERE tenant_id=%s AND (name LIKE %s OR IFNULL(category, '') LIKE %s OR unit LIKE %s)
            ORDER BY name
            LIMIT %s OFFSET %s
            """,
            (tid(), like, like, like, int(limit), int(offset)),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def count_services(search=""):
    conn = get_db_connection()
    cur = conn.cursor()
    like = f"%{search or ''}%"
    try:
        cur.execute(
            """
            SELECT COUNT(*) AS total
            FROM services
            WHERE tenant_id=%s AND (name LIKE %s OR IFNULL(category, '') LIKE %s OR unit LIKE %s)
            """,
            (tid(), like, like, like),
        )
        return cur.fetchone()["total"]
    finally:
        cur.close()
        conn.close()


def get_service(service_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM services WHERE id=%s AND tenant_id=%s", (service_id, tid()))
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def name_exists(name, exclude_id=None):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if exclude_id:
            cur.execute(
                "SELECT id FROM services WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) AND id<>%s LIMIT 1",
                (tid(), name, exclude_id),
            )
        else:
            cur.execute(
                "SELECT id FROM services WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
                (tid(), name),
            )
        return bool(cur.fetchone())
    finally:
        cur.close()
        conn.close()


def _ensure_category_on_cursor(cur, name):
    name = (name or "").strip()
    if not name:
        return None
    if len(name) > CATEGORY_MAX:
        raise ValueError("Category name is too long.")
    cur.execute(
        "SELECT id FROM service_categories WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
        (tid(), name),
    )
    if cur.fetchone():
        return name
    try:
        cur.execute(
            "INSERT INTO service_categories (tenant_id, name) VALUES (%s, %s)",
            (tid(), name),
        )
    except IntegrityError:
        cur.execute(
            "SELECT id FROM service_categories WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
            (tid(), name),
        )
        if not cur.fetchone():
            raise ValueError("This category already exists.") from None
    return name


def add_service(name, category, unit, price, is_active, record_audit=False):
    fields = validate_service_fields(name, category, unit, price)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        _ensure_category_on_cursor(cur, fields["category"])
        cur.execute(
            """
            INSERT INTO services (tenant_id, name, category, unit, price, is_active)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                tid(),
                fields["name"],
                fields["category"] or None,
                fields["unit"],
                fields["price"],
                1 if is_active else 0,
            ),
        )
        service_id = cur.lastrowid
        if record_audit:
            write_audit_on_cursor(cur, "CREATE", "services", "service", service_id, fields["name"])
        conn.commit()
        return service_id
    except IntegrityError:
        conn.rollback()
        raise ValueError("A service with this name already exists.") from None
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def update_service(service_id, name, category, unit, price, is_active, record_audit=False):
    fields = validate_service_fields(name, category, unit, price, exclude_id=service_id)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM services WHERE id=%s AND tenant_id=%s", (service_id, tid()))
        if not cur.fetchone():
            raise ValueError("Service not found.")
        _ensure_category_on_cursor(cur, fields["category"])
        cur.execute(
            """
            UPDATE services
            SET name=%s, category=%s, unit=%s, price=%s, is_active=%s
            WHERE id=%s AND tenant_id=%s
            """,
            (
                fields["name"],
                fields["category"] or None,
                fields["unit"],
                fields["price"],
                1 if is_active else 0,
                service_id,
                tid(),
            ),
        )
        if record_audit:
            write_audit_on_cursor(cur, "UPDATE", "services", "service", service_id, fields["name"])
        conn.commit()
    except ValueError:
        conn.rollback()
        raise
    except IntegrityError:
        conn.rollback()
        raise ValueError("A service with this name already exists.") from None
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def delete_service(service_id, record_audit=False):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT name FROM services WHERE id=%s AND tenant_id=%s",
            (service_id, tid()),
        )
        row = cur.fetchone()
        cur.execute("DELETE FROM services WHERE id=%s AND tenant_id=%s", (service_id, tid()))
        if record_audit:
            write_audit_on_cursor(
                cur, "DELETE", "services", "service", service_id, (row or {}).get("name")
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def search_categories(q=""):
    conn = get_db_connection()
    cur = conn.cursor()
    q = (q or "").strip()
    try:
        if q:
            cur.execute(
                """
                SELECT id, name FROM service_categories
                WHERE tenant_id=%s AND name LIKE %s
                ORDER BY name
                LIMIT 20
                """,
                (tid(), f"%{q}%"),
            )
        else:
            cur.execute(
                """
                SELECT id, name FROM service_categories
                WHERE tenant_id=%s
                ORDER BY name
                LIMIT 50
                """,
                (tid(),),
            )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def category_exists(name, exclude_id=None):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if exclude_id:
            cur.execute(
                "SELECT id FROM service_categories WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) AND id<>%s LIMIT 1",
                (tid(), name, exclude_id),
            )
        else:
            cur.execute(
                "SELECT id FROM service_categories WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
                (tid(), name),
            )
        return bool(cur.fetchone())
    finally:
        cur.close()
        conn.close()


def add_category(name, record_audit=False):
    name = (name or "").strip()
    if not name:
        raise ValueError("Category name is required.")
    if len(name) > CATEGORY_MAX:
        raise ValueError("Category name is too long.")
    if category_exists(name):
        raise ValueError("This category already exists.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO service_categories (tenant_id, name) VALUES (%s, %s)", (tid(), name))
        category_id = cur.lastrowid
        if record_audit:
            write_audit_on_cursor(cur, "CREATE", "services", "category", category_id, name)
        conn.commit()
        return {"id": category_id, "name": name}
    except IntegrityError:
        conn.rollback()
        raise ValueError("This category already exists.") from None
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def ensure_category(name):
    name = (name or "").strip()
    if not name:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        result = _ensure_category_on_cursor(cur, name)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def active_catalog(search="", category=""):
    conn = get_db_connection()
    cur = conn.cursor()
    where = ["tenant_id=%s", "is_active=1"]
    params = [tid()]
    if category:
        where.append("category=%s")
        params.append(category)
    if search:
        where.append("(name LIKE %s OR IFNULL(category,'') LIKE %s)")
        like = f"%{search}%"
        params.extend([like, like])
    try:
        cur.execute(
            f"""
            SELECT id, name, category, unit, price
            FROM services
            WHERE {" AND ".join(where)}
            ORDER BY name
            LIMIT 200
            """,
            params,
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()
