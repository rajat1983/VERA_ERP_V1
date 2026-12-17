from pymysql.err import IntegrityError

from db import get_db_connection
from utils.schema import _has_column, vendor_contact_uniques_ready
from utils.tenant import tid

SEARCH_LIMIT = 15
LIST_SEARCH_LIMIT = 50


def get_all_vendors(search, limit, offset):

    conn = get_db_connection()
    cur = conn.cursor()

    like = f"%{search or ''}%"

    cur.execute(
        """
        SELECT v.*, IFNULL(open_docs.outstanding, 0) AS outstanding
        FROM vendors v
        LEFT JOIN (
            SELECT vendor_id, SUM(total_amount - IFNULL(paid_amount, 0)) AS outstanding
            FROM purchases
            WHERE tenant_id=%s AND LOWER(status)='confirmed'
              AND IFNULL(paid_amount, 0) < total_amount
            GROUP BY vendor_id
        ) open_docs ON open_docs.vendor_id = v.id
        WHERE v.tenant_id=%s AND (
            v.vendor_code LIKE %s
            OR v.name LIKE %s
            OR v.phone LIKE %s
            OR v.email LIKE %s
            OR v.gst_number LIKE %s
            OR v.city LIKE %s
        )
        ORDER BY v.id DESC
        LIMIT %s OFFSET %s
        """,
        (tid(), tid(), like, like, like, like, like, like, limit, offset),
    )

    vendors = cur.fetchall()

    cur.close()
    conn.close()

    return vendors


def get_vendor_count(search):

    conn = get_db_connection()
    cur = conn.cursor()

    like = f"%{search or ''}%"

    cur.execute("""

        SELECT COUNT(*) AS total

        FROM vendors

        WHERE tenant_id=%s AND (

            vendor_code LIKE %s

            OR name LIKE %s

            OR phone LIKE %s

            OR email LIKE %s

            OR gst_number LIKE %s

            OR city LIKE %s

        )

    """, (

        tid(),
        like,
        like,
        like,
        like,
        like,
        like

    ))

    total = cur.fetchone()["total"]

    cur.close()
    conn.close()

    return total


def vendor_search(q, limit=LIST_SEARCH_LIMIT):

    conn = get_db_connection()
    cur = conn.cursor()

    like = f"%{q or ''}%"
    limit = max(1, min(int(limit or LIST_SEARCH_LIMIT), 50))

    cur.execute("""

        SELECT

            id,
            vendor_code,
            name,
            email,
            phone,
            address,
            city,
            gst_number,
            status

        FROM vendors

        WHERE tenant_id=%s AND (

            vendor_code LIKE %s

            OR name LIKE %s

            OR phone LIKE %s

            OR email LIKE %s

            OR gst_number LIKE %s

            OR city LIKE %s

        )

        ORDER BY id DESC

        LIMIT %s

    """, (

        tid(),
        like,
        like,
        like,
        like,
        like,
        like,
        limit,

    ))

    rows = cur.fetchall()

    cur.close()
    conn.close()

    return rows


def get_vendor(id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM vendors WHERE id=%s AND tenant_id=%s", (id, tid()))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row


def _blank_to_none(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _next_vendor_code(cur, tenant_id):
    cur.execute(
        """
        SELECT vendor_code FROM vendors
        WHERE tenant_id=%s AND vendor_code REGEXP '^VEN[0-9]+$'
        ORDER BY CAST(SUBSTRING(vendor_code, 4) AS UNSIGNED) DESC
        LIMIT 1
        """,
        (tenant_id,),
    )
    row = cur.fetchone()
    next_id = 1
    if row and row.get("vendor_code"):
        digits = "".join(ch for ch in row["vendor_code"][3:] if ch.isdigit())
        if digits:
            next_id = int(digits) + 1
    return "VEN%06d" % next_id


def generate_vendor_code():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        return _next_vendor_code(cur, tid())
    finally:
        cur.close()
        conn.close()


def _duplicate_error(exc):
    msg = str(exc).lower()
    if "uq_vendors_tenant_phone" in msg or ".phone" in msg:
        return "Mobile Number already exists."
    if "uq_vendors_tenant_email" in msg or ".email" in msg:
        return "Email already exists."
    if "uq_vendors_tenant_gst" in msg or "gst_number" in msg:
        return "GST Number already exists."
    if "uq_vendors_tenant_code" in msg or "vendor_code" in msg:
        return "Vendor code already exists."
    return "This vendor already exists."


def _duplicate_on_cursor(cur, tenant_id, email, phone, gst_number, exclude_id=None):
    def exists(column, value, case_insensitive=False):
        if not value:
            return False
        if case_insensitive:
            sql = "SELECT id FROM vendors WHERE tenant_id=%s AND LOWER(`" + column + "`)=LOWER(%s)"
        else:
            sql = "SELECT id FROM vendors WHERE tenant_id=%s AND `" + column + "`=%s"
        params = [tenant_id, value]
        if exclude_id:
            sql += " AND id<>%s"
            params.append(exclude_id)
        sql += " LIMIT 1"
        cur.execute(sql, params)
        return cur.fetchone() is not None

    if exists("phone", phone):
        return "Mobile Number already exists."
    if exists("email", email, case_insensitive=True):
        return "Email already exists."
    if exists("gst_number", gst_number):
        return "GST Number already exists."
    return None


def _acquire_vendor_write_lock(cur, tenant_id):
    if vendor_contact_uniques_ready(cur):
        return False
    lock_name = "vera_vendor_uq_%s" % tenant_id
    cur.execute("SELECT GET_LOCK(%s, 15) AS locked", (lock_name,))
    row = cur.fetchone()
    if not row or not row.get("locked"):
        raise ValueError("Could not save vendor. Please retry.")
    return True


def _release_vendor_write_lock(cur, tenant_id):
    cur.execute("SELECT RELEASE_LOCK(%s) AS released", ("vera_vendor_uq_%s" % tenant_id,))


def add_vendor(
    vendor_code,
    name,
    email,
    phone,
    gst_number,
    address,
    city,
    state,
    pincode,
    status
):

    conn = get_db_connection()
    cur = conn.cursor()
    tenant_id = tid()
    email = _blank_to_none(email)
    gst_number = _blank_to_none(gst_number)
    phone = _blank_to_none(phone)
    last_error = None
    locked = False

    try:
        locked = _acquire_vendor_write_lock(cur, tenant_id)
        dup = _duplicate_on_cursor(cur, tenant_id, email, phone, gst_number)
        if dup:
            raise ValueError(dup)
        for _attempt in range(8):
            code = _blank_to_none(vendor_code) or _next_vendor_code(cur, tenant_id)
            try:
                cur.execute("""

                    INSERT INTO vendors
                    (

                        tenant_id,
                        vendor_code,
                        name,
                        email,
                        phone,
                        gst_number,
                        address,
                        city,
                        state,
                        pincode,
                        status

                    )

                    VALUES
                    (

                        %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s

                    )

                """, (

                    tenant_id,
                    code,
                    name,
                    email,
                    phone,
                    gst_number,
                    _blank_to_none(address),
                    _blank_to_none(city),
                    _blank_to_none(state),
                    _blank_to_none(pincode),
                    status,

                ))
                vendor_id = cur.lastrowid
                if _has_column(cur, "vendors", "created_at"):
                    cur.execute(
                        """
                        UPDATE vendors
                        SET created_at=NOW()
                        WHERE id=%s AND tenant_id=%s AND created_at IS NULL
                        """,
                        (vendor_id, tenant_id),
                    )
                conn.commit()
                return vendor_id
            except IntegrityError as exc:
                conn.rollback()
                last_error = exc
                dup = _duplicate_error(exc)
                if "Vendor code already exists" in dup:
                    vendor_code = None
                    continue
                raise ValueError(dup) from exc
        raise ValueError(_duplicate_error(last_error) if last_error else "Could not create vendor.")
    finally:
        if locked:
            try:
                _release_vendor_write_lock(cur, tenant_id)
            except Exception:
                pass
        cur.close()
        conn.close()


def update_vendor(
    id,
    name,
    email,
    phone,
    gst_number,
    address,
    city,
    state,
    pincode,
    status
):

    conn = get_db_connection()
    cur = conn.cursor()
    tenant_id = tid()
    email = _blank_to_none(email)
    phone = _blank_to_none(phone)
    gst_number = _blank_to_none(gst_number)
    locked = False

    try:
        locked = _acquire_vendor_write_lock(cur, tenant_id)
        cur.execute(
            "SELECT id FROM vendors WHERE id=%s AND tenant_id=%s FOR UPDATE",
            (id, tenant_id),
        )
        if not cur.fetchone():
            raise ValueError("Vendor not found.")
        dup = _duplicate_on_cursor(cur, tenant_id, email, phone, gst_number, exclude_id=id)
        if dup:
            raise ValueError(dup)
        set_sql = """
            name = %s,
            email = %s,
            phone = %s,
            gst_number = %s,
            address = %s,
            city = %s,
            state = %s,
            pincode = %s,
            status = %s
        """
        params = [
            name,
            email,
            phone,
            gst_number,
            _blank_to_none(address),
            _blank_to_none(city),
            _blank_to_none(state),
            _blank_to_none(pincode),
            status,
        ]
        if _has_column(cur, "vendors", "updated_at"):
            set_sql += ", updated_at = NOW()"
        cur.execute(
            "UPDATE vendors SET " + set_sql + " WHERE id = %s AND tenant_id = %s",
            tuple(params + [id, tenant_id]),
        )
        conn.commit()
    except IntegrityError as exc:
        conn.rollback()
        raise ValueError(_duplicate_error(exc)) from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        if locked:
            try:
                _release_vendor_write_lock(cur, tenant_id)
            except Exception:
                pass
        cur.close()
        conn.close()


def can_delete_vendor(id):
    row = get_vendor_by_id(id)
    if not row:
        return False, "Vendor not found."
    conn = get_db_connection()
    cur = conn.cursor()
    tenant_id = tid()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM purchases WHERE tenant_id=%s AND vendor_id=%s",
            (tenant_id, id),
        )
        if cur.fetchone()["c"]:
            return False, "Cannot delete: this vendor has purchase orders."
        cur.execute(
            "SELECT COUNT(*) AS c FROM products WHERE tenant_id=%s AND vendor_id=%s",
            (tenant_id, id),
        )
        if cur.fetchone()["c"]:
            return False, "Cannot delete: products are linked to this vendor."
    finally:
        cur.close()
        conn.close()
    return True, ""


def delete_vendor(id):
    conn = get_db_connection()
    cur = conn.cursor()
    tenant_id = tid()
    try:
        cur.execute(
            "SELECT id FROM vendors WHERE id=%s AND tenant_id=%s FOR UPDATE",
            (id, tenant_id),
        )
        if not cur.fetchone():
            raise ValueError("Vendor not found.")
        cur.execute(
            "SELECT COUNT(*) AS c FROM purchases WHERE tenant_id=%s AND vendor_id=%s",
            (tenant_id, id),
        )
        if cur.fetchone()["c"]:
            raise ValueError("Cannot delete: this vendor has purchase orders.")
        cur.execute(
            "SELECT COUNT(*) AS c FROM products WHERE tenant_id=%s AND vendor_id=%s",
            (tenant_id, id),
        )
        if cur.fetchone()["c"]:
            raise ValueError("Cannot delete: products are linked to this vendor.")
        cur.execute("DELETE FROM vendors WHERE id=%s AND tenant_id=%s", (id, tenant_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def search_vendors(q, active_only=True, limit=SEARCH_LIMIT):
    conn = get_db_connection()
    cur = conn.cursor()

    like = f"%{(q or '').strip().lower()}%"
    limit = max(1, min(int(limit or SEARCH_LIMIT), 25))
    sql = """
        SELECT
            id,
            vendor_code,
            name,
            phone,
            email,
            status
        FROM vendors
        WHERE tenant_id=%s AND (
            LOWER(name) LIKE %s
            OR LOWER(IFNULL(vendor_code, '')) LIKE %s
            OR IFNULL(phone, '') LIKE %s
        )
    """
    params = [tid(), like, like, like]
    if active_only:
        sql += " AND LOWER(IFNULL(status, 'active'))='active'"
    sql += " ORDER BY name LIMIT %s"
    params.append(limit)

    cur.execute(sql, params)
    vendors = cur.fetchall()

    cur.close()
    conn.close()

    return vendors


def create_vendor(name, phone="", email="", address=""):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO vendors (tenant_id, name, phone, email, address)
        VALUES (%s, %s, %s, %s, %s)
    """, (tid(), name, phone, email, address))
    conn.commit()
    vendor_id = cur.lastrowid
    cur.close()
    conn.close()
    return vendor_id


def get_vendor_email(vendor_id):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT email FROM vendors WHERE id=%s AND tenant_id=%s", (vendor_id, tid()))
    row = cur.fetchone()

    cur.close()
    conn.close()

    return row["email"] if row and row["email"] else None


def ensure_vendor_by_name(name, phone=None):
    name = (name or "").strip()
    phone = (phone or "").strip() or None
    if not name:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, phone FROM vendors
            WHERE tenant_id=%s AND LOWER(name)=LOWER(%s)
            LIMIT 1
            """,
            (tid(), name),
        )
        row = cur.fetchone()
        if row:
            if phone and not (row.get("phone") or "").strip():
                cur.execute(
                    "UPDATE vendors SET phone=%s WHERE id=%s AND tenant_id=%s",
                    (phone, row["id"], tid()),
                )
                conn.commit()
            return row["id"]
        code = _next_vendor_code(cur, tid())
        cur.execute(
            """
            INSERT INTO vendors
            (tenant_id, vendor_code, name, email, phone, gst_number, address, city, state, pincode, status)
            VALUES (%s, %s, %s, NULL, %s, NULL, NULL, NULL, NULL, NULL, 'active')
            """,
            (tid(), code, name, phone),
        )
        conn.commit()
        return cur.lastrowid
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def get_vendor_by_id(id):

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""

        SELECT *

        FROM vendors

        WHERE id=%s AND tenant_id=%s

    """, (id, tid()))

    vendor = cur.fetchone()

    cur.close()
    conn.close()

    return vendor


def check_duplicate_vendor(
    email,
    phone,
    gst_number,
    exclude_id=None
):

    conn = get_db_connection()
    cur = conn.cursor()
    tenant_id = tid()

    def exists(column, value, case_insensitive=False):
        if not value:
            return False
        if case_insensitive:
            sql = f"SELECT id FROM vendors WHERE tenant_id=%s AND LOWER({column})=LOWER(%s)"
        else:
            sql = f"SELECT id FROM vendors WHERE tenant_id=%s AND {column}=%s"
        params = [tenant_id, value]
        if exclude_id:
            sql += " AND id<>%s"
            params.append(exclude_id)
        sql += " LIMIT 1"
        cur.execute(sql, params)
        return cur.fetchone() is not None

    email_exists = exists("email", email, case_insensitive=True)
    phone_exists = exists("phone", phone)
    gst_exists = exists("gst_number", gst_number) if gst_number else False

    cur.close()
    conn.close()

    return (

        email_exists,
        phone_exists,
        gst_exists

    )
