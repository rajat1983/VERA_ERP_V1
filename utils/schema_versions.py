"""Named schema versions with an apply ledger. Safe to re-run."""

from db import get_db_connection

TENANT_ID_MAPPING = "20261128_01_tenant_id_mapping"


def ensure_versions_table(cur):
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version VARCHAR(80) NOT NULL PRIMARY KEY,
            applied_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
            notes VARCHAR(255) DEFAULT NULL
        )
        """
    )


def is_applied(cur, version):
    cur.execute(
        "SELECT version FROM schema_migrations WHERE version=%s LIMIT 1",
        (version,),
    )
    return cur.fetchone() is not None


def mark_applied(cur, version, notes=""):
    ensure_versions_table(cur)
    cur.execute(
        """
        INSERT IGNORE INTO schema_migrations (version, notes)
        VALUES (%s, %s)
        """,
        (version, (notes or "")[:255]),
    )


def apply_pending():
    """Apply dedicated migrations only. Does not run the full ensure_schema kitchen-sink."""
    from utils.schema import apply_tenant_id_mapping

    conn = get_db_connection()
    cur = conn.cursor()
    applied = []
    try:
        ensure_versions_table(cur)
        cur.execute(
            """
            SELECT COUNT(*) AS c FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='tenants'
            """
        )
        if not cur.fetchone()["c"]:
            raise RuntimeError("tenants table is missing; create base schema before versioned migrations.")
        if not is_applied(cur, TENANT_ID_MAPPING):
            default_id = apply_tenant_id_mapping(cur)
            mark_applied(
                cur,
                TENANT_ID_MAPPING,
                "Legacy rows mapped to tenant %s; DEFAULT 1 removed" % (default_id,),
            )
            applied.append(TENANT_ID_MAPPING)
        conn.commit()
        return applied
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
