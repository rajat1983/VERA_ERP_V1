import logging

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from models import notification_model
from services.notifications.engine import (
    FUTURE_EVENTS,
    render_text,
    retry_log,
    tokens_for,
    unknown_tokens,
)
from services.notifications.delivery import deliver

logger = logging.getLogger(__name__)

notification_bp = Blueprint("notifications", __name__, url_prefix="/platform/notifications")

_SAMPLE = {
    "shop_name": "Sample Shop",
    "shop_code": "SHOP1001",
    "admin_name": "Asha Rao",
    "admin_email": "asha@example.com",
    "username": "asha",
    "login_url": "https://example.com/login",
    "activation_url": "https://example.com/setup/sample-token",
    "plan_name": "12 months",
    "plan_start_date": "2026-12-01",
    "plan_end_date": "2027-12-01",
    "super_admin_name": "Super Admin",
}


@notification_bp.route("")
def index():
    return render_template(
        "platform/notifications/list.html",
        templates=notification_model.list_templates(),
        events=notification_model.list_events(),
        future_events=FUTURE_EVENTS,
    )


@notification_bp.route("/<int:template_id>", methods=["GET", "POST"])
def edit(template_id):
    template = notification_model.get_template(template_id)
    if not template:
        abort(404)
    allowed = tokens_for(template["recipient_kind"])
    preview_html = ""
    preview_subject = ""
    if request.method == "POST":
        action = (request.form.get("action") or "save").strip()
        name = (request.form.get("name") or "").strip()
        subject = (request.form.get("subject") or "").strip()
        body = request.form.get("body_html") or ""
        enabled = request.form.get("is_enabled") == "1"
        try:
            if not name or len(name) > 80:
                raise ValueError("Enter a template name up to 80 characters.")
            if not subject or len(subject) > 200:
                raise ValueError("Enter a subject up to 200 characters.")
            if not body.strip() or len(body) > 20000:
                raise ValueError("Enter the email body.")
            bad = unknown_tokens(subject + "\n" + body, allowed)
            if bad:
                raise ValueError("Unsupported token: %s." % ", ".join(bad))
            if action == "preview":
                preview_subject = render_text(subject, _SAMPLE, allowed)
                preview_html = render_text(body, _SAMPLE, allowed)
            elif action == "test":
                test_to = (request.form.get("test_email") or "").strip()
                if "@" not in test_to or len(test_to) > 120:
                    raise ValueError("Enter a test recipient email.")
                rendered_subject = render_text(subject, _SAMPLE, allowed)
                rendered_body = render_text(body, _SAMPLE, allowed)
                ok, error = deliver(test_to, rendered_subject, rendered_body, notification_model.smtp_for_delivery())
                flash("Test email sent." if ok else (error or "Test email failed."), "success" if ok else "danger")
            else:
                notification_model.save_template(template_id, name, subject, body, enabled)
                flash("Template saved.", "success")
                return redirect(url_for("notifications.edit", template_id=template_id))
        except ValueError as exc:
            flash(str(exc), "danger")
        template = dict(template)
        template.update({"name": name, "subject": subject, "body_html": body, "is_enabled": 1 if enabled else 0})
    return render_template(
        "platform/notifications/edit.html",
        template=template,
        tokens=allowed,
        preview_subject=preview_subject,
        preview_html=preview_html,
    )


@notification_bp.route("/history")
def history():
    return render_template("platform/notifications/history.html", logs=notification_model.list_logs())


@notification_bp.route("/history/<int:log_id>/retry", methods=["POST"])
def retry(log_id):
    try:
        retry_log(log_id)
        flash("Notification retry finished. Check the history for the result.", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    except Exception:
        logger.exception("Notification retry failed")
        flash("Could not retry that notification.", "danger")
    return redirect(url_for("notifications.history"))


@notification_bp.route("/email", methods=["GET", "POST"])
def email_settings():
    if request.method == "POST":
        try:
            port = int(request.form.get("smtp_port") or 587)
            if port < 1 or port > 65535:
                raise ValueError("Enter a valid SMTP port.")
            encryption = (request.form.get("encryption") or "starttls").strip().lower()
            if encryption not in ("none", "starttls", "ssl"):
                raise ValueError("Choose an encryption mode.")
            from_email = (request.form.get("from_email") or "").strip()
            if request.form.get("is_enabled") == "1" and (not request.form.get("smtp_host") or "@" not in from_email):
                raise ValueError("Enabled mail needs an SMTP host and sender email.")
            notification_model.save_email_settings(
                {
                    "is_enabled": request.form.get("is_enabled") == "1",
                    "smtp_host": (request.form.get("smtp_host") or "").strip(),
                    "smtp_port": port,
                    "smtp_username": (request.form.get("smtp_username") or "").strip(),
                    "smtp_password": request.form.get("smtp_password") or "",
                    "encryption": encryption,
                    "from_email": from_email,
                    "from_name": (request.form.get("from_name") or "").strip(),
                }
            )
            flash("Email settings saved.", "success")
            return redirect(url_for("notifications.email_settings"))
        except ValueError as exc:
            flash(str(exc), "danger")
        except Exception:
            logger.exception("Email settings save failed")
            flash("Could not save email settings.", "danger")
    return render_template("platform/notifications/email.html", settings=notification_model.get_email_settings())
