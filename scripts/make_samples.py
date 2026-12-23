"""Regenerate the demo data in sample_data/."""
import json
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parent.parent / "sample_data"

POS = [
    {"po_number": "PO-1001", "vendor_name": "Sharma Office Supplies Pvt Ltd", "currency": "INR",
     "lines": [{"description": "A4 Paper Ream", "quantity": 100, "unit_price": 250},
               {"description": "Ink Cartridge", "quantity": 20, "unit_price": 900}]},
    {"po_number": "PO-1002", "vendor_name": "Nimbus Cloud Services", "currency": "INR",
     "lines": [{"description": "Managed Hosting Month", "quantity": 3, "unit_price": 15000}]},
    {"po_number": "PO-1003", "vendor_name": "Kaveri Furniture Works", "currency": "INR",
     "lines": [{"description": "Ergonomic Chair", "quantity": 10, "unit_price": 6500}]},
]
GRNS = [
    {"grn_number": "GRN-501", "po_number": "PO-1001",
     "lines": [{"description": "A4 Paper Ream", "quantity": 100},
               {"description": "Ink Cartridge", "quantity": 20}]},
    {"grn_number": "GRN-502", "po_number": "PO-1002",
     "lines": [{"description": "Managed Hosting Month", "quantity": 1}]},
    {"grn_number": "GRN-503", "po_number": "PO-1003",
     "lines": [{"description": "Ergonomic Chair", "quantity": 6}]},
]


def invoice(vendor, number, date, po, lines):
    subtotal = sum(q * p for _, q, p in lines)
    tax = round(subtotal * 0.18, 2)
    return "\n".join([
        "TAX INVOICE", f"Vendor: {vendor}", f"Invoice Number: {number}", f"Invoice Date: {date}",
        f"PO Number: {po}", "Currency: INR", "", "Description | Qty | Unit Price | Amount",
        *[f"{d} | {q} | {p:.2f} | {q * p:.2f}" for d, q, p in lines],
        "", f"Subtotal: {subtotal:.2f}", f"Tax: {tax:.2f}", f"Total: {subtotal + tax:.2f}"])


INVOICES = {
    # clean -> auto-approved, then paid by the bank statement
    "01_sharma_clean": invoice("Sharma Office Supplies Pvt Ltd", "SOS-2291", "2026-12-02", "PO-1001",
                               [("A4 Paper Ream", 100, 250), ("Ink Cartridge", 20, 900)]),
    "02_nimbus_clean": invoice("Nimbus Cloud Services", "NCS-884", "2026-12-05", "PO-1002",
                               [("Managed Hosting Month", 1, 15000)]),
    # bills 10 chairs at a higher price; only 6 were received
    "03_kaveri_variance": invoice("Kaveri Furniture Works", "KFW-77", "2026-12-08", "PO-1003",
                                  [("Ergonomic Chair", 10, 7000)]),
    # same invoice number sent again with a different date
    "04_sharma_duplicate": invoice("Sharma Office Supplies Pvt Ltd", "SOS-2291", "2026-12-10", "PO-1001",
                                   [("A4 Paper Ream", 100, 250), ("Ink Cartridge", 20, 900)]),
}

BANK = """date,description,amount,reference
2026-12-12,NEFT Sharma Office Supplies,-50740.00,SOS-2291
2026-12-15,IMPS Nimbus Cloud Services,-17700.00,UTR9912
2026-12-18,Customer receipt,120000.00,RCPT-31
2026-12-20,Bank charges,-590.00,CHG
"""

if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    (OUT / "purchase_orders.json").write_text(json.dumps(POS, indent=2))
    (OUT / "goods_receipts.json").write_text(json.dumps(GRNS, indent=2))
    (OUT / "bank_statement.csv").write_text(BANK)
    for name, text in INVOICES.items():
        pdf = canvas.Canvas(str(OUT / f"{name}.pdf"), pagesize=A4)
        pdf.setFont("Helvetica", 11)
        for i, line in enumerate(text.splitlines()):
            pdf.drawString(60, 780 - i * 18, line)
        pdf.save()
    print(f"Wrote samples to {OUT}")
