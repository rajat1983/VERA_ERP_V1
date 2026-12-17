import logging

from flask import Blueprint, abort, jsonify, render_template, request, session, url_for

from models import company_model, pos_model
from utils.audit import write_audit
from utils.permissions import can

logger = logging.getLogger(__name__)

pos_bp = Blueprint("pos", __name__)


def _user_id():
    return session.get("user_id")


def _require_pos_write():
    if not (can("create", "sales") or can("create", "pos")):
        abort(403)


@pos_bp.route("/pos")
def index():
    company = company_model.get_company() or {}
    try:
        session_info = pos_model.current_session(_user_id())
        categories = pos_model.categories()
    except Exception:
        logger.exception("POS page failed to load")
        session_info = None
        categories = []
    return render_template(
        "pos/index.html",
        company=company,
        session_info=session_info,
        categories=categories,
    )


@pos_bp.route("/pos/catalog")
def catalog():
    kind = request.args.get("kind", "product")
    category = request.args.get("category", "")
    search = request.args.get("q", "")
    try:
        return jsonify(pos_model.catalog(kind, category, search))
    except Exception:
        logger.exception("POS catalog failed")
        return jsonify(error="Could not load the catalog."), 500


@pos_bp.route("/pos/session")
def session_status():
    try:
        return jsonify(pos_model.current_session(_user_id()) or {})
    except Exception:
        logger.exception("POS session lookup failed")
        return jsonify(error="Could not load the session."), 500


@pos_bp.route("/pos/session/start", methods=["POST"])
def session_start():
    _require_pos_write()
    if not _user_id():
        return jsonify(ok=False, error="Sign in required."), 401
    info = pos_model.start_session(_user_id())
    write_audit("CREATE", "pos", "session", info.get("id"), "start day")
    return jsonify(ok=True, session=info)


@pos_bp.route("/pos/session/close", methods=["POST"])
def session_close():
    _require_pos_write()
    if not can("adjust") and not can("admin"):
        abort(403)
    data = request.get_json(silent=True) or request.form
    try:
        result = pos_model.close_session(
            _user_id(),
            data.get("opening_float") or 0,
            data.get("counted_cash"),
        )
    except ValueError as ex:
        if request.is_json:
            return jsonify(ok=False, error=str(ex)), 400
        from flask import flash, redirect
        flash(str(ex), "warning")
        return redirect(url_for("pos.index"))
    except Exception:
        logger.exception("POS day close failed")
        if request.is_json:
            return jsonify(ok=False, error="Could not close the day."), 400
        from flask import flash, redirect
        flash("Could not close the day.", "danger")
        return redirect(url_for("pos.index"))
    if request.is_json:
        return jsonify(ok=True, **{key: str(value) for key, value in result.items()})
    from flask import flash, redirect
    flash(
        "Day closed. Expected cash %s, counted %s, variance %s."
        % (result["expected_cash"], result["counted_cash"], result["variance"]),
        "success",
    )
    return redirect(url_for("pos.index"))


@pos_bp.route("/pos/complete", methods=["POST"])
def complete():
    _require_pos_write()
    data = request.get_json(silent=True) or {}
    try:
        result = pos_model.complete_sale(
            _user_id(),
            data.get("customer_id"),
            data.get("items") or [],
            data.get("discount_amount") or 0,
            data.get("payment_mode") or "cash",
            data.get("payments") or [],
            data.get("checkout_request_id"),
        )
    except ValueError as ex:
        return jsonify(ok=False, error=str(ex)), 400
    except Exception:
        logger.exception("POS checkout failed")
        return jsonify(ok=False, error="Could not complete the sale."), 400
    result["print_url"] = url_for("sales.pos_sale_view", pos_id=result["id"], print=1)
    result["pdf_url"] = url_for("sales.pos_sale_pdf", pos_id=result["id"])
    result["pdf_filename"] = "%s.pdf" % result["bill_no"]
    return jsonify(ok=True, **result)
