from __future__ import annotations

import pytest

from jobsearch.config import AppConfig
from jobsearch.matcher import Matcher
from jobsearch.models import WorkMode

from conftest import make_job


@pytest.mark.parametrize(
    "title,expected",
    [
        ("QA Lead", True),
        ("QA Team Lead", True),
        ("Lead QA Engineer", True),
        ("Test Manager", True),
        ("QA Manager", True),
        ("Quality Assurance Manager", True),
        ("Head of QA", True),
        ("QA Director", True),
        ("Project Manager", True),
        ("Senior Technical Project Manager", True),
        ("Program Manager", True),
        ("Technical Program Manager", True),
        ("Transformation Manager", True),
        ("Digital Transformation Manager", True),
        ("Руководитель отдела тестирования", True),
        ("Руководитель проектов", True),
        ("QA Intern", False),
        ("Project Manager Assistant", False),
        ("Account Manager", False),
        ("Software Engineer", False),
        ("HR Manager", False),
        ("Marketing Program Manager", True),  # matches the configured pattern; tune with exclude if needed
    ],
)
def test_title_matching(cfg: AppConfig, title: str, expected: bool) -> None:
    m = Matcher(cfg)
    assert (m.match_title(title) is not None) is expected


def test_skills_any_and_terms(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    ok, terms = m.match_skills("Must know Playwright and Scrum. Also Jira.")
    assert ok is True
    assert set(terms) == {"playwright", "scrum"}

    ok, terms = m.match_skills("No relevant keywords here, only Kubernetes.")
    assert ok is False
    assert terms == []


def test_skills_exclude_is_hard_reject(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    assert m.skills_excluded("Playwright and SAP experience required") == "sap"
    assert m.skills_excluded("Playwright and Agile") is None
    res = m.match(make_job(description="Playwright, Agile, SAP"))
    assert res.matched is False
    assert res.reason == "skills_exclude:sap"


def test_no_skill_match_still_passes_with_comment(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    res = m.match(make_job(description="No relevant keywords here, only Kubernetes."))
    assert res.matched is True
    assert res.reason == "ok"
    assert res.skills == []
    assert res.skills_missing is True
    assert m.match_skills("No relevant keywords here, only Kubernetes.")[0] is False


def test_skill_match_sets_no_missing_flag(cfg: AppConfig) -> None:
    res = Matcher(cfg).match(make_job())
    assert res.matched is True
    assert res.skills_missing is False
    # fixture has 3 skill groups: playwright (test_automation) + agile (agile) = 2/3
    assert res.skills == ["playwright", "agile"]
    assert res.skills_percent == 67


def test_skills_percent(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    assert m.skills_percent("Playwright only") == 33
    assert m.skills_percent("Playwright, Agile") == 67
    assert m.skills_percent("Playwright, Agile, project management") == 100
    assert m.skills_percent("nothing relevant") == 0
    res = m.match(make_job(description="nothing relevant"))
    assert res.matched is True
    assert res.skills_missing is True
    assert res.skills_percent == 0


def test_skills_modes(cfg: AppConfig) -> None:
    app_all = cfg.model_copy(deep=True)
    app_all.skills.mode = "all"
    ok, _ = Matcher(app_all).match_skills("Playwright and Agile")
    assert ok is False  # management group is missing
    # ...but a missing skill group does not reject a title match.
    res = Matcher(app_all).match(make_job(description="Playwright and Agile"))
    assert res.matched is True and res.skills_missing is True
    ok, _ = Matcher(app_all).match_skills("Playwright, Agile, project management")
    assert ok is True
    assert Matcher(app_all).match(make_job(description="Playwright, Agile, project management")).skills_missing is False

    app_min = cfg.model_copy(deep=True)
    app_min.skills.mode = "min"
    app_min.skills.min_matches = 2
    ok, _ = Matcher(app_min).match_skills("Playwright only")
    assert ok is False
    assert Matcher(app_min).match(make_job(description="Playwright only")).matched is True
    ok, _ = Matcher(app_min).match_skills("Playwright and Agile")
    assert ok is True


def test_remote_passes_anywhere(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    res = m.match(make_job(locations=["Berlin, Germany"], work_mode=WorkMode.REMOTE, description="Playwright. Fully remote."))
    assert res.matched is True
    assert res.location_note == "Remote (worldwide)"
    assert res.flagged is False


def test_remote_with_restriction_is_flagged(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    job = make_job(
        locations=[],
        work_mode=WorkMode.REMOTE,
        description="QA Lead\nRemote work (Poland or Georgia).\nPlaywright, Agile.",
    )
    res = m.match(job)
    assert res.matched is True
    assert res.location_note == "Remote (Poland or Georgia)"
    assert res.flagged is True


def test_hybrid_and_onsite_only_munich(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    assert m.match(make_job(locations=["Munich, Germany"], work_mode=WorkMode.HYBRID)).matched is True
    assert m.match(make_job(locations=["Garching, Germany"], work_mode=WorkMode.ONSITE)).matched is True
    assert m.match(make_job(locations=["Muenchen"], work_mode=WorkMode.ONSITE)).matched is True
    res = m.match(make_job(locations=["Berlin, Germany"], work_mode=WorkMode.HYBRID))
    assert res.matched is False and res.reason == "location"
    assert m.match(make_job(locations=["Berlin, Germany"], work_mode=WorkMode.ONSITE)).matched is False


def test_structured_locations_are_authoritative(cfg: AppConfig) -> None:
    """A Berlin job that mentions Munich only in the description must not pass."""
    m = Matcher(cfg)
    job = make_job(
        locations=["Berlin, Germany"],
        work_mode=WorkMode.ONSITE,
        description="Playwright. Our Munich office is lovely but this role is in Berlin.",
    )
    assert m.match(job).matched is False


def test_unknown_mode_with_home_location_passes(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    res = m.match(make_job(locations=["Munich, Germany"], work_mode=WorkMode.UNKNOWN))
    assert res.matched is True
    assert res.location_note == "Munich (work mode unknown)"


def test_unknown_policy(cfg: AppConfig) -> None:
    job = make_job(locations=["Berlin, Germany"], work_mode=WorkMode.UNKNOWN, description="Playwright.")
    m = Matcher(cfg)  # fixture keeps the explicit unknown: exclude policy
    res = m.match(job)
    assert res.matched is False
    assert res.location_note == "Berlin, Germany (work mode unknown)"

    flagged = cfg.model_copy(deep=True)
    flagged.location.unknown = "flag"
    res = Matcher(flagged).match(job)
    assert res.matched is True and res.flagged is True
    assert res.location_note == "Berlin, Germany (work mode unknown)"

    included = cfg.model_copy(deep=True)
    included.location.unknown = "include"
    res = Matcher(included).match(job)
    assert res.matched is True and res.flagged is False
    assert res.location_note == "Berlin, Germany (work mode unknown)"


def test_unknown_work_mode_passes_by_default() -> None:
    """Default config: unknown work type (remote/office/hybrid) still passes."""
    default_cfg = AppConfig.model_validate(
        {
            "titles": {"include": [r"\bqa\s+lead\b"]},
            "skills": {"groups": {"agile": ["agile"]}},
        }
    )
    assert default_cfg.location.unknown == "include"
    res = Matcher(default_cfg).match(
        make_job(
            locations=["Berlin, Germany"],
            work_mode=WorkMode.UNKNOWN,
            description="No skill keywords here.",
        )
    )
    assert res.matched is True
    assert res.skills_missing is True
    assert res.location_note == "Berlin, Germany (work mode unknown)"


def test_full_match_fields(cfg: AppConfig) -> None:
    m = Matcher(cfg)
    res = m.match(make_job())
    assert res.matched is True
    assert res.title_rule is not None
    assert res.skills == ["playwright", "agile"]
    assert res.location_note == "Munich (hybrid)"
