"""Shared helpers: money handling, ids, dates and input coercion."""
import re
import secrets
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

MONEY_STEP = Decimal("0.01")


def money(value, default="0.00"):
    """Convert any numeric-ish input to a 2dp Decimal, never raising."""
    try:
        if value is None or value == "":
            value = default
        return Decimal(str(value)).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal(str(default)).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)


def money_str(value):
    return str(money(value))


def to_float(value):
    return float(money(value))


def to_int(value, default=0, minimum=None, maximum=None):
    try:
        result = int(Decimal(str(value)))
    except Exception:
        return default
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def to_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "y"}
    return False


def now_iso():
    return datetime.now().replace(microsecond=0).isoformat()


def today_str():
    return datetime.now().strftime("%Y-%m-%d")


def new_id(prefix=""):
    raw = uuid.uuid4().hex[:12]
    return f"{prefix}{raw}" if prefix else raw


def session_key():
    """Opaque, unique session key used for CFB payment initiation."""
    return f"KB{datetime.now().strftime('%y%m%d')}-{secrets.token_hex(8).upper()}"


def normalize_phone(value):
    return re.sub(r"[^0-9+]", "", str(value or ""))[:20]


def clean_text(value, limit=500):
    text = str(value or "").strip()
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return text[:limit]


def parse_date(value):
    """Accept YYYY-MM-DD (or ISO datetime) and return a date, else None."""
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def format_datetime(value, date_format="dd-mm-yyyy", time_format="12h"):
    """Format an ISO timestamp according to shop settings."""
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    if date_format == "yyyy-mm-dd":
        date_part = dt.strftime("%Y-%m-%d")
    elif date_format == "mm/dd/yyyy":
        date_part = dt.strftime("%m/%d/%Y")
    elif date_format == "dd/mm/yyyy":
        date_part = dt.strftime("%d/%m/%Y")
    else:
        date_part = dt.strftime("%d-%m-%Y")
    if time_format == "24h":
        return f"{date_part} {dt.strftime('%H:%M')}"
    return f"{date_part} {dt.strftime('%I:%M %p')}"


def utc_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def format_money(amount):
    """Group thousands Indian-style: 1,23,456.78"""
    value = money(amount)
    sign = "-" if value < 0 else ""
    whole, _, frac = f"{abs(value):.2f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    return f"{sign}{whole}.{frac}"
