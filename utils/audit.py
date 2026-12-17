import time
from flask import has_request_context, request, session

from db import get_db_connection


_FAILS = {}
LOCK_AFTER = 5
LOCK_SECONDS = 15 * 60


def _fail_key():
    ip = (request.remote_addr or "unknown").strip()
    shop = (request.form.get("shop_code") or "").strip().upper()
    user = (request.form.get("username") or "").strip().lower()
    return f"{ip}:{shop}:{user}"


def is_locked():
    rec = _FAILS.get(_fail_key())
    if not rec:
        return False
    if rec["count"] < LOCK_AFTER:
        return False
    if time.time() < rec["until"]:
        return True
    _FAILS.pop(_fail_key(), None)
    return False


def record_failure():
    key = _fail_key()
    rec = _FAILS.get(key) or {"count": 0, "until": 0}
    rec["count"] += 1
    if rec["count"] >= LOCK_AFTER:
        rec["until"] = time.time() + LOCK_SECONDS
    _FAILS[key] = rec


def clear_failures():
    _FAILS.pop(_fail_key(), None)


_SIGNUPS = {}
SIGNUP_LIMIT = 3
SIGNUP_WINDOW = 15 * 60


def signup_blocked():
    ip = (request.remote_addr or "unknown").strip()
    now = time.time()
    recent = [stamp for stamp in _SIGNUPS.get(ip, []) if now - stamp < SIGNUP_WINDOW]
    _SIGNUPS[ip] = recent
    return len(recent) >= SIGNUP_LIMIT


_RESETS = {}
RESET_LIMIT = 5
RESET_WINDOW = 15 * 60


def reset_request_blocked():
    ip = (request.remote_addr or "unknown").strip()
    now = time.time()
    recent = [stamp for stamp in _RESETS.get(ip, []) if now - stamp < RESET_WINDOW]
    _RESETS[ip] = recent
    return len(recent) >= RESET_LIMIT


def record_reset_request():
    ip = (request.remote_addr or "unknown").strip()
    now = time.time()
    recent = [stamp for stamp in _RESETS.get(ip, []) if now - stamp < RESET_WINDOW]
    recent.append(now)
    _RESETS[ip] = recent


def record_signup():
    ip = (request.remote_addr or "unknown").strip()
    now = time.time()
    recent = [stamp for stamp in _SIGNUPS.get(ip, []) if now - stamp < SIGNUP_WINDOW]
    recent.append(now)
    _SIGNUPS[ip] = recent


def _audit_values(action, module, entity, entity_id, detail):
    tenant_id = None
    actor_type = "shop"
    user_id = None
    username = None
    ip = ""
    if has_request_context():
        tenant_id = session.get("tenant_id")
        actor_type = "platform" if session.get("platform_user_id") and not session.get("user_id") else "shop"
        user_id = session.get("user_id") or session.get("platform_user_id")
        username = session.get("username") or session.get("platform_email")
        ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "")[:45]
    return (
        tenant_id,
        user_id,
        username,
        actor_type,
        action,
        module,
        entity,
        entity_id,
        (detail or "")[:500],
        ip,
    )


def write_audit_on_cursor(cur, action, module, entity=None, entity_id=None, detail=None):
    cur.execute(
        """
        INSERT INTO audit_log
            (tenant_id, user_id, username, actor_type, action, module, entity, entity_id, detail, ip)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        _audit_values(action, module, entity, entity_id, detail),
    )


def write_audit(action, module, entity=None, entity_id=None, detail=None, critical=False):
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        write_audit_on_cursor(cur, action, module, entity, entity_id, detail)
        conn.commit()
        cur.close()
        conn.close()
    except Exception:
        if critical:
            raise
