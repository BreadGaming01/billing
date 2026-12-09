"""Customer records with purchase history lookups."""
from .products import ValidationError
from .utils import clean_text, money, new_id, normalize_phone, now_iso, to_float


def find_customer(data, customer_id):
    for customer in data.get("customers", []):
        if customer.get("id") == customer_id:
            return customer
    return None


def upsert_customer(data, payload, customer_id=None):
    name = clean_text(payload.get("name"), 120)
    if not name:
        raise ValidationError("Customer name is required.")
    phone = normalize_phone(payload.get("phone"))
    email = clean_text(payload.get("email"), 120)

    customer = find_customer(data, customer_id) if customer_id else None
    is_new = customer is None
    if is_new:
        customer = {"id": new_id("cus-"), "created_at": now_iso(), "total_spent": 0.0, "bill_count": 0}
        data.setdefault("customers", []).append(customer)

    duplicate = next(
        (c for c in data.get("customers", [])
         if c["id"] != customer["id"] and phone and c.get("phone") == phone),
        None,
    )
    if duplicate:
        raise ValidationError(f"Phone number already used by '{duplicate.get('name')}'.")

    customer.update({
        "name": name,
        "phone": phone,
        "email": email,
        "address": clean_text(payload.get("address"), 400),
        "notes": clean_text(payload.get("notes"), 400),
        "updated_at": now_iso(),
    })
    return customer


def delete_customer(data, customer_id):
    if not find_customer(data, customer_id):
        raise ValidationError("Customer not found.")
    data["customers"] = [c for c in data["customers"] if c.get("id") != customer_id]
    return True


def bills_for(data, customer_id):
    rows = [b for b in data.get("bills", []) if b.get("customer_id") == customer_id]
    rows.sort(key=lambda b: b.get("created_at", ""), reverse=True)
    return rows


def stats(data, customer_id):
    rows = bills_for(data, customer_id)
    paid = [b for b in rows if b.get("payment_status") == "paid"]
    return {
        "bills": len(rows),
        "paid_bills": len(paid),
        "total_spent": float(sum((money(b.get("amount_paid")) for b in rows), money(0))),
        "outstanding": float(sum((money(b.get("balance")) for b in rows), money(0))),
        "last_purchase": rows[0].get("created_at", "") if rows else "",
    }


def serialize(customer, data=None):
    row = {
        "id": customer.get("id"),
        "name": customer.get("name", ""),
        "phone": customer.get("phone", ""),
        "email": customer.get("email", ""),
        "address": customer.get("address", ""),
        "notes": customer.get("notes", ""),
        "created_at": customer.get("created_at", ""),
    }
    if data is not None:
        row.update(stats(data, customer["id"]))
    return row


def list_customers(data, search=""):
    term = (search or "").strip().lower()
    rows = []
    for customer in data.get("customers", []):
        if term:
            haystack = " ".join([customer.get("name", ""), customer.get("phone", ""),
                                 customer.get("email", ""), customer.get("address", "")]).lower()
            if term not in haystack:
                continue
        rows.append(serialize(customer, data))
    rows.sort(key=lambda c: c.get("name", "").lower())
    return rows


def refresh_totals(data):
    """Recompute stored lifetime totals for every customer."""
    for customer in data.get("customers", []):
        result = stats(data, customer["id"])
        customer["total_spent"] = result["total_spent"]
        customer["bill_count"] = result["bills"]
