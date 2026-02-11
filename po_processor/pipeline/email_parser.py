"""Email (.eml) parsing using Python stdlib email module."""

from __future__ import annotations

import email
import logging
from dataclasses import dataclass, field
from email import policy
from pathlib import Path

from po_processor.exceptions import EmailParsingError

logger = logging.getLogger(__name__)


@dataclass
class Attachment:
    filename: str
    content_type: str
    data: bytes


@dataclass
class ParsedEmail:
    sender: str
    sender_email: str
    subject: str
    body: str
    attachments: list[Attachment] = field(default_factory=list)


def _extract_email_address(from_header: str) -> str:
    """Extract bare email address from a From header like 'Name <email@example.com>'."""
    from email.utils import parseaddr

    _, addr = parseaddr(from_header)
    if addr:
        return addr.strip().lower()
    # Fallback: treat entire header as email
    return from_header.strip().lower()


def parse_eml(eml_path: str | Path) -> ParsedEmail:
    """Parse an .eml file and extract sender, subject, body text, and attachments."""
    eml_path = Path(eml_path)
    if not eml_path.exists():
        raise EmailParsingError(f"File not found: {eml_path}")

    try:
        with open(eml_path, "rb") as f:
            msg = email.message_from_binary_file(f, policy=policy.default)
    except Exception as e:
        raise EmailParsingError(f"Failed to parse email file: {e}") from e

    # Extract sender
    from_header = msg.get("From", "")
    sender_email_addr = _extract_email_address(from_header)

    # Extract subject
    subject = msg.get("Subject", "")

    # Extract body and attachments
    body_parts: list[str] = []
    attachments: list[Attachment] = []

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            content_disp = str(part.get("Content-Disposition", ""))

            if "attachment" in content_disp or part.get_filename():
                # This is an attachment
                filename = part.get_filename() or "unnamed_attachment"
                data = part.get_payload(decode=True)
                if data:
                    attachments.append(
                        Attachment(
                            filename=filename,
                            content_type=content_type,
                            data=data,
                        )
                    )
            elif content_type == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body_parts.append(payload.decode(charset, errors="replace"))
            elif content_type == "text/html" and not body_parts:
                # Fallback to HTML if no plain text
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body_parts.append(payload.decode(charset, errors="replace"))
    else:
        # Single-part message
        content_type = msg.get_content_type()
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            body_parts.append(payload.decode(charset, errors="replace"))

    body = "\n".join(body_parts).strip()

    logger.info(
        "Parsed email: from=%s, subject=%s, attachments=%d, body_length=%d",
        sender_email_addr,
        subject,
        len(attachments),
        len(body),
    )

    return ParsedEmail(
        sender=from_header,
        sender_email=sender_email_addr,
        subject=subject,
        body=body,
        attachments=attachments,
    )
