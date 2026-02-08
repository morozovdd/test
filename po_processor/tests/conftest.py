"""Shared test fixtures for PO processing pipeline tests."""

from __future__ import annotations

import email
import shutil
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from po_processor.config import Settings
from po_processor.models.database import (
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    Supplier,
    SupplierProduct,
)

# Path to PO.png fixture
FIXTURES_DIR = Path(__file__).parent / "fixtures"
TASK_DIR = Path(__file__).parent.parent.parent / "task"
PO_PNG_PATH = TASK_DIR / "PO.png"


@pytest.fixture(scope="session", autouse=True)
def copy_fixtures():
    """Copy test fixtures into the fixtures directory."""
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    if PO_PNG_PATH.exists():
        dest = FIXTURES_DIR / "PO.png"
        if not dest.exists():
            shutil.copy2(PO_PNG_PATH, dest)


@pytest.fixture
def settings():
    """Test settings with default values."""
    return Settings()


@pytest.fixture
def sample_products() -> list[Product]:
    """Seed products matching the Supabase schema."""
    return [
        Product(id=1, sku="SKU-1", title="PRODUCT ONE | GLOBAL VERSION"),
        Product(id=2, sku="SKU-2", title="PRODUCT TWO with Vitamin A, B, C"),
        Product(id=3, sku="SKU-3", title="-"),
        Product(id=4, sku="SKU-4", title="(Test) Internal test for v2 of SKU-2"),
        Product(id=5, sku="SKU-1-3", title="PRODUCT ONE | GLOBAL VERSION updated v3"),
    ]


@pytest.fixture
def sample_suppliers() -> list[Supplier]:
    return [
        Supplier(id=1, name="Big Supplier", email="big@supplier.com"),
        Supplier(id=2, name="Small Supplier", email="small@supplier.com"),
        Supplier(id=3, name="Domain Supplier", email="sales@domainsupplier.com"),
    ]


@pytest.fixture
def sample_purchase_orders() -> list[PurchaseOrder]:
    return [
        PurchaseOrder(id=1, reference_num="PO-12", supplier_id=1, delivery_date="2026-01-15"),
        PurchaseOrder(id=2, reference_num="PO-22", supplier_id=1, delivery_date="2026-01-15"),
        PurchaseOrder(id=3, reference_num="PO-35", supplier_id=2, delivery_date="2026-01-15"),
    ]


@pytest.fixture
def sample_po_lines() -> list[PurchaseOrderLine]:
    return [
        PurchaseOrderLine(id=1, purchase_order_id=1, product_id=1, quantity=10000, delivery_date="2026-01-15"),
        PurchaseOrderLine(id=2, purchase_order_id=1, product_id=2, quantity=200, delivery_date="2026-01-15"),
        PurchaseOrderLine(id=3, purchase_order_id=1, product_id=3, quantity=300, delivery_date="2026-01-15"),
        PurchaseOrderLine(id=4, purchase_order_id=1, product_id=5, quantity=15000, delivery_date="2026-01-15"),
        PurchaseOrderLine(id=5, purchase_order_id=2, product_id=1, quantity=1, delivery_date="2026-01-15"),
        PurchaseOrderLine(id=6, purchase_order_id=2, product_id=5, quantity=1, delivery_date="2026-01-15"),
        PurchaseOrderLine(id=7, purchase_order_id=3, product_id=1, quantity=1000, delivery_date="2026-01-15"),
    ]


@pytest.fixture
def sample_supplier_products() -> list[SupplierProduct]:
    return [
        SupplierProduct(supplier_id=1, product_id=1, supplier_sku=None, price_per_unit=1.0),
        SupplierProduct(supplier_id=1, product_id=2, supplier_sku=None, price_per_unit=1.0),
        SupplierProduct(supplier_id=1, product_id=3, supplier_sku=None, price_per_unit=1.0),
        SupplierProduct(supplier_id=1, product_id=4, supplier_sku="VENDOR-ALPHA-004", price_per_unit=1.5),
        SupplierProduct(supplier_id=1, product_id=5, supplier_sku="SKU13", price_per_unit=2.0),
        SupplierProduct(supplier_id=2, product_id=1, supplier_sku=None, price_per_unit=1.0),
    ]


@pytest.fixture
def mock_db(
    sample_products,
    sample_suppliers,
    sample_purchase_orders,
    sample_po_lines,
    sample_supplier_products,
):
    """Mock DBClient with seed data."""
    db = MagicMock()

    db.get_all_products.return_value = sample_products
    db.get_all_suppliers.return_value = sample_suppliers
    db.get_all_supplier_products.return_value = sample_supplier_products

    def get_product_by_sku(sku):
        for p in sample_products:
            if p.sku == sku:
                return p
        return None

    db.get_product_by_sku.side_effect = get_product_by_sku

    def get_supplier_by_email(e):
        for s in sample_suppliers:
            if s.email == e:
                return s
        return None

    db.get_supplier_by_email.side_effect = get_supplier_by_email

    def get_po_by_reference(ref):
        for po in sample_purchase_orders:
            if po.reference_num == ref:
                return po
        return None

    db.get_po_by_reference.side_effect = get_po_by_reference

    def get_po_lines(po_id):
        return [pl for pl in sample_po_lines if pl.purchase_order_id == po_id]

    db.get_po_lines.side_effect = get_po_lines

    def get_supplier_products(supplier_id):
        return [sp for sp in sample_supplier_products if sp.supplier_id == supplier_id]

    db.get_supplier_products.side_effect = get_supplier_products

    db.upsert_supplier_product = MagicMock(return_value=None)

    return db


EMAIL_BODY = """\
Hey there,
Please see attached scanned purchase order.
Important note: we had to push back the eta for SKU-1-3 even further back to 02/01/2027."""


def create_sample_eml(
    output_path: Path,
    sender: str = "Big Supplier <big@supplier.com>",
    subject: str = "Purchase Order - PO-12",
    body: str = EMAIL_BODY,
    attachment_path: Path | None = None,
) -> Path:
    """Create a sample .eml file for testing."""
    msg = MIMEMultipart()
    msg["From"] = sender
    msg["To"] = "orders@ourcompany.com"
    msg["Subject"] = subject

    # Add body
    msg.attach(MIMEText(body, "plain"))

    # Add attachment
    att_path = attachment_path or PO_PNG_PATH
    if att_path.exists():
        with open(att_path, "rb") as f:
            att_data = f.read()

        attachment = MIMEBase("image", "png")
        attachment.set_payload(att_data)
        email.encoders.encode_base64(attachment)
        attachment.add_header(
            "Content-Disposition",
            "attachment",
            filename=att_path.name,
        )
        msg.attach(attachment)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        f.write(msg.as_string())

    return output_path


@pytest.fixture
def sample_eml(tmp_path) -> Path:
    """Create and return path to a sample .eml file."""
    return create_sample_eml(tmp_path / "sample.eml")
