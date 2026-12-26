from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from ..config import ChannelConfig
from ..http import HttpClient
from ..models import Job, WorkMode
from ..normalize import derive_title, detect_work_mode
from .base import SourceError

_JOB_LIKE_LINK = re.compile(
    r"(jobs?/|/jobs?\b|careers?|greenhouse|lever\.co|ashbyhq|smartrecruiters|"
    r"workable|hh\.ru|lnkd\.in|notion\.|forms\.|docs\.google)",
    re.IGNORECASE,
)
_TELEGRAM_HREF = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me|telegram\.org)/", re.IGNORECASE)


@dataclass
class TgMessage:
    channel: str
    message_id: int
    text: str
    links: list[str] = field(default_factory=list)
    datetime: str | None = None
    has_photo: bool = False


def parse_channel_page(html_text: str, channel: str) -> list[TgMessage]:
    """Parse a public t.me/s/<channel> preview page into messages (ascending by id)."""
    soup = BeautifulSoup(html_text or "", "html.parser")
    found: dict[int, TgMessage] = {}
    for widget in soup.select("div.tgme_widget_message"):
        post_attr = widget.get("data-post")
        if not post_attr or "/" not in str(post_attr):
            continue
        try:
            message_id = int(str(post_attr).rsplit("/", 1)[1])
        except ValueError:
            continue
        text_el = widget.select_one(".tgme_widget_message_text")
        text = text_el.get_text("\n", strip=True) if text_el is not None else ""
        if not text.strip():
            # Photo/video-only posts have no vacancy text to match against.
            continue
        links: list[str] = []
        if text_el is not None:
            for a in text_el.select("a[href]"):
                href = str(a.get("href") or "")
                if href.startswith(("http://", "https://")) and href not in links:
                    links.append(href)
        time_el = widget.select_one("time[datetime]")
        found[message_id] = TgMessage(
            channel=channel,
            message_id=message_id,
            text=text,
            links=links,
            datetime=str(time_el.get("datetime")) if time_el is not None and time_el.get("datetime") else None,
            has_photo=widget.select_one(".tgme_widget_message_photo_wrap") is not None,
        )
    return sorted(found.values(), key=lambda m: m.message_id)


def pick_vacancy_link(links: list[str], post_url: str) -> str:
    """Prefer an external job-like link; fall back to the original post."""
    external = [l for l in links if not _TELEGRAM_HREF.search(l)]
    for link in external:
        if _JOB_LIKE_LINK.search(link):
            return link
    if external:
        return external[0]
    return post_url


def message_to_job(msg: TgMessage, company: str) -> Job:
    post_url = f"https://t.me/{msg.channel}/{msg.message_id}"
    title = derive_title(msg.text) or msg.text.strip()[:120]
    mode: WorkMode = detect_work_mode(msg.text)
    return Job(
        source=f"tg:{msg.channel}",
        source_job_id=str(msg.message_id),
        company=company,
        title=title,
        url=pick_vacancy_link(msg.links, post_url),
        locations=[],
        work_mode=mode,
        description=msg.text,
        posted_at=msg.datetime,
        raw={"post_url": post_url, "links": msg.links, "has_photo": msg.has_photo},
    )


class TelegramChannelSource:
    """Reads a public Telegram channel via its web preview (t.me/s/<channel>)."""

    BASE = "https://t.me/s/{channel}"

    def __init__(self, cfg: ChannelConfig, http: HttpClient, max_pages: int = 5) -> None:
        self.cfg = cfg
        self.http = http
        self.max_pages = max(1, max_pages)
        self.name = f"tg:{cfg.channel}"
        self.company = cfg.name or f"@{cfg.channel}"

    def _fetch_page(self, before: int | None = None) -> list[TgMessage]:
        url = self.BASE.format(channel=self.cfg.channel)
        if before is not None:
            url += f"?before={before}"
        try:
            html_text = self.http.get_text(url)
        except Exception as exc:
            raise SourceError(f"t.me/s/{self.cfg.channel}: {exc}") from exc
        return parse_channel_page(html_text, self.cfg.channel)

    def fetch_new(self, last_message_id: int | None, backfill: int = 20) -> tuple[list[Job], int | None]:
        latest = self._fetch_page()
        if not latest:
            raise SourceError(
                f"t.me/s/{self.cfg.channel}: no posts parsed "
                "(not a public channel, preview disabled, or channel is empty)"
            )

        if last_message_id is None:
            ordered = sorted(latest, key=lambda m: m.message_id)
            selected = ordered[-backfill:] if backfill > 0 else ordered
            new_last = max((m.message_id for m in selected), default=None)
        else:
            collected = {m.message_id: m for m in latest}
            page = latest
            pages = 1
            while page:
                min_id = min(m.message_id for m in page)
                if min_id <= last_message_id + 1 or pages >= self.max_pages:
                    break
                page = self._fetch_page(before=min_id)
                if not page:
                    break
                pages += 1
                for m in page:
                    collected[m.message_id] = m
            selected = sorted(
                (m for m in collected.values() if m.message_id > last_message_id),
                key=lambda m: m.message_id,
            )
            new_last = max([last_message_id] + [m.message_id for m in selected])

        jobs = [
            message_to_job(m, self.company)
            for m in selected
            if m.text.strip()
        ]
        return jobs, new_last
