"""Send one HTML message. SMTP secrets stay in this module."""

import os
import smtplib
import socket
from email.message import EmailMessage

from utils.mailer import send_email
from utils.settings_crypto import decrypt_secret


def deliver(to_email, subject, html_content, smtp):
    """Return (ok, error). smtp is None when platform SMTP is not enabled."""
    if not to_email:
        return False, "Missing recipient."
    if smtp:
        return _smtp_send(to_email, subject, html_content, smtp)
    if send_email(to_email, subject, html_content):
        return True, ""
    return False, "The mail server could not be reached."


def _smtp_send(to_email, subject, html_content, smtp):
    host = (smtp.get("smtp_host") or "").strip()
    if not host:
        return False, "SMTP host is not configured."
    try:
        port = int(smtp.get("smtp_port") or 587)
    except (TypeError, ValueError):
        return False, "SMTP port is invalid."
    password = ""
    stored = smtp.get("smtp_password") or ""
    if stored:
        try:
            password = decrypt_secret(stored)
        except ValueError:
            return False, "Stored SMTP credentials could not be read."
    message = EmailMessage()
    from_email = (smtp.get("from_email") or os.environ.get("MAIL_FROM") or "noreply@vera-erp.local").strip()
    from_name = (smtp.get("from_name") or "VERA ERP").strip()
    message["From"] = "%s <%s>" % (from_name, from_email) if from_name else from_email
    message["To"] = to_email
    message["Subject"] = subject
    message.set_content("This email requires HTML support.")
    message.add_alternative(html_content or "", subtype="html")
    encryption = (smtp.get("encryption") or "starttls").strip().lower()
    try:
        if encryption == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=12)
        else:
            server = smtplib.SMTP(host, port, timeout=12)
        with server:
            server.ehlo()
            if encryption == "starttls":
                server.starttls()
                server.ehlo()
            username = (smtp.get("smtp_username") or "").strip()
            if username:
                server.login(username, password)
            server.send_message(message)
        return True, ""
    except (OSError, smtplib.SMTPException, socket.error) as exc:
        return False, "Email delivery failed."
    finally:
        password = ""
