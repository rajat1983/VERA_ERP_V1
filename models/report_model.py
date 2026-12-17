from db import get_db_connection
from utils.product_validate import effective_stock_threshold_sql, low_stock_predicate_sql
from utils.tenant import tid


def sales_report(from_date, to_date, limit=None, offset=0):
    sql, params = _ordered(_sales_union(from_date, to_date), "sale_date DESC, invoice_no DESC", limit, offset)
    return _fetch(sql, params)


def sales_report_count(from_date, to_date):
    return _count_parts(_sales_parts(from_date, to_date))


def iter_sales_report(from_date, to_date):
    sql, params = _ordered(_sales_union(from_date, to_date), "sale_date DESC, invoice_no DESC", None, 0)
    return _iter(sql, params)


def purchase_report(from_date, to_date, limit=None, offset=0):
    sql, params = _ordered((_purchase_sql(), (tid(), from_date, to_date)), "id DESC", limit, offset)
    return _fetch(sql, params)


def purchase_report_count(from_date, to_date):
    return _count(_purchase_sql(), (tid(), from_date, to_date))


def iter_purchase_report(from_date, to_date):
    sql, params = _ordered((_purchase_sql(), (tid(), from_date, to_date)), "id DESC", None, 0)
    return _iter(sql, params)


def stock_report(limit=None, offset=0):
    sql, params = _ordered((_stock_sql(), (tid(),)), "name", limit, offset)
    return _fetch(sql, params)


def stock_report_count():
    return _count(_stock_sql(), (tid(),))


def iter_stock_report():
    sql, params = _ordered((_stock_sql(), (tid(),)), "name", None, 0)
    return _iter(sql, params)


def low_stock_report(limit=None, offset=0):
    sql, params = _ordered((_low_stock_sql(), (tid(),)), "stock_qty, name", limit, offset)
    return _fetch(sql, params)


def low_stock_report_count():
    return _count(_low_stock_sql(), (tid(),))


def iter_low_stock_report():
    sql, params = _ordered((_low_stock_sql(), (tid(),)), "stock_qty, name", None, 0)
    return _iter(sql, params)


def payment_report(from_date, to_date, limit=None, offset=0):
    sql, params = _ordered(_payment_union(from_date, to_date), "payment_date DESC, invoice_no DESC", limit, offset)
    return _fetch(sql, params)


def payment_report_count(from_date, to_date):
    return _count_parts(_payment_parts(from_date, to_date))


def iter_payment_report(from_date, to_date):
    sql, params = _ordered(_payment_union(from_date, to_date), "payment_date DESC, invoice_no DESC", None, 0)
    return _iter(sql, params)


def receivables_aging(limit=None, offset=0):
    sql, params = _ordered((_receivables_sql(), (tid(),)), "sale_date, invoice_no", limit, offset)
    return _fetch(sql, params)


def receivables_aging_count():
    return _count(_receivables_sql(), (tid(),))


def iter_receivables_aging():
    sql, params = _ordered((_receivables_sql(), (tid(),)), "sale_date, invoice_no", None, 0)
    return _iter(sql, params)


def payables_aging(limit=None, offset=0):
    sql, params = _ordered((_payables_sql(), (tid(),)), "purchase_date, purchase_no", limit, offset)
    return _fetch(sql, params)


def payables_aging_count():
    return _count(_payables_sql(), (tid(),))


def iter_payables_aging():
    sql, params = _ordered((_payables_sql(), (tid(),)), "purchase_date, purchase_no", None, 0)
    return _iter(sql, params)


def _sales_parts(from_date, to_date):
    tenant_id = tid()
    sales_sql = """
        SELECT s.id AS sort_id,
               CONVERT(s.invoice_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
               s.sale_date,
               CONVERT(c.name USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name,
               s.discount, s.gst_amount, s.total_amount,
               CONVERT(s.sale_status USING utf8mb4) COLLATE utf8mb4_unicode_ci AS sale_status,
               CONVERT(s.payment_status USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_status,
               CONVERT(IFNULL(IFNULL(NULLIF(TRIM(u.full_name), ''), u.username), '—') USING utf8mb4)
                 COLLATE utf8mb4_unicode_ci AS generated_by
        FROM sales s
        JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
        LEFT JOIN users u ON u.id = s.created_by AND u.tenant_id = s.tenant_id
        WHERE s.tenant_id=%s AND s.sale_date >= %s AND s.sale_date <= %s
          AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
    """
    pos_sql = """
        SELECT ps.id AS sort_id,
               CONVERT(ps.bill_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
               ps.sale_date,
               CONVERT(IFNULL(c.name, 'Walk-in') USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name,
               NULL AS discount, ps.gst_amount, ps.total_amount,
               CONVERT('POS' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS sale_status,
               CONVERT(ps.payment_status USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_status,
               CONVERT(IFNULL(IFNULL(NULLIF(TRIM(u.full_name), ''), u.username), '—') USING utf8mb4)
                 COLLATE utf8mb4_unicode_ci AS generated_by
        FROM pos_sales ps
        LEFT JOIN customers c ON c.id = ps.customer_id AND c.tenant_id = ps.tenant_id
        LEFT JOIN users u ON u.id = ps.created_by AND u.tenant_id = ps.tenant_id
        WHERE ps.tenant_id=%s AND ps.sale_date >= %s AND ps.sale_date <= %s
          AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
    """
    span = (tenant_id, from_date, to_date)
    return [(sales_sql, span), (pos_sql, span)]


def _sales_union(from_date, to_date):
    parts = _sales_parts(from_date, to_date)
    sql = " UNION ALL ".join(part for part, _params in parts)
    params = []
    for _part, part_params in parts:
        params.extend(part_params)
    return sql, params


def _ledger_qty_expr():
    return """
        (
            SELECT IFNULL(SUM(sm.quantity), 0)
            FROM stock_movements sm
            WHERE sm.tenant_id = products.tenant_id AND sm.product_id = products.id
        )
    """


def document_due_expr(alias):
    return "(%s.total_amount - IFNULL(%s.paid_amount,0))" % (alias, alias)


def sale_credit_expr(alias="s"):
    return (
        "IFNULL((SELECT SUM(cn.amount) FROM credit_notes cn "
        "WHERE cn.tenant_id = %s.tenant_id AND cn.source_type='sale' AND cn.source_id = %s.id), 0)"
        % (alias, alias)
    )


def sale_due_expr(alias="s"):
    return "GREATEST(%s.total_amount - IFNULL(%s.paid_amount,0) - %s, 0)" % (
        alias,
        alias,
        sale_credit_expr(alias),
    )


def open_receivable_sql(alias="s"):
    return "%s.sale_status='Confirmed' AND %s > 0" % (alias, sale_due_expr(alias))


def open_payable_sql(alias="p"):
    return (
        "LOWER(%s.status)='confirmed' AND IFNULL(%s.paid_amount,0) < %s.total_amount"
        % (alias, alias, alias)
    )


def _purchase_sql():
    due = document_due_expr("p")
    return """
        SELECT p.id, p.purchase_no, p.purchase_date, v.name AS vendor_name,
               p.discount, p.gst_amount, p.total_amount, IFNULL(p.paid_amount,0) AS paid_amount,
               CASE WHEN """ + open_payable_sql("p") + """ THEN """ + due + """ ELSE 0 END AS due,
               p.status
        FROM purchases p
        JOIN vendors v ON v.id = p.vendor_id AND v.tenant_id = p.tenant_id
        WHERE p.tenant_id=%s AND p.purchase_date >= %s AND p.purchase_date <= %s
    """


def _stock_sql():
    return (
        """
        SELECT sku, name, stock_qty, """
        + _ledger_qty_expr()
        + """ AS ledger_qty, reorder_level, cost_price, selling_price, status
        FROM products
        WHERE tenant_id=%s
        """
    )


def _low_stock_sql():
    return (
        """
        SELECT sku, name, stock_qty, """
        + _ledger_qty_expr()
        + """ AS ledger_qty, reorder_level, """
        + effective_stock_threshold_sql()
        + """ AS threshold
        FROM products
        WHERE tenant_id=%s AND """
        + low_stock_predicate_sql()
    )


def _payment_parts(from_date, to_date):
    tenant_id = tid()
    customer_sql = """
        SELECT p.payment_date,
               p.amount,
               CONVERT(p.payment_mode USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_mode,
               CONVERT(p.reference_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS reference_no,
               CONVERT(s.invoice_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
               CONVERT(c.name USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name
        FROM payments p
        JOIN sales s ON s.id = p.sale_id AND s.tenant_id = p.tenant_id
        JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
        WHERE p.tenant_id=%s AND p.payment_date >= %s AND p.payment_date <= %s
    """
    pos_sql = """
        SELECT ps.sale_date AS payment_date,
               pp.amount,
               CONVERT(pp.payment_mode USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_mode,
               CONVERT('' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS reference_no,
               CONVERT(ps.bill_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
               CONVERT(IFNULL(c.name, 'Walk-in') USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name
        FROM pos_payments pp
        JOIN pos_sales ps ON ps.id = pp.pos_sale_id AND ps.tenant_id = pp.tenant_id
        LEFT JOIN customers c ON c.id = ps.customer_id AND c.tenant_id = ps.tenant_id
        WHERE pp.tenant_id=%s AND ps.sale_date >= %s AND ps.sale_date <= %s
          AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
    """
    span = (tenant_id, from_date, to_date)
    return [(customer_sql, span), (pos_sql, span)]


def _payment_union(from_date, to_date):
    parts = _payment_parts(from_date, to_date)
    sql = " UNION ALL ".join(part for part, _params in parts)
    params = []
    for _part, part_params in parts:
        params.extend(part_params)
    return sql, params


def _receivables_sql():
    return """
        SELECT s.invoice_no, s.sale_date, c.name AS customer_name,
               s.total_amount, IFNULL(s.paid_amount,0) AS paid_amount,
               """ + sale_due_expr("s") + """ AS due,
               DATEDIFF(CURDATE(), s.sale_date) AS days_overdue,
               CASE
                 WHEN DATEDIFF(CURDATE(), s.sale_date) <= 30 THEN '0-30'
                 WHEN DATEDIFF(CURDATE(), s.sale_date) <= 60 THEN '31-60'
                 WHEN DATEDIFF(CURDATE(), s.sale_date) <= 90 THEN '61-90'
                 ELSE '90+'
               END AS bucket,
               IFNULL(IFNULL(NULLIF(TRIM(u.full_name), ''), u.username), '—') AS generated_by
        FROM sales s
        JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
        LEFT JOIN users u ON u.id = s.created_by AND u.tenant_id = s.tenant_id
        WHERE s.tenant_id=%s AND """ + open_receivable_sql("s") + """
    """


def _payables_sql():
    return """
        SELECT p.purchase_no, p.purchase_date, v.name AS vendor_name,
               p.total_amount, IFNULL(p.paid_amount,0) AS paid_amount,
               """ + document_due_expr("p") + """ AS due,
               DATEDIFF(CURDATE(), p.purchase_date) AS days_overdue,
               CASE
                 WHEN DATEDIFF(CURDATE(), p.purchase_date) <= 30 THEN '0-30'
                 WHEN DATEDIFF(CURDATE(), p.purchase_date) <= 60 THEN '31-60'
                 WHEN DATEDIFF(CURDATE(), p.purchase_date) <= 90 THEN '61-90'
                 ELSE '90+'
               END AS bucket
        FROM purchases p
        JOIN vendors v ON v.id = p.vendor_id AND v.tenant_id = p.tenant_id
        WHERE p.tenant_id=%s AND """ + open_payable_sql("p") + """
    """


def tax_summary(from_date, to_date):
    """Output tax from invoices and POS, input tax from purchases, grouped by rate."""
    tenant_id = tid()
    parts = (
        (
            """
            SELECT 'Output' AS side, 'Sales invoice' AS source,
                   ROUND(IFNULL(si.tax_rate, 0), 2) AS tax_rate,
                   IFNULL(SUM(ROUND(si.qty * si.price, 2)), 0) AS taxable,
                   IFNULL(SUM(ROUND(si.qty * si.price * IFNULL(si.tax_rate, 0) / 100, 2)), 0) AS tax_amount
            FROM sale_items si
            JOIN sales s ON s.id = si.sale_id AND s.tenant_id = si.tenant_id
            WHERE s.tenant_id=%s AND s.sale_status='Confirmed'
              AND s.sale_date >= %s AND s.sale_date <= %s
            GROUP BY ROUND(IFNULL(si.tax_rate, 0), 2)
            """,
            (tenant_id, from_date, to_date),
        ),
        (
            """
            SELECT 'Output' AS side, 'POS' AS source,
                   ROUND(IFNULL(psi.tax_rate, 0), 2) AS tax_rate,
                   IFNULL(SUM(ROUND(psi.qty * psi.price, 2)), 0) AS taxable,
                   IFNULL(SUM(ROUND(IFNULL(psi.line_gst, 0), 2)), 0) AS tax_amount
            FROM pos_sale_items psi
            JOIN pos_sales ps ON ps.id = psi.pos_sale_id AND ps.tenant_id = psi.tenant_id
            WHERE ps.tenant_id=%s
              AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
              AND ps.sale_date >= %s AND ps.sale_date <= %s
            GROUP BY ROUND(IFNULL(psi.tax_rate, 0), 2)
            """,
            (tenant_id, from_date, to_date),
        ),
        (
            """
            SELECT 'Input' AS side, 'Purchase' AS source,
                   ROUND(IFNULL(pi.tax_rate, 0), 2) AS tax_rate,
                   IFNULL(SUM(ROUND(pi.quantity * pi.price, 2)), 0) AS taxable,
                   IFNULL(SUM(ROUND(pi.quantity * pi.price * IFNULL(pi.tax_rate, 0) / 100, 2)), 0) AS tax_amount
            FROM purchase_items pi
            JOIN purchases p ON p.id = pi.purchase_id AND p.tenant_id = pi.tenant_id
            WHERE p.tenant_id=%s AND LOWER(p.status)='confirmed'
              AND p.purchase_date >= %s AND p.purchase_date <= %s
            GROUP BY ROUND(IFNULL(pi.tax_rate, 0), 2)
            """,
            (tenant_id, from_date, to_date),
        ),
        (
            """
            SELECT 'Input' AS side, 'Expense' AS source,
                   ROUND(IFNULL(el.tax_rate, 0), 2) AS tax_rate,
                   IFNULL(SUM(ROUND(el.amount, 2)), 0) AS taxable,
                   IFNULL(SUM(ROUND(el.line_gst, 2)), 0) AS tax_amount
            FROM expense_lines el
            JOIN expenses e ON e.id = el.expense_id AND e.tenant_id = el.tenant_id
            WHERE e.tenant_id=%s AND e.expense_date >= %s AND e.expense_date <= %s
            GROUP BY ROUND(IFNULL(el.tax_rate, 0), 2)
            """,
            (tenant_id, from_date, to_date),
        ),
        (
            """
            SELECT 'Output' AS side, 'Credit note' AS source,
                   ROUND(IFNULL(cn.tax_rate, 0), 2) AS tax_rate,
                   IFNULL(SUM(ROUND(0 - (cn.amount - cn.tax_amount), 2)), 0) AS taxable,
                   IFNULL(SUM(ROUND(0 - cn.tax_amount, 2)), 0) AS tax_amount
            FROM credit_notes cn
            WHERE cn.tenant_id=%s AND cn.credit_date >= %s AND cn.credit_date <= %s
            GROUP BY ROUND(IFNULL(cn.tax_rate, 0), 2)
            """,
            (tenant_id, from_date, to_date),
        ),
    )
    rows = []
    for sql, params in parts:
        for row in _fetch(sql, params):
            if row.get("tax_rate") is None and not row.get("taxable"):
                continue
            rows.append(row)
    rows.sort(key=lambda row: (row.get("side") or "", str(row.get("tax_rate")), row.get("source") or ""))
    return rows


def open_invoices_for_customer(customer_id):
    sql = _receivables_sql() + " AND s.customer_id=%s ORDER BY s.sale_date, s.invoice_no"
    return _fetch(sql, (tid(), int(customer_id)))


def open_bills_for_vendor(vendor_id):
    sql = _payables_sql() + " AND p.vendor_id=%s ORDER BY p.purchase_date, p.purchase_no"
    return _fetch(sql, (tid(), int(vendor_id)))


def _ordered(query, order_by, limit, offset):
    sql, params = query if isinstance(query, tuple) else (query, [])
    wrapped = "SELECT * FROM (" + sql + ") report_rows ORDER BY " + order_by
    params = list(params)
    if limit is not None:
        wrapped += " LIMIT %s OFFSET %s"
        params.extend([int(limit), int(offset)])
    return wrapped, params


def _count_parts(parts):
    total = 0
    for sql, params in parts:
        total += _count(sql, params)
    return total


def _count(sql, params):
    row = _fetch("SELECT COUNT(*) AS c FROM (" + sql + ") report_rows", params)
    return int(row[0]["c"]) if row else 0


def _fetch(sql, params):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _iter(sql, params):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        while True:
            batch = cur.fetchmany(200)
            if not batch:
                break
            for row in batch:
                yield row
    finally:
        cur.close()
        conn.close()
