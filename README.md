# FinAgent – AI-Powered Invoice Processing & Reconciliation

Upload invoices, extract their data with Claude, check them against purchase orders and goods
receipts, and reconcile approved invoices with your bank statement.

## Quick start
```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...                          # optional, see below
uvicorn app.main:app
```
Open http://127.0.0.1:8000 (API docs at `/docs`). Or run `docker compose up --build`.

Settings are environment variables, listed in `.env.example`. The app does not load `.env` itself.

**Without an API key** an offline parser reads only the labelled layout used in `sample_data/`.
Real invoices, scans and images need a key. **With a key**, invoice files are sent to the Anthropic API.

## Demo
In the dashboard, upload in this order, all from `sample_data/`:
1. `purchase_orders.json` and `goods_receipts.json`
2. The four invoice PDFs, `01` to `04` in order
3. `bank_statement.csv`

| Invoice | Expected result |
|---|---|
| 01 Sharma | Approved, then paid |
| 02 Nimbus | Approved, then paid |
| 03 Kaveri | Review: price too high, more billed than received |
| 04 Sharma resend | Review: duplicate |

## How it works
```
file -> extraction (Claude / offline) -> arithmetic checks -> duplicate check
     -> 3-way match (invoice / PO / receipt) -> approved | needs_review -> bank match -> paid
```
| File | Role |
|---|---|
| `app/extraction.py` | Document to structured invoice |
| `app/matching.py` | Validation, duplicates, 3-way match, approval decision |
| `app/reconciliation.py` | Bank CSV import and payment matching |
| `app/main.py` | REST API |
| `app/db.py` | SQLite storage and audit log |
| `app/static/index.html` | Dashboard |

**Design choice:** the AI only transcribes. Approval and matching are plain, testable code, so text
hidden in an invoice cannot instruct the system to approve it.

**Auto-approval** requires no errors, no possible duplicate, and a total within the limit.
The limit is compared as a plain number, whatever the currency.

**Payment matching** is automatic only when the amount agrees and the bank line names the invoice
number or vendor, with one possible pairing. Amount-only hits are left for a person to match.

**Bank CSV:** columns `date,description,amount,reference`; dates `YYYY-MM-DD`; payments out are negative.

## Tests
```bash
python -m pytest
```

## Limits before production use
- No login or roles. Reviewer names are typed in, not verified. Keep it on your own machine.
- One-to-one payments only: no partial or combined payments, credit notes or TDS deductions.
- No currency conversion. GSTIN is captured but not validated.
- Line items are matched to PO lines by description similarity; item codes would be more reliable.
- Re-import overlapping bank statements only if the rows are exported identically.
- SQLite suits a single server; move to PostgreSQL for more.
