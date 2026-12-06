from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for

from models import inventory_model, product_model
from utils.product_validate import parse_page

inventory_bp = Blueprint("inventory", __name__)

STOCK_PAGE_SIZE = 25
MOVEMENT_PAGE_SIZE = 20


@inventory_bp.route("/stock")
def stock_on_hand():
    search = request.args.get("q", "")
    page = parse_page(request.args.get("page"))
    match_total = inventory_model.get_stock_count(search)
    total_pages = (match_total + STOCK_PAGE_SIZE - 1) // STOCK_PAGE_SIZE if match_total else 1
    if page > total_pages:
        page = total_pages
    rows = inventory_model.get_stock_on_hand(search, STOCK_PAGE_SIZE, (page - 1) * STOCK_PAGE_SIZE)
    kpis = inventory_model.get_stock_kpis()
    return render_template(
        "inventory/stock.html",
        rows=rows,
        q=search,
        page=page,
        total_pages=total_pages,
        match_total=match_total,
        product_count=kpis["total"],
        low_count=kpis["low_stock"],
        out_count=kpis["out_of_stock"],
        stock_value=kpis["inventory_value"],
    )


@inventory_bp.route("/stock/low")
def low_stock():
    rows = inventory_model.get_low_stock()
    return render_template("inventory/low.html", rows=rows)


@inventory_bp.route("/stock/adjust", methods=["GET", "POST"])
def adjust_stock():
    products = product_model.get_products()
    if request.method == "POST":
        try:
            inventory_model.adjust_stock(
                request.form["product_id"],
                request.form.get("direction", "in"),
                request.form.get("quantity", 0),
                request.form.get("reason", ""),
            )
            flash("Stock adjustment saved.", "success")
            return redirect(url_for("inventory.stock_on_hand"))
        except (ValueError, TypeError) as e:
            flash(str(e), "warning")
        except Exception:
            flash("Could not save the adjustment.", "danger")
    return render_template(
        "inventory/adjust.html",
        products=products,
        today=date.today().isoformat(),
    )


@inventory_bp.route("/stock-movements")
def list_movements():
    search = request.args.get("q", "") or ""
    page = parse_page(request.args.get("page"))
    total = inventory_model.get_movement_count(search)
    total_pages = (total + MOVEMENT_PAGE_SIZE - 1) // MOVEMENT_PAGE_SIZE if total else 1
    if page > total_pages:
        page = total_pages
    rows = inventory_model.get_movements(search, MOVEMENT_PAGE_SIZE, (page - 1) * MOVEMENT_PAGE_SIZE)
    return render_template(
        "inventory/movements.html",
        rows=rows,
        page=page,
        total_pages=total_pages,
        q=search,
        total=total,
    )
