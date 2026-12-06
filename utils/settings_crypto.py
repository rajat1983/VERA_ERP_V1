import base64
import hashlib
import os

ENC_PREFIX = "enc:v1:"
ENV_KEY = "SETTINGS_ENCRYPTION_KEY"
PRODUCTION_FORBIDDEN_KEYS = {
    "replace-with-a-fernet-or-long-random-key",
    "ddev-local-only-settings-encryption-key",
}


def _raw_key():
    return (os.environ.get(ENV_KEY) or "").strip()


def _fernet():
    from cryptography.fernet import Fernet

    raw = _raw_key()
    if not raw:
        return None
    if len(raw) == 44:
        try:
            return Fernet(raw.encode("ascii"))
        except (ValueError, TypeError, Exception):
            return None
    if len(raw) < 16:
        return None
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encryption_configured():
    return encryption_key_usable()


def encryption_key_usable():
    fernet = _fernet()
    if fernet is None:
        return False
    try:
        token = fernet.encrypt(b"vera-enc-probe")
        return fernet.decrypt(token) == b"vera-enc-probe"
    except Exception:
        return False


def production_encryption_key_usable():
    raw = _raw_key()
    if not raw or raw in PRODUCTION_FORBIDDEN_KEYS:
        return False
    return encryption_key_usable()


def is_encrypted(stored):
    return str(stored or "").startswith(ENC_PREFIX)


def encrypt_secret(plaintext):
    text = plaintext or ""
    if not text:
        return ""
    fernet = _fernet()
    if fernet is None:
        raise ValueError("Credential encryption is not configured.")
    token = fernet.encrypt(text.encode("utf-8")).decode("ascii")
    return ENC_PREFIX + token


def decrypt_secret(stored):
    from utils.security import is_production

    stored = stored or ""
    if not stored:
        return ""
    if not is_encrypted(stored):
        if is_production():
            raise ValueError("Could not read stored credentials.")
        return stored
    fernet = _fernet()
    if fernet is None:
        raise ValueError("Could not read stored credentials.")
    from cryptography.fernet import InvalidToken

    try:
        return fernet.decrypt(stored[len(ENC_PREFIX) :].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise ValueError("Could not read stored credentials.") from exc
