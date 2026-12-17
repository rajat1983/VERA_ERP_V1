from db import get_db_connection
from utils.settings_crypto import encrypt_secret


def list_events():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT code, label, description, is_live FROM notification_events ORDER BY is_live DESC, code")
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def list_templates(cur=None, event_code=None, enabled_only=False):
    own = cur is None
    conn = None
    if own:
        conn = get_db_connection()
        cur = conn.cursor()
    try:
        sql = "SELECT * FROM notification_templates WHERE 1=1"
        params = []
        if event_code:
            sql += " AND event_code=%s"
            params.append(event_code)
        if enabled_only:
            sql += " AND is_enabled=1"
        sql += " ORDER BY event_code, id"
        cur.execute(sql, params)
        return cur.fetchall()
    finally:
        if own:
            cur.close()
            conn.close()


def get_template(template_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM notification_templates WHERE id=%s", (template_id,))
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def save_template(template_id, name, subject, body_html, is_enabled):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            UPDATE notification_templates
            SET name=%s, subject=%s, body_html=%s, is_enabled=%s
            WHERE id=%s
            """,
            (name, subject, body_html, 1 if is_enabled else 0, template_id),
        )
        if cur.rowcount == 0:
            cur.execute("SELECT id FROM notification_templates WHERE id=%s", (template_id,))
            if not cur.fetchone():
                raise ValueError("Template not found.")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _log_where(status, search):
    clauses = []
    params = []
    if status:
        clauses.append("l.status=%s")
        params.append(status)
    term = (search or "").strip()
    if term:
        like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append(
            "("
            "l.recipient LIKE %s ESCAPE '\\\\' OR l.subject LIKE %s ESCAPE '\\\\' "
            "OR IFNULL(t.shop_code, '') LIKE %s ESCAPE '\\\\' "
            "OR IFNULL(t.name, '') LIKE %s ESCAPE '\\\\'"
            ")"
        )
        params.extend([like, like, like, like])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


_LOG_FROM = """
    FROM notification_logs l
    JOIN notification_templates n ON n.id = l.template_id
    LEFT JOIN tenants t ON t.id = l.tenant_id
"""


def list_logs(limit=100, offset=0, status=None, search=""):
    where, params = _log_where(status, search)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT l.*, n.name AS template_name, t.shop_code, t.name AS shop_name
            """
            + _LOG_FROM
            + where
            + " ORDER BY l.id DESC LIMIT %s OFFSET %s",
            params + [int(limit), int(offset)],
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def count_logs(status=None, search=""):
    where, params = _log_where(status, search)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS c " + _LOG_FROM + where, params)
        return int(cur.fetchone()["c"])
    finally:
        cur.close()
        conn.close()


def log_summary():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT status, COUNT(*) AS c FROM notification_logs GROUP BY status")
        counts = {"sent": 0, "failed": 0, "pending": 0}
        for row in cur.fetchall():
            status = row["status"]
            if status not in counts:
                counts[status] = 0
            counts[status] = int(row["c"])
        counts["total"] = sum(counts.values())
        return counts
    finally:
        cur.close()
        conn.close()


def get_log(log_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM notification_logs WHERE id=%s", (log_id,))
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def get_log_view(log_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT l.*, n.name AS template_name, t.shop_code, t.name AS shop_name
            """
            + _LOG_FROM
            + " WHERE l.id=%s",
            (log_id,),
        )
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def find_log(event_code, template_id, tenant_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT * FROM notification_logs
            WHERE event_code=%s AND template_id=%s AND tenant_id=%s
            """,
            (event_code, template_id, tenant_id),
        )
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def delete_log(log_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM notification_logs WHERE id=%s AND status <> 'sent'", (log_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def needs_send(template_id, tenant_id, event_code="SHOP_REGISTERED"):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT status, attempts FROM notification_logs
            WHERE event_code=%s AND template_id=%s AND tenant_id=%s
            """,
            (event_code, template_id, tenant_id),
        )
        row = cur.fetchone()
        if not row:
            return True
        if row["status"] == "sent":
            return False
        return int(row["attempts"] or 0) < 3
    finally:
        cur.close()
        conn.close()


def record_result(template, tenant_id, recipient, subject, status, error, sent):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, status, attempts FROM notification_logs
            WHERE event_code=%s AND template_id=%s AND tenant_id=%s
            FOR UPDATE
            """,
            (template["event_code"], template["id"], tenant_id),
        )
        existing = cur.fetchone()
        if existing and existing["status"] == "sent":
            conn.commit()
            return "skipped"
        attempts = int(existing["attempts"] or 0) + 1 if existing else 1
        error = (error or "")[:500]
        subject = (subject or "")[:200]
        recipient = (recipient or "")[:120]
        if existing:
            cur.execute(
                """
                UPDATE notification_logs
                SET recipient=%s, subject=%s, status=%s, error_message=%s, attempts=%s,
                    sent_at=IF(%s, NOW(), sent_at)
                WHERE id=%s
                """,
                (recipient, subject, status, error or None, attempts, 1 if sent else 0, existing["id"]),
            )
        else:
            cur.execute(
                """
                INSERT INTO notification_logs
                    (event_code, template_id, tenant_id, recipient, subject, status, error_message, attempts, sent_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, IF(%s, NOW(), NULL))
                """,
                (
                    template["event_code"],
                    template["id"],
                    tenant_id,
                    recipient,
                    subject,
                    status,
                    error or None,
                    attempts,
                    1 if sent else 0,
                ),
            )
        conn.commit()
        return status
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def get_email_settings():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM email_settings WHERE id=1")
        row = cur.fetchone() or {}
        public = dict(row)
        public.pop("smtp_password", None)
        public["has_password"] = bool(row.get("smtp_password"))
        return public
    finally:
        cur.close()
        conn.close()


def smtp_for_delivery():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM email_settings WHERE id=1")
        row = cur.fetchone()
        if not row or not row.get("is_enabled"):
            return None
        return row
    finally:
        cur.close()
        conn.close()


def save_email_settings(payload):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT smtp_password FROM email_settings WHERE id=1")
        current = cur.fetchone() or {}
        password = current.get("smtp_password") or ""
        if payload.get("smtp_password"):
            password = encrypt_secret(payload["smtp_password"])
        cur.execute(
            """
            INSERT INTO email_settings
                (id, is_enabled, smtp_host, smtp_port, smtp_username, smtp_password, encryption, from_email, from_name)
            VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                is_enabled=VALUES(is_enabled),
                smtp_host=VALUES(smtp_host),
                smtp_port=VALUES(smtp_port),
                smtp_username=VALUES(smtp_username),
                smtp_password=VALUES(smtp_password),
                encryption=VALUES(encryption),
                from_email=VALUES(from_email),
                from_name=VALUES(from_name)
            """,
            (
                1 if payload.get("is_enabled") else 0,
                payload.get("smtp_host") or None,
                int(payload.get("smtp_port") or 587),
                payload.get("smtp_username") or None,
                password or None,
                payload.get("encryption") or "starttls",
                payload.get("from_email") or None,
                payload.get("from_name") or None,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
