import csv
import io
from decimal import Decimal, InvalidOperation

from db import get_db_connection
from models import product_model, vendor_model
from utils.product_validate import parse_money, parse_nonneg_int, parse_qty, parse_tax_rate
from utils.tenant import current_tenant_id

COLUMNS = (
    ("name", "Name"),
    ("short_name", "Short name"),
    ("brand", "Brand"),
    ("category", "Category"),
    ("product_type", "Product type"),
    ("unit", "Unit"),
    ("vendor", "Vendor"),
    ("vendor_mobile", "Vendor mobile"),
    ("status", "Status"),
    ("sku", "SKU"),
    ("barcode", "Barcode"),
    ("cost_price", "Cost price"),
    ("selling_price", "Selling price"),
    ("mrp", "MRP"),
    ("tax_rate", "Tax rate"),
    ("hsn_code", "HSN code"),
    ("stock_qty", "Stock qty"),
    ("reorder_level", "Reorder level"),
    ("low_stock_threshold", "Low stock threshold"),
    ("description", "Description"),
)
HEADERS = tuple(col[0] for col in COLUMNS)
LABELS = tuple(col[1] for col in COLUMNS)

ALIASES = {
    "product_name": "name",
    "product": "name",
    "type": "product_type",
    "uom": "unit",
    "vendor_name": "vendor",
    "supplier": "vendor",
    "vendor_phone": "vendor_mobile",
    "vendor_phone_no": "vendor_mobile",
    "mobile": "vendor_mobile",
    "phone": "vendor_mobile",
    "purchase_price": "cost_price",
    "cost": "cost_price",
    "sale_price": "selling_price",
    "price": "selling_price",
    "gst": "tax_rate",
    "gst_percent": "tax_rate",
    "opening_stock": "stock_qty",
    "stock": "stock_qty",
    "hsn": "hsn_code",
}

MAX_ROWS = 500
MAX_BYTES = 2 * 1024 * 1024

SAMPLE_ROWS = (
    {
        "name": "Wheat flour 1kg",
        "short_name": "Atta 1kg",
        "brand": "Sample Brand",
        "category": "Grocery",
        "product_type": "Finished goods",
        "unit": "pcs",
        "vendor": "Sample Foods",
        "vendor_mobile": "9876543210",
        "status": "active",
        "sku": "",
        "barcode": "",
        "cost_price": "40",
        "selling_price": "55",
        "mrp": "60",
        "tax_rate": "5",
        "hsn_code": "1101",
        "stock_qty": "10",
        "reorder_level": "5",
        "low_stock_threshold": "2",
        "description": "Sample row — edit or replace",
    },
    {
        "name": "Custom gift hamper",
        "short_name": "Hamper",
        "brand": "",
        "category": "Gift packs",
        "product_type": "Gift pack",
        "unit": "set",
        "vendor": "Local crafts vendor",
        "vendor_mobile": "9123456789",
        "status": "active",
        "sku": "",
        "barcode": "",
        "cost_price": "250",
        "selling_price": "399",
        "mrp": "450",
        "tax_rate": "18",
        "hsn_code": "",
        "stock_qty": "0",
        "reorder_level": "2",
        "low_stock_threshold": "1",
        "description": "New category, type and vendor in this row are created on import",
    },
)


def _norm_header(value):
    key = (value or "").strip().lower().replace(" ", "_").replace("-", "_")
    return ALIASES.get(key, key)


def sample_csv_bytes():
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(LABELS)
    for row in SAMPLE_ROWS:
        writer.writerow([row.get(key, "") for key in HEADERS])
    return buf.getvalue().encode("utf-8-sig")


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return format(value, "g")
    return str(value).strip()


def _decimal(value, field, required=False):
    text = _as_text(value).replace(",", "")
    if text == "":
        if required:
            raise ValueError("%s is required." % field)
        return None
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("%s is not a valid number." % field) from exc


def _int(value, field, default=0):
    text = _as_text(value).replace(",", "")
    if text == "":
        return default
    try:
        return int(Decimal(text))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("%s must be a whole number." % field) from exc


def _read_csv(raw):
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("The file has no header row.")
    headers = [_norm_header(h) for h in reader.fieldnames]
    rows = []
    for index, raw_row in enumerate(reader, start=2):
        mapped = {}
        for key, val in raw_row.items():
            mapped[_norm_header(key)] = _as_text(val)
        rows.append((index, mapped))
    return headers, rows


def parse_upload(file_storage):
    filename = (file_storage.filename or "").lower()
    raw = file_storage.read(MAX_BYTES + 1)
    if not raw:
        raise ValueError("The upload is empty.")
    if len(raw) > MAX_BYTES:
        raise ValueError("File is larger than 2 MB.")
    if filename.endswith(".xlsx") or filename.endswith(".xls") or raw.startswith(b"PK"):
        raise ValueError("Please use the sample CSV file. Excel workbooks are not imported.")
    return _read_csv(raw)


def _exists_row(sql, args):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, args)
        return cur.fetchone() is not None
    finally:
        cur.close()
        conn.close()


def _note_new(lookups, key, existed):
    if not existed:
        lookups[key] += 1


def import_rows(rows):
    created = 0
    errors = []
    created_lookups = {"category": 0, "unit": 0, "product_type": 0, "vendor": 0}
    seen_names = set()
    seen_skus = set()
    seen_barcodes = set()
    if len(rows) > MAX_ROWS:
        return {
            "created": 0,
            "errors": ["File has more than %s data rows." % MAX_ROWS],
            "lookups": created_lookups,
        }

    tid = current_tenant_id()
    for line_no, row in rows:
        try:
            name = (row.get("name") or "").strip()
            if not name:
                raise ValueError("Name is required.")
            key = name.lower()
            if key in seen_names or product_model.product_name_exists(name):
                raise ValueError("Product name already exists.")
            cost = parse_money(row.get("cost_price"), "cost_price", required=True)
            selling = parse_money(row.get("selling_price"), "selling_price", required=True)
            sku = (row.get("sku") or "").strip() or product_model.generate_product_code()
            if sku.lower() in seen_skus or product_model.sku_exists(sku):
                raise ValueError("SKU already exists.")
            barcode = (row.get("barcode") or "").strip() or sku
            if barcode.lower() in seen_barcodes or product_model.barcode_exists(barcode):
                raise ValueError("Barcode already exists.")
            status = (row.get("status") or "active").strip().lower()
            if status not in ("active", "inactive"):
                status = "active"

            category = (row.get("category") or "").strip()
            if not category:
                raise ValueError("Category is required.")
            unit = (row.get("unit") or "").strip() or "pcs"
            product_type = (row.get("product_type") or "").strip() or "finished_goods"
            vendor_name = (row.get("vendor") or "").strip()
            vendor_mobile = (row.get("vendor_mobile") or "").strip()
            if vendor_mobile and not vendor_name:
                raise ValueError("Vendor is required when Vendor mobile is set.")

            if category:
                had = _exists_row(
                    "SELECT id FROM product_categories WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
                    (tid, category),
                )
                product_model.ensure_category(category)
                _note_new(created_lookups, "category", had)

            had_unit = _exists_row(
                "SELECT id FROM product_units WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
                (tid, unit),
            )
            product_model.ensure_unit(unit)
            _note_new(created_lookups, "unit", had_unit)

            had_type = _exists_row(
                """
                SELECT id FROM product_types
                WHERE tenant_id=%s AND (LOWER(name)=LOWER(%s) OR code=%s)
                LIMIT 1
                """,
                (tid, product_type, product_model._slug(product_type)),
            )
            resolved_type = product_model.resolve_product_type(product_type)
            _note_new(created_lookups, "product_type", had_type)

            vendor_id = None
            if vendor_name:
                had_vendor = _exists_row(
                    "SELECT id FROM vendors WHERE tenant_id=%s AND LOWER(name)=LOWER(%s) LIMIT 1",
                    (tid, vendor_name),
                )
                vendor_id = vendor_model.ensure_vendor_by_name(vendor_name, vendor_mobile)
                _note_new(created_lookups, "vendor", had_vendor)

            product_model.add_product(
                {
                    "vendor_id": vendor_id,
                    "name": name,
                    "short_name": (row.get("short_name") or "").strip(),
                    "brand": (row.get("brand") or "").strip(),
                    "sku": sku,
                    "barcode": barcode,
                    "image": None,
                    "cost_price": cost,
                    "selling_price": selling,
                    "mrp": parse_money(row.get("mrp"), "mrp", allow_none=True),
                    "stock_qty": parse_qty(row.get("stock_qty"), "stock_qty", default=0),
                    "reorder_level": parse_nonneg_int(row.get("reorder_level"), "reorder_level", 0),
                    "low_stock_threshold": parse_nonneg_int(
                        row.get("low_stock_threshold"), "low_stock_threshold", 0
                    ),
                    "tax_rate": parse_tax_rate(row.get("tax_rate")),
                    "hsn_code": (row.get("hsn_code") or "").strip(),
                    "unit": unit,
                    "product_type": resolved_type,
                    "category": category,
                    "description": (row.get("description") or "").strip(),
                    "status": status,
                }
            )
            seen_names.add(key)
            seen_skus.add(sku.lower())
            seen_barcodes.add(barcode.lower())
            created += 1
        except Exception as exc:
            errors.append("Row %s: %s" % (line_no, exc))

    return {"created": created, "errors": errors, "lookups": created_lookups}
