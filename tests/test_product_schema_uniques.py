from db import get_db_connection
from utils.schema import _duplicate_groups, _ensure_unique_if_clean, _index_exists
from utils.test_db import assert_test_database

TABLE = "z_test_barcode_uq"
INDEX = "uq_z_test_barcode"


def _conn():
    return get_db_connection()


def _prepare():
    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("DROP TABLE IF EXISTS `%s`" % TABLE)
        cur.execute(
            """
            CREATE TABLE `%s` (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                barcode VARCHAR(80) DEFAULT NULL
            )
            """
            % TABLE
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _drop():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("DROP TABLE IF EXISTS `%s`" % TABLE)
        conn.commit()
    finally:
        cur.close()
        conn.close()


def test_null_barcodes_do_not_block_unique_index():
    _prepare()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO `%s` (tenant_id, barcode) VALUES (1, NULL), (1, NULL), (2, NULL)"
            % TABLE
        )
        conn.commit()
        assert _duplicate_groups(cur, TABLE, ("tenant_id", "barcode")) == 0
        assert _ensure_unique_if_clean(cur, TABLE, INDEX, ("tenant_id", "barcode")) is True
        assert _index_exists(cur, TABLE, INDEX)
    finally:
        cur.close()
        conn.close()
        _drop()


def test_duplicate_nonempty_barcodes_block_unique_index():
    _prepare()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO `%s` (tenant_id, barcode) VALUES (1, 'ABC'), (1, 'ABC'), (1, NULL)"
            % TABLE
        )
        conn.commit()
        assert _duplicate_groups(cur, TABLE, ("tenant_id", "barcode")) == 1
        seen = []

        def on_duplicates(table, index_name, columns, groups):
            seen.append((table, index_name, columns, groups))

        assert _ensure_unique_if_clean(
            cur, TABLE, INDEX, ("tenant_id", "barcode"), on_duplicates=on_duplicates
        ) is False
        assert not _index_exists(cur, TABLE, INDEX)
        assert seen
        assert seen[0][1] == INDEX
        assert seen[0][3][0]["n"] == 2
    finally:
        cur.close()
        conn.close()
        _drop()


def test_same_barcode_different_tenants_allows_unique_index():
    _prepare()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO `%s` (tenant_id, barcode) VALUES (1, 'XYZ'), (2, 'XYZ'), (1, NULL), (2, NULL)"
            % TABLE
        )
        conn.commit()
        assert _duplicate_groups(cur, TABLE, ("tenant_id", "barcode")) == 0
        assert _ensure_unique_if_clean(cur, TABLE, INDEX, ("tenant_id", "barcode")) is True
        assert _index_exists(cur, TABLE, INDEX)
    finally:
        cur.close()
        conn.close()
        _drop()
