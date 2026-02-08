"""Edge-case scenario catalog for stress testing the PO pipeline.

Each scenario is a self-contained definition of an email + PO document
that exercises specific edge cases in entity resolution and validation.

Built against DB seed data:
  Products: SKU-1, SKU-2, SKU-3, SKU-4, SKU-1-3
  Suppliers: Big Supplier (big@supplier.com), Small Supplier (small@supplier.com), Domain Supplier (sales@domainsupplier.com)
  POs: PO-12 (supplier 1), PO-22 (supplier 1), PO-35 (supplier 2)
  PO-12 lines: SKU-1 qty=10000, SKU-2 qty=200, SKU-3 qty=300, SKU-1-3 qty=15000
  Supplier SKU aliases: SKU13 → SKU-1-3 (Big Supplier), VENDOR-ALPHA-004 → SKU-4 (Big Supplier)
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field


@dataclass
class ScenarioLineItem:
    sku_raw: str
    title: str | None = None
    quantity: int | None = None
    delivery_date: str | None = None  # YYYY-MM-DD
    total_price: float | None = None
    unit_of_measure: str | None = None
    confidence: float = 0.95


@dataclass
class ScenarioOverride:
    target_sku: str
    field: str  # "delivery_date" or "quantity"
    new_value: str
    original_text: str


@dataclass
class Scenario:
    id: str
    name: str
    description: str
    sender: str
    subject: str
    body: str
    po_reference: str  # raw, e.g. "12"
    line_items: list[ScenarioLineItem]
    overrides: list[ScenarioOverride] = field(default_factory=list)
    sales_order_number: str | None = None
    external_reference: str | None = None
    terms: str | None = "DAP"
    currency: str | None = None
    document_format: str = "png"  # "png", "pdf", "docx"
    expected_categories: list[str] = field(default_factory=list)


def _build_scenarios(rng: random.Random) -> list[Scenario]:
    """Build the full 18-scenario catalog with minor randomization."""

    def _jitter_qty(base: int, pct: float = 0.0) -> int:
        if pct == 0.0:
            return base
        delta = int(base * pct * (rng.random() * 2 - 1))
        return max(1, base + delta)

    scenarios: list[Scenario] = []

    # ── sc01: Happy path ─────────────────────────────────────
    scenarios.append(Scenario(
        id="sc01_happy_path",
        name="Happy Path",
        description="All exact SKUs, quantities match DB, future dates. No warnings expected.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Hi, please see attached purchase order PO-12.",
        po_reference="12",
        sales_order_number="SO-C-100",
        external_reference="43100",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE | GLOBAL VERSION", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO with Vitamin A, B, C", quantity=200, delivery_date="2027-06-15", total_price=200.00),
            ScenarioLineItem(sku_raw="SKU-3", title="-", quantity=300, delivery_date="2027-06-15", total_price=300.00),
            ScenarioLineItem(sku_raw="SKU-1-3", title="PRODUCT ONE | GLOBAL VERSION updated v3", quantity=15000, delivery_date="2027-06-15", total_price=30000.00),
        ],
        expected_categories=[],
    ))

    # ── sc02: SKU alias ──────────────────────────────────────
    scenarios.append(Scenario(
        id="sc02_sku_alias",
        name="SKU Alias (supplier_sku)",
        description="SKU-13 → SKU-1-3 via supplier_sku normalization.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Please see attached PO.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-13", title="PRODUCT ONE v3", quantity=15000, delivery_date="2027-06-15", total_price=30000.00),
        ],
        expected_categories=["sku_alias_resolved"],
    ))

    # ── sc03: Unknown SKU ────────────────────────────────────
    scenarios.append(Scenario(
        id="sc03_unknown_sku",
        name="Unknown SKU",
        description="SKU-99 does not exist in the catalog.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO with new product SKU-99.",
        po_reference="12",
        document_format="pdf",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-99", title="MYSTERY PRODUCT XYZ", quantity=500, delivery_date="2027-06-15", total_price=5000.00),
        ],
        expected_categories=["unknown_sku"],
    ))

    # ── sc04: Multiple unknown SKUs ──────────────────────────
    scenarios.append(Scenario(
        id="sc04_multi_unknown_sku",
        name="Multiple Unknown SKUs",
        description="SKU-99 and SKU-88 — both unresolvable.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="See attached PO with two new products.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-99", title="UNKNOWN ALPHA", quantity=100, delivery_date="2027-06-15", total_price=1000.00),
            ScenarioLineItem(sku_raw="SKU-88", title="UNKNOWN BETA", quantity=200, delivery_date="2027-06-15", total_price=2000.00),
        ],
        expected_categories=["unknown_sku"],
    ))

    # ── sc05: Email date override ────────────────────────────
    scenarios.append(Scenario(
        id="sc05_email_date_override",
        name="Email Date Override",
        description="Email body overrides SKU-1-3 delivery date to 2027-02-01.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Hi, please see attached PO.\nImportant: we had to push back the eta for SKU-1-3 to 02/01/2027.",
        po_reference="12",
        document_format="docx",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-1-3", title="PRODUCT ONE v3", quantity=15000, delivery_date="2027-06-15", total_price=30000.00),
        ],
        overrides=[
            ScenarioOverride(
                target_sku="SKU-1-3",
                field="delivery_date",
                new_value="2027-02-01",
                original_text="push back the eta for SKU-1-3 to 02/01/2027",
            ),
        ],
        expected_categories=["email_override_applied"],
    ))

    # ── sc06: Email qty override ─────────────────────────────
    scenarios.append(Scenario(
        id="sc06_email_qty_override",
        name="Email Quantity Override",
        description="Email body overrides SKU-1 quantity to 12000.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO. Note: quantity for SKU-1 should be 12000 instead of what's on the PO.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=200, delivery_date="2027-06-15", total_price=200.00),
        ],
        overrides=[
            ScenarioOverride(
                target_sku="SKU-1",
                field="quantity",
                new_value="12000",
                original_text="quantity for SKU-1 should be 12000",
            ),
        ],
        expected_categories=["email_override_applied"],
    ))

    # ── sc07: Multi override ─────────────────────────────────
    scenarios.append(Scenario(
        id="sc07_multi_override",
        name="Multiple Overrides",
        description="Two overrides: SKU-1 qty + SKU-1-3 date.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO. Changes: SKU-1 qty is now 11000. SKU-1-3 delivery pushed to 2027-03-01.",
        po_reference="12",
        document_format="pdf",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-1-3", title="PRODUCT ONE v3", quantity=15000, delivery_date="2027-06-15", total_price=30000.00),
        ],
        overrides=[
            ScenarioOverride(target_sku="SKU-1", field="quantity", new_value="11000", original_text="SKU-1 qty is now 11000"),
            ScenarioOverride(target_sku="SKU-1-3", field="delivery_date", new_value="2027-03-01", original_text="SKU-1-3 delivery pushed to 2027-03-01"),
        ],
        expected_categories=["email_override_applied"],
    ))

    # ── sc08: Quantity small change ──────────────────────────
    scenarios.append(Scenario(
        id="sc08_qty_small_change",
        name="Quantity Small Change",
        description="+10% qty change on SKU-2 (220 vs DB 200). WARNING expected.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached revised PO.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=_jitter_qty(220, 0.02), delivery_date="2027-06-15", total_price=220.00),
        ],
        expected_categories=["quantity_mismatch"],
    ))

    # ── sc09: Quantity large change ──────────────────────────
    scenarios.append(Scenario(
        id="sc09_qty_large_change",
        name="Quantity Large Change",
        description="+300% qty change on SKU-2 (800 vs DB 200). WARNING expected.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached revised PO with increased quantities.",
        po_reference="12",
        document_format="pdf",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=800, delivery_date="2027-06-15", total_price=800.00),
        ],
        expected_categories=["quantity_mismatch"],
    ))

    # ── sc10: Quantity extreme ───────────────────────────────
    scenarios.append(Scenario(
        id="sc10_qty_extreme",
        name="Quantity Extreme Change",
        description="250x qty change on SKU-2 (50000 vs DB 200). CRITICAL expected.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Updated PO attached.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=50000, delivery_date="2027-06-15", total_price=50000.00),
        ],
        expected_categories=["quantity_mismatch"],
    ))

    # ── sc11: Date in past ───────────────────────────────────
    scenarios.append(Scenario(
        id="sc11_date_in_past",
        name="Date in Past",
        description="All delivery dates are 2024-01-01 — in the past.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Please see attached PO.",
        po_reference="12",
        document_format="docx",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2024-01-01", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=200, delivery_date="2024-01-01", total_price=200.00),
        ],
        expected_categories=["date_in_past"],
    ))

    # ── sc12: Missing all dates ──────────────────────────────
    scenarios.append(Scenario(
        id="sc12_missing_all_dates",
        name="Missing All Dates",
        description="delivery_date=None for every line.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO, dates TBD.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date=None, total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=200, delivery_date=None, total_price=200.00),
        ],
        expected_categories=["missing_date"],
    ))

    # ── sc13: Missing all prices ─────────────────────────────
    scenarios.append(Scenario(
        id="sc13_missing_all_prices",
        name="Missing All Prices",
        description="total_price=None for every line.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO, prices to be confirmed.",
        po_reference="12",
        document_format="pdf",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=None),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=200, delivery_date="2027-06-15", total_price=None),
        ],
        expected_categories=["missing_price"],
    ))

    # ── sc14: Missing titles ─────────────────────────────────
    scenarios.append(Scenario(
        id="sc14_missing_titles",
        name="Missing Titles",
        description="title=None for all lines. Tests null title handling.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="See PO attached.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title=None, quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-2", title=None, quantity=200, delivery_date="2027-06-15", total_price=200.00),
        ],
        expected_categories=[],
    ))

    # ── sc15: Unknown sender ─────────────────────────────────
    scenarios.append(Scenario(
        id="sc15_unknown_sender",
        name="Unknown Sender",
        description="unknown@random.com — not in supplier DB.",
        sender="Unknown Corp <unknown@random.com>",
        subject="Purchase Order - PO-12",
        body="Here is our purchase order.",
        po_reference="12",
        document_format="pdf",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
        ],
        expected_categories=["unknown_supplier"],
    ))

    # ── sc16: New PO line ────────────────────────────────────
    scenarios.append(Scenario(
        id="sc16_new_po_line",
        name="New PO Line",
        description="SKU-4 not in PO-12 existing lines — new addition.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached updated PO with new product added.",
        po_reference="12",
        document_format="docx",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="SKU-4", title="(Test) Internal test for v2 of SKU-2", quantity=500, delivery_date="2027-06-15", total_price=500.00),
        ],
        expected_categories=["new_po_line"],
    ))

    # ── sc17: Different PO (Small Supplier) ──────────────────
    scenarios.append(Scenario(
        id="sc17_different_po",
        name="Different PO (Small Supplier)",
        description="PO-35 from Small Supplier — tests cross-PO resolution.",
        sender="Small Supplier <small@supplier.com>",
        subject="Purchase Order - PO-35",
        body="Attached PO-35.",
        po_reference="35",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=1000, delivery_date="2027-06-15", total_price=1000.00),
        ],
        expected_categories=[],
    ))

    # ── sc18: Kitchen sink ───────────────────────────────────
    scenarios.append(Scenario(
        id="sc18_kitchen_sink",
        name="Kitchen Sink",
        description="Combines: SKU alias + unknown SKU + override + past date + missing price + new PO line.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO. Note: SKU-1-3 delivery changed to 2027-04-01.",
        po_reference="12",
        document_format="pdf",
        line_items=[
            # SKU alias: SKU-13 → SKU-1-3
            ScenarioLineItem(sku_raw="SKU-13", title="PRODUCT ONE v3", quantity=15000, delivery_date="2024-01-01", total_price=None, confidence=0.9),
            # Unknown SKU
            ScenarioLineItem(sku_raw="SKU-99", title="MYSTERY PRODUCT", quantity=100, delivery_date="2027-06-15", total_price=1000.00),
            # Exact match, past date
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=200, delivery_date="2024-01-01", total_price=200.00),
            # New PO line
            ScenarioLineItem(sku_raw="SKU-4", title="Test product v2", quantity=50, delivery_date="2027-06-15", total_price=None),
        ],
        overrides=[
            ScenarioOverride(
                target_sku="SKU-1-3",
                field="delivery_date",
                new_value="2027-04-01",
                original_text="SKU-1-3 delivery changed to 2027-04-01",
            ),
        ],
        expected_categories=[
            "sku_alias_resolved",
            "unknown_sku",
            "date_in_past",
            "missing_price",
            "new_po_line",
            "email_override_applied",
        ],
    ))

    # ── sc19: Zero-overlap SKU (supplier_sku alias) ────────
    scenarios.append(Scenario(
        id="sc19_zero_overlap_sku",
        name="Zero-Overlap SKU",
        description="Supplier uses 'VENDOR-ALPHA-004' for SKU-4, zero lexical overlap, resolved via supplier_sku mapping.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached revised PO.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="VENDOR-ALPHA-004", title="Internal test product v2", quantity=500, delivery_date="2027-06-15", total_price=500.00),
        ],
        expected_categories=["sku_alias_resolved"],
    ))

    # ── sc20: Supplier domain match ──────────────────────────
    scenarios.append(Scenario(
        id="sc20_supplier_domain_match",
        name="Supplier Domain Match",
        description="Sender 'logistics@domainsupplier.com' resolved by domain fallback (not exact email match).",
        sender="Logistics Dept <logistics@domainsupplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO from logistics department.",
        po_reference="12",
        document_format="pdf",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
        ],
        expected_categories=["supplier_domain_match"],
    ))

    # ── sc21: UOM present with mismatch ──────────────────────
    scenarios.append(Scenario(
        id="sc21_uom_present",
        name="UOM Present (Mixed)",
        description="Lines with mixed UOMs ('pcs' + 'kg'), triggers uom_mismatch WARNING.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO with mixed units.",
        po_reference="12",
        currency="USD",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00, unit_of_measure="pcs"),
            ScenarioLineItem(sku_raw="SKU-2", title="PRODUCT TWO", quantity=200, delivery_date="2027-06-15", total_price=200.00, unit_of_measure="kg"),
        ],
        expected_categories=["uom_mismatch"],
    ))

    # ── sc22: Embedding resolution ───────────────────────────
    # In mock mode (no real embedding model), PROD-ONE-GLOBAL will be UNRESOLVED.
    # Embedding resolution is tested in unit tests with mocked cache.
    # In real mode with embeddings, it resolves via similarity to SKU-1.
    scenarios.append(Scenario(
        id="sc22_embedding_resolution",
        name="Embedding Resolution",
        description="SKU 'PROD-ONE-GLOBAL' with title 'Product One Global Version' — no exact/supplier/fuzzy match, tests embedding similarity step.",
        sender="Big Supplier <big@supplier.com>",
        subject="Purchase Order - PO-12",
        body="Attached PO with alternate product names.",
        po_reference="12",
        document_format="png",
        line_items=[
            ScenarioLineItem(sku_raw="SKU-1", title="PRODUCT ONE", quantity=10000, delivery_date="2027-06-15", total_price=10000.00),
            ScenarioLineItem(sku_raw="PROD-ONE-GLOBAL", title="Product One Global Version", quantity=500, delivery_date="2027-06-15", total_price=500.00),
        ],
        expected_categories=["unknown_sku"],
    ))

    return scenarios


def get_scenarios(seed: int = 42) -> list[Scenario]:
    """Return the full scenario catalog with reproducible randomization."""
    rng = random.Random(seed)
    return _build_scenarios(rng)
