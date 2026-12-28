from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from .config import AppConfig, ChannelConfig, CompanyConfig
from .http import HttpClient
from .lock import RunLock
from .matcher import Matcher
from .models import Job, MatchResult, WorkMode
from .notifier import NotifierError, TelegramNotifier
from .repository import Repository, utc_now
from .sources import AGGREGATOR_TYPES, SOURCE_TYPES, AggregatorSource, CompanySource
from .sources.email_alerts import EmailAlertSource, EmailCursor, EmailNotConfigured
from .sources.telegram_channel import TelegramChannelSource

log = logging.getLogger(__name__)


@dataclass
class RunStats:
    fetched: int = 0
    title_matched: int = 0
    matched: int = 0
    new_matched: int = 0
    notified: int = 0
    errors: list[str] = field(default_factory=list)
    dry_lines: list[str] = field(default_factory=list)


class Runner:
    def __init__(self, cfg: AppConfig, *, dry_run: bool = False, only: list[str] | None = None) -> None:
        self.cfg = cfg
        self.dry_run = dry_run
        self.only = [o.strip().lower() for o in (only or []) if o.strip()]
        self.matcher = Matcher(cfg)
        self.stats = RunStats()
        self.pending: list[tuple[Job, MatchResult]] = []
        self.notify_enabled = False
        self.silent_first_run = False

    # -- selection -----------------------------------------------------------
    def _selected(self, *names: str) -> bool:
        if not self.only:
            return True
        return any(token in name.lower() for name in names for token in self.only)

    def _build_source(self, company: CompanyConfig, http: HttpClient) -> CompanySource | None:
        cls = SOURCE_TYPES.get(company.source)
        if cls is None:
            msg = f"{company.name}: source type '{company.source}' is not implemented yet"
            log.warning(msg)
            self.stats.errors.append(msg)
            return None
        return cls(company, http)

    # -- main ----------------------------------------------------------------
    def run(self) -> int:
        lock: RunLock | None = None
        if not self.dry_run:
            lock = RunLock(self.cfg.db_path.parent / (self.cfg.db_path.name + ".lock"))
            if not lock.acquire():
                log.warning("Another jobsearch run is already in progress; skipping this one")
                print("[run] skipped: another run is in progress")
                return 0
        try:
            return self._run_locked()
        finally:
            if lock is not None:
                lock.release()

    def _run_locked(self) -> int:
        cfg = self.cfg
        notifier = TelegramNotifier(cfg)
        db_target: str | Path = ":memory:" if self.dry_run else cfg.db_path
        with Repository(db_target) as repo:
            first_run = repo.get_meta("first_run_done") is None
            # A partial run (--only) must not consume the first-run semantics
            # for all the sources that have not been checked yet.
            self.silent_first_run = first_run and cfg.run.first_run == "silent" and not self.only
            self.notify_enabled = not self.dry_run and not self.silent_first_run
            if self.notify_enabled and not notifier.configured:
                log.warning(
                    "Telegram is not configured (%s / chat_id). "
                    "Matched vacancies stay pending and will be sent on a later run.",
                    cfg.telegram.bot_token_env,
                )
                self.notify_enabled = False

            run_id = None if self.dry_run else repo.start_run()
            http = HttpClient(timeout=cfg.run.request_timeout, retries=cfg.run.http_retries)
            try:
                for company in cfg.companies:
                    if not company.enabled:
                        continue
                    source = self._build_source(company, http)
                    if source is None or not self._selected(source.name):
                        continue
                    self._run_company(source, repo)

                if cfg.aggregators.enabled:
                    for provider, site in cfg.aggregators.sites():
                        if not site.enabled:
                            continue
                        agg_cls = AGGREGATOR_TYPES.get(provider)
                        if agg_cls is None:
                            msg = f"aggregator '{provider}' is not implemented"
                            log.warning(msg)
                            self.stats.errors.append(msg)
                            continue
                        agg_source = agg_cls(cfg.aggregators, site, http)
                        if not self._selected(agg_source.name, provider, "aggregator"):
                            continue
                        self._run_company(agg_source, repo)

                for channel in cfg.telegram_channels:
                    if not channel.enabled:
                        continue
                    if not self._selected(f"tg:{channel.channel}", channel.channel):
                        continue
                    self._run_channel(channel, http, repo)

                if cfg.email_alerts.enabled and self._selected("email", "imap"):
                    self._run_email(repo)
            finally:
                http.close()

            if self.notify_enabled:
                self._load_pending_from_db(repo)
                if self.pending:
                    self._notify(notifier, repo)

            if not self.dry_run:
                if not self.only:
                    repo.set_meta("first_run_done", utc_now())
                repo.finish_run(
                    run_id,
                    fetched=self.stats.fetched,
                    matched=self.stats.matched,
                    new_matched=self.stats.new_matched,
                    notified=self.stats.notified,
                    errors=self.stats.errors,
                )

        self._print_summary(first_run)
        return 1 if self.stats.errors else 0

    # -- source loops --------------------------------------------------------
    def _run_company(
        self, source: CompanySource | AggregatorSource, repo: Repository
    ) -> None:
        try:
            jobs = source.list_jobs()
        except Exception as exc:  # noqa: BLE001 - one broken source must not stop the run
            msg = f"{source.name}: {exc}"
            log.error(msg)
            self.stats.errors.append(msg)
            return
        reported_errors = 0

        def report_source_errors() -> None:
            nonlocal reported_errors
            errors = getattr(source, "errors", [])
            for err in errors[reported_errors:]:
                log.warning("%s", err)
                self.stats.errors.append(err)
            reported_errors = len(errors)

        report_source_errors()
        log.info("%s: fetched %d vacancies", source.name, len(jobs))
        for job in jobs:
            self.stats.fetched += 1
            if self.matcher.match_title(job.title) is None:
                self._save_unmatched(job, repo)
                continue
            self.stats.title_matched += 1
            if not job.description:
                # Skip the (possibly expensive) detail request when the listing
                # already gives a location that cannot pass the location filter.
                if job.locations:
                    loc_ok, _, _ = self.matcher.match_location(job)
                    if not loc_ok:
                        self._process_job(job, repo)
                        continue
                try:
                    job.description = source.fetch_description(job)
                except Exception as exc:  # noqa: BLE001
                    msg = f"{source.name}/{job.source_job_id}: description fetch failed: {exc}"
                    log.warning(msg)
                    self.stats.errors.append(msg)
                    report_source_errors()
                    continue
                report_source_errors()
            self._process_job(job, repo)

    def _run_channel(self, channel: ChannelConfig, http: HttpClient, repo: Repository) -> None:
        source = TelegramChannelSource(channel, http, max_pages=self.cfg.run.channel_max_pages)
        state = repo.get_channel_state(channel.channel)
        last_id = int(state["last_message_id"]) if state is not None and state["last_message_id"] is not None else None
        backfill = (
            channel.backfill_on_first_run
            if channel.backfill_on_first_run is not None
            else self.cfg.run.backfill_on_first_run
        )
        try:
            jobs, new_last = source.fetch_new(last_id, backfill=backfill)
        except Exception as exc:  # noqa: BLE001
            msg = f"{source.name}: {exc}"
            log.error(msg)
            self.stats.errors.append(msg)
            if not self.dry_run:
                repo.set_channel_error(channel.channel)
            return
        log.info("%s: fetched %d posts", source.name, len(jobs))
        for job in jobs:
            self.stats.fetched += 1
            if self.matcher.match_title(job.title) is None:
                self._save_unmatched(job, repo)
                continue
            self.stats.title_matched += 1
            self._process_job(job, repo)
        if not self.dry_run and new_last is not None:
            repo.set_channel_ok(channel.channel, new_last)

    def _run_email(self, repo: Repository) -> None:
        source = EmailAlertSource(self.cfg.email_alerts, timeout=self.cfg.run.request_timeout)
        if not source.configured:
            log.warning(
                "Email alerts are enabled but %s / %s are not set; skipping",
                self.cfg.email_alerts.user_env,
                self.cfg.email_alerts.password_env,
            )
            return
        state = None if self.dry_run else repo.get_email_state(source.mailbox)
        cursor = (
            EmailCursor(uidvalidity=state["uidvalidity"], last_uid=state["last_uid"])
            if state is not None
            else None
        )
        try:
            result = source.fetch_new(cursor)
        except EmailNotConfigured as exc:
            log.warning("%s", exc)
            return
        except Exception as exc:  # noqa: BLE001 - mailbox outage must not stop the run
            msg = f"{source.name}: {exc}"
            log.error(msg)
            self.stats.errors.append(msg)
            if not self.dry_run:
                repo.set_email_error(source.mailbox)
            return
        log.info(
            "%s: inspected %d messages, parsed %d vacancies",
            source.name,
            result.messages,
            len(result.jobs),
        )
        for err in result.errors:
            log.warning("%s: %s", source.name, err)
            self.stats.errors.append(f"{source.name}: {err}")
        for job in result.jobs:
            self.stats.fetched += 1
            if self.matcher.match_title(job.title) is None:
                self._save_unmatched(job, repo)
                continue
            self.stats.title_matched += 1
            self._process_job(job, repo)
        if not self.dry_run:
            repo.set_email_ok(
                source.mailbox, result.cursor.uidvalidity, result.cursor.last_uid
            )

    # -- per-job processing --------------------------------------------------
    def _save_unmatched(self, job: Job, repo: Repository) -> None:
        if self.dry_run:
            return
        repo.save_job(job, status="unmatched", match=MatchResult(matched=False, reason="title"))

    def _process_job(self, job: Job, repo: Repository) -> None:
        res = self.matcher.match(job)
        if not res.matched:
            if not self.dry_run:
                repo.save_job(job, status="unmatched", match=res)
            return

        self.stats.matched += 1
        if self.dry_run:
            if res.skills:
                skills = f"{', '.join(res.skills)} (совпадение скиллов {res.skills_percent}%)"
            elif res.skills_missing:
                skills = f"нет совпадений ({res.skills_percent}%), вакансия подходит по названию"
            else:
                skills = ""
            self.stats.dry_lines.append(
                f"{job.source} | {job.company} | {job.title} | {res.location_note} | skills: {skills} | {job.url}"
            )
            return

        existing = repo.get_vacancy(job.source, job.source_job_id)
        if existing is not None and existing["status"] in ("notified", "baseline"):
            repo.save_job(job, status=existing["status"], match=res)
            return

        is_new = existing is None
        pending_before = existing is not None and existing["status"] == "matched"
        if is_new or not pending_before:
            self.stats.new_matched += 1

        if self.silent_first_run:
            repo.save_job(job, status="baseline", match=res)
            return

        repo.save_job(job, status="matched", match=res)
        if self.notify_enabled:
            self.pending.append((job, res))

    # -- notification --------------------------------------------------------
    def _load_pending_from_db(self, repo: Repository) -> None:
        """Add vacancies left pending by earlier runs (e.g. Telegram was not configured).

        A pending vacancy may already have disappeared from its source listing, so it is
        restored from the database rather than relying on the source returning it again.
        """
        seen = {(job.source, job.source_job_id) for job, _ in self.pending}
        for row in repo.list_pending():
            key = (row["source"], row["source_job_id"])
            if key in seen:
                continue
            job = Job(
                source=row["source"],
                source_job_id=row["source_job_id"],
                company=row["company"],
                title=row["title"],
                url=row["url"],
                locations=json.loads(row["locations"] or "[]"),
                work_mode=WorkMode(row["work_mode"]),
                description=row["description"] or "",
            )
            match = MatchResult(
                matched=True,
                title_rule=row["title_rule"],
                skills=json.loads(row["skills"] or "[]"),
                location_note=row["location_note"] or "",
                reason="ok",
                flagged=bool(row["flagged"]),
                skills_missing=bool(row["skills_missing"]),
                skills_percent=int(row["skills_percent"] or 0),
            )
            self.pending.append((job, match))
            seen.add(key)

    def _notify(self, notifier: TelegramNotifier, repo: Repository) -> None:
        limit = self.cfg.run.max_messages_per_run
        batch = self.pending[:limit]
        if len(self.pending) > len(batch):
            log.info("%d matched vacancies left pending for the next run", len(self.pending) - len(batch))
        for text, jobs in notifier.build_messages(batch):
            try:
                notifier.send(text)
            except NotifierError as exc:
                msg = f"Telegram send failed: {exc}"
                log.error(msg)
                self.stats.errors.append(msg)
                break
            repo.mark_notified([(j.source, j.source_job_id) for j in jobs])
            self.stats.notified += len(jobs)

    # -- output --------------------------------------------------------------
    def _print_summary(self, first_run: bool) -> None:
        mode = "DRY-RUN" if self.dry_run else "run"
        print(
            f"[{mode}] fetched={self.stats.fetched} title_matched={self.stats.title_matched} "
            f"matched={self.stats.matched} new_matched={self.stats.new_matched} "
            f"notified={self.stats.notified} errors={len(self.stats.errors)}"
            + (" first_run" if first_run else "")
        )
        if self.dry_run:
            for line in self.stats.dry_lines:
                print(f"  [match] {line}")
        for err in self.stats.errors:
            print(f"  [error] {err}")
