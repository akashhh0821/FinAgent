"""Data shapes shared by extraction, matching and the API."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str
    quantity: float
    unit_price: float
    amount: float


class Invoice(BaseModel):
    """Fields are optional so a missing value stays missing instead of being guessed."""
    vendor_name: str | None = None
    vendor_gstin: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    po_number: str | None = None
    currency: str | None = None
    line_items: list[LineItem] = Field(default_factory=list)
    subtotal: float | None = None
    tax: float | None = None
    total: float | None = None


class POLine(BaseModel):
    description: str
    quantity: float = Field(gt=0)
    unit_price: float = Field(ge=0)


class PurchaseOrder(BaseModel):
    po_number: str
    vendor_name: str
    currency: str = "INR"
    lines: list[POLine] = Field(min_length=1)


class ReceiptLine(BaseModel):
    description: str
    quantity: float = Field(ge=0)


class GoodsReceipt(BaseModel):
    grn_number: str
    po_number: str
    lines: list[ReceiptLine] = Field(min_length=1)


class Issue(BaseModel):
    code: str
    severity: Literal["error", "warning"]
    message: str


class Review(BaseModel):
    reviewer: str = Field(min_length=1)
    note: str = ""


class ManualMatch(BaseModel):
    invoice_id: int
    reviewer: str = Field(min_length=1)
