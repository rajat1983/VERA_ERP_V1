from flask import Blueprint, abort, g, render_template, request, redirect, url_for, flash
from models import purchase_model
from models import vendor_model
from models import product_model
from models.purchase_cancel import cancel_purchase
from utils.audit import write_audit
from utils.permissions import can
from utils.product_validate import parse_page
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


def _purchase_lookups(vendor_id=None):
    vid = vendor_id or request.form.get("vendor_id")
    selected = None
    if vid:
        try:
            selected = vendor_model.get_vendor(int(vid))
        except (TypeError, ValueError):
            selected = None
    return {
        "vendors": product_model.get_vendors(),
        "products": product_model.get_products(),
        "selected_vendor": selected,
        **_shop_type_ctx(),
    }


def _attach_product_names(items):
    for item in items:
        if item.get("product_name"):
            continue
        try:
            product = product_model.get_product(int(str(item.get("product_id") or "").strip() or 0))
        except Exception:
            product = None
        item["product_name"] = product["name"] if product else ""
        if product and item.get("qty") in (None, ""):
            pass
    return items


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
        if not str(product_id or "").strip():
            continue
        qty = qtys[i] if i < len(qtys) else ""
        price = prices[i] if i < len(prices) else ""
        tax = taxes[i] if i < len(taxes) else ""
        mrp = mrps[i] if i < len(mrps) else ""
        selling = sellings[i] if i < len(sellings) else ""
        batch = (batches[i] if i < len(batches) else "").strip()
        expiry = (expiries[i] if i < len(expiries) else "").strip()
        items.append(
            {
                "product_id": str(product_id).strip(),
                "qty": qty,
                "quantity": qty,
                "price": price,
                "tax_rate": tax,
                "mrp": mrp,
                "selling_price": selling,
                "batch_no": batch or None,
                "expiry_date": expiry or None,
            }
        )
    return _attach_product_names(items)


def _render_add(purchase_no, items=None):
    vendor_id = request.form.get("vendor_id")
    return render_template(
        "purchases/add.html",
        purchase_no=purchase_no,
        items=items or [],
        form=request.form,
        **_purchase_lookups(vendor_id),
    )


def _render_edit(purchase, db_items, items=None):
    vendor_id = request.form.get("vendor_id") or (purchase.get("vendor_id") if purchase else None)
    lines = items if items is not None else db_items
    return render_template(
        "purchases/edit.html",
        purchase=purchase,
        items=lines,
        form=request.form if request.method == "POST" else None,
        **_purchase_lookups(vendor_id),
    )


@purchase_bp.route("/purchases")
def list_purchases():
    search = request.args.get("q", "") or ""
    per_page = 10
    total = purchase_model.get_purchase_count(search)
    total_pages = (total + per_page - 1) // per_page if total else 1
    page = parse_page(request.args.get("page", 1))
    if page > total_pages:
        page = total_pages
    offset = (page - 1) * per_page
    purchases = purchase_model.get_all_purchases(search, per_page, offset)
    return render_template(
        "purchases/list.html",
        purchases=purchases,
        page=page,
        total_pages=total_pages,
        q=search,
    )


@purchase_bp.route("/purchases/add", methods=["GET", "POST"])
def add_purchase():
    purchase_no = purchase_model.generate_purchase_number()
    if request.method == "POST":
        items = _items_from_form()
        try:
            purchase_model.create_purchase(
                purchase_no,
                request.form.get("vendor_id"),
                request.form.get("vendor_invoice_no"),
                request.form.get("purchase_date"),
                items,
                discount=request.form.get("discount", 0),
            )
            flash("Purchase added & stock updated successfully.", "success")
            return redirect(url_for("purchase.list_purchases"))
        except ValueError as ex:
            flash(str(ex), "danger")
            return _render_add(purchase_no, items)
        except Exception:
            flash("Could not save this purchase.", "danger")
            return _render_add(purchase_no, items)
    return _render_add(purchase_no)


@purchase_bp.route("/purchases/view/<int:id>")
def view_purchase(id):
    purchase, items = purchase_model.get_purchase_by_id(id)
    if not purchase:
        abort(404)
    purchase, items = purchase_model.present_purchase_view(purchase, items)
    cancelled = str(purchase.get("status") or "").strip().lower() == "cancelled"
    return render_template(
        "purchases/view.html",
        purchase=purchase,
        items=items,
        can_edit=bool(can("edit", "purchase") and not cancelled),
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
    purchase, purchase_items = purchase_model.get_purchase_by_id(id)
    if not purchase:
        abort(404)
    if request.method == "POST":
        items = _items_from_form()
        try:
            purchase_model.update_purchase(
                purchase_id=id,
                vendor_id=request.form.get("vendor_id"),
                vendor_invoice_no=request.form.get("vendor_invoice_no"),
                purchase_date=request.form.get("purchase_date"),
                items=items,
                discount=request.form.get("discount", 0),
            )
            flash("Purchase updated successfully.", "success")
            return redirect(url_for("purchase.list_purchases"))
        except ValueError as ex:
            flash(str(ex), "danger")
            return _render_edit(purchase, purchase_items, items)
        except Exception:
            flash("Could not save this purchase.", "danger")
            return _render_edit(purchase, purchase_items, items)
    return _render_edit(purchase, purchase_items)
