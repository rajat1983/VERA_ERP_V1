import io
import posixpath
import re

from decimal import Decimal

from flask import (
    Blueprint,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    jsonify,
    abort,
    session,
    send_file,
)
from models import product_model
from utils.product_import import import_rows, parse_upload, sample_csv_bytes
from urllib.parse import unquote

from utils.permissions import can
from utils.product_validate import (
    format_money_display,
    page_window,
    parse_limit,
    parse_page,
    stock_status_for,
    validate_product_numbers,
)
from utils.uploads import delete_product_image, save_product_image

product_bp = Blueprint("product", __name__)


def _add_form_values():
    return {
        "name": request.form.get("name") or "",
        "short_name": request.form.get("short_name") or "",
        "brand": request.form.get("brand") or "",
        "brand_search": request.form.get("brand_search") or request.form.get("brand") or "",
        "category": request.form.get("category") or "",
        "category_search": request.form.get("category_search") or request.form.get("category") or "",
        "product_type": request.form.get("product_type") or "",
        "type_search": request.form.get("type_search") or "",
        "unit": request.form.get("unit") or "",
        "unit_search": request.form.get("unit_search") or request.form.get("unit") or "",
        "status": request.form.get("status") or "active",
        "sku": request.form.get("sku") or "",
        "barcode": request.form.get("barcode") or "",
        "hsn_code": request.form.get("hsn_code") or "",
        "stock_qty": request.form.get("stock_qty") if request.form.get("stock_qty") not in (None, "") else "0",
        "reorder_level": request.form.get("reorder_level") if request.form.get("reorder_level") not in (None, "") else "5",
        "low_stock_threshold": request.form.get("low_stock_threshold") or "0",
        "description": request.form.get("description") or "",
    }


def _render_add(vendors, product_code, form_values=None, type_label=""):
    return render_template(
        "products/add.html",
        vendors=vendors,
        product_code=product_code,
        form=form_values or {},
        type_label=type_label,
    )


def _product_form_data(image_name):
    return {
        "vendor_id": None,
        "name": request.form.get("name"),
        "short_name": request.form.get("short_name"),
        "brand": request.form.get("brand"),
        "sku": request.form.get("sku"),
        "barcode": request.form.get("barcode"),
        "image": image_name,
        "cost_price": request.form.get("cost_price") or 0,
        "selling_price": request.form.get("selling_price") or 0,
        "mrp": request.form.get("mrp"),
        "stock_qty": request.form.get("stock_qty"),
        "reorder_level": request.form.get("reorder_level"),
        "low_stock_threshold": request.form.get("low_stock_threshold") or 0,
        "tax_rate": request.form.get("tax_rate") or 0,
        "hsn_code": request.form.get("hsn_code"),
        "unit": request.form.get("unit") or "",
        "product_type": request.form.get("product_type") or "",
        "category": request.form.get("category"),
        "description": request.form.get("description"),
        "status": request.form.get("status"),
    }
@product_bp.route("/products")
def index():
    search = request.args.get("q", "")
    page = parse_page(request.args.get("page", 1))
    per_page = parse_limit(request.args.get("limit", 10))
    total = product_model.get_product_count(search)
    total_pages = (total + per_page - 1) // per_page if total else 1
    if page > total_pages:
        page = total_pages
    offset = (page - 1) * per_page
    products = product_model.get_all_products(search, per_page, offset)
    kpis = product_model.get_catalogue_kpis()

    return render_template(
        "products/list.html",
        products=products,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        total=total,
        q=search,
        kpis=kpis,
        page_numbers=page_window(page, total_pages),
    )


@product_bp.route("/products/add", methods=["GET", "POST"])
def add_product():
    _require_product_write("create") if request.method == "POST" else None

    vendors = product_model.get_vendors()
    product_code = product_model.generate_product_code()

    if request.method == "POST":
        form_values = _add_form_values()
        posted_sku = (form_values.get("sku") or "").strip()
        if posted_sku:
            product_code = posted_sku
        type_label = (form_values.get("type_search") or "").strip() or product_model.type_display_name(
            form_values.get("product_type")
        )
        image_name = None
        try:
            image_name = save_product_image(request.files.get("image"), session.get("tenant_id"))
            data = validate_product_numbers(
                _product_form_data(image_name),
                opening_stock=True,
                require_masters=True,
            )
            data["unit"] = product_model.ensure_unit(data.get("unit"))
            if not data.get("unit"):
                raise ValueError("Unit is required.")
            data["product_type"] = product_model.resolve_product_type(data.get("product_type"))
            if not data.get("product_type"):
                raise ValueError("Product type is required.")
            data["category"] = product_model.ensure_category(data.get("category"))
            if not data.get("category"):
                raise ValueError("Category is required.")
            if product_model.product_name_exists(data["name"]):
                raise ValueError("Product name already exists.")

            product_model.add_product(data)
            flash("Product Added Successfully.", "success")

            if request.form.get("action") == "another":
                return redirect(url_for("product.add_product"))

            return redirect(url_for("product.index"))

        except Exception as e:
            delete_product_image(image_name)
            print("Product Add Error :", e)
            flash(str(e), "danger")
            return _render_add(vendors, product_code, form_values, type_label=type_label)

    return _render_add(vendors, product_code)


@product_bp.route("/products/bulk-template.csv")
def bulk_template_csv():
    buf = io.BytesIO(sample_csv_bytes())
    buf.seek(0)
    return send_file(
        buf,
        mimetype="text/csv; charset=utf-8",
        as_attachment=True,
        download_name="vera-product-bulk-sample.csv",
    )


@product_bp.route("/products/bulk-upload", methods=["POST"])
def bulk_upload():
    _require_product_write("create")
    vendors = product_model.get_vendors()
    product_code = product_model.generate_product_code()
    upload = request.files.get("bulk_file")
    if not upload or not upload.filename:
        flash("Choose a CSV file to import.", "danger")
        return render_template("products/add.html", vendors=vendors, product_code=product_code)
    try:
        _headers, rows = parse_upload(upload)
        if not rows:
            raise ValueError("The file has no product rows.")
        result = import_rows(rows)
    except Exception as ex:
        flash(str(ex), "danger")
        return render_template("products/add.html", vendors=vendors, product_code=product_code)

    lookups = result.get("lookups") or {}
    bits = []
    if lookups.get("category"):
        bits.append("%s categor%s" % (lookups["category"], "ies" if lookups["category"] != 1 else "y"))
    if lookups.get("unit"):
        bits.append("%s unit%s" % (lookups["unit"], "s" if lookups["unit"] != 1 else ""))
    if lookups.get("product_type"):
        bits.append(
            "%s product type%s"
            % (lookups["product_type"], "s" if lookups["product_type"] != 1 else "")
        )
    if lookups.get("vendor"):
        bits.append("%s vendor%s" % (lookups["vendor"], "s" if lookups["vendor"] != 1 else ""))
    extra = (" New " + ", ".join(bits) + " created for this shop.") if bits else ""
    if result["created"]:
        flash("Imported %s product%s.%s" % (result["created"], "" if result["created"] == 1 else "s", extra), "success")
    elif extra:
        flash("No products imported." + extra, "warning")
    else:
        flash("No products imported.", "warning")
    for err in result["errors"][:25]:
        flash(err, "danger")
    if len(result["errors"]) > 25:
        flash("%s more rows were skipped." % (len(result["errors"]) - 25), "danger")
    if result["created"] and not result["errors"]:
        return redirect(url_for("product.index"))
    return render_template("products/add.html", vendors=vendors, product_code=product_code)

def _edit_display_product(product, form_values=None):
    display = dict(product)
    if form_values:
        for key in (
            "name",
            "short_name",
            "brand",
            "category",
            "product_type",
            "unit",
            "status",
            "sku",
            "barcode",
            "hsn_code",
            "reorder_level",
            "low_stock_threshold",
            "description",
        ):
            if key in form_values:
                display[key] = form_values[key]
    display["image"] = product.get("image")
    display["stock_qty"] = product.get("stock_qty")
    display["cost_price"] = product.get("cost_price")
    display["selling_price"] = product.get("selling_price")
    display["mrp"] = product.get("mrp")
    display["tax_rate"] = product.get("tax_rate")
    return display


def _render_edit(product, vendors, form_values=None, type_label=None):
    display = _edit_display_product(product, form_values)
    label = type_label
    if not label:
        label = (form_values or {}).get("type_search") or product_model.type_display_name(
            display.get("product_type")
        )
    return render_template(
        "products/edit.html",
        product=display,
        vendors=vendors,
        type_label=label,
        form=form_values or {},
    )


@product_bp.route("/products/edit/<int:id>", methods=["GET", "POST"])
def edit_product(id):

    product = product_model.get_product_by_id(id)
    vendors = product_model.get_vendors()

    if not product:
        abort(404)

    if request.method == "POST":
        _require_product_write("edit")
        form_values = _add_form_values()
        type_label = (form_values.get("type_search") or "").strip() or product_model.type_display_name(
            form_values.get("product_type") or product.get("product_type")
        )
        image_name = product["image"]
        new_image = None
        try:
            image = request.files.get("image")
            if image and image.filename:
                new_image = save_product_image(image, session.get("tenant_id"))
                image_name = new_image

            data = validate_product_numbers(
                _product_form_data(image_name),
                opening_stock=False,
                require_masters=True,
            )
            if product_model.product_name_exists(data["name"], id):
                raise ValueError("Product name already exists.")

            product_model.update_product(id, data)
            if new_image and product.get("image") and product["image"] != new_image:
                delete_product_image(product["image"])
            flash("Product Updated Successfully.", "success")
            return redirect(url_for("product.index"))
        except Exception as e:
            if new_image:
                delete_product_image(new_image)
            flash(str(e), "danger")
            return _render_edit(product, vendors, form_values, type_label=type_label)

    return _render_edit(product, vendors)


@product_bp.route("/products/categories")
def categories():
    q = request.args.get("q", "")
    return jsonify(product_model.search_categories(q))


@product_bp.route("/products/categories/quick-add", methods=["POST"])
def quick_add_category():
    _require_product_write("create")
    data = request.get_json(silent=True) or request.form
    name = (data.get("name") or "").strip()
    try:
        row = product_model.add_category(name)
    except ValueError as ex:
        return jsonify(ok=False, error=str(ex)), 400
    return jsonify(ok=True, id=row["id"], name=row["name"])


@product_bp.route("/products/units")
def units():
    q = request.args.get("q", "")
    return jsonify(product_model.search_units(q))


@product_bp.route("/products/units/quick-add", methods=["POST"])
def quick_add_unit():
    _require_product_write("create")
    data = request.get_json(silent=True) or request.form
    name = (data.get("name") or "").strip()
    try:
        row = product_model.add_unit(name)
    except ValueError as ex:
        return jsonify(ok=False, error=str(ex)), 400
    return jsonify(ok=True, id=row["id"], name=row["name"])


@product_bp.route("/products/types")
def product_types():
    q = request.args.get("q", "")
    return jsonify(product_model.search_types(q))


@product_bp.route("/products/types/quick-add", methods=["POST"])
def quick_add_type():
    _require_product_write("create")
    data = request.get_json(silent=True) or request.form
    name = (data.get("name") or "").strip()
    try:
        row = product_model.add_type(name)
    except ValueError as ex:
        return jsonify(ok=False, error=str(ex)), 400
    return jsonify(ok=True, id=row["id"], name=row["name"], code=row["code"])


@product_bp.route("/products/brands")
def brands():
    q = request.args.get("q", "")
    return jsonify(product_model.search_brands(q))


@product_bp.route("/products/brands/quick-add", methods=["POST"])
def quick_add_brand():
    _require_product_write("create")
    data = request.get_json(silent=True) or request.form
    name = (data.get("name") or "").strip()
    try:
        row = product_model.add_brand(name)
    except ValueError as ex:
        return jsonify(ok=False, error=str(ex)), 400
    return jsonify(ok=True, id=row["id"], name=row["name"])


def _masters_redirect(tab="units"):
    return redirect(url_for("product.masters") + "#tab-" + tab)


def _require_product_write(action):
    from utils.permissions import can

    if not can(action, "product"):
        abort(403)


@product_bp.route("/products/masters")
def masters():
    return render_template(
        "products/masters.html",
        units=product_model.list_units(),
        categories=product_model.list_categories(),
        types=product_model.list_types(),
        brands=product_model.list_brands(),
    )


@product_bp.route("/products/masters/<kind>", methods=["POST"])
def masters_add(kind):
    _require_product_write("create")
    name = (request.form.get("name") or "").strip()
    try:
        if kind == "units":
            existing = [
                row for row in product_model.search_units(name)
                if (row.get("name") or "").lower() == name.lower()
            ]
            if existing:
                raise ValueError("This unit already exists.")
            product_model.add_unit(name)
        elif kind == "categories":
            product_model.add_category(name)
        elif kind == "types":
            existing = [
                row for row in product_model.search_types(name)
                if (row.get("name") or "").lower() == name.lower()
            ]
            if existing:
                raise ValueError("This product type already exists.")
            product_model.add_type(name)
        elif kind == "brands":
            product_model.add_brand(name)
        else:
            abort(404)
        flash("Saved.", "success")
    except ValueError as ex:
        flash(str(ex), "danger")
    return _masters_redirect(kind)


@product_bp.route("/products/masters/<kind>/<int:item_id>/update", methods=["POST"])
def masters_update(kind, item_id):
    _require_product_write("edit")
    name = (request.form.get("name") or "").strip()
    try:
        if kind == "units":
            product_model.update_unit(item_id, name)
        elif kind == "categories":
            product_model.update_category(item_id, name)
        elif kind == "types":
            product_model.update_type(item_id, name)
        elif kind == "brands":
            product_model.update_brand(item_id, name)
        else:
            abort(404)
        flash("Updated.", "success")
    except ValueError as ex:
        flash(str(ex), "danger")
    return _masters_redirect(kind)


@product_bp.route("/products/masters/<kind>/<int:item_id>/delete", methods=["POST"])
def masters_delete(kind, item_id):
    _require_product_write("delete")
    try:
        if kind == "units":
            product_model.delete_unit(item_id)
        elif kind == "categories":
            product_model.delete_category(item_id)
        elif kind == "types":
            product_model.delete_type(item_id)
        elif kind == "brands":
            product_model.delete_brand(item_id)
        else:
            abort(404)
        flash("Deleted.", "success")
    except ValueError as ex:
        flash(str(ex), "danger")
    return _masters_redirect(kind)

@product_bp.route("/products/delete/<int:id>", methods=["POST"])
def delete(id):
    _require_product_write("delete")
    can_delete, message = product_model.can_delete_product(id)

    if not can_delete:
        flash(message, "danger")
        return redirect(url_for("product.index"))

    product = product_model.get_product(id)
    product_model.delete_product(id)
    if product:
        delete_product_image(product.get("image"))

    flash("Product deleted successfully.", "success")

    return redirect(url_for("product.index"))

def _jsonable_row(row):
    if not row:
        return None
    out = {}
    for key, value in row.items():
        if isinstance(value, Decimal):
            out[key] = float(value)
        elif isinstance(value, (bytes, bytearray)):
            out[key] = value.decode("utf-8", "replace")
        elif hasattr(value, "isoformat"):
            out[key] = value.isoformat()
        else:
            out[key] = value
    return out


@product_bp.route("/product-search")
def product_search():
    q = request.args.get("q", "")
    include_inactive = str(request.args.get("include_inactive") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    products = product_model.product_search(q, active_only=not include_inactive)
    return jsonify([_jsonable_row(row) for row in products])


@product_bp.route("/api/products/quick-add", methods=["POST"])
def api_quick_add_product():
    _require_product_write("create")
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    category = (data.get("category") or "").strip()
    unit = (data.get("unit") or "").strip()
    product_type = (data.get("product_type") or "").strip()
    status = (data.get("status") or "active").strip().lower() or "active"
    if status not in ("active", "inactive"):
        status = "active"
    if not name:
        return jsonify(ok=False, error="Product name is required."), 400
    if not category:
        return jsonify(ok=False, error="Category is required."), 400
    if not unit:
        return jsonify(ok=False, error="Unit is required."), 400
    if not product_type:
        return jsonify(ok=False, error="Product type is required."), 400
    if product_model.product_name_exists(name):
        return jsonify(ok=False, error="Product name already exists."), 400

    sku = product_model.generate_product_code()
    barcode = (data.get("barcode") or "").strip() or sku
    payload = {
        "vendor_id": None,
        "name": name,
        "short_name": (data.get("short_name") or "").strip(),
        "brand": (data.get("brand") or "").strip(),
        "sku": sku,
        "barcode": barcode,
        "image": None,
        "cost_price": data.get("cost_price") or 0,
        "selling_price": data.get("selling_price") or 0,
        "mrp": data.get("mrp"),
        "stock_qty": data.get("stock_qty") if data.get("stock_qty") not in (None, "") else 0,
        "reorder_level": data.get("reorder_level") if data.get("reorder_level") not in (None, "") else 5,
        "low_stock_threshold": data.get("low_stock_threshold") or 0,
        "tax_rate": data.get("tax_rate") or 0,
        "hsn_code": (data.get("hsn_code") or "").strip(),
        "unit": unit,
        "product_type": product_type,
        "category": category,
        "description": (data.get("description") or "").strip(),
        "status": status,
    }
    try:
        product_id = product_model.add_product(payload)
    except Exception as ex:
        return jsonify(ok=False, error=str(ex)), 400
    row = _jsonable_row(product_model.get_product(product_id)) or {}
    return jsonify(
        ok=True,
        id=product_id,
        name=row.get("name") or name,
        sku=row.get("sku") or sku,
        cost_price=row.get("cost_price") or 0,
        selling_price=row.get("selling_price") or 0,
        mrp=row.get("mrp"),
        tax_rate=row.get("tax_rate") or 0,
        unit=row.get("unit") or unit,
    )

_ALLOWED_RETURN_DEFAULT = "/products"
_UNQUOTE_MAX = 32
_RESIDUAL_ENCODED = re.compile(r"%(?:2e|2f|5c|[0-9a-fA-F]{2})", re.IGNORECASE)


def _has_unsafe_return_chars(text):
    if "\\" in text or ":" in text:
        return True
    return any(ord(ch) < 32 or ch == "\x7f" for ch in text)


def _decode_until_stable(text):
    current = text
    for _ in range(_UNQUOTE_MAX):
        nxt = unquote(current)
        if nxt == current:
            return current
        current = nxt
    return None


def _has_residual_encoding(text):
    return bool(_RESIDUAL_ENCODED.search(text or ""))


def _allowed_return_path(path):
    if not path.startswith("/") or path.startswith("//") or _has_unsafe_return_chars(path):
        return False
    for segment in path.split("/"):
        if segment in (".", ".."):
            return False
    stripped = path.rstrip("/") or "/"
    normalized = posixpath.normpath(path)
    if normalized != stripped:
        return False
    if stripped == "/products":
        return True
    if stripped == "/stock-movements":
        return True
    if stripped == "/stock" or stripped.startswith("/stock/"):
        return True
    return False


def _safe_return_path(value, default=_ALLOWED_RETURN_DEFAULT):
    if not isinstance(value, str) or not value.strip():
        return default
    raw = value.strip()
    decoded = _decode_until_stable(raw)
    if decoded is None:
        return default
    if _has_unsafe_return_chars(raw) or _has_unsafe_return_chars(decoded):
        return default
    if not decoded.startswith("/") or decoded.startswith("//"):
        return default
    path, _sep, query = decoded.partition("?")
    path = path.split("#", 1)[0]
    if not path.startswith("/") or path.startswith("//") or _has_unsafe_return_chars(path):
        return default
    if _has_residual_encoding(path):
        return default
    if not _allowed_return_path(path):
        return default
    if query:
        if _has_unsafe_return_chars(query):
            return default
        return path + "?" + query
    return path


def _back_label_for(href):
    path = (href or "").split("?", 1)[0]
    if path.startswith("/stock-movements"):
        return "Back to movements"
    if path == "/stock" or path.startswith("/stock/"):
        return "Back to stock"
    return "Back to products"


@product_bp.route("/products/view/<int:id>")
def view_product(id):

    product = product_model.get_product_by_id(id)
    if not product:
        abort(404)

    back_href = _safe_return_path(request.args.get("next"), "/products")
    type_label = product_model.type_display_name(product.get("product_type"))
    if not (type_label or "").strip():
        type_label = None

    return render_template(
        "products/view.html",
        product=product,
        type_label=type_label,
        stock_status=stock_status_for(product),
        cost_display=format_money_display(product.get("cost_price")),
        selling_display=format_money_display(product.get("selling_price")),
        mrp_display=format_money_display(product.get("mrp")),
        tax_display=format_money_display(product.get("tax_rate")),
        back_href=back_href,
        back_label=_back_label_for(back_href),
        can_edit=can("edit", "product"),
    )