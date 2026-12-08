import logging

from flask import Blueprint, flash, redirect, render_template, request, url_for

from models import company_model
from utils.auth import admin_required
from utils.company_validate import FIELDS, CompanyValidationError

logger = logging.getLogger(__name__)

settings_bp = Blueprint("settings", __name__)


def _form_values(source):
    source = source or {}
    return {key: source.get(key) if source.get(key) is not None else "" for key in FIELDS}


@settings_bp.route("/settings", methods=["GET", "POST"])
@admin_required
def company_settings():
    company = _form_values(company_model.get_company())
    errors = {}
    if request.method == "POST":
        company = _form_values(request.form)
        try:
            company_model.save_company(request.form)
            flash("Shop details saved.", "success")
            return redirect(url_for("settings.company_settings"))
        except CompanyValidationError as exc:
            errors = exc.errors
            flash("Shop details were not saved. Check the fields below.", "danger")
        except Exception:
            logger.exception("Shop details save failed")
            flash("Could not save shop details.", "danger")
    return render_template("settings/company.html", company=company, errors=errors)
