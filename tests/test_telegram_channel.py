from __future__ import annotations

import os
from pathlib import Path

import pytest

from jobsearch.config import ChannelConfig
from jobsearch.http import HttpClient
from jobsearch.sources.telegram_channel import (
    TelegramChannelSource,
    TgMessage,
    message_to_job,
    parse_channel_page,
    pick_vacancy_link,
)

TGPROBE = Path(os.environ.get("TEMP", "")) / "tgprobe"
HAS_SAMPLES = (TGPROBE / "forallqa.html").exists()


SAMPLE_HTML = """
<html><body>
<div class="tgme_widget_message" data-post="demo/101">
  <div class="tgme_widget_message_text">
    QA Team Lead в Acme — международная компания<br/>
    Remote work (Poland or Georgia).<br/>
    Требования: Playwright, Agile.<br/>
    <a href="https://jobs.ashbyhq.com/acme/123">Job description</a>
    <a href="https://t.me/demo/101">ссылка на пост</a>
  </div>
  <time datetime="2026-12-20T10:00:00+00:00"></time>
</div>
<div class="tgme_widget_message" data-post="demo/102">
  <div class="tgme_widget_message_photo_wrap"></div>
</div>
<div class="tgme_widget_message" data-post="demo/103">
  <div class="tgme_widget_message_text">
    #vacancy #Remote<br/>
    Head of QA<br/>
    Гибрид (Мюнхен)<br/>
  </div>
  <time datetime="2026-12-21T11:00:00+00:00"></time>
</div>
<div class="tgme_widget_message" data-post="demo/99">
  <div class="tgme_widget_message_text">Руководитель проектов</div>
</div>
</body></html>
"""


def test_parse_channel_page_basic() -> None:
    msgs = parse_channel_page(SAMPLE_HTML, "demo")
    assert [m.message_id for m in msgs] == [99, 101, 103]
    by_id = {m.message_id: m for m in msgs}
    assert by_id[101].links == [
        "https://jobs.ashbyhq.com/acme/123",
        "https://t.me/demo/101",
    ]
    assert by_id[101].datetime == "2026-12-20T10:00:00+00:00"
    assert by_id[101].has_photo is False
    assert by_id[103].text.startswith("#vacancy #Remote")
    assert by_id[99].links == []


def test_pick_vacancy_link() -> None:
    post = "https://t.me/demo/1"
    assert pick_vacancy_link([], post) == post
    assert pick_vacancy_link(["https://t.me/x"], post) == post
    assert pick_vacancy_link(["https://example.com/some", "https://jobs.lever.co/a/1"], post) == "https://jobs.lever.co/a/1"
    assert pick_vacancy_link(["https://example.com/some"], post) == "https://example.com/some"


def test_message_to_job() -> None:
    msgs = parse_channel_page(SAMPLE_HTML, "demo")
    job = message_to_job(msgs[1], "@demo")
    assert job.source == "tg:demo"
    assert job.source_job_id == "101"
    assert job.title == "QA Team Lead"
    assert job.work_mode.value == "remote"
    assert job.url == "https://jobs.ashbyhq.com/acme/123"
    assert job.raw["post_url"] == "https://t.me/demo/101"


@pytest.mark.skipif(not HAS_SAMPLES, reason="no downloaded telegram pages")
def test_real_forallqa_page() -> None:
    html_text = (TGPROBE / "forallqa.html").read_text(encoding="utf-8")
    msgs = parse_channel_page(html_text, "forallqa")
    assert len(msgs) >= 15
    ids = [m.message_id for m in msgs]
    assert ids == sorted(ids)
    assert any(m.links for m in msgs)


class _FakeHttp:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def get_text(self, url: str, **kwargs) -> str:
        self.calls.append(url)
        return self.pages[url]


def _page(ids: list[int]) -> str:
    parts = []
    for i in ids:
        parts.append(
            f'<div class="tgme_widget_message" data-post="demo/{i}">'
            f'<div class="tgme_widget_message_text">QA Lead #{i}</div></div>'
        )
    return "<html><body>" + "".join(parts) + "</body></html>"


def test_fetch_new_first_run_backfill() -> None:
    pages = {"https://t.me/s/demo": _page(list(range(1, 31)))}
    http = _FakeHttp(pages)
    src = TelegramChannelSource(ChannelConfig(channel="demo", name="Demo"), http)  # type: ignore[arg-type]
    jobs, new_last = src.fetch_new(None, backfill=20)
    assert [j.source_job_id for j in jobs] == [str(i) for i in range(11, 31)]
    assert new_last == 30
    assert http.calls == ["https://t.me/s/demo"]


def test_fetch_new_incremental_paginates() -> None:
    # latest page: 41..60; before=41 -> 21..40; before=21 -> 1..20
    pages = {
        "https://t.me/s/demo": _page(list(range(41, 61))),
        "https://t.me/s/demo?before=41": _page(list(range(21, 41))),
        "https://t.me/s/demo?before=21": _page(list(range(1, 21))),
    }
    http = _FakeHttp(pages)
    src = TelegramChannelSource(ChannelConfig(channel="demo"), http, max_pages=5)  # type: ignore[arg-type]
    jobs, new_last = src.fetch_new(45, backfill=20)
    assert [j.source_job_id for j in jobs] == [str(i) for i in range(46, 61)]
    assert new_last == 60
    # two extra pages fetched: before=41 (min 41 > 46? no -> wait: min=41 <= 46 -> stop)
    assert http.calls == ["https://t.me/s/demo"]


def test_fetch_new_incremental_needs_second_page() -> None:
    pages = {
        "https://t.me/s/demo": _page(list(range(41, 61))),
        "https://t.me/s/demo?before=41": _page(list(range(21, 41))),
        "https://t.me/s/demo?before=21": _page(list(range(1, 21))),
    }
    http = _FakeHttp(pages)
    src = TelegramChannelSource(ChannelConfig(channel="demo"), http, max_pages=5)  # type: ignore[arg-type]
    jobs, new_last = src.fetch_new(38, backfill=20)
    assert [j.source_job_id for j in jobs] == [str(i) for i in range(39, 61)]
    assert new_last == 60
    # Only one extra page is needed to cover everything after id 38.
    assert http.calls == ["https://t.me/s/demo", "https://t.me/s/demo?before=41"]


def test_fetch_new_nothing_new() -> None:
    pages = {"https://t.me/s/demo": _page(list(range(41, 61)))}
    http = _FakeHttp(pages)
    src = TelegramChannelSource(ChannelConfig(channel="demo"), http)  # type: ignore[arg-type]
    jobs, new_last = src.fetch_new(60, backfill=20)
    assert jobs == []
    assert new_last == 60
