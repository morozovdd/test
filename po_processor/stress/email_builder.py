"""Assemble .eml files from Scenario definitions + rendered document attachments."""

from __future__ import annotations

import email.encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from po_processor.stress.scenarios import Scenario

_MIME_TYPES: dict[str, tuple[str, str]] = {
    "png": ("image", "png"),
    "pdf": ("application", "pdf"),
    "docx": ("application", "vnd.openxmlformats-officedocument.wordprocessingml.document"),
}


def build_eml(
    scenario: Scenario,
    attachment_path: Path | None = None,
    output_dir: Path | None = None,
) -> Path:
    """Create a .eml file from a scenario and optional document attachment.

    Args:
        scenario: The scenario definition.
        attachment_path: Path to the rendered document (PNG/PDF/DOCX).
            If None, creates a body-only email (for mock mode).
        output_dir: Directory to write the .eml file. Defaults to a temp location.

    Returns:
        Path to the written .eml file.
    """
    msg = MIMEMultipart()
    msg["From"] = scenario.sender
    msg["To"] = "orders@ourcompany.com"
    msg["Subject"] = scenario.subject

    msg.attach(MIMEText(scenario.body, "plain"))

    if attachment_path and attachment_path.exists():
        fmt = scenario.document_format
        maintype, subtype = _MIME_TYPES.get(fmt, ("application", "octet-stream"))

        att = MIMEBase(maintype, subtype)
        att.set_payload(attachment_path.read_bytes())
        email.encoders.encode_base64(att)
        att.add_header(
            "Content-Disposition",
            "attachment",
            filename=attachment_path.name,
        )
        msg.attach(att)

    if output_dir is None:
        import tempfile
        output_dir = Path(tempfile.mkdtemp(prefix="po_stress_"))

    output_dir.mkdir(parents=True, exist_ok=True)
    eml_path = output_dir / f"{scenario.id}.eml"
    eml_path.write_text(msg.as_string())
    return eml_path
