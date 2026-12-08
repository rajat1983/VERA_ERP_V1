import os
import re

from pymysql.err import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from db import get_db_connection
from utils.audit import write_audit_on_cursor

EMAIL_MAX = 120
PASSWORD_MIN = 12
PASSWORD_MAX = 128
USERNAME_MAX = 80
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")

_WEAK_BOOTSTRAP_PASSWORDS = {
    "platform123",
    "password",
    "admin123",
    "changeme",
    "secret",
}

_WEAK_PASSWORDS = _WEAK_BOOTSTRAP_PASSWORDS | {
    "password123",
    "password1234",
    "password12345",
    "123456789012",
    "123456781234",
    "qwertyuiopas",
    "qwertyuiop",
    "admin123456",
    "letmein12345",
    "welcome12345",
    "changeme1234",
    "veraerp12345",
    "superadmin12",
    "abcdefghijkl",
}


def authenticate(email, password):
    email = (email or "").strip().lower()
    if not email or not password:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, email, username, password_hash, full_name, is_active,
                   IFNULL(session_version, 1) AS session_version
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
        username = email.split("@")[0][:USERNAME_MAX] or "platform"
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
            SELECT id, email, username, full_name, mobile, is_active,
                   IFNULL(session_version, 1) AS session_version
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


def validate_password(new_password, confirm_password=None):
    password = new_password or ""
    if confirm_password is not None and password != (confirm_password or ""):
        raise ValueError("New password and confirmation do not match.")
    if len(password) < PASSWORD_MIN:
        raise ValueError("New password must be at least %s characters." % PASSWORD_MIN)
    if len(password) > PASSWORD_MAX:
        raise ValueError("New password must be %s characters or fewer." % PASSWORD_MAX)
    lowered = password.lower()
    if lowered in _WEAK_PASSWORDS or lowered.strip() in _WEAK_PASSWORDS:
        raise ValueError("Choose a stronger password.")
    if len(set(password)) < 4:
        raise ValueError("Choose a stronger password.")
    return password


def change_own_password(user_id, current_password, new_password, confirm_password=None, record_audit=False):
    password = validate_password(new_password, confirm_password)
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
            """
            UPDATE platform_users
            SET password_hash=%s, session_version=IFNULL(session_version, 1) + 1
            WHERE id=%s
            """,
            (generate_password_hash(password), user_id),
        )
        if record_audit:
            write_audit_on_cursor(cur, "UPDATE", "platform", "user", user_id, "password")
        conn.commit()
    except ValueError:
        conn.rollback()
        raise
    except IntegrityError:
        conn.rollback()
        raise ValueError("Could not update the password.") from None
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _unique_username(cur, email, user_id):
    base = (email.split("@")[0] or "platform")[:USERNAME_MAX]
    candidate = base
    cur.execute(
        "SELECT id FROM platform_users WHERE username=%s AND id <> %s",
        (candidate, user_id),
    )
    if not cur.fetchone():
        return candidate
    suffix = "-%s" % user_id
    candidate = (base[: USERNAME_MAX - len(suffix)] + suffix)[:USERNAME_MAX]
    cur.execute(
        "SELECT id FROM platform_users WHERE username=%s AND id <> %s",
        (candidate, user_id),
    )
    if cur.fetchone():
        raise ValueError("That sign-in name is already in use.")
    return candidate


def update_profile(user_id, full_name, username, email, mobile, record_audit=False):
    full_name = (full_name or "").strip()
    username = (username or "").strip()
    email = (email or "").strip().lower()
    mobile = re.sub(r"[\s\-()]+", "", (mobile or "").strip())
    if not full_name or len(full_name) > 120:
        raise ValueError("Enter the Super Admin name.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,80}", username):
        raise ValueError("Username must be 3 to 80 letters, numbers, dots, or dashes.")
    if not email or len(email) > EMAIL_MAX or not EMAIL_RE.match(email):
        raise ValueError("Enter a valid email.")
    if mobile and not re.fullmatch(r"\+?\d{8,15}", mobile):
        raise ValueError("Enter a valid mobile number.")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id FROM platform_users WHERE email=%s AND id <> %s",
            (email, user_id),
        )
        if cur.fetchone():
            raise ValueError("That email is already in use.")
        cur.execute(
            "SELECT id FROM platform_users WHERE username=%s AND id <> %s",
            (username, user_id),
        )
        if cur.fetchone():
            raise ValueError("That username is already in use.")
        cur.execute(
            """
            UPDATE platform_users
            SET full_name=%s, username=%s, email=%s, mobile=%s
            WHERE id=%s
            """,
            (full_name, username, email, mobile or None, user_id),
        )
        if cur.rowcount == 0:
            cur.execute("SELECT id FROM platform_users WHERE id=%s", (user_id,))
            if not cur.fetchone():
                raise ValueError("Account not found.")
        if record_audit:
            write_audit_on_cursor(cur, "UPDATE", "platform", "user", user_id, "profile")
        conn.commit()
        return get_by_id(user_id)
    except ValueError:
        conn.rollback()
        raise
    except IntegrityError:
        conn.rollback()
        raise ValueError("That email or username is already in use.") from None
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def set_login_email(user_id, email, record_audit=False):
    email = (email or "").strip().lower()
    if not email or len(email) > EMAIL_MAX or not EMAIL_RE.match(email):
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
        username = _unique_username(cur, email, user_id)
        cur.execute(
            "UPDATE platform_users SET email=%s, username=%s WHERE id=%s",
            (email, username, user_id),
        )
        if cur.rowcount == 0:
            raise ValueError("Account not found.")
        if record_audit:
            write_audit_on_cursor(cur, "UPDATE", "platform", "user", user_id, "email")
        conn.commit()
        return get_by_id(user_id)
    except ValueError:
        conn.rollback()
        raise
    except IntegrityError:
        conn.rollback()
        raise ValueError("That email is already in use.") from None
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
