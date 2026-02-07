"""Attachment format routing and conversion.

Routes attachments by MIME type:
- Images (PNG, JPEG, etc.) → pass through as-is
- PDFs → pass through as-is
- DOCX/PPTX → convert via Docling → export as images
"""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path

from po_processor.exceptions import FormatConversionError
from po_processor.pipeline.email_parser import Attachment

logger = logging.getLogger(__name__)

# MIME types that Gemini can process directly
IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/gif",
    "image/webp",
    "image/bmp",
    "image/tiff",
}
PDF_TYPES = {"application/pdf"}
DOCX_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/msword",
}
PPTX_TYPES = {
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.ms-powerpoint",
}
CONVERTIBLE_TYPES = DOCX_TYPES | PPTX_TYPES


@dataclass
class ProcessedAttachment:
    """An attachment ready for Gemini processing."""
    original_filename: str
    content_type: str
    file_path: Path
    was_converted: bool = False


def _save_to_temp(data: bytes, suffix: str) -> Path:
    """Save bytes to a temporary file and return the path."""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.write(data)
    tmp.close()
    return Path(tmp.name)


def _convert_with_docling(file_path: Path) -> list[Path]:
    """Convert DOCX/PPTX to images using Docling."""
    try:
        from docling.document_converter import DocumentConverter

        converter = DocumentConverter()
        result = converter.convert(str(file_path))
        doc = result.document

        # Export pages as images
        image_paths: list[Path] = []
        tmp_dir = Path(tempfile.mkdtemp(prefix="docling_"))

        # Try to export as markdown first, then we can pass text to Gemini
        md_path = tmp_dir / "converted.md"
        md_content = doc.export_to_markdown()
        md_path.write_text(md_content)
        logger.info("Docling converted %s to markdown (%d chars)", file_path.name, len(md_content))

        # Return markdown path - Gemini can process this as text
        image_paths.append(md_path)
        return image_paths

    except ImportError:
        raise FormatConversionError(
            "Docling is required for DOCX/PPTX conversion. Install with: pip install docling"
        )
    except Exception as e:
        raise FormatConversionError(
            f"Docling conversion failed for {file_path.name}: {e}"
        ) from e


def route_attachments(
    attachments: list[Attachment],
) -> list[ProcessedAttachment]:
    """Route each attachment to the appropriate handler and return processed results."""
    processed: list[ProcessedAttachment] = []

    for att in attachments:
        ct = att.content_type.lower()
        logger.info("Routing attachment: %s (type=%s)", att.filename, ct)

        if ct in IMAGE_TYPES:
            suffix = "." + ct.split("/")[-1]
            if suffix == ".jpeg":
                suffix = ".jpg"
            path = _save_to_temp(att.data, suffix)
            processed.append(
                ProcessedAttachment(
                    original_filename=att.filename,
                    content_type=ct,
                    file_path=path,
                )
            )

        elif ct in PDF_TYPES:
            path = _save_to_temp(att.data, ".pdf")
            processed.append(
                ProcessedAttachment(
                    original_filename=att.filename,
                    content_type=ct,
                    file_path=path,
                )
            )

        elif ct in CONVERTIBLE_TYPES:
            ext = ".docx" if ct in DOCX_TYPES else ".pptx"
            src_path = _save_to_temp(att.data, ext)
            converted_paths = _convert_with_docling(src_path)
            for cp in converted_paths:
                processed.append(
                    ProcessedAttachment(
                        original_filename=att.filename,
                        content_type="text/markdown" if cp.suffix == ".md" else ct,
                        file_path=cp,
                        was_converted=True,
                    )
                )

        else:
            logger.warning(
                "Unsupported attachment type %s for %s — skipping",
                ct,
                att.filename,
            )

    logger.info("Routed %d attachments → %d processed files", len(attachments), len(processed))
    return processed
