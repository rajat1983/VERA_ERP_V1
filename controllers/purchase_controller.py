from flask import Blueprint, abort, g, render_template, request, redirect, url_for, flash
from models import purchase_model
from models import vendor_model
from models import product_model
from models.purchase_cancel import cancel_purchase
from utils.audit import write_audit
from utils.expiry import expiry_status
from utils.shop_type import label as shop_type_label
from utils.shop_type import requires_batch_expiry


purchase_bp = Blueprint("purchase", __name__)


def _form_list(name):
    return request.form.getlist(name)


def _shop_type_ctx():
    from datetime import date

    shop_type = getattr(g, "shop_type", None) or "general"
    return {
        "shop_type": shop_type,
        "require_batch": requires_batch_expiry(shop_type),
        "shop_type_label": shop_type_label(shop_type),
        "today": date.today().isoformat(),
    }


def _items_from_form():
    products_list = _form_list("product_id[]")
    qtys = _form_list("qty[]")
    prices = _form_list("price[]")
    taxes = _form_list("tax_rate[]")
    mrps = _form_list("mrp[]")
    sellings = _form_list("selling_price[]")
    batches = _form_list("batch_no[]")
    expiries = _form_list("expiry_date[]")
    items = []
    for i, product_id in enumerate(products_list):
        if not product_id:
            continue
        qty = (qtys[i] if i < len(qtys) else "").strip()
        price = (prices[i] if i < len(prices) else "").strip()
        if not qty or not price:
            continue
        tax = taxes[i] if i < len(taxes) else ""
        mrp = mrps[i] if i < len(mrps) else ""
        selling = sellings[i] if i < len(sellings) else ""
        batch = (batches[i] if i < len(batches) else "").strip()
        expiry = (expiries[i] if i < len(expiries) else "").strip()
        items.append(
            {
                "product_id": int(product_id),
                "qty": int(float(qty)),
                "price": float(price),
                "tax_rate": float(tax) if str(tax).strip() != "" else None,
                "mrp": float(mrp) if str(mrp).strip() != "" else None,
                "selling_price": float(selling) if str(selling).strip() != "" else None,
                "batch_no": batch or None,
                "expiry_date": expiry or None,
            }
        )
    return items


def _batch_error(items):
    if not requires_batch_expiry(getattr(g, "shop_type", None)):
        return None
    for item in items:
        if not item.get("batch_no") or not item.get("expiry_date"):
            return "Batch number and expiry date are required for medicine shops."
    return None


def _expiry_error(items):
    for item in items:
        if expiry_status(item.get("expiry_date")) == "expired":
            return "Expiry date cannot be earlier than today. That product cannot be added."
    return None

@purchase_bp.route("/purchases")
def list_purchases():

    page = int(request.args.get("page", 1))
    search = request.args.get("q", "")
    per_page = 10
    offset = (page - 1) * per_page

    purchases = purchase_model.get_all_purchases(search, per_page, offset)
    total = purchase_model.get_purchase_count(search)
    total_pages = (total + per_page - 1) // per_page if total else 1

    return render_template(
        "purchases/list.html",
        purchases=purchases,
        page=page,
        total_pages=total_pages,
        q=search
    )

@purchase_bp.route("/purchases/add", methods=["GET", "POST"])
def add_purchase():

    vendors = product_model.get_vendors()
    products = product_model.get_products()

    purchase_no = purchase_model.generate_purchase_number()

    if request.method == "POST":

        vendor_id = request.form.get("vendor_id")
        vendor_invoice_no = request.form.get("vendor_invoice_no")
        purchase_date = request.form.get("purchase_date")

        # -----------------------------------------
        # Duplicate Vendor Invoice Validation
        # -----------------------------------------

        if purchase_model.purchase_invoice_exists(
            vendor_id,
            vendor_invoice_no
        ):

            flash(
                "This Vendor Invoice Number already exists.",
                "danger"
            )

            return render_template(
                "purchases/add.html",
                vendors=vendors,
                products=products,
                purchase_no=purchase_no,
                **_shop_type_ctx(),
            )

        items = _items_from_form()

        # -----------------------------------------
        # At Least One Product
        # -----------------------------------------

        if not items:

            flash(
                "Please add at least one product.",
                "danger"
            )

            return render_template(
                "purchases/add.html",
                vendors=vendors,
                products=products,
                purchase_no=purchase_no,
                **_shop_type_ctx(),
            )

        batch_error = _batch_error(items)
        if batch_error:
            flash(batch_error, "danger")
            return render_template(
                "purchases/add.html",
                vendors=vendors,
                products=products,
                purchase_no=purchase_no,
                **_shop_type_ctx(),
            )

        expiry_error = _expiry_error(items)
        if expiry_error:
            flash(expiry_error, "danger")
            return render_template(
                "purchases/add.html",
                vendors=vendors,
                products=products,
                purchase_no=purchase_no,
                **_shop_type_ctx(),
            )

        try:

            purchase_model.create_purchase(
                purchase_no,
                vendor_id,
                vendor_invoice_no,
                purchase_date,
                items,
                discount=request.form.get("discount", 0)
            )

            flash(
                "Purchase added & stock updated successfully.",
                "success"
            )

            return redirect(
                url_for("purchase.list_purchases")
            )

        except Exception as e:

            flash(
                f"Error : {str(e)}",
                "danger"
            )

            return render_template(
                "purchases/add.html",
                vendors=vendors,
                products=products,
                purchase_no=purchase_no,
                **_shop_type_ctx(),
            )

    return render_template(
        "purchases/add.html",
        vendors=vendors,
        products=products,
        purchase_no=purchase_no,
        **_shop_type_ctx(),
    )
@purchase_bp.route("/purchases/view/<int:id>")
def view_purchase(id):

    purchase, items = purchase_model.get_purchase_by_id(id)
    if not purchase:
        abort(404)

    return render_template(
        "purchases/view.html",
        purchase=purchase,
        items=items
    )
@purchase_bp.route("/purchases/delete/<int:id>", methods=["POST"])
def delete_purchase(id):

    try:
        cancel_purchase(id)
        write_audit("CANCEL", "purchase", "purchase", id, critical=True)
        flash("Purchase cancelled and stock reversed successfully", "warning")
    except ValueError as e:
        flash(str(e), "warning")
    except Exception:
        flash("Could not cancel this purchase.", "danger")
    return redirect(url_for("purchase.list_purchases"))

@purchase_bp.route("/purchases/cancel/<int:id>", methods=["POST"])
def cancel_purchase_route(id):

    try:
        cancel_purchase(id)
        write_audit("CANCEL", "purchase", "purchase", id, critical=True)
        flash("Purchase cancelled and stock reversed successfully", "warning")
    except ValueError as e:
        flash(str(e), "warning")
    except Exception:
        flash("Could not cancel this purchase.", "danger")
    return redirect(url_for("purchase.list_purchases"))

@purchase_bp.route("/purchases/edit/<int:id>", methods=["GET", "POST"])
def edit_purchase(id):

    vendors = product_model.get_vendors()
    products = product_model.get_products()

    purchase, purchase_items = purchase_model.get_purchase_by_id(id)
    if not purchase:
        abort(404)

    if request.method == "POST":

        vendor_id = request.form.get("vendor_id")
        vendor_invoice_no = request.form.get("vendor_invoice_no")
        purchase_date = request.form.get("purchase_date")

        # -----------------------------------------
        # Duplicate Vendor Invoice Validation
        # -----------------------------------------

        if purchase_model.purchase_invoice_exists(
            vendor_id,
            vendor_invoice_no,
            exclude_purchase_id=id
        ):

            flash(
                "This Vendor Invoice Number already exists.",
                "danger"
            )

            return render_template(
                "purchases/edit.html",
                purchase=purchase,
                items=purchase_items,
                vendors=vendors,
                products=products,
                **_shop_type_ctx(),
            )

        # -----------------------------------------
        # Read Purchase Items
        # -----------------------------------------

        items = _items_from_form()

        # -----------------------------------------
        # Validation
        # -----------------------------------------

        if not items:

            flash(
                "Please add at least one product.",
                "danger"
            )

            return render_template(
                "purchases/edit.html",
                purchase=purchase,
                items=purchase_items,
                vendors=vendors,
                products=products,
                **_shop_type_ctx(),
            )

        batch_error = _batch_error(items)
        if batch_error:
            flash(batch_error, "danger")
            return render_template(
                "purchases/edit.html",
                purchase=purchase,
                items=purchase_items,
                vendors=vendors,
                products=products,
                **_shop_type_ctx(),
            )

        expiry_error = _expiry_error(items)
        if expiry_error:
            flash(expiry_error, "danger")
            return render_template(
                "purchases/edit.html",
                purchase=purchase,
                items=purchase_items,
                vendors=vendors,
                products=products,
                **_shop_type_ctx(),
            )

        try:

            purchase_model.update_purchase(

                purchase_id=id,
                vendor_id=vendor_id,
                vendor_invoice_no=vendor_invoice_no,
                purchase_date=purchase_date,
                items=items,
                discount=request.form.get("discount", 0)

            )

            flash(
                "Purchase updated successfully.",
                "success"
            )

            return redirect(
                url_for("purchase.list_purchases")
            )

        except Exception as e:

            flash(
                f"Error : {str(e)}",
                "danger"
            )

            return render_template(
                "purchases/edit.html",
                purchase=purchase,
                items=purchase_items,
                vendors=vendors,
                products=products,
                **_shop_type_ctx(),
            )

    return render_template(
        "purchases/edit.html",
        purchase=purchase,
        items=purchase_items,
        vendors=vendors,
        products=products,
        **_shop_type_ctx(),
    )
