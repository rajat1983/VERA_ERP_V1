import math

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from models import credit_note_model
from utils.idempotency import parse_request_id

credit_note_bp = Blueprint("credit_note", __name__)


@credit_note_bp.route("/credit-notes")
def list_credit_notes():
    page = max(1, int(request.args.get("page") or 1))
    per_page = 25
    rows = credit_note_model.list_credit_notes(per_page, (page - 1) * per_page)
    total = len(rows)
    pages = max(1, math.ceil(max(total, 1) / per_page)) if total else 1
    return render_template("credit_notes/list.html", rows=rows, page=page, pages=pages)


@credit_note_bp.route("/credit-notes/add", methods=["GET", "POST"])
def add_credit_note():
    if request.method == "POST":
        try:
            credit_id, replayed = credit_note_model.create_credit_note(
                request.form.get("source_type"),
                request.form.get("document_no"),
                request.form.get("amount"),
                request.form.get("goods_returned") == "1",
                request.form.get("reason"),
                parse_request_id(request.form.get("client_request_id"), required=True),
                session.get("user_id"),
                request.form.get("credit_date"),
            )
            flash("Credit note already recorded." if replayed else "Credit note recorded.", "success")
            return redirect(url_for("credit_note.list_credit_notes"))
        except ValueError as exc:
            flash(str(exc), "warning")
        except Exception:
            flash("Could not save the credit note.", "danger")
    return render_template("credit_notes/add.html", credit_id=None)
