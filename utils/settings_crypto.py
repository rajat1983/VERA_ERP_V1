import base64
import hashlib
import os

ENC_PREFIX = "enc:v1:"
ENV_KEY = "SETTINGS_ENCRYPTION_KEY"


def _fernet():
    from cryptography.fernet import Fernet

    raw = (os.environ.get(ENV_KEY) or "").strip()
    if len(raw) < 16:
        return None
    try:
        if len(raw) == 44:
            return Fernet(raw.encode("ascii"))
    except (ValueError, TypeError, Exception):
        pass
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encryption_configured():
    return _fernet() is not None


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
    stored = stored or ""
    if not stored:
        return ""
    if not is_encrypted(stored):
        return stored
    fernet = _fernet()
    if fernet is None:
        raise ValueError("Could not read stored credentials.")
    from cryptography.fernet import InvalidToken

    try:
        return fernet.decrypt(stored[len(ENC_PREFIX) :].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise ValueError("Could not read stored credentials.") from exc
