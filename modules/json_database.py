"""Local JSON "database" for KWIC BILL.

Single file storage with:
  * default schema creation on first launch
  * deep-merge so new keys appear without dropping existing data
  * schema validation before every write
  * atomic writes (temp file + os.replace) so a crash never truncates data.json
  * a re-entrant thread lock plus an OS file lock for cross-process safety
  * rolling automatic snapshots in the backups/ folder
"""
import copy
import fcntl
import json
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime

from .utils import now_iso, today_str

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_PATH = os.environ.get("KWIC_DATA_PATH") or os.path.join(BASE_DIR, "data.json")
BACKUP_DIR = os.environ.get("KWIC_BACKUP_DIR") or os.path.join(BASE_DIR, "backups")
LOCK_PATH = os.environ.get("KWIC_LOCK_PATH") or os.path.join(BASE_DIR, ".data.lock")

SCHEMA_VERSION = 1


def default_data():
    return {
        "meta": {
            "app": "KWIC BILL",
            "schema_version": SCHEMA_VERSION,
            "created_at": now_iso(),
            "updated_at": now_iso(),
        },
        "app_settings": {
            "currency": "₹",
            "currency_code": "INR",
            "date_format": "dd-mm-yyyy",
            "time_format": "12h",
            "default_paper_size": "a4",
            "invoice_prefix": "KB",
            "invoice_start": 1,
            "allow_price_edit": True,
            "low_stock_threshold": 5,
            "inr_to_brad": 1.0,
            "tax": {
                "enabled": True,
                "name": "GST",
                "rate": 5.0,
                "inclusive": False,
                "show_breakup": True,
            },
            "printing": {
                "paper_size": "a4",
                "font_size": 11,
                "bold_text": True,
                "alignment": "left",
                "compact": True,
                "margin_mm": 6,
                "show_logo": True,
                "show_tax_breakup": True,
                "show_qr": False,
            },
            "cfb": {
                "enabled": True,
                "sandbox_mode": False,
                "base_url": "",
                "api_key": "",
                "initiate_endpoint": "/api/pay/initiate",
                "verify_endpoint": "/api/pay/verify",
                "card_validate_endpoint": "/api/cards/validate",
                "card_lookup_endpoint": "/api/cards/lookup",
                "final_url": "",
                "timeout": 20,
                "last_status": "unconfigured",
                "last_checked": "",
            },
        },
        "shop_details": {
            "name": "KWIC BILL Store",
            "tagline": "Quick Bill",
            "logo": "",
            "address": "",
            "phone": "",
            "email": "",
            "gstin": "",
            "website": "",
            "invoice_heading": "TAX INVOICE",
            "invoice_footer": "Goods once sold will not be taken back.",
            "thank_you": "Thank you for shopping with us!",
            "terms": "1. Please retain this invoice for any exchange.\n2. Exchange within 7 days with the bill.",
            "custom_fields": [],
        },
        "categories": [
            {"id": "cat-general", "name": "General", "created_at": now_iso()},
            {"id": "cat-grocery", "name": "Grocery", "created_at": now_iso()},
            {"id": "cat-beverages", "name": "Beverages", "created_at": now_iso()},
            {"id": "cat-snacks", "name": "Snacks", "created_at": now_iso()},
            {"id": "cat-stationery", "name": "Stationery", "created_at": now_iso()},
        ],
        "products": [],
        "inventory": {"movements": []},
        "customers": [],
        "bills": [],
        "bill_items": [],
        "payments": [],
        "cfb_transactions": [],
        "coupons": [],
        "invoice_counter": {"prefix": "KB", "year": 0, "last_number": 0},
        "payment_logs": [],
        "backup_information": {"backups": [], "last_auto_backup": ""},
    }


LIST_KEYS = ("categories", "products", "customers", "bills", "bill_items",
             "payments", "cfb_transactions", "coupons", "payment_logs")
DICT_KEYS = ("meta", "app_settings", "shop_details", "inventory",
             "invoice_counter", "backup_information")


def _merge_defaults(default, actual):
    """Keep every existing value, add anything missing from the defaults."""
    if isinstance(default, dict) and isinstance(actual, dict):
        merged = copy.deepcopy(default)
        for key, value in actual.items():
            merged[key] = _merge_defaults(default[key], value) if key in default else value
        return merged
    if actual is None:
        return copy.deepcopy(default)
    return actual


def validate_structure(data):
    """Return (ok, list_of_problems) for an in-memory data dict."""
    problems = []
    if not isinstance(data, dict):
        return False, ["Root of the file must be a JSON object."]
    for key in DICT_KEYS:
        if key in data and not isinstance(data[key], dict):
            problems.append(f"'{key}' must be an object.")
    for key in LIST_KEYS:
        if key in data and not isinstance(data[key], list):
            problems.append(f"'{key}' must be a list.")
    if "inventory" in data and isinstance(data["inventory"], dict):
        if not isinstance(data["inventory"].get("movements", []), list):
            problems.append("'inventory.movements' must be a list.")
    for product in data.get("products", []) if isinstance(data.get("products"), list) else []:
        if not isinstance(product, dict) or "id" not in product:
            problems.append("Every product needs an 'id'.")
            break
    return (len(problems) == 0), problems


class JsonDatabase:
    def __init__(self, path=DATA_PATH, backup_dir=BACKUP_DIR):
        self.path = path
        self.backup_dir = backup_dir
        self._lock = threading.RLock()
        os.makedirs(self.backup_dir, exist_ok=True)
        self.ensure_ready()

    # ------------------------------------------------------------------ core
    def ensure_ready(self):
        with self._lock:
            if not os.path.exists(self.path):
                self._write_raw(default_data())
                return
            try:
                with open(self.path, "r", encoding="utf-8") as handle:
                    current = json.load(handle)
            except (json.JSONDecodeError, OSError):
                # Never destroy unreadable data: keep a copy, then rebuild.
                broken = f"{self.path}.corrupt-{datetime.now():%Y%m%d-%H%M%S}"
                try:
                    shutil.copy2(self.path, broken)
                except OSError:
                    pass
                self._write_raw(default_data())
                return
            if not isinstance(current, dict):
                self._write_raw(default_data())
                return
            merged = _merge_defaults(default_data(), current)
            if merged != current:
                self._write_raw(merged)

    def _read_raw(self):
        with open(self.path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def _write_raw(self, data):
        data.setdefault("meta", {})["updated_at"] = now_iso()
        ok, problems = validate_structure(data)
        if not ok:
            raise ValueError("Refusing to save invalid data: " + "; ".join(problems))
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        folder = os.path.dirname(self.path) or "."
        fd, tmp_path = tempfile.mkstemp(prefix=".data-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    @contextmanager
    def _file_lock(self):
        handle = open(LOCK_PATH, "a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()

    # --------------------------------------------------------------- reading
    def read(self):
        with self._lock:
            return copy.deepcopy(self._read_raw())

    def get(self, key, default=None):
        return self.read().get(key, default)

    # --------------------------------------------------------------- writing
    def write(self, data):
        with self._lock, self._file_lock():
            self._auto_snapshot()
            self._write_raw(data)
            return True

    @contextmanager
    def transaction(self):
        """Yield the data dict; it is validated and saved on clean exit only."""
        with self._lock, self._file_lock():
            data = self._read_raw()
            yield data
            self._auto_snapshot()
            self._write_raw(data)

    def update_section(self, key, mutator):
        with self.transaction() as data:
            data[key] = mutator(data.get(key))

    # --------------------------------------------------------------- backups
    def _auto_snapshot(self):
        """One automatic snapshot per day, keeping the newest 30."""
        try:
            stamp = today_str()
            existing = [f for f in os.listdir(self.backup_dir) if f.startswith(f"auto-{stamp.replace('-', '')}")]
            if existing or not os.path.exists(self.path):
                return
            name = f"auto-{datetime.now():%Y%m%d-%H%M%S}.json"
            shutil.copy2(self.path, os.path.join(self.backup_dir, name))
            self._prune_auto_snapshots()
        except Exception:
            # Snapshots must never block a legitimate save.
            pass

    def _prune_auto_snapshots(self, keep=30):
        files = sorted(f for f in os.listdir(self.backup_dir) if f.startswith("auto-"))
        for name in files[:-keep]:
            try:
                os.remove(os.path.join(self.backup_dir, name))
            except OSError:
                pass

    def list_backups(self):
        entries = []
        for name in sorted(os.listdir(self.backup_dir), reverse=True):
            path = os.path.join(self.backup_dir, name)
            if not os.path.isfile(path):
                continue
            entries.append({
                "name": name,
                "size": os.path.getsize(path),
                "modified": datetime.fromtimestamp(os.path.getmtime(path)).replace(microsecond=0).isoformat(),
                "automatic": name.startswith("auto-"),
            })
        return entries


db = JsonDatabase()


def init_db():
    """Idempotent: called at import time and on first launch."""
    db.ensure_ready()
    return db
