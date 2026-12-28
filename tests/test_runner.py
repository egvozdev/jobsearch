from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jobsearch import runner as runner_mod
from jobsearch.config import AppConfig
from jobsearch.models import Job, MatchResult, WorkMode
from jobsearch.notifier import TelegramNotifier
from jobsearch.repository import Repository
from jobsearch.runner import Runner
from jobsearch.sources.base import CompanySource, SourceError
from jobsearch.sources.email_alerts import EmailCursor, EmailFetchResult


class FakeHttp:
    def close(self) -> None:
        pass


class FakeCompanySource(CompanySource):
    jobs: list[Job] = []
    error: Exception | None = None
    detail_calls: list[str] = []
    detail_text: str = ""

    def list_jobs(self) -> list[Job]:
        if self.error is not None:
            raise self.error
        return [self._clone(j) for j in self.jobs]

    def fetch_description(self, job: Job) -> str:
        FakeCompanySource.detail_calls.append(job.source_job_id)
        return self.detail_text

    @staticmethod
    def _clone(job: Job) -> Job:
        return Job(**{**job.__dict__, "locations": list(job.locations)})


class FakeChannelSource:
    jobs: list[Job] = []
    seen_last: list[int | None] = []
    next_last: int | None = None

    def __init__(self, cfg, http, max_pages: int = 5) -> None:
        self.cfg = cfg
        self.name = f"tg:{cfg.channel}"

    def fetch_new(self, last_message_id: int | None, backfill: int = 20) -> tuple[list[Job], int | None]:
        FakeChannelSource.seen_last.append(last_message_id)
        last = self.next_last if self.next_last is not None else max(
            [m for m in (last_message_id or 0,)] + [int(j.source_job_id) for j in self.jobs]
        )
        jobs = [j for j in self.jobs if last_message_id is None or int(j.source_job_id) > last_message_id]
        return [FakeCompanySource._clone(j) for j in jobs], last


def company_job(sid: str, **overrides: Any) -> Job:
    data = dict(
        source="greenhouse:acme",
        source_job_id=sid,
        company="Acme",
        title="QA Lead",
        url=f"https://example.com/{sid}",
        locations=["Munich, Germany"],
        work_mode=WorkMode.HYBRID,
        description="Playwright, Agile",
    )
    data.update(overrides)
    return Job(**data)


def channel_job(sid: str, **overrides: Any) -> Job:
    data = dict(
        source="tg:demo",
        source_job_id=sid,
        company="Demo",
        title="QA Lead",
        url=f"https://t.me/demo/{sid}",
        locations=[],
        work_mode=WorkMode.REMOTE,
        description="QA Lead\nRemote work (worldwide)\nPlaywright",
    )
    data.update(overrides)
    return Job(**data)


@pytest.fixture
def cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "database_path": str(tmp_path / "jobs.db"),
            "telegram": {"chat_id": "-1001"},
            "titles": {"include": [r"\bqa\s+lead\b"]},
            "skills": {"mode": "any", "groups": {"ta": ["playwright"], "agile": ["agile"]}},
            "location": {"home_aliases": ["munich"]},
            "run": {"first_run": "notify", "max_messages_per_run": 20},
            "companies": [{"name": "Acme", "source": "fake", "board": "acme"}],
            "telegram_channels": [{"channel": "demo", "name": "Demo"}],
        }
    )


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, cfg: AppConfig):
    sent: list[str] = []
    FakeCompanySource.jobs = []
    FakeCompanySource.error = None
    FakeCompanySource.detail_calls = []
    FakeCompanySource.detail_text = ""
    FakeChannelSource.jobs = []
    FakeChannelSource.seen_last = []
    FakeChannelSource.next_last = None

    monkeypatch.setitem(runner_mod.SOURCE_TYPES, "fake", FakeCompanySource)
    monkeypatch.setattr(runner_mod, "HttpClient", lambda **kwargs: FakeHttp())
    monkeypatch.setattr(runner_mod, "TelegramChannelSource", FakeChannelSource)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(TelegramNotifier, "_post", lambda self, text: sent.append(text))
    return sent


def test_first_run_notifies_then_dedupes(cfg: AppConfig, env: list[str]) -> None:
    FakeCompanySource.jobs = [
        company_job("1"),
        company_job("2", title="Software Engineer"),  # filtered by title
        company_job("3", locations=["Berlin, Germany"]),  # hybrid, filtered by location
        company_job("4", description="No keywords here"),  # passes with "no skills" comment
        company_job("5", locations=["Berlin, Germany"], work_mode=WorkMode.UNKNOWN),  # unknown mode passes
    ]
    FakeChannelSource.jobs = [channel_job("10")]

    assert Runner(cfg).run() == 0
    assert len(env) == 1
    assert "Acme" in env[0] and "https://example.com/1" in env[0]
    assert "https://example.com/4" in env[0]
    assert "https://example.com/5" in env[0]
    assert "⚠️ Навыки: совпадений нет (0%)" in env[0]
    # fixture has 2 skill groups: "Playwright, Agile" = 100%, channel post "Playwright" = 50%
    assert "🧩 Навыки: playwright, agile (совпадение скиллов 100%)" in env[0]
    assert "🧩 Навыки: playwright (совпадение скиллов 50%)" in env[0]
    assert "Berlin, Germany (work mode unknown)" in env[0]
    assert "Demo" in env[0] and "https://t.me/demo/10" in env[0]
    assert "Software Engineer" not in env[0]

    with Repository(cfg.db_path) as repo:
        assert repo.count_by_status() == {"notified": 4, "unmatched": 2}
        row = repo.get_vacancy("greenhouse:acme", "1")
        assert row["status"] == "notified" and row["notified_at"]
        assert row["skills_missing"] == 0
        row4 = repo.get_vacancy("greenhouse:acme", "4")
        assert row4["status"] == "notified"
        assert row4["skills_missing"] == 1
        assert row4["skills_percent"] == 0
        assert repo.get_vacancy("greenhouse:acme", "1")["skills_percent"] == 100
        assert repo.get_vacancy("tg:demo", "10")["skills_percent"] == 50
        assert repo.get_meta("first_run_done") is not None
        runs = repo.conn.execute("SELECT * FROM runs").fetchall()
        assert len(runs) == 1
        assert runs[0]["fetched"] == 6
        assert runs[0]["notified"] == 4
        assert runs[0]["errors"] == "[]"
        # channel watermark persisted
        assert repo.get_channel_state("demo")["last_message_id"] == 10
        # second run sees the same jobs
    assert Runner(cfg).run() == 0
    assert len(env) == 1  # nothing new -> no messages
    assert FakeChannelSource.seen_last == [None, 10]
    with Repository(cfg.db_path) as repo:
        assert repo.count_by_status() == {"notified": 4, "unmatched": 2}


def test_new_job_on_second_run_is_notified(cfg: AppConfig, env: list[str]) -> None:
    FakeCompanySource.jobs = [company_job("1")]
    assert Runner(cfg).run() == 0
    assert len(env) == 1

    FakeCompanySource.jobs = [company_job("1"), company_job("2")]
    FakeChannelSource.jobs = [channel_job("20")]
    assert Runner(cfg).run() == 0
    assert len(env) == 2
    assert "https://example.com/2" in env[1]
    assert "https://t.me/demo/20" in env[1]
    assert "https://example.com/1" not in env[1]


def test_unmatched_job_becoming_matched_is_notified(cfg: AppConfig, env: list[str]) -> None:
    cfg.titles.include = [r"\bqa\s+manager\b"]
    FakeCompanySource.jobs = [company_job("1")]
    assert Runner(cfg).run() == 0
    assert env == []
    cfg.titles.include = [r"\bqa\s+lead\b"]
    FakeCompanySource.jobs = [company_job("1")]
    assert Runner(cfg).run() == 0
    assert len(env) == 1
    assert "https://example.com/1" in env[0]


def test_first_run_silent_remembers_baseline(cfg: AppConfig, env: list[str]) -> None:
    cfg.run.first_run = "silent"
    FakeCompanySource.jobs = [company_job("1")]
    assert Runner(cfg).run() == 0
    assert env == []
    with Repository(cfg.db_path) as repo:
        assert repo.get_vacancy("greenhouse:acme", "1")["status"] == "baseline"

    FakeCompanySource.jobs = [company_job("1"), company_job("2")]
    assert Runner(cfg).run() == 0
    assert len(env) == 1
    assert "https://example.com/2" in env[0]
    assert "https://example.com/1" not in env[0]


def test_unconfigured_telegram_keeps_pending(
    cfg: AppConfig, env: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    FakeCompanySource.jobs = [company_job("1")]
    assert Runner(cfg).run() == 0
    assert env == []
    with Repository(cfg.db_path) as repo:
        assert repo.get_vacancy("greenhouse:acme", "1")["status"] == "matched"

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    assert Runner(cfg).run() == 0
    assert len(env) == 1
    assert "https://example.com/1" in env[0]
    with Repository(cfg.db_path) as repo:
        assert repo.get_vacancy("greenhouse:acme", "1")["status"] == "notified"


def test_pending_survives_when_vacancy_disappears(
    cfg: AppConfig, env: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    FakeChannelSource.jobs = [
        channel_job(
            "10",
            description="QA Lead\nRemote work (Poland or Georgia).\nPlaywright required.",
        )
    ]
    assert Runner(cfg).run() == 0
    assert env == []

    # Next run: the post is no longer in the channel window and Telegram is configured.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    FakeChannelSource.jobs = []
    FakeCompanySource.jobs = []
    assert Runner(cfg).run() == 0
    assert len(env) == 1
    assert "https://t.me/demo/10" in env[0]
    assert "⚠️ Remote (Poland or Georgia)" in env[0]
    assert "🧩 Навыки: playwright (совпадение скиллов 50%)" in env[0]
    with Repository(cfg.db_path) as repo:
        assert repo.get_vacancy("tg:demo", "10")["status"] == "notified"
        assert repo.list_pending() == []

    # And it is not sent a third time.
    assert Runner(cfg).run() == 0
    assert len(env) == 1


def test_pending_preserves_skills_missing_comment(
    cfg: AppConfig, env: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    FakeCompanySource.jobs = [
        company_job(
            "7",
            locations=["Berlin, Germany"],
            work_mode=WorkMode.UNKNOWN,
            description="No skill keywords here.",
        )
    ]
    assert Runner(cfg).run() == 0
    assert env == []

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    FakeCompanySource.jobs = []
    assert Runner(cfg).run() == 0
    assert len(env) == 1
    assert "https://example.com/7" in env[0]
    assert "⚠️ Навыки: совпадений нет (0%)" in env[0]
    assert "Berlin, Germany (work mode unknown)" in env[0]


def test_dry_run_changes_nothing(cfg: AppConfig, env: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    FakeCompanySource.jobs = [company_job("1"), company_job("2", title="Chef")]
    FakeChannelSource.jobs = [channel_job("10")]
    assert Runner(cfg, dry_run=True).run() == 0
    out = capsys.readouterr().out
    assert "[DRY-RUN]" in out
    assert "https://example.com/1" in out
    assert "https://t.me/demo/10" in out
    assert "Chef" not in out
    assert env == []
    assert not cfg.db_path.exists()


def test_detail_fetched_only_for_title_matches(cfg: AppConfig, env: list[str]) -> None:
    FakeCompanySource.jobs = [
        company_job("1", description=""),
        company_job("2", title="Chef", description=""),
    ]
    FakeCompanySource.detail_text = "We use Playwright and Agile"
    assert Runner(cfg).run() == 0
    assert FakeCompanySource.detail_calls == ["1"]
    assert len(env) == 1
    assert "playwright" in env[0]


def test_detail_fetch_skipped_for_location_rejected_job(cfg: AppConfig, env: list[str]) -> None:
    FakeCompanySource.jobs = [
        company_job("1", description="", locations=["Berlin, Germany"], work_mode=WorkMode.HYBRID),
        company_job("2", description="", locations=["Munich, Germany"], work_mode=WorkMode.HYBRID),
    ]
    FakeCompanySource.detail_text = "Playwright and Agile"
    assert Runner(cfg).run() == 0
    assert FakeCompanySource.detail_calls == ["2"]
    assert len(env) == 1
    assert "https://example.com/2" in env[0]


def test_detail_error_is_collected(cfg: AppConfig, env: list[str]) -> None:
    class BrokenDetail(FakeCompanySource):
        def fetch_description(self, job: Job) -> str:
            raise SourceError("boom")

    cfg_runner = runner_mod.SOURCE_TYPES
    cfg_runner["fake"] = BrokenDetail  # type: ignore[assignment]
    FakeCompanySource.jobs = [company_job("1", description="")]
    assert Runner(cfg).run() == 1
    assert env == []


def test_source_error_does_not_stop_others(cfg: AppConfig, env: list[str]) -> None:
    class FailingSource(FakeCompanySource):
        def list_jobs(self) -> list[Job]:
            raise SourceError("connection refused")

    runner_mod.SOURCE_TYPES["fake"] = FailingSource  # type: ignore[assignment]
    FakeChannelSource.jobs = [channel_job("10")]
    assert Runner(cfg).run() == 1
    assert len(env) == 1
    with Repository(cfg.db_path) as repo:
        runs = repo.conn.execute("SELECT * FROM runs").fetchall()
        assert "connection refused" in runs[0]["errors"]
        assert runs[0]["notified"] == 1


def test_only_filter_and_disabled_sources(cfg: AppConfig, env: list[str]) -> None:
    FakeCompanySource.jobs = [company_job("1")]
    FakeChannelSource.jobs = [channel_job("10")]
    assert Runner(cfg, only=["demo"]).run() == 0
    assert len(env) == 1 and "https://t.me/demo/10" in env[0]
    assert FakeChannelSource.seen_last == [None]
    # A partial run must not consume the first-run marker for other sources.
    with Repository(cfg.db_path) as repo:
        assert repo.get_meta("first_run_done") is None

    cfg.companies[0].enabled = False
    cfg.telegram_channels[0].enabled = False
    FakeCompanySource.jobs = [company_job("2")]
    FakeChannelSource.jobs = [channel_job("11")]
    assert Runner(cfg).run() == 0
    assert len(env) == 1


def test_pending_cap_leaves_rest_for_next_run(cfg: AppConfig, env: list[str]) -> None:
    cfg.run.max_messages_per_run = 2
    FakeCompanySource.jobs = [company_job(str(i)) for i in range(1, 5)]
    assert Runner(cfg).run() == 0
    with Repository(cfg.db_path) as repo:
        counts = repo.count_by_status()
    assert counts.get("notified") == 2
    assert counts.get("matched") == 2

    assert Runner(cfg).run() == 0
    with Repository(cfg.db_path) as repo:
        counts = repo.count_by_status()
    assert counts.get("notified") == 4
    assert counts.get("matched") is None


# ---------------------------------------------------------------------------
# Email alerts source integration
# ---------------------------------------------------------------------------

def email_job(sid: str, **overrides: Any) -> Job:
    data = dict(
        source="email:linkedin",
        source_job_id=sid,
        company="Acme",
        title="QA Lead",
        url=f"https://www.linkedin.com/jobs/view/{sid}/",
        locations=["Germany (Remote)"],
        work_mode=WorkMode.REMOTE,
        description="Acme\nGermany (Remote)",
    )
    data.update(overrides)
    return Job(**data)


def test_email_source_notifies_and_persists_cursor(
    cfg: AppConfig, env: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeEmailSource:
        configured = True
        name = "email:imap"
        mailbox = "alerts@example.com"
        cursors: list[EmailCursor | None] = []

        def __init__(self, cfg, *, timeout: float = 25.0) -> None:
            pass

        def fetch_new(self, cursor: EmailCursor | None) -> EmailFetchResult:
            FakeEmailSource.cursors.append(cursor)
            return EmailFetchResult(
                jobs=[
                    email_job("111"),
                    email_job("222", title="Chef", source_job_id="222"),
                ],
                cursor=EmailCursor(uidvalidity=7, last_uid=12),
                messages=2,
            )

    cfg.email_alerts.enabled = True
    monkeypatch.setattr(runner_mod, "EmailAlertSource", FakeEmailSource)

    assert Runner(cfg, only=["email"]).run() == 0
    assert len(env) == 1
    assert "Acme" in env[0] and "https://www.linkedin.com/jobs/view/111/" in env[0]
    assert "Chef" not in env[0]
    with Repository(cfg.db_path) as repo:
        assert repo.get_vacancy("email:linkedin", "111")["status"] == "notified"
        assert repo.get_vacancy("email:linkedin", "222")["status"] == "unmatched"
        state = repo.get_email_state("alerts@example.com")
        assert state is not None
        assert state["uidvalidity"] == 7 and state["last_uid"] == 12
        assert state["last_ok_at"] and state["consecutive_failures"] == 0
        assert repo.get_meta("first_run_done") is None  # partial --only run

    # Second run starts from the persisted UID cursor and does not re-notify.
    assert Runner(cfg, only=["email"]).run() == 0
    assert FakeEmailSource.cursors == [None, EmailCursor(uidvalidity=7, last_uid=12)]
    assert len(env) == 1


def test_email_source_error_is_recorded_and_other_sources_continue(
    cfg: AppConfig, env: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenEmailSource:
        configured = True
        name = "email:imap"
        mailbox = "alerts@example.com"

        def __init__(self, cfg, *, timeout: float = 25.0) -> None:
            pass

        def fetch_new(self, cursor: EmailCursor | None) -> EmailFetchResult:
            raise SourceError("imap down")

    cfg.email_alerts.enabled = True
    monkeypatch.setattr(runner_mod, "EmailAlertSource", BrokenEmailSource)
    FakeChannelSource.jobs = [channel_job("10")]

    assert Runner(cfg).run() == 1
    assert len(env) == 1 and "https://t.me/demo/10" in env[0]
    with Repository(cfg.db_path) as repo:
        state = repo.get_email_state("alerts@example.com")
        assert state is not None and state["consecutive_failures"] == 1
        run = repo.conn.execute("SELECT * FROM runs").fetchone()
        assert "imap down" in run["errors"]
        assert run["notified"] == 1

    assert Runner(cfg).run() == 1
    with Repository(cfg.db_path) as repo:
        assert repo.get_email_state("alerts@example.com")["consecutive_failures"] == 2


def test_unconfigured_email_source_is_skipped(
    cfg: AppConfig, env: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg.email_alerts.enabled = True
    monkeypatch.delenv("GMAIL_IMAP_USER", raising=False)
    monkeypatch.delenv("GMAIL_IMAP_APP_PASSWORD", raising=False)

    assert Runner(cfg).run() == 0
    assert env == []
    with Repository(cfg.db_path) as repo:
        rows = repo.conn.execute("SELECT * FROM email_state").fetchall()
        assert rows == []


def test_aggregator_source_notifies_and_records_query_errors(
    cfg: AppConfig, env: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeAggregatorSource:
        def __init__(self, agg_cfg, site, http) -> None:
            self.name = "aggregator:stepstone"
            self.errors = ["stepstone 'QA Lead' page 2: timeout"]

        def list_jobs(self) -> list[Job]:
            return [
                Job(
                    source="aggregator:stepstone",
                    source_job_id="st-1",
                    company="Acme GmbH",
                    title="QA Lead",
                    url="https://www.stepstone.de/job/1",
                    locations=["Munich, Germany"],
                    work_mode=WorkMode.HYBRID,
                    description="Playwright, Agile",
                ),
                Job(
                    source="aggregator:stepstone",
                    source_job_id="st-2",
                    company="Beta AG",
                    title="Sales Manager",
                    url="https://www.stepstone.de/job/2",
                    locations=["Munich, Germany"],
                    work_mode=WorkMode.ONSITE,
                    description="Sales",
                ),
            ]

        def fetch_description(self, job: Job) -> str:
            return job.description

    cfg.aggregators.enabled = True
    cfg.aggregators.xing.enabled = False
    cfg.aggregators.workable.enabled = False
    cfg.aggregators.smartrecruiters.enabled = False
    monkeypatch.setitem(runner_mod.AGGREGATOR_TYPES, "stepstone", FakeAggregatorSource)

    assert Runner(cfg, only=["aggregator"]).run() == 1
    assert len(env) == 1
    assert "Acme GmbH" in env[0] and "https://www.stepstone.de/job/1" in env[0]
    assert "Sales Manager" not in env[0]
    with Repository(cfg.db_path) as repo:
        assert repo.get_vacancy("aggregator:stepstone", "st-1")["status"] == "notified"
        assert repo.get_vacancy("aggregator:stepstone", "st-2")["status"] == "unmatched"
        run = repo.conn.execute("SELECT * FROM runs").fetchone()
        assert "stepstone 'QA Lead' page 2: timeout" in run["errors"]

    # A partial --only run must not consume the first-run marker.
    with Repository(cfg.db_path) as repo:
        assert repo.get_meta("first_run_done") is None
    # Re-running does not notify the same vacancy twice.
    assert Runner(cfg, only=["aggregator"]).run() == 1
    assert len(env) == 1
