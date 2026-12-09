"""Bill calculation, creation, payment application and reporting."""
from datetime import datetime, timedelta
from decimal import Decimal

from . import coupons as coupon_mod
from . import customers as customer_mod
from . import inventory as inventory_mod
from .products import ValidationError, effective_price, find_product
from .utils import (clean_text, money, new_id, normalize_phone, now_iso, parse_date,
                    to_bool, to_float, to_int, today_str)

PAPER_SIZES = ("a4", "a5", "80mm", "58mm")
OPEN_STATUSES = {"pending", "partial", "failed"}


# --------------------------------------------------------------- numbering
def next_invoice_number(data):
    settings = data.get("app_settings", {})
    counter = data.setdefault("invoice_counter", {})
    prefix = clean_text(settings.get("invoice_prefix") or counter.get("prefix") or "KB", 10).upper() or "KB"
    year = datetime.now().year
    if to_int(counter.get("year")) != year:
        counter["year"] = year
        counter["last_number"] = max(0, to_int(settings.get("invoice_start", 1)) - 1)
    counter["prefix"] = prefix
    existing = {b.get("invoice_no") for b in data.get("bills", [])}
    for _ in range(100000):
        counter["last_number"] = to_int(counter.get("last_number", 0)) + 1
        candidate = f"{prefix}-{year}-{counter['last_number']:04d}"
        if candidate not in existing:
            return candidate
    raise ValidationError("Invoice numbering space exhausted for this year.")


# -------------------------------------------------------------- calculation
def _clean_items(data, payload_items):
    settings = data.get("app_settings", {})
    allow_edit = to_bool(settings.get("allow_price_edit", True))
    items = []
    for raw in payload_items or []:
        if not isinstance(raw, dict):
            continue
        qty = to_float(raw.get("qty", 1))
        if qty <= 0:
            raise ValidationError("Quantity must be greater than zero.")
        product_id = raw.get("product_id") or ""
        product = find_product(data, product_id) if product_id else None

        if product:
            if not product.get("active", True):
                raise ValidationError(f"'{product.get('name')}' is disabled and cannot be billed.")
            base_price = effective_price(product)
            price = money(raw.get("price")) if allow_edit and raw.get("price") not in (None, "") else base_price
            if price < 0:
                raise ValidationError("Price cannot be negative.")
            name = product.get("name", "")
            unit = product.get("unit", "pcs")
            if product.get("track_stock", True):
                available = to_int(product.get("stock", 0))
                if qty > available:
                    raise ValidationError(
                        f"Only {available} {unit} of '{name}' available in stock."
                    )
        else:
            name = clean_text(raw.get("name"), 120)
            if not name:
                raise ValidationError("Custom items need a name.")
            price = money(raw.get("price"))
            if price < 0:
                raise ValidationError("Price cannot be negative.")
            unit = clean_text(raw.get("unit") or "pcs", 10) or "pcs"

        line_discount = money(raw.get("discount_percent", 0))
        if line_discount < 0 or line_discount > 100:
            raise ValidationError("Item discount must be between 0 and 100 percent.")
        gross = money(price * Decimal(str(qty)))
        line_total = money(gross - (gross * line_discount / 100))
        items.append({
            "product_id": product.get("id") if product else "",
            "name": name,
            "price": float(price),
            "qty": float(qty),
            "unit": unit,
            "discount_percent": float(line_discount),
            "line_total": float(line_total),
        })
    if not items:
        raise ValidationError("Add at least one product to the bill.")
    return items


def calculate(data, payload):
    """Authoritative, server-side bill calculation. Never trusts client totals."""
    settings = data.get("app_settings", {})
    items = _clean_items(data, payload.get("items"))
    subtotal = sum((money(i["line_total"]) for i in items), money(0))

    coupon = None
    coupon_discount = money(0)
    coupon_code = clean_text(payload.get("coupon_code"), 30).upper()
    if coupon_code:
        coupon, coupon_discount, error = coupon_mod.evaluate(data, coupon_code, subtotal)
        if error:
            raise ValidationError(error)

    discount_percent = money(payload.get("discount_percent", 0))
    if discount_percent < 0 or discount_percent > 100:
        raise ValidationError("Bill discount must be between 0 and 100 percent.")
    discount_amount = money(payload.get("discount_amount", 0))
    if discount_amount < 0:
        raise ValidationError("Bill discount cannot be negative.")

    after_coupon = money(subtotal - coupon_discount)
    percent_cut = money(after_coupon * discount_percent / 100)
    manual_cut = min(discount_amount, money(after_coupon - percent_cut))
    taxable = money(after_coupon - percent_cut - manual_cut)

    tax_settings = settings.get("tax", {})
    tax_rate = money(payload.get("tax_rate", tax_settings.get("rate", 0)))
    if tax_rate < 0 or tax_rate > 100:
        raise ValidationError("Tax rate must be between 0 and 100.")
    tax_enabled = to_bool(payload.get("tax_enabled", tax_settings.get("enabled", True)))
    inclusive = to_bool(payload.get("tax_inclusive", tax_settings.get("inclusive", False)))

    tax_amount = money(0)
    if tax_enabled and tax_rate > 0:
        if inclusive:
            tax_amount = money(taxable - (taxable / (1 + tax_rate / 100)))
        else:
            tax_amount = money(taxable * tax_rate / 100)

    total = money(taxable + (0 if inclusive else tax_amount))
    round_off = money(0)
    if to_bool(settings.get("round_off", False)):
        rounded = money(Decimal(str(int(total.to_integral_value(rounding="ROUND_HALF_UP")))))
        round_off = money(rounded - total)
        total = rounded

    return {
        "items": items,
        "subtotal": float(subtotal),
        "coupon_id": coupon.get("id") if coupon else "",
        "coupon_code": coupon.get("code", "") if coupon else "",
        "coupon_discount": float(coupon_discount),
        "discount_percent": float(discount_percent),
        "discount_amount": float(money(percent_cut + manual_cut)),
        "taxable": float(taxable),
        "tax_enabled": tax_enabled,
        "tax_name": clean_text(payload.get("tax_name") or tax_settings.get("name", "GST"), 30),
        "tax_rate": float(tax_rate),
        "tax_inclusive": inclusive,
        "tax_amount": float(tax_amount),
        "round_off": float(round_off),
        "total": float(total),
        "total_discount": float(money(coupon_discount + percent_cut + manual_cut)),
    }


# ------------------------------------------------------------------ creation
def create_bill(data, payload):
    settings = data.get("app_settings", {})
    draft = calculate(data, payload)

    customer = None
    customer_id = payload.get("customer_id") or ""
    if customer_id:
        customer = customer_mod.find_customer(data, customer_id)
        if not customer:
            raise ValidationError("Selected customer no longer exists.")
    else:
        name = clean_text(payload.get("customer_name"), 120)
        phone = normalize_phone(payload.get("customer_phone"))
        if name or phone:
            customer = next(
                (c for c in data.get("customers", [])
                 if phone and c.get("phone") == phone and c.get("name", "").lower() == name.lower()),
                None,
            )
            if not customer and name:
                customer = customer_mod.upsert_customer(data, {"name": name, "phone": phone,
                                                               "address": payload.get("customer_address")})

    paper = (payload.get("paper_size") or settings.get("default_paper_size") or "a4").lower()
    if paper not in PAPER_SIZES:
        paper = "a4"

    method = (payload.get("payment_method") or "cash").lower()
    if method not in ("cash", "cfb"):
        method = "cash"

    bill = {
        "id": new_id("bil-"),
        "invoice_no": next_invoice_number(data),
        "created_at": now_iso(),
        "date": today_str(),
        "customer_id": customer.get("id") if customer else "",
        "customer_name": (customer.get("name") if customer else clean_text(payload.get("customer_name"), 120)) or "Walk-in customer",
        "customer_phone": (customer.get("phone") if customer else normalize_phone(payload.get("customer_phone"))),
        "items": draft["items"],
        "subtotal": draft["subtotal"],
        "coupon_id": draft["coupon_id"],
        "coupon_code": draft["coupon_code"],
        "coupon_discount": draft["coupon_discount"],
        "discount_percent": draft["discount_percent"],
        "discount_amount": draft["discount_amount"],
        "total_discount": draft["total_discount"],
        "taxable": draft["taxable"],
        "tax_enabled": draft["tax_enabled"],
        "tax_name": draft["tax_name"],
        "tax_rate": draft["tax_rate"],
        "tax_inclusive": draft["tax_inclusive"],
        "tax_amount": draft["tax_amount"],
        "round_off": draft["round_off"],
        "total": draft["total"],
        "amount_paid": 0.0,
        "balance": draft["total"],
        "change_due": 0.0,
        "payment_method": method,
        "payment_status": "pending",
        "status": "open",
        "notes": clean_text(payload.get("notes"), 300),
        "paper_size": paper,
        "inventory_deducted": False,
        "cfb": {},
        "cash": {},
        "created_by": "shopkeeper",
    }

    if bill["coupon_id"]:
        coupon_mod.mark_used(data, bill["coupon_id"])

    if method == "cash":
        received = money(payload.get("amount_received", 0))
        if received < 0:
            raise ValidationError("Amount received cannot be negative.")
        apply_cash_payment(data, bill, received, note="Cash payment at counter")
    else:
        bill["payment_status"] = "pending"
        bill["status"] = "open"

    data.setdefault("bills", []).insert(0, bill)
    for item in bill["items"]:
        data.setdefault("bill_items", []).append({
            "id": new_id("bii-"),
            "bill_id": bill["id"],
            "invoice_no": bill["invoice_no"],
            "product_id": item.get("product_id", ""),
            "name": item["name"],
            "qty": item["qty"],
            "price": item["price"],
            "line_total": item["line_total"],
            "created_at": bill["created_at"],
        })
    if customer:
        customer_mod.refresh_totals(data)
    return bill


# ------------------------------------------------------------------ payments
def record_payment(data, bill, amount, method, status, reference="", note=""):
    payment = {
        "id": new_id("pay-"),
        "bill_id": bill["id"],
        "invoice_no": bill["invoice_no"],
        "amount": float(money(amount)),
        "method": method,
        "status": status,
        "reference": clean_text(reference, 80),
        "note": clean_text(note, 200),
        "created_at": now_iso(),
    }
    data.setdefault("payments", []).insert(0, payment)
    return payment


def log_event(data, kind, message, bill_id="", reference="", level="info"):
    data.setdefault("payment_logs", []).insert(0, {
        "id": new_id("log-"),
        "kind": kind,
        "level": level,
        "message": clean_text(message, 400),
        "bill_id": bill_id,
        "reference": reference,
        "created_at": now_iso(),
    })
    del data["payment_logs"][1000:]


def apply_cash_payment(data, bill, received, note=""):
    total = money(bill["total"])
    received = money(received)
    bill["cash"] = {"amount_received": float(received), "received_at": now_iso()}
    bill["amount_paid"] = float(min(received, total) if received < total else total)
    bill["change_due"] = float(money(received - total)) if received > total else 0.0
    bill["balance"] = float(money(total - received)) if received < total else 0.0
    bill["payment_status"] = "paid" if received >= total else "partial"
    bill["status"] = "paid" if received >= total else "open"
    if received > 0:
        record_payment(data, bill, min(received, total), "cash",
                       "paid" if received >= total else "partial",
                       reference="counter", note=note)
    if received >= total:
        inventory_mod.deduct_for_bill(data, bill)
        settle_bill_meta(data, bill)
    return bill


def add_cash_payment(data, bill, received, note=""):
    """Add a further cash instalment to an open bill."""
    if bill.get("status") == "paid":
        raise ValidationError("This bill is already fully paid.")
    received = money(received)
    if received <= 0:
        raise ValidationError("Enter an amount greater than zero.")
    already = money(bill.get("amount_paid", 0))
    total = money(bill["total"])
    new_paid = min(money(already + received), total)
    bill["amount_paid"] = float(new_paid)
    bill["balance"] = float(money(total - new_paid))
    bill["payment_status"] = "paid" if new_paid >= total else "partial"
    bill["status"] = "paid" if new_paid >= total else "open"
    cash = bill.setdefault("cash", {})
    cash["amount_received"] = float(money(cash.get("amount_received", 0)) + received)
    cash["received_at"] = now_iso()
    record_payment(data, bill, min(received, money(total - already)), "cash",
                   "paid" if bill["payment_status"] == "paid" else "partial", note=note)
    if bill["payment_status"] == "paid":
        inventory_mod.deduct_for_bill(data, bill)
        settle_bill_meta(data, bill)
    if bill.get("customer_id"):
        customer_mod.refresh_totals(data)
    return bill


def settle_bill_meta(data, bill):
    """Called exactly once when a bill becomes fully paid."""
    bill["settled_at"] = now_iso()
    if bill.get("cfb", {}).get("session_key"):
        bill["cfb"]["fulfilled"] = True
    log_event(data, "bill_paid", f"Invoice {bill['invoice_no']} settled via {bill['payment_method']}.",
              bill_id=bill["id"], reference=bill.get("invoice_no", ""))


def mark_bill_cancelled(data, bill, reason=""):
    if bill.get("status") == "paid":
        raise ValidationError("Paid bills cannot be cancelled. Issue a return instead.")
    bill["status"] = "cancelled"
    bill["payment_status"] = "cancelled"
    bill["cancelled_at"] = now_iso()
    bill["cancel_reason"] = clean_text(reason, 200)
    log_event(data, "bill_cancelled", f"Invoice {bill['invoice_no']} cancelled. {reason}".strip(),
              bill_id=bill["id"], reference=bill.get("invoice_no", ""), level="warning")
    return bill


def find_bill(data, bill_id):
    for bill in data.get("bills", []):
        if bill.get("id") == bill_id:
            return bill
    return None


def find_bill_by_invoice(data, invoice_no):
    return next((b for b in data.get("bills", []) if b.get("invoice_no") == invoice_no), None)


def serialize(bill, date_format="dd-mm-yyyy", time_format="12h"):
    from .utils import format_datetime
    row = dict(bill)
    row["created_display"] = format_datetime(bill.get("created_at"), date_format, time_format)
    row["item_count"] = len(bill.get("items", []))
    row["total"] = float(money(bill.get("total")))
    row["balance"] = float(money(bill.get("balance")))
    row["amount_paid"] = float(money(bill.get("amount_paid")))
    row["subtotal"] = float(money(bill.get("subtotal")))
    row["tax_amount"] = float(money(bill.get("tax_amount")))
    row["coupon_discount"] = float(money(bill.get("coupon_discount")))
    row["discount_amount"] = float(money(bill.get("discount_amount")))
    row["total_discount"] = float(money(bill.get("total_discount")))
    row["change_due"] = float(money(bill.get("change_due")))
    row["round_off"] = float(money(bill.get("round_off")))
    return row


# ------------------------------------------------------------------ reporting
def _in_range(bill, start, end):
    day = parse_date(bill.get("created_at", "")[:10])
    if not day:
        return False
    if start and day < start:
        return False
    if end and day > end:
        return False
    return True


def sales_report(data, start=None, end=None):
    start = parse_date(start) if isinstance(start, str) else start
    end = parse_date(end) if isinstance(end, str) else end
    bills = [b for b in data.get("bills", [])
             if b.get("status") != "cancelled" and _in_range(b, start, end)]

    total_sales = money(0)
    total_tax = money(0)
    total_discount = money(0)
    collected = money(0)
    outstanding = money(0)
    by_method = {}
    by_day = {}
    product_map = {}
    coupon_map = {}

    for bill in bills:
        amount = money(bill.get("total"))
        total_sales += amount
        total_tax += money(bill.get("tax_amount"))
        total_discount += money(bill.get("total_discount"))
        collected += money(bill.get("amount_paid"))
        outstanding += money(bill.get("balance"))
        method = bill.get("payment_method", "cash")
        bucket = by_method.setdefault(method, {"count": 0, "total": 0.0, "paid": 0.0})
        bucket["count"] += 1
        bucket["total"] = float(money(bucket["total"]) + amount)
        bucket["paid"] = float(money(bucket["paid"]) + money(bill.get("amount_paid")))
        day = (bill.get("created_at") or "")[:10]
        daily = by_day.setdefault(day, {"count": 0, "total": 0.0})
        daily["count"] += 1
        daily["total"] = float(money(daily["total"]) + amount)
        for item in bill.get("items", []):
            key = item.get("product_id") or item.get("name")
            entry = product_map.setdefault(key, {"name": item.get("name"), "qty": 0.0, "revenue": 0.0})
            entry["qty"] += float(item.get("qty", 0))
            entry["revenue"] = float(money(entry["revenue"]) + money(item.get("line_total")))
        if bill.get("coupon_code"):
            cp = coupon_map.setdefault(bill["coupon_code"], {"uses": 0, "discount": 0.0})
            cp["uses"] += 1
            cp["discount"] = float(money(cp["discount"]) + money(bill.get("coupon_discount")))

    top_products = sorted(product_map.values(), key=lambda p: p["revenue"], reverse=True)[:10]
    days = [{"date": d, "count": v["count"], "total": v["total"]} for d, v in sorted(by_day.items())]
    return {
        "start": start.isoformat() if start else "",
        "end": end.isoformat() if end else "",
        "bills": len(bills),
        "total_sales": float(total_sales),
        "total_tax": float(total_tax),
        "total_discount": float(total_discount),
        "collected": float(collected),
        "outstanding": float(outstanding),
        "average_bill": float(money(total_sales / len(bills))) if bills else 0.0,
        "by_method": by_method,
        "by_day": days,
        "top_products": top_products,
        "coupons": coupon_map,
        "recent": [serialize(b) for b in bills[:15]],
    }


def dashboard_stats(data):
    today = today_str()
    week_start = (datetime.now() - timedelta(days=6)).date()
    bills = [b for b in data.get("bills", []) if b.get("status") != "cancelled"]

    def day_total(target):
        return float(sum((money(b.get("total")) for b in bills if (b.get("created_at") or "")[:10] == target), money(0)))

    today_sales = day_total(today)
    week_sales = float(sum((money(b.get("total")) for b in bills
                            if _in_range(b, week_start, parse_date(today))), money(0)))
    month_prefix = today[:7]
    month_sales = float(sum((money(b.get("total")) for b in bills
                             if (b.get("created_at") or "")[:7] == month_prefix), money(0)))
    today_count = len([b for b in bills if (b.get("created_at") or "")[:10] == today])
    outstanding = float(sum((money(b.get("balance")) for b in bills if b.get("status") != "paid"), money(0)))
    cfb_pending = len([b for b in bills if b.get("payment_method") == "cfb" and b.get("status") != "paid"])

    return {
        "today_sales": today_sales,
        "week_sales": week_sales,
        "month_sales": month_sales,
        "today_count": today_count,
        "total_bills": len(bills),
        "outstanding": outstanding,
        "products": len(data.get("products", [])),
        "customers": len(data.get("customers", [])),
        "cfb_pending": cfb_pending,
        "recent_bills": [serialize(b) for b in bills[:8]],
        "inventory": inventory_mod.summary(data, to_int(data.get("app_settings", {}).get("low_stock_threshold", 5))),
        "sales_7_days": [
            {"date": (datetime.now() - timedelta(days=offset)).strftime("%Y-%m-%d"),
             "total": day_total((datetime.now() - timedelta(days=offset)).strftime("%Y-%m-%d"))}
            for offset in range(6, -1, -1)
        ],
    }
