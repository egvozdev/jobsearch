from __future__ import annotations

from pathlib import Path

from jobsearch.lock import RunLock


def test_lock_is_exclusive(tmp_path: Path) -> None:
    path = tmp_path / "run.lock"
    first = RunLock(path)
    second = RunLock(path)
    assert first.acquire() is True
    assert first.acquire() is True  # re-entrant on the same object
    assert second.acquire() is False
    first.release()
    assert second.acquire() is True
    second.release()


def test_existing_empty_lock_file(tmp_path: Path) -> None:
    path = tmp_path / "run.lock"
    path.write_bytes(b"")
    lock = RunLock(path)
    assert lock.acquire() is True
    lock.release()


def test_runner_skips_when_locked(tmp_path: Path) -> None:
    from jobsearch.config import AppConfig
    from jobsearch.runner import Runner

    cfg = AppConfig.model_validate(
        {
            "database_path": str(tmp_path / "jobs.db"),
            "titles": {"include": [r"qa\s+lead"]},
            "companies": [],
            "telegram_channels": [],
        }
    )
    lock = RunLock(tmp_path / "jobs.db.lock")
    assert lock.acquire() is True
    try:
        int_rc = Runner(cfg).run()
        assert int_rc == 0
        assert not cfg.db_path.exists()  # the skipped run did not touch anything
    finally:
        lock.release()

    assert Runner(cfg).run() == 0
    assert cfg.db_path.exists()
