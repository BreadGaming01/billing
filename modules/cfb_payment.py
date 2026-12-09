"""CFB Payments integration.

Everything here runs on the Flask backend: the API key never reaches the
browser. Both payment options (redirect and QR) use the same initiate call and
the same verification call.

Live mode talks to the configured CFB base URL only. Sandbox mode (opt-in) is a
local simulator that follows the same contract, so the workflow is testable
without merchant credentials.
"""
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from . import cfb_sandbox
from .utils import clean_text, money, new_id, now_iso, to_bool, to_float, to_int

REUSE_WINDOW_MINUTES = 20
_locks = {}
_locks_guard = threading.Lock()


class CFBError(Exception):
    def __init__(self, message, code="cfb_error", http_status=502):
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status


def bill_lock(bill_id):
    with _locks_guard:
        if bill_id not in _locks:
            _locks[bill_id] = threading.Lock()
        return _locks[bill_id]


def config(data):
    return data.get("app_settings", {}).get("cfb", {}) or {}


def is_configured(cfg):
    return bool((cfg.get("base_url") or "").strip()) and bool((cfg.get("api_key") or "").strip())


def is_sandbox(cfg):
    return to_bool(cfg.get("sandbox_mode", False))


def connection_state(cfg):
    if is_sandbox(cfg):
        return {"state": "sandbox", "label": "Sandbox mode (no live calls)"}
    if not (cfg.get("base_url") or "").strip():
        return {"state": "unconfigured", "label": "Base URL not set"}
    if not (cfg.get("api_key") or "").strip():
        return {"state": "unconfigured", "label": "API key not set"}
    if cfg.get("last_status") == "error":
        return {"state": "error", "label": "Last request failed"}
    if cfg.get("last_status") == "ok":
        return {"state": "ok", "label": "Connected (last request succeeded)"}
    return {"state": "ready", "label": "Configured, not tested yet"}


def _build_url(cfg, endpoint):
    base = (cfg.get("base_url") or "").strip().rstrip("/")
    path = (endpoint or "").strip()
    if not path.startswith("/"):
        path = "/" + path
    return base + path


def _http_get(cfg, endpoint, params):
    """GET a CFB endpoint with the token in both the query string and header."""
    url = _build_url(cfg, endpoint)
    token = (cfg.get("api_key") or "").strip()
    query = dict(params)
    query["token"] = token
    full_url = f"{url}?{urllib.parse.urlencode(query)}"
    request = urllib.request.Request(full_url, method="GET", headers={
        "X-API-Key": token,
        "Accept": "application/json",
        "User-Agent": "KWIC-BILL/1.0",
    })
    timeout = max(5, to_int(cfg.get("timeout", 20), 20))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            status_code = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if exc.fp else ""
        raise CFBError(
            f"CFB responded with HTTP {exc.code}. {body[:200]}".strip(),
            code="http_error", http_status=502,
        )
    except urllib.error.URLError as exc:
        raise CFBError(f"Cannot reach CFB at {url}: {exc.reason}", code="network_error")
    except TimeoutError:
        raise CFBError("CFB request timed out.", code="timeout")

    try:
        payload = json.loads(body) if body.strip() else {}
    except json.JSONDecodeError:
        raise CFBError("CFB returned a non-JSON response.", code="bad_response")
    if status_code == 401:
        raise CFBError("CFB rejected the API key (401 Unauthorized).", code="unauthorized", http_status=401)
    if status_code >= 400:
        raise CFBError(f"CFB responded with HTTP {status_code}.", code="http_error")
    if not isinstance(payload, dict):
        raise CFBError("CFB returned an unexpected response shape.", code="bad_response")
    return payload


def _mark(cfg, status, message=""):
    cfg["last_status"] = status
    cfg["last_checked"] = now_iso()
    if message:
        cfg["last_message"] = clean_text(message, 300)


def _txn_for(data, bill_id):
    return next((t for t in data.get("cfb_transactions", [])
                 if t.get("bill_id") == bill_id and t.get("status") in ("pending", "initiated")), None)


def _reusable(txn):
    if not txn or not txn.get("payment_url"):
        return False
    try:
        created = datetime.fromisoformat(txn.get("created_at"))
    except (TypeError, ValueError):
        return False
    return datetime.now() - created < timedelta(minutes=REUSE_WINDOW_MINUTES)


def brad_amount(cfg, amount_inr):
    rate = money(cfg.get("inr_to_brad", 1))
    if rate <= 0:
        raise CFBError("INR to BRAD conversion rate must be greater than zero.", code="bad_rate", http_status=400)
    amount = money(money(amount_inr) * rate)
    if amount <= 0:
        raise CFBError("Payable amount must be greater than zero.", code="bad_amount", http_status=400)
    return amount


def initiate_payment(data, bill, final_url, public_base="", force_new=False):
    """Create (or reuse) a CFB payment session for a bill. Returns a txn record."""
    cfg = config(data)
    if not to_bool(cfg.get("enabled", True)):
        raise CFBError("CFB payments are disabled in Settings.", code="disabled", http_status=400)
    if is_sandbox(cfg):
        if not (cfg.get("api_key") or "").strip():
            raise CFBError("CFB API key is not set in Settings.", code="unconfigured", http_status=400)
    elif not is_configured(cfg):
        raise CFBError(
            "CFB is not configured. Add the CFB Base URL and API Key in Settings.",
            code="unconfigured", http_status=400,
        )
    if bill.get("payment_status") == "paid":
        raise CFBError("This bill is already paid.", code="already_paid", http_status=400)
    if bill.get("status") == "cancelled":
        raise CFBError("Cancelled bills cannot be paid.", code="cancelled", http_status=400)

    amount_inr = money(bill.get("total"))
    amount_brad = brad_amount(cfg, amount_inr)

    with bill_lock(bill["id"]):
        existing = _txn_for(data, bill["id"])
        if existing and not force_new and _reusable(existing) and money(existing.get("amount_brad")) == amount_brad:
            return existing

        session = existing.get("session_key") if existing else None
        if not session:
            from .utils import session_key as make_session_key
            session = make_session_key()

        txn = existing or {
            "id": new_id("cfb-"),
            "bill_id": bill["id"],
            "invoice_no": bill["invoice_no"],
            "session_key": session,
            "created_at": now_iso(),
            "attempts": 0,
        }
        txn.update({
            "amount_inr": float(amount_inr),
            "amount_brad": float(amount_brad),
            "rate": float(money(cfg.get("inr_to_brad", 1))),
            "mode": "sandbox" if is_sandbox(cfg) else "live",
            "final_url": final_url,
            "status": "initiating",
            "updated_at": now_iso(),
            "error": "",
        })
        txn["attempts"] = to_int(txn.get("attempts", 0)) + 1
        if not existing:
            data.setdefault("cfb_transactions", []).insert(0, txn)

        try:
            if is_sandbox(cfg):
                response = cfb_sandbox.initiate(data, cfg, amount_brad, session, final_url, public_base)
            else:
                response = _http_get(cfg, cfg.get("initiate_endpoint", "/api/pay/initiate"), {
                    "requiredamount": f"{amount_brad:.2f}",
                    "session_key": session,
                    "final_url": final_url,
                })
        except (CFBError, cfb_sandbox.SandboxError) as exc:
            txn["status"] = "failed"
            txn["error"] = clean_text(getattr(exc, "message", str(exc)), 300)
            txn["updated_at"] = now_iso()
            _mark(cfg, "error", txn["error"])
            raise CFBError(txn["error"], code="initiate_failed", http_status=502)

        payment_url = response.get("payment_url")
        if not payment_url or not isinstance(payment_url, str):
            txn["status"] = "failed"
            txn["error"] = "CFB response did not include a payment_url."
            txn["updated_at"] = now_iso()
            _mark(cfg, "error", txn["error"])
            raise CFBError(txn["error"], code="bad_response", http_status=502)

        txn.update({
            "payment_url": payment_url,
            "txn": response.get("txn", ""),
            "ref": response.get("ref", ""),
            "provider_status": response.get("status", "pending"),
            "status": "pending",
            "updated_at": now_iso(),
            "error": "",
        })
        _mark(cfg, "ok")
        bill["cfb"] = {
            "session_key": session,
            "txn": txn.get("txn", ""),
            "payment_url": payment_url,
            "amount_brad": float(amount_brad),
            "amount_inr": float(amount_inr),
            "initiated_at": txn["created_at"],
            "status": "pending",
        }
        bill["payment_method"] = "cfb"
        bill["payment_status"] = "pending"
        bill["status"] = "open"
        return txn


def verify_payment(data, session_key, bill=None):
    """Ask CFB for the authoritative status of a session and validate it."""
    cfg = config(data)
    txn = next((t for t in data.get("cfb_transactions", [])
                if t.get("session_key") == session_key), None)
    if not txn:
        raise CFBError("Unknown payment session.", code="unknown_session", http_status=404)

    try:
        if is_sandbox(cfg):
            response = cfb_sandbox.verify(data, cfg, session_key)
        else:
            if not is_configured(cfg):
                raise CFBError("CFB is not configured.", code="unconfigured", http_status=400)
            response = _http_get(cfg, cfg.get("verify_endpoint", "/api/pay/verify"), {
                "session_key": session_key,
            })
    except (CFBError, cfb_sandbox.SandboxError) as exc:
        message = getattr(exc, "message", str(exc))
        _mark(cfg, "error", message)
        txn["last_verify_error"] = clean_text(message, 300)
        raise CFBError(message, code="verify_failed", http_status=getattr(exc, "status_code", 502))

    _mark(cfg, "ok")
    status = str(response.get("status", "")).lower()
    returned_session = str(response.get("session_key", ""))
    returned_amount = money(response.get("amount", 0))
    expected_amount = money(txn.get("amount_brad"))
    returned_ref = response.get("ref")

    checks = []
    if returned_session and returned_session != session_key:
        checks.append("Session key mismatch.")
    if status == "paid" and returned_amount != expected_amount:
        checks.append(f"Amount mismatch (expected {expected_amount} BRAD, got {returned_amount} BRAD).")
    if (status == "paid" and returned_ref not in (None, "", 0, "0")
            and txn.get("ref") not in (None, "", 0, "0")
            and str(returned_ref) != str(txn.get("ref"))):
        checks.append("Transaction reference does not belong to this order.")

    txn["last_verified_at"] = now_iso()
    txn["last_verify_status"] = status
    txn["last_verify_amount"] = float(returned_amount)
    txn["last_verify_response"] = json.dumps(response)[:2000]
    txn["updated_at"] = now_iso()

    if checks:
        txn["error"] = " ".join(checks)
        return {
            "ok": False, "status": status or "invalid", "message": " ".join(checks),
            "amount": float(returned_amount), "session_key": session_key,
            "txn": response.get("txn", ""), "paid_at": response.get("paid_at", ""),
            "response": response,
        }

    return {
        "ok": status == "paid",
        "status": status or "unknown",
        "message": {
            "paid": "Payment verified successfully.",
            "pending": "Payment is still pending at CFB.",
            "failed": "CFB reports the payment failed.",
            "cancelled": "CFB reports the payment was cancelled.",
        }.get(status, f"CFB returned an unexpected status: '{status or 'empty'}'."),
        "amount": float(returned_amount),
        "session_key": session_key,
        "txn": response.get("txn", ""),
        "paid_at": response.get("paid_at", ""),
        "response": response,
    }


def fulfil(data, bill, txn, verified):
    """Apply a verified payment exactly once: bill, inventory, payment record."""
    from . import billing as billing_mod

    if not verified.get("ok"):
        raise CFBError(verified.get("message", "Payment is not verified."), code="not_verified", http_status=400)
    if bill.get("payment_status") == "paid":
        if txn.get("status") != "paid":
            txn["status"] = "superseded"
            txn["error"] = "Bill was already paid by another method."
            txn["updated_at"] = now_iso()
        return False

    txn.update({
        "status": "paid",
        "paid_at": verified.get("paid_at") or now_iso(),
        "verified_at": now_iso(),
        "txn": verified.get("txn") or txn.get("txn", ""),
        "error": "",
        "updated_at": now_iso(),
    })
    bill["payment_method"] = "cfb"
    bill["payment_status"] = "paid"
    bill["status"] = "paid"
    bill["amount_paid"] = float(money(bill.get("total")))
    bill["balance"] = 0.0
    bill["change_due"] = 0.0
    bill.setdefault("cfb", {}).update({
        "session_key": txn["session_key"],
        "txn": txn.get("txn", ""),
        "payment_url": txn.get("payment_url", ""),
        "amount_brad": txn.get("amount_brad"),
        "amount_inr": txn.get("amount_inr"),
        "status": "paid",
        "paid_at": txn["paid_at"],
        "fulfilled": True,
    })
    billing_mod.record_payment(
        data, bill, bill["total"], "cfb", "paid",
        reference=txn["session_key"], note=f"CFB verified payment ({txn.get('txn', '')})",
    )
    from . import inventory as inventory_mod
    inventory_mod.deduct_for_bill(data, bill)
    billing_mod.settle_bill_meta(data, bill)
    billing_mod.log_event(
        data, "cfb_paid", f"CFB payment verified for {bill['invoice_no']} "
        f"({txn.get('amount_brad')} BRAD / ₹{txn.get('amount_inr')}).",
        bill_id=bill["id"], reference=txn["session_key"],
    )
    return True


def check_status(data, session_key):
    """Verify + fulfil in one call. Returns the verification result plus bill."""
    from . import billing as billing_mod
    result = verify_payment(data, session_key)
    bill = None
    if result["ok"]:
        txn = next((t for t in data.get("cfb_transactions", [])
                    if t.get("session_key") == session_key), None)
        bill = billing_mod.find_bill(data, txn.get("bill_id")) if txn else None
        if bill:
            fulfil(data, bill, txn, result)
    return result


def pending_sessions(data, min_age_seconds=10):
    """Return sessions worth re-checking with CFB, oldest first."""
    now = datetime.now()
    rows = []
    for txn in data.get("cfb_transactions", []):
        if txn.get("status") not in ("pending", "initiated") or not txn.get("session_key"):
            continue
        try:
            age = (now - datetime.fromisoformat(txn.get("created_at"))).total_seconds()
        except (TypeError, ValueError):
            age = 0
        if age >= min_age_seconds:
            rows.append((txn.get("created_at", ""), txn["session_key"]))
    rows.sort(key=lambda row: row[0])
    return [session for _, session in rows]


def reconcile_pending(limit=5, min_age_seconds=10):
    """Verify pending CFB sessions server-side so a closed browser cannot leave a paid bill open.

    This is deliberately independent of the customer's redirect: CFB is the
    authority, and only a verify response with ``status == "paid"`` fulfils.
    """
    from .json_database import db

    data = db.read()
    results = []
    for session_key in pending_sessions(data, min_age_seconds)[:limit]:
        try:
            verified = verify_payment(data, session_key)
        except CFBError as exc:
            results.append({"session_key": session_key, "paid": False, "error": exc.message})
            continue
        if not verified.get("ok"):
            results.append({"session_key": session_key, "paid": False,
                            "status": verified.get("status"), "message": verified.get("message")})
            continue
        with db.transaction() as live:
            txn = next((t for t in live.get("cfb_transactions", [])
                        if t.get("session_key") == session_key), None)
            if not txn or txn.get("status") == "paid":
                continue
            from . import billing as billing_mod
            bill = billing_mod.find_bill(live, txn.get("bill_id"))
            if bill:
                fulfil(live, bill, txn, verified)
        results.append({"session_key": session_key, "paid": True,
                        "amount": verified.get("amount")})
    return results


def card_validate(data, card_number):
    cfg = config(data)
    digits = "".join(ch for ch in str(card_number) if ch.isdigit())
    if not digits:
        raise CFBError("Card number is required.", code="bad_request", http_status=400)
    if is_sandbox(cfg):
        return cfb_sandbox.validate_card(cfg, digits)
    if not is_configured(cfg):
        raise CFBError("CFB is not configured.", code="unconfigured", http_status=400)
    endpoint = (cfg.get("card_validate_endpoint") or "/api/cards/validate") + f"/{digits}"
    return _http_get(cfg, endpoint, {})


def card_lookup(data, card_number):
    cfg = config(data)
    digits = "".join(ch for ch in str(card_number) if ch.isdigit())
    if not digits:
        raise CFBError("Card number is required.", code="bad_request", http_status=400)
    if is_sandbox(cfg):
        return cfb_sandbox.validate_card(cfg, digits)
    if not is_configured(cfg):
        raise CFBError("CFB is not configured.", code="unconfigured", http_status=400)
    endpoint = (cfg.get("card_lookup_endpoint") or "/api/cards/lookup") + f"/{digits}"
    return _http_get(cfg, endpoint, {})


def serialize_txn(txn):
    return {
        "id": txn.get("id"),
        "bill_id": txn.get("bill_id"),
        "invoice_no": txn.get("invoice_no"),
        "session_key": txn.get("session_key"),
        "txn": txn.get("txn", ""),
        "ref": txn.get("ref", ""),
        "status": txn.get("status"),
        "amount_inr": txn.get("amount_inr"),
        "amount_brad": txn.get("amount_brad"),
        "rate": txn.get("rate"),
        "mode": txn.get("mode"),
        "attempts": txn.get("attempts", 0),
        "payment_url": txn.get("payment_url", ""),
        "error": txn.get("error", ""),
        "created_at": txn.get("created_at", ""),
        "paid_at": txn.get("paid_at", ""),
        "last_verify_status": txn.get("last_verify_status", ""),
    }
