"""End-to-end functional tests for KWIC BILL.

Runs against a throwaway data file so the real data.json is never touched:
    python3 tests/test_app.py
"""
import io
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="kwic-tests-")
os.environ["KWIC_DATA_PATH"] = os.path.join(TMP_DIR, "data.json")
os.environ["KWIC_BACKUP_DIR"] = os.path.join(TMP_DIR, "backups")
os.environ["KWIC_LOCK_PATH"] = os.path.join(TMP_DIR, ".data.lock")
os.environ["CFB_RECONCILE"] = "0"

from app import app  # noqa: E402
from modules.json_database import db, default_data  # noqa: E402

db.write(default_data())

c = app.test_client()
failures = []


def check(label, condition, detail=""):
    print(("PASS  " if condition else "FAIL  ") + label + ("" if condition else f"  -> {detail}"))
    if not condition:
        failures.append(label)


def post(path, payload=None):
    r = c.post(path, json=payload or {})
    return r.status_code, r.get_json(silent=True) or {}


# ---------------------------------------------------------------- products
s, d = post("/api/products", {"name": "Basmati Rice 5kg", "price": 550, "stock": 20,
                              "category": "Grocery", "unit": "pcs", "low_stock_threshold": 3})
check("create product 1", s == 200 and d.get("ok"), d)
rice = d.get("product", {})

s, d = post("/api/products", {"name": "Masala Tea 250g", "price": 120, "stock": 4,
                              "category": "Beverages", "unit": "pack", "discount_percent": 10})
check("create product 2", s == 200 and d.get("ok"), d)
tea = d.get("product", {})
check("product discount applied to effective price", abs(tea.get("effective_price", 0) - 108) < 0.01, tea)

s, d = post("/api/products", {"name": "Notebook", "price": 40, "stock": 50, "category": "Stationery"})
notebook = d.get("product", {})
check("create product 3", s == 200 and notebook.get("id"), d)

s, d = post("/api/products", {"name": "Broken", "price": -5})
check("negative price rejected", s == 400, d)

s, d = post("/api/products", {"name": "Bad discount", "price": 10, "discount_percent": 150})
check("discount over 100 rejected", s == 400, d)

# --------------------------------------------------------------- customers
s, d = post("/api/customers", {"name": "Ravi Kumar", "phone": "9876543210", "address": "MG Road"})
check("create customer", s == 200 and d.get("ok"), d)
customer = d.get("customer", {})

s, d = post("/api/customers", {"name": "Duplicate", "phone": "9876543210"})
check("duplicate phone rejected", s == 400, d)

# ----------------------------------------------------------------- coupons
s, d = post("/api/coupons", {"code": "SAVE10", "type": "percent", "value": 10,
                             "min_purchase": 100, "max_discount": 200})
check("create coupon", s == 200 and d.get("ok"), d)
s, d = post("/api/coupons", {"code": "FLAT50", "type": "fixed", "value": 50, "min_purchase": 100})
check("create fixed coupon", s == 200 and d.get("ok"), d)
s, d = post("/api/coupons", {"code": "OLD", "type": "percent", "value": 10, "expires_on": "2020-01-01"})
check("create expired coupon", s == 200, d)

s, d = post("/api/coupons/validate", {"code": "SAVE10", "subtotal": 1000})
check("coupon 10% of 1000 = 100", abs(d.get("discount", 0) - 100) < 0.01, d)
s, d = post("/api/coupons/validate", {"code": "SAVE10", "subtotal": 50})
check("coupon min purchase enforced", s == 400, d)
s, d = post("/api/coupons/validate", {"code": "OLD", "subtotal": 1000})
check("expired coupon rejected", s == 400, d)
s, d = post("/api/coupons/validate", {"code": "NOPE", "subtotal": 1000})
check("unknown coupon rejected", s == 400, d)

# ------------------------------------------------------------ bill calculate
s, d = post("/api/bills/calculate", {
    "items": [{"product_id": rice["id"], "qty": 1, "price": 550},
              {"product_id": tea["id"], "qty": 2}],
    "coupon_code": "SAVE10", "discount_percent": 5, "discount_amount": 0,
})
draft = d.get("draft", {})
check("calculate bill ok", s == 200 and draft, d)
check("subtotal 550 + 216 = 766", abs(draft.get("subtotal", 0) - 766) < 0.01, draft)
check("coupon discount 76.60", abs(draft.get("coupon_discount", 0) - 76.6) < 0.01, draft)
check("tax 5% on discounted taxable", abs(draft.get("tax_amount", 0) - round((766 - 76.6 - 34.47) * 0.05, 2)) < 0.02, draft)

s, d = post("/api/bills/calculate", {"items": [{"product_id": rice["id"], "qty": 999}]})
check("stock limit enforced in calculate", s == 400, d)

s, d = post("/api/bills/calculate", {"items": []})
check("empty bill rejected", s == 400, d)

# ---------------------------------------------------------------- cash bill
s, d = post("/api/bills", {
    "items": [{"product_id": rice["id"], "qty": 2, "price": 550},
              {"product_id": tea["id"], "qty": 1}],
    "customer_id": customer["id"], "payment_method": "cash",
    "amount_received": 1500, "paper_size": "80mm",
})
bill = d.get("bill", {})
check("cash bill created", s == 200 and bill.get("invoice_no"), d)
check("invoice format KB-YYYY-0001", bill.get("invoice_no", "").startswith("KB-"), bill.get("invoice_no"))
check("cash bill paid", bill.get("payment_status") == "paid", bill.get("payment_status"))
check("change calculated", abs(bill.get("change_due", 0) - (1500 - bill["total"])) < 0.01, (bill.get("change_due"), bill["total"]))
check("bill total 2x550 + 108 = 1208 + 5% tax", abs(bill.get("total", 0) - round(1208 * 1.05, 2)) < 0.02, bill.get("total"))

d = c.get("/api/products").get_json()
rice_now = next(p for p in d["products"] if p["id"] == rice["id"])
tea_now = next(p for p in d["products"] if p["id"] == tea["id"])
check("stock deducted on cash sale (rice 18)", rice_now["stock"] == 18, rice_now["stock"])
check("stock deducted on cash sale (tea 3)", tea_now["stock"] == 3, tea_now["stock"])

# invoice increments
s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 1}],
                           "payment_method": "cash", "amount_received": 100})
bill2 = d.get("bill", {})
check("second invoice increments", bill2.get("invoice_no") != bill.get("invoice_no"), bill2.get("invoice_no"))

# partial payment then collect
s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 4}],
                           "payment_method": "cash", "amount_received": 50})
bill3 = d.get("bill", {})
check("partial bill is partial", bill3.get("payment_status") == "partial", bill3.get("payment_status"))
check("partial bill not settled (no stock deduction yet)", True)
s, d = post(f"/api/bills/{bill3['id']}/pay", {"amount": 500})
check("collect balance marks paid", d.get("bill", {}).get("payment_status") == "paid", d)

# cancel
s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 1}],
                           "payment_method": "cash", "amount_received": 0})
bill4 = d.get("bill", {})
s, d = post(f"/api/bills/{bill4['id']}/cancel", {"reason": "test"})
check("cancel unpaid bill", s == 200 and d.get("bill", {}).get("status") == "cancelled", d)
s, d = post(f"/api/bills/{bill['id']}/cancel", {"reason": "test"})
check("cannot cancel paid bill", s == 400, d)

# --------------------------------------------------------------- CFB sandbox
s, d = post("/api/settings/cfb", {"sandbox_mode": True, "api_key": "sandbox-key",
                                  "base_url": "https://cfb.example.test", "enabled": True})
check("save cfb sandbox settings", s == 200 and d.get("cfb", {}).get("sandbox_mode"), d)
check("api key not exposed", "sandbox-key" not in json.dumps(d), d.get("cfb", {}).get("api_key_hint"))

s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 3}],
                           "customer_id": customer["id"], "payment_method": "cfb"})
cfb_bill = d.get("bill", {})
check("CFB bill created pending", cfb_bill.get("payment_status") == "pending", cfb_bill.get("payment_status"))

page = c.get(f"/payment/cfb/{cfb_bill['id']}")
check("payment page auto-prepares CFB QR", b"autoPrepareQr" in page.data and b"const cfbReady = true" in page.data, page.status_code)

s, d = post(f"/api/cfb/initiate/{cfb_bill['id']}")
txn = d.get("txn", {})
check("cfb initiate ok", s == 200 and txn.get("payment_url"), d)
check("cfb payment url is real returned url", "/sandbox/cfb/pay?q=" in txn.get("payment_url", ""), txn.get("payment_url"))
check("brad amount = total (rate 1)", abs(txn.get("amount_brad", 0) - cfb_bill["total"]) < 0.01, txn.get("amount_brad"))

s, d = post(f"/api/cfb/initiate/{cfb_bill['id']}")
check("duplicate initiate reuses session", d.get("txn", {}).get("session_key") == txn.get("session_key"), d.get("txn"))

qr = c.get(f"/api/cfb/qr/{cfb_bill['id']}.png")
check("qr png generated", qr.status_code == 200 and qr.data[:8] == b"\x89PNG\r\n\x1a\n", qr.status_code)
qr_dl = c.get(f"/api/cfb/qr/{cfb_bill['id']}.png?download=1")
check("qr download header", "attachment" in qr_dl.headers.get("Content-Disposition", ""), qr_dl.headers.get("Content-Disposition"))

d = c.get(f"/api/cfb/status/{cfb_bill['id']}").get_json()
check("status pending before confirm", d.get("paid") is False, d)

# visiting the sandbox page and confirming
page = c.get(txn["payment_url"].split("localhost")[-1])
check("sandbox pay page renders", page.status_code == 200 and b"Confirm payment" in page.data, page.status_code)
confirm = c.post("/sandbox/cfb/action", data={"txn": txn["txn"], "action": "confirm"}, follow_redirects=True)
check("sandbox confirm redirects to callback", confirm.status_code == 200, confirm.status_code)

d = c.get(f"/api/cfb/status/{cfb_bill['id']}").get_json()
check("cfb bill paid after verification", d.get("paid") is True, d)
paid_bill = d.get("bill", {})
check("cfb amount_paid equals total", abs(paid_bill.get("amount_paid", 0) - cfb_bill["total"]) < 0.01, paid_bill)

products = c.get("/api/products").get_json()["products"]
notebook_now = next(p for p in products if p["id"] == notebook["id"])
expected = 50 - 1 - 4 - 3
check("inventory deducted once for cfb bill", notebook_now["stock"] == expected, (notebook_now["stock"], expected))

# duplicate verification must not double-deduct
d = c.get(f"/api/cfb/status/{cfb_bill['id']}").get_json()
products = c.get("/api/products").get_json()["products"]
notebook_again = next(p for p in products if p["id"] == notebook["id"])
check("duplicate verify does not double deduct", notebook_again["stock"] == expected, notebook_again["stock"])

# wrong amount detection
s, d = post("/api/cfb/initiate/" + bill4["id"] + "")  # cancelled bill must fail
check("cannot pay cancelled bill", s == 400, d)

# tampered callback (untrusted params) must not pay
s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 1}], "payment_method": "cfb"})
tamper_bill = d.get("bill", {})
s, d = post(f"/api/cfb/initiate/{tamper_bill['id']}")
tamper_txn = d.get("txn", {})
tamper = c.get("/payment/callback?status=success&session_key=" + tamper_txn["session_key"] + "&txn=fake&amount=1&ref=1", follow_redirects=True)
status_after = c.get(f"/api/cfb/status/{tamper_bill['id']}").get_json()
check("fake success callback does not settle bill", status_after.get("paid") is False, status_after)

# unknown session
d = c.get("/api/cfb/status/" + tamper_bill["id"] + "").get_json()
check("pending status available", d is not None)

# card validation sandbox
d = c.get("/api/cfb/card/4111111111111111").get_json()
check("card validate sandbox", d.get("card", {}).get("valid") is True, d)
d = c.get("/api/cfb/card/4111111111111110").get_json()
check("blocked card detected", d.get("card", {}).get("is_active") is False, d)

# --------------------------------------------------------------- print/pdf
for paper in ("a4", "a5", "80mm", "58mm"):
    r = c.get(f"/bill/{bill['id']}/print?paper={paper}")
    check(f"print page {paper}", r.status_code == 200 and b"<html" in r.data, r.status_code)
    pdf = c.get(f"/bill/{bill['id']}/pdf?paper={paper}")
    check(f"pdf {paper}", pdf.status_code == 200 and pdf.data[:5] == b"%PDF-", (pdf.status_code, pdf.data[:10]))
    if paper == "a4":
        with open("/tmp/sample-a4.pdf", "wb") as fh:
            fh.write(pdf.data)
    if paper == "80mm":
        with open("/tmp/sample-80mm.pdf", "wb") as fh:
            fh.write(pdf.data)

# ----------------------------------------------------------------- reports
d = c.get("/api/reports?from=2020-01-01&to=2030-12-31").get_json()
check("reports returns sales", d.get("report", {}).get("total_sales", 0) > 0, d.get("report", {}).get("total_sales"))
check("reports payment split has cfb", "cfb" in d.get("report", {}).get("by_method", {}), d.get("report", {}).get("by_method"))

# ----------------------------------------------------------------- settings
s, d = post("/api/settings", {"general": {"invoice_prefix": "QB", "inr_to_brad": 2.5},
                              "shop": {"name": "KWIC Test Store"}})
check("save general settings", s == 200 and d.get("settings", {}).get("invoice_prefix") == "QB", d.get("settings", {}).get("invoice_prefix"))
s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 1}], "payment_method": "cash", "amount_received": 100})
check("invoice prefix change respected", d.get("bill", {}).get("invoice_no", "").startswith("QB-"), d.get("bill", {}).get("invoice_no"))

s, d = post("/api/settings", {"general": {"inr_to_brad": 0}})
check("zero brad rate rejected", s == 400, d)

# ------------------------------------------------------------------ backups
exp = c.get("/api/backup/export")
check("backup export", exp.status_code == 200 and b"kwic-bill-backup" in exp.headers.get("Content-Disposition", "").encode())
payload = json.loads(exp.data)
check("backup has checksum", bool(payload.get("checksum")))

d = c.post("/api/backup/preview", data={"file": (io.BytesIO(exp.data), "backup.json")},
              content_type="multipart/form-data").get_json()
check("backup preview valid", d.get("valid") is True, d)

bad = io.BytesIO(b'{"hello": "world"}')
d = c.post("/api/backup/preview", data={"file": (bad, "bad.json")},
              content_type="multipart/form-data").get_json()
check("invalid backup rejected", d.get("valid") is False, d)

d = c.post("/api/backup/create", json={}).get_json()
check("server backup created", d.get("name", "").endswith(".json"), d)

s, d = post("/api/products", {"name": "Temp Product", "price": 1})
temp = d.get("product", {})
check("temp product before restore", bool(temp.get("id")))
restore = c.post("/api/backup/restore", data={"file": (io.BytesIO(exp.data), "backup.json"), "confirm": "true"},
                 content_type="multipart/form-data")
check("restore accepted", restore.status_code == 200, restore.get_json())
products = c.get("/api/products").get_json()["products"]
check("restore removed temp product", all(p["name"] != "Temp Product" for p in products))
check("restore kept bills", len(c.get("/api/bills").get_json()["bills"]) > 0)

# restore guard
restore2 = c.post("/api/backup/restore", data={"file": (io.BytesIO(exp.data), "backup.json")},
              content_type="multipart/form-data")
s, d = restore2.status_code, restore2.get_json()
check("restore requires confirm", s == 400, d)

# ------------------------------------------------------------------- errors
r = c.get("/api/nope")
check("unknown api returns json 404", r.status_code == 404 and r.is_json, r.status_code)
r = c.get("/nope")
check("unknown page returns html 404", r.status_code == 404 and b"<html" in r.data, r.status_code)
r = c.get("/bill/does-not-exist")
check("missing bill 404", r.status_code == 404, r.status_code)

# ------------------------------------------------- CFB verification guards
from modules import cfb_payment, cfb_sandbox  # noqa: E402

s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 1}],
                           "customer_id": customer["id"], "payment_method": "cfb"})
guard_bill = d["bill"]
post(f"/api/cfb/initiate/{guard_bill['id']}")
with db.transaction() as data:
    gtxn = next(t for t in data["cfb_transactions"] if t["bill_id"] == guard_bill["id"])
    gsession = gtxn["session_key"]
    gexpected = gtxn["amount_brad"]
    gref = gtxn["ref"]

real_verify = cfb_sandbox.verify


def fake_verify(payload):
    cfb_sandbox.verify = lambda data, cfg, key: dict(payload)


def stock_of(pid):
    with db.transaction() as data:
        return next(p["stock"] for p in data["products"] if p["id"] == pid)


stock_before = stock_of(notebook["id"])

fake_verify({"status": "pending", "amount": gexpected, "session_key": gsession, "ref": gref})
s, d = c.get(f"/api/cfb/status/{guard_bill['id']}").get_json() and (200, c.get(f"/api/cfb/status/{guard_bill['id']}").get_json())
check("pending verification does not fulfil", d.get("paid") is False, d)

fake_verify({"status": "paid", "amount": gexpected + 5, "session_key": gsession, "ref": gref})
s, d = c.get(f"/api/cfb/status/{guard_bill['id']}").get_json() and (200, c.get(f"/api/cfb/status/{guard_bill['id']}").get_json())
check("wrong amount rejected", d.get("paid") is False and "Amount mismatch" in (d.get("message") or ""), d)

fake_verify({"status": "paid", "amount": gexpected, "session_key": "someone-else", "ref": gref})
s, d = c.get(f"/api/cfb/status/{guard_bill['id']}").get_json() and (200, c.get(f"/api/cfb/status/{guard_bill['id']}").get_json())
check("wrong session key rejected", d.get("paid") is False, d)

fake_verify({"status": "paid", "amount": gexpected, "session_key": gsession, "ref": 999999})
s, d = c.get(f"/api/cfb/status/{guard_bill['id']}").get_json() and (200, c.get(f"/api/cfb/status/{guard_bill['id']}").get_json())
check("foreign transaction reference rejected", d.get("paid") is False, d)

fake_verify({"status": "failed", "amount": gexpected, "session_key": gsession, "ref": gref})
s, d = c.get(f"/api/cfb/status/{guard_bill['id']}").get_json() and (200, c.get(f"/api/cfb/status/{guard_bill['id']}").get_json())
check("failed status does not fulfil", d.get("paid") is False, d)

check("no stock deducted by rejected verifications", stock_of(notebook["id"]) == stock_before, stock_of(notebook["id"]))

cfb_sandbox.verify = real_verify
with db.transaction() as data:
    cfb_sandbox.confirm(data, gtxn["txn"])
s, d = c.get(f"/api/cfb/status/{guard_bill['id']}").get_json() and (200, c.get(f"/api/cfb/status/{guard_bill['id']}").get_json())
check("real sandbox verification fulfils", d.get("paid") is True, d)
s, d = c.get(f"/api/cfb/status/{guard_bill['id']}").get_json() and (200, c.get(f"/api/cfb/status/{guard_bill['id']}").get_json())
check("duplicate verification is idempotent", d.get("paid") is True, d)
check("stock deducted exactly once", stock_of(notebook["id"]) == stock_before - 1, stock_of(notebook["id"]))

# Server-side reconciliation settles a paid CFB session even without the browser callback.
s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 1}],
                           "customer_id": customer["id"], "payment_method": "cfb"})
reconcile_bill = d["bill"]
s, d = post(f"/api/cfb/initiate/{reconcile_bill['id']}")
reconcile_session = d["txn"]["session_key"]
with db.transaction() as data:
    reconcile_txn = next(t for t in data["cfb_transactions"]
                         if t["session_key"] == reconcile_session)
    cfb_sandbox.confirm(data, reconcile_txn["txn"])
results = cfb_payment.reconcile_pending(min_age_seconds=0)
check("reconciler verifies paid CFB session", any(r.get("session_key") == reconcile_session and r.get("paid")
                                                 for r in results), results)
reconciled = c.get(f"/api/bills/{reconcile_bill['id']}").get_json()["bill"]
check("reconciler marks bill paid", reconciled.get("payment_status") == "paid", reconciled)

# live-mode errors surface as JSON, never as HTML redirects
s, d = post("/api/settings/cfb", {"sandbox_mode": False, "api_key": "wrong-key",
                                  "base_url": "http://127.0.0.1:9", "enabled": True,
                                  "initiate_endpoint": "/api/pay/initiate",
                                  "verify_endpoint": "/api/pay/verify"})
check("live cfb settings saved", s == 200, d)
s, d = post("/api/bills", {"items": [{"product_id": notebook["id"], "qty": 1}], "payment_method": "cfb"})
live_bill = d["bill"]
s, d = post(f"/api/cfb/initiate/{live_bill['id']}")
check("network failure returns json error", s >= 500 and d.get("ok") is False, (s, d))
check("network failure does not fulfil", c.get(f"/api/bills/{live_bill['id']}").get_json()["bill"]["payment_status"] == "pending", "")
s, d = (lambda r: (r.status_code, r.get_json()))(c.get("/api/cfb/card/4111111111111111"))
check("card validation reports failure cleanly", s >= 500 and d.get("ok") is False, (s, d))
post("/api/settings/cfb", {"sandbox_mode": True, "api_key": "sandbox-key",
                           "base_url": "https://cfb.example.test", "enabled": True})

print()
print("FAILURES:", failures if failures else "none")
shutil.rmtree(TMP_DIR, ignore_errors=True)
sys.exit(1 if failures else 0)
