from __future__ import annotations

from pathlib import Path

import pytest

from jobsearch.config import AppConfig
from jobsearch.models import Job, MatchResult
from jobsearch.notifier import NotifierError, TelegramNotifier


@pytest.fixture
def cfg() -> AppConfig:
    return AppConfig.model_validate(
        {
            "telegram": {"max_message_length": 400, "chat_id": "-100123"},
            "titles": {"include": [r"\bqa\s+lead\b"]},
            "location": {"home_aliases": ["munich"]},
        }
    )


def job(i: int) -> Job:
    return Job(
        source="tg:demo",
        source_job_id=str(i),
        company="Demo & Co",
        title=f"QA Lead #{i}",
        url=f"https://example.com/job/{i}?a=1&b=2",
        description="",
    )


def match() -> MatchResult:
    return MatchResult(
        matched=True,
        skills=["playwright", "agile"],
        skills_percent=67,
        location_note="Remote (worldwide)",
    )


def test_format_job_escapes_html(cfg: AppConfig) -> None:
    text = TelegramNotifier(cfg).format_job(job(1), match())
    assert "Demo &amp; Co" in text
    assert "QA Lead #1" in text
    assert "https://example.com/job/1?a=1&amp;b=2" in text
    assert "🧩 Навыки: playwright, agile (совпадение скиллов 67%)" in text
    assert "Remote (worldwide)" in text


def test_format_flags_restrictions(cfg: AppConfig) -> None:
    m = MatchResult(matched=True, location_note="Remote (Poland)", flagged=True)
    text = TelegramNotifier(cfg).format_job(job(1), m)
    assert "⚠️ Remote (Poland)" in text


def test_format_adds_comment_when_no_skills_matched(cfg: AppConfig) -> None:
    m = MatchResult(
        matched=True,
        skills=[],
        skills_missing=True,
        skills_percent=0,
        location_note="Berlin, Germany (work mode unknown)",
    )
    text = TelegramNotifier(cfg).format_job(job(1), m)
    assert "⚠️ Навыки: совпадений нет (0%)" in text
    assert "🧩" not in text
    assert "Berlin, Germany (work mode unknown)" in text


def test_no_skills_comment_when_skills_matched(cfg: AppConfig) -> None:
    text = TelegramNotifier(cfg).format_job(job(1), match())
    assert "совпадений нет" not in text


def test_build_messages_respects_limit(cfg: AppConfig) -> None:
    items = [(job(i), match()) for i in range(1, 20)]
    messages = TelegramNotifier(cfg).build_messages(items)
    assert len(messages) > 1
    all_jobs: list[Job] = []
    for text, jobs in messages:
        assert len(text) <= 400
        all_jobs.extend(jobs)
    assert [j.source_job_id for j in all_jobs] == [str(i) for i in range(1, 20)]
    # Every block is intact (no job split between messages).
    for text, _ in messages:
        assert text.count("🆕") >= 1


def test_build_messages_truncates_single_oversized_block(cfg: AppConfig) -> None:
    tiny = cfg.model_copy(deep=True)
    tiny.telegram.max_message_length = 80
    messages = TelegramNotifier(tiny).build_messages([(job(1), match())])
    assert len(messages) == 1
    assert len(messages[0][0]) <= 80


def test_send_requires_configuration(cfg: AppConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    notifier = TelegramNotifier(cfg)
    assert notifier.configured is False
    with pytest.raises(NotifierError):
        notifier.send("hi")


class _Resp:
    def __init__(self, status: int, data: dict) -> None:
        self.status_code = status
        self._data = data
        self.text = str(data)

    def json(self) -> dict:
        return self._data


class _PostHttp:
    def __init__(self, resp: _Resp) -> None:
        self.resp = resp
        self.calls: list[tuple[str, dict]] = []

    def post(self, url: str, json: dict | None = None, timeout: float = 20) -> _Resp:
        self.calls.append((url, json or {}))
        return self.resp


def test_send_posts_to_bot_api(cfg: AppConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    http = _PostHttp(_Resp(200, {"ok": True}))
    notifier = TelegramNotifier(cfg, http=http)  # type: ignore[arg-type]
    assert notifier.configured is True
    notifier.send("hello")
    url, payload = http.calls[0]
    assert url == "https://api.telegram.org/bot123:abc/sendMessage"
    assert payload["chat_id"] == "-100123"
    assert payload["parse_mode"] == "HTML"
    assert payload["text"] == "hello"


def test_send_reports_api_errors(cfg: AppConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    http = _PostHttp(_Resp(400, {"ok": False, "description": "Bad Request: chat not found"}))
    notifier = TelegramNotifier(cfg, http=http)  # type: ignore[arg-type]
    with pytest.raises(NotifierError, match="chat not found"):
        notifier.send("hello")
