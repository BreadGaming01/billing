"""Backup export/import with validation and preview."""
import hashlib
import json
import os
from datetime import datetime

from .json_database import default_data, validate_structure, _merge_defaults, BACKUP_DIR
from .utils import now_iso

SECTIONS = ("app_settings", "shop_details", "products", "categories", "customers",
            "bills", "bill_items", "payments", "cfb_transactions", "coupons",
            "invoice_counter", "inventory", "payment_logs")


def _checksum(payload):
    body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def export_payload(data):
    body = {key: data.get(key) for key in SECTIONS}
    return {
        "app": "KWIC BILL",
        "format": "kwic-bill-backup",
        "version": 1,
        "exported_at": now_iso(),
        "checksum": _checksum(body),
        "summary": summarize(body),
        "data": body,
    }


def summarize(data):
    return {
        "products": len(data.get("products") or []),
        "categories": len(data.get("categories") or []),
        "customers": len(data.get("customers") or []),
        "bills": len(data.get("bills") or []),
        "payments": len(data.get("payments") or []),
        "coupons": len(data.get("coupons") or []),
        "cfb_transactions": len(data.get("cfb_transactions") or []),
        "inventory_movements": len((data.get("inventory") or {}).get("movements") or []),
    }


def validate_import(payload):
    """Return (ok, errors, preview). Never raises."""
    errors = []
    if not isinstance(payload, dict):
        return False, ["The file does not contain a JSON object."], {}

    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(body, dict):
        return False, ["Backup 'data' section is missing or malformed."], {}

    recognised = [key for key in SECTIONS if key in body]
    if not recognised:
        return False, ["No KWIC BILL sections were found in this file."], {}

    ok, problems = validate_structure(body)
    if not ok:
        errors.extend(problems)

    if payload.get("checksum") and payload.get("data"):
        if _checksum(body) != payload["checksum"]:
            errors.append("Checksum mismatch: the file was modified after export.")

    if not any(key in body for key in ("products", "bills", "customers", "app_settings")):
        errors.append("This does not look like a KWIC BILL backup.")

    preview = {
        "exported_at": payload.get("exported_at", "unknown"),
        "app": payload.get("app", "unknown"),
        "checksum_ok": bool(payload.get("checksum")) and _checksum(body) == payload.get("checksum"),
        "summary": summarize(body),
        "sections": sorted(recognised),
        "shop_name": (body.get("shop_details") or {}).get("name", ""),
    }
    return (len(errors) == 0), errors, preview


def prepare_restore(payload):
    """Merge a validated backup over the defaults so nothing is left undefined."""
    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    restored = _merge_defaults(default_data(), body)
    restored.setdefault("meta", {})["restored_at"] = now_iso()
    return restored


def create_backup_file(data, folder=BACKUP_DIR):
    os.makedirs(folder, exist_ok=True)
    name = f"kwic-bill-{datetime.now():%Y%m%d-%H%M%S}.json"
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(export_payload(data), handle, ensure_ascii=False, indent=2)
    return name


def read_backup_file(name, folder=BACKUP_DIR):
    safe = os.path.basename(name or "")
    if not safe:
        raise FileNotFoundError("Backup name is required.")
    path = os.path.join(folder, safe)
    if not os.path.isfile(path):
        raise FileNotFoundError("Backup file not found.")
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)
