from __future__ import annotations

import pytest

from jobsearch.config import AppConfig
from jobsearch.models import Job, WorkMode


@pytest.fixture
def cfg() -> AppConfig:
    return AppConfig.model_validate(
        {
            "titles": {
                "include": [
                    r"\bqa\s+(team\s+)?(manager|lead)\b",
                    r"\b(test|qa)\s+(team\s+)?manager\b",
                    r"\b(test|qa)\s+lead\b",
                    r"\blead\s+(qa|test)\b",
                    r"\bhead\s+of\s+(qa|quality(\s+assurance)?|test(ing)?)\b",
                    r"\bqa\s+director\b",
                    r"\bquality\s+(assurance\s+)?(manager|lead)\b",
                    r"\b(technical\s+)?project\s+manager\b",
                    r"\b(technical\s+)?program\s+manager\b",
                    r"\btransformation\s+manager\b",
                    r"руководитель\s+(отдела\s+)?тестирования",
                    r"руководитель\s+(it[-\s]?)?проектов?",
                ],
                "exclude": [r"\bintern(ship)?\b", r"\bассистент", r"\bassistant\b"],
            },
            "skills": {
                "mode": "any",
                "groups": {
                    "test_automation": ["playwright", "selenium", "автотест"],
                    "management": ["project management", "управление проектами"],
                    "agile": ["agile", "scrum"],
                },
                "exclude": ["sap"],
            },
            "location": {
                "home_name": "Munich",
                "home_aliases": ["munich", "münchen", "muenchen", "garching", "neubiberg"],
                "unknown": "exclude",
                "flag_remote_restrictions": True,
            },
            "run": {"first_run": "notify", "max_messages_per_run": 20},
        }
    )


def make_job(**overrides) -> Job:
    data = dict(
        source="test:acme",
        source_job_id="1",
        company="Acme",
        title="QA Lead",
        url="https://example.com/job/1",
        locations=["Munich, Germany"],
        work_mode=WorkMode.HYBRID,
        description="You will own test automation with Playwright and Agile processes.",
    )
    data.update(overrides)
    return Job(**data)
