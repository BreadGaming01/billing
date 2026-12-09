"""Local CFB API simulator.

Only used when Settings -> CFB -> "Sandbox mode" is enabled. It mimics the
documented CFB contract (initiate / verify / card validation) so the whole
payment workflow can be exercised without real merchant credentials. Live mode
never touches this module.
"""
import secrets

from .utils import money, now_iso, to_bool


class SandboxError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _find_txn(data, key):
    for txn in data.get("cfb_transactions", []):
        if txn.get("session_key") == key or txn.get("txn") == key or txn.get("sandbox_ref") == key:
            return txn
    return None


def initiate(data, cfg, required_amount, session_key, final_url, public_base=""):
    if not to_bool(cfg.get("enabled", True)):
        raise SandboxError("CFB payments are disabled in settings.", 403)
    if not (cfg.get("api_key") or "").strip():
        raise SandboxError("Missing API key.", 401)
    amount = money(required_amount)
    if amount <= 0:
        raise SandboxError("requiredamount must be greater than zero.", 400)
    txn_code = secrets.token_hex(10)
    ref = len(data.get("cfb_transactions", [])) + 1
    txn = _find_txn(data, session_key)
    if not txn:
        raise SandboxError("Session not registered.", 404)
    txn["txn"] = txn_code
    txn["sandbox_ref"] = str(ref)
    txn["ref"] = ref
    txn["sandbox_confirmed"] = False
    txn["sandbox_final_url"] = final_url
    txn["updated_at"] = now_iso()
    return {
        "payment_url": public_base.rstrip("/") + f"/sandbox/cfb/pay?q={txn_code}",
        "txn": txn_code,
        "amount": float(amount),
        "session_key": session_key,
        "ref": ref,
        "status": "pending",
    }


def verify(data, cfg, session_key):
    txn = _find_txn(data, session_key)
    if not txn:
        raise SandboxError("Unknown session key.", 404)
    confirmed = to_bool(txn.get("sandbox_confirmed"))
    return {
        "status": "paid" if confirmed else "pending",
        "amount": float(money(txn.get("amount_brad"))),
        "session_key": txn.get("session_key"),
        "paid_at": txn.get("sandbox_paid_at", "") if confirmed else "",
        "ref": txn.get("ref"),
        "txn": txn.get("txn", ""),
    }


def confirm(data, txn_code):
    txn = _find_txn(data, txn_code)
    if not txn:
        raise SandboxError("Payment session not found.", 404)
    txn["sandbox_confirmed"] = True
    txn["sandbox_paid_at"] = now_iso()
    txn["updated_at"] = now_iso()
    return txn


def validate_card(cfg, card_number):
    digits = "".join(ch for ch in str(card_number) if ch.isdigit())
    if len(digits) < 12:
        return {"valid": False, "type": "unknown", "status": "invalid", "is_active": False}
    active = not digits.endswith("0")
    return {
        "valid": True,
        "type": "prepaid" if digits.startswith("4") else "standard",
        "status": "active" if active else "blocked",
        "is_active": active,
    }
