from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, abort
from models import report_model, vendor_model
from utils.permissions import can
from utils.product_validate import page_window, parse_page
from utils.vendor_validate import validate_vendor_payload

vendor_bp = Blueprint("vendor", __name__)


def _require_vendor_write(action):
    if not can(action, "vendor"):
        abort(403)


def _form_values(vendor=None):
    vendor = vendor or {}
    if request.method == "POST":
        email = request.form.get("email", vendor.get("email") or "")
        return {
            "name": request.form.get("name") or "",
            "email": "" if email is None else str(email),
            "phone": request.form.get("phone") or "",
            "gst_number": request.form.get("gst_number") or "",
            "address": request.form.get("address") or "",
            "city": request.form.get("city") or "",
            "state": request.form.get("state") or "",
            "pincode": request.form.get("pincode") or "",
            "status": request.form.get("status") or (vendor.get("status") or "active"),
        }
    return {
        "name": vendor.get("name") or "",
        "email": vendor.get("email") or "",
        "phone": vendor.get("phone") or "",
        "gst_number": vendor.get("gst_number") or "",
        "address": vendor.get("address") or "",
        "city": vendor.get("city") or "",
        "state": vendor.get("state") or "",
        "pincode": vendor.get("pincode") or "",
        "status": (vendor.get("status") or "active"),
    }


def _duplicate_message(email, phone, gst_number, exclude_id=None):
    email_exists, phone_exists, gst_exists = vendor_model.check_duplicate_vendor(
        email, phone, gst_number, exclude_id=exclude_id
    )
    if phone_exists:
        return "Mobile Number already exists."
    if email_exists:
        return "Email already exists."
    if gst_exists:
        return "GST Number already exists."
    return None


@vendor_bp.route("/vendors")
def list_vendors():
    search = request.args.get("q", "") or ""
    page = parse_page(request.args.get("page", 1))
    per_page = 10
    total_records = vendor_model.get_vendor_count(search)
    total_pages = (total_records + per_page - 1) // per_page if total_records else 1
    if page > total_pages:
        page = total_pages
    offset = (page - 1) * per_page
    vendors = vendor_model.get_all_vendors(search, per_page, offset)
    return render_template(
        "vendor/list.html",
        vendors=vendors,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        total_records=total_records,
        q=search,
        page_numbers=page_window(page, total_pages),
    )


@vendor_bp.route("/vendors/add", methods=["GET", "POST"])
def add_vendor():
    if request.method == "POST":
        _require_vendor_write("create")
    form = _form_values()
    if request.method != "POST":
        return render_template("vendor/add.html", form=form)

    try:
        cleaned = validate_vendor_payload(form)
    except ValueError as ex:
        flash(str(ex), "danger")
        return render_template("vendor/add.html", form=form)

    dup = _duplicate_message(cleaned["email"], cleaned["phone"], cleaned["gst_number"])
    if dup:
        flash(dup, "danger")
        return render_template("vendor/add.html", form=form)

    try:
        vendor_model.add_vendor(
            None,
            cleaned["name"],
            cleaned["email"],
            cleaned["phone"],
            cleaned["gst_number"],
            cleaned["address"],
            cleaned["city"],
            cleaned["state"],
            cleaned["pincode"],
            cleaned["status"],
        )
    except ValueError as ex:
        flash(str(ex), "danger")
        return render_template("vendor/add.html", form=form)

    flash("Vendor added successfully.", "success")
    return redirect(url_for("vendor.list_vendors"))


@vendor_bp.route("/vendors/edit/<int:id>", methods=["GET", "POST"])
def edit_vendor(id):
    vendor = vendor_model.get_vendor(id)
    if not vendor:
        abort(404)
    if request.method == "POST":
        _require_vendor_write("edit")
    form = _form_values(vendor)
    if request.method != "POST":
        return render_template("vendor/edit.html", vendor=vendor, form=form)

    try:
        cleaned = validate_vendor_payload(form)
    except ValueError as ex:
        flash(str(ex), "danger")
        return render_template("vendor/edit.html", vendor=vendor, form=form)

    dup = _duplicate_message(
        cleaned["email"], cleaned["phone"], cleaned["gst_number"], exclude_id=id
    )
    if dup:
        flash(dup, "danger")
        return render_template("vendor/edit.html", vendor=vendor, form=form)

    try:
        vendor_model.update_vendor(
            id,
            cleaned["name"],
            cleaned["email"],
            cleaned["phone"],
            cleaned["gst_number"],
            cleaned["address"],
            cleaned["city"],
            cleaned["state"],
            cleaned["pincode"],
            cleaned["status"],
        )
    except ValueError as ex:
        flash(str(ex), "danger")
        return render_template("vendor/edit.html", vendor=vendor, form=form)

    flash("Vendor updated successfully.", "success")
    return redirect(url_for("vendor.list_vendors"))


@vendor_bp.route("/vendors/delete/<int:id>", methods=["POST"])
def delete_vendor(id):
    _require_vendor_write("delete")
    try:
        vendor_model.delete_vendor(id)
    except ValueError as ex:
        flash(str(ex), "danger")
        return redirect(url_for("vendor.list_vendors"))
    flash("Vendor deleted", "warning")
    return redirect(url_for("vendor.list_vendors"))


@vendor_bp.route("/vendor-search")
def vendor_search():
    q = request.args.get("q", "")
    vendors = vendor_model.vendor_search(q)
    return jsonify(vendors)


@vendor_bp.route("/api/vendors/search")
def api_search_vendors():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify([])
    return jsonify(vendor_model.search_vendors(q, active_only=True))


@vendor_bp.route("/api/vendors/add", methods=["POST"], strict_slashes=False)
def api_add_vendor():
    _require_vendor_write("create")
    data = request.get_json(silent=True) or {}
    try:
        cleaned = validate_vendor_payload(data)
    except ValueError as ex:
        return jsonify(ok=False, error=str(ex)), 400

    cleaned["status"] = "active"

    dup = _duplicate_message(cleaned["email"], cleaned["phone"], cleaned["gst_number"])
    if dup:
        return jsonify(ok=False, error=dup), 400

    try:
        vendor_id = vendor_model.add_vendor(
            None,
            cleaned["name"],
            cleaned["email"],
            cleaned["phone"],
            cleaned["gst_number"],
            cleaned["address"],
            cleaned["city"],
            cleaned["state"],
            cleaned["pincode"],
            cleaned["status"],
        )
    except ValueError as ex:
        return jsonify(ok=False, error=str(ex)), 400

    row = vendor_model.get_vendor_by_id(vendor_id) or {}
    return jsonify(
        ok=True,
        id=vendor_id,
        name=row.get("name") or cleaned["name"],
        phone=row.get("phone") or cleaned["phone"],
        vendor_code=row.get("vendor_code"),
        status=row.get("status") or "active",
    )


def _format_vendor_timestamp(value):
    if value in (None, ""):
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%d-%m-%Y %I:%M %p")
    return str(value)


@vendor_bp.route("/vendors/view/<int:id>")
def view_vendor(id):
    vendor = vendor_model.get_vendor_by_id(id)
    if not vendor:
        abort(404)
    open_bills = report_model.open_bills_for_vendor(id)
    outstanding = sum((row.get("due") or 0) for row in open_bills)
    return render_template(
        "vendor/view.html",
        vendor=vendor,
        created_display=_format_vendor_timestamp(vendor.get("created_at")),
        updated_display=_format_vendor_timestamp(vendor.get("updated_at")),
        can_edit=can("edit", "vendor"),
        open_bills=open_bills,
        outstanding=outstanding,
    )


@vendor_bp.route("/vendors/view/<int:id>/statement")
def vendor_statement(id):
    vendor = vendor_model.get_vendor_by_id(id)
    if not vendor:
        abort(404)
    rows = report_model.open_bills_for_vendor(id)
    outstanding = sum((row.get("due") or 0) for row in rows)
    return render_template(
        "parties/statement.html",
        party_label="Vendor",
        party_name=vendor.get("name") or "",
        party_code=vendor.get("vendor_code") or "",
        report_name="Payables aging",
        doc_label="Purchase",
        rows=rows,
        outstanding=outstanding,
        back_url=url_for("vendor.view_vendor", id=id),
    )
