"""Product and category operations. All functions mutate the passed data dict."""
from .utils import clean_text, money, new_id, now_iso, to_bool, to_float, to_int

VALID_UNITS = {"pcs", "kg", "g", "l", "ml", "box", "pack", "dozen", "mtr"}


class ValidationError(Exception):
    pass


def find_product(data, product_id):
    for product in data.get("products", []):
        if product.get("id") == product_id:
            return product
    return None


def category_names(data):
    return [c.get("name") for c in data.get("categories", [])]


def ensure_category(data, name):
    name = clean_text(name, 60)
    if not name:
        return "General"
    for cat in data.get("categories", []):
        if cat.get("name", "").lower() == name.lower():
            return cat["name"]
    data.setdefault("categories", []).append({"id": new_id("cat-"), "name": name, "created_at": now_iso()})
    return name


def add_category(data, name):
    name = clean_text(name, 60)
    if not name:
        raise ValidationError("Category name is required.")
    if any(c.get("name", "").lower() == name.lower() for c in data.get("categories", [])):
        raise ValidationError("That category already exists.")
    category = {"id": new_id("cat-"), "name": name, "created_at": now_iso()}
    data.setdefault("categories", []).append(category)
    return category


def delete_category(data, category_id):
    categories = data.get("categories", [])
    target = next((c for c in categories if c.get("id") == category_id), None)
    if not target:
        raise ValidationError("Category not found.")
    if target.get("name") == "General":
        raise ValidationError("The General category cannot be deleted.")
    for product in data.get("products", []):
        if product.get("category") == target["name"]:
            product["category"] = "General"
    data["categories"] = [c for c in categories if c.get("id") != category_id]
    return True


def upsert_product(data, payload, product_id=None):
    """Create or update a product. Stock is only changed through inventory moves."""
    name = clean_text(payload.get("name"), 120)
    if not name:
        raise ValidationError("Product name is required.")

    price = money(payload.get("price"))
    if price < 0:
        raise ValidationError("Price cannot be negative.")
    cost = money(payload.get("cost_price", 0))
    if cost < 0:
        raise ValidationError("Cost price cannot be negative.")

    discount = money(payload.get("discount_percent", 0))
    if discount < 0 or discount > 100:
        raise ValidationError("Discount must be between 0 and 100 percent.")

    unit = clean_text(payload.get("unit") or "pcs", 10).lower()
    if unit not in VALID_UNITS:
        unit = "pcs"

    product = find_product(data, product_id) if product_id else None
    is_new = product is None
    if is_new:
        product = {
            "id": new_id("prd-"),
            "created_at": now_iso(),
            "stock": 0,
        }
        data.setdefault("products", []).append(product)

    product.update({
        "name": name,
        "sku": clean_text(payload.get("sku"), 40),
        "category": ensure_category(data, payload.get("category") or "General"),
        "price": float(price),
        "cost_price": float(cost),
        "discount_percent": float(discount),
        "unit": unit,
        "description": clean_text(payload.get("description"), 600),
        "image": clean_text(payload.get("image"), 300),
        "active": to_bool(payload.get("active", True)),
        "track_stock": to_bool(payload.get("track_stock", True)),
        "low_stock_threshold": to_int(payload.get("low_stock_threshold", 0), 0, 0, 1000000),
        "updated_at": now_iso(),
    })

    if is_new and payload.get("stock") not in (None, ""):
        product["stock"] = max(0, to_int(payload.get("stock"), 0))
    return product


def set_product_image(data, product_id, image_path):
    product = find_product(data, product_id)
    if not product:
        raise ValidationError("Product not found.")
    product["image"] = image_path
    product["updated_at"] = now_iso()
    return product


def delete_product(data, product_id):
    product = find_product(data, product_id)
    if not product:
        raise ValidationError("Product not found.")
    data["products"] = [p for p in data["products"] if p.get("id") != product_id]
    data["inventory"]["movements"] = [
        m for m in data.get("inventory", {}).get("movements", []) if m.get("product_id") != product_id
    ]
    return True


def effective_price(product):
    """Selling price after the product level discount."""
    price = money(product.get("price"))
    discount = money(product.get("discount_percent", 0))
    if discount <= 0:
        return price
    return money(price - (price * discount / 100))


def stock_state(product, default_threshold=5):
    if not product.get("track_stock", True):
        return "untracked"
    stock = to_int(product.get("stock", 0))
    threshold = to_int(product.get("low_stock_threshold") or default_threshold, default_threshold)
    if stock <= 0:
        return "out"
    if stock <= threshold:
        return "low"
    return "ok"


def serialize(product, default_threshold=5):
    price = money(product.get("price"))
    return {
        "id": product.get("id"),
        "name": product.get("name"),
        "sku": product.get("sku", ""),
        "category": product.get("category", "General"),
        "price": float(price),
        "cost_price": float(money(product.get("cost_price", 0))),
        "discount_percent": float(money(product.get("discount_percent", 0))),
        "effective_price": float(effective_price(product)),
        "unit": product.get("unit", "pcs"),
        "description": product.get("description", ""),
        "image": product.get("image", ""),
        "active": bool(product.get("active", True)),
        "track_stock": bool(product.get("track_stock", True)),
        "stock": to_int(product.get("stock", 0)),
        "low_stock_threshold": to_int(product.get("low_stock_threshold", 0)),
        "stock_state": stock_state(product, default_threshold),
        "created_at": product.get("created_at", ""),
        "updated_at": product.get("updated_at", ""),
    }


def list_products(data, search="", category="", active_only=False, include_out_of_stock=True):
    term = (search or "").strip().lower()
    rows = []
    for product in data.get("products", []):
        if active_only and not product.get("active", True):
            continue
        if category and product.get("category") != category:
            continue
        if term:
            haystack = " ".join([
                str(product.get("name", "")), str(product.get("sku", "")),
                str(product.get("category", "")), str(product.get("description", "")),
            ]).lower()
            if term not in haystack:
                continue
        if not include_out_of_stock and product.get("track_stock", True) and to_int(product.get("stock")) <= 0:
            continue
        rows.append(product)
    rows.sort(key=lambda p: (p.get("category", ""), p.get("name", "").lower()))
    return rows
