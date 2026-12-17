from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from models import subscription_model, tenant_model, user_model
from utils.audit import (
    clear_failures,
    is_locked,
    record_failure,
    record_reset_request,
    record_signup,
    reset_request_blocked,
    signup_blocked,
    write_audit,
)
from utils.auth import safe_next
from utils.mailer import send_email, ADMIN_EMAIL
from utils.tenant import bind_shop_session
from utils.uploads import save_user_photo

auth_bp = Blueprint("auth", __name__)


def _login_vars():
    return {}


def _send_html(to_email, subject, template, **context):
    html = render_template(template, **context)
    return send_email(to_email, subject, html)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id") and request.method == "GET":
        return redirect(url_for("dashboard.dashboard"))
    if request.method == "POST":
        if is_locked():
            flash("Too many failed sign-in attempts. Try again in 15 minutes.", "danger")
            return render_template("auth/login.html", **_login_vars())
        user = user_model.authenticate(
            request.form.get("shop_code", "").strip(),
            request.form.get("username", "").strip(),
            request.form.get("password", ""),
        )
        blocked = user_model.login_blocked_reason(user)
        if blocked:
            record_failure()
            flash(blocked, "danger")
            return render_template("auth/login.html", **_login_vars())
        clear_failures()
        bind_shop_session(user, user["tenant"])
        write_audit("LOGIN", "auth", "user", user["id"])
        nxt = safe_next(request.args.get("next") or request.form.get("next"), url_for("dashboard.dashboard"))
        return redirect(nxt)
    return render_template("auth/login.html", **_login_vars())


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("dashboard.dashboard"))
    form = {
        "full_name": request.form.get("full_name", ""),
        "email": request.form.get("email", ""),
        "mobile": request.form.get("mobile", ""),
        "username": request.form.get("username", ""),
        "shop_code": request.form.get("shop_code", ""),
    }
    if request.method == "POST":
        try:
            confirm = request.form.get("confirm_password") or ""
            password = request.form.get("password") or ""
            if password != confirm:
                raise ValueError("Password and confirmation do not match.")
            created = user_model.register_user(
                form["full_name"],
                form["email"],
                form["mobile"],
                form["username"],
                password,
                form["shop_code"],
            )
            photo = save_user_photo(request.files.get("photo"), created["id"])
            if photo:
                user_model.set_user_photo(created["id"], photo)
            _send_html(
                created["email"],
                "VERA ERP registration received",
                "emails/registration_pending.html",
                name=created["full_name"],
            )
            _send_html(
                ADMIN_EMAIL,
                "VERA ERP: new user pending approval",
                "emails/registration_admin.html",
                name=created["full_name"],
                username=created["username"],
                email=created["email"],
            )
            write_audit("REGISTER", "auth", "user", created["id"], created["username"])
            flash("Registration submitted. An admin must approve your account before you can sign in.", "success")
            return redirect(url_for("auth.login"))
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            flash("Could not complete registration.", "danger")
    return render_template("auth/register.html", form=form)


@auth_bp.route("/signup", methods=["GET", "POST"])
def signup():
    if session.get("user_id"):
        return redirect(url_for("dashboard.dashboard"))
    plans = subscription_model.list_plans(public_only=True)
    form = {
        "shop_name": request.form.get("shop_name", ""),
        "plan_id": request.form.get("plan_id", ""),
        "owner_name": request.form.get("owner_name", ""),
        "owner_email": request.form.get("owner_email", ""),
        "owner_username": request.form.get("owner_username", ""),
        "shop_type": request.form.get("shop_type", "general"),
    }
    from utils.shop_type import SHOP_TYPES
    launch_types = tuple(pair for pair in SHOP_TYPES if pair[0] != "medicine")
    if request.method != "POST":
        return render_template("auth/signup.html", form=form, plans=plans, shop_types=launch_types)
    if signup_blocked():
        flash("Too many shop signups from this network. Try again in 15 minutes.", "danger")
        return render_template("auth/signup.html", form=form, plans=plans, shop_types=launch_types)
    record_signup()
    if (form.get("shop_type") or "").strip().lower() == "medicine":
        flash("Medicine shops are not open for signup yet.", "danger")
        return render_template("auth/signup.html", form=form, plans=plans, shop_types=launch_types)
    tenant = None
    try:
        if not plans:
            raise ValueError("No public plans are available. Contact the platform operator.")
        tenant = tenant_model.create_tenant(form["shop_name"], shop_type=form["shop_type"])
        roles = {r["name"]: r["id"] for r in user_model.list_roles()}
        if "admin" not in roles:
            raise ValueError("Admin role is missing.")
        user_model.create_user(
            form["owner_username"],
            request.form.get("owner_password", ""),
            roles["admin"],
            is_active=1,
            full_name=form["owner_name"],
            email=form["owner_email"],
            tenant_id=tenant["id"],
        )
        subscription_model.ensure_pending(tenant["id"], int(form["plan_id"]))
    except ValueError as exc:
        if tenant:
            tenant_model.delete_tenant(tenant["id"])
        flash(str(exc), "danger")
        return render_template("auth/signup.html", form=form, plans=plans, shop_types=launch_types)
    except Exception:
        if tenant:
            tenant_model.delete_tenant(tenant["id"])
        flash("Could not create the shop. Try a different username or email.", "danger")
        return render_template("auth/signup.html", form=form, plans=plans, shop_types=launch_types)
    write_audit("CREATE", "signup", "tenant", tenant["id"], tenant["shop_code"])
    flash(
        f"Shop created. Your shop code is {tenant['shop_code']}. Sign in after Super Admin activates the plan.",
        "success",
    )
    return redirect(url_for("auth.login"))


_RESET_SENT = "If that shop account has an email on file, a reset link has been sent. The link works once and expires in 48 hours."
# Temporary while outbound mail is unreliable. Set this to False to remove the on-page password form.
ALLOW_DIRECT_PASSWORD_RESET = True


def _forgot_page(form):
    return render_template(
        "auth/forgot.html",
        form=form,
        allow_direct_reset=ALLOW_DIRECT_PASSWORD_RESET,
    )


@auth_bp.route("/login/forgot", methods=["GET", "POST"])
def forgot_password():
    form = {
        "shop_code": request.form.get("shop_code", ""),
        "username": request.form.get("username", ""),
        "email": request.form.get("email", ""),
    }
    if request.method != "POST":
        return _forgot_page(form)
    if request.form.get("intent") == "direct":
        return _direct_password_reset(form)
    if reset_request_blocked():
        flash("Too many reset requests from this network. Try again in 15 minutes.", "danger")
        return _forgot_page(form)
    record_reset_request()
    user = user_model.find_shop_user_for_reset(form["shop_code"], form["username"])
    if user:
        try:
            token = user_model.issue_setup_token(user["id"])
            link = url_for("auth.reset_password", token=token, _external=True)
            html = render_template(
                "emails/password_reset.html",
                shop_code=user["shop_code"],
                username=user["username"],
                link=link,
            )
            from models.notification_model import smtp_for_delivery
            from services.notifications.delivery import deliver

            deliver(user["email"], "Reset your VERA ERP password", html, smtp_for_delivery())
            write_audit("UPDATE", "auth", "user", user["id"], "password reset requested")
        except Exception:
            flash("Could not send the reset email. Try again shortly.", "danger")
            return _forgot_page(form)
    flash(_RESET_SENT, "success")
    return redirect(url_for("auth.login"))


def _direct_password_reset(form):
    if not ALLOW_DIRECT_PASSWORD_RESET:
        flash("Set the new password from the reset link sent to your email.", "warning")
        return _forgot_page(form)
    if reset_request_blocked():
        flash("Too many reset requests from this network. Try again in 15 minutes.", "danger")
        return _forgot_page(form)
    record_reset_request()
    password = request.form.get("password") or ""
    confirm = request.form.get("confirm_password") or ""
    try:
        if password != confirm:
            raise ValueError("Password and confirmation do not match.")
        user_id = user_model.set_password_for_shop_user(
            form["shop_code"],
            form["username"],
            form["email"],
            password,
        )
        write_audit("UPDATE", "auth", "user", user_id, "password reset on page")
    except ValueError as exc:
        flash(str(exc), "warning")
        return _forgot_page(form)
    except Exception:
        flash("Could not update the password.", "danger")
        return _forgot_page(form)
    flash("Your password is updated. You can sign in now.", "success")
    return redirect(url_for("auth.login"))


@auth_bp.route("/reset/<token>", methods=["GET", "POST"])
def reset_password(token):
    if request.method == "POST":
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""
        try:
            if password != confirm:
                raise ValueError("Password and confirmation do not match.")
            user_model.reset_password_with_token(token, password)
            flash("Your password is updated. You can sign in now.", "success")
            return redirect(url_for("auth.login"))
        except ValueError as exc:
            flash(str(exc), "warning")
        except Exception:
            flash("Could not reset the password.", "danger")
    return render_template("auth/reset.html", token=token)


@auth_bp.route("/setup/<token>", methods=["GET", "POST"])
def setup_password(token):
    if request.method == "POST":
        try:
            user_model.complete_password_setup(token, request.form.get("password"))
            flash("Your password is set. You can sign in now.", "success")
            return redirect(url_for("auth.login"))
        except ValueError as exc:
            flash(str(exc), "warning")
        except Exception:
            flash("Could not set the password.", "danger")
    return render_template("auth/setup.html")


@auth_bp.route("/activate/<token>", methods=["GET", "POST"])
def activate(token):
    if request.method != "POST":
        return render_template("auth/activate.html", token=token)
    try:
        user_model.activate_by_token(token)
        flash("Your account is active. You can sign in now.", "success")
    except ValueError as e:
        flash(str(e), "warning")
    except Exception:
        flash("Could not activate this account.", "danger")
    return redirect(url_for("auth.login"))


@auth_bp.route("/logout", methods=["POST"])
def logout():
    write_audit("LOGOUT", "auth", "user", session.get("user_id"))
    session.clear()
    flash("Logged out.", "success")
    return redirect(url_for("auth.login"))
