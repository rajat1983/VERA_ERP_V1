import math

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from models import expense_model
from utils.permissions import can

expense_bp = Blueprint("expense", __name__)


@expense_bp.route("/expenses")
def list_expenses():
    page = max(1, int(request.args.get("page") or 1))
    per_page = 25
    total = expense_model.count_expenses()
    pages = max(1, math.ceil(total / per_page))
    if page > pages:
        page = pages
    rows = expense_model.list_expenses(per_page, (page - 1) * per_page)
    return render_template("expenses/list.html", rows=rows, page=page, pages=pages, total=total)


@expense_bp.route("/expenses/add", methods=["GET", "POST"])
def add_expense():
    if not can("create"):
        abort(403)
    if request.method == "POST":
        lines = []
        descriptions = request.form.getlist("description")
        amounts = request.form.getlist("amount")
        rates = request.form.getlist("tax_rate")
        for index, description in enumerate(descriptions):
            lines.append(
                {
                    "description": description,
                    "amount": amounts[index] if index < len(amounts) else "",
                    "tax_rate": rates[index] if index < len(rates) else "0",
                }
            )
        try:
            expense_id = expense_model.create_expense(
                request.form.get("expense_date"),
                request.form.get("paid_from"),
                request.form.get("notes"),
                lines,
                session.get("user_id"),
            )
            flash("Expense recorded.", "success")
            return redirect(url_for("expense.view_expense", expense_id=expense_id))
        except ValueError as exc:
            flash(str(exc), "warning")
        except Exception:
            flash("Could not save the expense.", "danger")
    return render_template("expenses/add.html")


@expense_bp.route("/expenses/<int:expense_id>")
def view_expense(expense_id):
    header, lines = expense_model.get_expense(expense_id)
    if not header:
        abort(404)
    return render_template("expenses/view.html", expense=header, lines=lines)
