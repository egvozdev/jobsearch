from __future__ import annotations

from pathlib import Path

from jobsearch.config import load_config
from jobsearch.matcher import Matcher
from jobsearch.models import Job, WorkMode

PROJECT_CONFIG = Path(__file__).resolve().parents[1] / "config" / "config.yaml"


def test_project_config_loads() -> None:
    cfg = load_config(PROJECT_CONFIG)
    assert cfg.db_path == PROJECT_CONFIG.parents[1] / "data" / "jobs.db"
    assert cfg.titles.include and cfg.titles.exclude
    assert cfg.skills.groups
    enabled_companies = [c.name for c in cfg.companies if c.enabled]
    assert enabled_companies == ["JetBrains", "Nebius", "ClickHouse", "Brainlab"]
    enabled_channels = [c.channel for c in cfg.telegram_channels if c.enabled]
    assert enabled_channels == ["forallqa", "cyithr", "remote_jobs_relocate"]
    assert "munich" in cfg.location.home_aliases and "münchen" in cfg.location.home_aliases
    # Unknown work type (remote / office / hybrid) must still pass by default.
    assert cfg.location.unknown == "include"
    assert cfg.email_alerts.enabled is True
    assert cfg.email_alerts.providers == ["indeed", "stepstone", "linkedin", "xing"]
    assert cfg.aggregators.enabled is True
    assert "QA Manager" in cfg.aggregators.queries
    assert cfg.aggregators.stepstone.enabled is True
    assert cfg.aggregators.stepstone.locations == ["München"]
    assert cfg.aggregators.xing.enabled is True
    assert cfg.aggregators.workable.enabled is True
    assert cfg.aggregators.smartrecruiters.enabled is True
    assert cfg.aggregators.workable.delay_seconds >= 1.0


def test_project_config_title_rules() -> None:
    m = Matcher(load_config(PROJECT_CONFIG))
    should_match = [
        "QA Lead",
        "QA Team Lead",
        "Lead QA Engineer",
        "QA Engineer",
        "QA Automation Engineer",
        "Quality Engineer",
        "Quality Assurance Engineer",
        "Test Manager",
        "QA Manager",
        "Head of QA",
        "QA Director",
        "Project Manager",
        "Technical Project Manager",
        "Program Manager",
        "Technical Program Manager",
        "Transformation Manager",
        "Руководитель отдела тестирования / QA Team Lead",
        "Руководитель проектов",
        "Менеджер по тестированию",
        "Инженер по тестированию",
        "Инженер по качеству",
        "Тестировщик",
    ]
    should_not_match = [
        "Senior / Lead Test Automation Engineer",
        "Lead Test Automation Engineer",
        "QA Intern",
        "Project Manager Assistant",
        "Software Engineer",
        "Account Manager",
        "Руководитель отдела разработки",
        "Construction Project Manager",
        "Senior Construction Project Manager, Data Centers",
        "Bauleiter",
        "Projektleiter Bau",
        "Hochbau Projektmanager",
        "Руководитель строительства",
        "Инженер по строительному контролю",
    ]
    for title in should_match:
        assert m.match_title(title) is not None, title
    for title in should_not_match:
        assert m.match_title(title) is None, title


def test_project_config_title_match_without_skills_passes() -> None:
    cfg = load_config(PROJECT_CONFIG)
    job = Job(
        source="greenhouse:test",
        source_job_id="2",
        company="Test",
        title="QA Lead",
        url="https://example.com/2",
        locations=["Amsterdam, Netherlands"],
        work_mode=WorkMode.UNKNOWN,
        description="Office in Amsterdam. No keyword from the skill groups here.",
    )
    res = Matcher(cfg).match(job)
    assert res.matched is True
    assert res.skills == []
    assert res.skills_missing is True
    assert res.skills_percent == 0
    assert res.location_note == "Amsterdam, Netherlands (work mode unknown)"


def test_project_config_skills_percent() -> None:
    cfg = load_config(PROJECT_CONFIG)
    total_groups = len(cfg.skills.groups)  # 16 in the shipped config
    job = Job(
        source="greenhouse:test",
        source_job_id="3",
        company="Test",
        title="QA Lead",
        url="https://example.com/3",
        locations=["Munich, Germany"],
        work_mode=WorkMode.HYBRID,
        description="Playwright, Agile, Jira and stakeholder management.",
    )
    res = Matcher(cfg).match(job)
    assert res.matched is True
    assert res.skills_percent == round(4 * 100 / total_groups)
    assert res.skills_missing is False


def test_project_config_resume_skills_cover_all_groups() -> None:
    """One skill from each CV-derived group yields 100% and no missing comment."""
    cfg = load_config(PROJECT_CONFIG)
    job = Job(
        source="greenhouse:test",
        source_job_id="4",
        company="Test",
        title="Quality Engineer",
        url="https://example.com/4",
        locations=["Munich, Germany"],
        work_mode=WorkMode.HYBRID,
        description=(
            "Cucumber/BDD, REST Assured, performance testing, Zephyr Scale, ALM, "
            "regression testing, Jenkins, CI check-in suites, Scrum, program management, "
            "process rollout, coaching, release-quality metrics, dashboards, Siebel CRM, "
            "banking, LLM, Jira Automation, Confluence, DevOps, Java, SQL."
        ),
    )
    res = Matcher(cfg).match(job)
    assert res.matched is True
    assert res.skills_missing is False
    assert res.skills_percent == 100
    assert len(res.skills) == len(cfg.skills.groups)


def test_project_config_remote_region_is_flagged() -> None:
    cfg = load_config(PROJECT_CONFIG)
    job = Job(
        source="greenhouse:nebius",
        source_job_id="1",
        company="Nebius",
        title="Technical Program Manager",
        url="https://example.com/1",
        locations=["Remote - United States"],
        work_mode=WorkMode.REMOTE,
        description="Agile, project management, Jira.",
    )
    res = Matcher(cfg).match(job)
    assert res.matched is True
    assert res.location_note == "Remote (United States)"
    assert res.flagged is True
