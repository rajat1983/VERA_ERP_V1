from models import subscription_model, tenant_model
from utils.schema import apply_tenant_id_mapping, ensure_schema
from utils.schema_versions import TENANT_ID_MAPPING, apply_pending, is_applied
from utils.test_db import assert_test_database
from db import get_db_connection


def test_new_tenant_is_not_auto_activated():
    assert_test_database()
    ensure_schema()
    shop_code = "MATSEC1"
    tenant = None
    try:
        existing = tenant_model.get_by_shop_code(shop_code)
        if existing:
            tenant_model.delete_tenant(existing["id"])
        tenant = tenant_model.create_tenant("Maturity Shop", shop_code=shop_code)
        access = subscription_model.access(tenant["id"])
        assert access["allowed"] is False
        assert access["status"] in ("pending", "none") or access["allowed"] is False
    finally:
        if tenant:
            tenant_model.delete_tenant(tenant["id"])


def test_tenant_id_default_matches_legacy_shop():
    assert_test_database()
    ensure_schema()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM tenants WHERE shop_code=%s LIMIT 1", ("SHOP0001",))
        legacy = cur.fetchone()
        assert legacy
        cur.execute(
            """
            SELECT COLUMN_DEFAULT
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME='products'
              AND COLUMN_NAME='tenant_id'
            """
        )
        default = cur.fetchone()
        assert default
        assert str(default["COLUMN_DEFAULT"]) == str(legacy["id"])
        apply_tenant_id_mapping(cur, legacy["id"])
        conn.commit()
    finally:
        cur.close()
        conn.close()


def test_versioned_migration_is_idempotent():
    assert_test_database()
    ensure_schema()
    first = apply_pending()
    second = apply_pending()
    assert second == []
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        assert is_applied(cur, TENANT_ID_MAPPING)
    finally:
        cur.close()
        conn.close()
    assert isinstance(first, list)


def test_refuse_cleanup_in_production(monkeypatch):
    monkeypatch.setenv("VERA_ENV", "production")
    import pytest

    from utils.test_db import assert_test_database as guard

    with pytest.raises(RuntimeError, match="production"):
        guard()
