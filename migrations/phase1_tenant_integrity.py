"""Apply versioned Phase 1 tenant-integrity migration. Safe to re-run.

    python migrations/phase1_tenant_integrity.py

This does not call ensure_schema(). It only runs named versions in
utils/schema_versions.py (legacy tenant_id mapping and orphan detection).

Rollback of unique indexes: migrations/phase1_tenant_integrity_rollback.sql
Tenant_id columns are not rolled back.
"""
from utils.schema_versions import apply_pending


if __name__ == "__main__":
    applied = apply_pending()
    if applied:
        print("Applied:", ", ".join(applied))
    else:
        print("No pending schema versions.")
