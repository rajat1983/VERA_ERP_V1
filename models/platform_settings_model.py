import logging
import re

from pymysql.err import IntegrityError

from db import get_db_connection
from utils.audit import write_audit_on_cursor
from utils.plan_validate import parse_int
from utils.settings_crypto import decrypt_secret, encrypt_secret, encryption_configured, is_encrypted

logger = logging.getLogger(__name__)

KEYS = (
    "default_grace_days",
    "razorpay_key_id",
    "razorpay_key_secret",
    "razorpay_webhook_secret",
    "platform_gstin",
    "support_email",
)

SECRET_KEYS = {"razorpay_key_secret", "razorpay_webhook_secret"}
PUBLIC_KEYS = (
    "default_grace_days",
    "razorpay_key_id",
    "platform_gstin",
    "support_email",
)

SUPPORT_EMAIL_MAX = 120
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")
RAZORPAY_KEY_ID_MAX = 80
RAZORPAY_SECRET_MAX = 256
RAZORPAY_SECRET_MIN = 8


def _load_map(cur=None):
    own = cur is None
    if own:
        conn = get_db_connection()
        cur = conn.cursor()
    try:
        cur.execute("SELECT setting_key, setting_value FROM platform_settings")
        return {r["setting_key"]: r["setting_value"] for r in cur.fetchall()}
    finally:
        if own:
            cur.close()
            conn.close()


def _has_secret(stored):
    return bool((stored or "").strip())


def get_all():
    """Display-safe settings. Secrets are never returned."""
    rows = _load_map()
    public = {key: rows.get(key, "") or "" for key in PUBLIC_KEYS}
    if not public.get("default_grace_days"):
        public["default_grace_days"] = "7"
    public["has_key_secret"] = _has_secret(rows.get("razorpay_key_secret"))
    public["has_webhook_secret"] = _has_secret(rows.get("razorpay_webhook_secret"))
    return public


def get_value(key, default=""):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT setting_value FROM platform_settings WHERE setting_key=%s",
            (key,),
        )
        row = cur.fetchone()
        stored = (row["setting_value"] if row else default) or default
        if key in SECRET_KEYS:
            return decrypt_secret(stored)
        return stored
    finally:
        cur.close()
        conn.close()


def parse_settings_form(form):
    grace = parse_int(form.get("default_grace_days"), "Grace days", 0, 365)
    support = (form.get("support_email") or "").strip()
    if support:
        if len(support) > SUPPORT_EMAIL_MAX or not EMAIL_RE.match(support):
            raise ValueError("Enter a valid support email.")
    gstin = (form.get("platform_gstin") or "").strip().upper()
    if gstin and not GSTIN_RE.match(gstin):
        raise ValueError("Enter a valid 15-character GSTIN.")
    key_id = (form.get("razorpay_key_id") or "").strip()
    if len(key_id) > RAZORPAY_KEY_ID_MAX:
        raise ValueError("Razorpay key id is too long.")
    key_secret = form.get("razorpay_key_secret")
    webhook_secret = form.get("razorpay_webhook_secret")
    parsed_secrets = {}
    for field, label in (
        ("razorpay_key_secret", "Razorpay key secret"),
        ("razorpay_webhook_secret", "Razorpay webhook secret"),
    ):
        raw = form.get(field)
        text = "" if raw is None else str(raw)
        if not text.strip():
            parsed_secrets[field] = None
            continue
        if len(text) < RAZORPAY_SECRET_MIN or len(text) > RAZORPAY_SECRET_MAX:
            raise ValueError("%s must be between %s and %s characters." % (label, RAZORPAY_SECRET_MIN, RAZORPAY_SECRET_MAX))
        parsed_secrets[field] = text
    return {
        "default_grace_days": str(grace),
        "razorpay_key_id": key_id,
        "razorpay_key_secret": parsed_secrets["razorpay_key_secret"],
        "razorpay_webhook_secret": parsed_secrets["razorpay_webhook_secret"],
        "platform_gstin": gstin,
        "support_email": support,
    }


def _store_secret(value):
    if not value:
        return ""
    if not encryption_configured():
        raise ValueError("Credential encryption is not configured.")
    return encrypt_secret(value)


def save(values, record_audit=False):
    conn = get_db_connection()
    cur = conn.cursor()
    changed = []
    try:
        current = _load_map(cur)
        for key in KEYS:
            if key in SECRET_KEYS:
                incoming = values.get(key)
                if incoming is None or not str(incoming).strip():
                    value = current.get(key) or ""
                else:
                    value = _store_secret(str(incoming))
                    changed.append(key)
            else:
                value = str(values.get(key) or "")
                previous = current.get(key) or ""
                if previous != value:
                    changed.append(key)
            cur.execute(
                """
                INSERT INTO platform_settings (setting_key, setting_value)
                VALUES (%s, %s)
                ON DUPLICATE KEY UPDATE setting_value=VALUES(setting_value)
                """,
                (key, value),
            )
        if record_audit:
            write_audit_on_cursor(
                cur,
                "UPDATE",
                "platform",
                "settings",
                None,
                ",".join(changed) if changed else "none",
            )
        conn.commit()
        return changed
    except IntegrityError:
        conn.rollback()
        raise ValueError("Could not save platform settings.") from None
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def migrate_plaintext_secrets_on_cursor(cur):
    """Encrypt existing plaintext Razorpay secrets when an encryption key is present."""
    if not encryption_configured():
        return 0
    changed = 0
    for key in SECRET_KEYS:
        cur.execute(
            "SELECT setting_value FROM platform_settings WHERE setting_key=%s",
            (key,),
        )
        row = cur.fetchone()
        stored = (row or {}).get("setting_value") or ""
        if not stored.strip() or is_encrypted(stored):
            continue
        cur.execute(
            "UPDATE platform_settings SET setting_value=%s WHERE setting_key=%s",
            (_store_secret(stored), key),
        )
        changed += 1
    return changed


def plaintext_secret_keys(cur=None):
    rows = _load_map(cur)
    found = []
    for key in SECRET_KEYS:
        stored = (rows.get(key) or "").strip()
        if stored and not is_encrypted(stored):
            found.append(key)
    return found


def assert_production_secrets_migrated():
    from utils.security import is_production

    if not is_production():
        return
    leftover = plaintext_secret_keys()
    if leftover:
        raise SystemExit(
            "Plaintext Razorpay credentials remain (%s). "
            "Set SETTINGS_ENCRYPTION_KEY, back up the database, migrate existing "
            "credentials, verify encrypted storage, then start production."
            % ",".join(leftover)
        )


def razorpay_configured():
    key_id = (get_value("razorpay_key_id") or "").strip()
    try:
        secret = (get_value("razorpay_key_secret") or "").strip()
    except ValueError:
        logger.exception("Could not read Razorpay key secret")
        return False
    return bool(key_id and secret)
