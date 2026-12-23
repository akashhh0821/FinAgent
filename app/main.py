import csv
import hashlib
import io
import json
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from . import db, matching, reconciliation
from .config import Settings
from .extraction import ExtractionError, extract
from .models import GoodsReceipt, Invoice, ManualMatch, PurchaseOrder, Review

STATIC = Path(__file__).parent / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or Settings()
    db.init(s.db_path)
    app = FastAPI(title="FinAgent", description="AI-powered invoice processing & reconciliation")
    tx = lambda: db.transaction(s.db_path)

    @app.middleware("http")
    async def same_origin_writes(request, call_next):
        """Stop other websites open in the same browser from posting to this app."""
        origin = request.headers.get("origin")
        if (request.method not in ("GET", "HEAD", "OPTIONS") and origin
                and origin.split("://")[-1] != request.headers.get("host")):
            return JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)
        return await call_next(request)

    def get_invoice(conn, invoice_id: int) -> dict:
        row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Invoice not found")
        return db.invoice_row(row)

    def save_evaluation(conn, invoice_id: int, inv: Invoice) -> None:
        status, issues = matching.evaluate(conn, inv, s, invoice_id)
        conn.execute("UPDATE invoices SET status=?, data=?, issues=? WHERE id=?",
                     (status, inv.model_dump_json(), json.dumps([i.model_dump() for i in issues]), invoice_id))
        db.audit(conn, "system", f"evaluated:{status}", invoice_id, ",".join(i.code for i in issues))

    def read(file: UploadFile) -> bytes:
        content = file.file.read(s.max_upload_bytes + 1)
        if len(content) > s.max_upload_bytes:
            raise HTTPException(413, "File too large")
        if not content:
            raise HTTPException(422, "File is empty")
        return content

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    @app.post("/api/invoices", status_code=201)
    def upload_invoice(file: UploadFile):
        content = read(file)
        digest = hashlib.sha256(content).hexdigest()

        def reject_same_file(conn):
            row = conn.execute("SELECT id FROM invoices WHERE file_hash=?", (digest,)).fetchone()
            if row:
                raise HTTPException(409, f"This exact file is already record #{row['id']}")

        with tx() as conn:
            reject_same_file(conn)
        try:  # slow model call happens outside any database lock
            inv, extractor = extract(content, Path(file.filename or "").suffix.lower(), s)
        except ExtractionError as exc:
            raise HTTPException(422, str(exc))
        with tx() as conn:
            reject_same_file(conn)
            cur = conn.execute(
                "INSERT INTO invoices(file_hash,filename,extractor,status,data,issues,created_at) "
                "VALUES(?,?,?,'needs_review','{}','[]',?)", (digest, file.filename, extractor, db.now()))
            db.audit(conn, "system", "uploaded", cur.lastrowid, f"{file.filename} via {extractor}")
            save_evaluation(conn, cur.lastrowid, inv)
            return get_invoice(conn, cur.lastrowid)

    @app.get("/api/invoices")
    def list_invoices():
        with tx() as conn:
            return [db.invoice_row(r) for r in conn.execute("SELECT * FROM invoices ORDER BY id DESC")]

    @app.get("/api/invoices/{invoice_id}")
    def invoice_detail(invoice_id: int):
        with tx() as conn:
            out = get_invoice(conn, invoice_id)
            out["audit"] = [dict(r) for r in conn.execute(
                "SELECT ts,actor,action,detail FROM audit WHERE invoice_id=? ORDER BY id", (invoice_id,))]
            return out

    @app.put("/api/invoices/{invoice_id}")
    def correct_invoice(invoice_id: int, data: Invoice, reviewer: str):
        """Fix extraction mistakes; all checks run again."""
        with tx() as conn:
            row = get_invoice(conn, invoice_id)
            if row["status"] != "needs_review":
                raise HTTPException(409, "Only invoices awaiting review can be edited")
            db.audit(conn, reviewer, "corrected", invoice_id, json.dumps(row["data"]))
            save_evaluation(conn, invoice_id, data)
            return get_invoice(conn, invoice_id)

    @app.post("/api/invoices/{invoice_id}/approve")
    def approve(invoice_id: int, review: Review):
        with tx() as conn:
            row = get_invoice(conn, invoice_id)
            if row["status"] != "needs_review":
                raise HTTPException(409, f"Invoice is {row['status']}")
            inv = Invoice(**row["data"])
            if inv.total is None or inv.total <= 0 or not inv.invoice_date:
                raise HTTPException(409, "Correct the total and invoice date before approving")
            _, issues = matching.evaluate(conn, inv, s, invoice_id)  # re-check against today's data
            if issues and not review.note.strip():
                raise HTTPException(422, "A note is required to override open issues")
            conn.execute("UPDATE invoices SET status='approved', issues=? WHERE id=?",
                         (json.dumps([i.model_dump() for i in issues]), invoice_id))
            db.audit(conn, review.reviewer, "approved", invoice_id,
                     f"{review.note} [overrode: {','.join(i.code for i in issues) or 'nothing'}]")
            return get_invoice(conn, invoice_id)

    @app.post("/api/invoices/{invoice_id}/reject")
    def reject(invoice_id: int, review: Review):
        with tx() as conn:
            if get_invoice(conn, invoice_id)["status"] == "paid":
                raise HTTPException(409, "Invoice is already paid")
            conn.execute("UPDATE invoices SET status='rejected' WHERE id=?", (invoice_id,))
            db.audit(conn, review.reviewer, "rejected", invoice_id, review.note)
            return get_invoice(conn, invoice_id)

    def recheck_pending(conn):
        """New POs or receipts can clear invoices that were waiting for them."""
        rows = conn.execute("SELECT id,data FROM invoices WHERE status='needs_review' ORDER BY id").fetchall()
        for row in rows:
            save_evaluation(conn, row["id"], Invoice(**json.loads(row["data"])))

    @app.post("/api/purchase-orders", status_code=201)
    def add_po(po: PurchaseOrder):
        with tx() as conn:
            conn.execute("INSERT OR REPLACE INTO purchase_orders VALUES(?,?)", (po.po_number, po.model_dump_json()))
            db.audit(conn, "api", "po_saved", detail=po.model_dump_json())
            recheck_pending(conn)
        return po

    @app.post("/api/receipts", status_code=201)
    def add_receipt(grn: GoodsReceipt):
        with tx() as conn:
            conn.execute("INSERT OR REPLACE INTO receipts VALUES(?,?,?)",
                         (grn.grn_number, grn.po_number, grn.model_dump_json()))
            db.audit(conn, "api", "receipt_saved", detail=grn.model_dump_json())
            recheck_pending(conn)
        return grn

    @app.post("/api/bank/import")
    def import_bank(file: UploadFile):
        try:
            text = read(file).decode("utf-8-sig")
            with tx() as conn:
                result = reconciliation.import_csv(conn, text)
                result.update(reconciliation.reconcile(conn, s))
                return result
        except (ValueError, csv.Error) as exc:
            raise HTTPException(422, str(exc))

    @app.post("/api/bank/reconcile")
    def run_reconcile():
        with tx() as conn:
            return reconciliation.reconcile(conn, s)

    @app.get("/api/bank/transactions")
    def transactions():
        with tx() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT id,date,description,amount,reference,invoice_id FROM bank_txns ORDER BY date,id")]

    @app.post("/api/bank/transactions/{txn_id}/match")
    def manual_match(txn_id: int, body: ManualMatch):
        with tx() as conn:
            txn = conn.execute("SELECT * FROM bank_txns WHERE id=?", (txn_id,)).fetchone()
            if not txn:
                raise HTTPException(404, "Transaction not found")
            row = get_invoice(conn, body.invoice_id)
            if txn["invoice_id"] or row["status"] != "approved":
                raise HTTPException(409, "Needs an unmatched transaction and an approved invoice")
            if abs(-Decimal(txn["amount"]) - matching.D(row["data"]["total"])) > s.amount_tolerance:
                raise HTTPException(409, "Amounts differ (partial payments are not supported)")
            reconciliation.link(conn, txn_id, body.invoice_id, body.reviewer, "manual")
        return {"ok": True}

    @app.get("/api/summary")
    def summary():
        out = {st: {"count": 0, "amounts": {}} for st in ("needs_review", "approved", "paid", "rejected")}
        with tx() as conn:
            for row in conn.execute("SELECT status,data FROM invoices"):
                data = json.loads(row["data"])
                bucket = out[row["status"]]
                bucket["count"] += 1
                cur = data.get("currency") or "?"
                bucket["amounts"][cur] = round(bucket["amounts"].get(cur, 0) + (data.get("total") or 0), 2)
            out["unmatched_transactions"] = conn.execute(
                "SELECT COUNT(*) FROM bank_txns WHERE invoice_id IS NULL").fetchone()[0]
        return out

    @app.get("/api/export.csv")
    def export():
        def safe(value):  # stop spreadsheet formula injection from invoice text
            text = "" if value is None else str(value)
            return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text

        out = io.StringIO()
        writer = csv.writer(out)
        fields = ["vendor_name", "invoice_number", "invoice_date", "po_number", "currency", "total"]
        writer.writerow(["id", "status", *fields, "issues"])
        for row in list_invoices():
            writer.writerow([row["id"], row["status"], *[safe(row["data"].get(f)) for f in fields],
                             " ".join(i["code"] for i in row["issues"])])
        return Response(out.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": "attachment; filename=invoices.csv"})

    return app


app = create_app()
