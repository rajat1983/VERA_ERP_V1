from db import get_db_connection
from config.business_health_rules import BUSINESS_HEALTH, STATUS
from utils.product_validate import low_stock_predicate_sql
from utils.tenant import tid


def stock_health_deductions(on_hand_low, stockouts, product_count):
    """
    Partition catalog so Low Stock and Inventory do not score the same SKU twice.

    Low stock: 0 < qty <= reorder (still on hand).
    Inventory coverage: stockouts (qty <= 0) as a share of the catalog.
    """
    low_weight = BUSINESS_HEALTH["LOW_STOCK_WEIGHT"]
    inv_weight = BUSINESS_HEALTH["INVENTORY_WEIGHT"]
    on_hand_low = int(on_hand_low or 0)
    stockouts = int(stockouts or 0)
    product_count = int(product_count or 0)
    low_deduction = min(on_hand_low * 2, low_weight) if on_hand_low else 0
    if product_count == 0:
        inv_deduction = inv_weight
    else:
        inv_deduction = min(inv_weight, int(round(stockouts / product_count * inv_weight)))
    return low_deduction, inv_deduction, low_weight, inv_weight


class BusinessHealthService:
    """Snapshot health score using every configured BUSINESS_HEALTH weight."""

    @staticmethod
    def calculate(cur=None):
        own_connection = cur is None
        conn = None
        if own_connection:
            conn = get_db_connection()
            cur = conn.cursor()
        try:
            return BusinessHealthService._score(cur)
        finally:
            if own_connection:
                cur.close()
                conn.close()

    @staticmethod
    def _score(cur):
        tenant_id = tid()
        score = 100
        reasons = []
        factors = []

        cur.execute(
            """
            SELECT
                COUNT(*) AS products,
                IFNULL(SUM(IFNULL(stock_qty, 0) > 0 AND """ + low_stock_predicate_sql() + """), 0) AS on_hand_low,
                IFNULL(SUM(IFNULL(stock_qty, 0) <= 0), 0) AS stockouts
            FROM products
            WHERE tenant_id=%s
            """,
            (tenant_id,),
        )
        stock = cur.fetchone()
        product_count = int(stock["products"] or 0)
        on_hand_low = int(stock["on_hand_low"] or 0)
        stockouts = int(stock["stockouts"] or 0)
        low_deduction, inv_deduction, low_weight, inv_weight = stock_health_deductions(
            on_hand_low, stockouts, product_count
        )
        score -= low_deduction
        factors.append(
            {
                "key": "LOW_STOCK",
                "label": "Low stock",
                "weight": low_weight,
                "deduction": low_deduction,
                "detail": (
                    f"{on_hand_low} on-hand SKU(s) at or below reorder "
                    f"(excludes stockouts); 2 points each, capped at {low_weight}."
                ),
            }
        )
        if on_hand_low:
            reasons.append(
                {
                    "type": "warning",
                    "title": "Low Stock",
                    "message": f"{on_hand_low} products are still on hand but need replenishment.",
                }
            )

        cur.execute(
            """
            SELECT COUNT(*) AS total
            FROM sales
            WHERE tenant_id=%s
              AND payment_status IN ('Pending', 'Partial')
              AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled'
            """,
            (tenant_id,),
        )
        pending = int(cur.fetchone()["total"] or 0)
        pay_weight = BUSINESS_HEALTH["PENDING_PAYMENT_WEIGHT"]
        pay_deduction = min(pending * 3, pay_weight) if pending else 0
        score -= pay_deduction
        factors.append(
            {
                "key": "PENDING_PAYMENT",
                "label": "Receivables",
                "weight": pay_weight,
                "deduction": pay_deduction,
                "detail": (
                    f"{pending} open invoice(s); 3 points each, capped at {pay_weight}."
                ),
            }
        )
        if pending:
            reasons.append(
                {
                    "type": "danger",
                    "title": "Pending Payments",
                    "message": f"{pending} customer invoices still have a balance.",
                }
            )

        cur.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM sales
                  WHERE tenant_id=%s AND DATE(sale_date)=CURDATE()
                    AND IFNULL(sale_status, 'Confirmed') <> 'Cancelled')
                +
                (SELECT COUNT(*) FROM pos_sales
                  WHERE tenant_id=%s AND DATE(sale_date)=CURDATE())
                AS total
            """,
            (tenant_id, tenant_id),
        )
        today_sales = int(cur.fetchone()["total"] or 0)
        sales_weight = BUSINESS_HEALTH["SALES_ACTIVITY_WEIGHT"]
        sales_deduction = sales_weight if today_sales == 0 else 0
        score -= sales_deduction
        factors.append(
            {
                "key": "SALES_ACTIVITY",
                "label": "Sales activity",
                "weight": sales_weight,
                "deduction": sales_deduction,
                "detail": (
                    "Full weight deducted when no invoice or POS sale is recorded today."
                    if today_sales == 0
                    else f"{today_sales} sale(s) recorded today."
                ),
            }
        )
        if today_sales == 0:
            reasons.append(
                {
                    "type": "info",
                    "title": "Sales",
                    "message": "No sales recorded today.",
                }
            )

        cur.execute(
            """
            SELECT COUNT(*) AS total
            FROM purchases
            WHERE tenant_id=%s
              AND DATE(purchase_date)=CURDATE()
              AND LOWER(IFNULL(status, 'confirmed')) <> 'cancelled'
            """,
            (tenant_id,),
        )
        today_purchases = int(cur.fetchone()["total"] or 0)
        purchase_weight = BUSINESS_HEALTH["PURCHASE_ACTIVITY_WEIGHT"]
        purchase_deduction = purchase_weight if today_purchases == 0 else 0
        score -= purchase_deduction
        factors.append(
            {
                "key": "PURCHASE_ACTIVITY",
                "label": "Purchase activity",
                "weight": purchase_weight,
                "deduction": purchase_deduction,
                "detail": (
                    "Full weight deducted when no confirmed purchase is recorded today."
                    if today_purchases == 0
                    else f"{today_purchases} purchase(s) recorded today."
                ),
            }
        )
        if today_purchases == 0:
            reasons.append(
                {
                    "type": "info",
                    "title": "Purchases",
                    "message": "No purchases recorded today.",
                }
            )

        if product_count == 0:
            inv_detail = "No products on file; full inventory weight deducted."
        else:
            ratio = stockouts / product_count
            inv_detail = (
                f"{stockouts} of {product_count} SKUs are out of stock "
                f"({ratio:.0%}); deduction is that share of {inv_weight}. "
                "Stockouts are not also counted under Low stock."
            )
        score -= inv_deduction
        factors.append(
            {
                "key": "INVENTORY",
                "label": "Inventory coverage",
                "weight": inv_weight,
                "deduction": inv_deduction,
                "detail": inv_detail,
            }
        )
        if inv_deduction:
            reasons.append(
                {
                    "type": "warning",
                    "title": "Inventory",
                    "message": inv_detail,
                }
            )

        weight_total = sum(BUSINESS_HEALTH.values())
        score = max(int(score), 0)
        if score >= STATUS["EXCELLENT"]:
            status = "Excellent"
            color = "success"
        elif score >= STATUS["GOOD"]:
            status = "Good"
            color = "primary"
        elif score >= STATUS["AVERAGE"]:
            status = "Average"
            color = "warning"
        else:
            status = "Critical"
            color = "danger"

        return {
            "score": score,
            "status": status,
            "color": color,
            "reasons": reasons,
            "factors": factors,
            "weight_total": weight_total,
        }
