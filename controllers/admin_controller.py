from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from models import admin_model, tenant_model
from utils.auth import admin_required

admin_bp = Blueprint("admin", __name__)


@admin_bp.route("/admin")
@admin_required
def utilities():
    tenant = tenant_model.get_by_id(session.get("tenant_id"))
    return render_template("admin/utilities.html", shop_code=(tenant or {}).get("shop_code") or "")


@admin_bp.route("/admin/clear-transactions", methods=["POST"])
@admin_required
def clear_transactions():
    tenant = tenant_model.get_by_id(session.get("tenant_id"))
    expected = (tenant or {}).get("shop_code") or ""
    typed = (request.form.get("shop_code") or "").strip().upper()
    if not expected or typed != expected.upper():
        flash("Type this shop's code to clear its transactions.", "warning")
        return redirect(url_for("admin.utilities"))
    try:
        admin_model.clear_transaction_data()
        flash("Transaction data cleared.", "success")
    except Exception:
        flash("Could not clear transactions.", "danger")
    return redirect(url_for("dashboard.dashboard"))
