import sys
import time
from decimal import Decimal
from types import ModuleType

import pytest
from werkzeug.security import generate_password_hash

if "requests" not in sys.modules:
    dummy = ModuleType("requests")
    dummy.get = dummy.post = lambda *args, **kwargs: None
    sys.modules["requests"] = dummy
if "bs4" not in sys.modules:
    dummy_bs4 = ModuleType("bs4")
    dummy_bs4.BeautifulSoup = object
    sys.modules["bs4"] = dummy_bs4

from app import app
from db import get_db_connection
from models import platform_billing_model, subscription_model, tenant_model
from utils.entitlements import from_access
from utils.plan_validate import parse_gst_rate, parse_int, parse_plan_form, rupees_to_paise
from utils.razorpay import quote_plan
from utils.schema import ensure_schema
from utils.test_db import assert_test_database

PLATFORM_EMAIL = "platform-plans-test@vera.local"
SHOP_CODE = "PLNTST"
SHOP_CODE_B = "PLNTS2"
PLAN_CODE = "Q12"


def _conn():
    return get_db_connection()


def _cleanup():
    assert_test_database()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id FROM tenants WHERE shop_code IN (%s, %s)",
            (SHOP_CODE, SHOP_CODE_B),
        )
        ids = [row["id"] for row in cur.fetchall()]
        if ids:
            fmt = ",".join(["%s"] * len(ids))
            for table in (
                "subscription_events",
                "platform_payments",
                "platform_invoices",
                "platform_orders",
                "subscriptions",
                "users",
                "company",
                "product_units",
            ):
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s
                    """,
                    (table,),
                )
                if cur.fetchone()["c"]:
                    cur.execute(f"DELETE FROM `{table}` WHERE tenant_id IN ({fmt})", ids)
            cur.execute(
                "DELETE FROM tenants WHERE shop_code IN (%s, %s)",
                (SHOP_CODE, SHOP_CODE_B),
            )
        cur.execute("DELETE FROM platform_users WHERE email=%s", (PLATFORM_EMAIL,))
        cur.execute("DELETE FROM platform_orders WHERE gateway_order_id LIKE 'order_plan_test%%'")
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _q12():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM subscription_plans WHERE code=%s", (PLAN_CODE,))
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def _restore_q12(snapshot):
    if not snapshot:
        return
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            UPDATE subscription_plans
            SET name=%s, duration_days=%s, price_paise=%s, gst_rate=%s, max_users=%s,
                is_public=%s, is_active=%s, allow_pos=%s, allow_production=%s,
                allow_services=%s, extra_user_price_paise=%s
            WHERE id=%s
            """,
            (
                snapshot["name"],
                snapshot["duration_days"],
                snapshot["price_paise"],
                snapshot["gst_rate"],
                snapshot["max_users"],
                snapshot["is_public"],
                snapshot["is_active"],
                snapshot["allow_pos"],
                snapshot["allow_production"],
                snapshot["allow_services"],
                snapshot["extra_user_price_paise"] or 0,
                snapshot["id"],
            ),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _platform_user():
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO platform_users (email, username, password_hash, full_name, is_active)
            VALUES (%s, %s, %s, %s, 1)
            """,
            (PLATFORM_EMAIL, "planplat", generate_password_hash("plans-test-pass"), "Plans Tester"),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        cur.close()
        conn.close()


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("VERA_AUTH", "1")
    ensure_schema()
    _cleanup()
    snapshot = _q12()
    user_id = _platform_user()
    yield {"user_id": user_id, "plan": snapshot}
    _restore_q12(snapshot)
    _cleanup()


def _client():
    return app.test_client()


def _platform_session(client, user_id):
    with client.session_transaction() as sess:
        sess["platform_user_id"] = user_id
        sess["_csrf"] = "tok"
        sess["_last_seen"] = time.time()


def _payload(plan, **overrides):
    data = {
        "name": plan["name"],
        "duration_days": str(plan["duration_days"]),
        "price_rupees": "%.2f" % (int(plan["price_paise"]) / 100.0),
        "gst_rate": str(plan["gst_rate"]),
        "max_users": str(plan["max_users"]),
        "extra_user_price_rupees": "%.2f" % (int(plan["extra_user_price_paise"] or 0) / 100.0),
        "csrf_token": "tok",
    }
    if plan.get("allow_pos"):
        data["allow_pos"] = "1"
    if plan.get("allow_production"):
        data["allow_production"] = "1"
    if plan.get("allow_services"):
        data["allow_services"] = "1"
    if plan.get("is_public"):
        data["is_public"] = "1"
    if plan.get("is_active"):
        data["is_active"] = "1"
    data.update(overrides)
    return data


def test_valid_plan_update_and_paise_precision(env):
    plan = env["plan"]
    client = _client()
    _platform_session(client, env["user_id"])
    resp = client.post(
        "/platform/plans/%s" % plan["id"],
        data=_payload(plan, name="Twelve months+", price_rupees="9000.50", extra_user_price_rupees="800.25"),
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    saved = subscription_model.get_plan(plan["id"])
    assert saved["name"] == "Twelve months+"
    assert saved["code"] == PLAN_CODE
    assert int(saved["price_paise"]) == 900050
    assert int(saved["extra_user_price_paise"]) == 80025


def test_unchanged_plan_submission(env):
    plan = env["plan"]
    client = _client()
    _platform_session(client, env["user_id"])
    resp = client.post(
        "/platform/plans/%s" % plan["id"],
        data=_payload(plan),
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    saved = subscription_model.get_plan(plan["id"])
    assert saved["name"] == plan["name"]
    assert saved["code"] == PLAN_CODE


def test_blank_and_invalid_names(env):
    plan = env["plan"]
    client = _client()
    _platform_session(client, env["user_id"])
    blank = client.post("/platform/plans/%s" % plan["id"], data=_payload(plan, name="   "), follow_redirects=False)
    assert blank.status_code == 200
    assert b"Plan name is required" in blank.get_data()
    long_name = "N" * 81
    too_long = client.post("/platform/plans/%s" % plan["id"], data=_payload(plan, name=long_name), follow_redirects=False)
    assert too_long.status_code == 200
    assert b"80 characters" in too_long.get_data()
    assert subscription_model.get_plan(plan["id"])["name"] == plan["name"]


def test_invalid_duration_gst_price_users(env):
    plan = env["plan"]
    client = _client()
    _platform_session(client, env["user_id"])
    duration = client.post("/platform/plans/%s" % plan["id"], data=_payload(plan, duration_days="0"), follow_redirects=False)
    assert b"between 1 and 3650" in duration.get_data()
    gst = client.post("/platform/plans/%s" % plan["id"], data=_payload(plan, gst_rate="120"), follow_redirects=False)
    assert b"GST rate must be between 0 and 100" in gst.get_data()
    price = client.post("/platform/plans/%s" % plan["id"], data=_payload(plan, price_rupees="-1"), follow_redirects=False)
    assert b"cannot be negative" in price.get_data()
    users = client.post("/platform/plans/%s" % plan["id"], data=_payload(plan, max_users="0"), follow_redirects=False)
    assert b"Included users" in users.get_data()


def test_valid_two_decimal_prices_and_gst():
    assert rupees_to_paise("9000", "Price") == 900000
    assert rupees_to_paise("9000.5", "Price") == 900050
    assert rupees_to_paise("9000.50", "Price") == 900050
    assert rupees_to_paise("9000.500", "Price") == 900050
    assert parse_gst_rate("18") == Decimal("18.00")
    assert parse_gst_rate("18.5") == Decimal("18.50")
    assert parse_gst_rate("18.50") == Decimal("18.50")
    parsed = parse_plan_form(
        {
            "name": "X",
            "duration_days": "90",
            "price_rupees": "9000.50",
            "gst_rate": "18.50",
            "max_users": "5",
            "extra_user_price_rupees": "0.00",
        }
    )
    assert parsed["price_paise"] == 900050
    assert parsed["gst_rate"] == Decimal("18.50")


def test_rejects_more_than_two_meaningful_decimal_places(env):
    with pytest.raises(ValueError, match="two decimal places"):
        rupees_to_paise("9000.501", "Price")
    with pytest.raises(ValueError, match="two decimal places"):
        rupees_to_paise("12.345", "Extra user price")
    with pytest.raises(ValueError, match="two decimal places"):
        parse_gst_rate("18.125")
    with pytest.raises(ValueError, match="two decimal places"):
        parse_gst_rate("18.001")
    plan = env["plan"]
    client = _client()
    _platform_session(client, env["user_id"])
    before = subscription_model.get_plan(plan["id"])
    resp = client.post(
        "/platform/plans/%s" % plan["id"],
        data=_payload(plan, price_rupees="9000.501", gst_rate="18.125"),
        follow_redirects=False,
    )
    assert resp.status_code == 200
    body = resp.get_data()
    assert b"two decimal places" in body
    assert b"9000.501" in body
    saved = subscription_model.get_plan(plan["id"])
    assert int(saved["price_paise"]) == int(before["price_paise"])


def test_nan_infinity_and_excessive_numeric_inputs():
    with pytest.raises(ValueError):
        parse_plan_form({"name": "X", "duration_days": "NaN", "price_rupees": "1", "gst_rate": "18", "max_users": "5", "extra_user_price_rupees": "0"})
    with pytest.raises(ValueError):
        parse_plan_form({"name": "X", "duration_days": "90", "price_rupees": "Infinity", "gst_rate": "18", "max_users": "5", "extra_user_price_rupees": "0"})
    with pytest.raises(ValueError):
        rupees_to_paise("1e20", "Price")
    with pytest.raises(ValueError):
        parse_plan_form({"name": "X", "duration_days": "99999", "price_rupees": "1", "gst_rate": "18", "max_users": "5", "extra_user_price_rupees": "0"})
    with pytest.raises(ValueError):
        parse_plan_form({"name": "X", "duration_days": "90", "price_rupees": "1", "gst_rate": "nan", "max_users": "5", "extra_user_price_rupees": "0"})
    with pytest.raises(ValueError):
        rupees_to_paise("1e1000", "Price")
    with pytest.raises(ValueError):
        rupees_to_paise("1e-20", "Price")
    with pytest.raises(ValueError):
        parse_int("1e20", "Duration", 1, 3650)
    with pytest.raises(ValueError):
        parse_gst_rate("1e100")
    with pytest.raises(ValueError):
        parse_plan_form(
            {
                "name": "X",
                "duration_days": "90",
                "price_rupees": "12.3.4",
                "gst_rate": "18",
                "max_users": "5",
                "extra_user_price_rupees": "0",
            }
        )
    with pytest.raises(ValueError):
        parse_plan_form(
            {
                "name": "X",
                "duration_days": "abc",
                "price_rupees": "1",
                "gst_rate": "18",
                "max_users": "5",
                "extra_user_price_rupees": "0",
            }
        )


def test_extra_user_pricing(env):
    plan = env["plan"]
    payload = parse_plan_form(_payload(plan, extra_user_price_rupees="123.45"))
    assert payload["extra_user_price_paise"] == 12345
    with pytest.raises(ValueError):
        parse_plan_form(_payload(plan, extra_user_price_rupees="-5"))


def test_form_preservation_after_validation_error(env):
    plan = env["plan"]
    client = _client()
    _platform_session(client, env["user_id"])
    resp = client.post(
        "/platform/plans/%s" % plan["id"],
        data=_payload(plan, name="Kept Name", duration_days="0", price_rupees="12.34"),
        follow_redirects=False,
    )
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "Kept Name" in body
    assert 'value="12.34"' in body
    assert "Plan name is required" not in body


def test_existing_subscription_keeps_purchased_terms(env):
    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    subscription_model.activate(tenant["id"], plan["id"])
    before = subscription_model.access(tenant["id"])
    assert before["allowed"] is True
    assert before["status"] == "active"
    ends = before["ends_on"]
    subscription_model.update_plan(
        plan["id"],
        parse_plan_form(
            _payload(
                plan,
                max_users="2",
                duration_days="30",
                extra_user_price_rupees="1.00",
                allow_pos="",
                allow_production="",
                allow_services="",
            )
        ),
    )
    after = subscription_model.access(tenant["id"])
    assert after["included_users"] == before["included_users"]
    assert after["allow_pos"] == before["allow_pos"]
    assert after["allow_production"] == before["allow_production"]
    assert after["allow_services"] == before["allow_services"]
    assert after["ends_on"] == ends
    assert after["max_users"] == before["max_users"]
    ents = from_access(after)
    assert ents["pos"] == bool(before["allow_pos"])
    catalog = subscription_model.get_plan(plan["id"])
    assert int(catalog["max_users"]) == 2
    renewed = subscription_model.extend(tenant["id"], note="renew")
    assert int(renewed["included_users"]) == 2
    assert bool(renewed["allow_pos"]) is False


def test_payment_quote_survives_plan_edit(env):
    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order(
        "order_plan_test_1",
        tenant["id"],
        plan,
        ex,
        gst,
        total,
    )
    subscription_model.update_plan(
        plan["id"],
        parse_plan_form(_payload(plan, price_rupees="1.00", gst_rate="5", duration_days="10")),
    )
    live = subscription_model.get_plan(plan["id"])
    live_ex, live_gst, live_total = quote_plan(live)
    assert live_total != total
    result = platform_billing_model.fulfill(
        tenant["id"],
        live,
        "pay_plan_test_1",
        "order_plan_test_1",
        total,
        source="test",
    )
    assert result["duplicate"] is False
    assert result["total_paise"] == total
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT amount_ex_paise, gst_paise, total_paise, gst_rate FROM platform_invoices WHERE tenant_id=%s",
            (tenant["id"],),
        )
        invoice = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    assert int(invoice["amount_ex_paise"]) == ex
    assert int(invoice["gst_paise"]) == gst
    assert int(invoice["total_paise"]) == total
    assert Decimal(str(invoice["gst_rate"])) == Decimal(str(plan["gst_rate"]))
    access = subscription_model.access(tenant["id"])
    assert access["status"] == "active"
    sub = subscription_model.get_for_tenant(tenant["id"])
    assert int(sub["duration_days"]) == int(plan["duration_days"])
    dup = platform_billing_model.fulfill(
        tenant["id"],
        live,
        "pay_plan_test_1",
        "order_plan_test_1",
        total,
        source="test",
    )
    assert dup["duplicate"] is True


def test_backfill_null_purchased_terms_and_idempotency(env):
    from datetime import date, timedelta

    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO subscriptions (tenant_id, plan_id, status, starts_on, ends_on, grace_days)
            VALUES (%s, %s, 'active', %s, %s, 7)
            """,
            (tenant["id"], plan["id"], date.today(), date.today() + timedelta(days=int(plan["duration_days"]))),
        )
        conn.commit()
        cur.execute(
            """
            SELECT purchased_max_users FROM subscriptions WHERE tenant_id=%s
            """,
            (tenant["id"],),
        )
        raw = cur.fetchone()
        assert raw["purchased_max_users"] is None
    finally:
        cur.close()
        conn.close()
    subscription_model.backfill_purchased_terms()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT purchased_max_users, purchased_duration_days, purchased_price_paise,
                   purchased_allow_pos, purchased_allow_production, purchased_allow_services
            FROM subscriptions WHERE tenant_id=%s
            """,
            (tenant["id"],),
        )
        filled = cur.fetchone()
        assert int(filled["purchased_max_users"]) == int(plan["max_users"])
        assert int(filled["purchased_duration_days"]) == int(plan["duration_days"])
        assert int(filled["purchased_price_paise"]) == int(plan["price_paise"])
        cur.execute(
            "UPDATE subscriptions SET purchased_max_users=9 WHERE tenant_id=%s",
            (tenant["id"],),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    subscription_model.backfill_purchased_terms()
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT purchased_max_users, purchased_price_paise FROM subscriptions WHERE tenant_id=%s",
            (tenant["id"],),
        )
        again = cur.fetchone()
        assert int(again["purchased_max_users"]) == 9
        assert int(again["purchased_price_paise"]) == int(plan["price_paise"])
    finally:
        cur.close()
        conn.close()
    subscription_model.update_plan(
        plan["id"],
        parse_plan_form(_payload(plan, max_users="2", allow_pos="", extra_user_price_rupees="1.00")),
    )
    access = subscription_model.access(tenant["id"])
    assert int(access["included_users"]) == 9
    assert bool(access["allow_pos"]) == bool(plan["allow_pos"])


def test_backfill_incomplete_only_and_populated_terms_unchanged(env):
    from datetime import date, timedelta

    plan = env["plan"]
    tenant_full = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    tenant_partial = tenant_model.create_tenant("Plan Shop B", shop_code=SHOP_CODE_B)
    ends = date.today() + timedelta(days=int(plan["duration_days"]))
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO subscriptions (
                tenant_id, plan_id, status, starts_on, ends_on, grace_days,
                purchased_max_users, purchased_duration_days, purchased_price_paise,
                purchased_gst_rate, purchased_extra_user_price_paise,
                purchased_allow_pos, purchased_allow_production, purchased_allow_services
            )
            VALUES (%s, %s, 'active', %s, %s, 7, 9, 11, 12345, 5.50, 99, 0, 0, 0)
            """,
            (tenant_full["id"], plan["id"], date.today(), ends),
        )
        cur.execute(
            """
            INSERT INTO subscriptions (
                tenant_id, plan_id, status, starts_on, ends_on, grace_days,
                purchased_max_users, purchased_duration_days
            )
            VALUES (%s, %s, 'active', %s, %s, 7, 8, NULL)
            """,
            (tenant_partial["id"], plan["id"], date.today(), ends),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    first = subscription_model.backfill_purchased_terms()
    assert first >= 1
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT purchased_max_users, purchased_duration_days, purchased_price_paise,
                   purchased_gst_rate, purchased_extra_user_price_paise,
                   purchased_allow_pos
            FROM subscriptions WHERE tenant_id=%s
            """,
            (tenant_full["id"],),
        )
        full = cur.fetchone()
        assert int(full["purchased_max_users"]) == 9
        assert int(full["purchased_duration_days"]) == 11
        assert int(full["purchased_price_paise"]) == 12345
        assert Decimal(str(full["purchased_gst_rate"])) == Decimal("5.50")
        assert int(full["purchased_extra_user_price_paise"]) == 99
        assert int(full["purchased_allow_pos"]) == 0
        cur.execute(
            """
            SELECT purchased_max_users, purchased_duration_days, purchased_price_paise
            FROM subscriptions WHERE tenant_id=%s
            """,
            (tenant_partial["id"],),
        )
        partial = cur.fetchone()
        assert int(partial["purchased_max_users"]) == 8
        assert int(partial["purchased_duration_days"]) == int(plan["duration_days"])
        assert int(partial["purchased_price_paise"]) == int(plan["price_paise"])
    finally:
        cur.close()
        conn.close()
    second = subscription_model.backfill_purchased_terms()
    assert second == 0
    subscription_model.update_plan(
        plan["id"],
        parse_plan_form(_payload(plan, max_users="2", duration_days="10", price_rupees="1.00")),
    )
    access_full = subscription_model.access(tenant_full["id"])
    assert int(access_full["included_users"]) == 9
    sub_full = subscription_model.get_for_tenant(tenant_full["id"])
    assert int(sub_full["duration_days"]) == 11
    access_partial = subscription_model.access(tenant_partial["id"])
    assert int(access_partial["included_users"]) == 8


def test_payment_activation_recovers_after_apply_paid_failure(env, monkeypatch):
    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_rec", tenant["id"], plan, ex, gst, total)

    def boom(*args, **kwargs):
        raise RuntimeError("activation failed")

    monkeypatch.setattr(subscription_model, "apply_paid", boom)
    with pytest.raises(ValueError, match="not active yet"):
        platform_billing_model.fulfill(
            tenant["id"], plan, "pay_plan_test_rec", "order_plan_test_rec", total, source="test"
        )
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c, MIN(subscription_applied) AS applied FROM platform_payments WHERE gateway_payment_id=%s",
            ("pay_plan_test_rec",),
        )
        row = cur.fetchone()
        assert row["c"] == 1
        assert int(row["applied"] or 0) == 0
        cur.execute("SELECT status FROM subscriptions WHERE tenant_id=%s", (tenant["id"],))
        sub = cur.fetchone()
        assert sub is None or (sub.get("status") or "").lower() != "active"
    finally:
        cur.close()
        conn.close()
    monkeypatch.undo()
    retry = platform_billing_model.fulfill(
        tenant["id"], plan, "pay_plan_test_rec", "order_plan_test_rec", total, source="test"
    )
    assert retry["duplicate"] is True
    assert retry["recovered"] is True
    access = subscription_model.access(tenant["id"])
    assert access["status"] == "active"
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS c FROM platform_invoices WHERE tenant_id=%s",
            (tenant["id"],),
        )
        assert cur.fetchone()["c"] == 1
        cur.execute(
            "SELECT COUNT(*) AS c, MAX(subscription_applied) AS applied FROM platform_payments WHERE gateway_payment_id=%s",
            ("pay_plan_test_rec",),
        )
        paid = cur.fetchone()
        assert paid["c"] == 1
        assert int(paid["applied"]) == 1
    finally:
        cur.close()
        conn.close()


def test_concurrent_fulfill_does_not_duplicate_invoice(env):
    import threading

    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_conc", tenant["id"], plan, ex, gst, total)
    results = []
    errors = []

    def worker():
        try:
            results.append(
                platform_billing_model.fulfill(
                    tenant["id"],
                    plan,
                    "pay_plan_test_conc",
                    "order_plan_test_conc",
                    total,
                    source="test",
                )
            )
        except Exception as exc:
            errors.append(str(exc))

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert not errors
    assert len(results) == 2
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS c FROM platform_invoices WHERE tenant_id=%s", (tenant["id"],))
        assert cur.fetchone()["c"] == 1
        cur.execute(
            "SELECT COUNT(*) AS c FROM platform_payments WHERE gateway_payment_id=%s",
            ("pay_plan_test_conc",),
        )
        assert cur.fetchone()["c"] == 1
    finally:
        cur.close()
        conn.close()
    access = subscription_model.access(tenant["id"])
    assert access["status"] == "active"


def test_exact_under_and_over_payment(env):
    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_amt", tenant["id"], plan, ex, gst, total)
    with pytest.raises(ValueError, match="does not match the order total"):
        platform_billing_model.fulfill(
            tenant["id"], plan, "pay_under", "order_plan_test_amt", total - 1, source="test"
        )
    with pytest.raises(ValueError, match="does not match the order total"):
        platform_billing_model.fulfill(
            tenant["id"], plan, "pay_over", "order_plan_test_amt", total + 1, source="test"
        )
    ok = platform_billing_model.fulfill(
        tenant["id"], plan, "pay_exact", "order_plan_test_amt", total, source="test"
    )
    assert ok["duplicate"] is False
    assert ok["total_paise"] == total
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT amount_paise FROM platform_payments WHERE gateway_payment_id=%s",
            ("pay_exact",),
        )
        assert int(cur.fetchone()["amount_paise"]) == total
        cur.execute("SELECT COUNT(*) AS c FROM platform_payments WHERE tenant_id=%s", (tenant["id"],))
        assert cur.fetchone()["c"] == 1
    finally:
        cur.close()
        conn.close()


def test_cross_tenant_order_rejected(env):
    plan = env["plan"]
    tenant_a = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    tenant_b = tenant_model.create_tenant("Plan Shop B", shop_code=SHOP_CODE_B)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_x", tenant_a["id"], plan, ex, gst, total)
    with pytest.raises(ValueError, match="does not belong"):
        platform_billing_model.fulfill(
            tenant_b["id"], plan, "pay_x", "order_plan_test_x", total, source="test"
        )
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS c FROM platform_payments WHERE gateway_payment_id=%s", ("pay_x",))
        assert cur.fetchone()["c"] == 0
    finally:
        cur.close()
        conn.close()


def _activation_event_count(tenant_id, payment_id=None):
    conn = _conn()
    cur = conn.cursor()
    try:
        if payment_id:
            cur.execute(
                """
                SELECT COUNT(*) AS c FROM subscription_events
                WHERE tenant_id=%s AND event_type IN ('activate', 'extend')
                  AND (payment_ref=%s OR notes=%s)
                """,
                (tenant_id, payment_id, "test %s" % payment_id),
            )
        else:
            cur.execute(
                """
                SELECT COUNT(*) AS c FROM subscription_events
                WHERE tenant_id=%s AND event_type IN ('activate', 'extend')
                """,
                (tenant_id,),
            )
        return int(cur.fetchone()["c"])
    finally:
        cur.close()
        conn.close()


def test_existing_payment_id_reused_with_another_tenant(env):
    plan = env["plan"]
    tenant_a = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    tenant_b = tenant_model.create_tenant("Plan Shop B", shop_code=SHOP_CODE_B)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_id_a", tenant_a["id"], plan, ex, gst, total)
    platform_billing_model.record_order("order_plan_test_id_b", tenant_b["id"], plan, ex, gst, total)
    platform_billing_model.fulfill(
        tenant_a["id"], plan, "pay_plan_test_reuse", "order_plan_test_id_a", total, source="test"
    )
    with pytest.raises(ValueError, match="does not belong"):
        platform_billing_model.fulfill(
            tenant_b["id"], plan, "pay_plan_test_reuse", "order_plan_test_id_b", total, source="test"
        )
    access_b = subscription_model.access(tenant_b["id"])
    assert access_b.get("status") != "active"
    assert _activation_event_count(tenant_b["id"]) == 0
    assert _activation_event_count(tenant_a["id"], "pay_plan_test_reuse") == 1


def test_existing_payment_id_reused_with_another_order(env):
    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_o1", tenant["id"], plan, ex, gst, total)
    platform_billing_model.record_order("order_plan_test_o2", tenant["id"], plan, ex, gst, total)
    platform_billing_model.fulfill(
        tenant["id"], plan, "pay_plan_test_ord", "order_plan_test_o1", total, source="test"
    )
    with pytest.raises(ValueError, match="does not match this order"):
        platform_billing_model.fulfill(
            tenant["id"], plan, "pay_plan_test_ord", "order_plan_test_o2", total, source="test"
        )
    assert _activation_event_count(tenant["id"]) == 1


def test_existing_payment_id_wrong_amount_rejected(env):
    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_amt2", tenant["id"], plan, ex, gst, total)
    platform_billing_model.fulfill(
        tenant["id"], plan, "pay_plan_test_amt2", "order_plan_test_amt2", total, source="test"
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE platform_payments SET amount_paise=%s WHERE gateway_payment_id=%s",
            (total + 1, "pay_plan_test_amt2"),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    with pytest.raises(ValueError, match="original capture"):
        platform_billing_model.fulfill(
            tenant["id"], plan, "pay_plan_test_amt2", "order_plan_test_amt2", total, source="test"
        )
    assert _activation_event_count(tenant["id"]) == 1


def test_duplicate_recovery_cannot_activate_another_tenant(env):
    plan = env["plan"]
    tenant_a = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    tenant_b = tenant_model.create_tenant("Plan Shop B", shop_code=SHOP_CODE_B)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_rec_a", tenant_a["id"], plan, ex, gst, total)
    platform_billing_model.record_order("order_plan_test_rec_b", tenant_b["id"], plan, ex, gst, total)
    platform_billing_model.fulfill(
        tenant_a["id"], plan, "pay_plan_test_recx", "order_plan_test_rec_a", total, source="test"
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE platform_payments SET subscription_applied=0 WHERE gateway_payment_id=%s",
            ("pay_plan_test_recx",),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    with pytest.raises(ValueError, match="does not belong"):
        platform_billing_model.fulfill(
            tenant_b["id"], plan, "pay_plan_test_recx", "order_plan_test_rec_b", total, source="test"
        )
    access_b = subscription_model.access(tenant_b["id"])
    assert access_b.get("status") != "active"
    access_a = subscription_model.access(tenant_a["id"])
    assert access_a["status"] == "active"


def test_integrity_error_recovery_validates_payment_identity(env, monkeypatch):
    plan = env["plan"]
    tenant_a = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    tenant_b = tenant_model.create_tenant("Plan Shop B", shop_code=SHOP_CODE_B)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_ie_a", tenant_a["id"], plan, ex, gst, total)
    platform_billing_model.record_order("order_plan_test_ie_b", tenant_b["id"], plan, ex, gst, total)
    platform_billing_model.fulfill(
        tenant_a["id"], plan, "pay_plan_test_ie", "order_plan_test_ie_a", total, source="test"
    )
    real_load = platform_billing_model._load_payment
    calls = {"n": 0}

    def fake_load(cur, payment_id):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return real_load(cur, payment_id)

    monkeypatch.setattr(platform_billing_model, "_load_payment", fake_load)
    with pytest.raises(ValueError, match="does not belong"):
        platform_billing_model.fulfill(
            tenant_b["id"], plan, "pay_plan_test_ie", "order_plan_test_ie_b", total, source="test"
        )
    access_b = subscription_model.access(tenant_b["id"])
    assert access_b.get("status") != "active"
    assert _activation_event_count(tenant_b["id"]) == 0


def test_overlapping_payment_id_suffixes_do_not_match_activation_event(env):
    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    subscription_model.apply_paid(
        tenant["id"],
        plan["id"],
        note="test pay_overlap_11",
        payment_ref="pay_overlap_11",
    )
    conn = _conn()
    cur = conn.cursor()
    try:
        assert platform_billing_model._activation_event_exists(
            cur, tenant["id"], "pay_overlap_11", source="test"
        )
        assert not platform_billing_model._activation_event_exists(
            cur, tenant["id"], "pay_overlap_1", source="test"
        )
        cur.execute(
            """
            INSERT INTO subscription_events
            (tenant_id, subscription_id, event_type, notes, payment_ref)
            SELECT tenant_id, subscription_id, 'extend', %s, NULL
            FROM subscription_events WHERE tenant_id=%s AND payment_ref=%s LIMIT 1
            """,
            ("test pay_sfx_11", tenant["id"], "pay_overlap_11"),
        )
        conn.commit()
        assert platform_billing_model._activation_event_exists(
            cur, tenant["id"], "pay_sfx_11", source="test"
        )
        assert not platform_billing_model._activation_event_exists(
            cur, tenant["id"], "pay_sfx_1", source="test"
        )
    finally:
        cur.close()
        conn.close()


def test_duplicate_webhook_retry_activates_once(env):
    plan = env["plan"]
    tenant = tenant_model.create_tenant("Plan Shop", shop_code=SHOP_CODE)
    ex, gst, total = quote_plan(plan)
    platform_billing_model.record_order("order_plan_test_once", tenant["id"], plan, ex, gst, total)
    first = platform_billing_model.fulfill(
        tenant["id"], plan, "pay_plan_test_once", "order_plan_test_once", total, source="test"
    )
    second = platform_billing_model.fulfill(
        tenant["id"], plan, "pay_plan_test_once", "order_plan_test_once", total, source="test"
    )
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert second["recovered"] is False
    assert _activation_event_count(tenant["id"]) == 1
    access = subscription_model.access(tenant["id"])
    assert access["status"] == "active"


def test_tenant_access_and_csrf(env):
    plan = env["plan"]
    client = _client()
    anon = client.get("/platform/plans/%s" % plan["id"], follow_redirects=False)
    assert anon.status_code in (302, 303)
    _platform_session(client, env["user_id"])
    ok = client.get("/platform/plans/%s" % plan["id"], follow_redirects=False)
    assert ok.status_code == 200
    denied = client.post("/platform/plans/%s" % plan["id"], data=_payload(plan, csrf_token="bad"), follow_redirects=False)
    assert denied.status_code == 400
    listing = client.get("/platform/plans", follow_redirects=False)
    assert listing.status_code == 200
