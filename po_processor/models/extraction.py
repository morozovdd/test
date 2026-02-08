"""Pydantic models for Gemini extraction output."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ExtractedPOHeader(BaseModel):
    sales_order_number: str | None = Field(
        None, description="Sales order number, e.g. 'SO-C-123'"
    )
    purchasing_reference: str | None = Field(
        None, description="Raw purchasing reference number, e.g. '12'"
    )
    external_reference: str | None = Field(
        None, description="External purchasing reference, e.g. '43123'"
    )
    terms: str | None = Field(None, description="Delivery/payment terms, e.g. 'DAP'")
    currency: str | None = Field(
        None, description="Currency code, e.g. 'USD', 'EUR', 'GBP'"
    )


class ExtractedLineItem(BaseModel):
    line_number: int = Field(..., description="1-based row position in the PO table")
    sku_raw: str = Field(..., description="SKU exactly as printed, e.g. 'SKU-13'")
    title: str | None = Field(None, description="Product title, null if cell is empty")
    quantity: int | None = Field(None, description="Quantity, null if cell is empty")
    delivery_date: str | None = Field(
        None, description="Delivery date as YYYY-MM-DD, null if empty"
    )
    total_price: float | None = Field(
        None, description="Total price, null if empty or '-'"
    )
    unit_of_measure: str | None = Field(
        None, description="Unit of measure, e.g. 'pcs', 'kg', 'liters'"
    )
    confidence: float = Field(
        ..., ge=0.0, le=1.0, description="Extraction confidence 0.0-1.0"
    )


class EmailOverride(BaseModel):
    target_sku: str = Field(
        ..., description="SKU as mentioned in email body, e.g. 'SKU-1-3'"
    )
    field: str = Field(..., description="Field being overridden, e.g. 'delivery_date'")
    new_value: str = Field(..., description="New value from email, e.g. '2027-02-01'")
    original_text: str = Field(
        ..., description="Exact quote from email body that contains the override"
    )


class ExtractionResult(BaseModel):
    header: ExtractedPOHeader
    line_items: list[ExtractedLineItem]
    email_overrides: list[EmailOverride]
