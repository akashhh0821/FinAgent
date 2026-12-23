from pathlib import Path
import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

SAMPLES = Path(__file__).resolve().parent.parent / "sample_data"


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(Settings(db_path=str(tmp_path / "t.db"), api_key="")))


def load_masters(client):
    for name, url in (("purchase_orders", "/api/purchase-orders"), ("goods_receipts", "/api/receipts")):
        for item in json.loads((SAMPLES / f"{name}.json").read_text()):
            assert client.post(url, json=item).status_code == 201


def upload(client, name):
    with open(SAMPLES / f"{name}.pdf", "rb") as fh:
        return client.post("/api/invoices", files={"file": (f"{name}.pdf", fh)})


def codes(response):
    return {i["code"] for i in response.json()["issues"]}


def bank(client, text=None):
    text = text or (SAMPLES / "bank_statement.csv").read_text()
    return client.post("/api/bank/import", files={"file": ("s.csv", text)})


def test_end_to_end(client):
    load_masters(client)
    assert upload(client, "01_sharma_clean").json()["status"] == "approved"
    assert upload(client, "02_nimbus_clean").json()["status"] == "approved"
    variance = upload(client, "03_kaveri_variance")
    assert variance.json()["status"] == "needs_review"
    assert {"PRICE_VARIANCE", "OVER_RECEIVED"} <= codes(variance)
    assert "DUPLICATE" in codes(upload(client, "04_sharma_duplicate"))

    result = bank(client).json()
    assert result["added"] == 4 and len(result["matched"]) == 2
    summary = client.get("/api/summary").json()
    assert summary["paid"]["count"] == 2 and summary["unmatched_transactions"] == 2
    assert bank(client).json()["added"] == 0  # re-import is harmless


def test_same_file_rejected(client):
    load_masters(client)
    upload(client, "01_sharma_clean")
    assert upload(client, "01_sharma_clean").status_code == 409


def test_late_po_clears_waiting_invoice(client):
    assert "PO_NOT_FOUND" in codes(upload(client, "01_sharma_clean"))
    load_masters(client)
    assert client.get("/api/invoices/1").json()["status"] == "approved"


def test_override_needs_note_and_is_audited(client):
    load_masters(client)
    upload(client, "03_kaveri_variance")
    url = "/api/invoices/1/approve"
    assert client.post(url, json={"reviewer": "asha"}).status_code == 422
    assert client.post(url, json={"reviewer": "asha", "note": "agreed with vendor"}).status_code == 200
    actions = [a["action"] for a in client.get("/api/invoices/1").json()["audit"]]
    assert "approved" in actions


def test_cumulative_overbilling(client):
    load_masters(client)
    upload(client, "01_sharma_clean")
    text = (b"Vendor: Sharma Office Supplies\nInvoice Number: SOS-9\nInvoice Date: 2026-12-03\n"
            b"PO Number: PO-1001\nCurrency: INR\nA4 Paper Ream | 1 | 250 | 250\nTotal: 250\n")
    response = client.post("/api/invoices", files={"file": ("x.txt", text)})
    assert {"OVER_ORDERED", "OVER_RECEIVED"} <= codes(response)


def test_ambiguous_payment_is_only_suggested(client):
    load_masters(client)
    upload(client, "01_sharma_clean")
    result = bank(client, "date,description,amount,reference\n2026-12-12,Transfer,-50740.00,X1\n").json()
    assert not result["matched"] and result["suggestions"]


def test_bad_inputs(client):
    assert client.post("/api/invoices", files={"file": ("a.exe", b"x")}).status_code == 422
    assert client.post("/api/invoices", files={"file": ("a.png", b"x")}).status_code == 422
    assert bank(client, "date,amount\n2026-01-01,1\n").status_code == 422
    assert bank(client, "date,description,amount,reference\n2026-01-01,a,NaN,b\n").status_code == 422


def test_cross_origin_write_blocked(client):
    response = client.post("/api/bank/reconcile", headers={"origin": "https://elsewhere.example"})
    assert response.status_code == 403
