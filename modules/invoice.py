"""Invoice helpers: amount in words, paper geometry and a small PDF writer.

The PDF writer is pure Python (no extra dependencies) and produces one page per
bill, anchored at the top-left corner, in A4, A5, 80mm or 58mm widths.
"""
import os
import re
import zlib

from .utils import format_money, money

PAPER = {
    "a4": {"width": 595.28, "height": 841.89, "kind": "sheet", "label": "A4"},
    "a5": {"width": 419.53, "height": 595.28, "kind": "sheet", "label": "A5"},
    "80mm": {"width": 226.77, "height": 0, "kind": "roll", "label": "80 mm Thermal"},
    "58mm": {"width": 164.41, "height": 0, "kind": "roll", "label": "58 mm Thermal"},
}

ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
        "eighteen", "nineteen"]
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _under_thousand(number):
    words = []
    if number >= 100:
        words.append(ONES[number // 100] + " hundred")
        number %= 100
        if number:
            words.append("and")
    if number >= 20:
        words.append(TENS[number // 10] + (("-" + ONES[number % 10]) if number % 10 else ""))
    elif number:
        words.append(ONES[number])
    return " ".join(words)


def amount_in_words(amount, currency="rupees", subunit="paise"):
    value = money(amount)
    rupees = int(value)
    paise = int(round(float(value - rupees) * 100))
    if rupees == 0 and paise == 0:
        return f"zero {currency} only"
    parts = []
    for divisor, label in ((10000000, "crore"), (100000, "lakh"), (1000, "thousand")):
        if rupees >= divisor:
            chunk = rupees // divisor
            rupees %= divisor
            parts.append(f"{_under_thousand(chunk)} {label}")
    if rupees:
        parts.append(_under_thousand(rupees))
    text = f"{currency} " + " ".join(parts)
    if paise:
        text += f" and {_under_thousand(paise)} {subunit}"
    text = text.strip() + " only"
    return text[0].upper() + text[1:] if text else text


def paper_geometry(paper, margin_mm=6, font_size=11):
    paper = paper if paper in PAPER else "a4"
    spec = PAPER[paper]
    if spec["kind"] == "roll":
        margin = (4 if paper == "80mm" else 3) * 2.8346
        base = 8 if paper == "80mm" else 7
        width = spec["width"]
        return {
            "paper": paper, "kind": "roll", "width": width, "height": 0,
            "margin": margin, "content_width": width - 2 * margin,
            "base": base, "line": base * 1.45,
        }
    margin = max(4, min(20, int(margin_mm or 6))) * 2.8346
    width = spec["width"]
    content = width - 2 * margin
    if paper == "a4":
        content = min(content, 175 * 2.8346)
    return {
        "paper": paper, "kind": "sheet", "width": width, "height": spec["height"],
        "margin": margin, "content_width": content,
        "base": max(7, min(16, int(font_size or 11))), "line": max(7, int(font_size or 11)) * 1.42,
    }


class PdfCanvas:
    """Tiny content-stream builder. Coordinates are measured from the top-left."""

    def __init__(self, width, height):
        self.width = width
        self.height = height
        self.ops = []
        self.images = {}
        self._y_max = 0

    def _py(self, y):
        self._y_max = max(self._y_max, y)
        return self.height - y

    @staticmethod
    def _escape(text):
        text = str(text)
        out = []
        for char in text:
            if char in "()\\":
                out.append("\\" + char)
            elif ord(char) < 32:
                out.append(" ")
            elif ord(char) > 255:
                out.append("?")
            else:
                out.append(char)
        return "".join(out)

    def text(self, x, y, content, size=9, bold=False, color=(0, 0, 0)):
        if content is None or str(content) == "":
            return
        font = "F2" if bold else "F1"
        self.ops.append(
            f"BT {color[0]} {color[1]} {color[2]} rg /{font} {size} Tf 1 0 0 1 "
            f"{x:.2f} {self._py(y):.2f} Tm ({self._escape(content)}) Tj ET"
        )

    def text_right(self, x_right, y, content, size=9, bold=False):
        width = text_width(str(content), size, bold)
        self.text(x_right - width, y, content, size, bold)

    def text_center(self, x_center, y, content, size=9, bold=False):
        width = text_width(str(content), size, bold)
        self.text(x_center - width / 2, y, content, size, bold)

    def line(self, x1, y1, x2, y2, width=0.5, gray=0):
        self.ops.append(
            f"{gray} G {width} w {x1:.2f} {self._py(y1):.2f} m {x2:.2f} {self._py(y2):.2f} l S"
        )

    def rect(self, x, y, w, h, gray=0, fill=True):
        op = "f" if fill else "S"
        self.ops.append(f"{gray} g {x:.2f} {self._py(y + h):.2f} {w:.2f} {h:.2f} re {op}")

    def image(self, name, x, y, w, h):
        self.ops.append(
            f"q {w:.2f} 0 0 {h:.2f} {x:.2f} {self._py(y + h):.2f} cm /{name} Do Q"
        )

    def build(self):
        content = "\n".join(self.ops).encode("latin-1", "replace")
        compressed = zlib.compress(content)
        objects = []

        def add(body):
            objects.append(body)
            return len(objects)

        catalog = add(b"")
        pages = add(b"")
        font_regular = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                           b"/Encoding /WinAnsiEncoding >>")
        font_bold = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
                        b"/Encoding /WinAnsiEncoding >>")
        image_refs = {}
        for name, (data, width, height) in self.images.items():
            image_refs[name] = add(
                f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
                f"/Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"
            )
        content_ref = add(
            f"<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode()
            + compressed + b"\nendstream"
        )
        xobjects = " ".join(f"/{name} {ref} 0 R" for name, ref in image_refs.items())
        page = add(
            f"<< /Type /Page /Parent {pages} 0 R /MediaBox [0 0 {self.width:.2f} {self.height:.2f}] "
            f"/Resources << /Font << /F1 {font_regular} 0 R /F2 {font_bold} 0 R >> "
            f"/XObject << {xobjects} >> >> /Contents {content_ref} 0 R >>".encode()
        )
        objects[catalog - 1] = f"<< /Type /Catalog /Pages {pages} 0 R >>".encode()
        objects[pages - 1] = (f"<< /Type /Pages /Kids [{page} 0 R] /Count 1 >>").encode()

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for index, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
        xref_at = len(out)
        out += f"xref\n0 {len(objects) + 1}\n".encode()
        out += b"0000000000 65535 f \n"
        for offset in offsets[1:]:
            out += f"{offset:010d} 00000 n \n".encode()
        out += (f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R >>\n"
                f"startxref\n{xref_at}\n%%EOF\n").encode()
        return bytes(out)


def text_width(text, size, bold=False):
    factor = 0.56 if bold else 0.53
    return len(str(text)) * size * factor


def wrap_text(text, size, max_width, bold=False):
    """Greedy word wrap based on estimated glyph widths."""
    words = str(text or "").split()
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if text_width(candidate, size, bold) <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def _jpeg_size(data):
    index = 2
    while index < len(data) - 9:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            height = (data[index + 5] << 8) + data[index + 6]
            width = (data[index + 7] << 8) + data[index + 8]
            return width, height
        length = (data[index + 2] << 8) + data[index + 3]
        index += 2 + length
    return None


def _load_logo(shop, base_dir):
    path = (shop.get("logo") or "").strip()
    if not path:
        return None
    candidate = path.lstrip("/")
    if not candidate.startswith("static"):
        candidate = os.path.join("static", candidate)
    full = os.path.join(base_dir, candidate)
    if not os.path.isfile(full) or os.path.getsize(full) > 2_000_000:
        return None
    with open(full, "rb") as handle:
        data = handle.read()
    if not data.startswith(b"\xff\xd8"):
        return None
    size = _jpeg_size(data)
    if not size:
        return None
    return data, size[0], size[1]


def render_pdf(bill, shop, settings, base_dir="."):
    """Return PDF bytes for a bill in the requested paper size."""
    paper = bill.get("paper_size") or settings.get("default_paper_size") or "a4"
    printing = settings.get("printing", {})
    geo = paper_geometry(paper, printing.get("margin_mm", 6), printing.get("font_size", 11))
    bold_all = bool(printing.get("bold_text", True))
    currency = settings.get("currency") or "₹"
    code = settings.get("currency_code", "INR")

    def amt(value):
        return ("Rs " if code == "INR" else f"{code} ") + format_money(value)

    width = geo["width"]
    base = geo["base"]
    line_h = geo["line"]
    margin = geo["margin"]
    content_w = geo["content_width"]
    small = max(5.5, base - 1.5)
    roll = geo["kind"] == "roll"

    # Measure first with a throw-away canvas, then build the real page height.
    def draw(canvas, height_limit):
        y = margin
        x = margin

        logo = _load_logo(shop, base_dir)
        if logo and not roll:
            canvas.images["Logo"] = logo
            canvas.image("Logo", x, y, 34, 34)
            x = margin + 42

        name_size = base + (4 if not roll else 1)
        canvas.text(x, y + name_size * 0.85, shop.get("name", "Shop"), name_size, True)
        y += name_size * 1.25
        if shop.get("tagline"):
            canvas.text(x, y + small, shop.get("tagline"), small, False)
            y += line_h * 0.85
        for field in ("address", "phone", "email", "gstin"):
            value = shop.get(field) or ""
            if not value:
                continue
            prefix = {"phone": "Ph: ", "email": "Email: ", "gstin": "GSTIN: "}.get(field, "")
            for part in wrap_text(prefix + value, small, content_w - (x - margin)):
                canvas.text(x, y + small, part, small, False)
                y += line_h * 0.82
        if x > margin:
            y = max(y, margin + 40)
        y += 2
        canvas.line(margin, y, margin + content_w, y, 0.8)
        y += line_h * 0.9

        heading = shop.get("invoice_heading") or "INVOICE"
        canvas.text_center(margin + content_w / 2, y + base, heading, base + 1, True)
        y += line_h * 1.15

        meta = [
            ("Invoice", bill.get("invoice_no", "")),
            ("Date", (bill.get("created_at") or "")[:19].replace("T", " ")),
            ("Customer", bill.get("customer_name", "Walk-in customer")),
        ]
        if bill.get("customer_phone"):
            meta.append(("Phone", bill["customer_phone"]))
        if roll:
            for label, value in meta:
                canvas.text(margin, y + small, f"{label}: ", small, False)
                canvas.text(margin + text_width(f"{label}: ", small), y + small, value, small, True)
                y += line_h * 0.85
        else:
            half = content_w / 2
            left = meta[:2]
            right = meta[2:]
            start_y = y
            for label, value in left:
                canvas.text(margin, y + small, f"{label}: {value}", small, False)
                y += line_h * 0.9
            ry = start_y
            for label, value in right:
                canvas.text(margin + half, ry + small, f"{label}: {value}", small, False)
                ry += line_h * 0.9
            y = max(y, ry)
        y += line_h * 0.5

        # ---- items
        if roll:
            canvas.line(margin, y, margin + content_w, y, 0.5)
            y += line_h * 0.75
            for item in bill.get("items", []):
                name_lines = wrap_text(item.get("name", ""), small, content_w, bold_all)
                for part in name_lines:
                    canvas.text(margin, y + small, part, small, bold_all)
                    y += line_h * 0.85
                qty = item.get("qty", 0)
                qty_text = f"{qty:g} {item.get('unit', 'pcs')} x {amt(item.get('price'))}"
                canvas.text(margin, y + small, qty_text, small, False)
                canvas.text_right(margin + content_w, y + small, amt(item.get("line_total")), small, True)
                y += line_h * 0.95
            canvas.line(margin, y, margin + content_w, y, 0.5)
            y += line_h * 0.6
        else:
            col_amount = 78
            col_rate = 66
            col_qty = 46
            name_w = content_w - col_amount - col_rate - col_qty - 14
            canvas.rect(margin, y, content_w, line_h * 1.2, gray=0.92)
            header_y = y + line_h * 0.9
            canvas.text(margin + 3, header_y, "Item", small, True)
            canvas.text_right(margin + 3 + name_w + col_qty - 6, header_y, "Qty", small, True)
            canvas.text_right(margin + 3 + name_w + col_qty + col_rate - 6, header_y, "Rate", small, True)
            canvas.text_right(margin + content_w - 3, header_y, "Amount", small, True)
            y += line_h * 1.5
            for item in bill.get("items", []):
                name_lines = wrap_text(item.get("name", ""), small, name_w, bold_all)
                row_h = max(line_h, len(name_lines) * line_h * 0.85 + line_h * 0.3)
                for offset, part in enumerate(name_lines):
                    canvas.text(margin + 3, y + small + offset * line_h * 0.85, part, small, bold_all)
                baseline = y + small
                canvas.text_right(margin + 3 + name_w + col_qty - 6, baseline, f"{item.get('qty', 0):g}", small, False)
                canvas.text_right(margin + 3 + name_w + col_qty + col_rate - 6, baseline,
                                  format_money(item.get("price")), small, False)
                canvas.text_right(margin + content_w - 3, baseline, format_money(item.get("line_total")), small, False)
                y += row_h
            canvas.line(margin, y, margin + content_w, y, 0.5)
            y += line_h * 0.6

        # ---- totals
        label_w = content_w * (0.55 if roll else 0.55)
        totals = [("Subtotal", amt(bill.get("subtotal")))]
        if float(bill.get("coupon_discount") or 0) > 0:
            totals.append((f"Coupon {bill.get('coupon_code')}", "-" + amt(bill.get("coupon_discount"))))
        if float(bill.get("discount_amount") or 0) > 0:
            totals.append(("Discount", "-" + amt(bill.get("discount_amount"))))
        if bill.get("tax_enabled") and float(bill.get("tax_amount") or 0) != 0:
            label = f"{bill.get('tax_name', 'Tax')} @ {bill.get('tax_rate', 0):g}%"
            if bill.get("tax_inclusive"):
                label += " (incl.)"
            totals.append((label, amt(bill.get("tax_amount"))))
        if float(bill.get("round_off") or 0) != 0:
            totals.append(("Round off", amt(bill.get("round_off"))))

        for label, value in totals:
            canvas.text(margin + content_w - label_w, y + small, label, small, False)
            canvas.text_right(margin + content_w, y + small, value, small, False)
            y += line_h * 0.92

        y += 2
        canvas.line(margin + content_w - label_w, y, margin + content_w, y, 0.8)
        y += line_h * 1.05
        canvas.text(margin + content_w - label_w, y + base, "TOTAL", base + 1, True)
        canvas.text_right(margin + content_w, y + base, amt(bill.get("total")), base + 1, True)
        y += line_h * 1.35

        if bill.get("payment_method") == "cfb":
            rows = [
                ("Paid via", "CFB Payments"),
                ("CFB session", bill.get("cfb", {}).get("session_key", "")),
                ("BRAD amount", f"{float(bill.get('cfb', {}).get('amount_brad') or 0):.2f} BRAD"),
                ("Status", str(bill.get("payment_status", "")).upper()),
            ]
        else:
            rows = [
                ("Paid via", "Cash"),
                ("Received", amt(bill.get("amount_paid"))),
                ("Balance", amt(bill.get("balance"))),
            ]
            if float(bill.get("change_due") or 0) > 0:
                rows.append(("Change", amt(bill.get("change_due"))))
        for label, value in rows:
            canvas.text(margin, y + small, label, small, False)
            canvas.text_right(margin + content_w, y + small, value, small, True)
            y += line_h * 0.9

        y += line_h * 0.3
        canvas.text(margin, y + small, "In words: " + amount_in_words(bill.get("total")), small, False)
        y += line_h * 1.1

        canvas.line(margin, y, margin + content_w, y, 0.5)
        y += line_h * 0.9
        if shop.get("thank_you"):
            for part in wrap_text(shop["thank_you"], small, content_w, True):
                canvas.text_center(margin + content_w / 2, y + small, part, small, True)
                y += line_h * 0.85
        for field in shop.get("custom_fields", []) or []:
            if isinstance(field, dict) and field.get("label"):
                text = f"{field['label']}: {field.get('value', '')}"
            else:
                text = str(field)
            for part in wrap_text(text, small, content_w):
                canvas.text(margin, y + small, part, small, False)
                y += line_h * 0.82
        if shop.get("terms"):
            for part in wrap_text(shop["terms"].replace("\n", " "), small, content_w):
                canvas.text(margin, y + small, part, small, False)
                y += line_h * 0.8
        if shop.get("invoice_footer"):
            for part in wrap_text(shop["invoice_footer"], small, content_w):
                canvas.text(margin, y + small, part, small, False)
                y += line_h * 0.8
        y += line_h * 0.4
        canvas.text_center(margin + content_w / 2, y + small, "Generated by KWIC BILL", max(5, small - 1.5))
        return y + small + margin

    probe = PdfCanvas(width, 2000)
    needed = draw(probe, 2000)
    height = geo["height"] or max(needed + 4, 120)
    canvas = PdfCanvas(width, height)
    draw(canvas, height)
    return canvas.build()


def bill_file_name(bill):
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", bill.get("invoice_no", "invoice"))
    return f"{safe}.pdf"
