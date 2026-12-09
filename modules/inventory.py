"""Inventory movements: every stock change is journalled."""
from .products import find_product, stock_state, ValidationError
from .utils import clean_text, new_id, now_iso, to_int


def record_movement(data, product, delta, kind, note="", ref="", allow_negative=False):
    """Apply a stock delta and journal it. Returns the movement record."""
    if not product.get("track_stock", True):
        return None
    delta = to_int(delta)
    if delta == 0:
        return None
    current = to_int(product.get("stock", 0))
    new_stock = current + delta
    if new_stock < 0 and not allow_negative:
        raise ValidationError(f"Only {current} {product.get('unit', 'pcs')} of '{product.get('name')}' in stock.")
    product["stock"] = max(new_stock, 0) if not allow_negative else new_stock
    product["updated_at"] = now_iso()
    movement = {
        "id": new_id("mov-"),
        "product_id": product["id"],
        "product_name": product.get("name", ""),
        "delta": delta,
        "kind": kind,
        "stock_after": product["stock"],
        "note": clean_text(note, 200),
        "ref": ref,
        "created_at": now_iso(),
    }
    data.setdefault("inventory", {}).setdefault("movements", []).append(movement)
    return movement


def set_stock(data, product_id, new_stock, note=""):
    product = find_product(data, product_id)
    if not product:
        raise ValidationError("Product not found.")
    target = max(0, to_int(new_stock))
    delta = target - to_int(product.get("stock", 0))
    if delta == 0:
        return product
    record_movement(data, product, delta, "adjustment", note or "Manual stock adjustment")
    return product


def add_stock(data, product_id, quantity, note=""):
    product = find_product(data, product_id)
    if not product:
        raise ValidationError("Product not found.")
    quantity = to_int(quantity)
    if quantity <= 0:
        raise ValidationError("Quantity to add must be greater than zero.")
    record_movement(data, product, quantity, "purchase", note or "Stock added")
    return product


def remove_stock(data, product_id, quantity, note=""):
    product = find_product(data, product_id)
    if not product:
        raise ValidationError("Product not found.")
    quantity = to_int(quantity)
    if quantity <= 0:
        raise ValidationError("Quantity to remove must be greater than zero.")
    record_movement(data, product, -quantity, "damage", note or "Stock removed")
    return product


def deduct_for_bill(data, bill):
    """Deduct sold quantities exactly once per bill."""
    if bill.get("inventory_deducted"):
        return False
    for item in bill.get("items", []):
        product = find_product(data, item.get("product_id"))
        if not product:
            continue
        record_movement(
            data, product, -to_int(item.get("qty")), "sale",
            note=f"Sale on {bill.get('invoice_no')}", ref=bill.get("id"),
            allow_negative=True,
        )
    bill["inventory_deducted"] = True
    return True


def movements(data, product_id=None, limit=200):
    rows = list(data.get("inventory", {}).get("movements", []))
    if product_id:
        rows = [r for r in rows if r.get("product_id") == product_id]
    rows.reverse()
    return rows[:limit]


def summary(data, threshold=5):
    products = data.get("products", [])
    tracked = [p for p in products if p.get("track_stock", True)]
    low = [p for p in tracked if stock_state(p, threshold) == "low"]
    out = [p for p in tracked if stock_state(p, threshold) == "out"]
    total_units = sum(to_int(p.get("stock", 0)) for p in tracked)
    value = 0.0
    for product in tracked:
        value += float(product.get("cost_price") or product.get("price") or 0) * to_int(product.get("stock", 0))
    return {
        "products": len(products),
        "tracked": len(tracked),
        "low": len(low),
        "out": len(out),
        "units": total_units,
        "stock_value": round(value, 2),
        "low_items": low[:50],
        "out_items": out[:50],
    }
