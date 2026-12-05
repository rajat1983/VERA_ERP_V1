from flask import Blueprint, flash, render_template, request

from services.dashboard.dashboard_service import DashboardService

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/dashboard")
def dashboard():
    dashboard_data = DashboardService.load_dashboard(
        request.args.get("from_date"),
        request.args.get("to_date"),
        request.args.get("range"),
    )
    warning = dashboard_data.get("date_warning")
    if warning:
        flash(warning, "warning")
    if dashboard_data.get("dashboard_error"):
        flash(dashboard_data["dashboard_error"], "danger")
    return render_template("dashboard.html", **dashboard_data)
