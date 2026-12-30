from __future__ import annotations

import json
import os
from pathlib import Path

from openai import OpenAI

from .models import ReviewResponse

_DEFAULT_PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"

# Overridden at runtime when invoked via the composite action
prompt_dir: Path = _DEFAULT_PROMPT_DIR

_LANGUAGE_NAMES = {"de": "German", "en": "English"}


def _load_system_prompt() -> str:
    prompt_path = prompt_dir / "review_system.md"
    return prompt_path.read_text(encoding="utf-8")


def build_system_prompt(project_context: str | None = None, language: str | None = None) -> str:
    """Base prompt plus the optional project context from .ai-review.yml."""
    prompt = _load_system_prompt()
    if project_context and project_context.strip():
        prompt += (
            "\n\n## Project Context (from the repository's .ai-review.yml)\n\n"
            "Use this to judge what is security-relevant in this application. "
            "Changes that violate these rules are at least `warning`, usually `critical`.\n\n"
            f"{project_context.strip()}\n"
        )
    lang = _LANGUAGE_NAMES.get((language or "").lower())
    if lang and lang != "English":
        prompt += (
            f"\n\n## Language\n\nWrite `summary` and every `message` in {lang}. "
            "Keep JSON keys, severity values and code in English.\n"
        )
    return prompt


def supports_temperature(model: str) -> bool:
    """Only the older non-reasoning models (gpt-4*, gpt-3.5*) take `temperature`.

    Reasoning models (o-series, gpt-5 and later) reject or ignore it and get
    `reasoning.effort` instead. Unknown/new models count as reasoning models.
    """
    m = model.lower()
    return m.startswith(("gpt-4", "gpt-3.5"))


def review_diff(
    diff_text: str,
    model: str = "gpt-6.2-sol",
    api_key: str | None = None,
    project_context: str | None = None,
    language: str | None = None,
    reasoning_effort: str | None = None,
) -> ReviewResponse:
    """Send a code diff to OpenAI and return structured review findings.

    Uses the Responses API (served for all current models, unlike Chat
    Completions for some reasoning models). store=False: the review input is not kept by OpenAI
    for later retrieval.
    """

    client = OpenAI(api_key=api_key or os.environ["OPENAI_API_KEY"])

    kwargs: dict = {
        "model": model,
        "store": False,
        "instructions": build_system_prompt(project_context, language),
        "input": (
            "Please review the following code changes and respond with "
            "a JSON object as specified. Each file section contains the "
            "diff and the full file content for context.\n\n"
            f"{diff_text}"
        ),
        "text": {"format": {"type": "json_object"}},
    }
    if supports_temperature(model):
        kwargs["temperature"] = 0.2
    elif reasoning_effort:
        kwargs["reasoning"] = {"effort": reasoning_effort}

    response = client.responses.create(**kwargs)

    raw = response.output_text
    data = json.loads(raw)
    return ReviewResponse.model_validate(data)
