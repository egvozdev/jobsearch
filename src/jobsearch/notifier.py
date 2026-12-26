from __future__ import annotations

import html
import logging
import os

import httpx

from .config import AppConfig
from .models import Job, MatchResult

log = logging.getLogger(__name__)


class NotifierError(Exception):
    pass


class TelegramNotifier:
    """Sends vacancy digests via Telegram Bot API (outbound only)."""

    def __init__(self, cfg: AppConfig, http: httpx.Client | None = None) -> None:
        self.cfg = cfg
        self.token = os.environ.get(cfg.telegram.bot_token_env, "").strip()
        self.chat_id = (cfg.telegram.chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
        self._http = http

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    # -- formatting ----------------------------------------------------------
    def format_job(self, job: Job, match: MatchResult) -> str:
        lines = [f"🆕 <b>{html.escape(job.company)}</b> — <b>{html.escape(job.title)}</b>"]
        if match.location_note:
            flag = "⚠️ " if match.flagged else ""
            lines.append(f"📍 {flag}{html.escape(match.location_note)}")
        if match.skills:
            lines.append(
                f"🧩 Навыки: {html.escape(', '.join(match.skills))} "
                f"(совпадение скиллов {match.skills_percent}%)"
            )
        elif match.skills_missing:
            lines.append(f"⚠️ Навыки: совпадений нет ({match.skills_percent}%)")
        url = html.escape(job.url, quote=True)
        lines.append(f'🔗 <a href="{url}">{url}</a>')
        return "\n".join(lines)

    def build_messages(self, items: list[tuple[Job, MatchResult]]) -> list[tuple[str, list[Job]]]:
        """Pack vacancies into messages without exceeding Telegram's length limit."""
        limit = self.cfg.telegram.max_message_length
        messages: list[tuple[str, list[Job]]] = []
        blocks: list[str] = []
        jobs: list[Job] = []
        size = 0

        def flush() -> None:
            nonlocal blocks, jobs, size
            if blocks:
                messages.append(("\n\n".join(blocks), jobs))
            blocks, jobs, size = [], [], 0

        for job, match in items:
            block = self.format_job(job, match)
            if len(block) > limit:
                block = block[: limit - 1] + "…"
            extra = len(block) + (2 if blocks else 0)
            if blocks and size + extra > limit:
                flush()
                extra = len(block)
            blocks.append(block)
            jobs.append(job)
            size += extra
        flush()
        return messages

    # -- sending -------------------------------------------------------------
    def _post(self, text: str) -> None:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": self.cfg.telegram.disable_notification,
        }
        try:
            if self._http is not None:
                resp = self._http.post(url, json=payload, timeout=20)
            else:
                resp = httpx.post(url, json=payload, timeout=20)
        except httpx.HTTPError as exc:
            raise NotifierError(f"Telegram request failed: {exc}") from exc
        if resp.status_code != 200:
            raise NotifierError(f"Telegram HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise NotifierError(f"Telegram returned non-JSON: {resp.text[:200]}") from exc
        if not data.get("ok"):
            raise NotifierError(f"Telegram API error: {data}")

    def send(self, text: str) -> None:
        if not self.configured:
            raise NotifierError(
                f"Telegram is not configured: set {self.cfg.telegram.bot_token_env} and chat_id"
            )
        self._post(text)
