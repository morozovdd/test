"""Convert Scenario objects directly to ExtractionResult (bypass Gemini).

Also provides a minimal ParsedEmail builder for the orchestrator
(it needs sender_email for supplier resolution).
"""

from __future__ import annotations

import re

from po_processor.models.extraction import (
    EmailOverride,
    ExtractedLineItem,
    ExtractedPOHeader,
    ExtractionResult,
)
from po_processor.pipeline.email_parser import ParsedEmail
from po_processor.stress.scenarios import Scenario


def _extract_email_address(sender: str) -> str:
    """Extract bare email from 'Name <email@example.com>'."""
    match = re.search(r"<(.+?)>", sender)
    return match.group(1).lower() if match else sender.strip().lower()


def scenario_to_extraction(scenario: Scenario) -> ExtractionResult:
    """Map a Scenario to an ExtractionResult (what Gemini would return)."""
    header = ExtractedPOHeader(
        sales_order_number=scenario.sales_order_number,
        purchasing_reference=scenario.po_reference,
        external_reference=scenario.external_reference,
        terms=scenario.terms,
        currency=scenario.currency,
    )

    line_items = [
        ExtractedLineItem(
            line_number=i + 1,
            sku_raw=item.sku_raw,
            title=item.title,
            quantity=item.quantity,
            delivery_date=item.delivery_date,
            total_price=item.total_price,
            unit_of_measure=item.unit_of_measure,
            confidence=item.confidence,
        )
        for i, item in enumerate(scenario.line_items)
    ]

    email_overrides = [
        EmailOverride(
            target_sku=ov.target_sku,
            field=ov.field,
            new_value=ov.new_value,
            original_text=ov.original_text,
        )
        for ov in scenario.overrides
    ]

    return ExtractionResult(
        header=header,
        line_items=line_items,
        email_overrides=email_overrides,
    )


def scenario_to_parsed_email(scenario: Scenario) -> ParsedEmail:
    """Build a minimal ParsedEmail from a Scenario (no attachments)."""
    return ParsedEmail(
        sender=scenario.sender,
        sender_email=_extract_email_address(scenario.sender),
        subject=scenario.subject,
        body=scenario.body,
        attachments=[],
    )
