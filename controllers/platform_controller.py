import logging

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from models import platform_settings_model, platform_user_model, subscription_model, tenant_model, user_model
from utils.plan_validate import plan_form_from_plan, plan_form_from_request
from utils.audit import write_audit
from utils.shop_type import SHOP_TYPES, label as shop_type_label
from utils.tenant import bind_platform_session

platform_bp = Blueprint("platform", __name__, url_prefix="/platform")
logger = logging.getLogger(__name__)


@platform_bp.route("/login", methods=["GET", "POST"])
def login():
    if session.get("platform_user_id") and request.method == "GET":
        return redirect(url_for("platform.home"))
    if request.method == "POST":
        user = platform_user_model.authenticate(
            request.form.get("email", ""),
            request.form.get("password", ""),
        )
        if not user:
            flash("Invalid email or password.", "danger")
            return render_template("platform/login.html")
        bind_platform_session(user)
        write_audit("LOGIN", "platform", "user", user["id"], user["email"])
        return redirect(url_for("platform.home"))
    return render_template("platform/login.html")


@platform_bp.route("/logout", methods=["POST"])
def logout():
    write_audit("LOGOUT", "platform", "user", session.get("platform_user_id"))
    session.clear()
    flash("Logged out.", "success")
    return redirect(url_for("platform.login"))


@platform_bp.route("/")
def home():
    try:
        from services.notifications.engine import send_expiry_reminders

        send_expiry_reminders()
    except Exception:
        logger.exception("Expiry reminders failed")
    return render_template(
        "platform/home.html",
        counts=tenant_model.counts(),
        subscriptions=subscription_model.overview_counts(),
        collected=subscription_model.collected_cash(),
        webhook_failures=subscription_model.recent_webhook_failures(),
    )


@platform_bp.route("/shops")
def shops():
    q = request.args.get("q", "")
    status = request.args.get("status", "")
    if status not in ("", "active", "suspended"):
        status = ""
    rows = tenant_model.list_tenants(status=status or None, search=q)
    return render_template(
        "platform/shops.html",
        shops=rows,
        q=q,
        status=status,
        shop_type_label=shop_type_label,
    )


def _shop_form(data=None):
    source = data or request.form
    return {
        "name": source.get("name", ""),
        "shop_code": source.get("shop_code", ""),
        "owner_name": source.get("owner_name", ""),
        "owner_email": source.get("owner_email", ""),
        "owner_username": source.get("owner_username", ""),
        "shop_type": source.get("shop_type", "general"),
    }


@platform_bp.route("/shops/add", methods=["GET", "POST"])
def shop_add():
    form = _shop_form()
    if request.method != "POST":
        return render_template("platform/shop_form.html", form=form, shop_types=SHOP_TYPES)
    try:
        payload = tenant_model.parse_shop_create_form(request.form)
        tenant = tenant_model.provision_shop(payload)
    except ValueError as exc:
        flash(str(exc), "danger")
        return render_template("platform/shop_form.html", form=form, shop_types=SHOP_TYPES)
    except Exception:
        logger.exception("Shop provisioning failed")
        flash("Could not create shop. Try again.", "danger")
        return render_template("platform/shop_form.html", form=form, shop_types=SHOP_TYPES)
    write_audit("CREATE", "platform", "tenant", tenant["id"], tenant["shop_code"])
    flash(
        "Shop %s created. Activate a plan after payment is verified." % tenant["shop_code"],
        "success",
    )
    return redirect(url_for("platform.shop_view", id=tenant["id"]))


@platform_bp.route("/shops/<int:id>")
def shop_view(id):
    shop = tenant_model.get_by_id(id)
    if not shop:
        abort(404)
    users = tenant_model.list_shop_users(id)
    access = subscription_model.access(id)
    plans = subscription_model.list_plans()
    events = subscription_model.list_events(id)
    return render_template(
        "platform/shop_view.html",
        shop=shop,
        users=users,
        access=access,
        plans=plans,
        events=events,
        seats_used=user_model.count_seat_users(id),
        format_price=subscription_model.format_price,
        shop_types=SHOP_TYPES,
        shop_type_label=shop_type_label,
    )


@platform_bp.route("/shops/<int:id>/type", methods=["POST"])
def shop_type(id):
    shop = tenant_model.get_by_id(id)
    if not shop:
        abort(404)
    try:
        code = tenant_model.set_shop_type(id, request.form.get("shop_type"))
        flash("Shop type updated.", "success")
        write_audit("UPDATE", "platform", "tenant", id, code)
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("platform.shop_view", id=id))


@platform_bp.route("/shops/<int:id>/subscription", methods=["POST"])
def shop_subscription(id):
    shop = tenant_model.get_by_id(id)
    if not shop:
        abort(404)
    action = (request.form.get("action") or "").strip().lower()
    try:
        if action == "activate":
            subscription_model.activate(id, request.form.get("plan_id"), note="Marked paid by Super Admin")
            from services.notifications.engine import notify_plan_activated, notify_shop_registered
            notify_shop_registered(id, session.get("platform_user_id"))
            notify_plan_activated(id, session.get("platform_user_id"))
            flash("Subscription activated.", "success")
        elif action == "extend":
            subscription_model.extend(id, note="Extended by Super Admin")
            flash("Subscription extended.", "success")
        elif action == "suspend":
            subscription_model.set_subscription_status(id, "suspended", "Suspended by Super Admin")
            flash("Subscription suspended.", "success")
        else:
            flash("Unknown subscription action.", "danger")
    except ValueError as exc:
        flash(str(exc), "danger")
    write_audit("UPDATE", "platform", "subscription", id, action)
    return redirect(url_for("platform.shop_view", id=id))


@platform_bp.route("/shops/<int:id>/seats", methods=["POST"])
def shop_seats(id):
    shop = tenant_model.get_by_id(id)
    if not shop:
        abort(404)
    try:
        rupees = request.form.get("extra_user_price_rupees")
        price_paise = None if rupees in (None, "") else int(round(float(rupees) * 100))
        subscription_model.set_extra_seats(
            id,
            request.form.get("extra_users") or 0,
            price_paise,
        )
        flash("Shop user seats updated.", "success")
    except (TypeError, ValueError) as exc:
        flash(str(exc) if str(exc) else "Enter a valid extra user count and price.", "danger")
    write_audit("UPDATE", "platform", "seats", id, request.form.get("extra_users"))
    return redirect(url_for("platform.shop_view", id=id))


@platform_bp.route("/plans")
def plans():
    return render_template(
        "platform/plans.html",
        plans=subscription_model.list_plans(include_inactive=True),
        format_price=subscription_model.format_price,
    )


@platform_bp.route("/plans/<int:id>", methods=["GET", "POST"])
def plan_edit(id):
    plan = subscription_model.get_plan(id)
    if not plan:
        abort(404)
    form = plan_form_from_plan(plan)
    if request.method == "POST":
        form = plan_form_from_request(request.form)
        try:
            payload = subscription_model.parse_plan_form(request.form)
            subscription_model.update_plan(id, payload)
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("platform/plan_form.html", plan=plan, form=form)
        except Exception:
            logger.exception("Plan update failed")
            flash("Could not save the plan. Try again.", "danger")
            return render_template("platform/plan_form.html", plan=plan, form=form)
        write_audit("UPDATE", "platform", "plan", id, plan.get("code"))
        flash("Plan saved.", "success")
        return redirect(url_for("platform.plans"))
    return render_template("platform/plan_form.html", plan=plan, form=form)


@platform_bp.route("/shops/<int:id>/status", methods=["POST"])
def shop_status(id):
    shop = tenant_model.get_by_id(id)
    if not shop:
        abort(404)
    try:
        tenant_model.set_status(id, request.form.get("status"))
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("platform.shop_view", id=id))
    write_audit("UPDATE", "platform", "tenant", id, request.form.get("status"))
    flash("Shop status updated.", "success")
    return redirect(url_for("platform.shop_view", id=id))


@platform_bp.route("/profile", methods=["GET", "POST"])
def profile():
    account = platform_user_model.get_by_id(session.get("platform_user_id"))
    if not account:
        abort(404)
    if request.method == "POST":
        try:
            account = platform_user_model.update_profile(
                account["id"],
                request.form.get("full_name"),
                request.form.get("username"),
                request.form.get("email"),
                request.form.get("mobile"),
                record_audit=True,
            )
        except ValueError as exc:
            flash(str(exc), "danger")
            account = {
                "full_name": request.form.get("full_name"),
                "username": request.form.get("username"),
                "email": request.form.get("email"),
                "mobile": request.form.get("mobile"),
            }
            return render_template("platform/profile.html", account=account)
        session["platform_email"] = account["email"]
        session["full_name"] = account["full_name"]
        flash("Profile saved.", "success")
        return redirect(url_for("platform.profile"))
    return render_template("platform/profile.html", account=account)


@platform_bp.route("/settings", methods=["GET", "POST"])
def settings():
    account = platform_user_model.get_by_id(session.get("platform_user_id"))
    display = platform_settings_model.get_all()
    if request.method == "POST":
        intent = (request.form.get("intent") or "").strip()
        if intent not in ("settings", "account", "password"):
            flash("That action is not allowed.", "danger")
            return redirect(url_for("platform.settings"))
        if intent == "password":
            try:
                platform_user_model.change_own_password(
                    session.get("platform_user_id"),
                    request.form.get("current_password"),
                    request.form.get("new_password"),
                    request.form.get("confirm_password"),
                    record_audit=True,
                )
                session.clear()
                flash("Super Admin password updated. Sign in again.", "success")
                return redirect(url_for("platform.login"))
            except ValueError as exc:
                flash(str(exc), "danger")
            except Exception:
                logger.exception("Super Admin password update failed")
                flash("Could not update the password. Try again.", "danger")
            return redirect(url_for("platform.settings"))
        if intent == "account":
            try:
                saved = platform_user_model.set_login_email(
                    session.get("platform_user_id"),
                    request.form.get("email"),
                    record_audit=True,
                )
                if saved:
                    session["platform_email"] = saved["email"]
                    session["full_name"] = saved.get("full_name") or saved["email"]
                flash("Super Admin email updated.", "success")
            except ValueError as exc:
                flash(str(exc), "danger")
            except Exception:
                logger.exception("Super Admin email update failed")
                flash("Could not update the email. Try again.", "danger")
            return redirect(url_for("platform.settings"))
        try:
            payload = platform_settings_model.parse_settings_form(request.form)
            platform_settings_model.save(payload, record_audit=True)
            flash("Platform settings saved.", "success")
            return redirect(url_for("platform.settings"))
        except ValueError as exc:
            flash(str(exc), "danger")
            display.update(
                {
                    "default_grace_days": request.form.get("default_grace_days") or display.get("default_grace_days"),
                    "support_email": request.form.get("support_email") or "",
                    "platform_gstin": request.form.get("platform_gstin") or "",
                    "razorpay_key_id": request.form.get("razorpay_key_id") or "",
                }
            )
            return render_template(
                "platform/settings.html",
                settings=display,
                account=account,
            )
        except Exception:
            logger.exception("Platform settings save failed")
            flash("Could not save settings. Try again.", "danger")
            return redirect(url_for("platform.settings"))
    return render_template(
        "platform/settings.html",
        settings=display,
        account=account,
    )
