import os

from werkzeug.security import check_password_hash, generate_password_hash

from db import get_db_connection


def authenticate(email, password):
    email = (email or "").strip().lower()
    if not email or not password:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, email, username, password_hash, full_name, is_active
            FROM platform_users
            WHERE email=%s
            LIMIT 1
            """,
            (email,),
        )
        user = cur.fetchone()
        if not user or not user.get("is_active"):
            return None
        if not check_password_hash(user["password_hash"], password):
            return None
        return user
    finally:
        cur.close()
        conn.close()


_WEAK_BOOTSTRAP_PASSWORDS = {
    "platform123",
    "password",
    "admin123",
    "changeme",
    "secret",
}


def bootstrap_from_env():
    from utils.security import is_production

    email = (os.environ.get("PLATFORM_BOOTSTRAP_EMAIL") or "").strip().lower()
    password = os.environ.get("PLATFORM_BOOTSTRAP_PASSWORD") or ""
    if not email or not password:
        return None
    if is_production() and (
        password.lower() in _WEAK_BOOTSTRAP_PASSWORDS or len(password) < 16
    ):
        raise SystemExit(
            "PLATFORM_BOOTSTRAP_PASSWORD is too weak for VERA_ENV=production."
        )
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM platform_users LIMIT 1")
        if cur.fetchone():
            return None
        username = email.split("@")[0][:80] or "platform"
        cur.execute(
            """
            INSERT INTO platform_users (email, username, password_hash, full_name, is_active)
            VALUES (%s, %s, %s, %s, 1)
            """,
            (email, username, generate_password_hash(password), "Platform admin"),
        )
        conn.commit()
        return cur.lastrowid
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def get_by_id(user_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, email, username, full_name, is_active
            FROM platform_users
            WHERE id=%s
            LIMIT 1
            """,
            (user_id,),
        )
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def change_own_password(user_id, current_password, new_password, confirm_password=None):
    new_password = (new_password or "").strip()
    if confirm_password is not None and new_password != (confirm_password or "").strip():
        raise ValueError("New password and confirmation do not match.")
    if len(new_password) < 8:
        raise ValueError("New password must be at least 8 characters.")
    if new_password.lower() in _WEAK_BOOTSTRAP_PASSWORDS:
        raise ValueError("Choose a stronger password.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, password_hash FROM platform_users WHERE id=%s",
            (user_id,),
        )
        user = cur.fetchone()
        if not user:
            raise ValueError("Account not found.")
        if not check_password_hash(user["password_hash"], current_password or ""):
            raise ValueError("Current password is incorrect.")
        cur.execute(
            "UPDATE platform_users SET password_hash=%s WHERE id=%s",
            (generate_password_hash(new_password), user_id),
        )
        conn.commit()
    except ValueError:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def set_login_email(user_id, email):
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError("Enter a valid email.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id FROM platform_users WHERE email=%s AND id <> %s",
            (email, user_id),
        )
        if cur.fetchone():
            raise ValueError("That email is already in use.")
        username = email.split("@")[0][:80] or "platform"
        cur.execute(
            "UPDATE platform_users SET email=%s, username=%s WHERE id=%s",
            (email, username, user_id),
        )
        if cur.rowcount == 0:
            raise ValueError("Account not found.")
        conn.commit()
        return get_by_id(user_id)
    except ValueError:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

