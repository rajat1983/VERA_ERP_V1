import logging

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from models import service_model
from utils.product_validate import page_window, parse_page

service_bp = Blueprint("services", __name__)
logger = logging.getLogger(__name__)


def _form_values():
    return {
        "name": request.form.get("name", "").strip(),
        "category": request.form.get("category", "").strip(),
        "unit": request.form.get("unit", "").strip(),
        "price": request.form.get("price", ""),
        "is_active": request.form.get("is_active") == "1",
    }


def _render_form(mode, values, service_id=None, errors=None):
    return render_template(
        "services/form.html",
        mode=mode,
        service=values,
        service_id=service_id,
        units=service_model.UNITS,
        errors=errors or {},
    )


def _field_errors(exc):
    field = getattr(exc, "field", None)
    if not field:
        return {}
    return {field: str(exc)}


@service_bp.route("/services/name-available")
def name_available():
    name = (request.args.get("name") or "").strip()
    exclude = request.args.get("exclude")
    exclude_id = None
    if exclude not in (None, ""):
        try:
            exclude_id = int(exclude)
        except (TypeError, ValueError):
            exclude_id = None
    if not name:
        return jsonify(available=False, error="Name is required.")
    if len(name) > service_model.NAME_MAX:
        return jsonify(available=False, error="Name is too long.")
    taken = service_model.name_exists(name, exclude_id=exclude_id)
    if taken:
        return jsonify(available=False, error="A service with this name already exists.")
    return jsonify(available=True)


@service_bp.route("/services/categories")
def categories():
    q = request.args.get("q", "")
    return jsonify(service_model.search_categories(q))


@service_bp.route("/services/categories/quick-add", methods=["POST"])
def quick_add_category():
    data = request.get_json(silent=True) or request.form
    name = (data.get("name") or "").strip()
    try:
        row = service_model.add_category(name, record_audit=True)
    except ValueError as ex:
        return jsonify(ok=False, error=str(ex)), 400
    except Exception:
        logger.exception("Service category quick-add failed")
        return jsonify(ok=False, error="Could not save category."), 500
    return jsonify(ok=True, id=row["id"], name=row["name"])


@service_bp.route("/services")
def index():
    search = request.args.get("q", "") or ""
    page = parse_page(request.args.get("page", 1))
    per_page = 10
    total = service_model.count_services(search)
    total_pages = (total + per_page - 1) // per_page if total else 1
    if page > total_pages:
        page = total_pages
    offset = (page - 1) * per_page
    rows = service_model.list_services(search, per_page, offset)
    return render_template(
        "services/list.html",
        services=rows,
        page=page,
        total_pages=total_pages,
        total=total,
        q=search,
        per_page=per_page,
        page_numbers=page_window(page, total_pages),
    )


@service_bp.route("/services/add", methods=["GET", "POST"])
def add():
    values = {
        "name": "",
        "category": "",
        "unit": "",
        "price": "",
        "is_active": True,
    }
    if request.method == "POST":
        values = _form_values()
        try:
            service_model.add_service(
                values["name"],
                values["category"],
                values["unit"],
                values["price"],
                values["is_active"],
                record_audit=True,
            )
            flash("Service created.", "success")
            if request.form.get("action") == "another":
                return redirect(url_for("services.add"))
            return redirect(url_for("services.index"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return _render_form("create", values, errors=_field_errors(exc))
        except Exception:
            logger.exception("Service create failed")
            flash("Could not save the service. Try again.", "danger")
        return _render_form("create", values)
    return _render_form("create", values)


@service_bp.route("/services/<int:id>/edit", methods=["GET", "POST"])
def edit(id):
    row = service_model.get_service(id)
    if not row:
        flash("Service not found.", "danger")
        return redirect(url_for("services.index"))
    if request.method == "POST":
        values = _form_values()
        try:
            service_model.update_service(
                id,
                values["name"],
                values["category"],
                values["unit"],
                values["price"],
                values["is_active"],
                record_audit=True,
            )
            flash("Service updated.", "success")
            return redirect(url_for("services.index"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return _render_form("edit", values, service_id=id, errors=_field_errors(exc))
        except Exception:
            logger.exception("Service update failed")
            flash("Could not update the service. Try again.", "danger")
            return _render_form("edit", values, service_id=id)
    return _render_form("edit", row, service_id=id)


@service_bp.route("/services/<int:id>/delete", methods=["POST"])
def delete(id):
    try:
        outcome = service_model.delete_service(id, record_audit=True)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("services.index"))
    except Exception:
        logger.exception("Service delete failed")
        flash("Could not delete the service. Try again.", "danger")
        return redirect(url_for("services.index"))
    if outcome == "deactivated":
        flash("This service is used on past POS sales, so it was kept and marked inactive.", "warning")
    else:
        flash("Service deleted.", "warning")
    return redirect(url_for("services.index"))
