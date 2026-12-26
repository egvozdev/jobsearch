from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class WorkMode(str, Enum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


@dataclass
class Job:
    """Normalized vacancy, independent of the source."""

    source: str  # e.g. "greenhouse:jetbrains", "tg:forallqa"
    source_job_id: str
    company: str
    title: str
    url: str
    locations: list[str] = field(default_factory=list)
    work_mode: WorkMode = WorkMode.UNKNOWN
    description: str = ""
    department: str = ""
    posted_at: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def search_text(self) -> str:
        return f"{self.title}\n{self.description}"


@dataclass
class MatchResult:
    matched: bool
    title_rule: str | None = None
    skills: list[str] = field(default_factory=list)
    location_note: str = ""
    reason: str = ""
    flagged: bool = False
    # Title matched, but skill groups did not reach the configured threshold
    # (mode/min_matches): the vacancy still passes, with a comment.
    skills_missing: bool = False
    # Share of configured skill groups found in the vacancy, 0..100.
    skills_percent: int = 0
