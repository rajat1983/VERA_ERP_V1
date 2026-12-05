import re
from datetime import date, datetime


def invoice_pdf_filename(invoice_no):
    raw = str(invoice_no or "invoice").strip()
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip(".-") or "invoice"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def _txt(value):
    text = "" if value is None else str(value)
    text = (
        text.replace("₹", "Rs.")
        .replace("—", "-")
        .replace("–", "-")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    return text.encode("latin-1", "replace").decode("latin-1")


def _pdf_str(value):
    return (
        _txt(value)
        .replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def _money(value):
    try:
        return "Rs. {:,.2f}".format(float(value or 0))
    except (TypeError, ValueError):
        return "Rs. 0.00"


def _date(value):
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.strftime("%d-%b-%Y")
    return _txt(value or "-")


def _clip(value, width):
    text = _txt(value)
    max_chars = max(4, int(width / 4.6))
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 2] + ".."


class _Pdf:
    def __init__(self):
        self.objects = []
        self.pages = []
        self.font_id = None
        self._start_page()

    def _start_page(self):
        self.ops = []
        self.pages.append(self.ops)

    def add_page(self):
        self._start_page()

    def _cmd(self, line):
        self.ops.append(line)

    def color(self, r, g, b, fill=False):
        values = "%.3f %.3f %.3f" % (r / 255.0, g / 255.0, b / 255.0)
        self._cmd(values + (" rg" if fill else " RG"))

    def rect(self, x, y, w, h, fill=False, stroke=True):
        op = "B" if fill and stroke else ("f" if fill else "S")
        self._cmd("%.2f %.2f %.2f %.2f re %s" % (x, y, w, h, op))

    def text(self, x, y, value, size=9, bold=False):
        font = "F2" if bold else "F1"
        self._cmd("BT /%s %s Tf %.2f %.2f Td (%s) Tj ET" % (font, size, x, y, _pdf_str(value)))

    def line(self, x1, y1, x2, y2):
        self._cmd("%.2f %.2f m %.2f %.2f l S" % (x1, y1, x2, y2))

    def _obj(self, body):
        self.objects.append(body)
        return len(self.objects)

    def dumps(self):
        helvetica = self._obj("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        helvetica_bold = self._obj("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
        page_ids = []
        for ops in self.pages:
            stream = "\n".join(ops)
            content = self._obj(
                "<< /Length %s >>\nstream\n%s\nendstream" % (len(stream.encode("latin-1")), stream)
            )
            page_ids.append(
                self._obj(
                    "<< /Type /Page /Parent PAGES 0 R /MediaBox [0 0 595.28 841.89] "
                    "/Resources << /Font << /F1 %s 0 R /F2 %s 0 R >> >> /Contents %s 0 R >>"
                    % (helvetica, helvetica_bold, content)
                )
            )
        kids = " ".join("%s 0 R" % pid for pid in page_ids)
        pages = self._obj("<< /Type /Pages /Kids [%s] /Count %s >>" % (kids, len(page_ids)))
        for pid in page_ids:
            self.objects[pid - 1] = self.objects[pid - 1].replace("PAGES", str(pages))
        catalog = self._obj("<< /Type /Catalog /Pages %s 0 R >>" % pages)
        buf = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for i, body in enumerate(self.objects, start=1):
            offsets.append(len(buf))
            buf.extend(("%s 0 obj\n%s\nendobj\n" % (i, body)).encode("latin-1"))
        xref_pos = len(buf)
        xref = ["xref\n0 %s\n" % (len(self.objects) + 1), "0000000000 65535 f \n"]
        for off in offsets[1:]:
            xref.append("%010d 00000 n \n" % off)
        buf.extend("".join(xref).encode("latin-1"))
        buf.extend(
            (
                "trailer << /Size %s /Root %s 0 R >>\nstartxref\n%s\n%%%%EOF\n"
                % (len(self.objects) + 1, catalog, xref_pos)
            ).encode("latin-1")
        )
        return bytes(buf)


def build_invoice_pdf(sale, items, company):
    sale = dict(sale or {})
    items = list(items or [])
    company = dict(company or {})
    filename = invoice_pdf_filename(sale.get("invoice_no") or sale.get("bill_no"))
    source = (sale.get("source") or "").lower()
    title = "POS Bill" if source == "pos" else "Sales Invoice"
    number_label = "Bill No" if source == "pos" else "Invoice No"

    pdf = _Pdf()
    page_top = 800
    left = 36
    y = page_top

    def ensure(space):
        nonlocal y
        if y - space < 48:
            pdf.add_page()
            y = page_top

    pdf.color(29, 78, 216)
    pdf.rect(left, y - 108, 250, 118)
    pdf.color(29, 78, 216, fill=True)
    pdf.rect(left, y - 8, 250, 18, fill=True, stroke=False)
    pdf.color(255, 255, 255, fill=True)
    pdf.text(left + 8, y - 3, "Shop Details", 11, True)
    pdf.color(0, 0, 0, fill=True)
    pdf.text(left + 8, y - 22, _clip(company.get("company_name") or "-", 240), 11, True)
    shop_y = y - 36
    for line in (
        company.get("address1") or "-",
        company.get("address2"),
        " ".join(p for p in (company.get("city") or "", company.get("state") or "", str(company.get("pincode") or "")) if p) or "-",
        "GSTIN : %s" % (company.get("gstin") or "-"),
        "Phone : %s" % (company.get("phone") or "-"),
        "Email : %s" % (company.get("email") or "-"),
    ):
        if not line:
            continue
        pdf.text(left + 8, shop_y, _clip(line, 240), 8)
        shop_y -= 12

    right = left + 268
    pdf.color(21, 128, 61)
    pdf.rect(right, y - 108, 250, 118)
    pdf.color(21, 128, 61, fill=True)
    pdf.rect(right, y - 8, 250, 18, fill=True, stroke=False)
    pdf.color(255, 255, 255, fill=True)
    pdf.text(right + 8, y - 3, "Customer Details", 11, True)
    pdf.color(0, 0, 0, fill=True)
    pdf.text(right + 8, y - 22, _clip(sale.get("customer_name") or "-", 240), 11, True)
    cust_y = y - 36
    for line in (
        sale.get("address") or "-",
        " ".join(p for p in (sale.get("customer_city") or "", sale.get("customer_state") or "", str(sale.get("customer_pincode") or "")) if p) or "-",
        "GSTIN : %s" % (sale.get("customer_gstin") or "-"),
        "Phone : %s" % (sale.get("phone") or "-"),
        "Email : %s" % (sale.get("email") or "-"),
    ):
        pdf.text(right + 8, cust_y, _clip(line, 240), 8)
        cust_y -= 12

    y -= 132
    pdf.color(33, 37, 41, fill=True)
    pdf.rect(left, y - 4, 518, 18, fill=True, stroke=False)
    pdf.color(255, 255, 255, fill=True)
    meta = "%s   %s %s   Date %s   Generated by %s   Status %s   Payment %s" % (
        title,
        number_label,
        sale.get("invoice_no") or sale.get("bill_no") or "-",
        _date(sale.get("sale_date")),
        sale.get("generated_by") or "-",
        sale.get("sale_status") or "-",
        sale.get("payment_status") or "-",
    )
    pdf.text(left + 6, y + 1, _clip(meta, 510), 8)
    pdf.color(0, 0, 0, fill=True)

    y -= 26
    cols = [("#", 22), ("Product", 178), ("HSN", 60), ("Qty", 58), ("Rate", 70), ("GST %", 50), ("Amount", 80)]
    x = left
    pdf.color(33, 37, 41, fill=True)
    for label, width in cols:
        pdf.rect(x, y - 4, width, 16, fill=True)
        pdf.color(255, 255, 255, fill=True)
        pdf.text(x + 4, y + 1, label, 8, True)
        pdf.color(33, 37, 41, fill=True)
        x += width
    pdf.color(0, 0, 0, fill=True)
    y -= 16

    for index, item in enumerate(items, start=1):
        ensure(16)
        qty = item.get("qty")
        unit = item.get("unit") or ""
        qty_txt = ("%g %s" % (float(qty or 0), unit)).strip()
        values = [
            str(index),
            item.get("product_name") or item.get("name") or "-",
            item.get("hsn_code") or "-",
            qty_txt,
            _money(item.get("price")),
            "%g%%" % float(item.get("tax_rate") or 0),
            _money(item.get("line_total")),
        ]
        x = left
        for (label, width), value in zip(cols, values):
            pdf.rect(x, y - 4, width, 16)
            pdf.text(x + 3, y + 1, _clip(value, width - 6), 8)
            x += width
        y -= 16

    subtotal = sale.get("subtotal")
    if subtotal is None:
        subtotal = sum(float(item.get("line_total") or 0) for item in items)
    totals = [
        ("Sub Total", _money(subtotal)),
        ("Discount (%s%%)" % ("%.0f" % float(sale.get("discount") or 0)), "- " + _money(sale.get("discount_amount"))),
        ("GST", _money(sale.get("gst_amount"))),
        ("Grand Total", _money(sale.get("total_amount"))),
    ]
    for label, amount in totals:
        ensure(16)
        pdf.rect(left, y - 4, 438, 16)
        pdf.rect(left + 438, y - 4, 80, 16)
        pdf.text(left + 300, y + 1, label, 8, True)
        pdf.text(left + 444, y + 1, amount, 8, True)
        y -= 16

    ensure(40)
    y -= 10
    pdf.text(left, y, "Amount in Words", 9, True)
    y -= 14
    pdf.text(left, y, _clip(sale.get("amount_in_words") or "-", 518), 8)
    y -= 36
    pdf.text(left, y, "Customer Signature", 8)
    pdf.text(left + 330, y, "Authorized Signature", 8)

    return pdf.dumps(), filename
