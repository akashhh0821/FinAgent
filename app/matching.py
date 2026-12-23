"""Deterministic checks: internal arithmetic, duplicates and 3-way match
(invoice vs purchase order vs goods receipt)."""
import json
import re
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher

from .config import Settings
from .models import GoodsReceipt, Invoice, Issue, PurchaseOrder

COMMITTED = ("approved", "paid")


def D(value) -> Decimal:
    return Decimal(str(value))


def norm(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def vendor_key(name: str | None) -> str:
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    drop = {"pvt", "private", "ltd", "limited", "llp", "inc", "llc", "co"}
    return "".join(w for w in words if w not in drop)


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def best_line(description: str, lines) -> int | None:
    scored = [(similarity(description, line.description), i) for i, line in enumerate(lines)]
    score, index = max(scored, default=(0, None))
    return index if score >= 0.75 else None


def _error(code, message):
    return Issue(code=code, severity="error", message=message)


def _warn(code, message):
    return Issue(code=code, severity="warning", message=message)


def validate(inv: Invoice, s: Settings, today: date | None = None) -> list[Issue]:
    today = today or date.today()
    issues = []
    for name in ("vendor_name", "invoice_number", "invoice_date", "currency", "total"):
        if getattr(inv, name) in (None, ""):
            issues.append(_error("MISSING_FIELD", f"Missing {name.replace('_', ' ')}"))
    if not inv.line_items:
        issues.append(_error("NO_LINE_ITEMS", "No line items were extracted"))
    tol = s.amount_tolerance
    for line in inv.line_items:
        if line.quantity <= 0 or line.unit_price < 0:
            issues.append(_error("BAD_LINE", f"'{line.description}': invalid quantity or price"))
        if abs(D(line.quantity) * D(line.unit_price) - D(line.amount)) > tol:
            issues.append(_error("LINE_MATH", f"'{line.description}': qty x price != amount"))
    line_sum = sum((D(x.amount) for x in inv.line_items), Decimal(0))
    if inv.subtotal is not None and abs(line_sum - D(inv.subtotal)) > tol:
        issues.append(_error("SUBTOTAL_MISMATCH", f"Lines add to {line_sum}, subtotal says {inv.subtotal}"))
    if inv.total is not None:
        base = D(inv.subtotal) if inv.subtotal is not None else line_sum
        expected = base + D(inv.tax or 0)
        if abs(expected - D(inv.total)) > tol:
            issues.append(_error("TOTAL_MISMATCH", f"Subtotal + tax = {expected}, total says {inv.total}"))
        if inv.total <= 0:
            issues.append(_error("NON_POSITIVE_TOTAL", "Total must be positive (credit notes are manual)"))
        elif D(inv.total) > s.auto_approve_limit:
            issues.append(_warn("OVER_LIMIT", f"Total exceeds auto-approve limit of {s.auto_approve_limit}"))
    if inv.invoice_date and inv.invoice_date > today:
        issues.append(_error("FUTURE_DATE", "Invoice date is in the future"))
    if inv.invoice_date and inv.due_date and inv.due_date < inv.invoice_date:
        issues.append(_warn("DUE_BEFORE_ISSUE", "Due date is before invoice date"))
    return issues


def _others(conn, invoice_id) -> list[tuple[int, str, Invoice]]:
    rows = conn.execute("SELECT id,status,data FROM invoices WHERE status!='rejected' AND id!=?",
                        (invoice_id or 0,))
    return [(r["id"], r["status"], Invoice(**json.loads(r["data"]))) for r in rows]


def check_duplicates(conn, inv: Invoice, invoice_id=None) -> list[Issue]:
    issues = []
    vendor = vendor_key(inv.vendor_name)
    for other_id, _, other in _others(conn, invoice_id):
        if not vendor or vendor_key(other.vendor_name) != vendor:
            continue
        if inv.invoice_number and norm(other.invoice_number) == norm(inv.invoice_number):
            issues.append(_error("DUPLICATE", f"Same vendor and invoice number as record #{other_id}"))
        elif inv.total is not None and other.total == inv.total and other.invoice_date == inv.invoice_date:
            issues.append(_warn("POSSIBLE_DUPLICATE", f"Same vendor, date and total as record #{other_id}"))
    return issues


def three_way_match(conn, inv: Invoice, s: Settings, invoice_id=None) -> list[Issue]:
    if not inv.po_number:
        return [_error("NO_PO", "Invoice does not quote a PO number")]
    row = conn.execute("SELECT data FROM purchase_orders WHERE po_number=?", (inv.po_number,)).fetchone()
    if not row:
        return [_error("PO_NOT_FOUND", f"PO {inv.po_number} is not on file")]
    po = PurchaseOrder(**json.loads(row["data"]))
    issues = []
    if vendor_key(po.vendor_name) != vendor_key(inv.vendor_name):
        issues.append(_error("VENDOR_MISMATCH", f"PO was issued to {po.vendor_name}"))
    if (inv.currency or "").upper() != po.currency.upper():
        issues.append(_error("CURRENCY_MISMATCH", f"PO currency is {po.currency}"))

    received = [Decimal(0)] * len(po.lines)
    grns = conn.execute("SELECT data FROM receipts WHERE po_number=?", (po.po_number,)).fetchall()
    for grn in grns:
        for line in GoodsReceipt(**json.loads(grn["data"])).lines:
            i = best_line(line.description, po.lines)
            if i is not None:
                received[i] += D(line.quantity)
    if not grns:
        issues.append(_error("NO_RECEIPT", f"No goods receipt recorded for {po.po_number}"))

    billed = [Decimal(0)] * len(po.lines)  # already committed on earlier invoices
    for _, status, other in _others(conn, invoice_id):
        if status in COMMITTED and other.po_number == po.po_number:
            for line in other.line_items:
                i = best_line(line.description, po.lines)
                if i is not None:
                    billed[i] += D(line.quantity)

    current: dict[int, Decimal] = {}
    for line in inv.line_items:
        i = best_line(line.description, po.lines)
        if i is None:
            issues.append(_error("LINE_NOT_ON_PO", f"'{line.description}' is not on the PO"))
            continue
        current[i] = current.get(i, Decimal(0)) + D(line.quantity)
        ceiling = D(po.lines[i].unit_price) * (1 + s.price_tolerance_pct / 100)
        if D(line.unit_price) > ceiling:
            issues.append(_error("PRICE_VARIANCE",
                                 f"'{line.description}': billed {line.unit_price}, PO {po.lines[i].unit_price}"))
    for i, qty in current.items():
        total = billed[i] + qty
        name = po.lines[i].description
        if total > D(po.lines[i].quantity):
            issues.append(_error("OVER_ORDERED", f"'{name}': billed {total}, ordered {po.lines[i].quantity}"))
        if grns and total > received[i]:
            issues.append(_error("OVER_RECEIVED", f"'{name}': billed {total}, received {received[i]}"))
    return issues


def evaluate(conn, inv: Invoice, s: Settings, invoice_id=None) -> tuple[str, list[Issue]]:
    issues = (validate(inv, s) + check_duplicates(conn, inv, invoice_id)
              + three_way_match(conn, inv, s, invoice_id))
    # Anything that needs a human blocks straight-through approval.
    blocking = {"POSSIBLE_DUPLICATE", "OVER_LIMIT"}
    hold = any(i.severity == "error" or i.code in blocking for i in issues)
    return ("needs_review" if hold else "approved"), issues
