from __future__ import annotations

import json
import os
from pathlib import Path

from openai import OpenAI

from .models import ReviewResponse

_DEFAULT_PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"

# Overridden at runtime when invoked via the composite action
prompt_dir: Path = _DEFAULT_PROMPT_DIR


def _load_system_prompt() -> str:
    prompt_path = prompt_dir / "review_system.md"
    return prompt_path.read_text(encoding="utf-8")


def review_diff(
    diff_text: str,
    model: str = "gpt-4o",
    api_key: str | None = None,
) -> ReviewResponse:
    """Send a code diff to OpenAI and return structured review findings."""

    client = OpenAI(api_key=api_key or os.environ["OPENAI_API_KEY"])
    system_prompt = _load_system_prompt()

    response = client.chat.completions.create(
        model=model,
        temperature=0.2,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    "Please review the following code changes and respond with "
                    "a JSON object as specified. Each file section contains the "
                    "diff and the full file content for context.\n\n"
                    f"{diff_text}"
                ),
            },
        ],
    )

    raw = response.choices[0].message.content
    data = json.loads(raw)
    return ReviewResponse.model_validate(data)
