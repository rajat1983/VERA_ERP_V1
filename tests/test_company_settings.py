import threading
import time

import pymysql
import pytest
from flask import g, session

from app import app
from db import get_db_connection
from models import company_model, tenant_model, user_model
from utils import schema
from utils.company_validate import CompanyValidationError, validate_company_settings
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

CODES = ("CMPA", "CMPB")
GSTIN_OK = "27AAPFU0939F1ZV"


def _conn():
    return get_db_connection()


def _cleanup():
    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM tenants WHERE shop_code IN (%s, %s)", CODES)
        ids = [row["id"] for row in cur.fetchall()]
        if ids:
            fmt = ",".join(["%s"] * len(ids))
            for table in ("audit_log", "company", "users"):
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
                    """,
                    (table,),
                )
                if cur.fetchone()["c"]:
                    cur.execute("DELETE FROM `%s` WHERE tenant_id IN (%s)" % (table, fmt), ids)
            cur.execute("DELETE FROM tenants WHERE id IN (%s)" % fmt, ids)
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def shops():
    ensure_schema()
    _cleanup()
    tenant_a = tenant_model.create_tenant("Company A", shop_code=CODES[0])
    tenant_b = tenant_model.create_tenant("Company B", shop_code=CODES[1])
    yield tenant_a, tenant_b
    _cleanup()


def _ctx(tenant_id, role="admin", user_id=1):
    ctx = app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = role
    session["user_id"] = user_id
    g.tenant_id = tenant_id
    return ctx


def _payload(**extra):
    data = {
        "company_name": "Alpha Shop",
        "address1": "12 Market Road",
        "address2": "Near Temple",
        "city": "Bhubaneswar",
        "state": "Odisha",
        "pincode": "751003",
        "gstin": GSTIN_OK,
        "phone": "8847861425",
        "email": "alpha@example.com",
        "product_prefix": "ALP",
    }
    data.update(extra)
    return data


def _company_count(tenant_id):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS c FROM company WHERE tenant_id=%s", (tenant_id,))
        return int(cur.fetchone()["c"])
    finally:
        cur.close()
        conn.close()


def _audits(tenant_id):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT action, detail FROM audit_log
            WHERE tenant_id=%s AND module='settings' AND entity='company'
            ORDER BY id
            """,
            (tenant_id,),
        )
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _index_exists():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT COUNT(*) AS c FROM information_schema.STATISTICS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='company' AND INDEX_NAME='uq_company_tenant'
            """
        )
        return cur.fetchone()["c"] > 0
    finally:
        cur.close()
        conn.close()


def _allow_billing(monkeypatch):
    monkeypatch.setattr(
        "models.subscription_model.access",
        lambda _tid: {"allowed": True, "status": "active", "tenant_status": "active"},
    )


def _user(tenant_id, username, role_name):
    roles = {row["name"]: row["id"] for row in user_model.list_roles()}
    return user_model.create_user(
        username,
        "Shoppass1",
        roles[role_name],
        full_name=username,
        email="%s@example.com" % username,
        tenant_id=tenant_id,
    )


def _client(tenant_id, user_id, role):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["username"] = "cmp-user"
        sess["role"] = role
        sess["tenant_id"] = tenant_id
        sess["shop_code"] = "CMPA"
        sess["shop_type"] = "general"
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    return client


def test_create_then_update_is_one_row_and_audited(shops):
    tenant_a, _tenant_b = shops
    assert _index_exists()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM company WHERE tenant_id=%s", (tenant_a["id"],))
        conn.commit()
    finally:
        cur.close()
        conn.close()
    ctx = _ctx(tenant_a["id"])
    try:
        company_model.save_company(_payload())
        created = company_model.get_company()
        assert created["company_name"] == "Alpha Shop"
        assert created["gstin"] == GSTIN_OK
        assert created["product_prefix"] == "ALP"
        assert int(created["tenant_id"]) == int(tenant_a["id"])
        assert _company_count(tenant_a["id"]) == 1
        company_model.save_company(_payload(company_name="Alpha Updated", product_prefix="UPD"))
        updated = company_model.get_company()
        assert updated["company_name"] == "Alpha Updated"
        assert updated["product_prefix"] == "UPD"
        assert updated["id"] == created["id"]
        assert _company_count(tenant_a["id"]) == 1
        from models.product_model import generate_product_code

        assert generate_product_code().startswith("UPD")
    finally:
        ctx.pop()
    audits = _audits(tenant_a["id"])
    assert [row["action"] for row in audits] == ["CREATE", "UPDATE"]
    assert "alpha@example.com" not in audits[-1]["detail"]
    assert "8847861425" not in audits[-1]["detail"]
    assert GSTIN_OK not in audits[-1]["detail"]
    assert "changed=" in audits[-1]["detail"]


def test_tenant_cannot_read_or_update_another_shop(shops):
    tenant_a, tenant_b = shops
    ctx_a = _ctx(tenant_a["id"])
    try:
        company_model.save_company(_payload(company_name="Alpha Only", tenant_id=tenant_b["id"]))
        assert company_model.get_company()["company_name"] == "Alpha Only"
    finally:
        ctx_a.pop()
    ctx_b = _ctx(tenant_b["id"])
    try:
        other = company_model.get_company()
        assert other["company_name"] == "Company B"
        assert int(other["tenant_id"]) == int(tenant_b["id"])
    finally:
        ctx_b.pop()


def test_invalid_fields_are_rejected_without_saving(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        before = company_model.get_company()["company_name"]
        cases = [
            {"gstin": "GSTIN123"},
            {"email": "not-an-email"},
            {"email": "a" * 90 + "@example.com"},
            {"phone": "12345"},
            {"phone": "98abcdef01"},
            {"pincode": "75100"},
            {"pincode": "75100A"},
            {"product_prefix": "PRD/1"},
            {"product_prefix": "P" * 21},
            {"company_name": "   "},
            {"address1": "A" * 256},
        ]
        for extra in cases:
            with pytest.raises(CompanyValidationError):
                company_model.save_company(_payload(**extra))
        assert company_model.get_company()["company_name"] == before
        assert list(_audits(tenant_a["id"])) == []
    finally:
        ctx.pop()


def test_validation_messages_name_each_field():
    with pytest.raises(CompanyValidationError) as caught:
        validate_company_settings(
            _payload(
                company_name="",
                gstin="BAD",
                email="nope",
                phone="12",
                pincode="123",
                product_prefix="bad prefix",
            )
        )
    errors = caught.value.errors
    assert "required" in errors["company_name"].lower()
    assert "GSTIN" in errors["gstin"]
    assert "email" in errors["email"].lower()
    assert "Phone" in errors["phone"]
    assert "Pincode" in errors["pincode"]
    assert "prefix" in errors["product_prefix"].lower()


def test_audit_failure_rolls_back_company_update(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        company_model.save_company(_payload(company_name="Before Audit"))
        def boom(*_args, **_kwargs):
            raise RuntimeError("audit down")

        monkeypatch.setattr(company_model, "write_audit_on_cursor", boom)
        with pytest.raises(RuntimeError, match="audit down"):
            company_model.save_company(_payload(company_name="Should Not Stick"))
        assert company_model.get_company()["company_name"] == "Before Audit"
    finally:
        ctx.pop()


def test_database_failure_rolls_back_company_update(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        company_model.save_company(_payload(company_name="Before Database"))
        real = company_model.get_db_connection

        def wrapped():
            conn = real()
            def bad_commit():
                raise pymysql.err.OperationalError(2013, "Lost connection at secret-db-host")

            conn.commit = bad_commit
            return conn

        monkeypatch.setattr(company_model, "get_db_connection", wrapped)
        with pytest.raises(pymysql.err.OperationalError):
            company_model.save_company(_payload(company_name="Should Roll Back"))
        assert company_model.get_company()["company_name"] == "Before Database"
    finally:
        ctx.pop()


def test_concurrent_first_save_keeps_one_company_row(shops):
    tenant_a, _tenant_b = shops
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM company WHERE tenant_id=%s", (tenant_a["id"],))
        conn.commit()
    finally:
        cur.close()
        conn.close()
    errors = []
    barrier = threading.Barrier(2)

    def _save(name):
        local = _ctx(tenant_a["id"])
        try:
            barrier.wait(5)
            company_model.save_company(_payload(company_name=name))
        except Exception as exc:
            errors.append(exc)
        finally:
            local.pop()

    first = threading.Thread(target=_save, args=("Race One",))
    second = threading.Thread(target=_save, args=("Race Two",))
    first.start()
    second.start()
    first.join(8)
    second.join(8)
    assert errors == []
    assert _company_count(tenant_a["id"]) == 1
    ctx = _ctx(tenant_a["id"])
    try:
        assert company_model.get_company()["company_name"] in ("Race One", "Race Two")
    finally:
        ctx.pop()


def test_duplicate_company_rows_block_the_unique_index(shops):
    tenant_a, _tenant_b = shops
    conn = _conn()
    cur = conn.cursor()
    extra_id = None
    try:
        cur.execute("ALTER TABLE company DROP INDEX uq_company_tenant")
        cur.execute(
            "INSERT INTO company (tenant_id, company_name, product_prefix) VALUES (%s, %s, %s)",
            (tenant_a["id"], "Duplicate", "DUP"),
        )
        extra_id = cur.lastrowid
        conn.commit()
        schema._ensure_company(cur)
        conn.commit()
        assert not _index_exists()
        assert _company_count(tenant_a["id"]) == 2
        cur.execute("DELETE FROM company WHERE id=%s AND tenant_id=%s", (extra_id, tenant_a["id"]))
        extra_id = None
        conn.commit()
        schema._ensure_company(cur)
        conn.commit()
        assert _index_exists()
        assert _company_count(tenant_a["id"]) == 1
    finally:
        if extra_id:
            cur.execute("DELETE FROM company WHERE id=%s", (extra_id,))
            conn.commit()
        schema._ensure_company(cur)
        conn.commit()
        cur.close()
        conn.close()


def test_settings_page_access_validation_csrf_and_hidden_errors(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    _allow_billing(monkeypatch)
    admin_id = _user(tenant_a["id"], "cmp_admin", "admin")
    manager_id = _user(tenant_a["id"], "cmp_manager", "manager")
    staff_id = _user(tenant_a["id"], "cmp_staff", "staff")
    admin = _client(tenant_a["id"], admin_id, "admin")
    page = admin.get("/settings")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Shop Details" in html
    assert "Shop Name" in html
    assert 'maxlength="150"' in html
    assert "Optional" in html
    assert manager_id and staff_id
    assert _client(tenant_a["id"], manager_id, "manager").get("/settings").status_code == 403
    assert _client(tenant_a["id"], staff_id, "staff").get("/settings").status_code == 403
    denied = _client(tenant_a["id"], staff_id, "staff").post(
        "/settings",
        data={"csrf_token": "tok", "company_name": "Staff Shop"},
    )
    assert denied.status_code == 403
    missing_csrf = admin.post("/settings", data=_payload())
    assert missing_csrf.status_code == 400
    invalid = admin.post(
        "/settings",
        data={"csrf_token": "tok", **_payload(gstin="GSTIN123", company_name="Kept Name")},
    )
    invalid_html = invalid.get_data(as_text=True)
    assert invalid.status_code == 200
    assert "Enter a valid 15-character GSTIN." in invalid_html
    assert "Kept Name" in invalid_html
    assert "GSTIN123" in invalid_html
    ctx = _ctx(tenant_a["id"], user_id=admin_id)
    try:
        assert company_model.get_company()["company_name"] == "Company A"
    finally:
        ctx.pop()

    def explode(_data):
        raise RuntimeError("SQL syntax near secret_column")

    monkeypatch.setattr(company_model, "save_company", explode)
    failed = admin.post("/settings", data={"csrf_token": "tok", **_payload()})
    body = failed.get_data(as_text=True)
    assert failed.status_code == 200
    assert "Could not save shop details." in body
    assert "secret_column" not in body
    assert "SQL syntax" not in body
