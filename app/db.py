import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY AUTOINCREMENT, file_hash TEXT UNIQUE NOT NULL, filename TEXT,
  extractor TEXT, status TEXT NOT NULL, data TEXT NOT NULL, issues TEXT NOT NULL,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS purchase_orders(po_number TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(
  grn_number TEXT PRIMARY KEY, po_number TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bank_txns(
  id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT UNIQUE NOT NULL, date TEXT NOT NULL,
  description TEXT, amount TEXT NOT NULL, reference TEXT,
  invoice_id INTEGER UNIQUE REFERENCES invoices(id));
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, invoice_id INTEGER,
  actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT);
"""


def init(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.close()


@contextmanager
def transaction(path: str):
    """One write transaction. IMMEDIATE serialises writers, so two uploads
    cannot both pass the duplicate or over-billing checks."""
    conn = sqlite3.connect(path, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def audit(conn, actor: str, action: str, invoice_id: int | None = None, detail: str = "") -> None:
    conn.execute("INSERT INTO audit(ts,invoice_id,actor,action,detail) VALUES(?,?,?,?,?)",
                 (now(), invoice_id, actor, action, detail))


def invoice_row(row) -> dict:
    out = dict(row)
    out["data"] = json.loads(out["data"])
    out["issues"] = json.loads(out["issues"])
    return out
