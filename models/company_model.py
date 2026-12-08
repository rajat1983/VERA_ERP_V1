from pymysql.err import IntegrityError

from db import get_db_connection
from utils.audit import write_audit_on_cursor
from utils.company_validate import FIELDS, validate_company_settings
from utils.tenant import tid


def get_company():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM company WHERE tenant_id=%s ORDER BY id LIMIT 1", (tid(),))
        return cur.fetchone()
    finally:
        cur.close()
        conn.close()


def save_company(data):
    """Validate, upsert this tenant's company row, and audit in one transaction.

    tenant_id is taken from the session. A tenant_id in the submitted form is ignored.
    """
    values = validate_company_settings(data)
    tenant_id = tid()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        company_id, action, changed = _upsert_company(cur, tenant_id, values)
        write_audit_on_cursor(
            cur,
            action,
            "settings",
            "company",
            company_id,
            _audit_detail(company_id, values["company_name"], changed),
        )
        conn.commit()
        return company_id
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _upsert_company(cur, tenant_id, values):
    row = _lock_company(cur, tenant_id)
    if row:
        _update_company(cur, row["id"], tenant_id, values)
        return row["id"], "UPDATE", _changed(row, values)
    try:
        _insert_company(cur, tenant_id, values)
        return cur.lastrowid, "CREATE", list(FIELDS)
    except IntegrityError as exc:
        if not _duplicate_tenant(exc):
            raise
        row = _lock_company(cur, tenant_id)
        if not row:
            raise
        _update_company(cur, row["id"], tenant_id, values)
        return row["id"], "UPDATE", _changed(row, values)


def _lock_company(cur, tenant_id):
    columns = ", ".join("`%s`" % name for name in FIELDS)
    cur.execute(
        "SELECT id, " + columns + " FROM company WHERE tenant_id=%s ORDER BY id LIMIT 1 FOR UPDATE",
        (tenant_id,),
    )
    return cur.fetchone()


def _insert_company(cur, tenant_id, values):
    columns = ", ".join(["`tenant_id`"] + ["`%s`" % name for name in FIELDS])
    holders = ", ".join(["%s"] * (len(FIELDS) + 1))
    cur.execute(
        "INSERT INTO company (" + columns + ") VALUES (" + holders + ")",
        [tenant_id] + [values[name] for name in FIELDS],
    )


def _update_company(cur, company_id, tenant_id, values):
    sets = ", ".join("`%s`=%%s" % name for name in FIELDS)
    cur.execute(
        "UPDATE company SET " + sets + " WHERE id=%s AND tenant_id=%s",
        [values[name] for name in FIELDS] + [company_id, tenant_id],
    )


def _changed(row, values):
    changed = []
    for name in FIELDS:
        previous = row.get(name)
        previous = "" if previous is None else str(previous).strip()
        if previous != values[name]:
            changed.append(name)
    return changed


def _audit_detail(company_id, name, changed):
    fields = ",".join(changed) if changed else "none"
    return "id=%s name=%s changed=%s" % (company_id, (name or "")[:80], fields)


def _duplicate_tenant(exc):
    code = exc.args[0] if exc.args else None
    text = str(exc).lower()
    return code == 1062 and ("uq_company_tenant" in text or "tenant_id" in text)
