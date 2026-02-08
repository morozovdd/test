"""Pydantic models for validation and review output."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class ReviewSeverity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class ReviewItem(BaseModel):
    severity: ReviewSeverity
    category: str = Field(
        ...,
        description="Category like 'quantity_mismatch', 'unknown_sku', 'date_in_past', etc.",
    )
    description: str
    line_number: int | None = None
    raw_sku: str | None = None
    suggested_action: str | None = None


class ValidatedLineItem(BaseModel):
    line_number: int
    raw_sku: str
    resolved_product_id: int | None = None
    resolved_product_sku: str | None = None
    quantity: int | None = None
    delivery_date: str | None = None
    total_price: float | None = None
    title: str | None = None
    unit_of_measure: str | None = None
    ready_for_db: bool = False
    review_items: list[ReviewItem] = Field(default_factory=list)


class ValidationResult(BaseModel):
    purchase_order_id: int | None = None
    supplier_id: int | None = None
    po_reference: str | None = None
    validated_lines: list[ValidatedLineItem] = Field(default_factory=list)
    review_items: list[ReviewItem] = Field(default_factory=list)
    summary: str = ""
    lines_ready: int = 0
    lines_need_review: int = 0
