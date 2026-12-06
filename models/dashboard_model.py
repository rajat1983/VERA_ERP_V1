"""Tenant-scoped dashboard queries. Callers must pass a cursor and session tenant."""

from decimal import Decimal

from utils.product_validate import effective_stock_threshold_sql, low_stock_predicate_sql
from utils.tenant import tid


def _f(value):
    if value is None:
        return 0.0
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _date_between(column, start, end):
    return f"DATE({column}) >= %s AND DATE({column}) <= %s", [start, end]


class DashboardQueries:
    def __init__(self, cur, tenant_id=None):
        self.cur = cur
        self.tid = int(tenant_id if tenant_id is not None else tid())

    def _exec(self, sql, params):
        self.cur.execute(sql, params)
        return self.cur

    def range_totals(self, start, end):
        sales_sql = """
            SELECT IFNULL(SUM(total_amount), 0) AS total, COUNT(*) AS cnt
            FROM sales
            WHERE tenant_id=%s
              AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled'
              AND DATE(sale_date) >= %s AND DATE(sale_date) <= %s
        """
        pos_sql = """
            SELECT IFNULL(SUM(total_amount), 0) AS total, COUNT(*) AS cnt
            FROM pos_sales
            WHERE tenant_id=%s
              AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled'
              AND DATE(sale_date) >= %s AND DATE(sale_date) <= %s
        """
        purchase_sql = """
            SELECT IFNULL(SUM(total_amount), 0) AS total, COUNT(*) AS cnt
            FROM purchases
            WHERE tenant_id=%s
              AND LOWER(IFNULL(status, 'confirmed')) <> 'cancelled'
              AND DATE(purchase_date) >= %s AND DATE(purchase_date) <= %s
        """
        self._exec(sales_sql, (self.tid, start, end))
        sales = self.cur.fetchone()
        self._exec(pos_sql, (self.tid, start, end))
        pos = self.cur.fetchone()
        self._exec(purchase_sql, (self.tid, start, end))
        purchases = self.cur.fetchone()
        return {
            "invoice_sales": _f(sales["total"]),
            "invoice_count": int(sales["cnt"] or 0),
            "pos_sales": _f(pos["total"]),
            "pos_count": int(pos["cnt"] or 0),
            "sales": _f(sales["total"]) + _f(pos["total"]),
            "purchases": _f(purchases["total"]),
            "purchase_count": int(purchases["cnt"] or 0),
        }

    def snapshot_counts(self):
        self._exec("SELECT COUNT(*) AS total FROM products WHERE tenant_id=%s", (self.tid,))
        products = int(self.cur.fetchone()["total"] or 0)
        self._exec("SELECT COUNT(*) AS total FROM customers WHERE tenant_id=%s", (self.tid,))
        customers = int(self.cur.fetchone()["total"] or 0)
        self._exec("SELECT COUNT(*) AS total FROM vendors WHERE tenant_id=%s", (self.tid,))
        vendors = int(self.cur.fetchone()["total"] or 0)
        self._exec(
            """
            SELECT COUNT(*) AS total
            FROM products
            WHERE tenant_id=%s AND """
            + low_stock_predicate_sql(),
            (self.tid,),
        )
        low_stock = int(self.cur.fetchone()["total"] or 0)
        self._exec(
            """
            SELECT IFNULL(SUM(stock_qty * cost_price), 0) AS total
            FROM products
            WHERE tenant_id=%s
            """,
            (self.tid,),
        )
        inventory_value = _f(self.cur.fetchone()["total"])
        return {
            "products": products,
            "customers": customers,
            "vendors": vendors,
            "low_stock": low_stock,
            "inventory_value": inventory_value,
        }

    def gross_profit(self, start, end):
        sale_sql = """
            SELECT
                IFNULL(SUM(
                    (si.qty * si.price)
                    - CASE WHEN totals.doc_sub > 0
                        THEN (si.qty * si.price) / totals.doc_sub * IFNULL(s.discount_amount, 0)
                        ELSE 0 END
                    - si.qty * COALESCE(si.unit_cost, p.cost_price, 0)
                ), 0) AS profit,
                IFNULL(SUM(CASE WHEN IFNULL(si.unit_cost_origin, '') = 'captured' THEN 1 ELSE 0 END), 0) AS captured_lines,
                IFNULL(SUM(CASE WHEN IFNULL(si.unit_cost_origin, '') <> 'captured' THEN 1 ELSE 0 END), 0) AS estimated_lines
            FROM sale_items si
            INNER JOIN sales s
                ON s.id = si.sale_id AND s.tenant_id = si.tenant_id
            INNER JOIN products p
                ON p.id = si.product_id AND p.tenant_id = si.tenant_id
            INNER JOIN (
                SELECT sale_id, tenant_id, SUM(qty * price) AS doc_sub
                FROM sale_items
                WHERE tenant_id=%s
                GROUP BY sale_id, tenant_id
            ) totals ON totals.sale_id = s.id AND totals.tenant_id = s.tenant_id
            WHERE s.tenant_id=%s
              AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
              AND DATE(s.sale_date) >= %s AND DATE(s.sale_date) <= %s
        """
        pos_sql = """
            SELECT
                IFNULL(SUM(
                    (psi.qty * psi.price)
                    - CASE WHEN totals.doc_sub > 0
                        THEN (psi.qty * psi.price) / totals.doc_sub * IFNULL(ps.discount_amount, 0)
                        ELSE 0 END
                    - CASE WHEN psi.item_type = 'product'
                        THEN psi.qty * COALESCE(psi.unit_cost, p.cost_price, 0)
                        ELSE 0 END
                ), 0) AS profit,
                IFNULL(SUM(CASE
                    WHEN psi.item_type = 'product'
                     AND IFNULL(psi.unit_cost_origin, '') = 'captured' THEN 1 ELSE 0 END), 0) AS captured_lines,
                IFNULL(SUM(CASE
                    WHEN psi.item_type = 'product'
                     AND IFNULL(psi.unit_cost_origin, '') <> 'captured' THEN 1 ELSE 0 END), 0) AS estimated_lines
            FROM pos_sale_items psi
            INNER JOIN pos_sales ps
                ON ps.id = psi.pos_sale_id AND ps.tenant_id = psi.tenant_id
            LEFT JOIN products p
                ON p.id = psi.product_id AND p.tenant_id = psi.tenant_id
            INNER JOIN (
                SELECT pos_sale_id, tenant_id, SUM(qty * price) AS doc_sub
                FROM pos_sale_items
                WHERE tenant_id=%s
                GROUP BY pos_sale_id, tenant_id
            ) totals ON totals.pos_sale_id = ps.id AND totals.tenant_id = ps.tenant_id
            WHERE ps.tenant_id=%s
              AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
              AND DATE(ps.sale_date) >= %s AND DATE(ps.sale_date) <= %s
        """
        self._exec(sale_sql, (self.tid, self.tid, start, end))
        sale_row = self.cur.fetchone()
        self._exec(pos_sql, (self.tid, self.tid, start, end))
        pos_row = self.cur.fetchone()
        estimated = int(sale_row["estimated_lines"] or 0) + int(pos_row["estimated_lines"] or 0)
        captured = int(sale_row["captured_lines"] or 0) + int(pos_row["captured_lines"] or 0)
        return {
            "amount": _f(sale_row["profit"]) + _f(pos_row["profit"]),
            "quality": "estimated" if estimated else "verified",
            "estimated_lines": estimated,
            "captured_lines": captured,
        }

    def collections(self, start, end):
        self._exec(
            """
            SELECT IFNULL(SUM(p.amount), 0) AS total
            FROM payments p
            INNER JOIN sales s ON s.id = p.sale_id AND s.tenant_id = p.tenant_id
            WHERE p.tenant_id=%s
              AND p.payment_date >= %s AND p.payment_date <= %s
              AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
            """,
            (self.tid, start, end),
        )
        total = _f(self.cur.fetchone()["total"])
        self._exec(
            """
            SELECT IFNULL(SUM(pp.amount), 0) AS total
            FROM pos_payments pp
            INNER JOIN pos_sales ps
                ON ps.id = pp.pos_sale_id AND ps.tenant_id = pp.tenant_id
            WHERE pp.tenant_id=%s
              AND DATE(pp.created_at) >= %s AND DATE(pp.created_at) <= %s
              AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
            """,
            (self.tid, start, end),
        )
        total += _f(self.cur.fetchone()["total"])
        self._exec(
            """
            SELECT IFNULL(SUM(s.paid_amount), 0) AS total
            FROM sales s
            WHERE s.tenant_id=%s
              AND DATE(s.sale_date) >= %s AND DATE(s.sale_date) <= %s
              AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
              AND s.total_amount > 0
              AND (
                LOWER(IFNULL(s.payment_status, '')) = 'paid'
                OR IFNULL(s.paid_amount, 0) >= s.total_amount - 0.01
              )
              AND NOT EXISTS (
                SELECT 1 FROM payments p
                WHERE p.sale_id = s.id AND p.tenant_id = s.tenant_id
              )
            """,
            (self.tid, start, end),
        )
        total += _f(self.cur.fetchone()["total"])
        self._exec(
            """
            SELECT IFNULL(SUM(ps.paid_amount), 0) AS total
            FROM pos_sales ps
            WHERE ps.tenant_id=%s
              AND DATE(ps.sale_date) >= %s AND DATE(ps.sale_date) <= %s
              AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
              AND ps.total_amount > 0
              AND (
                LOWER(IFNULL(ps.payment_status, '')) = 'paid'
                OR IFNULL(ps.paid_amount, 0) >= ps.total_amount - 0.01
              )
              AND NOT EXISTS (
                SELECT 1 FROM pos_payments pp
                WHERE pp.pos_sale_id = ps.id AND pp.tenant_id = ps.tenant_id
              )
            """,
            (self.tid, start, end),
        )
        total += _f(self.cur.fetchone()["total"])
        return total

    def cancelled_document_totals(self, start, end):
        self._exec(
            """
            SELECT IFNULL(SUM(total_amount), 0) AS total, COUNT(*) AS cnt
            FROM sales
            WHERE tenant_id=%s
              AND sale_status = 'Cancelled'
              AND DATE(sale_date) >= %s AND DATE(sale_date) <= %s
            """,
            (self.tid, start, end),
        )
        sales = self.cur.fetchone()
        self._exec(
            """
            SELECT IFNULL(SUM(total_amount), 0) AS total, COUNT(*) AS cnt
            FROM pos_sales
            WHERE tenant_id=%s
              AND IFNULL(sale_status, 'Confirmed') = 'Cancelled'
              AND DATE(sale_date) >= %s AND DATE(sale_date) <= %s
            """,
            (self.tid, start, end),
        )
        pos = self.cur.fetchone()
        return {
            "invoice_amount": _f(sales["total"]),
            "invoice_count": int(sales["cnt"] or 0),
            "pos_amount": _f(pos["total"]),
            "pos_count": int(pos["cnt"] or 0),
            "amount": _f(sales["total"]) + _f(pos["total"]),
            "count": int(sales["cnt"] or 0) + int(pos["cnt"] or 0),
        }

    def payment_snapshot(self):
        self._exec(
            """
            SELECT
                COUNT(*) AS invoice_count,
                IFNULL(SUM(total_amount - IFNULL(paid_amount, 0)), 0) AS outstanding
            FROM sales
            WHERE tenant_id=%s AND sale_status = 'Confirmed'
              AND IFNULL(paid_amount, 0) < total_amount
            """,
            (self.tid,),
        )
        due = self.cur.fetchone()
        self._exec(
            """
            SELECT
                IFNULL(SUM(payment_status = 'Pending'), 0) AS pending,
                IFNULL(SUM(payment_status = 'Partial'), 0) AS partial,
                IFNULL(SUM(payment_status = 'Paid'), 0) AS paid
            FROM sales
            WHERE tenant_id=%s AND sale_status = 'Confirmed'
            """,
            (self.tid,),
        )
        status = self.cur.fetchone()
        self._exec(
            """
            SELECT
                COUNT(*) AS bill_count,
                IFNULL(SUM(total_amount - IFNULL(paid_amount, 0)), 0) AS outstanding
            FROM purchases
            WHERE tenant_id=%s
              AND LOWER(status) = 'confirmed'
              AND IFNULL(paid_amount, 0) < total_amount
            """,
            (self.tid,),
        )
        payables = self.cur.fetchone()
        return {
            "outstanding_amount": _f(due["outstanding"]),
            "outstanding_count": int(due["invoice_count"] or 0),
            "pending_count": int(status["pending"] or 0),
            "partial_count": int(status["partial"] or 0),
            "paid_count": int(status["paid"] or 0),
            "payables_outstanding": _f(payables["outstanding"]),
            "payables_count": int(payables["bill_count"] or 0),
        }

    def sales_by_date(self, start, end):
        self._exec(
            """
            SELECT date,
                   SUM(invoice_total) AS invoice_total,
                   SUM(pos_total) AS pos_total,
                   SUM(invoice_total + pos_total) AS total
            FROM (
                SELECT DATE(sale_date) AS date,
                       SUM(total_amount) AS invoice_total,
                       0 AS pos_total
                FROM sales
                WHERE tenant_id=%s
                  AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled'
                  AND DATE(sale_date) >= %s AND DATE(sale_date) <= %s
                GROUP BY DATE(sale_date)
                UNION ALL
                SELECT DATE(sale_date) AS date,
                       0 AS invoice_total,
                       SUM(total_amount) AS pos_total
                FROM pos_sales
                WHERE tenant_id=%s
                  AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled'
                  AND DATE(sale_date) >= %s AND DATE(sale_date) <= %s
                GROUP BY DATE(sale_date)
            ) combined
            GROUP BY date
            ORDER BY date ASC
            """,
            (self.tid, start, end, self.tid, start, end),
        )
        return [
            {
                "date": str(r["date"]),
                "invoice_total": _f(r["invoice_total"]),
                "pos_total": _f(r["pos_total"]),
                "total": _f(r["total"]),
            }
            for r in self.cur.fetchall()
        ]

    def collections_by_date(self, start, end):
        self._exec(
            """
            SELECT date, SUM(total) AS total
            FROM (
                SELECT p.payment_date AS date, SUM(p.amount) AS total
                FROM payments p
                INNER JOIN sales s ON s.id = p.sale_id AND s.tenant_id = p.tenant_id
                WHERE p.tenant_id=%s
                  AND p.payment_date >= %s AND p.payment_date <= %s
                  AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
                GROUP BY p.payment_date
                UNION ALL
                SELECT DATE(pp.created_at) AS date, SUM(pp.amount) AS total
                FROM pos_payments pp
                INNER JOIN pos_sales ps
                    ON ps.id = pp.pos_sale_id AND ps.tenant_id = pp.tenant_id
                WHERE pp.tenant_id=%s
                  AND DATE(pp.created_at) >= %s AND DATE(pp.created_at) <= %s
                  AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
                GROUP BY DATE(pp.created_at)
                UNION ALL
                SELECT DATE(s.sale_date) AS date, SUM(IFNULL(s.paid_amount, 0)) AS total
                FROM sales s
                WHERE s.tenant_id=%s
                  AND DATE(s.sale_date) >= %s AND DATE(s.sale_date) <= %s
                  AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
                  AND s.total_amount > 0
                  AND (
                    LOWER(IFNULL(s.payment_status, '')) = 'paid'
                    OR IFNULL(s.paid_amount, 0) >= s.total_amount - 0.01
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM payments p
                    WHERE p.sale_id = s.id AND p.tenant_id = s.tenant_id
                  )
                GROUP BY DATE(s.sale_date)
                UNION ALL
                SELECT DATE(ps.sale_date) AS date, SUM(IFNULL(ps.paid_amount, 0)) AS total
                FROM pos_sales ps
                WHERE ps.tenant_id=%s
                  AND DATE(ps.sale_date) >= %s AND DATE(ps.sale_date) <= %s
                  AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
                  AND ps.total_amount > 0
                  AND (
                    LOWER(IFNULL(ps.payment_status, '')) = 'paid'
                    OR IFNULL(ps.paid_amount, 0) >= ps.total_amount - 0.01
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM pos_payments pp
                    WHERE pp.pos_sale_id = ps.id AND pp.tenant_id = ps.tenant_id
                  )
                GROUP BY DATE(ps.sale_date)
            ) x
            GROUP BY date
            ORDER BY date ASC
            """,
            (self.tid, start, end, self.tid, start, end, self.tid, start, end, self.tid, start, end),
        )
        return [{"date": str(r["date"]), "total": _f(r["total"])} for r in self.cur.fetchall()]

    def top_products(self, start, end, limit=5):
        self._exec(
            """
            SELECT name, SUM(total_qty) AS total_qty, SUM(revenue) AS revenue
            FROM (
                SELECT p.id,
                       CONVERT(p.name USING utf8mb4) COLLATE utf8mb4_unicode_ci AS name,
                       i.qty AS total_qty,
                       (i.qty * i.price)
                         - CASE WHEN totals.doc_sub > 0
                             THEN (i.qty * i.price) / totals.doc_sub * IFNULL(s.discount_amount, 0)
                             ELSE 0 END AS revenue
                FROM sale_items i
                INNER JOIN products p ON p.id = i.product_id AND p.tenant_id = i.tenant_id
                INNER JOIN sales s ON s.id = i.sale_id AND s.tenant_id = i.tenant_id
                INNER JOIN (
                    SELECT sale_id, tenant_id, SUM(qty * price) AS doc_sub
                    FROM sale_items
                    WHERE tenant_id=%s
                    GROUP BY sale_id, tenant_id
                ) totals ON totals.sale_id = s.id AND totals.tenant_id = s.tenant_id
                WHERE i.tenant_id=%s
                  AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
                  AND DATE(s.sale_date) >= %s AND DATE(s.sale_date) <= %s
                UNION ALL
                SELECT p.id,
                       CONVERT(p.name USING utf8mb4) COLLATE utf8mb4_unicode_ci AS name,
                       psi.qty AS total_qty,
                       (psi.qty * psi.price)
                         - CASE WHEN totals.doc_sub > 0
                             THEN (psi.qty * psi.price) / totals.doc_sub * IFNULL(ps.discount_amount, 0)
                             ELSE 0 END AS revenue
                FROM pos_sale_items psi
                INNER JOIN products p ON p.id = psi.product_id AND p.tenant_id = psi.tenant_id
                INNER JOIN pos_sales ps ON ps.id = psi.pos_sale_id AND ps.tenant_id = psi.tenant_id
                INNER JOIN (
                    SELECT pos_sale_id, tenant_id, SUM(qty * price) AS doc_sub
                    FROM pos_sale_items
                    WHERE tenant_id=%s
                    GROUP BY pos_sale_id, tenant_id
                ) totals ON totals.pos_sale_id = ps.id AND totals.tenant_id = ps.tenant_id
                WHERE psi.tenant_id=%s AND psi.item_type='product'
                  AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
                  AND DATE(ps.sale_date) >= %s AND DATE(ps.sale_date) <= %s
            ) x
            GROUP BY id, name
            ORDER BY total_qty DESC
            LIMIT %s
            """,
            (self.tid, self.tid, start, end, self.tid, self.tid, start, end, limit),
        )
        return [
            {
                "name": r["name"],
                "total_qty": float(r["total_qty"] or 0),
                "revenue": _f(r["revenue"]),
            }
            for r in self.cur.fetchall()
        ]

    def top_customers(self, start, end, limit=5):
        self._exec(
            """
            SELECT c.name, SUM(s.total_amount) AS total_spent
            FROM sales s
            INNER JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
            WHERE s.tenant_id=%s
              AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
              AND DATE(s.sale_date) >= %s AND DATE(s.sale_date) <= %s
            GROUP BY c.id, c.name
            ORDER BY total_spent DESC
            LIMIT %s
            """,
            (self.tid, start, end, limit),
        )
        return [{"name": r["name"], "total_spent": _f(r["total_spent"])} for r in self.cur.fetchall()]

    def top_vendor(self, start, end):
        self._exec(
            """
            SELECT v.name, COUNT(*) AS total_purchase, IFNULL(SUM(p.total_amount), 0) AS amount
            FROM purchases p
            INNER JOIN vendors v ON v.id = p.vendor_id AND v.tenant_id = p.tenant_id
            WHERE p.tenant_id=%s
              AND LOWER(IFNULL(p.status, 'confirmed')) <> 'cancelled'
              AND DATE(p.purchase_date) >= %s AND DATE(p.purchase_date) <= %s
            GROUP BY v.id, v.name
            ORDER BY amount DESC
            LIMIT 1
            """,
            (self.tid, start, end),
        )
        return self.cur.fetchone()

    def recent_transactions(self, limit=10):
        self._exec(
            """
            (
                SELECT
                    sale_date AS trans_date,
                    CONVERT(invoice_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS number,
                    id AS record_id,
                    total_amount AS amount,
                    CONVERT('Sale' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS module
                FROM sales
                WHERE tenant_id=%s
                  AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled'
            )
            UNION ALL
            (
                SELECT
                    sale_date,
                    CONVERT(bill_no USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    id,
                    total_amount,
                    CONVERT('POS' USING utf8mb4) COLLATE utf8mb4_unicode_ci
                FROM pos_sales
                WHERE tenant_id=%s
                  AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled'
            )
            UNION ALL
            (
                SELECT
                    purchase_date,
                    CONVERT(IFNULL(vendor_invoice_no, purchase_no) USING utf8mb4) COLLATE utf8mb4_unicode_ci,
                    id,
                    total_amount,
                    CONVERT('Purchase' USING utf8mb4) COLLATE utf8mb4_unicode_ci
                FROM purchases
                WHERE tenant_id=%s
                  AND LOWER(IFNULL(status, 'confirmed')) <> 'cancelled'
            )
            ORDER BY trans_date DESC
            LIMIT %s
            """,
            (self.tid, self.tid, self.tid, limit),
        )
        return self.cur.fetchall()

    def low_stock_products(self, limit=12):
        self._exec(
            """
            SELECT id, name, stock_qty, """ + effective_stock_threshold_sql() + """ AS low_stock_threshold
            FROM products
            WHERE tenant_id=%s AND """ + low_stock_predicate_sql() + """
            ORDER BY stock_qty ASC
            LIMIT %s
            """,
            (self.tid, limit),
        )
        return self.cur.fetchall()

    def outstanding_invoices(self, limit=8):
        self._exec(
            """
            SELECT
                s.id,
                s.invoice_no,
                s.sale_date,
                s.total_amount,
                IFNULL(s.paid_amount, 0) AS paid_amount,
                s.payment_status,
                c.name AS customer_name
            FROM sales s
            INNER JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
            WHERE s.tenant_id=%s AND s.sale_status = 'Confirmed'
              AND IFNULL(s.paid_amount, 0) < s.total_amount
            ORDER BY s.sale_date ASC, s.id ASC
            LIMIT %s
            """,
            (self.tid, limit),
        )
        rows = []
        for r in self.cur.fetchall():
            total = _f(r["total_amount"])
            paid = _f(r["paid_amount"])
            rows.append(
                {
                    "id": r["id"],
                    "invoice_no": r["invoice_no"],
                    "sale_date": r["sale_date"],
                    "customer_name": r["customer_name"],
                    "total_amount": total,
                    "paid_amount": paid,
                    "due_amount": round(total - paid, 2),
                    "payment_status": r["payment_status"],
                }
            )
        return rows

    def outstanding_payables(self, limit=8):
        self._exec(
            """
            SELECT
                p.id,
                p.purchase_no,
                p.purchase_date,
                p.total_amount,
                IFNULL(p.paid_amount, 0) AS paid_amount,
                p.payment_status,
                v.name AS vendor_name
            FROM purchases p
            INNER JOIN vendors v ON v.id = p.vendor_id AND v.tenant_id = p.tenant_id
            WHERE p.tenant_id=%s
              AND LOWER(p.status) = 'confirmed'
              AND IFNULL(p.paid_amount, 0) < p.total_amount
            ORDER BY p.purchase_date ASC, p.id ASC
            LIMIT %s
            """,
            (self.tid, limit),
        )
        rows = []
        for r in self.cur.fetchall():
            total = _f(r["total_amount"])
            paid = _f(r["paid_amount"])
            rows.append(
                {
                    "id": r["id"],
                    "purchase_no": r["purchase_no"],
                    "purchase_date": r["purchase_date"],
                    "vendor_name": r["vendor_name"],
                    "total_amount": total,
                    "paid_amount": paid,
                    "due_amount": round(total - paid, 2),
                    "payment_status": r["payment_status"],
                }
            )
        return rows

    def recent_payments(self, limit=8):
        self._exec(
            """
            SELECT payment_date, amount, payment_mode, reference_no, invoice_no,
                   sale_id, pos_sale_id, customer_name, source
            FROM (
                SELECT
                    p.payment_date AS payment_date,
                    p.id AS sort_id,
                    p.amount AS amount,
                    CONVERT(p.payment_mode USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_mode,
                    CONVERT(IFNULL(p.reference_no, '') USING utf8mb4) COLLATE utf8mb4_unicode_ci AS reference_no,
                    CONVERT(s.invoice_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
                    s.id AS sale_id,
                    CAST(NULL AS SIGNED) AS pos_sale_id,
                    CONVERT(c.name USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name,
                    CONVERT('Sale' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS source
                FROM payments p
                INNER JOIN sales s ON s.id = p.sale_id AND s.tenant_id = p.tenant_id
                INNER JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
                WHERE p.tenant_id=%s
                  AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
                UNION ALL
                SELECT
                    DATE(pp.created_at) AS payment_date,
                    pp.id AS sort_id,
                    pp.amount AS amount,
                    CONVERT(pp.payment_mode USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_mode,
                    CONVERT('' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS reference_no,
                    CONVERT(ps.bill_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
                    CAST(NULL AS SIGNED) AS sale_id,
                    ps.id AS pos_sale_id,
                    CONVERT(IFNULL(c.name, 'Walk-in') USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name,
                    CONVERT('POS' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS source
                FROM pos_payments pp
                INNER JOIN pos_sales ps
                    ON ps.id = pp.pos_sale_id AND ps.tenant_id = pp.tenant_id
                LEFT JOIN customers c
                    ON c.id = ps.customer_id AND c.tenant_id = ps.tenant_id
                WHERE pp.tenant_id=%s
                  AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
                UNION ALL
                SELECT
                    DATE(s.sale_date) AS payment_date,
                    s.id AS sort_id,
                    IFNULL(s.paid_amount, s.total_amount) AS amount,
                    CONVERT('Completed' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_mode,
                    CONVERT('Payment completed' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS reference_no,
                    CONVERT(s.invoice_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
                    s.id AS sale_id,
                    CAST(NULL AS SIGNED) AS pos_sale_id,
                    CONVERT(c.name USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name,
                    CONVERT('Sale' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS source
                FROM sales s
                INNER JOIN customers c ON c.id = s.customer_id AND c.tenant_id = s.tenant_id
                WHERE s.tenant_id=%s
                  AND IFNULL(s.sale_status, 'Confirmed') <> 'Cancelled'
                  AND s.total_amount > 0
                  AND (
                    LOWER(IFNULL(s.payment_status, '')) = 'paid'
                    OR IFNULL(s.paid_amount, 0) >= s.total_amount - 0.01
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM payments p
                    WHERE p.sale_id = s.id AND p.tenant_id = s.tenant_id
                  )
                UNION ALL
                SELECT
                    DATE(ps.sale_date) AS payment_date,
                    ps.id AS sort_id,
                    IFNULL(ps.paid_amount, ps.total_amount) AS amount,
                    CONVERT(IFNULL(ps.payment_mode, 'Completed') USING utf8mb4) COLLATE utf8mb4_unicode_ci AS payment_mode,
                    CONVERT('Payment completed' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS reference_no,
                    CONVERT(ps.bill_no USING utf8mb4) COLLATE utf8mb4_unicode_ci AS invoice_no,
                    CAST(NULL AS SIGNED) AS sale_id,
                    ps.id AS pos_sale_id,
                    CONVERT(IFNULL(c.name, 'Walk-in') USING utf8mb4) COLLATE utf8mb4_unicode_ci AS customer_name,
                    CONVERT('POS' USING utf8mb4) COLLATE utf8mb4_unicode_ci AS source
                FROM pos_sales ps
                LEFT JOIN customers c
                    ON c.id = ps.customer_id AND c.tenant_id = ps.tenant_id
                WHERE ps.tenant_id=%s
                  AND IFNULL(ps.sale_status, 'Confirmed') <> 'Cancelled'
                  AND ps.total_amount > 0
                  AND (
                    LOWER(IFNULL(ps.payment_status, '')) = 'paid'
                    OR IFNULL(ps.paid_amount, 0) >= ps.total_amount - 0.01
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM pos_payments pp
                    WHERE pp.pos_sale_id = ps.id AND pp.tenant_id = ps.tenant_id
                  )
            ) x
            ORDER BY payment_date DESC, sort_id DESC
            LIMIT %s
            """,
            (self.tid, self.tid, self.tid, self.tid, limit),
        )
        return [
            {
                "payment_date": r["payment_date"],
                "amount": _f(r["amount"]),
                "payment_mode": r["payment_mode"],
                "reference_no": r["reference_no"],
                "invoice_no": r["invoice_no"],
                "sale_id": r["sale_id"],
                "pos_sale_id": r["pos_sale_id"],
                "customer_name": r["customer_name"],
                "source": r["source"],
            }
            for r in self.cur.fetchall()
        ]

    def alerts(self, low_stock, outstanding_count, payables_count):
        alerts = []
        if low_stock > 0:
            alerts.append(
                {
                    "type": "danger",
                    "endpoint": "inventory.low_stock",
                    "message": f"{low_stock} product{'s' if low_stock != 1 else ''} below reorder level",
                }
            )
        if outstanding_count > 0:
            alerts.append(
                {
                    "type": "warning",
                    "endpoint": "payment.list_payments",
                    "message": f"{outstanding_count} invoice{'s' if outstanding_count != 1 else ''} with unpaid balance",
                }
            )
        if payables_count > 0:
            alerts.append(
                {
                    "type": "info",
                    "endpoint": "purchase.list_purchases",
                    "message": f"{payables_count} vendor bill{'s' if payables_count != 1 else ''} still payable",
                }
            )
        return alerts
