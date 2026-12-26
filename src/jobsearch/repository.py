from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import Job, MatchResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS vacancies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    locations TEXT NOT NULL DEFAULT '[]',
    work_mode TEXT NOT NULL DEFAULT 'unknown',
    description TEXT NOT NULL DEFAULT '',
    title_rule TEXT,
    skills TEXT NOT NULL DEFAULT '[]',
    skills_missing INTEGER NOT NULL DEFAULT 0,
    skills_percent INTEGER NOT NULL DEFAULT 0,
    location_note TEXT NOT NULL DEFAULT '',
    flagged INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'unmatched',   -- unmatched | matched (pending) | notified | baseline
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    notified_at TEXT,
    UNIQUE(source, source_job_id)
);
CREATE INDEX IF NOT EXISTS idx_vacancies_status ON vacancies(status);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    fetched INTEGER NOT NULL DEFAULT 0,
    matched INTEGER NOT NULL DEFAULT 0,
    new_matched INTEGER NOT NULL DEFAULT 0,
    notified INTEGER NOT NULL DEFAULT 0,
    errors TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS channel_state (
    channel TEXT PRIMARY KEY,
    last_message_id INTEGER,
    last_ok_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS email_state (
    mailbox TEXT PRIMARY KEY,
    uidvalidity INTEGER,
    last_uid INTEGER,
    last_ok_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Repository:
    def __init__(self, db_path: str | Path) -> None:
        raw = str(db_path)
        if raw != ":memory:":
            self.path = Path(db_path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(raw, timeout=15)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        # Lightweight migrations for databases created by earlier versions.
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(vacancies)")}
        if "flagged" not in columns:
            self.conn.execute("ALTER TABLE vacancies ADD COLUMN flagged INTEGER NOT NULL DEFAULT 0")
        if "skills_missing" not in columns:
            self.conn.execute(
                "ALTER TABLE vacancies ADD COLUMN skills_missing INTEGER NOT NULL DEFAULT 0"
            )
        if "skills_percent" not in columns:
            self.conn.execute(
                "ALTER TABLE vacancies ADD COLUMN skills_percent INTEGER NOT NULL DEFAULT 0"
            )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Repository":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- meta ----------------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    # -- vacancies -----------------------------------------------------------
    def get_vacancy(self, source: str, source_job_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM vacancies WHERE source=? AND source_job_id=?",
            (source, source_job_id),
        ).fetchone()

    def save_job(self, job: Job, *, status: str, match: MatchResult | None = None) -> bool:
        """Insert or update a vacancy. Returns True when it was newly inserted."""
        now = utc_now()
        locations = json.dumps(job.locations, ensure_ascii=False)
        skills = json.dumps(match.skills if match else [], ensure_ascii=False)
        title_rule = match.title_rule if match else None
        location_note = match.location_note if match else ""
        flagged = 1 if (match and match.flagged) else 0
        skills_missing = 1 if (match and match.skills_missing) else 0
        skills_percent = int(match.skills_percent) if match else 0

        existing = self.get_vacancy(job.source, job.source_job_id)
        if existing is None:
            self.conn.execute(
                """INSERT INTO vacancies
                   (source, source_job_id, company, title, url, locations, work_mode, description,
                    title_rule, skills, skills_missing, skills_percent, location_note, flagged,
                    status, first_seen, last_seen, notified_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
                (
                    job.source, job.source_job_id, job.company, job.title, job.url,
                    locations, job.work_mode.value, job.description, title_rule, skills,
                    skills_missing, skills_percent, location_note, flagged, status, now, now,
                ),
            )
            self.conn.commit()
            return True

        # Never downgrade an already notified / baseline vacancy.
        if existing["status"] in ("notified", "baseline") and status not in ("notified", "baseline"):
            new_status = existing["status"]
        else:
            new_status = status
        self.conn.execute(
            """UPDATE vacancies SET
                 company=?, title=?, url=?, locations=?, work_mode=?,
                 description=CASE WHEN ?<>'' THEN ? ELSE description END,
                 title_rule=?, skills=?, skills_missing=?, skills_percent=?, location_note=?,
                 flagged=?, status=?, last_seen=?
               WHERE id=?""",
            (
                job.company, job.title, job.url, locations, job.work_mode.value,
                job.description, job.description,
                title_rule, skills, skills_missing, skills_percent, location_note, flagged,
                new_status, now, existing["id"],
            ),
        )
        self.conn.commit()
        return False

    def list_pending(self) -> list[sqlite3.Row]:
        """Rows with status='matched' that are waiting to be sent, oldest first."""
        return self.conn.execute(
            "SELECT * FROM vacancies WHERE status='matched' ORDER BY id"
        ).fetchall()

    def mark_notified(self, keys: list[tuple[str, str]], when: str | None = None) -> None:
        when = when or utc_now()
        self.conn.executemany(
            "UPDATE vacancies SET status='notified', notified_at=? WHERE source=? AND source_job_id=?",
            [(when, source, sid) for source, sid in keys],
        )
        self.conn.commit()

    def count_by_status(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT status, COUNT(*) AS n FROM vacancies GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}

    # -- Telegram channel state ---------------------------------------------
    def get_channel_state(self, channel: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM channel_state WHERE channel=?", (channel,)
        ).fetchone()

    def set_channel_ok(self, channel: str, last_message_id: int | None) -> None:
        now = utc_now()
        self.conn.execute(
            """INSERT INTO channel_state(channel, last_message_id, last_ok_at, consecutive_failures)
               VALUES(?, ?, ?, 0)
               ON CONFLICT(channel) DO UPDATE SET
                 last_message_id=excluded.last_message_id,
                 last_ok_at=excluded.last_ok_at,
                 consecutive_failures=0""",
            (channel, last_message_id, now),
        )
        self.conn.commit()

    def set_channel_error(self, channel: str) -> None:
        self.conn.execute(
            """INSERT INTO channel_state(channel, last_message_id, last_ok_at, consecutive_failures)
               VALUES(?, NULL, NULL, 1)
               ON CONFLICT(channel) DO UPDATE SET
                 consecutive_failures=consecutive_failures+1""",
            (channel,),
        )
        self.conn.commit()

    # -- Email alert (IMAP) cursor state --------------------------------------
    def get_email_state(self, mailbox: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM email_state WHERE mailbox=?", (mailbox,)
        ).fetchone()

    def set_email_ok(self, mailbox: str, uidvalidity: int | None, last_uid: int | None) -> None:
        now = utc_now()
        self.conn.execute(
            """INSERT INTO email_state(mailbox, uidvalidity, last_uid, last_ok_at, consecutive_failures)
               VALUES(?, ?, ?, ?, 0)
               ON CONFLICT(mailbox) DO UPDATE SET
                 uidvalidity=excluded.uidvalidity,
                 last_uid=excluded.last_uid,
                 last_ok_at=excluded.last_ok_at,
                 consecutive_failures=0""",
            (mailbox, uidvalidity, last_uid, now),
        )
        self.conn.commit()

    def set_email_error(self, mailbox: str) -> None:
        self.conn.execute(
            """INSERT INTO email_state(mailbox, uidvalidity, last_uid, last_ok_at, consecutive_failures)
               VALUES(?, NULL, NULL, NULL, 1)
               ON CONFLICT(mailbox) DO UPDATE SET
                 consecutive_failures=consecutive_failures+1""",
            (mailbox,),
        )
        self.conn.commit()

    # -- runs ----------------------------------------------------------------
    def start_run(self) -> int:
        cur = self.conn.execute("INSERT INTO runs(started_at) VALUES(?)", (utc_now(),))
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        fetched: int,
        matched: int,
        new_matched: int,
        notified: int,
        errors: list[str],
    ) -> None:
        self.conn.execute(
            """UPDATE runs SET finished_at=?, fetched=?, matched=?, new_matched=?,
                               notified=?, errors=? WHERE id=?""",
            (
                utc_now(), fetched, matched, new_matched, notified,
                json.dumps(errors, ensure_ascii=False), run_id,
            ),
        )
        self.conn.commit()
