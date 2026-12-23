"""Match outgoing bank transactions to approved invoices."""
import csv
import hashlib
import io
import json
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from . import db
from .config import Settings
from .matching import D, norm, vendor_key
from .models import Invoice

COLUMNS = {"date", "description", "amount", "reference"}


def import_csv(conn, content: str) -> dict:
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
    if not reader.fieldnames or not COLUMNS <= {f.strip().lower() for f in reader.fieldnames}:
        raise ValueError(f"CSV needs columns: {', '.join(sorted(COLUMNS))}")
    seen: Counter = Counter()
    added = skipped = 0
    for number, raw in enumerate(reader, start=2):
        row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        try:
            when = date.fromisoformat(row["date"]).isoformat()
            amount = Decimal(row["amount"].replace(",", ""))
            if not amount.is_finite():
                raise ValueError
        except (ValueError, InvalidOperation):
            raise ValueError(f"Row {number}: bad date (YYYY-MM-DD) or amount")
        key = f"{when}|{row['description']}|{amount:.2f}|{row['reference']}"
        seen[key] += 1  # identical rows in one statement are distinct payments
        fingerprint = hashlib.sha256(f"{key}|{seen[key]}".encode()).hexdigest()
        cur = conn.execute(
            "INSERT OR IGNORE INTO bank_txns(fingerprint,date,description,amount,reference) VALUES(?,?,?,?,?)",
            (fingerprint, when, row["description"], str(amount), row["reference"]))
        added += cur.rowcount
        skipped += 1 - cur.rowcount
    return {"added": added, "skipped_already_imported": skipped}


def _evidence(txn, inv: Invoice) -> int:
    """2 = invoice number quoted, 1 = vendor named, 0 = amount only."""
    text = f"{txn['description']} {txn['reference']}"
    number = norm(inv.invoice_number)
    # Compare whole tokens so INV-1 does not match INV-10.
    if number and any(norm(token) == number for token in text.split()):
        return 2
    vendor = vendor_key(inv.vendor_name)
    return 1 if vendor and vendor in norm(text) else 0


def reconcile(conn, s: Settings) -> dict:
    invoices = {r["id"]: Invoice(**json.loads(r["data"]))
                for r in conn.execute("SELECT id,data FROM invoices WHERE status='approved'")}
    txns = conn.execute("SELECT * FROM bank_txns WHERE invoice_id IS NULL ORDER BY date,id").fetchall()

    candidates = {}
    for txn in txns:
        amount = -Decimal(txn["amount"])  # debits are negative in the statement
        if amount <= 0:
            continue
        for inv_id, inv in invoices.items():
            if abs(amount - D(inv.total)) <= s.amount_tolerance and txn["date"] >= inv.invoice_date.isoformat():
                candidates[(txn["id"], inv_id)] = _evidence(txn, inv)

    matched, used_txn, used_inv = [], set(), set()
    for level in (2, 1):
        pool = [(t, i) for (t, i), e in candidates.items()
                if e == level and t not in used_txn and i not in used_inv]
        per_txn, per_inv = Counter(t for t, _ in pool), Counter(i for _, i in pool)
        for t, i in pool:
            if per_txn[t] == 1 and per_inv[i] == 1:  # only unambiguous pairs
                link(conn, t, i, "system", f"evidence level {level}")
                used_txn.add(t)
                used_inv.add(i)
                matched.append({"txn_id": t, "invoice_id": i})
    suggestions = [{"txn_id": t, "invoice_id": i} for (t, i) in candidates
                   if t not in used_txn and i not in used_inv]
    return {"matched": matched, "suggestions": suggestions}


def link(conn, txn_id: int, invoice_id: int, actor: str, detail: str) -> None:
    conn.execute("UPDATE bank_txns SET invoice_id=? WHERE id=?", (invoice_id, txn_id))
    conn.execute("UPDATE invoices SET status='paid' WHERE id=?", (invoice_id,))
    db.audit(conn, actor, "payment_matched", invoice_id, f"bank txn #{txn_id}; {detail}")
