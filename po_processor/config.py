"""Configuration and client initialization."""

from __future__ import annotations

import os
from pathlib import Path
from dataclasses import dataclass, field

from dotenv import load_dotenv


def _find_env() -> Path:
    """Walk up from CWD to find .env.local."""
    cur = Path.cwd()
    for parent in [cur, *cur.parents]:
        candidate = parent / ".env.local"
        if candidate.exists():
            return candidate
    return Path(".env.local")


load_dotenv(_find_env())


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = field(default_factory=lambda: os.environ["GEMINI_API_KEY"])
    gemini_model: str = "gemini-3-flash-preview"

    supabase_url: str = field(
        default_factory=lambda: os.environ["SUPABASE_URL"]
    )
    supabase_key: str = field(
        default_factory=lambda: os.environ["SUPABASE_KEY"]
    )

    # Entity resolution settings
    fuzzy_match_threshold: float = 85.0
    fuzzy_title_threshold: float = 70.0

    # Embedding resolution settings
    embedding_model: str = "intfloat/e5-base-v2"
    embedding_top_n: int = 30
    embedding_similarity_threshold: float = 0.7
    embedding_cache_dir: str = ""  # empty = default (.embedding_cache in project root)

    # Write-back threshold for Gemini/embedding resolutions
    gemini_writeback_min_confidence: float = 0.7

    # Validation thresholds
    auto_resolve_confidence: float = 0.9
    quantity_extreme_multiplier: float = 5.0

    # Gemini retry settings
    gemini_max_retries: int = 3
    gemini_retry_base_delay: float = 1.0

    # PO reference prefix (supplier-specific, could be made configurable)
    po_reference_prefix: str = "PO-"

    # Langfuse observability (optional — no-op if keys not set)
    langfuse_public_key: str = field(default_factory=lambda: os.environ.get("LANGFUSE_PUBLIC_KEY", ""))
    langfuse_secret_key: str = field(default_factory=lambda: os.environ.get("LANGFUSE_SECRET_KEY", ""))
    langfuse_base_url: str = field(default_factory=lambda: os.environ.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com"))


def init_langfuse(settings: Settings) -> None:
    """Initialize Langfuse + Gemini auto-instrumentation. No-op if keys not set."""
    if not settings.langfuse_public_key:
        return
    os.environ["LANGFUSE_PUBLIC_KEY"] = settings.langfuse_public_key
    os.environ["LANGFUSE_SECRET_KEY"] = settings.langfuse_secret_key
    os.environ["LANGFUSE_BASE_URL"] = settings.langfuse_base_url
    from openinference.instrumentation.google_genai import GoogleGenAIInstrumentor
    GoogleGenAIInstrumentor().instrument()


def get_settings() -> Settings:
    return Settings()


def get_gemini_client(settings: Settings | None = None):
    """Create and return a Gemini API client."""
    from google import genai

    s = settings or get_settings()
    return genai.Client(api_key=s.gemini_api_key)


def get_supabase_client(settings: Settings | None = None):
    """Create and return a Supabase client."""
    from supabase import create_client

    s = settings or get_settings()
    return create_client(s.supabase_url, s.supabase_key)
