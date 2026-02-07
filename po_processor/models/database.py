"""Pydantic models mirroring Supabase database tables."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel


class Product(BaseModel):
    id: int
    sku: str
    title: str


class Supplier(BaseModel):
    id: int
    name: str
    email: str


class PurchaseOrder(BaseModel):
    id: int
    reference_num: str
    supplier_id: int
    delivery_date: date | None = None


class PurchaseOrderLine(BaseModel):
    id: int
    purchase_order_id: int
    product_id: int
    quantity: int
    delivery_date: date | None = None


class SupplierProduct(BaseModel):
    supplier_id: int
    product_id: int
    supplier_sku: str | None = None
    price_per_unit: float
