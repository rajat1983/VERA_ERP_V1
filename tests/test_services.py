import sys
import threading
import time
from decimal import Decimal
from types import ModuleType

import pytest
from flask import Flask, g, session
from werkzeug.security import generate_password_hash

if "requests" not in sys.modules:
    dummy = ModuleType("requests")
    dummy.get = dummy.post = lambda *args, **kwargs: None
    sys.modules["requests"] = dummy
if "bs4" not in sys.modules:
    dummy_bs4 = ModuleType("bs4")
    dummy_bs4.BeautifulSoup = object
    sys.modules["bs4"] = dummy_bs4

from db import get_db_connection
from models import pos_model, service_model, tenant_model
from utils.product_validate import MONEY_MAX, parse_page
from utils.schema import ensure_schema, ensure_service_uniques
from utils.tenant import tid
from utils.test_db import assert_test_database


CODES = ("SVCA", "SVCB")
_app = Flask(__name__)
_app.secret_key = "test-services"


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
            for table in (
                "pos_payments",
                "pos_sale_items",
                "pos_sales",
                "pos_sessions",
                "audit_log",
                "services",
                "service_categories",
                "users",
                "company",
            ):
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
                    """,
                    (table,),
                )
                if not cur.fetchone()["c"]:
                    continue
                if table == "audit_log":
                    cur.execute(f"DELETE FROM audit_log WHERE tenant_id IN ({fmt})", ids)
                else:
                    cur.execute(f"DELETE FROM `{table}` WHERE tenant_id IN ({fmt})", ids)
            cur.execute("DELETE FROM tenants WHERE shop_code IN (%s, %s)", CODES)
        conn.commit()
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def shops():
    ensure_schema()
    _cleanup()
    a = tenant_model.create_tenant("Services A", shop_code=CODES[0])
    b = tenant_model.create_tenant("Services B", shop_code=CODES[1])
    yield a, b
    _cleanup()


def _ctx(tenant_id, user_id=None):
    ctx = _app.test_request_context("/")
    ctx.push()
    session["tenant_id"] = tenant_id
    session["role"] = "admin"
    session["user_id"] = user_id or (900 + int(tenant_id))
    g.tenant_id = tenant_id
    return ctx


def _uid(tenant):
    return 900 + int(tenant["id"])


def _index_exists(cur, table, index_name):
    cur.execute(
        """
        SELECT COUNT(*) AS c FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s AND INDEX_NAME=%s
        """,
        (table, index_name),
    )
    return cur.fetchone()["c"] > 0


def test_crud_and_tenant_isolation(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        sid = service_model.add_service("Xerox A4", "Print", "page", "12.50", 1)
        row = service_model.get_service(sid)
        assert row["name"] == "Xerox A4"
        assert Decimal(str(row["price"])) == Decimal("12.50")
        service_model.update_service(sid, "Xerox A4 BW", "Print", "page", "13.00", 1)
        assert service_model.get_service(sid)["name"] == "Xerox A4 BW"
        assert service_model.get_service(sid) is not None
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        assert service_model.get_service(sid) is None
        assert service_model.list_services("Xerox") == () or all(
            r["name"] != "Xerox A4 BW" for r in service_model.list_services("Xerox")
        )
    finally:
        ctx.pop()
    ctx = _ctx(tenant_a["id"])
    try:
        service_model.delete_service(sid)
        assert service_model.get_service(sid) is None
    finally:
        ctx.pop()


def test_same_names_allowed_across_tenants(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        a_id = service_model.add_service("Shared Name", "Docs", "page", "5.00", 1)
        service_model.add_category("Shared Cat")
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        b_id = service_model.add_service("Shared Name", "Docs", "page", "6.00", 1)
        cat = service_model.add_category("Shared Cat")
        assert a_id != b_id
        assert cat["name"] == "Shared Cat"
    finally:
        ctx.pop()


def test_duplicate_names_rejected_within_tenant(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        service_model.add_service("Bind A4", "Bind", "set", "10", 1)
        with pytest.raises(ValueError, match="already exists"):
            service_model.add_service("bind a4", "Bind", "set", "11", 1)
        with pytest.raises(ValueError, match="already exists"):
            service_model.add_category("Bind")
        with pytest.raises(ValueError, match="already exists"):
            service_model.add_category("bind")
    finally:
        ctx.pop()


def test_concurrent_duplicate_service_creation(shops):
    tenant_a, _tenant_b = shops
    name = "Race Svc %s" % str(int(time.time()))[-6:]
    results = []

    def worker():
        ctx = _ctx(tenant_a["id"])
        try:
            results.append(("ok", service_model.add_service(name, "Race", "page", "1.00", 1)))
        except ValueError as exc:
            results.append(("err", str(exc)))
        finally:
            ctx.pop()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    oks = [item for item in results if item[0] == "ok"]
    errs = [item for item in results if item[0] == "err"]
    assert len(oks) == 1
    assert len(errs) == 1
    assert "already exists" in errs[0][1]


@pytest.mark.parametrize(
    "raw,match",
    [
        ("-1", "negative"),
        ("nan", "finite"),
        ("Infinity", "finite"),
        ("1.001", "two decimal"),
        (str(MONEY_MAX + 1), "exceed"),
        ("", "required"),
        ("abc", "valid number"),
    ],
)
def test_invalid_prices_rejected(shops, raw, match):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        with pytest.raises(ValueError, match=match):
            service_model.add_service("Priced", "Print", "page", raw, 1)
    finally:
        ctx.pop()


def test_zero_and_valid_decimal_prices(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        zero = service_model.add_service("Free Scan", "Scan", "page", "0", 1)
        paid = service_model.add_service("Paid Scan", "Scan", "page", "7.25", 1)
        assert Decimal(str(service_model.get_service(zero)["price"])) == Decimal("0.00")
        assert Decimal(str(service_model.get_service(paid)["price"])) == Decimal("7.25")
    finally:
        ctx.pop()


def test_invalid_unit_missing_name_and_max_length(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        with pytest.raises(ValueError, match="Name is required"):
            service_model.add_service("  ", "Print", "page", "1", 1)
        with pytest.raises(ValueError, match="too long"):
            service_model.add_service("N" * 161, "Print", "page", "1", 1)
        with pytest.raises(ValueError, match="Select a unit"):
            service_model.add_service("Bad Unit", "Print", "hour", "1", 1)
        with pytest.raises(ValueError, match="too long"):
            service_model.add_service("Cat Long", "C" * 81, "page", "1", 1)
    finally:
        ctx.pop()


def test_category_quick_add_duplicate_and_length(shops):
    from controllers import service_controller

    tenant_a, _tenant_b = shops
    ctx = _app.test_request_context(
        "/services/categories/quick-add",
        method="POST",
        json={"name": "Lamination"},
    )
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    g.tenant_id = tenant_a["id"]
    try:
        created = service_controller.quick_add_category()
        body = created.get_json()
        assert created.status_code == 200
        assert body["ok"] is True
        dup = service_controller.quick_add_category()
        dup_body, dup_status = dup if isinstance(dup, tuple) else (dup, dup.status_code)
        assert dup_status == 400
        assert "already exists" in dup_body.get_json()["error"]
    finally:
        ctx.pop()
    ctx = _app.test_request_context(
        "/services/categories/quick-add",
        method="POST",
        json={"name": "X" * 81},
    )
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    g.tenant_id = tenant_a["id"]
    try:
        long_resp, status = service_controller.quick_add_category()
        assert status == 400
        assert "too long" in long_resp.get_json()["error"]
    finally:
        ctx.pop()
    ctx = _app.test_request_context(
        "/services/categories/quick-add",
        method="POST",
        json={"name": "   "},
    )
    ctx.push()
    session["tenant_id"] = tenant_a["id"]
    g.tenant_id = tenant_a["id"]
    try:
        blank, status = service_controller.quick_add_category()
        assert status == 400
    finally:
        ctx.pop()


def test_name_available_is_tenant_scoped_and_form_keeps_fields(shops, monkeypatch):
    from app import app

    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        service_model.add_service("Taken Name", "Docs", "page", "4.00", 1)
    finally:
        ctx.pop()
    monkeypatch.setattr(
        "models.subscription_model.access",
        lambda _tid: {
            "allowed": True,
            "status": "active",
            "tenant_status": "active",
            "allow_pos": True,
            "allow_production": True,
            "allow_services": True,
        },
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM roles WHERE name='admin' LIMIT 1")
        rid = cur.fetchone()["id"]
        for tenant, username in ((tenant_a, "svcform_a"), (tenant_b, "svcform_b")):
            cur.execute(
                """
                INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, email)
                VALUES (%s, %s, %s, %s, 1, 'active', %s)
                """,
                (tenant["id"], username, generate_password_hash("secret12"), rid, username + "@vera.local"),
            )
        conn.commit()
        cur.execute("SELECT id FROM users WHERE username='svcform_a'")
        uid_a = cur.fetchone()["id"]
        cur.execute("SELECT id FROM users WHERE username='svcform_b'")
        uid_b = cur.fetchone()["id"]
    finally:
        cur.close()
        conn.close()
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["tenant_id"] = tenant_b["id"]
        sess["user_id"] = uid_b
        sess["role"] = "admin"
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    other = client.get("/services/name-available?name=Taken%20Name")
    assert other.status_code == 200
    assert other.get_json()["available"] is True
    with client.session_transaction() as sess:
        sess["tenant_id"] = tenant_a["id"]
        sess["user_id"] = uid_a
        sess["role"] = "admin"
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    taken = client.get("/services/name-available?name=taken%20name")
    assert taken.get_json()["available"] is False
    page = client.get("/services/add")
    html = page.get_data(as_text=True)
    assert 'id="serviceForm"' in html
    assert 'id="price_prefix"' in html
    bad = client.post(
        "/services/add",
        data={
            "csrf_token": "tok",
            "name": "Taken Name",
            "category": "Docs",
            "unit": "page",
            "price": "1.00",
            "is_active": "1",
            "action": "create",
        },
        follow_redirects=False,
    )
    body = bad.get_data(as_text=True)
    assert bad.status_code == 200
    assert "already exists" in body
    assert 'id="name_error" role="alert"' in body
    assert 'id="name_error" role="alert" hidden' not in body
    assert 'value="Taken Name"' in body
    assert 'value="1.00"' in body or 'value="1"' in body
    priced = client.post(
        "/services/add",
        data={
            "csrf_token": "tok",
            "name": "Fresh Price Name",
            "category": "Docs",
            "unit": "page",
            "price": "1,2,3",
            "is_active": "1",
            "action": "create",
        },
        follow_redirects=False,
    )
    priced_body = priced.get_data(as_text=True)
    assert priced.status_code == 200
    assert "not a valid number" in priced_body
    assert 'value="1,2,3"' in priced_body
    assert 'id="price_error" role="alert" hidden' not in priced_body


def test_quick_add_csrf_required(shops, monkeypatch):
    from app import app

    tenant_a, _tenant_b = shops
    monkeypatch.setenv("VERA_AUTH", "1")
    monkeypatch.setattr(
        "models.subscription_model.access",
        lambda _tid: {
            "allowed": True,
            "status": "active",
            "tenant_status": "active",
            "allow_pos": True,
            "allow_production": True,
            "allow_services": True,
        },
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id FROM roles WHERE name='admin' LIMIT 1")
        rid = cur.fetchone()["id"]
        cur.execute(
            """
            INSERT INTO users (tenant_id, username, password_hash, role_id, is_active, status, email)
            VALUES (%s, %s, %s, %s, 1, 'active', %s)
            """,
            (tenant_a["id"], "svcadmin", generate_password_hash("secret12"), rid, "svcadmin@vera.local"),
        )
        uid = cur.lastrowid
        conn.commit()
    finally:
        cur.close()
        conn.close()
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = uid
        sess["tenant_id"] = tenant_a["id"]
        sess["role"] = "admin"
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()
    missing = client.post(
        "/services/categories/quick-add",
        json={"name": "CSRF Cat"},
        follow_redirects=False,
    )
    assert missing.status_code == 400
    ok = client.post(
        "/services/categories/quick-add",
        json={"name": "CSRF Cat", "csrf_token": "tok"},
        headers={"X-CSRF-Token": "tok"},
        follow_redirects=False,
    )
    assert ok.status_code == 200
    assert ok.get_json()["ok"] is True


def test_audit_and_category_failure_rolls_back(shops, monkeypatch):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        def boom(*_a, **_k):
            raise RuntimeError("audit down")

        monkeypatch.setattr(service_model, "write_audit_on_cursor", boom)
        with pytest.raises(RuntimeError):
            service_model.add_service("Audit Svc", "AuditCat", "page", "2.00", 1, record_audit=True)
        assert service_model.list_services("Audit Svc") in ((), [])
        assert not service_model.search_categories("AuditCat")
        with pytest.raises(RuntimeError):
            service_model.add_category("AuditOnly", record_audit=True)
        assert not service_model.search_categories("AuditOnly")

        def fail_cat(*_a, **_k):
            raise RuntimeError("category down")

        monkeypatch.setattr(service_model, "_ensure_category_on_cursor", fail_cat)
        with pytest.raises(RuntimeError):
            service_model.add_service("CatFail Svc", "FailCat", "page", "3.00", 1)
        assert service_model.list_services("CatFail Svc") in ((), [])
    finally:
        ctx.pop()


def test_pagination_clamps_malformed_pages(shops):
    from app import app
    from controllers import service_controller

    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        for i in range(11):
            service_model.add_service("Page Svc %02d" % i, "Pages", "page", "1.00", 1)
    finally:
        ctx.pop()
    assert parse_page("abc") == 1
    assert parse_page("0") == 1
    assert parse_page("-4") == 1
    req = app.test_request_context("/services?page=999&q=Page Svc")
    req.push()
    session["tenant_id"] = tenant_a["id"]
    g.tenant_id = tenant_a["id"]
    try:
        html = service_controller.index()
        body = html if isinstance(html, str) else html.get_data(as_text=True)
        assert "page=2" in body
        assert "Page+Svc" in body or "Page%20Svc" in body or "Page Svc" in body
    finally:
        req.pop()


def test_inactive_service_excluded_from_pos_catalog(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        active = service_model.add_service("Live POS", "POS", "page", "8.00", 1)
        inactive = service_model.add_service("Dead POS", "POS", "page", "8.00", 0)
        catalog = {row["id"] for row in pos_model.catalog("service")}
        assert active in catalog
        assert inactive not in catalog
        pos_model.start_session(_uid(tenant_a))
        with pytest.raises(ValueError, match="Inactive"):
            pos_model.complete_sale(
                _uid(tenant_a),
                None,
                [{"item_type": "service", "product_id": inactive, "qty": 1, "price": 8}],
                0,
                "cash",
                [],
                request_id="svc-inactive-pos",
            )
    finally:
        ctx.pop()


def test_pos_history_intact_after_service_change_and_delete(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        sid = service_model.add_service("Hist Print", "Hist", "page", "9.50", 1)
        pos_model.start_session(_uid(tenant_a))
        result = pos_model.complete_sale(
            _uid(tenant_a),
            None,
            [{"item_type": "service", "product_id": sid, "qty": 2, "price": 1}],
            0,
            "cash",
            [],
            request_id="svc-hist-print",
        )
        sale_id = result["id"]
        service_model.update_service(sid, "Hist Print Renamed", "Hist", "page", "11.00", 1)
        outcome = service_model.delete_service(sid, record_audit=True)
        assert outcome == "deactivated"
        kept = service_model.get_service(sid)
        assert kept is not None
        assert not kept["is_active"]
        sale, items = pos_model.get_pos_sale_by_id(sale_id)
        assert sale is not None
        assert items[0]["product_name"] == "Hist Print"
        assert items[0]["product_id"] == sid
        assert Decimal(str(items[0]["price"])) == Decimal("9.50")
        assert Decimal(str(result["subtotal"])) == Decimal("19.00")
    finally:
        ctx.pop()


def _audit_count(service_id):
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT COUNT(*) AS n FROM audit_log
            WHERE entity='service' AND entity_id=%s AND action='UPDATE'
            """,
            (service_id,),
        )
        return cur.fetchone()["n"]
    finally:
        cur.close()
        conn.close()


def test_edit_service_success_same_name_and_duplicate(shops):
    tenant_a, tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        sid = service_model.add_service("Edit Alpha", "Docs", "page", "5.00", 1)
        other = service_model.add_service("Edit Beta", "Docs", "piece", "6.00", 1)
        service_model.update_service(sid, "Edit Alpha", "Docs", "set", "1,234.50", 0, record_audit=True)
        saved = service_model.get_service(sid)
        assert saved["name"] == "Edit Alpha"
        assert saved["unit"] == "set"
        assert Decimal(str(saved["price"])) == Decimal("1234.50")
        assert not saved["is_active"]
        assert _audit_count(sid) == 1
        with pytest.raises(ValueError, match="already exists"):
            service_model.update_service(sid, "Edit Beta", "Docs", "page", "5.00", 1)
        assert service_model.get_service(other)["name"] == "Edit Beta"
        before = _audit_count(sid)
        service_model.update_service(sid, "Edit Alpha", "Docs", "set", "1234.50", 0, record_audit=True)
        assert _audit_count(sid) == before
    finally:
        ctx.pop()
    ctx = _ctx(tenant_b["id"])
    try:
        with pytest.raises(ValueError, match="not found"):
            service_model.update_service(sid, "Foreign Edit", "Docs", "page", "1.00", 1, record_audit=True)
        assert _audit_count(sid) == 1
    finally:
        ctx.pop()
    ctx = _ctx(tenant_a["id"])
    try:
        kept = service_model.get_service(sid)
        assert kept["name"] == "Edit Alpha"
        with pytest.raises(ValueError, match="not found"):
            service_model.update_service(999999321, "Missing", "Docs", "page", "1.00", 1, record_audit=True)
        assert _audit_count(999999321) == 0
    finally:
        ctx.pop()


def test_edit_waits_for_delete_lock_and_skips_audit(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    holder = _conn()
    hold_cur = holder.cursor()
    worker = None
    try:
        sid = service_model.add_service("Edit Lock", "Docs", "page", "3.00", 1)
        hold_cur.execute(
            """
            SELECT id FROM services
            WHERE id=%s AND tenant_id=%s
            FOR UPDATE
            """,
            (sid, tenant_a["id"]),
        )
        assert hold_cur.fetchone()
        started = threading.Event()
        finished = threading.Event()
        result = {}

        def _edit():
            local = _ctx(tenant_a["id"])
            started.set()
            try:
                service_model.update_service(sid, "Edit Lock", "Docs", "page", "9.00", 1, record_audit=True)
                result["ok"] = True
            except Exception as exc:
                result["error"] = exc
            finally:
                finished.set()
                local.pop()

        worker = threading.Thread(target=_edit)
        worker.start()
        assert started.wait(5)
        time.sleep(0.4)
        assert not finished.is_set()
        hold_cur.execute(
            "DELETE FROM services WHERE id=%s AND tenant_id=%s",
            (sid, tenant_a["id"]),
        )
        holder.commit()
        assert finished.wait(8)
        worker.join(2)
        assert isinstance(result.get("error"), ValueError)
        assert "not found" in str(result["error"]).lower()
        assert _audit_count(sid) == 0
        assert service_model.get_service(sid) is None
    finally:
        try:
            holder.rollback()
        except Exception:
            pass
        hold_cur.close()
        holder.close()
        if worker is not None and worker.is_alive():
            worker.join(8)
        ctx.pop()


def test_edit_does_not_change_historical_pos_snapshot(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        sid = service_model.add_service("Snap Print", "Snap", "page", "8.00", 1)
        pos_model.start_session(_uid(tenant_a))
        result = pos_model.complete_sale(
            _uid(tenant_a),
            None,
            [{"item_type": "service", "product_id": sid, "qty": 1, "price": 1}],
            0,
            "cash",
            [],
            request_id="svc-snap-print",
        )
        service_model.update_service(sid, "Snap Renamed", "Other", "set", "15.00", 0)
        sale, items = pos_model.get_pos_sale_by_id(result["id"])
        assert sale is not None
        assert items[0]["product_name"] == "Snap Print"
        assert Decimal(str(items[0]["price"])) == Decimal("8.00")
        current = service_model.get_service(sid)
        assert current["name"] == "Snap Renamed"
        assert Decimal(str(current["price"])) == Decimal("15.00")
    finally:
        ctx.pop()


def test_price_grouping_accepts_thousands_and_rejects_malformed(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    try:
        assert service_model.parse_service_price("1,234.50") == Decimal("1234.50")
        assert service_model.parse_service_price("12,34,567.25") == Decimal("1234567.25")
        with pytest.raises(ValueError, match="valid number"):
            service_model.parse_service_price("1,2,3")
        sid = service_model.add_service("Grouped Price", "Docs", "page", "1,234.50", 1)
        assert Decimal(str(service_model.get_service(sid)["price"])) == Decimal("1234.50")
    finally:
        ctx.pop()


def test_delete_waits_for_pos_service_lock_and_keeps_history(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    holder = _conn()
    hold_cur = holder.cursor()
    worker = None
    try:
        sid = service_model.add_service("Lock Svc", "Lock", "page", "4.00", 1)
        hold_cur.execute(
            """
            SELECT id, name FROM services
            WHERE id=%s AND tenant_id=%s
            FOR UPDATE
            """,
            (sid, tenant_a["id"]),
        )
        assert hold_cur.fetchone()
        started = threading.Event()
        finished = threading.Event()
        result = {}

        def _delete():
            local = _ctx(tenant_a["id"])
            started.set()
            try:
                result["outcome"] = service_model.delete_service(sid, record_audit=True)
            except Exception as exc:
                result["error"] = exc
            finally:
                finished.set()
                local.pop()

        worker = threading.Thread(target=_delete)
        worker.start()
        assert started.wait(5)
        time.sleep(0.4)
        assert not finished.is_set()
        other = _conn()
        other_cur = other.cursor()
        try:
            other_cur.execute(
                """
                INSERT INTO pos_sale_items
                    (tenant_id, pos_sale_id, product_id, item_type, name, qty, price, tax_rate, line_total, line_gst)
                VALUES (%s, 0, %s, 'service', 'Lock Svc', 1, 4.00, 0, 4.00, 0)
                """,
                (tenant_a["id"], sid),
            )
            other.commit()
        finally:
            other_cur.close()
            other.close()
        holder.commit()
        assert finished.wait(8)
        worker.join(2)
        assert "error" not in result
        assert result["outcome"] == "deactivated"
        kept = service_model.get_service(sid)
        assert kept is not None
        assert not kept["is_active"]
        check = _conn()
        check_cur = check.cursor()
        try:
            check_cur.execute(
                """
                SELECT name, price FROM pos_sale_items
                WHERE tenant_id=%s AND item_type='service' AND product_id=%s
                """,
                (tenant_a["id"], sid),
            )
            line = check_cur.fetchone()
            assert line["name"] == "Lock Svc"
            assert Decimal(str(line["price"])) == Decimal("4.00")
            check_cur.execute(
                "DELETE FROM pos_sale_items WHERE tenant_id=%s AND product_id=%s AND item_type='service'",
                (tenant_a["id"], sid),
            )
            check.commit()
        finally:
            check_cur.close()
            check.close()
    finally:
        try:
            holder.rollback()
        except Exception:
            pass
        hold_cur.close()
        holder.close()
        if worker is not None and worker.is_alive():
            worker.join(8)
        ctx.pop()


def test_missing_service_delete_does_not_audit(shops):
    tenant_a, _tenant_b = shops
    ctx = _ctx(tenant_a["id"])
    conn = _conn()
    cur = conn.cursor()
    try:
        missing_id = 987654321
        with pytest.raises(ValueError, match="not found"):
            service_model.delete_service(missing_id, record_audit=True)
        cur.execute(
            "SELECT COUNT(*) AS n FROM audit_log WHERE entity='service' AND entity_id=%s",
            (missing_id,),
        )
        assert cur.fetchone()["n"] == 0
        kept = service_model.get_service(missing_id)
        assert kept is None
    finally:
        cur.close()
        conn.close()
        ctx.pop()


def test_unique_migration_reports_duplicates_without_deleting(shops):
    tenant_a, _tenant_b = shops
    conn = _conn()
    cur = conn.cursor()
    extra = []
    try:
        report = ensure_service_uniques(cur)
        conn.commit()
        assert report["services"]["status"] == "present"
        assert report["service_categories"]["status"] == "present"
        again = ensure_service_uniques(cur)
        conn.commit()
        assert again["services"]["status"] == "present"
        cur.execute("ALTER TABLE services DROP INDEX uq_services_tenant_name")
        conn.commit()
        dup_name = "Dup Svc %s" % str(int(time.time()))[-5:]
        cur.execute(
            "INSERT INTO services (tenant_id, name, unit, price, is_active) VALUES (%s, %s, 'page', 1, 1)",
            (tenant_a["id"], dup_name),
        )
        extra.append(cur.lastrowid)
        cur.execute(
            "INSERT INTO services (tenant_id, name, unit, price, is_active) VALUES (%s, %s, 'page', 1, 1)",
            (tenant_a["id"], dup_name),
        )
        extra.append(cur.lastrowid)
        conn.commit()
        blocked = ensure_service_uniques(cur)
        conn.commit()
        assert blocked["services"]["status"] == "blocked_by_duplicates"
        assert blocked["services"]["index_present"] is False
        cur.execute("SELECT id FROM services WHERE id IN (%s, %s)", tuple(extra))
        remaining = {row["id"] for row in cur.fetchall()}
        assert remaining == set(extra)
    finally:
        if extra:
            cur.execute(
                "DELETE FROM services WHERE id IN (%s, %s)" % ("%s", "%s"),
                tuple(extra),
            )
            conn.commit()
        ensure_service_uniques(cur)
        conn.commit()
        cur.close()
        conn.close()
