"""Coupon codes: percentage or fixed discounts with limits and expiry."""
from .products import ValidationError
from .utils import clean_text, money, new_id, now_iso, parse_date, to_bool, to_int, today_str


def find_coupon(data, code):
    code = (code or "").strip().upper()
    for coupon in data.get("coupons", []):
        if coupon.get("code", "").upper() == code:
            return coupon
    return None


def find_coupon_by_id(data, coupon_id):
    return next((c for c in data.get("coupons", []) if c.get("id") == coupon_id), None)


def upsert_coupon(data, payload, coupon_id=None):
    code = clean_text(payload.get("code"), 30).upper().replace(" ", "")
    if not code:
        raise ValidationError("Coupon code is required.")
    if len(code) < 3:
        raise ValidationError("Coupon code must be at least 3 characters.")

    kind = payload.get("type", "percent")
    if kind not in ("percent", "fixed"):
        raise ValidationError("Coupon type must be percent or fixed.")

    value = money(payload.get("value"))
    if value <= 0:
        raise ValidationError("Discount value must be greater than zero.")
    if kind == "percent" and value > 100:
        raise ValidationError("Percentage discount cannot exceed 100.")

    coupon = find_coupon_by_id(data, coupon_id) if coupon_id else None
    is_new = coupon is None
    if is_new:
        coupon = {"id": new_id("cpn-"), "created_at": now_iso(), "used_count": 0}
        data.setdefault("coupons", []).append(coupon)

    clash = find_coupon(data, code)
    if clash and clash["id"] != coupon["id"]:
        raise ValidationError("Another coupon already uses that code.")

    coupon.update({
        "code": code,
        "type": kind,
        "value": float(value),
        "min_purchase": float(money(payload.get("min_purchase", 0))),
        "max_discount": float(money(payload.get("max_discount", 0))),
        "expires_on": (parse_date(payload.get("expires_on")).isoformat()
                       if parse_date(payload.get("expires_on")) else ""),
        "usage_limit": to_int(payload.get("usage_limit", 0), 0, 0, 1000000),
        "active": to_bool(payload.get("active", True)),
        "description": clean_text(payload.get("description"), 200),
        "updated_at": now_iso(),
    })
    return coupon


def delete_coupon(data, coupon_id):
    if not find_coupon_by_id(data, coupon_id):
        raise ValidationError("Coupon not found.")
    data["coupons"] = [c for c in data["coupons"] if c.get("id") != coupon_id]
    return True


def evaluate(data, code, subtotal):
    """Return (coupon, discount_amount, error_message)."""
    subtotal = money(subtotal)
    if not (code or "").strip():
        return None, money(0), "Enter a coupon code."
    coupon = find_coupon(data, code)
    if not coupon:
        return None, money(0), "Invalid coupon code."
    if not coupon.get("active", True):
        return None, money(0), "This coupon is not active."
    expires = parse_date(coupon.get("expires_on"))
    if expires and expires < parse_date(today_str()):
        return None, money(0), "This coupon has expired."
    minimum = money(coupon.get("min_purchase", 0))
    if subtotal < minimum:
        currency = (data.get("app_settings", {}) or {}).get("currency", "₹")
        return None, money(0), f"Minimum purchase of {currency}{minimum:,.2f} required for this coupon."
    limit = to_int(coupon.get("usage_limit", 0))
    if limit and to_int(coupon.get("used_count", 0)) >= limit:
        return None, money(0), "This coupon has reached its usage limit."

    if coupon.get("type") == "percent":
        discount = money(subtotal * money(coupon.get("value")) / 100)
    else:
        discount = money(coupon.get("value"))
    cap = money(coupon.get("max_discount", 0))
    if cap > 0 and discount > cap:
        discount = cap
    if discount > subtotal:
        discount = subtotal
    return coupon, discount, ""


def mark_used(data, coupon_id):
    coupon = find_coupon_by_id(data, coupon_id)
    if coupon:
        coupon["used_count"] = to_int(coupon.get("used_count", 0)) + 1


def serialize(coupon):
    expires = parse_date(coupon.get("expires_on"))
    active = bool(coupon.get("active", True))
    expired = bool(expires and expires < parse_date(today_str()))
    limit = to_int(coupon.get("usage_limit", 0))
    exhausted = bool(limit and to_int(coupon.get("used_count", 0)) >= limit)
    return {
        "id": coupon.get("id"),
        "code": coupon.get("code", ""),
        "type": coupon.get("type", "percent"),
        "value": float(money(coupon.get("value"))),
        "min_purchase": float(money(coupon.get("min_purchase", 0))),
        "max_discount": float(money(coupon.get("max_discount", 0))),
        "expires_on": coupon.get("expires_on", ""),
        "usage_limit": limit,
        "used_count": to_int(coupon.get("used_count", 0)),
        "active": active,
        "description": coupon.get("description", ""),
        "usable": active and not expired and not exhausted,
        "status": "expired" if expired else ("exhausted" if exhausted else ("active" if active else "disabled")),
        "created_at": coupon.get("created_at", ""),
    }
