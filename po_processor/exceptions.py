"""Custom exception hierarchy for PO processing pipeline."""

from __future__ import annotations


class POProcessorError(Exception):
    """Base exception for all PO processor errors."""


class EmailParsingError(POProcessorError):
    """Failed to parse .eml file."""


class FormatConversionError(POProcessorError):
    """Failed to convert attachment to processable format."""


class ExtractionError(POProcessorError):
    """Failed to extract data from PO attachment via Gemini."""


class EntityResolutionError(POProcessorError):
    """Failed during entity resolution phase."""


class ValidationError(POProcessorError):
    """Failed during validation phase."""


class DatabaseError(POProcessorError):
    """Failed during database operations."""


class GeminiAPIError(POProcessorError):
    """Gemini API call failed after retries."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code
