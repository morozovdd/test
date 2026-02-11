"""Red team scenario generator — Gemini call to produce adversarial scenarios."""

from __future__ import annotations

import logging
import time

from google import genai
from google.genai import types

from po_processor.config import Settings
from po_processor.exceptions import GeminiAPIError
from po_processor.redteam.models import (
    RedTeamBatch,
    RedTeamScenario,
    RoundFeedback,
)
from po_processor.redteam.prompts import build_red_team_prompt

logger = logging.getLogger(__name__)


def generate_scenarios(
    client: genai.Client,
    settings: Settings,
    num_scenarios: int,
    round_number: int,
    previous_feedback: RoundFeedback | None = None,
) -> list[RedTeamScenario]:
    """Generate adversarial scenarios via Gemini.

    Args:
        client: Gemini API client.
        settings: Pipeline settings.
        num_scenarios: How many scenarios to generate.
        round_number: Current round (1-based).
        previous_feedback: Feedback from the previous round (rounds 2+).

    Returns:
        List of RedTeamScenario with IDs assigned.
    """
    prompt = build_red_team_prompt(num_scenarios, round_number, previous_feedback)

    last_error: Exception | None = None
    for attempt in range(settings.gemini_max_retries):
        try:
            logger.info(
                "Red team generation (round %d, attempt %d/%d, %d scenarios)",
                round_number,
                attempt + 1,
                settings.gemini_max_retries,
                num_scenarios,
            )

            response = client.models.generate_content(
                model=settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=RedTeamBatch,
                    temperature=0.8,
                ),
            )

            batch = RedTeamBatch.model_validate_json(response.text)

            # Assign canonical IDs
            for idx, scenario in enumerate(batch.scenarios):
                scenario.id = f"rt_r{round_number}_s{idx + 1:02d}"

            logger.info(
                "Generated %d adversarial scenarios for round %d",
                len(batch.scenarios),
                round_number,
            )
            return batch.scenarios

        except Exception as e:
            last_error = e
            error_str = str(e)

            if any(code in error_str for code in ["400", "403", "404"]):
                raise GeminiAPIError(
                    f"Gemini API non-retryable error: {e}",
                    status_code=400,
                ) from e

            if attempt < settings.gemini_max_retries - 1:
                delay = settings.gemini_retry_base_delay * (2 ** attempt)
                logger.warning(
                    "Red team generation failed (attempt %d), retrying in %.1fs: %s",
                    attempt + 1,
                    delay,
                    e,
                )
                time.sleep(delay)

    raise GeminiAPIError(
        f"Red team generation failed after {settings.gemini_max_retries} attempts: {last_error}"
    ) from last_error
