"""Optional sample catalogue for first-run onboarding."""
from . import coupons as coupon_mod
from . import customers as customer_mod
from . import products as product_mod

SAMPLE_PRODUCTS = [
    ("Basmati Rice 5 kg", "Grocery", 550, 24, "pcs", 0, "Premium long-grain basmati rice."),
    ("Sunflower Oil 1 L", "Grocery", 165, 30, "pcs", 0, "Refined sunflower cooking oil."),
    ("Masala Tea 250 g", "Beverages", 120, 18, "pack", 10, "Strong Assam tea with spices."),
    ("Filter Coffee 200 g", "Beverages", 210, 12, "pack", 0, "Freshly roasted filter coffee powder."),
    ("Potato Chips 90 g", "Snacks", 40, 40, "pack", 0, "Crispy salted potato chips."),
    ("Biscuit Family Pack", "Snacks", 65, 6, "pack", 5, "Assorted cream biscuits."),
    ("A4 Notebook 200 pages", "Stationery", 55, 25, "pcs", 0, "Single-line ruled notebook."),
    ("Gel Pen (Blue)", "Stationery", 15, 60, "pcs", 0, "Smooth-writing 0.7 mm gel pen."),
    ("Detergent Powder 1 kg", "Grocery", 145, 3, "pcs", 0, "Machine and hand wash detergent."),
    ("Mineral Water 1 L", "Beverages", 20, 48, "pcs", 0, "Packaged drinking water."),
]

SAMPLE_CUSTOMERS = [
    ("Ravi Kumar", "9876543210", "ravi@example.com", "12 MG Road, Bengaluru"),
    ("Anita Sharma", "9822012345", "anita@example.com", "44 Nehru Nagar, Pune"),
    ("Walk-in Regular", "", "", ""),
]

SAMPLE_COUPONS = [
    ("SAVE10", "percent", 10, 200, 100, "10% off on bills above ₹200"),
    ("FLAT50", "fixed", 50, 300, 0, "₹50 off on bills above ₹300"),
]


def seed(data):
    if data.get("products"):
        from .products import ValidationError
        raise ValidationError("Sample data can only be loaded into an empty catalogue.")
    for name, category, price, stock, unit, discount, description in SAMPLE_PRODUCTS:
        product_mod.upsert_product(data, {
            "name": name, "category": category, "price": price, "stock": stock,
            "unit": unit, "discount_percent": discount, "description": description,
            "low_stock_threshold": 5, "active": True,
        })
    for name, phone, email, address in SAMPLE_CUSTOMERS:
        customer_mod.upsert_customer(data, {"name": name, "phone": phone,
                                            "email": email, "address": address})
    for code, kind, value, minimum, cap, description in SAMPLE_COUPONS:
        coupon_mod.upsert_coupon(data, {"code": code, "type": kind, "value": value,
                                        "min_purchase": minimum, "max_discount": cap,
                                        "description": description, "active": True})
    return {"products": len(SAMPLE_PRODUCTS), "customers": len(SAMPLE_CUSTOMERS),
            "coupons": len(SAMPLE_COUPONS)}
