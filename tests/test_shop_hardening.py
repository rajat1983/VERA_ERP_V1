import inspect

from controllers import customer_controller, employee_controller, product_controller, sales_controller, vendor_controller


def test_master_delete_routes_are_post_only():
    sources = [
        inspect.getsource(product_controller.delete),
        inspect.getsource(customer_controller.delete),
        inspect.getsource(vendor_controller.delete_vendor),
        inspect.getsource(employee_controller.delete),
    ]
    for source in sources:
        assert 'methods=["POST"]' in source or "methods=['POST']" in source


def test_sale_view_uses_abort():
    source = inspect.getsource(sales_controller.sale_view)
    assert "abort(404)" in source


def test_sales_list_cancel_uses_confirmation_popup():
    from pathlib import Path

    listing = Path("templates/sales/sale_list.html").read_text(encoding="utf-8")
    assert "cancel_pos_sale" in listing
    assert "cancel_sale" in listing
    macro = Path("templates/_macros.html").read_text(encoding="utf-8")
    assert "js-confirm-post" in macro
    assert "data-confirm" in macro
    assert "onsubmit=" not in macro
    common = Path("static/js/common.js").read_text(encoding="utf-8")
    assert "js-confirm-post" in common
    assert "Yes, cancel" in common
    assert "showCancelButton" in common
