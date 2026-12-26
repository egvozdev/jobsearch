from __future__ import annotations

from pathlib import Path

from jobsearch.models import Job, MatchResult, WorkMode
from jobsearch.repository import Repository


def make_job(sid: str = "1", title: str = "QA Lead") -> Job:
    return Job(
        source="greenhouse:acme",
        source_job_id=sid,
        company="Acme",
        title=title,
        url=f"https://example.com/{sid}",
        locations=["Munich, Germany"],
        work_mode=WorkMode.HYBRID,
        description="Playwright",
    )


def test_save_get_and_dedupe(tmp_path: Path) -> None:
    with Repository(tmp_path / "jobs.db") as repo:
        assert repo.save_job(make_job(), status="unmatched") is True
        assert repo.save_job(make_job(), status="unmatched") is False
        row = repo.get_vacancy("greenhouse:acme", "1")
        assert row is not None
        assert row["title"] == "QA Lead"
        assert row["status"] == "unmatched"
        assert row["notified_at"] is None


def test_mark_notified_and_no_downgrade(tmp_path: Path) -> None:
    with Repository(tmp_path / "jobs.db") as repo:
        repo.save_job(make_job(), status="matched")
        repo.mark_notified([("greenhouse:acme", "1")], when="2026-12-26T10:00:00+00:00")
        row = repo.get_vacancy("greenhouse:acme", "1")
        assert row["status"] == "notified"
        assert row["notified_at"] == "2026-12-26T10:00:00+00:00"

        # A later run where the vacancy no longer matches must not reset it.
        res = MatchResult(matched=False, reason="skills")
        repo.save_job(make_job(), status="unmatched", match=res)
        row = repo.get_vacancy("greenhouse:acme", "1")
        assert row["status"] == "notified"
        assert row["notified_at"] == "2026-12-26T10:00:00+00:00"
        assert row["skills"] == "[]"


def test_baseline_is_protected(tmp_path: Path) -> None:
    with Repository(tmp_path / "jobs.db") as repo:
        repo.save_job(make_job(), status="baseline")
        repo.save_job(make_job(), status="unmatched", match=MatchResult(matched=False))
        row = repo.get_vacancy("greenhouse:acme", "1")
        assert row["status"] == "baseline"
        assert repo.count_by_status() == {"baseline": 1}


def test_meta_and_runs(tmp_path: Path) -> None:
    with Repository(tmp_path / "jobs.db") as repo:
        assert repo.get_meta("first_run_done") is None
        repo.set_meta("first_run_done", "yes")
        assert repo.get_meta("first_run_done") == "yes"

        run_id = repo.start_run()
        repo.finish_run(run_id, fetched=10, matched=2, new_matched=1, notified=1, errors=["oops"])
        row = repo.conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        assert row["fetched"] == 10
        assert row["matched"] == 2
        assert row["notified"] == 1
        assert '"oops"' in row["errors"]
        assert row["finished_at"]


def test_channel_state(tmp_path: Path) -> None:
    with Repository(tmp_path / "jobs.db") as repo:
        assert repo.get_channel_state("forallqa") is None
        repo.set_channel_ok("forallqa", 6270)
        state = repo.get_channel_state("forallqa")
        assert state["last_message_id"] == 6270
        assert state["consecutive_failures"] == 0

        repo.set_channel_error("forallqa")
        repo.set_channel_error("forallqa")
        state = repo.get_channel_state("forallqa")
        assert state["consecutive_failures"] == 2
        assert state["last_message_id"] == 6270  # preserved

        repo.set_channel_ok("forallqa", 6280)
        state = repo.get_channel_state("forallqa")
        assert state["last_message_id"] == 6280
        assert state["consecutive_failures"] == 0
