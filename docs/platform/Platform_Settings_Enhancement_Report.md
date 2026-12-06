# Platform Settings Enhancement Report

**Branch:** `VERA_ERP_V4`  
**Date:** 6 Dec 2026  
**Scope:** `/platform/settings` — grace days, support email, GSTIN, Razorpay credentials, Super Admin email and password.

## Findings

1. Grace days, GSTIN, support email and Razorpay field lengths were only constrained in HTML (or not at all). POST could store negatives, fractions and malformed values.
2. `razorpay_key_secret` and `razorpay_webhook_secret` were stored as plaintext in `platform_settings`. `get_all()` returned those values to the template (placeholders used them as truthy flags, which still loaded secrets into the view context).
3. Super Admin password minimum was 8 characters with a short weak-password list. Password change did not revoke other platform sessions.
4. Email updates used a weak `@` check. Username was the email local-part; a unique-index clash could surface as an unhandled database error.
5. Unknown `intent` values fell through to the settings save path.
6. Settings save had no validation, no audit of changed keys, and no rollback on unexpected errors.

## Fixes

- Server-side validation: grace days integer 0–365; support email format and max 120 characters; optional GSTIN must match the 15-character Indian pattern; Razorpay key id max 80; secrets 8–256 characters when provided. Blank secret fields keep the stored credential.
- Razorpay secrets are encrypted at rest with Fernet (`cryptography`) using `SETTINGS_ENCRYPTION_KEY` (not `SECRET_KEY`, not stored in the database). Stored values use prefix `enc:v1:`. Existing plaintext secrets are migrated when the key is present. `get_value()` decrypts only for Razorpay integration. `get_all()` returns public fields plus `has_key_secret` / `has_webhook_secret`.
- Super Admin password: 12–128 characters, expanded weak list, current password required. `platform_users.session_version` increments on password change; other (and current) platform sessions no longer match and must sign in again.
- Email updates validate format and length. Duplicate emails and generated-username clashes return `ValueError` (including `IntegrityError` handling), not a 500.
- POST intents allowed: `settings`, `account`, `password`. Others are rejected. CSRF is unchanged (platform POST still runs `validate_csrf`). Unexpected exceptions are logged without form payloads; transactions roll back.
- Audit rows record actor, action, module and changed setting **names** (or `password` / `email`). Credential values are never written to audit, HTML, flash messages or logs.

## Migration

Applied by `ensure_schema()`:

| Object | Change |
| --- | --- |
| `platform_settings.setting_value` | `VARCHAR(768)` so Fernet tokens fit |
| `platform_users.session_version` | `INT NOT NULL DEFAULT 1` |
| Razorpay secrets | Encrypted in place when `SETTINGS_ENCRYPTION_KEY` is set |

Set `SETTINGS_ENCRYPTION_KEY` in the environment (Fernet key or any secret ≥ 16 characters). Do not reuse `SECRET_KEY`. Historical invoices, payments, subscriptions and shop auth are unchanged.

## Files changed

| File | Change |
| --- | --- |
| `utils/settings_crypto.py` | Fernet encrypt/decrypt |
| `models/platform_settings_model.py` | Validation, public `get_all()`, encrypt on save, plaintext migrate |
| `models/platform_user_model.py` | Password policy, session version, email/username conflicts |
| `controllers/platform_controller.py` | Intent allow-list, audit, rollback, re-login after password change |
| `utils/tenant.py` | Store `platform_session_version` on login |
| `app.py` | Compare session version in `_platform_session_ok` |
| `utils/schema.py` | Column widen, `session_version`, migrate secrets |
| `templates/platform/settings.html` | Configured/not-set indicators; no secret values |
| `requirements.txt` | `cryptography` |
| `.env.example` | `SETTINGS_ENCRYPTION_KEY` |
| `tests/test_platform_settings.py` | Focused regression tests |
| `docs/platform/Platform_Settings_Enhancement_Report.md` | This file |

## Test commands and results (executed)

DDEV MariaDB `127.0.0.1:61064` database `db`.

```bash
DB_HOST=127.0.0.1 DB_PORT=61064 DB_NAME=db DB_USER=db DB_PASSWORD=db \
SECRET_KEY=ddev-local-only-not-for-production \
./venv/bin/python -m pytest tests/test_platform_settings.py tests/test_razorpay.py \
  tests/test_platform_overview.py tests/test_tenant_isolation.py::test_platform_vs_shop_routes \
  tests/test_phase1_security.py::test_platform_not_gated_by_shop_subscription \
  -q --tb=short
```

**Result:** `26 passed in 12.02s`

## Remaining risks

- Installs without `SETTINGS_ENCRYPTION_KEY` can still **read** leftover plaintext secrets and cannot save new secrets until the key is set.
- Fernet tokens are not rotatable without a re-encrypt job; changing the env key makes existing `enc:v1:` values unreadable until restored.
- Support email and GSTIN are stored in plaintext (not secrets).
- Bootstrap Super Admin password policy for production is still 16+ characters via `PLATFORM_BOOTSTRAP_PASSWORD`; the settings form uses 12+.
