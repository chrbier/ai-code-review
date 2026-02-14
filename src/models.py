from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class Severity(str, Enum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


class Finding(BaseModel):
    """A single code review finding produced by the AI reviewer."""

    severity: Severity
    file: str = Field(description="Relative file path")
    line: Optional[int] = Field(default=None, description="Line number (approximate)")
    message: str = Field(description="Human-readable explanation of the finding")
    suggested_fix: Optional[str] = Field(
        default=None,
        description="Suggested replacement code snippet, if applicable",
    )


class ReviewResponse(BaseModel):
    """Structured response returned by the AI reviewer."""

    summary: str = Field(description="Brief overall assessment of the changes")
    findings: list[Finding] = Field(default_factory=list)
