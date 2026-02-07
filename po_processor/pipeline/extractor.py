"""Gemini multimodal extraction — single call to extract PO data from email + attachment."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from google import genai
from google.genai import types
from PIL import Image

from po_processor.config import Settings
from po_processor.exceptions import ExtractionError, GeminiAPIError
from po_processor.models.extraction import ExtractionResult
from po_processor.pipeline.format_router import ProcessedAttachment
from po_processor.prompts.extraction import build_extraction_prompt

try:
    from langfuse import observe
except Exception:
    def observe(**_kw):  # type: ignore[misc]
        def _id(fn): return fn
        return _id

logger = logging.getLogger(__name__)


def _build_contents(
    email_body: str,
    attachments: list[ProcessedAttachment],
) -> list:
    """Build the multimodal contents list for Gemini API."""
    contents: list = []

    # Add the text prompt with email body
    prompt_text = build_extraction_prompt(email_body)
    contents.append(prompt_text)

    # Add each attachment
    for att in attachments:
        if att.content_type.startswith("image/"):
            img = Image.open(att.file_path)
            contents.append(img)
            logger.info("Added image attachment: %s", att.original_filename)

        elif att.content_type == "application/pdf":
            # Upload PDF as bytes with MIME type
            pdf_bytes = att.file_path.read_bytes()
            contents.append(
                types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
            )
            logger.info("Added PDF attachment: %s", att.original_filename)

        elif att.content_type == "text/markdown":
            # Converted DOCX/PPTX — include as text
            md_text = att.file_path.read_text()
            contents.append(
                f"\n\n## Converted Document Content ({att.original_filename}):\n\n{md_text}"
            )
            logger.info("Added converted markdown: %s", att.original_filename)

        else:
            logger.warning("Skipping unsupported content type: %s", att.content_type)

    return contents


@observe(name="gemini_extraction")
def extract(
    client: genai.Client,
    settings: Settings,
    email_body: str,
    attachments: list[ProcessedAttachment],
) -> ExtractionResult:
    """Run Gemini multimodal extraction on email body + PO attachments.

    Returns a structured ExtractionResult with header, line items, and email overrides.
    """
    if not attachments:
        raise ExtractionError("No attachments to process")

    contents = _build_contents(email_body, attachments)

    last_error: Exception | None = None
    for attempt in range(settings.gemini_max_retries):
        try:
            logger.info(
                "Gemini extraction call (attempt %d/%d, model=%s)",
                attempt + 1,
                settings.gemini_max_retries,
                settings.gemini_model,
            )

            response = client.models.generate_content(
                model=settings.gemini_model,
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ExtractionResult,
                    temperature=0.0,
                ),
            )

            result = ExtractionResult.model_validate_json(response.text)
            logger.info(
                "Extraction successful: %d line items, %d overrides",
                len(result.line_items),
                len(result.email_overrides),
            )
            return result

        except Exception as e:
            last_error = e
            error_str = str(e)

            # Don't retry on auth/bad request errors
            if any(code in error_str for code in ["400", "403", "404"]):
                raise GeminiAPIError(
                    f"Gemini API non-retryable error: {e}",
                    status_code=400,
                ) from e

            if attempt < settings.gemini_max_retries - 1:
                delay = settings.gemini_retry_base_delay * (2**attempt)
                logger.warning(
                    "Gemini call failed (attempt %d), retrying in %.1fs: %s",
                    attempt + 1,
                    delay,
                    e,
                )
                time.sleep(delay)

    raise GeminiAPIError(
        f"Gemini extraction failed after {settings.gemini_max_retries} attempts: {last_error}"
    ) from last_error
