import logging
from datetime import datetime

from db import get_db_connection
from models.dashboard_model import DashboardQueries
from services.dashboard.business_health_service import BusinessHealthService
from utils.dashboard_dates import resolve_date_scope
from utils.dashboard_finance import period_delta
from utils.tenant import tid

logger = logging.getLogger(__name__)


def _empty_payload(scope, error=None):
    zero_delta = period_delta(0, 0)
    return {
        "kpi": {
            "sales": 0.0,
            "invoice_sales": 0.0,
            "pos_sales": 0.0,
            "purchases": 0.0,
            "profit": 0.0,
            "profit_quality": "verified",
            "profit_estimated_lines": 0,
            "profit_captured_lines": 0,
            "collections": 0.0,
            "cancelled_sales_amount": 0.0,
            "cancelled_sales_count": 0,
            "cancelled_invoice_amount": 0.0,
            "cancelled_pos_amount": 0.0,
            "products": 0,
            "customers": 0,
            "vendors": 0,
            "low_stock": 0,
            "inventory_value": 0.0,
            "sales_delta": zero_delta,
            "purchase_delta": zero_delta,
            "profit_delta": zero_delta,
            "collections_delta": zero_delta,
            "cancelled_sales_delta": zero_delta,
        },
        "payments": {
            "outstanding_amount": 0.0,
            "outstanding_count": 0,
            "pending_count": 0,
            "partial_count": 0,
            "paid_count": 0,
            "payables_outstanding": 0.0,
            "payables_count": 0,
            "collected_in_range": 0.0,
        },
        "outstanding_invoices": [],
        "outstanding_payables": [],
        "recent_payments": [],
        "health": {
            "score": 0,
            "status": "Unavailable",
            "color": "secondary",
            "reasons": [],
            "factors": [],
            "weight_total": 0,
        },
        "insights": {"top_product": None, "top_customer": None, "top_vendor": None},
        "alerts": [],
        "low_stock_products": [],
        "recent_transactions": [],
        "payables_outstanding": 0.0,
        "sales_by_date": [],
        "collections_by_date": [],
        "top_products": [],
        "top_customers": [],
        "from_date": scope["from_date"],
        "to_date": scope["to_date"],
        "range_preset": scope["preset"],
        "date_warning": scope.get("warning"),
        "scope_days": scope["days"],
        "prev_from": scope["prev_from"],
        "prev_to": scope["prev_to"],
        "refreshed_at": datetime.now().strftime("%d-%b-%Y %H:%M"),
        "dashboard_error": error,
    }


class DashboardService:
    @staticmethod
    def load_dashboard(from_date=None, to_date=None, range_key=None):
        scope = resolve_date_scope(from_date, to_date, range_key)
        conn = None
        cur = None
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            q = DashboardQueries(cur, tid())
            start, end = scope["from_date"], scope["to_date"]
            prev_start, prev_end = scope["prev_from"], scope["prev_to"]

            current = q.range_totals(start, end)
            previous = q.range_totals(prev_start, prev_end)
            snapshot = q.snapshot_counts()
            profit = q.gross_profit(start, end)
            prev_profit = q.gross_profit(prev_start, prev_end)
            collections = q.collections(start, end)
            prev_collections = q.collections(prev_start, prev_end)
            cancelled = q.cancelled_document_totals(start, end)
            prev_cancelled = q.cancelled_document_totals(prev_start, prev_end)
            pay = q.payment_snapshot()
            top_products = q.top_products(start, end)
            top_customers = q.top_customers(start, end)
            top_vendor = q.top_vendor(start, end)
            outstanding_payables = q.outstanding_payables()
            health = BusinessHealthService.calculate(cur)

            kpi = {
                "sales": current["sales"],
                "invoice_sales": current["invoice_sales"],
                "pos_sales": current["pos_sales"],
                "invoice_count": current["invoice_count"],
                "pos_count": current["pos_count"],
                "purchases": current["purchases"],
                "purchase_count": current["purchase_count"],
                "profit": profit["amount"],
                "profit_quality": profit["quality"],
                "profit_estimated_lines": profit["estimated_lines"],
                "profit_captured_lines": profit["captured_lines"],
                "collections": collections,
                "cancelled_sales_amount": cancelled["amount"],
                "cancelled_sales_count": cancelled["count"],
                "cancelled_invoice_amount": cancelled["invoice_amount"],
                "cancelled_pos_amount": cancelled["pos_amount"],
                "products": snapshot["products"],
                "customers": snapshot["customers"],
                "vendors": snapshot["vendors"],
                "low_stock": snapshot["low_stock"],
                "inventory_value": snapshot["inventory_value"],
                "sales_delta": period_delta(current["sales"], previous["sales"]),
                "purchase_delta": period_delta(current["purchases"], previous["purchases"]),
                "profit_delta": period_delta(profit["amount"], prev_profit["amount"]),
                "collections_delta": period_delta(collections, prev_collections),
                "cancelled_sales_delta": period_delta(cancelled["amount"], prev_cancelled["amount"]),
            }
            payments = dict(pay)
            payments["collected_in_range"] = collections
            insights = {
                "top_product": top_products[0] if top_products else None,
                "top_customer": top_customers[0] if top_customers else None,
                "top_vendor": top_vendor,
            }
            return {
                "kpi": kpi,
                "payments": payments,
                "outstanding_invoices": q.outstanding_invoices(),
                "outstanding_payables": outstanding_payables,
                "recent_payments": q.recent_payments(),
                "health": health,
                "insights": insights,
                "alerts": q.alerts(
                    snapshot["low_stock"],
                    pay["outstanding_count"],
                    pay["payables_count"],
                ),
                "low_stock_products": q.low_stock_products(),
                "recent_transactions": q.recent_transactions(),
                "payables_outstanding": pay["payables_outstanding"],
                "sales_by_date": q.sales_by_date(start, end),
                "collections_by_date": q.collections_by_date(start, end),
                "top_products": top_products,
                "top_customers": top_customers,
                "from_date": start,
                "to_date": end,
                "range_preset": scope["preset"],
                "date_warning": scope.get("warning"),
                "scope_days": scope["days"],
                "prev_from": prev_start,
                "prev_to": prev_end,
                "refreshed_at": datetime.now().strftime("%d-%b-%Y %H:%M"),
                "dashboard_error": None,
            }
        except Exception:
            logger.exception("Dashboard load failed")
            return _empty_payload(scope, "Dashboard data could not be loaded. Try again shortly.")
        finally:
            if cur is not None:
                cur.close()
            if conn is not None:
                conn.close()
