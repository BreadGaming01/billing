# KWIC BILL (Quick Bill)

A complete, self-hosted billing, inventory and payment web application for small shops.
Flask on the server, plain HTML/CSS/JavaScript in the browser, and a single local
`data.json` file as the entire database.

- **Application name:** KWIC BILL
- **Display name:** Quick Bill
- **Currency:** Indian Rupee (₹), CFB payments in BRAD
- **Database:** local `data.json` only — no SQL, no external services

## Features

| Area | What you get |
| --- | --- |
| Billing dashboard | Product grid with search and category filters, cart with quantity/price controls, custom items, customer picker, coupon codes, bill discount, live subtotal/tax/total, cash or CFB payment |
| Paper formats | A4, A5, 80 mm and 58 mm thermal, all printed compactly from the top-left corner with bold, ink-friendly styling |
| PDF & printing | Browser print preview, direct printing, reprint from history, and a built-in PDF generator (no external PDF library) that matches the chosen paper size |
| Products | Create, edit, delete, category management, prices, per-product discounts, stock tracking, low-stock thresholds, image upload, enable/disable |
| Inventory | Stock levels, quick +/- adjustments, movement history, automatic deduction after a sale is paid, low/out-of-stock badges |
| Customers | Directory with phone/email/address, purchase history, bill count, total spent and outstanding balance |
| Coupons | Percentage or fixed discounts, minimum spend, maximum discount cap, expiry dates, usage limits, enable/disable |
| Bill history | Search and filter by status, method and date range; view, print, download PDF, collect balance, cancel |
| Reports | Sales range picker, daily chart, payment mix, top products, tax and discount totals |
| Settings | Shop profile and logo, currency, date/time format, tax, invoice prefix, paper defaults, printing options, CFB integration, invoice header/footer/terms |
| Backup & restore | Download a full JSON backup, save server-side copies, validate a backup before restoring, automatic daily snapshots |
| CFB payments | "Pay via CFB" redirect and "Generate CFB QR Code", both driven by the same server-side initiate + verify flow |

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 app.py            # http://127.0.0.1:5000
```

Set `PORT` to change the port (`PORT=12000 python3 app.py`) and `HOST` to bind a
different interface. `data.json` is created automatically on first launch and
reloaded on every request, so restarting the app never loses data.

The repository ships with a small demo catalogue (10 products, 3 customers,
2 coupons and a handful of bills) so the dashboard is not empty. To start from a
clean database, stop the app, delete `data.json`, and start it again.

## Project layout

```
billing/
├── app.py                 # Flask routes: pages, JSON APIs, CFB callbacks
├── data.json              # the only database
├── requirements.txt
├── modules/
│   ├── json_database.py   # atomic writes, locking, validation, snapshots
│   ├── utils.py           # money/date helpers, ids, validation errors
│   ├── products.py        # catalogue and categories
│   ├── inventory.py       # stock movements and adjustments
│   ├── customers.py       # customer records and stats
│   ├── coupons.py         # coupon rules and evaluation
│   ├── billing.py         # bill creation, totals, payments, reports
│   ├── cfb_payment.py     # CFB client: initiate, verify, card checks
│   ├── cfb_sandbox.py     # local simulator used when sandbox mode is on
│   ├── qr_generator.py    # PNG QR codes via the qrcode library
│   ├── invoice.py         # amount in words + dependency-free PDF writer
│   ├── backup.py          # export, validate and restore backups
│   └── demo.py            # sample catalogue seeding
├── templates/             # Jinja templates (one per screen + print layouts)
├── static/css/style.css   # design system, responsive layout, print CSS
├── static/js/app.js       # shared UI helpers (api, toast, modal, money)
├── static/uploads/        # product images and shop logo
├── backups/               # server-side backup copies
└── tests/test_app.py      # end-to-end test suite
```

## Data storage

Everything lives in `data.json` under these sections: `meta`, `app_settings`,
`shop_details`, `categories`, `products`, `inventory`, `customers`, `bills`,
`bill_items`, `payments`, `cfb_transactions`, `coupons`, `invoice_counter`,
`payment_logs`, `backup_information`.

Writes go through `modules/json_database.py`, which:

- deep-merges new default keys without dropping existing data,
- validates the document before writing,
- writes to a temporary file and `os.replace`s it, so a crash cannot truncate the file,
- serialises writers with a thread lock plus an OS file lock (`.data.lock`),
- keeps one automatic snapshot per day in `backups/` (newest 30 kept).

`KWIC_DATA_PATH`, `KWIC_BACKUP_DIR` and `KWIC_LOCK_PATH` environment variables
override the default paths (used by the test suite).

## Invoice numbering

Invoice numbers follow `PREFIX-YEAR-NNNN` (default `KB-2026-0001`). The prefix is
configurable in Settings, the counter is stored in `invoice_counter`, and numbers
are never reused, including after a restart.

## Payments

### Cash

Enter the amount received (or press **Exact**); change and remaining balance are
calculated immediately. A bill is marked paid only when the balance reaches zero;
inventory is deducted at that moment. Partial payments can be collected later from
the bill page.

### CFB

Settings → CFB payments holds the CFB/SCFB base URL, API key, endpoint paths, final
callback URL, INR→BRAD rate and the sandbox switch. The API key stays on the
server: the browser only ever sees a `payment_url`, a session key and a transaction
code.

Both payment options call the same backend flow:

1. `POST /api/cfb/initiate/<bill_id>` creates (or reuses for 20 minutes) a payment
   session, calls `GET {base}/api/pay/initiate?token=…&requiredamount=…&session_key=…&final_url=…`
   with the key also in the `X-API-Key` header, and stores the returned
   `payment_url`, `txn` and `ref` in `cfb_transactions`.
2. When a CFB bill opens, the payment page **prepares the QR code automatically**
   and renders the returned `payment_url` as a PNG with Python's `qrcode` library.
   **Pay via CFB** redirects to the same URL, and **Generate CFB QR Code** can
   refresh/download it. A QR alone never marks a bill paid.
3. The customer pays on the CFB page and returns to the callback URL. Callback
   parameters are treated as untrusted: they only identify the session.
4. `GET /api/cfb/status/<bill_id>` (and the callback) call
   `GET {base}/api/pay/verify?token=…&session_key=…` and accept the payment only when
   the status is `paid`, the session key matches, the verified amount equals the
   expected BRAD amount, and the reference belongs to this order.
5. A background reconciler re-checks pending sessions every 30 seconds, so a bill
   still settles when CFB reports `paid` even if the customer closes the browser
   before the redirect. Set `CFB_RECONCILE=0` to disable it or
   `CFB_RECONCILE_SECONDS` to change the interval.
6. Fulfilment (bill paid, payment record, stock deduction, transaction log) runs
   exactly once under a per-bill lock; duplicate callbacks and already-paid bills
   are no-ops.

Pending, failed, cancelled, mismatched or unreachable responses never fulfil an
order. Card checks use `/api/cards/validate/<number>` and `/api/cards/lookup/<number>`
and only report validity/active state.

**Sandbox mode** (default) serves all of this from `modules/cfb_sandbox.py`, a local
simulator with the same contract, including a fake payment page at
`/sandbox/cfb/pay?q=…` where you can confirm or cancel. Turn it off in Settings to
talk to a real CFB deployment.

## Printing and PDFs

Print layouts live in `templates/print_bill.html`. A4/A5 pages are capped to a
compact sheet anchored top-left, with dark text, no shadows and no background fills.
Thermal layouts use fixed 76 mm / 54 mm widths, small type and `word-break` rules so
nothing clips.

Browser printing uses the system print dialog and renders ₹ with the page fonts.
The built-in PDF writer (`modules/invoice.py`) embeds Helvetica and therefore prints
`Rs` instead of `₹`; amounts are otherwise identical, and JPEG shop logos are
embedded when available. For pixel-perfect ₹ output, use the browser's "Save as PDF".

## Backup and restore

- **Download backup** exports every section plus a checksum and metadata.
- **Save copy on server** writes a timestamped file to `backups/`.
- **Restore** validates the uploaded JSON, shows a preview (sections, counts,
  created date), and requires explicit confirmation before replacing data.

## Tests

```bash
python3 tests/test_app.py
```

The suite runs against a temporary data file and covers product/customer/coupon
CRUD, billing maths, discounts and coupons, cash and partial payments, invoice
numbering, all four print formats and PDFs, reports, backup/restore, 404 handling,
and CFB initiation, QR generation, verification guards (pending, wrong amount,
wrong session, foreign reference, failed), duplicate verification, and network
failures.

## Security notes

- The CFB API key is only read server-side and is never serialised to the browser
  (settings responses expose a masked hint).
- CFB verification never trusts callback query parameters.
- Uploads are limited to image types and 3 MB, and stored under `static/uploads/`.
- All user input is validated and length-limited before it reaches `data.json`.
- The app has no built-in authentication; run it on a trusted local network or put
  it behind a reverse proxy with authentication if it is exposed.
