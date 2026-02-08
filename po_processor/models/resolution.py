"""Pydantic models for entity resolution results."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class MatchType(str, Enum):
    EXACT = "exact"
    SUPPLIER_SKU = "supplier_sku"
    FUZZY_NORMALIZED = "fuzzy_normalized"
    EMBEDDING = "embedding"
    GEMINI_SEMANTIC = "gemini_semantic"
    UNRESOLVED = "unresolved"


class ResolvedSKU(BaseModel):
    raw_sku: str = Field(..., description="Original SKU from extraction")
    resolved_product_id: int | None = Field(
        None, description="Matched product.id or None"
    )
    resolved_product_sku: str | None = Field(
        None, description="Matched product.sku or None"
    )
    match_type: MatchType = Field(..., description="How the match was found")
    match_confidence: float = Field(
        ..., ge=0.0, le=1.0, description="Match confidence"
    )
    match_explanation: str = Field(..., description="Human-readable match explanation")


class ResolvedSupplier(BaseModel):
    sender_email: str = Field(..., description="Email sender address")
    resolved_supplier_id: int | None = None
    resolved_supplier_name: str | None = None
    match_confidence: float = 1.0
    match_type: str = "exact"


class ResolvedPurchaseOrder(BaseModel):
    raw_reference: str = Field(
        ..., description="Raw reference from PO, e.g. '12'"
    )
    resolved_reference: str = Field(
        ..., description="Normalized reference, e.g. 'PO-12'"
    )
    resolved_po_id: int | None = None
    match_confidence: float = 1.0


class EntityResolutionResult(BaseModel):
    supplier: ResolvedSupplier
    purchase_order: ResolvedPurchaseOrder
    skus: list[ResolvedSKU]
