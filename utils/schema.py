import logging

from db import get_db_connection

_log = logging.getLogger("vera.schema")

VENDOR_CONTACT_UNIQUES = (
    ("phone", "uq_vendors_tenant_phone"),
    ("email", "uq_vendors_tenant_email"),
    ("gst_number", "uq_vendors_tenant_gst"),
)
PURCHASE_INVOICE_UNIQUE = (
    "uq_purchases_tenant_vendor_invoice",
    ("tenant_id", "vendor_id", "vendor_invoice_no"),
)


def _has_column(cur, table, column):
    cur.execute(
        """
        SELECT COUNT(*) AS c
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND COLUMN_NAME = %s
        """,
        (table, column),
    )
    return cur.fetchone()["c"] > 0


def _has_table(cur, table):
    cur.execute(
        """
        SELECT COUNT(*) AS c
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
        """,
        (table,),
    )
    return cur.fetchone()["c"] > 0


def _add_column(cur, table, column, ddl):
    if not _has_column(cur, table, column):
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def ensure_pos_sale_status(cur):
    """POS bills listed on /sales need a cancel status. Existing rows stay Confirmed."""
    if not _has_table(cur, "pos_sales"):
        return {"status": "no_table"}
    _add_column(
        cur,
        "pos_sales",
        "sale_status",
        "sale_status VARCHAR(20) NOT NULL DEFAULT 'Confirmed'",
    )
    return {"status": "ok"}


def ensure_customer_columns(cur):
    """Columns used by sales invoices and Quick Add Customer. Existing data is not rewritten."""
    if not _has_table(cur, "customers"):
        return {"status": "no_table"}
    _add_column(cur, "customers", "email", "email VARCHAR(120) DEFAULT NULL")
    _add_column(cur, "customers", "phone", "phone VARCHAR(20) DEFAULT NULL")
    _add_column(cur, "customers", "gst_no", "gst_no VARCHAR(32) DEFAULT NULL")
    _add_column(cur, "customers", "address", "address TEXT DEFAULT NULL")
    _add_column(cur, "customers", "city", "city VARCHAR(80) DEFAULT NULL")
    _add_column(cur, "customers", "state", "state VARCHAR(80) DEFAULT NULL")
    _add_column(cur, "customers", "pincode", "pincode VARCHAR(20) DEFAULT NULL")
    return {"status": "ok"}


def ensure_sale_item_snapshots(cur):
    """Add invoice-line snapshot columns. Existing values are never overwritten."""
    if not _has_table(cur, "sale_items"):
        return {"status": "no_table"}
    _add_column(cur, "sale_items", "product_name", "product_name VARCHAR(200) DEFAULT NULL")
    _add_column(
        cur,
        "sale_items",
        "product_description",
        "product_description TEXT DEFAULT NULL",
    )
    _add_column(cur, "sale_items", "hsn_code", "hsn_code VARCHAR(20) DEFAULT NULL")
    _add_column(cur, "sale_items", "unit", "unit VARCHAR(80) DEFAULT NULL")
    _add_column(cur, "sale_items", "tax_rate", "tax_rate DECIMAL(5,2) DEFAULT NULL")
    if _has_column(cur, "sale_items", "qty"):
        cur.execute("SHOW COLUMNS FROM sale_items LIKE 'qty'")
        qty_col = cur.fetchone() or {}
        qty_type = str(qty_col.get("Type") or qty_col.get("type") or "").lower()
        if qty_type.startswith("int") or qty_type.startswith("bigint") or qty_type.startswith("smallint"):
            cur.execute("ALTER TABLE sale_items MODIFY COLUMN qty DECIMAL(12,3) NOT NULL")
    return {"status": "ok"}


def _ensure_line_unit_cost(cur):
    """Historical product cost on sale lines for accurate gross profit."""
    if _has_table(cur, "sale_items"):
        _add_column(cur, "sale_items", "unit_cost", "unit_cost DECIMAL(12,4) DEFAULT NULL")
        _add_column(
            cur,
            "sale_items",
            "unit_cost_origin",
            "unit_cost_origin VARCHAR(20) DEFAULT NULL",
        )
        if _has_table(cur, "products") and _has_column(cur, "sale_items", "tenant_id"):
            cur.execute(
                """
                UPDATE sale_items
                SET unit_cost_origin = 'backfill'
                WHERE unit_cost IS NOT NULL
                  AND (unit_cost_origin IS NULL OR unit_cost_origin = '')
                """
            )
            cur.execute(
                """
                UPDATE sale_items si
                INNER JOIN products p
                    ON p.id = si.product_id AND p.tenant_id = si.tenant_id
                SET si.unit_cost = p.cost_price,
                    si.unit_cost_origin = 'backfill'
                WHERE si.unit_cost IS NULL
                """
            )
    if _has_table(cur, "pos_sale_items"):
        _add_column(cur, "pos_sale_items", "unit_cost", "unit_cost DECIMAL(12,4) DEFAULT NULL")
        _add_column(
            cur,
            "pos_sale_items",
            "unit_cost_origin",
            "unit_cost_origin VARCHAR(20) DEFAULT NULL",
        )
        if _has_table(cur, "products") and _has_column(cur, "pos_sale_items", "tenant_id"):
            cur.execute(
                """
                UPDATE pos_sale_items
                SET unit_cost_origin = 'backfill'
                WHERE unit_cost IS NOT NULL
                  AND (unit_cost_origin IS NULL OR unit_cost_origin = '')
                  AND item_type = 'product'
                """
            )
            cur.execute(
                """
                UPDATE pos_sale_items psi
                INNER JOIN products p
                    ON p.id = psi.product_id AND p.tenant_id = psi.tenant_id
                SET psi.unit_cost = p.cost_price,
                    psi.unit_cost_origin = 'backfill'
                WHERE psi.unit_cost IS NULL AND psi.item_type = 'product'
                """
            )


def _ensure_stock_qty_decimal(cur):
    """Keep product stock quantities as DECIMAL so fractional units are not truncated."""
    if not _has_table(cur, "products") or not _has_column(cur, "products", "stock_qty"):
        return
    cur.execute(
        """
        SELECT DATA_TYPE, NUMERIC_SCALE
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'products'
          AND COLUMN_NAME = 'stock_qty'
        """
    )
    col = cur.fetchone()
    if not col:
        return
    data_type = (col["DATA_TYPE"] or "").lower()
    scale = col.get("NUMERIC_SCALE")
    if data_type in ("decimal", "numeric") and int(scale or 0) >= 3:
        return
    cur.execute(
        "ALTER TABLE products MODIFY COLUMN stock_qty DECIMAL(12,3) NOT NULL DEFAULT 0"
    )


def _ensure_varchar(cur, table, column, length, default=None):
    """Widen ENUM/short VARCHAR so shop-defined values are not truncated (MySQL 1265)."""
    cur.execute(
        """
        SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE, COLUMN_DEFAULT
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND COLUMN_NAME = %s
        """,
        (table, column),
    )
    col = cur.fetchone()
    if not col:
        return
    data_type = (col["DATA_TYPE"] or "").lower()
    max_len = col["CHARACTER_MAXIMUM_LENGTH"]
    too_short = data_type == "enum" or (max_len is not None and int(max_len) < int(length))
    if not too_short:
        return
    nullable = "NULL" if col["IS_NULLABLE"] == "YES" else "NOT NULL"
    default_sql = ""
    chosen = default
    if chosen is None and col["COLUMN_DEFAULT"] is not None and data_type != "enum":
        chosen = col["COLUMN_DEFAULT"]
    if chosen is not None:
        default_sql = " DEFAULT '%s'" % str(chosen).replace("'", "''")
    cur.execute(
        f"ALTER TABLE `{table}` MODIFY COLUMN `{column}` VARCHAR({int(length)}) {nullable}{default_sql}"
    )


def _ensure_status_varchar(cur, table, column, default):
    """ENUM/short VARCHAR cannot store 'cancelled' (MySQL 1265)."""
    cur.execute(
        """
        SELECT DATA_TYPE, COLUMN_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE, COLUMN_DEFAULT
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND COLUMN_NAME = %s
        """,
        (table, column),
    )
    col = cur.fetchone()
    if not col:
        return
    data_type = (col["DATA_TYPE"] or "").lower()
    max_len = col["CHARACTER_MAXIMUM_LENGTH"]
    too_short = data_type == "enum" or (max_len is not None and int(max_len) < 20)
    if not too_short:
        return
    nullable = "NULL" if col["IS_NULLABLE"] == "YES" else "NOT NULL"
    if default not in ("confirmed", "Cancelled", "Pending"):
        default = "confirmed"
    cur.execute(
        f"ALTER TABLE `{table}` MODIFY COLUMN `{column}` VARCHAR(20) {nullable} DEFAULT '{default}'"
    )


def _ensure_roles_users(cur):
    if not _has_table(cur, "roles"):
        cur.execute(
            """
            CREATE TABLE roles (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(40) NOT NULL UNIQUE,
                description VARCHAR(255) DEFAULT NULL
            )
            """
        )
    for name, desc in (
        ("admin", "Full access including delete and administration"),
        ("manager", "Create and edit; no delete or cancel"),
        ("staff", "View all modules; add, edit, view and print sales"),
    ):
        cur.execute("SELECT id FROM roles WHERE name=%s", (name,))
        if not cur.fetchone():
            cur.execute("INSERT INTO roles (name, description) VALUES (%s, %s)", (name, desc))

    if not _has_table(cur, "users"):
        cur.execute(
            """
            CREATE TABLE users (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                username VARCHAR(80) NOT NULL UNIQUE,
                password_hash VARCHAR(255) NOT NULL,
                full_name VARCHAR(120) DEFAULT NULL,
                email VARCHAR(120) DEFAULT NULL,
                mobile VARCHAR(20) DEFAULT NULL,
                photo VARCHAR(255) DEFAULT NULL,
                role_id INT NOT NULL,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                status VARCHAR(20) NOT NULL DEFAULT 'active',
                activation_token VARCHAR(64) DEFAULT NULL,
                activation_expires DATETIME DEFAULT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
    else:
        _add_column(cur, "users", "is_active", "is_active TINYINT(1) NOT NULL DEFAULT 1")
        _add_column(cur, "users", "role_id", "role_id INT DEFAULT NULL")
        _add_column(cur, "users", "role", "role VARCHAR(20) DEFAULT NULL")
        _add_column(cur, "users", "full_name", "full_name VARCHAR(120) DEFAULT NULL")
        _add_column(cur, "users", "email", "email VARCHAR(120) DEFAULT NULL")
        _add_column(cur, "users", "mobile", "mobile VARCHAR(20) DEFAULT NULL")
        _add_column(cur, "users", "photo", "photo VARCHAR(255) DEFAULT NULL")
        cur.execute(
            """
            UPDATE users u
            JOIN roles r ON r.name = IFNULL(u.role, 'admin')
            SET u.role_id = r.id
            WHERE u.role_id IS NULL
            """
        )
        cur.execute("SELECT id FROM roles WHERE name='admin' LIMIT 1")
        admin_role = cur.fetchone()
        if admin_role:
            cur.execute("UPDATE users SET role_id=%s WHERE role_id IS NULL", (admin_role["id"],))

    _add_column(cur, "users", "full_name", "full_name VARCHAR(120) DEFAULT NULL")
    _add_column(cur, "users", "email", "email VARCHAR(120) DEFAULT NULL")
    _add_column(cur, "users", "mobile", "mobile VARCHAR(20) DEFAULT NULL")
    _add_column(cur, "users", "photo", "photo VARCHAR(255) DEFAULT NULL")
    _add_column(cur, "users", "status", "status VARCHAR(20) NOT NULL DEFAULT 'active'")
    _add_column(cur, "users", "activation_token", "activation_token VARCHAR(64) DEFAULT NULL")
    _add_column(cur, "users", "activation_expires", "activation_expires DATETIME DEFAULT NULL")
    cur.execute("UPDATE users SET status='active', is_active=1 WHERE status='approved'")
    cur.execute("UPDATE users SET status='active' WHERE status IS NULL OR status=''")


def ensure_schema():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if _has_table(cur, "sales"):
            _add_column(cur, "sales", "gst_amount", "gst_amount DECIMAL(12,2) NOT NULL DEFAULT 0")
            _add_column(cur, "sales", "discount_amount", "discount_amount DECIMAL(12,2) NOT NULL DEFAULT 0")
            _add_column(cur, "sales", "sale_status", "sale_status VARCHAR(20) NOT NULL DEFAULT 'Confirmed'")
            _add_column(cur, "sales", "payment_status", "payment_status VARCHAR(20) NOT NULL DEFAULT 'Pending'")
            _add_column(cur, "sales", "paid_amount", "paid_amount DECIMAL(12,2) NOT NULL DEFAULT 0")
            _add_column(cur, "sales", "created_by", "created_by INT DEFAULT NULL")
            _add_column(cur, "sales", "remarks", "remarks TEXT DEFAULT NULL")
            _ensure_status_varchar(cur, "sales", "sale_status", "Confirmed")
            _ensure_status_varchar(cur, "sales", "payment_status", "Pending")
        _ensure_line_unit_cost(cur)
        ensure_sale_item_snapshots(cur)
        ensure_customer_columns(cur)
        ensure_pos_sale_status(cur)

        if _has_table(cur, "purchases"):
            _add_column(cur, "purchases", "discount", "discount DECIMAL(10,2) NOT NULL DEFAULT 0")
            _add_column(cur, "purchases", "gst_amount", "gst_amount DECIMAL(12,2) NOT NULL DEFAULT 0")
            _add_column(cur, "purchases", "discount_amount", "discount_amount DECIMAL(12,2) NOT NULL DEFAULT 0")
            _add_column(cur, "purchases", "status", "status VARCHAR(20) NOT NULL DEFAULT 'confirmed'")
            _add_column(cur, "purchases", "vendor_invoice_no", "vendor_invoice_no VARCHAR(80) DEFAULT NULL")
            _add_column(cur, "purchases", "subtotal", "subtotal DECIMAL(12,2) NOT NULL DEFAULT 0")
            _ensure_status_varchar(cur, "purchases", "status", "confirmed")
            if _has_column(cur, "purchases", "invoice_no"):
                cur.execute(
                    """
                    UPDATE purchases
                    SET vendor_invoice_no = invoice_no
                    WHERE (vendor_invoice_no IS NULL OR TRIM(vendor_invoice_no) = '')
                      AND invoice_no IS NOT NULL AND TRIM(invoice_no) <> ''
                    """
                )
        if not _has_table(cur, "purchase_items"):
            cur.execute(
                """
                CREATE TABLE purchase_items (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    tenant_id INT NOT NULL,
                    purchase_id INT NOT NULL,
                    product_id INT NOT NULL,
                    quantity DECIMAL(12,3) NOT NULL DEFAULT 0,
                    price DECIMAL(12,2) NOT NULL DEFAULT 0,
                    line_total DECIMAL(12,2) NOT NULL DEFAULT 0,
                    tax_rate DECIMAL(5,2) NOT NULL DEFAULT 0,
                    mrp DECIMAL(12,2) DEFAULT NULL,
                    selling_price DECIMAL(12,2) DEFAULT NULL,
                    batch_no VARCHAR(80) DEFAULT NULL,
                    expiry_date DATE DEFAULT NULL,
                    KEY idx_purchase_items_parent (tenant_id, purchase_id)
                )
                """
            )
        if _has_table(cur, "purchase_items"):
            _add_column(cur, "purchase_items", "tax_rate", "tax_rate DECIMAL(5,2) NOT NULL DEFAULT 0")
            _add_column(cur, "purchase_items", "mrp", "mrp DECIMAL(12,2) DEFAULT NULL")
            _add_column(cur, "purchase_items", "selling_price", "selling_price DECIMAL(12,2) DEFAULT NULL")
            _add_column(cur, "purchase_items", "batch_no", "batch_no VARCHAR(80) DEFAULT NULL")
            _add_column(cur, "purchase_items", "expiry_date", "expiry_date DATE DEFAULT NULL")

        if _has_table(cur, "products"):
            _add_column(cur, "products", "tax_rate", "tax_rate DECIMAL(5,2) NOT NULL DEFAULT 0")
            _add_column(cur, "products", "hsn_code", "hsn_code VARCHAR(20) DEFAULT NULL")
            _add_column(cur, "products", "unit", "unit VARCHAR(80) DEFAULT 'pcs'")
            _add_column(cur, "products", "product_type", "product_type VARCHAR(80) DEFAULT 'finished_goods'")
            _ensure_varchar(cur, "products", "unit", 80, "pcs")
            _ensure_varchar(cur, "products", "product_type", 80, "finished_goods")
            _add_column(cur, "products", "category", "category VARCHAR(80) DEFAULT NULL")
            _add_column(cur, "products", "short_name", "short_name VARCHAR(80) DEFAULT NULL")
            _add_column(cur, "products", "brand", "brand VARCHAR(80) DEFAULT NULL")
            _add_column(cur, "products", "barcode", "barcode VARCHAR(80) DEFAULT NULL")
            _add_column(cur, "products", "mrp", "mrp DECIMAL(12,2) DEFAULT NULL")
            _add_column(cur, "products", "low_stock_threshold", "low_stock_threshold INT NOT NULL DEFAULT 0")
            _ensure_stock_qty_decimal(cur)
            _add_column(cur, "products", "description", "description TEXT")
            if _has_column(cur, "products", "notes"):
                cur.execute("ALTER TABLE products DROP COLUMN notes")
            _ensure_product_categories(cur)

        if _has_table(cur, "production_batches"):
            _add_column(cur, "production_batches", "status", "status VARCHAR(20) NOT NULL DEFAULT 'confirmed'")
            _ensure_status_varchar(cur, "production_batches", "status", "confirmed")

        if not _has_table(cur, "payments"):
            cur.execute(
                """
                CREATE TABLE payments (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    sale_id INT NOT NULL,
                    payment_date DATE NOT NULL,
                    amount DECIMAL(12,2) NOT NULL,
                    payment_mode VARCHAR(40) NOT NULL,
                    reference_no VARCHAR(80) DEFAULT NULL,
                    notes VARCHAR(255) DEFAULT NULL,
                    created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

        if not _has_table(cur, "audit_log"):
            cur.execute(
                """
                CREATE TABLE audit_log (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    user_id INT DEFAULT NULL,
                    username VARCHAR(80) DEFAULT NULL,
                    action VARCHAR(40) NOT NULL,
                    module VARCHAR(40) NOT NULL,
                    entity VARCHAR(40) DEFAULT NULL,
                    entity_id INT DEFAULT NULL,
                    detail VARCHAR(500) DEFAULT NULL,
                    ip VARCHAR(45) DEFAULT NULL,
                    created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

        if _has_table(cur, "purchases"):
            _add_column(cur, "purchases", "paid_amount", "paid_amount DECIMAL(12,2) NOT NULL DEFAULT 0")
            _add_column(cur, "purchases", "payment_status", "payment_status VARCHAR(20) NOT NULL DEFAULT 'Pending'")
            _ensure_status_varchar(cur, "purchases", "payment_status", "Pending")

        if _has_table(cur, "stock_movements"):
            _add_column(cur, "stock_movements", "remarks", "remarks VARCHAR(255) DEFAULT NULL")

        if not _has_table(cur, "vendor_payments"):
            cur.execute(
                """
                CREATE TABLE vendor_payments (
                    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    purchase_id INT NOT NULL,
                    payment_date DATE NOT NULL,
                    amount DECIMAL(12,2) NOT NULL,
                    payment_mode VARCHAR(40) NOT NULL,
                    reference_no VARCHAR(80) DEFAULT NULL,
                    notes VARCHAR(255) DEFAULT NULL,
                    created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

        _ensure_roles_users(cur)
        _ensure_pos(cur)
        _ensure_services(cur)
        _ensure_tenants(cur)
        _ensure_pos_checkout_requests(cur)
        _ensure_phase1_money(cur)
        _ensure_phase4(cur)
        _ensure_company(cur)
        _ensure_report_indexes(cur)
        _ensure_notifications(cur)
        backfill_exclusive_purchase_line_totals(cur)

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _seed_product_categories_from_products(cur):
    if not _has_table(cur, "products") or not _has_table(cur, "product_categories"):
        return
    if _has_column(cur, "product_categories", "tenant_id") and _has_column(cur, "products", "tenant_id"):
        cur.execute(
            """
            INSERT IGNORE INTO product_categories (tenant_id, name)
            SELECT DISTINCT p.tenant_id, TRIM(p.category)
            FROM products p
            WHERE p.category IS NOT NULL AND TRIM(p.category) <> ''
              AND p.tenant_id IS NOT NULL AND p.tenant_id <> 0
            """
        )
        return
    if not _has_column(cur, "product_categories", "tenant_id"):
        cur.execute(
            """
            INSERT IGNORE INTO product_categories (name)
            SELECT DISTINCT TRIM(category)
            FROM products
            WHERE category IS NOT NULL AND TRIM(category) <> ''
            """
        )


def _ensure_product_categories(cur):
    if not _has_table(cur, "product_categories"):
        cur.execute(
            """
            CREATE TABLE product_categories (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                name VARCHAR(80) NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_product_categories_tenant_name (tenant_id, name),
                KEY idx_product_categories_tenant (tenant_id)
            )
            """
        )
    # Skip tenant backfill while a leftover global UNIQUE(name) would block
    # a second shop from receiving the same category. Seeding runs again
    # from ensure_product_category_uniques after that index is dropped.
    if _has_column(cur, "product_categories", "tenant_id") and not _single_column_unique_index_names(
        cur, "product_categories", "name"
    ):
        _seed_product_categories_from_products(cur)


def _ensure_pos(cur):
    if not _has_table(cur, "pos_sessions"):
        cur.execute(
            """
            CREATE TABLE pos_sessions (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                user_id INT NOT NULL,
                business_date DATE NOT NULL,
                started_at DATETIME NOT NULL,
                ended_at DATETIME DEFAULT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'open',
                UNIQUE KEY uq_pos_session_user_day (user_id, business_date)
            )
            """
        )
    if not _has_table(cur, "pos_sales"):
        cur.execute(
            """
            CREATE TABLE pos_sales (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                bill_no VARCHAR(24) NOT NULL UNIQUE,
                session_id INT NOT NULL,
                customer_id INT DEFAULT NULL,
                sale_date DATE NOT NULL,
                subtotal DECIMAL(12,2) NOT NULL DEFAULT 0,
                discount_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
                gst_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
                total_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
                payment_mode VARCHAR(40) NOT NULL,
                paid_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
                payment_status VARCHAR(20) NOT NULL DEFAULT 'Paid',
                created_by INT DEFAULT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
    if not _has_table(cur, "pos_sale_items"):
        cur.execute(
            """
            CREATE TABLE pos_sale_items (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                pos_sale_id INT NOT NULL,
                product_id INT DEFAULT NULL,
                item_type VARCHAR(20) NOT NULL DEFAULT 'product',
                name VARCHAR(200) NOT NULL,
                qty DECIMAL(12,3) NOT NULL,
                price DECIMAL(12,2) NOT NULL,
                tax_rate DECIMAL(5,2) NOT NULL DEFAULT 0,
                line_total DECIMAL(12,2) NOT NULL,
                line_gst DECIMAL(12,2) NOT NULL DEFAULT 0,
                unit_cost DECIMAL(12,4) DEFAULT NULL
            )
            """
        )
    if not _has_table(cur, "pos_payments"):
        cur.execute(
            """
            CREATE TABLE pos_payments (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                pos_sale_id INT NOT NULL,
                payment_mode VARCHAR(40) NOT NULL,
                amount DECIMAL(12,2) NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


def _ensure_pos_checkout_requests(cur):
    """One checkout request can create only one POS bill per shop."""
    if not _has_table(cur, "pos_sales"):
        return
    _add_column(
        cur,
        "pos_sales",
        "checkout_request_id",
        "checkout_request_id VARCHAR(64) DEFAULT NULL",
    )
    if not _has_column(cur, "pos_sales", "tenant_id"):
        return
    if _index_exists(cur, "pos_sales", "uq_pos_sales_tenant_request"):
        return
    groups = _duplicate_group_rows(cur, "pos_sales", ("tenant_id", "checkout_request_id"))
    if groups:
        _log.warning(
            "Skipped uq_pos_sales_tenant_request because %s checkout request ids are already repeated",
            len(groups),
        )
        return
    _ensure_unique(cur, "pos_sales", "uq_pos_sales_tenant_request", ("tenant_id", "checkout_request_id"))


def _ensure_phase1_money(cur):
    """Idempotency keys, POS refunds, and day-close amounts."""
    if _has_table(cur, "sales") and _has_column(cur, "sales", "tenant_id"):
        _add_column(cur, "sales", "client_request_id", "client_request_id VARCHAR(64) DEFAULT NULL")
        if not _index_exists(cur, "sales", "uq_sales_tenant_request"):
            groups = _duplicate_group_rows(cur, "sales", ("tenant_id", "client_request_id"))
            if not groups:
                _ensure_unique(cur, "sales", "uq_sales_tenant_request", ("tenant_id", "client_request_id"))
    if _has_table(cur, "payments") and _has_column(cur, "payments", "tenant_id"):
        _add_column(cur, "payments", "client_request_id", "client_request_id VARCHAR(64) DEFAULT NULL")
        _add_column(cur, "payments", "reverses_payment_id", "reverses_payment_id INT DEFAULT NULL")
        if not _index_exists(cur, "payments", "uq_payments_tenant_request"):
            groups = _duplicate_group_rows(cur, "payments", ("tenant_id", "client_request_id"))
            if not groups:
                _ensure_unique(cur, "payments", "uq_payments_tenant_request", ("tenant_id", "client_request_id"))
    if _has_table(cur, "vendor_payments") and _has_column(cur, "vendor_payments", "tenant_id"):
        _add_column(cur, "vendor_payments", "client_request_id", "client_request_id VARCHAR(64) DEFAULT NULL")
        _add_column(
            cur,
            "vendor_payments",
            "reverses_payment_id",
            "reverses_payment_id INT DEFAULT NULL",
        )
        if not _index_exists(cur, "vendor_payments", "uq_vendor_payments_tenant_request"):
            groups = _duplicate_group_rows(cur, "vendor_payments", ("tenant_id", "client_request_id"))
            if not groups:
                _ensure_unique(
                    cur,
                    "vendor_payments",
                    "uq_vendor_payments_tenant_request",
                    ("tenant_id", "client_request_id"),
                )
    if _has_table(cur, "pos_sessions"):
        _add_column(cur, "pos_sessions", "opening_float", "opening_float DECIMAL(12,2) DEFAULT NULL")
        _add_column(cur, "pos_sessions", "counted_cash", "counted_cash DECIMAL(12,2) DEFAULT NULL")
        _add_column(cur, "pos_sessions", "expected_cash", "expected_cash DECIMAL(12,2) DEFAULT NULL")
        _add_column(cur, "pos_sessions", "variance_amount", "variance_amount DECIMAL(12,2) DEFAULT NULL")
    if not _has_table(cur, "pos_refunds"):
        cur.execute(
            """
            CREATE TABLE pos_refunds (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                pos_sale_id INT NOT NULL,
                amount DECIMAL(12,2) NOT NULL,
                client_request_id VARCHAR(64) DEFAULT NULL,
                created_by INT DEFAULT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_pos_refunds_sale (tenant_id, pos_sale_id),
                UNIQUE KEY uq_pos_refunds_request (tenant_id, client_request_id)
            )
            """
        )


def _ensure_services(cur):
    if not _has_table(cur, "services"):
        cur.execute(
            """
            CREATE TABLE services (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                name VARCHAR(160) NOT NULL,
                category VARCHAR(80) DEFAULT NULL,
                unit VARCHAR(40) NOT NULL DEFAULT 'page',
                price DECIMAL(12,2) NOT NULL DEFAULT 0,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uq_services_tenant_name (tenant_id, name),
                KEY idx_services_tenant (tenant_id)
            )
            """
        )
    if not _has_table(cur, "service_categories"):
        cur.execute(
            """
            CREATE TABLE service_categories (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                name VARCHAR(80) NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_service_categories_tenant_name (tenant_id, name),
                KEY idx_service_categories_tenant (tenant_id)
            )
            """
        )
    # Tenant-scoped seeding runs from ensure_service_uniques after any leftover
    # global UNIQUE(name) on service_categories is dropped.


def _ensure_phase4(cur):
    if not _has_table(cur, "expenses"):
        cur.execute(
            """
            CREATE TABLE expenses (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                expense_no VARCHAR(40) NOT NULL,
                expense_date DATE NOT NULL,
                paid_from VARCHAR(10) NOT NULL,
                notes VARCHAR(255) DEFAULT NULL,
                subtotal DECIMAL(12,2) NOT NULL,
                gst_amount DECIMAL(12,2) NOT NULL,
                total_amount DECIMAL(12,2) NOT NULL,
                created_by INT DEFAULT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_expenses_tenant_no (tenant_id, expense_no),
                KEY idx_expenses_tenant_date (tenant_id, expense_date)
            )
            """
        )
    if not _has_table(cur, "expense_lines"):
        cur.execute(
            """
            CREATE TABLE expense_lines (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                expense_id INT NOT NULL,
                description VARCHAR(200) NOT NULL,
                amount DECIMAL(12,2) NOT NULL,
                tax_rate DECIMAL(5,2) NOT NULL DEFAULT 0,
                line_gst DECIMAL(12,2) NOT NULL DEFAULT 0,
                line_total DECIMAL(12,2) NOT NULL,
                KEY idx_expense_lines_parent (tenant_id, expense_id)
            )
            """
        )
    if not _has_table(cur, "credit_notes"):
        cur.execute(
            """
            CREATE TABLE credit_notes (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                credit_no VARCHAR(40) NOT NULL,
                credit_date DATE NOT NULL,
                source_type VARCHAR(10) NOT NULL,
                source_id INT NOT NULL,
                amount DECIMAL(12,2) NOT NULL,
                tax_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
                tax_rate DECIMAL(5,2) NOT NULL DEFAULT 0,
                goods_returned TINYINT(1) NOT NULL DEFAULT 0,
                stock_restored TINYINT(1) NOT NULL DEFAULT 0,
                reason VARCHAR(255) DEFAULT NULL,
                client_request_id VARCHAR(64) DEFAULT NULL,
                created_by INT DEFAULT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_credit_notes_tenant_no (tenant_id, credit_no),
                UNIQUE KEY uq_credit_notes_tenant_request (tenant_id, client_request_id),
                KEY idx_credit_notes_source (tenant_id, source_type, source_id)
            )
            """
        )


def apply_tenant_id_mapping(cur, default_id=None):
    """Assign legacy rows to the canonical shop tenant, never a hardcoded id 1.

    Adds tenant_id as nullable, backfills NULL/0 (and leftover default 1 when
    tenant 1 does not exist), then sets NOT NULL DEFAULT <legacy tenant>.
    Raises if any row still points at a missing tenant.
    """
    if default_id is None:
        cur.execute("SELECT id FROM tenants WHERE shop_code=%s LIMIT 1", ("SHOP0001",))
        row = cur.fetchone()
        if not row:
            cur.execute("SELECT id FROM tenants ORDER BY id LIMIT 1")
            row = cur.fetchone()
        if not row:
            return None
        default_id = int(row["id"])
    else:
        default_id = int(default_id)

    cur.execute("SELECT id FROM tenants WHERE id=1 LIMIT 1")
    tenant_one_exists = cur.fetchone() is not None
    orphans = []

    for table in _TENANT_TABLES:
        if not _has_table(cur, table):
            continue
        if not _has_column(cur, table, "tenant_id"):
            cur.execute(f"ALTER TABLE `{table}` ADD COLUMN tenant_id INT NULL")
        cur.execute(
            f"UPDATE `{table}` SET tenant_id=%s WHERE tenant_id IS NULL OR tenant_id=0",
            (default_id,),
        )
        if not tenant_one_exists and default_id != 1:
            cur.execute(
                f"UPDATE `{table}` SET tenant_id=%s WHERE tenant_id=1",
                (default_id,),
            )
        cur.execute(
            f"""
            SELECT COUNT(*) AS c
            FROM `{table}` x
            LEFT JOIN tenants t ON t.id = x.tenant_id
            WHERE x.tenant_id IS NOT NULL AND t.id IS NULL
            """
        )
        count = int(cur.fetchone()["c"] or 0)
        if count:
            if table in _LOOKUP_TENANT_TABLES:
                cur.execute(
                    f"""
                    DELETE u FROM `{table}` u
                    LEFT JOIN tenants t ON t.id = u.tenant_id
                    WHERE t.id IS NULL
                    """
                )
            else:
                orphans.append((table, count))
                continue
        cur.execute(
            f"ALTER TABLE `{table}` MODIFY tenant_id INT NOT NULL DEFAULT {default_id}"
        )

    if _has_table(cur, "audit_log") and _has_column(cur, "audit_log", "tenant_id"):
        cur.execute(
            "UPDATE audit_log SET tenant_id=%s WHERE tenant_id IS NULL OR tenant_id=0",
            (default_id,),
        )

    if orphans:
        detail = ", ".join("%s=%s" % pair for pair in orphans)
        raise RuntimeError(
            "Orphan tenant_id values block isolation (%s). "
            "Map those rows to a real tenant before continuing." % detail
        )
    from utils.schema_versions import mark_applied, TENANT_ID_MAPPING

    mark_applied(
        cur,
        TENANT_ID_MAPPING,
        "Legacy rows mapped to tenant %s" % default_id,
    )
    return default_id


_TENANT_TABLES = (
    "users",
    "company",
    "products",
    "product_categories",
    "product_units",
    "product_types",
    "product_brands",
    "customers",
    "vendors",
    "services",
    "service_categories",
    "employees",
    "sales",
    "sale_items",
    "purchases",
    "purchase_items",
    "payments",
    "vendor_payments",
    "stock_movements",
    "production_batches",
    "production_materials",
    "product_recipes",
    "pos_sessions",
    "pos_sales",
    "pos_sale_items",
    "pos_payments",
    "expenses",
    "expense_lines",
    "credit_notes",
)

_LOOKUP_TENANT_TABLES = {
    "product_units",
    "product_types",
    "product_categories",
    "product_brands",
    "service_categories",
}


def _index_exists(cur, table, index_name):
    cur.execute(
        """
        SELECT COUNT(*) AS c
        FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND INDEX_NAME = %s
        """,
        (table, index_name),
    )
    return cur.fetchone()["c"] > 0


def _drop_index(cur, table, index_name):
    if _index_exists(cur, table, index_name):
        cur.execute(f"ALTER TABLE `{table}` DROP INDEX `{index_name}`")


def _indexes_on_column(cur, table, column):
    cur.execute(
        """
        SELECT DISTINCT INDEX_NAME, NON_UNIQUE
        FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = %s
          AND COLUMN_NAME = %s
        """,
        (table, column),
    )
    return cur.fetchall()


def _single_column_unique_index_names(cur, table, column):
    names = []
    if not _has_table(cur, table) or not _has_column(cur, table, column):
        return names
    for idx in _indexes_on_column(cur, table, column):
        if idx["NON_UNIQUE"] != 0 or idx["INDEX_NAME"] == "PRIMARY":
            continue
        cur.execute(
            """
            SELECT COUNT(DISTINCT COLUMN_NAME) AS c FROM information_schema.STATISTICS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s AND INDEX_NAME=%s
            """,
            (table, idx["INDEX_NAME"]),
        )
        if cur.fetchone()["c"] == 1:
            names.append(idx["INDEX_NAME"])
    return names


def _ensure_unique(cur, table, index_name, columns):
    if _index_exists(cur, table, index_name):
        return
    cols = ", ".join(f"`{c}`" for c in columns)
    cur.execute(f"ALTER TABLE `{table}` ADD UNIQUE KEY `{index_name}` ({cols})")


def _ensure_index(cur, table, index_name, columns):
    if _index_exists(cur, table, index_name):
        return
    cols = ", ".join(f"`{c}`" for c in columns)
    cur.execute(f"ALTER TABLE `{table}` ADD INDEX `{index_name}` ({cols})")


def _ensure_report_indexes(cur):
    """Composite indexes for tenant-scoped report date filters."""
    specs = (
        ("sales", "idx_sales_tenant_date", ("tenant_id", "sale_date")),
        ("pos_sales", "idx_pos_sales_tenant_date", ("tenant_id", "sale_date")),
        ("purchases", "idx_purchases_tenant_date", ("tenant_id", "purchase_date")),
        ("payments", "idx_payments_tenant_date", ("tenant_id", "payment_date")),
    )
    for table, index_name, columns in specs:
        if not _has_table(cur, table):
            continue
        if not all(_has_column(cur, table, column) for column in columns):
            continue
        _ensure_index(cur, table, index_name, columns)


def _ensure_company(cur):
    """Keep one company row per shop. Existing rows are not deleted or merged."""
    if not _has_table(cur, "company"):
        return
    for column, ddl in (
        ("company_name", "company_name VARCHAR(150) DEFAULT NULL"),
        ("address1", "address1 VARCHAR(255) DEFAULT NULL"),
        ("address2", "address2 VARCHAR(255) DEFAULT NULL"),
        ("city", "city VARCHAR(100) DEFAULT NULL"),
        ("state", "state VARCHAR(100) DEFAULT NULL"),
        ("pincode", "pincode VARCHAR(20) DEFAULT NULL"),
        ("gstin", "gstin VARCHAR(20) DEFAULT NULL"),
        ("phone", "phone VARCHAR(20) DEFAULT NULL"),
        ("email", "email VARCHAR(100) DEFAULT NULL"),
        ("product_prefix", "product_prefix VARCHAR(20) DEFAULT NULL"),
    ):
        _add_column(cur, "company", column, ddl)
    if _index_exists(cur, "company", "uq_company_tenant"):
        return
    if not _has_column(cur, "company", "tenant_id"):
        return
    groups = _duplicate_group_rows(cur, "company", ("tenant_id",))
    if groups:
        _log.warning(
            "Skipped uq_company_tenant because %s tenant_id values already have more than one company row",
            len(groups),
        )
        return
    _ensure_unique(cur, "company", "uq_company_tenant", ("tenant_id",))


def _ensure_tenants(cur):
    if not _has_table(cur, "tenants"):
        cur.execute(
            """
            CREATE TABLE tenants (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                shop_code VARCHAR(16) NOT NULL,
                name VARCHAR(160) NOT NULL,
                slug VARCHAR(80) NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'active',
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_tenants_shop_code (shop_code),
                UNIQUE KEY uq_tenants_slug (slug)
            )
            """
        )
    _add_column(cur, "tenants", "shop_type", "shop_type VARCHAR(40) NOT NULL DEFAULT 'general'")
    if not _has_table(cur, "platform_users"):
        cur.execute(
            """
            CREATE TABLE platform_users (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                email VARCHAR(120) NOT NULL,
                username VARCHAR(80) NOT NULL,
                password_hash VARCHAR(255) NOT NULL,
                full_name VARCHAR(120) DEFAULT NULL,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                session_version INT NOT NULL DEFAULT 1,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_platform_users_email (email),
                UNIQUE KEY uq_platform_users_username (username)
            )
            """
        )
    if _has_table(cur, "platform_users"):
        _add_column(
            cur,
            "platform_users",
            "session_version",
            "session_version INT NOT NULL DEFAULT 1",
        )
        _add_column(cur, "platform_users", "mobile", "mobile VARCHAR(20) DEFAULT NULL")

    cur.execute("SELECT id FROM tenants WHERE shop_code=%s", ("SHOP0001",))
    default = cur.fetchone()
    if not default:
        name = "VERA Shop"
        if _has_table(cur, "company"):
            cur.execute("SELECT company_name FROM company LIMIT 1")
            row = cur.fetchone()
            if row and (row.get("company_name") or "").strip():
                name = row["company_name"].strip()
        cur.execute(
            """
            INSERT INTO tenants (shop_code, name, slug, status)
            VALUES ('SHOP0001', %s, 'shop0001', 'active')
            """,
            (name,),
        )
        default_id = cur.lastrowid
    else:
        default_id = default["id"]

    from utils.schema_versions import TENANT_ID_MAPPING, ensure_versions_table, is_applied

    ensure_versions_table(cur)
    if not is_applied(cur, TENANT_ID_MAPPING):
        apply_tenant_id_mapping(cur, default_id)
    for table in _TENANT_TABLES:
        if not _has_table(cur, table):
            continue
        _ensure_index(cur, table, f"idx_{table}_tenant", ("tenant_id",))

    if _has_table(cur, "audit_log"):
        _add_column(cur, "audit_log", "tenant_id", "tenant_id INT DEFAULT NULL")
        _add_column(cur, "audit_log", "actor_type", "actor_type VARCHAR(20) NOT NULL DEFAULT 'shop'")
        cur.execute("UPDATE audit_log SET tenant_id=%s WHERE tenant_id IS NULL", (default_id,))
        _ensure_index(cur, "audit_log", "idx_audit_log_tenant", ("tenant_id",))

    if _has_table(cur, "users"):
        for idx in _indexes_on_column(cur, "users", "username"):
            if idx["NON_UNIQUE"] == 0 and idx["INDEX_NAME"] != "uq_users_tenant_username":
                cur.execute(
                    """
                    SELECT COUNT(*) AS c FROM information_schema.STATISTICS
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='users' AND INDEX_NAME=%s
                    """,
                    (idx["INDEX_NAME"],),
                )
                if cur.fetchone()["c"] == 1:
                    _drop_index(cur, "users", idx["INDEX_NAME"])
        for idx in _indexes_on_column(cur, "users", "email"):
            if idx["NON_UNIQUE"] == 0 and idx["INDEX_NAME"] not in (
                "uq_users_tenant_email",
                "PRIMARY",
            ):
                cur.execute(
                    """
                    SELECT COUNT(DISTINCT COLUMN_NAME) AS c FROM information_schema.STATISTICS
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='users' AND INDEX_NAME=%s
                    """,
                    (idx["INDEX_NAME"],),
                )
                if cur.fetchone()["c"] == 1:
                    _drop_index(cur, "users", idx["INDEX_NAME"])
        _ensure_unique(cur, "users", "uq_users_tenant_username", ("tenant_id", "username"))

    if _has_table(cur, "products"):
        _drop_single_column_uniques(cur, "products", "sku", {"uq_products_tenant_sku"})
        if _has_column(cur, "products", "barcode"):
            cur.execute("UPDATE products SET barcode=NULL WHERE barcode=''")
        _ensure_unique_if_clean(cur, "products", "uq_products_tenant_sku", ("tenant_id", "sku"))

    if _has_table(cur, "customers"):
        for idx in _indexes_on_column(cur, "customers", "customer_code"):
            if idx["NON_UNIQUE"] == 0 and idx["INDEX_NAME"] not in (
                "uq_customers_tenant_code",
                "PRIMARY",
            ):
                cur.execute(
                    """
                    SELECT COUNT(DISTINCT COLUMN_NAME) AS c FROM information_schema.STATISTICS
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='customers' AND INDEX_NAME=%s
                    """,
                    (idx["INDEX_NAME"],),
                )
                if cur.fetchone()["c"] == 1:
                    _drop_index(cur, "customers", idx["INDEX_NAME"])
        _ensure_unique(cur, "customers", "uq_customers_tenant_code", ("tenant_id", "customer_code"))

    if _has_table(cur, "vendors"):
        for idx in _indexes_on_column(cur, "vendors", "vendor_code"):
            if idx["NON_UNIQUE"] == 0 and idx["INDEX_NAME"] not in (
                "uq_vendors_tenant_code",
                "PRIMARY",
            ):
                cur.execute(
                    """
                    SELECT COUNT(DISTINCT COLUMN_NAME) AS c FROM information_schema.STATISTICS
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME='vendors' AND INDEX_NAME=%s
                    """,
                    (idx["INDEX_NAME"],),
                )
                if cur.fetchone()["c"] == 1:
                    _drop_index(cur, "vendors", idx["INDEX_NAME"])
        _ensure_unique(cur, "vendors", "uq_vendors_tenant_code", ("tenant_id", "vendor_code"))
        if _has_column(cur, "vendors", "email"):
            cur.execute("UPDATE vendors SET email=NULL WHERE email=''")
        if _has_column(cur, "vendors", "gst_number"):
            cur.execute("UPDATE vendors SET gst_number=NULL WHERE gst_number=''")
        if _has_column(cur, "vendors", "phone"):
            cur.execute("UPDATE vendors SET phone=NULL WHERE phone=''")
        ensure_vendor_contact_uniques(cur)
        # NULL default so existing rows are not backfilled with "now".
        _add_column(cur, "vendors", "created_at", "created_at TIMESTAMP NULL DEFAULT NULL")
        _add_column(cur, "vendors", "updated_at", "updated_at TIMESTAMP NULL DEFAULT NULL")

    _ensure_safe_tenant_uniques(cur)
    _ensure_product_lookups(cur)
    _ensure_billing(cur)


def _duplicate_group_rows(cur, table, columns):
    """Return duplicate groups that would violate a UNIQUE index.

    MariaDB UNIQUE indexes allow multiple NULLs, but GROUP BY treats NULLs as
    equal. Rows with a NULL in any indexed column are excluded so empty
    barcodes do not block `uq_products_tenant_barcode`. Non-empty duplicates
    are still counted.
    """
    cols = ", ".join(f"`{c}`" for c in columns)
    not_null = " AND ".join(f"`{c}` IS NOT NULL" for c in columns)
    cur.execute(
        f"""
        SELECT {cols}, COUNT(*) AS n
        FROM `{table}`
        WHERE {not_null}
        GROUP BY {cols}
        HAVING n > 1
        """
    )
    return list(cur.fetchall() or [])


def _duplicate_groups(cur, table, columns):
    return len(_duplicate_group_rows(cur, table, columns))


def _ensure_unique_if_clean(cur, table, index_name, columns, on_duplicates=None):
    if _index_exists(cur, table, index_name):
        return True
    if not _has_table(cur, table):
        return False
    for col in columns:
        if not _has_column(cur, table, col):
            return False
    groups = _duplicate_group_rows(cur, table, columns)
    if groups:
        if on_duplicates:
            on_duplicates(table, index_name, columns, groups)
        return False
    _ensure_unique(cur, table, index_name, columns)
    return True


def vendor_contact_unique_status(cur):
    """Report whether each tenant-scoped vendor contact unique index is present."""
    report = []
    if not _has_table(cur, "vendors"):
        return report
    for column, index_name in VENDOR_CONTACT_UNIQUES:
        present = _has_column(cur, "vendors", column) and _index_exists(cur, "vendors", index_name)
        dups = []
        if _has_column(cur, "vendors", column):
            dups = _duplicate_group_rows(cur, "vendors", ("tenant_id", column))
        if present:
            status = "present"
        elif dups:
            status = "blocked_by_duplicates"
        else:
            status = "missing"
        report.append(
            {
                "column": column,
                "index_name": index_name,
                "index_present": bool(present),
                "status": status,
                "duplicates": dups,
            }
        )
    return report


def _log_lookup_duplicates(table, index_name, columns, groups):
    field = columns[-1] if columns else "name"
    for group in groups:
        _log.warning(
            "Skipping unique index %s on %s: tenant_id=%s %s=%s count=%s. "
            "Resolve duplicates manually, then re-run schema ensure. "
            "Existing rows were not deleted or merged.",
            index_name,
            table,
            group.get("tenant_id"),
            field,
            group.get(field),
            group.get("n"),
        )


def _product_category_duplicate_groups(cur):
    groups = _duplicate_group_rows(cur, "product_categories", ("tenant_id", "name"))
    detailed = []
    for group in groups:
        cur.execute(
            """
            SELECT id FROM product_categories
            WHERE tenant_id=%s AND name=%s
            ORDER BY id
            """,
            (group["tenant_id"], group["name"]),
        )
        item = dict(group)
        item["ids"] = [row["id"] for row in cur.fetchall()]
        detailed.append(item)
        _log.warning(
            "product_categories duplicate tenant_id=%s name=%s count=%s ids=%s. "
            "Rows were not deleted or merged.",
            item.get("tenant_id"),
            item.get("name"),
            item.get("n"),
            item["ids"],
        )
    return detailed


def ensure_product_category_uniques(cur):
    """Create tenant-scoped category uniqueness; never drop global UNIQUE(name) first.

    Duplicate (tenant_id, name) groups are reported and left untouched.
    """
    report = {
        "index_name": "uq_product_categories_tenant_name",
        "index_present": False,
        "status": "missing",
        "duplicates": [],
    }
    if not _has_table(cur, "product_categories"):
        return report
    if not _has_column(cur, "product_categories", "tenant_id"):
        report["status"] = "waiting_for_tenant_id"
        return report
    report["duplicates"] = _product_category_duplicate_groups(cur)
    created = _ensure_unique_if_clean(
        cur,
        "product_categories",
        "uq_product_categories_tenant_name",
        ("tenant_id", "name"),
        on_duplicates=_log_lookup_duplicates,
    )
    present = _index_exists(cur, "product_categories", "uq_product_categories_tenant_name")
    report["index_present"] = bool(present)
    if present:
        report["status"] = "present"
        _drop_single_column_uniques(
            cur,
            "product_categories",
            "name",
            {"uq_product_categories_tenant_name"},
        )
        _seed_product_categories_from_products(cur)
    elif report["duplicates"]:
        report["status"] = "blocked_by_duplicates"
    elif not created:
        report["status"] = "missing"
    return report


def _ci_name_duplicate_groups(cur, table):
    """Duplicate (tenant_id, LOWER(name)) groups. Never delete or merge rows."""
    if not _has_table(cur, table) or not _has_column(cur, table, "tenant_id") or not _has_column(
        cur, table, "name"
    ):
        return []
    cur.execute(
        f"""
        SELECT tenant_id, LOWER(name) AS lname, COUNT(*) AS n
        FROM `{table}`
        WHERE name IS NOT NULL AND TRIM(name) <> ''
        GROUP BY tenant_id, LOWER(name)
        HAVING n > 1
        """
    )
    groups = list(cur.fetchall() or [])
    detailed = []
    for group in groups:
        cur.execute(
            f"""
            SELECT id, name FROM `{table}`
            WHERE tenant_id=%s AND LOWER(name)=%s
            ORDER BY id
            """,
            (group["tenant_id"], group["lname"]),
        )
        rows = cur.fetchall() or []
        item = dict(group)
        item["name"] = rows[0]["name"] if rows else group["lname"]
        item["ids"] = [row["id"] for row in rows]
        detailed.append(item)
        _log.warning(
            "%s duplicate tenant_id=%s name=%s count=%s ids=%s. "
            "Rows were not deleted or merged.",
            table,
            item.get("tenant_id"),
            item.get("name"),
            item.get("n"),
            item["ids"],
        )
    return detailed


def _seed_service_categories_from_services(cur):
    if not _has_table(cur, "services") or not _has_table(cur, "service_categories"):
        return
    if _has_column(cur, "service_categories", "tenant_id") and _has_column(cur, "services", "tenant_id"):
        if _single_column_unique_index_names(cur, "service_categories", "name"):
            return
        cur.execute(
            """
            INSERT IGNORE INTO service_categories (tenant_id, name)
            SELECT DISTINCT s.tenant_id, TRIM(s.category)
            FROM services s
            WHERE s.category IS NOT NULL AND TRIM(s.category) <> ''
              AND s.tenant_id IS NOT NULL AND s.tenant_id <> 0
            """
        )


def ensure_service_uniques(cur):
    """Tenant-scoped service and category uniqueness. Idempotent; never merge rows."""
    report = {
        "services": {
            "index_name": "uq_services_tenant_name",
            "index_present": False,
            "status": "missing",
            "duplicates": [],
        },
        "service_categories": {
            "index_name": "uq_service_categories_tenant_name",
            "index_present": False,
            "status": "missing",
            "duplicates": [],
        },
    }
    for table, key in (("services", "services"), ("service_categories", "service_categories")):
        info = report[key]
        if not _has_table(cur, table):
            continue
        if not _has_column(cur, table, "tenant_id"):
            info["status"] = "waiting_for_tenant_id"
            continue
        info["duplicates"] = _ci_name_duplicate_groups(cur, table)
        if info["duplicates"]:
            info["status"] = "blocked_by_duplicates"
            continue
        created = _ensure_unique_if_clean(
            cur,
            table,
            info["index_name"],
            ("tenant_id", "name"),
            on_duplicates=_log_lookup_duplicates,
        )
        present = _index_exists(cur, table, info["index_name"])
        info["index_present"] = bool(present)
        if present:
            info["status"] = "present"
            if table == "service_categories":
                _drop_single_column_uniques(
                    cur,
                    "service_categories",
                    "name",
                    {"uq_service_categories_tenant_name"},
                )
                _seed_service_categories_from_services(cur)
        elif not created:
            info["status"] = "missing"
    return report


def ensure_purchase_invoice_uniques(cur):
    """Tenant-scoped vendor invoice uniqueness. Never delete or merge duplicates."""
    index_name, columns = PURCHASE_INVOICE_UNIQUE
    report = {
        "index_name": index_name,
        "index_present": False,
        "status": "missing",
        "duplicates": [],
    }
    if not _has_table(cur, "purchases"):
        return report
    for col in columns:
        if not _has_column(cur, "purchases", col):
            report["status"] = "waiting_for_columns"
            return report
    report["duplicates"] = _duplicate_group_rows(cur, "purchases", columns)
    created = _ensure_unique_if_clean(
        cur,
        "purchases",
        index_name,
        columns,
        on_duplicates=_log_lookup_duplicates,
    )
    present = _index_exists(cur, "purchases", index_name)
    report["index_present"] = bool(present)
    if present:
        report["status"] = "present"
    elif report["duplicates"]:
        report["status"] = "blocked_by_duplicates"
    elif not created:
        report["status"] = "missing"
    return report


def _log_purchase_line_backfill_ids(label, refs):
    if not refs:
        return
    chunk_size = 50
    for start in range(0, len(refs), chunk_size):
        chunk = refs[start:start + chunk_size]
        _log.info("Purchase line_total GST backfill %s: %s", label, ",".join(chunk))


def backfill_exclusive_purchase_line_totals(cur):
    """Rewrite purchase_items.line_total only when it is NULL or GST-exclusive.

    Header subtotal / GST / discount / grand total are never changed. Rows whose
    stored line_total is already GST-inclusive, or matches neither exclusive nor
    inclusive, are left untouched. Safe to run repeatedly.
    """
    report = {
        "status": "skipped",
        "scanned": 0,
        "updated": 0,
        "skipped_already_inclusive": 0,
        "skipped_other": 0,
        "updated_ids": [],
        "skipped_other_ids": [],
        "updated_refs": [],
        "skipped_other_refs": [],
    }
    if not _has_table(cur, "purchase_items"):
        report["status"] = "no_table"
        return report
    for column in ("id", "tenant_id", "purchase_id", "quantity", "price", "tax_rate", "line_total"):
        if not _has_column(cur, "purchase_items", column):
            report["status"] = "waiting_for_columns"
            return report

    from models.purchase_model import classify_purchase_line_total
    from utils.totals import purchase_inclusive_line_total

    cur.execute(
        """
        SELECT id, tenant_id, purchase_id, quantity, price, tax_rate, line_total
        FROM purchase_items
        """
    )
    rows = cur.fetchall() or []
    report["scanned"] = len(rows)
    for row in rows:
        classified = classify_purchase_line_total(
            row.get("quantity"),
            row.get("price"),
            row.get("tax_rate"),
            row.get("line_total"),
        )
        ref = "%s:%s:%s" % (row.get("tenant_id"), row.get("purchase_id"), row["id"])
        if classified["source"] == "stored_inclusive":
            report["skipped_already_inclusive"] += 1
            continue
        if classified["source"] in ("stored_exclusive", "calculated_from_null"):
            inclusive = purchase_inclusive_line_total(
                row["quantity"], row["price"], row.get("tax_rate")
            )
            cur.execute(
                "UPDATE purchase_items SET line_total=%s WHERE id=%s AND tenant_id=%s AND line_total<=>%s",
                (inclusive, row["id"], row.get("tenant_id"), row.get("line_total")),
            )
            if cur.rowcount:
                report["updated"] += 1
                report["updated_ids"].append(row["id"])
                report["updated_refs"].append(ref)
            continue
        report["skipped_other"] += 1
        report["skipped_other_ids"].append(row["id"])
        report["skipped_other_refs"].append(ref)
    report["status"] = "ok"
    _log.info(
        "Purchase line_total GST backfill scanned=%s updated=%s already_inclusive=%s skipped_other=%s",
        report["scanned"],
        report["updated"],
        report["skipped_already_inclusive"],
        report["skipped_other"],
    )
    _log_purchase_line_backfill_ids("updated tenant_id:purchase_id:item_id", report["updated_refs"])
    _log_purchase_line_backfill_ids(
        "skipped_other tenant_id:purchase_id:item_id",
        report["skipped_other_refs"],
    )
    return report


def purchase_invoice_uniques_ready(cur):
    if not _has_table(cur, "purchases"):
        return False
    return _index_exists(cur, "purchases", PURCHASE_INVOICE_UNIQUE[0])


def vendor_contact_uniques_ready(cur):
    rows = vendor_contact_unique_status(cur)
    return bool(rows) and all(row["index_present"] for row in rows)


def ensure_vendor_contact_uniques(cur):
    """Create tenant-scoped vendor unique indexes when data is clean.

    Duplicate rows are never deleted or merged. Missing indexes are reported
    so callers do not assume uniqueness protection is in place.
    """
    def _log_duplicates(table, index_name, columns, groups):
        for group in groups:
            field = columns[-1]
            _log.warning(
                "Skipping unique index %s on %s: tenant_id=%s field=%s value=%s count=%s. "
                "Resolve duplicates manually, then re-run schema ensure.",
                index_name,
                table,
                group.get("tenant_id"),
                field,
                group.get(field),
                group.get("n"),
            )

    report = []
    if not _has_table(cur, "vendors"):
        return report
    for column, index_name in VENDOR_CONTACT_UNIQUES:
        if not _has_column(cur, "vendors", column):
            continue
        created = _ensure_unique_if_clean(
            cur,
            "vendors",
            index_name,
            ("tenant_id", column),
            on_duplicates=_log_duplicates,
        )
        dups = _duplicate_group_rows(cur, "vendors", ("tenant_id", column))
        present = _index_exists(cur, "vendors", index_name)
        if present:
            status = "present"
        elif dups:
            status = "blocked_by_duplicates"
        else:
            status = "missing"
        report.append(
            {
                "column": column,
                "index_name": index_name,
                "index_present": bool(present),
                "created": bool(created and present),
                "status": status,
                "duplicates": dups,
            }
        )
    return report


def _drop_single_column_uniques(cur, table, column, keep):
    if not _has_table(cur, table) or not _has_column(cur, table, column):
        return
    for idx in _indexes_on_column(cur, table, column):
        if idx["NON_UNIQUE"] != 0:
            continue
        if idx["INDEX_NAME"] in keep or idx["INDEX_NAME"] == "PRIMARY":
            continue
        cur.execute(
            """
            SELECT COUNT(DISTINCT COLUMN_NAME) AS c FROM information_schema.STATISTICS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME=%s AND INDEX_NAME=%s
            """,
            (table, idx["INDEX_NAME"]),
        )
        if cur.fetchone()["c"] == 1:
            _drop_index(cur, table, idx["INDEX_NAME"])


def _ensure_safe_tenant_uniques(cur):
    pairs = (
        ("sales", "invoice_no", "uq_sales_tenant_invoice"),
        ("purchases", "purchase_no", "uq_purchases_tenant_no"),
        ("pos_sales", "bill_no", "uq_pos_sales_tenant_bill"),
        ("users", "email", "uq_users_tenant_email"),
        ("products", "barcode", "uq_products_tenant_barcode"),
    )
    for table, column, index_name in pairs:
        _drop_single_column_uniques(cur, table, column, {index_name})
        _ensure_unique_if_clean(cur, table, index_name, ("tenant_id", column))
    if _has_table(cur, "purchase_items"):
        _ensure_index(cur, "purchase_items", "idx_purchase_items_parent", ("tenant_id", "purchase_id"))
    if _has_table(cur, "sale_items"):
        _ensure_index(cur, "sale_items", "idx_sale_items_parent", ("tenant_id", "sale_id"))
    if _has_table(cur, "stock_movements"):
        _ensure_index(
            cur, "stock_movements", "idx_stock_movements_ref", ("tenant_id", "reference_type", "reference_id")
        )
    if _has_table(cur, "pos_sessions") and _has_column(cur, "pos_sessions", "tenant_id"):
        if _ensure_unique_if_clean(
            cur,
            "pos_sessions",
            "uq_pos_sessions_tenant_user_day",
            ("tenant_id", "user_id", "business_date"),
        ):
            _drop_index(cur, "pos_sessions", "uq_pos_session_user_day")
    ensure_product_category_uniques(cur)
    ensure_service_uniques(cur)
    ensure_purchase_invoice_uniques(cur)


def _ensure_product_lookups(cur):
    if not _has_table(cur, "product_units"):
        cur.execute(
            """
            CREATE TABLE product_units (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                name VARCHAR(80) NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_product_units_tenant_name (tenant_id, name),
                KEY idx_product_units_tenant (tenant_id)
            )
            """
        )
    if not _has_table(cur, "product_types"):
        cur.execute(
            """
            CREATE TABLE product_types (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                name VARCHAR(80) NOT NULL,
                code VARCHAR(40) NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_product_types_tenant_name (tenant_id, name),
                UNIQUE KEY uq_product_types_tenant_code (tenant_id, code),
                KEY idx_product_types_tenant (tenant_id)
            )
            """
        )
    if not _has_table(cur, "tenants"):
        return
    default_units = ("pcs", "pack", "box", "kg", "ltr", "dozen", "set")
    default_types = (
        ("finished_goods", "Finished goods"),
        ("raw_material", "Raw material"),
        ("service", "Service"),
    )
    cur.execute("SELECT id FROM tenants")
    tenant_ids = [row["id"] for row in cur.fetchall()]
    for tenant_id in tenant_ids:
        for name in default_units:
            cur.execute(
                "INSERT IGNORE INTO product_units (tenant_id, name) VALUES (%s, %s)",
                (tenant_id, name),
            )
        for code, name in default_types:
            cur.execute(
                """
                INSERT IGNORE INTO product_types (tenant_id, name, code)
                VALUES (%s, %s, %s)
                """,
                (tenant_id, name, code),
            )
    if _has_table(cur, "products"):
        cur.execute(
            """
            INSERT IGNORE INTO product_units (tenant_id, name)
            SELECT DISTINCT tenant_id, TRIM(unit)
            FROM products
            WHERE unit IS NOT NULL AND TRIM(unit) <> ''
            """
        )
        cur.execute(
            """
            INSERT IGNORE INTO product_types (tenant_id, name, code)
            SELECT DISTINCT tenant_id, TRIM(product_type), TRIM(product_type)
            FROM products
            WHERE product_type IS NOT NULL AND TRIM(product_type) <> ''
            """
        )
    if not _has_table(cur, "product_brands"):
        cur.execute(
            """
            CREATE TABLE product_brands (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                name VARCHAR(80) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_product_brands_tenant_name (tenant_id, name),
                KEY idx_product_brands_tenant (tenant_id)
            )
            """
        )
    if _has_table(cur, "product_brands") and _has_table(cur, "products"):
        cur.execute(
            """
            INSERT IGNORE INTO product_brands (tenant_id, name)
            SELECT DISTINCT tenant_id, TRIM(brand)
            FROM products
            WHERE brand IS NOT NULL AND TRIM(brand) <> ''
            """
        )


def _ensure_billing(cur):
    if not _has_table(cur, "subscription_plans"):
        cur.execute(
            """
            CREATE TABLE subscription_plans (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                code VARCHAR(16) NOT NULL,
                name VARCHAR(80) NOT NULL,
                duration_days INT NOT NULL,
                price_paise INT NOT NULL DEFAULT 0,
                gst_rate DECIMAL(5,2) NOT NULL DEFAULT 18.00,
                max_users INT NOT NULL DEFAULT 5,
                allow_pos TINYINT(1) NOT NULL DEFAULT 1,
                allow_production TINYINT(1) NOT NULL DEFAULT 1,
                allow_services TINYINT(1) NOT NULL DEFAULT 1,
                extra_user_price_paise INT NOT NULL DEFAULT 0,
                is_public TINYINT(1) NOT NULL DEFAULT 1,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_plans_code (code)
            )
            """
        )
    _add_column(cur, "subscription_plans", "allow_pos", "allow_pos TINYINT(1) NOT NULL DEFAULT 1")
    _add_column(cur, "subscription_plans", "allow_production", "allow_production TINYINT(1) NOT NULL DEFAULT 1")
    _add_column(cur, "subscription_plans", "allow_services", "allow_services TINYINT(1) NOT NULL DEFAULT 1")
    _add_column(
        cur,
        "subscription_plans",
        "extra_user_price_paise",
        "extra_user_price_paise INT NOT NULL DEFAULT 0",
    )
    if not _has_table(cur, "subscriptions"):
        cur.execute(
            """
            CREATE TABLE subscriptions (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                plan_id INT NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                starts_on DATE DEFAULT NULL,
                ends_on DATE DEFAULT NULL,
                grace_days INT NOT NULL DEFAULT 7,
                extra_users INT NOT NULL DEFAULT 0,
                extra_user_price_paise INT DEFAULT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_subscriptions_tenant (tenant_id),
                KEY idx_subscriptions_status_ends (status, ends_on)
            )
            """
        )
    if _has_table(cur, "subscriptions"):
        _add_column(
            cur,
            "subscriptions",
            "extra_users",
            "extra_users INT NOT NULL DEFAULT 0",
        )
        _add_column(
            cur,
            "subscriptions",
            "extra_user_price_paise",
            "extra_user_price_paise INT DEFAULT NULL",
        )
        _add_column(cur, "subscriptions", "purchased_max_users", "purchased_max_users INT DEFAULT NULL")
        _add_column(cur, "subscriptions", "purchased_duration_days", "purchased_duration_days INT DEFAULT NULL")
        _add_column(cur, "subscriptions", "purchased_price_paise", "purchased_price_paise INT DEFAULT NULL")
        _add_column(
            cur,
            "subscriptions",
            "purchased_gst_rate",
            "purchased_gst_rate DECIMAL(5,2) DEFAULT NULL",
        )
        _add_column(
            cur,
            "subscriptions",
            "purchased_extra_user_price_paise",
            "purchased_extra_user_price_paise INT DEFAULT NULL",
        )
        _add_column(cur, "subscriptions", "purchased_allow_pos", "purchased_allow_pos TINYINT(1) DEFAULT NULL")
        _add_column(
            cur,
            "subscriptions",
            "purchased_allow_production",
            "purchased_allow_production TINYINT(1) DEFAULT NULL",
        )
        _add_column(
            cur,
            "subscriptions",
            "purchased_allow_services",
            "purchased_allow_services TINYINT(1) DEFAULT NULL",
        )
        from models.subscription_model import backfill_purchased_terms_on_cursor

        backfill_purchased_terms_on_cursor(cur)
    if not _has_table(cur, "subscription_events"):
        cur.execute(
            """
            CREATE TABLE subscription_events (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                subscription_id INT DEFAULT NULL,
                event_type VARCHAR(40) NOT NULL,
                notes VARCHAR(255) DEFAULT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                KEY idx_sub_events_tenant (tenant_id)
            )
            """
        )
    if _has_table(cur, "subscription_events"):
        _add_column(
            cur,
            "subscription_events",
            "payment_ref",
            "payment_ref VARCHAR(80) DEFAULT NULL",
        )
        if not _index_exists(cur, "subscription_events", "idx_sub_events_payment_ref"):
            cur.execute(
                "CREATE INDEX idx_sub_events_payment_ref ON subscription_events (tenant_id, payment_ref)"
            )
    if not _has_table(cur, "platform_settings"):
        cur.execute(
            """
            CREATE TABLE platform_settings (
                setting_key VARCHAR(80) NOT NULL PRIMARY KEY,
                setting_value VARCHAR(768) NOT NULL
            )
            """
        )
    if _has_table(cur, "platform_settings"):
        cur.execute(
            """
            SELECT CHARACTER_MAXIMUM_LENGTH AS n
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME='platform_settings'
              AND COLUMN_NAME='setting_value'
            """
        )
        col = cur.fetchone()
        if col and int(col["n"] or 0) < 768:
            cur.execute("ALTER TABLE platform_settings MODIFY setting_value VARCHAR(768) NOT NULL")
    cur.execute(
        "INSERT IGNORE INTO platform_settings (setting_key, setting_value) VALUES ('default_grace_days', '7')"
    )
    for key, value in (
        ("razorpay_key_id", ""),
        ("razorpay_key_secret", ""),
        ("razorpay_webhook_secret", ""),
        ("platform_gstin", ""),
        ("support_email", "support@vera-erp.local"),
    ):
        cur.execute(
            "INSERT IGNORE INTO platform_settings (setting_key, setting_value) VALUES (%s, %s)",
            (key, value),
        )
    if _has_table(cur, "platform_settings"):
        from models.platform_settings_model import migrate_plaintext_secrets_on_cursor

        migrate_plaintext_secrets_on_cursor(cur)
    if not _has_table(cur, "platform_invoices"):
        cur.execute(
            """
            CREATE TABLE platform_invoices (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                invoice_no VARCHAR(32) NOT NULL,
                plan_id INT NOT NULL,
                amount_ex_paise INT NOT NULL,
                gst_paise INT NOT NULL,
                total_paise INT NOT NULL,
                gst_rate DECIMAL(5,2) NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_platform_invoices_no (invoice_no),
                KEY idx_platform_invoices_tenant (tenant_id)
            )
            """
        )
    if not _has_table(cur, "platform_orders"):
        cur.execute(
            """
            CREATE TABLE platform_orders (
                gateway_order_id VARCHAR(80) NOT NULL PRIMARY KEY,
                tenant_id INT NOT NULL,
                plan_id INT NOT NULL,
                amount_ex_paise INT NOT NULL,
                gst_paise INT NOT NULL,
                total_paise INT NOT NULL,
                gst_rate DECIMAL(5,2) NOT NULL,
                duration_days INT NOT NULL,
                max_users INT NOT NULL,
                extra_user_price_paise INT NOT NULL DEFAULT 0,
                allow_pos TINYINT(1) NOT NULL DEFAULT 1,
                allow_production TINYINT(1) NOT NULL DEFAULT 1,
                allow_services TINYINT(1) NOT NULL DEFAULT 1,
                plan_name VARCHAR(80) NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                KEY idx_platform_orders_tenant (tenant_id)
            )
            """
        )
    if not _has_table(cur, "platform_payments"):
        cur.execute(
            """
            CREATE TABLE platform_payments (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                tenant_id INT NOT NULL,
                invoice_id INT DEFAULT NULL,
                gateway VARCHAR(20) NOT NULL DEFAULT 'razorpay',
                gateway_order_id VARCHAR(80) DEFAULT NULL,
                gateway_payment_id VARCHAR(80) DEFAULT NULL,
                amount_paise INT NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'captured',
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_platform_payments_gateway_id (gateway_payment_id),
                KEY idx_platform_payments_tenant (tenant_id)
            )
            """
        )
    if _has_table(cur, "platform_payments"):
        _add_column(
            cur,
            "platform_payments",
            "subscription_applied",
            "subscription_applied TINYINT(1) NOT NULL DEFAULT 1",
        )
    seeds = (
        ("Q3", "3 months", 90, 300000),
        ("Q6", "6 months", 180, 540000),
        ("Q9", "9 months", 270, 720000),
        ("Q12", "12 months", 365, 900000),
    )
    for code, name, days, paise in seeds:
        cur.execute(
            """
            INSERT IGNORE INTO subscription_plans
            (code, name, duration_days, price_paise, gst_rate, max_users, is_public, is_active)
            VALUES (%s, %s, %s, %s, 18.00, 5, 1, 1)
            """,
            (code, name, days, paise),
        )
    extra_defaults = (("Q3", 20000), ("Q6", 40000), ("Q9", 60000), ("Q12", 80000))
    for code, extra_paise in extra_defaults:
        cur.execute(
            """
            UPDATE subscription_plans
            SET extra_user_price_paise=%s
            WHERE code=%s AND extra_user_price_paise=0
            """,
            (extra_paise, code),
        )
    # Do not auto-activate Q12. New tenants stay without a paid subscription
    # until Super Admin activates a plan or Razorpay payment is verified.


def _ensure_notifications(cur):
    _add_column(cur, "platform_users", "mobile", "mobile VARCHAR(20) DEFAULT NULL")
    if not _has_table(cur, "notification_events"):
        cur.execute(
            """
            CREATE TABLE notification_events (
                code VARCHAR(40) NOT NULL PRIMARY KEY,
                label VARCHAR(80) NOT NULL,
                description VARCHAR(255) DEFAULT NULL,
                is_live TINYINT(1) NOT NULL DEFAULT 0
            )
            """
        )
    if not _has_table(cur, "notification_templates"):
        cur.execute(
            """
            CREATE TABLE notification_templates (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                event_code VARCHAR(40) NOT NULL,
                name VARCHAR(80) NOT NULL,
                recipient_kind VARCHAR(20) NOT NULL,
                subject VARCHAR(200) NOT NULL,
                body_html MEDIUMTEXT NOT NULL,
                is_enabled TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                KEY idx_notification_templates_event (event_code)
            )
            """
        )
    if not _has_table(cur, "notification_logs"):
        cur.execute(
            """
            CREATE TABLE notification_logs (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                event_code VARCHAR(40) NOT NULL,
                template_id INT NOT NULL,
                tenant_id INT DEFAULT NULL,
                recipient VARCHAR(120) NOT NULL,
                subject VARCHAR(200) NOT NULL,
                status VARCHAR(20) NOT NULL,
                error_message VARCHAR(500) DEFAULT NULL,
                attempts INT NOT NULL DEFAULT 0,
                sent_at DATETIME DEFAULT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uq_notification_once (event_code, template_id, tenant_id),
                KEY idx_notification_logs_status (status, id)
            )
            """
        )
    if not _has_table(cur, "email_settings"):
        cur.execute(
            """
            CREATE TABLE email_settings (
                id TINYINT NOT NULL PRIMARY KEY,
                is_enabled TINYINT(1) NOT NULL DEFAULT 0,
                smtp_host VARCHAR(120) DEFAULT NULL,
                smtp_port INT NOT NULL DEFAULT 587,
                smtp_username VARCHAR(120) DEFAULT NULL,
                smtp_password VARCHAR(768) DEFAULT NULL,
                encryption VARCHAR(20) NOT NULL DEFAULT 'starttls',
                from_email VARCHAR(120) DEFAULT NULL,
                from_name VARCHAR(80) DEFAULT NULL
            )
            """
        )
        cur.execute("INSERT INTO email_settings (id, is_enabled) VALUES (1, 0)")
    events = (
        ("SHOP_REGISTERED", "Shop registered", "Shop admin and Super Admin emails after the first subscription activation.", 1),
        ("SUBSCRIPTION_ACTIVATED", "Subscription activated", "Reserved for a later notification.", 0),
        ("SUBSCRIPTION_EXPIRY_REMINDER", "Subscription expiry reminder", "Reserved for a later notification.", 0),
        ("SUBSCRIPTION_EXPIRED", "Subscription expired", "Reserved for a later notification.", 0),
        ("SUBSCRIPTION_RENEWED", "Subscription renewed", "Reserved for a later notification.", 0),
        ("PAYMENT_SUCCESS", "Payment success", "Reserved for a later notification.", 0),
        ("PAYMENT_FAILED", "Payment failed", "Reserved for a later notification.", 0),
        ("PASSWORD_RESET", "Password reset", "Reserved for a later notification.", 0),
        ("NEW_USER_CREATED", "New user created", "Reserved for a later notification.", 0),
    )
    for code, label, description, live in events:
        cur.execute(
            """
            INSERT IGNORE INTO notification_events (code, label, description, is_live)
            VALUES (%s, %s, %s, %s)
            """,
            (code, label, description, live),
        )
    shop_body = (
        "<p>Welcome to VERA ERP, {{admin_name}}.</p>"
        "<p>Your shop {{shop_name}} has been registered.</p>"
        "<p>Shop code: {{shop_code}}<br>Username: {{username}}<br>"
        "Subscription: {{plan_name}}<br>Start: {{plan_start_date}}<br>End: {{plan_end_date}}</p>"
        "<p><a href=\"{{activation_url}}\">Activate your account and set a password</a></p>"
        "<p>After activation, sign in at {{login_url}}.</p>"
    )
    admin_body = (
        "<p>Hello {{super_admin_name}},</p>"
        "<p>{{shop_name}} ({{shop_code}}) was registered.</p>"
        "<p>Shop admin: {{admin_name}} ({{admin_email}})<br>"
        "Plan: {{plan_name}}<br>Start: {{plan_start_date}}<br>End: {{plan_end_date}}</p>"
    )
    seeds = (
        ("SHOP_REGISTERED", "Shop admin welcome", "shop_admin", "Your VERA ERP shop {{shop_name}} is ready", shop_body),
        ("SHOP_REGISTERED", "Super Admin shop notice", "super_admin", "New shop registered: {{shop_name}}", admin_body),
        (
            "SUBSCRIPTION_ACTIVATED",
            "Plan activated",
            "shop_admin",
            "Your VERA ERP plan is active",
            "<p>{{shop_name}} ({{shop_code}}) is on {{plan_name}}.</p>"
            "<p>Start: {{plan_start_date}}<br>End: {{plan_end_date}}</p>"
            "<p>Sign in at {{login_url}}.</p>",
        ),
        (
            "SUBSCRIPTION_ACTIVATED",
            "Plan activated notice",
            "super_admin",
            "Plan activated for {{shop_name}}",
            "<p>{{shop_name}} ({{shop_code}}) is on {{plan_name}} until {{plan_end_date}}.</p>"
            "<p>Shop admin: {{admin_name}} ({{admin_email}})</p>",
        ),
        (
            "SUBSCRIPTION_EXPIRY_REMINDER",
            "Plan ending in 7 days",
            "shop_admin",
            "{{shop_name}} plan ends on {{plan_end_date}}",
            "<p>Your {{plan_name}} plan for {{shop_name}} ends in 7 days, on {{plan_end_date}}.</p>"
            "<p>Sign in at {{login_url}} to renew.</p>",
        ),
        (
            "PAYMENT_SUCCESS",
            "Subscription payment received",
            "shop_admin",
            "Payment received for {{shop_name}}",
            "<p>We received {{payment_amount}} for {{plan_name}}.</p>"
            "<p>The plan runs until {{plan_end_date}}. Sign in at {{login_url}}.</p>",
        ),
    )
    live_copy = {
        "SUBSCRIPTION_ACTIVATED": "Shop and Super Admin email when a plan is activated.",
        "SUBSCRIPTION_EXPIRY_REMINDER": "Shop email when an active plan ends in 7 days.",
        "PAYMENT_SUCCESS": "Shop email when a subscription payment is captured.",
    }
    for code, description in live_copy.items():
        cur.execute(
            "UPDATE notification_events SET is_live=1, description=%s WHERE code=%s",
            (description, code),
        )
    for event_code, name, kind, subject, body in seeds:
        cur.execute(
            """
            SELECT id FROM notification_templates
            WHERE event_code=%s AND recipient_kind=%s AND name=%s
            LIMIT 1
            """,
            (event_code, kind, name),
        )
        if not cur.fetchone():
            cur.execute(
                """
                INSERT INTO notification_templates
                    (event_code, name, recipient_kind, subject, body_html, is_enabled)
                VALUES (%s, %s, %s, %s, %s, 1)
                """,
                (event_code, name, kind, subject, body),
            )


def ensure_roles_users():
    """Always create login tables, even if other schema ALTERs fail."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        _ensure_roles_users(cur)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
