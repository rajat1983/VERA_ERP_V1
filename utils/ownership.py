from utils.tenant import tid


def require_product(cur, product_id, for_update=True, require_active=False):
    sql = "SELECT * FROM products WHERE id=%s AND tenant_id=%s"
    if for_update:
        sql += " FOR UPDATE"
    cur.execute(sql, (product_id, tid()))
    row = cur.fetchone()
    if not row:
        raise ValueError("Product not found.")
    if require_active and str(row.get("status") or "active").strip().lower() != "active":
        raise ValueError("Inactive products cannot be added to a sale.")
    return row


def require_vendor(cur, vendor_id, for_update=True, require_active=False):
    sql = "SELECT id, status FROM vendors WHERE id=%s AND tenant_id=%s"
    if for_update:
        sql += " FOR UPDATE"
    cur.execute(sql, (vendor_id, tid()))
    row = cur.fetchone()
    if not row:
        raise ValueError("Vendor not found.")
    if require_active and str(row.get("status") or "").strip().lower() != "active":
        raise ValueError("Inactive vendor cannot be selected.")
    return row


def assert_purchase_vendor(cur, vendor_id, existing_vendor_id=None):
    """New purchases need an active vendor. Edit may keep the same inactive vendor."""
    same = existing_vendor_id is not None and int(vendor_id) == int(existing_vendor_id)
    return require_vendor(cur, vendor_id, require_active=not same)


def require_customer(cur, customer_id, for_update=False, require_active=False):
    sql = "SELECT * FROM customers WHERE id=%s AND tenant_id=%s"
    if for_update:
        sql += " FOR UPDATE"
    cur.execute(sql, (customer_id, tid()))
    row = cur.fetchone()
    if not row:
        raise ValueError("Customer not found.")
    if require_active:
        status = str(row.get("status") or "").strip().lower()
        if status not in ("active",):
            raise ValueError("Inactive customer cannot be selected.")
    return row


def bump_stock(cur, product_id, delta, allow_negative=False):
    tenant_id = tid()
    if delta >= 0:
        cur.execute(
            "UPDATE products SET stock_qty = stock_qty + %s WHERE id=%s AND tenant_id=%s",
            (delta, product_id, tenant_id),
        )
        if cur.rowcount == 0:
            raise ValueError("Product not found.")
        return
    qty = -delta
    if allow_negative:
        cur.execute(
            "UPDATE products SET stock_qty = stock_qty - %s WHERE id=%s AND tenant_id=%s",
            (qty, product_id, tenant_id),
        )
        if cur.rowcount == 0:
            raise ValueError("Product not found.")
        return
    cur.execute(
        """
        UPDATE products
        SET stock_qty = stock_qty - %s
        WHERE id=%s AND tenant_id=%s AND stock_qty >= %s
        """,
        (qty, product_id, tenant_id, qty),
    )
    if cur.rowcount == 0:
        raise ValueError("Cannot update stock for this product.")


def record_movement(cur, product_id, movement_type, quantity, reference_id, reference_type, remarks=None):
    cur.execute(
        """
        INSERT INTO stock_movements
            (tenant_id, product_id, movement_type, quantity, reference_id, reference_type, remarks)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (tid(), product_id, movement_type, quantity, reference_id, reference_type, remarks),
    )
