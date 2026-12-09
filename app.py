"""KWIC BILL - Quick Bill. Flask application entry point."""
import io
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, Response, abort, jsonify, redirect, render_template,
                   request, send_file, url_for)
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.utils import secure_filename

from modules import backup as backup_mod
from modules import billing as billing_mod
from modules import cfb_payment as cfb
from modules import coupons as coupon_mod
from modules import customers as customer_mod
from modules import demo as demo_mod
from modules import inventory as inventory_mod
from modules import invoice as invoice_mod
from modules import products as product_mod
from modules.json_database import BASE_DIR, db, init_db
from modules.products import ValidationError
from modules.utils import (clean_text, format_datetime, format_money, money,
                           new_id, normalize_phone, now_iso, parse_date, to_bool,
                           to_float, to_int, today_str)

APP_NAME = "KWIC BILL"
APP_TAGLINE = "Quick Bill"
VERSION = "1.0.0"

app = Flask(__name__)
app.config.update(
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,
    JSON_SORT_KEYS=False,
    TEMPLATES_AUTO_RELOAD=True,
    SEND_FILE_MAX_AGE_DEFAULT=0,
)

ALLOWED_IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
init_db()


# --------------------------------------------------------------------- helpers
def ok(**payload):
    payload.setdefault("ok", True)
    return jsonify(payload)


def fail(message, status=400, **extra):
    extra.update({"ok": False, "error": message})
    return jsonify(extra), status


def api_route(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValidationError as exc:
            return fail(str(exc), 400)
        except cfb.CFBError as exc:
            return fail(exc.message, exc.http_status, code=exc.code)
        except FileNotFoundError as exc:
            return fail(str(exc), 404)
        except HTTPException:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            traceback.print_exc()
            return fail(f"Unexpected server error: {exc}", 500)
    return wrapper


def safe_settings(data):
    """Settings as exposed to the browser - the CFB API key is never included."""
    settings = json.loads(json.dumps(data.get("app_settings", {})))
    cfb_cfg = settings.get("cfb", {})
    key = cfb_cfg.pop("api_key", "") or ""
    cfb_cfg["api_key_set"] = bool(key.strip())
    cfb_cfg["api_key_hint"] = ("••••" + key[-4:]) if len(key) >= 4 else ("••••" if key else "")
    cfb_cfg.pop("last_message", None)
    cfb_cfg["connection"] = cfb.connection_state(data.get("app_settings", {}).get("cfb", {}))
    return settings


def context(extra=None):
    data = db.read()
    settings = safe_settings(data)
    ctx = {
        "app_name": APP_NAME,
        "app_tagline": APP_TAGLINE,
        "version": VERSION,
        "shop": data.get("shop_details", {}),
        "settings": settings,
        "currency": settings.get("currency", "₹"),
        "today": today_str(),
        "nav": [
            ("dashboard", "Dashboard", "/", "grid"),
            ("billing", "New Bill", "/billing", "cart"),
            ("products", "Products", "/products", "box"),
            ("inventory", "Inventory", "/inventory", "layers"),
            ("customers", "Customers", "/customers", "users"),
            ("coupons", "Coupons & Discounts", "/coupons", "tag"),
            ("bills", "Bill History", "/bills", "receipt"),
            ("reports", "Reports", "/reports", "chart"),
            ("backup", "Backup & Restore", "/backup", "save"),
            ("settings", "Settings", "/settings", "settings"),
            ("about", "About KWIC BILL", "/about", "info"),
        ],
    }
    if extra:
        ctx.update(extra)
    return ctx


def _find_bill(data, bill_id):
    bill = billing_mod.find_bill(data, bill_id)
    if not bill:
        raise FileNotFoundError("Bill not found.")
    return bill


def _save_upload(file_storage, prefix):
    if not file_storage or not file_storage.filename:
        raise ValidationError("Choose an image file to upload.")
    ext = os.path.splitext(secure_filename(file_storage.filename))[1].lower()
    if ext not in ALLOWED_IMAGES:
        raise ValidationError("Only PNG, JPG, WEBP or GIF images are allowed.")
    payload = file_storage.read()
    if len(payload) > 3 * 1024 * 1024:
        raise ValidationError("Image must be smaller than 3 MB.")
    try:
        from PIL import Image
        probe = Image.open(io.BytesIO(payload))
        probe.verify()
    except Exception:
        raise ValidationError("That file is not a valid image.")
    name = f"{prefix}-{new_id()}{ext}"
    with open(os.path.join(UPLOAD_DIR, name), "wb") as handle:
        handle.write(payload)
    return f"/static/uploads/{name}"


def _paper(value, settings):
    paper = (value or settings.get("default_paper_size") or "a4").lower()
    return paper if paper in billing_mod.PAPER_SIZES else "a4"


# ------------------------------------------------------------------- app pages
@app.route("/")
def dashboard():
    return render_template("dashboard.html", page="dashboard", **context())


@app.route("/billing")
def billing_page():
    return render_template("billing.html", page="billing", **context())


@app.route("/products")
def products_page():
    return render_template("products.html", page="products", **context())


@app.route("/inventory")
def inventory_page():
    return render_template("inventory.html", page="inventory", **context())


@app.route("/customers")
def customers_page():
    return render_template("customers.html", page="customers", **context())


@app.route("/coupons")
def coupons_page():
    return render_template("coupons.html", page="coupons", **context())


@app.route("/bills")
def bills_page():
    return render_template("bill_history.html", page="bills", **context())


@app.route("/reports")
def reports_page():
    return render_template("reports.html", page="reports", **context())


@app.route("/settings")
def settings_page():
    return render_template("settings.html", page="settings", **context())


@app.route("/backup")
def backup_page():
    return render_template("backup.html", page="backup", **context())


@app.route("/about")
def about_page():
    data = db.read()
    stats = {
        "products": len(data.get("products", [])),
        "bills": len(data.get("bills", [])),
        "customers": len(data.get("customers", [])),
        "data_size": os.path.getsize(os.path.join(BASE_DIR, "data.json")) if os.path.exists(os.path.join(BASE_DIR, "data.json")) else 0,
    }
    return render_template("about.html", page="about", stats=stats, **context())


@app.route("/bill/<bill_id>")
def bill_view(bill_id):
    data = db.read()
    bill = billing_mod.find_bill(data, bill_id)
    if not bill:
        abort(404)
    settings = safe_settings(data)
    return render_template(
        "bill_view.html", page="bills", bill=billing_mod.serialize(
            bill, settings.get("date_format"), settings.get("time_format")),
        words=invoice_mod.amount_in_words(bill.get("total")), **context())


@app.route("/bill/<bill_id>/print")
def bill_print(bill_id):
    data = db.read()
    bill = billing_mod.find_bill(data, bill_id)
    if not bill:
        abort(404)
    settings = data.get("app_settings", {})
    paper = _paper(request.args.get("paper") or bill.get("paper_size"), settings)
    printing = settings.get("printing", {})
    return render_template(
        "print_bill.html",
        bill=bill,
        shop=data.get("shop_details", {}),
        settings=settings,
        paper=paper,
        paper_label=invoice_mod.PAPER[paper]["label"],
        geo=invoice_mod.paper_geometry(paper, printing.get("margin_mm", 6), printing.get("font_size", 11)),
        words=invoice_mod.amount_in_words(bill.get("total")),
        auto_print=to_bool(request.args.get("auto", 0)),
    )


@app.route("/bill/<bill_id>/pdf")
def bill_pdf(bill_id):
    data = db.read()
    bill = billing_mod.find_bill(data, bill_id)
    if not bill:
        abort(404)
    settings = data.get("app_settings", {})
    paper = _paper(request.args.get("paper") or bill.get("paper_size"), settings)
    printable = dict(bill, paper_size=paper)
    payload = invoice_mod.render_pdf(printable, data.get("shop_details", {}), settings, BASE_DIR)
    return send_file(
        io.BytesIO(payload), mimetype="application/pdf", as_attachment=True,
        download_name=invoice_mod.bill_file_name(bill),
    )


@app.route("/payment/cfb/<bill_id>")
def cfb_payment_page(bill_id):
    data = db.read()
    bill = billing_mod.find_bill(data, bill_id)
    if not bill:
        abort(404)
    settings = data.get("app_settings", {})
    cfg = settings.get("cfb", {})
    rate = money(cfg.get("inr_to_brad", 1))
    brad = money(money(bill.get("total")) * rate)
    txn = next((t for t in data.get("cfb_transactions", []) if t.get("bill_id") == bill_id), None)
    return render_template(
        "cfb_payment.html", page="billing", bill=billing_mod.serialize(bill),
        txn=cfb.serialize_txn(txn) if txn else None,
        brad=brad, rate=rate, cfb_cfg=safe_settings(data)["cfb"],
        **context())


@app.route("/payment/callback")
def payment_callback():
    """CFB return URL. Callback values are untrusted: always verify server-side."""
    session = clean_text(request.args.get("session_key"), 80)
    if not session:
        return render_template("payment_result.html", page="billing", success=False,
                               message="Missing session key in the CFB return URL.", bill=None,
                               **context())
    bill_id = ""
    message = ""
    success = False
    try:
        with db.transaction() as data:
            txn = next((t for t in data.get("cfb_transactions", []) if t.get("session_key") == session), None)
            if not txn:
                raise FileNotFoundError("Unknown payment session.")
            bill = billing_mod.find_bill(data, txn.get("bill_id"))
            bill_id = txn.get("bill_id", "")
            if bill and bill.get("payment_status") == "paid":
                success, message = True, "Payment already verified for this invoice."
            else:
                result = cfb.check_status(data, session)
                success = result["ok"]
                message = result["message"]
    except cfb.CFBError as exc:
        message = exc.message
    except FileNotFoundError as exc:
        message = str(exc)
    except Exception as exc:  # pragma: no cover
        traceback.print_exc()
        message = f"Verification failed: {exc}"
    if bill_id:
        return redirect(url_for("cfb_payment_page", bill_id=bill_id,
                                verified="1" if success else "0", msg=message[:200]))
    return render_template("payment_result.html", page="billing", success=success,
                           message=message, bill=None, **context())


# ------------------------------------------------------------------ sandbox CFB
@app.route("/sandbox/cfb/pay")
def sandbox_pay():
    code = clean_text(request.args.get("q"), 80)
    data = db.read()
    txn = next((t for t in data.get("cfb_transactions", []) if t.get("txn") == code), None)
    if not txn:
        return render_template("payment_result.html", page="billing", success=False,
                               message="Sandbox payment session not found.", bill=None, **context())
    bill = billing_mod.find_bill(data, txn.get("bill_id"))
    return render_template("sandbox_cfb.html", page="billing", txn=cfb.serialize_txn(txn),
                           bill=bill, **context())


@app.route("/sandbox/cfb/action", methods=["POST"])
def sandbox_action():
    code = clean_text(request.form.get("txn"), 80)
    action = request.form.get("action", "confirm")
    with db.transaction() as data:
        txn = next((t for t in data.get("cfb_transactions", []) if t.get("txn") == code), None)
        if not txn:
            return render_template("payment_result.html", page="billing", success=False,
                                   message="Sandbox payment session not found.", bill=None, **context())
        final_url = txn.get("sandbox_final_url") or (request.host_url.rstrip("/") + "/payment/callback")
        if action == "confirm":
            from modules import cfb_sandbox
            cfb_sandbox.confirm(data, code)
            status = "success"
        else:
            status = "cancelled"
        separator = "&" if "?" in final_url else "?"
        target = (f"{final_url}{separator}status={status}&session_key={txn['session_key']}"
                  f"&txn={txn.get('txn', '')}&amount={txn.get('amount_brad')}&ref={txn.get('ref', '')}")
    return redirect(target)


# ------------------------------------------------------------------------ APIs
@app.route("/api/health")
def api_health():
    data = db.read()
    return ok(app=APP_NAME, version=VERSION, time=now_iso(),
              data_file=os.path.basename(db.path), bills=len(data.get("bills", [])))


@app.route("/api/bootstrap")
def api_bootstrap():
    data = db.read()
    settings = safe_settings(data)
    return ok(
        shop=data.get("shop_details", {}),
        settings=settings,
        categories=[c.get("name") for c in data.get("categories", [])],
        products=[product_mod.serialize(p, settings.get("low_stock_threshold", 5))
                  for p in product_mod.list_products(data, active_only=True)],
        customers=[customer_mod.serialize(c) for c in data.get("customers", [])],
        coupons=[coupon_mod.serialize(c) for c in data.get("coupons", []) if c.get("active", True)],
        paper_sizes=[{"value": k, "label": v["label"]} for k, v in invoice_mod.PAPER.items()],
        counters=data.get("invoice_counter", {}),
        today=today_str(),
        cfb=settings.get("cfb", {}),
    )


@app.route("/api/dashboard")
def api_dashboard():
    data = db.read()
    settings = safe_settings(data)
    stats = billing_mod.dashboard_stats(data)
    return ok(stats=stats, shop=data.get("shop_details", {}), settings=settings,
              currency=settings.get("currency", "₹"))


# ---------------------------------------------------------------- products API
@app.route("/api/products")
@api_route
def api_products():
    data = db.read()
    settings = data.get("app_settings", {})
    rows = product_mod.list_products(
        data,
        search=request.args.get("search", ""),
        category=request.args.get("category", ""),
        active_only=to_bool(request.args.get("active_only", 0)),
    )
    return ok(products=[product_mod.serialize(p, settings.get("low_stock_threshold", 5)) for p in rows],
              categories=[c.get("name") for c in data.get("categories", [])])


@app.route("/api/products", methods=["POST"])
@api_route
def api_create_product():
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        product = product_mod.upsert_product(data, payload)
        result = product_mod.serialize(product)
    return ok(product=result, message=f"'{result['name']}' added.")


@app.route("/api/products/<product_id>", methods=["PUT", "PATCH"])
@api_route
def api_update_product(product_id):
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        if not product_mod.find_product(data, product_id):
            raise FileNotFoundError("Product not found.")
        product = product_mod.upsert_product(data, payload, product_id)
        if "stock" in payload and payload.get("stock") not in (None, ""):
            inventory_mod.set_stock(data, product_id, payload.get("stock"), "Stock set while editing product")
        result = product_mod.serialize(product)
    return ok(product=result, message=f"'{result['name']}' updated.")


@app.route("/api/products/<product_id>", methods=["DELETE"])
@api_route
def api_delete_product(product_id):
    with db.transaction() as data:
        product_mod.delete_product(data, product_id)
    return ok(message="Product deleted.")


@app.route("/api/products/<product_id>/image", methods=["POST"])
@api_route
def api_product_image(product_id):
    path = _save_upload(request.files.get("image"), "product")
    with db.transaction() as data:
        product = product_mod.set_product_image(data, product_id, path)
        result = product_mod.serialize(product)
    return ok(product=result, image=path, message="Image updated.")


@app.route("/api/categories", methods=["GET"])
@api_route
def api_categories():
    data = db.read()
    counts = {}
    for product in data.get("products", []):
        counts[product.get("category", "General")] = counts.get(product.get("category", "General"), 0) + 1
    return ok(categories=[dict(c, product_count=counts.get(c.get("name"), 0))
                          for c in data.get("categories", [])])


@app.route("/api/categories", methods=["POST"])
@api_route
def api_add_category():
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        category = product_mod.add_category(data, payload.get("name"))
    return ok(category=category, message="Category added.")


@app.route("/api/categories/<category_id>", methods=["DELETE"])
@api_route
def api_delete_category(category_id):
    with db.transaction() as data:
        product_mod.delete_category(data, category_id)
    return ok(message="Category deleted. Its products moved to General.")


# --------------------------------------------------------------- inventory API
@app.route("/api/inventory")
@api_route
def api_inventory():
    data = db.read()
    settings = data.get("app_settings", {})
    threshold = to_int(settings.get("low_stock_threshold", 5))
    rows = [product_mod.serialize(p, threshold) for p in product_mod.list_products(data)]
    return ok(
        products=rows,
        summary=inventory_mod.summary(data, threshold),
        movements=inventory_mod.movements(data, request.args.get("product_id"), to_int(request.args.get("limit", 150), 150)),
    )


@app.route("/api/inventory/adjust", methods=["POST"])
@api_route
def api_inventory_adjust():
    payload = request.get_json(silent=True) or {}
    product_id = payload.get("product_id")
    action = payload.get("action", "add")
    quantity = to_int(payload.get("quantity", 0))
    note = clean_text(payload.get("note"), 150)
    with db.transaction() as data:
        if action == "add":
            product = inventory_mod.add_stock(data, product_id, quantity, note)
        elif action == "remove":
            product = inventory_mod.remove_stock(data, product_id, quantity, note)
        elif action == "set":
            product = inventory_mod.set_stock(data, product_id, quantity, note)
        else:
            raise ValidationError("Unknown inventory action.")
        result = product_mod.serialize(product)
    return ok(product=result, message=f"Stock for '{result['name']}' is now {result['stock']}.")


# --------------------------------------------------------------- customers API
@app.route("/api/customers")
@api_route
def api_customers():
    data = db.read()
    return ok(customers=customer_mod.list_customers(data, request.args.get("search", "")))


@app.route("/api/customers/<customer_id>")
@api_route
def api_customer(customer_id):
    data = db.read()
    customer = customer_mod.find_customer(data, customer_id)
    if not customer:
        raise FileNotFoundError("Customer not found.")
    settings = data.get("app_settings", {})
    bills = [billing_mod.serialize(b, settings.get("date_format"), settings.get("time_format"))
             for b in customer_mod.bills_for(data, customer_id)]
    return ok(customer=customer_mod.serialize(customer, data), bills=bills)


@app.route("/api/customers", methods=["POST"])
@api_route
def api_create_customer():
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        customer = customer_mod.upsert_customer(data, payload)
        result = customer_mod.serialize(customer, data)
    return ok(customer=result, message=f"Customer '{result['name']}' saved.")


@app.route("/api/customers/<customer_id>", methods=["PUT", "PATCH"])
@api_route
def api_update_customer(customer_id):
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        if not customer_mod.find_customer(data, customer_id):
            raise FileNotFoundError("Customer not found.")
        customer = customer_mod.upsert_customer(data, payload, customer_id)
        result = customer_mod.serialize(customer, data)
    return ok(customer=result, message="Customer updated.")


@app.route("/api/customers/<customer_id>", methods=["DELETE"])
@api_route
def api_delete_customer(customer_id):
    with db.transaction() as data:
        customer_mod.delete_customer(data, customer_id)
    return ok(message="Customer deleted. Their bills are kept.")


# ----------------------------------------------------------------- coupons API
@app.route("/api/coupons")
@api_route
def api_coupons():
    data = db.read()
    return ok(coupons=[coupon_mod.serialize(c) for c in data.get("coupons", [])])


@app.route("/api/coupons", methods=["POST"])
@api_route
def api_create_coupon():
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        coupon = coupon_mod.upsert_coupon(data, payload)
        result = coupon_mod.serialize(coupon)
    return ok(coupon=result, message=f"Coupon {result['code']} saved.")


@app.route("/api/coupons/<coupon_id>", methods=["PUT", "PATCH"])
@api_route
def api_update_coupon(coupon_id):
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        if not coupon_mod.find_coupon_by_id(data, coupon_id):
            raise FileNotFoundError("Coupon not found.")
        coupon = coupon_mod.upsert_coupon(data, payload, coupon_id)
        result = coupon_mod.serialize(coupon)
    return ok(coupon=result, message="Coupon updated.")


@app.route("/api/coupons/<coupon_id>", methods=["DELETE"])
@api_route
def api_delete_coupon(coupon_id):
    with db.transaction() as data:
        coupon_mod.delete_coupon(data, coupon_id)
    return ok(message="Coupon deleted.")


@app.route("/api/coupons/validate", methods=["POST"])
@api_route
def api_validate_coupon():
    payload = request.get_json(silent=True) or {}
    data = db.read()
    coupon, discount, error = coupon_mod.evaluate(
        data, payload.get("code"), money(payload.get("subtotal", 0)))
    if error:
        return fail(error, 400)
    return ok(coupon=coupon_mod.serialize(coupon), discount=float(discount),
              message=f"Coupon applied: -{format_money(discount)}")


# ------------------------------------------------------------------ bills API
@app.route("/api/bills/calculate", methods=["POST"])
@api_route
def api_calculate_bill():
    payload = request.get_json(silent=True) or {}
    data = db.read()
    draft = billing_mod.calculate(data, payload)
    return ok(draft=draft, totals_text={
        "subtotal": format_money(draft["subtotal"]),
        "tax": format_money(draft["tax_amount"]),
        "total": format_money(draft["total"]),
        "discount": format_money(draft["total_discount"]),
    })


@app.route("/api/bills", methods=["POST"])
@api_route
def api_create_bill():
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        bill = billing_mod.create_bill(data, payload)
        result = billing_mod.serialize(bill)
    return ok(bill=result, message=f"Invoice {result['invoice_no']} created.",
              redirect=url_for("bill_view", bill_id=result["id"]),
              payment_url=url_for("cfb_payment_page", bill_id=result["id"])
              if result["payment_method"] == "cfb" else "")


@app.route("/api/bills")
@api_route
def api_bills():
    data = db.read()
    settings = data.get("app_settings", {})
    search = (request.args.get("search") or "").strip().lower()
    status = request.args.get("status", "")
    method = request.args.get("method", "")
    start = parse_date(request.args.get("from"))
    end = parse_date(request.args.get("to"))
    rows = []
    for bill in data.get("bills", []):
        if status and bill.get("status") != status:
            continue
        if method and bill.get("payment_method") != method:
            continue
        day = parse_date((bill.get("created_at") or "")[:10])
        if start and day and day < start:
            continue
        if end and day and day > end:
            continue
        if search:
            haystack = " ".join([bill.get("invoice_no", ""), bill.get("customer_name", ""),
                                 bill.get("customer_phone", ""), str(bill.get("total"))]).lower()
            if search not in haystack:
                continue
        rows.append(billing_mod.serialize(bill, settings.get("date_format"), settings.get("time_format")))
    limit = to_int(request.args.get("limit", 200), 200, 1, 2000)
    return ok(bills=rows[:limit], total=len(rows))


@app.route("/api/bills/<bill_id>")
@api_route
def api_bill(bill_id):
    data = db.read()
    settings = data.get("app_settings", {})
    bill = _find_bill(data, bill_id)
    txn = next((t for t in data.get("cfb_transactions", []) if t.get("bill_id") == bill_id), None)
    return ok(bill=billing_mod.serialize(bill, settings.get("date_format"), settings.get("time_format")),
              cfb_txn=cfb.serialize_txn(txn) if txn else None)


@app.route("/api/bills/<bill_id>/pay", methods=["POST"])
@api_route
def api_pay_bill(bill_id):
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        bill = _find_bill(data, bill_id)
        amount = money(payload.get("amount"))
        if amount <= 0:
            raise ValidationError("Enter an amount greater than zero.")
        billing_mod.add_cash_payment(data, bill, amount, note=clean_text(payload.get("note"), 150))
        result = billing_mod.serialize(bill)
    return ok(bill=result, message="Payment recorded.")


@app.route("/api/bills/<bill_id>/cancel", methods=["POST"])
@api_route
def api_cancel_bill(bill_id):
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        bill = _find_bill(data, bill_id)
        billing_mod.mark_bill_cancelled(data, bill, payload.get("reason", ""))
        result = billing_mod.serialize(bill)
    return ok(bill=result, message="Bill cancelled.")


# ------------------------------------------------------------------ reports API
@app.route("/api/reports")
@api_route
def api_reports():
    data = db.read()
    start = request.args.get("from") or (datetime.now() - timedelta(days=29)).strftime("%Y-%m-%d")
    end = request.args.get("to") or today_str()
    report = billing_mod.sales_report(data, start, end)
    return ok(report=report)


# ---------------------------------------------------------------- settings API
SETTING_KEYS = {
    "currency": str, "currency_code": str, "date_format": str, "time_format": str,
    "default_paper_size": str, "invoice_prefix": str, "allow_price_edit": bool,
    "low_stock_threshold": int, "inr_to_brad": float, "round_off": bool,
}
SHOP_KEYS = ("name", "tagline", "address", "phone", "email", "gstin", "website",
             "invoice_heading", "invoice_footer", "thank_you", "terms", "logo")


def _coerce(kind, value):
    if kind is bool:
        return to_bool(value)
    if kind is int:
        return to_int(value, 0, 0, 100000)
    if kind is float:
        return float(money(value))
    return clean_text(value, 2000)


@app.route("/api/settings")
@api_route
def api_settings():
    data = db.read()
    return ok(settings=safe_settings(data), shop=data.get("shop_details", {}))


@app.route("/api/settings", methods=["POST"])
@api_route
def api_save_settings():
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        settings = data.setdefault("app_settings", {})
        general = payload.get("general") or {}
        for key, kind in SETTING_KEYS.items():
            if key in general:
                settings[key] = _coerce(kind, general[key])
        if not clean_text(settings.get("invoice_prefix"), 10):
            settings["invoice_prefix"] = "KB"
        settings["invoice_prefix"] = clean_text(settings["invoice_prefix"], 10).upper()
        if settings.get("default_paper_size") not in billing_mod.PAPER_SIZES:
            settings["default_paper_size"] = "a4"
        if money(settings.get("inr_to_brad", 1)) <= 0:
            raise ValidationError("INR to BRAD rate must be greater than zero.")

        tax = payload.get("tax") or {}
        if tax:
            current = settings.setdefault("tax", {})
            for key in ("enabled",):
                if key in tax:
                    current[key] = to_bool(tax[key])
            for key in ("inclusive", "show_breakup"):
                if key in tax:
                    current[key] = to_bool(tax[key])
            if "rate" in tax:
                rate = money(tax["rate"])
                if rate < 0 or rate > 100:
                    raise ValidationError("Tax rate must be between 0 and 100.")
                current["rate"] = float(rate)
            if "name" in tax:
                current["name"] = clean_text(tax["name"], 30) or "Tax"

        printing = payload.get("printing") or {}
        if printing:
            current = settings.setdefault("printing", {})
            if "paper_size" in printing and printing["paper_size"] in billing_mod.PAPER_SIZES:
                current["paper_size"] = printing["paper_size"]
            if "font_size" in printing:
                current["font_size"] = to_int(printing["font_size"], 11, 7, 18)
            if "margin_mm" in printing:
                current["margin_mm"] = to_int(printing["margin_mm"], 6, 3, 25)
            if "alignment" in printing and printing["alignment"] in ("left", "center"):
                current["alignment"] = printing["alignment"]
            for key in ("bold_text", "compact", "show_logo", "show_tax_breakup", "show_qr"):
                if key in printing:
                    current[key] = to_bool(printing[key])

        shop = payload.get("shop") or {}
        if shop:
            details = data.setdefault("shop_details", {})
            for key in SHOP_KEYS:
                if key in shop:
                    details[key] = clean_text(shop[key], 3000)
            if not details.get("name"):
                raise ValidationError("Shop name cannot be empty.")
            if "custom_fields" in shop and isinstance(shop["custom_fields"], list):
                cleaned = []
                for field in shop["custom_fields"][:12]:
                    if isinstance(field, dict) and clean_text(field.get("label"), 60):
                        cleaned.append({"label": clean_text(field["label"], 60),
                                        "value": clean_text(field.get("value"), 200)})
                details["custom_fields"] = cleaned

        result = safe_settings(data)
        shop_result = data.get("shop_details", {})
    return ok(settings=result, shop=shop_result, message="Settings saved.")


@app.route("/api/settings/cfb", methods=["POST"])
@api_route
def api_save_cfb():
    payload = request.get_json(silent=True) or {}
    with db.transaction() as data:
        cfg = data.setdefault("app_settings", {}).setdefault("cfb", {})
        base_url = clean_text(payload.get("base_url"), 300).rstrip("/")
        if base_url and not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise ValidationError("CFB Base URL must start with http:// or https://")
        cfg["base_url"] = base_url

        if payload.get("clear_api_key"):
            cfg["api_key"] = ""
        elif payload.get("api_key"):
            cfg["api_key"] = clean_text(payload["api_key"], 300)

        for key, fallback in (("initiate_endpoint", "/api/pay/initiate"),
                              ("verify_endpoint", "/api/pay/verify"),
                              ("card_validate_endpoint", "/api/cards/validate"),
                              ("card_lookup_endpoint", "/api/cards/lookup")):
            if key in payload:
                value = clean_text(payload[key], 200) or fallback
                if not value.startswith("/"):
                    raise ValidationError(f"{key.replace('_', ' ').title()} must start with '/'.")
                cfg[key] = value
        if "final_url" in payload:
            final_url = clean_text(payload["final_url"], 300)
            if final_url and not final_url.startswith(("http://", "https://")):
                raise ValidationError("Final callback URL must start with http:// or https://")
            cfg["final_url"] = final_url
        if "timeout" in payload:
            cfg["timeout"] = to_int(payload["timeout"], 20, 5, 120)
        for key in ("enabled", "sandbox_mode"):
            if key in payload:
                cfg[key] = to_bool(payload[key])
        if cfg.get("last_status") == "error":
            cfg["last_status"] = "ready" if cfg.get("base_url") else "unconfigured"
        result = safe_settings(data)["cfb"]
    return ok(cfb=result, message="CFB settings saved.")


@app.route("/api/settings/cfb/test", methods=["POST"])
@api_route
def api_test_cfb():
    """Probe CFB with the documented card lookup endpoint (no invented health URL)."""
    payload = request.get_json(silent=True) or {}
    card = clean_text(payload.get("card_number"), 30)
    with db.transaction() as data:
        result = cfb.card_lookup(data, card) if card else cfb.card_validate(data, "4111111111111111")
        cfg = data.setdefault("app_settings", {}).setdefault("cfb", {})
        cfg["last_status"] = "ok"
        cfg["last_checked"] = now_iso()
        state = cfb.connection_state(cfg)
    return ok(result=result, connection=state, message="CFB responded successfully.")


@app.route("/api/demo/seed", methods=["POST"])
@api_route
def api_demo_seed():
    with db.transaction() as data:
        result = demo_mod.seed(data)
    return ok(counts=result, message="Sample catalogue loaded.")


@app.route("/api/shop/logo", methods=["POST"])
@api_route
def api_shop_logo():
    path = _save_upload(request.files.get("logo"), "logo")
    with db.transaction() as data:
        data.setdefault("shop_details", {})["logo"] = path
    return ok(logo=path, message="Logo updated.")


@app.route("/api/shop/logo", methods=["DELETE"])
@api_route
def api_shop_logo_delete():
    with db.transaction() as data:
        data.setdefault("shop_details", {})["logo"] = ""
    return ok(message="Logo removed.")


# -------------------------------------------------------------------- CFB APIs
def _public_base():
    configured = (db.read().get("app_settings", {}).get("cfb", {}) or {}).get("final_url") or ""
    return request.host_url.rstrip("/")


def _final_url():
    cfg = db.read().get("app_settings", {}).get("cfb", {}) or {}
    return (cfg.get("final_url") or "").strip() or (request.host_url.rstrip("/") + "/payment/callback")


@app.route("/api/cfb/initiate/<bill_id>", methods=["POST"])
@api_route
def api_cfb_initiate(bill_id):
    force_new = to_bool((request.get_json(silent=True) or {}).get("force_new", False))
    with db.transaction() as data:
        bill = _find_bill(data, bill_id)
        txn = cfb.initiate_payment(data, bill, _final_url(), public_base=_public_base(), force_new=force_new)
        payload = cfb.serialize_txn(txn)
        bill_status = {"payment_status": bill.get("payment_status"), "status": bill.get("status")}
    return ok(txn=payload, bill=bill_status,
              message="CFB payment session ready.",
              qr_url=url_for("api_cfb_qr", bill_id=bill_id))


@app.route("/api/cfb/status/<bill_id>")
@api_route
def api_cfb_status(bill_id):
    with db.transaction() as data:
        bill = _find_bill(data, bill_id)
        if bill.get("payment_status") == "paid":
            txn = next((t for t in data.get("cfb_transactions", []) if t.get("bill_id") == bill_id), None)
            return ok(paid=True, status="paid", message="Payment already verified.",
                      bill=billing_mod.serialize(bill), txn=cfb.serialize_txn(txn) if txn else None)
        txn = next((t for t in data.get("cfb_transactions", [])
                    if t.get("bill_id") == bill_id and t.get("session_key")), None)
        if not txn:
            return fail("No CFB payment has been started for this bill.", 400)
        result = cfb.check_status(data, txn["session_key"])
        return ok(paid=result["ok"], status=result["status"], message=result["message"],
                  amount=result.get("amount"), bill=billing_mod.serialize(bill),
                  txn=cfb.serialize_txn(txn))


@app.route("/api/cfb/qr/<bill_id>.png")
@api_route
def api_cfb_qr(bill_id):
    with db.transaction() as data:
        bill = _find_bill(data, bill_id)
        txn = next((t for t in data.get("cfb_transactions", [])
                    if t.get("bill_id") == bill_id and t.get("payment_url")), None)
        if not txn:
            txn = cfb.initiate_payment(data, bill, _final_url(), public_base=_public_base())
        payment_url = txn.get("payment_url")
        if not payment_url:
            raise ValidationError("CFB did not return a payment URL.")
        import qrcode
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M,
                           box_size=10, border=3)
        qr.add_data(payment_url)
        qr.make(fit=True)
        image = qr.make_image(fill_color="#111827", back_color="#ffffff")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        buffer.seek(0)
        invoice_no = bill.get("invoice_no", "bill")
    response = send_file(buffer, mimetype="image/png", as_attachment=to_bool(request.args.get("download")),
                         download_name=f"cfb-qr-{invoice_no}.png", max_age=0)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/cfb/card/<card_number>")
@api_route
def api_cfb_card(card_number):
    data = db.read()
    return ok(card=cfb.card_validate(data, card_number))


@app.route("/api/cfb/lookup/<card_number>")
@api_route
def api_cfb_lookup(card_number):
    data = db.read()
    return ok(card=cfb.card_lookup(data, card_number))


@app.route("/api/cfb/transactions")
@api_route
def api_cfb_transactions():
    data = db.read()
    rows = [cfb.serialize_txn(t) for t in data.get("cfb_transactions", [])[:100]]
    return ok(transactions=rows, logs=data.get("payment_logs", [])[:50])


# ------------------------------------------------------------------- backup API
@app.route("/api/backup/export")
def api_backup_export():
    payload = backup_mod.export_payload(db.read())
    name = f"kwic-bill-backup-{datetime.now():%Y%m%d-%H%M%S}.json"
    return send_file(io.BytesIO(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")),
                     mimetype="application/json", as_attachment=True, download_name=name)


def _read_backup_upload():
    file = request.files.get("file")
    if file and file.filename:
        raw = file.read()
        try:
            return json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValidationError("That file is not valid JSON.")
    payload = request.get_json(silent=True)
    if payload:
        return payload
    raise ValidationError("Attach a backup JSON file.")


@app.route("/api/backup/preview", methods=["POST"])
@api_route
def api_backup_preview():
    payload = _read_backup_upload()
    valid, errors, preview = backup_mod.validate_import(payload)
    return ok(valid=valid, errors=errors, preview=preview)


@app.route("/api/backup/restore", methods=["POST"])
@api_route
def api_backup_restore():
    if not to_bool(request.form.get("confirm") or (request.get_json(silent=True) or {}).get("confirm")):
        return fail("Confirm the restore to continue.", 400)
    payload = _read_backup_upload()
    valid, errors, preview = backup_mod.validate_import(payload)
    if not valid:
        return fail("Backup rejected: " + "; ".join(errors), 400, errors=errors)
    restored = backup_mod.prepare_restore(payload)
    db.write(restored)
    return ok(message="Backup restored successfully.", preview=preview)


@app.route("/api/backup/create", methods=["POST"])
@api_route
def api_backup_create():
    name = backup_mod.create_backup_file(db.read())
    return ok(name=name, message=f"Backup saved as {name}.")


@app.route("/api/backup/list")
@api_route
def api_backup_list():
    return ok(backups=db.list_backups())


@app.route("/api/backup/download/<name>")
@api_route
def api_backup_download(name):
    payload = backup_mod.read_backup_file(name)
    return send_file(io.BytesIO(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")),
                     mimetype="application/json", as_attachment=True, download_name=os.path.basename(name))


@app.route("/api/backup/restore-file", methods=["POST"])
@api_route
def api_backup_restore_file():
    payload = request.get_json(silent=True) or {}
    if not to_bool(payload.get("confirm")):
        return fail("Confirm the restore to continue.", 400)
    backup_payload = backup_mod.read_backup_file(payload.get("name"))
    valid, errors, preview = backup_mod.validate_import(backup_payload)
    if not valid:
        return fail("Backup rejected: " + "; ".join(errors), 400, errors=errors)
    db.write(backup_mod.prepare_restore(backup_payload))
    return ok(message="Backup restored successfully.", preview=preview)


@app.route("/api/backup/<name>", methods=["DELETE"])
@api_route
def api_backup_delete(name):
    safe = os.path.basename(name or "")
    path = os.path.join(BASE_DIR, "backups", safe)
    if not safe or not os.path.isfile(path):
        raise FileNotFoundError("Backup not found.")
    os.remove(path)
    return ok(message="Backup deleted.")


# ------------------------------------------------------------------- error pages
@app.errorhandler(RequestEntityTooLarge)
def too_large(_error):
    if request.path.startswith("/api/"):
        return fail("Upload is too large (maximum 10 MB).", 413)
    return render_template("error.html", page="", code=413,
                           message="That upload is too large.", **context()), 413


@app.errorhandler(404)
def not_found(_error):
    if request.path.startswith("/api/"):
        return fail("Not found.", 404)
    return render_template("error.html", page="", code=404,
                           message="The page you are looking for does not exist.", **context()), 404


@app.errorhandler(500)
def server_error(_error):  # pragma: no cover
    if request.path.startswith("/api/"):
        return fail("Internal server error.", 500)
    return render_template("error.html", page="", code=500,
                           message="Something went wrong on our side.", **context()), 500


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.template_filter("money")
def money_filter(value):
    return format_money(value)


@app.template_filter("amt")
def amount_filter(value):
    settings = db.read().get("app_settings", {})
    return f"{settings.get('currency', '₹')}{format_money(value)}"


@app.template_filter("dt")
def datetime_filter(value):
    settings = db.read().get("app_settings", {})
    return format_datetime(value, settings.get("date_format"), settings.get("time_format"))


_CFB_RECONCILER_LOCK = threading.Lock()
_CFB_RECONCILER_STARTED = False


def _start_cfb_reconciler():
    """Start one background verifier so CFB-paid bills settle even if the browser closes."""
    global _CFB_RECONCILER_STARTED
    if os.environ.get("CFB_RECONCILE", "1").strip().lower() in {"0", "false", "no", "off"}:
        return
    if "pytest" in sys.modules:
        return
    with _CFB_RECONCILER_LOCK:
        if _CFB_RECONCILER_STARTED:
            return
        _CFB_RECONCILER_STARTED = True
    interval = max(10, to_int(os.environ.get("CFB_RECONCILE_SECONDS"), 30))

    def loop():
        while True:
            time.sleep(interval)
            try:
                cfb.reconcile_pending()
            except Exception:  # pragma: no cover - background worker must survive
                traceback.print_exc()

    threading.Thread(target=loop, name="cfb-reconciler", daemon=True).start()


@app.before_request
def _ensure_cfb_reconciler():
    _start_cfb_reconciler()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=bool(os.environ.get("FLASK_DEBUG")))
