from __future__ import annotations

import json
from typing import Any

from jobsearch.config import AggregatorSiteConfig, AggregatorsConfig
from jobsearch.models import WorkMode
from jobsearch.sources.aggregators import (
    SmartRecruitersAggregatorSource,
    StepStoneAggregatorSource,
    WorkableAggregatorSource,
    XingAggregatorSource,
)


class FakeHttp:
    def __init__(self, text: dict[str, str] | None = None, json_responses: dict[str, Any] | None = None) -> None:
        self.text = text or {}
        self.json_responses = json_responses or {}
        self.text_calls: list[tuple[str, dict[str, Any]]] = []
        self.json_calls: list[tuple[str, dict[str, Any]]] = {}

    def get_text(self, url: str, **kwargs: Any) -> str:
        self.text_calls.append((url, kwargs))
        value = self.text[url]
        if isinstance(value, Exception):
            raise value
        return value

    def get_json(self, url: str, **kwargs: Any) -> Any:
        self.json_calls.append((url, kwargs))
        value = self.json_responses[url]
        if isinstance(value, Exception):
            raise value
        return value


def _aggregators(queries: list[str], **site: Any) -> AggregatorsConfig:
    return AggregatorsConfig.model_validate(
        {
            "enabled": True,
            "queries": queries,
            "stepstone": {"locations": ["München"], "radius": 30, "max_pages": 2},
            "xing": {"locations": ["München"], "radius": 30, "max_pages": 2},
            "workable": {"locations": [], "max_pages": 2, "delay_seconds": 0},
            "smartrecruiters": {"locations": [], "max_pages": 1},
            **site,
        }
    )


def _stepstone_page(items: list[dict[str, Any]], page: int = 1, page_count: int = 1) -> str:
    state = {
        "searchResults": {
            "items": items,
            "unifiedPagination": {"page": page, "pageCount": page_count},
        }
    }
    return (
        "<html><script>"
        'window.__PRELOADED_STATE__ = window.__PRELOADED_STATE__ || {};\n'
        'window.__PRELOADED_STATE__["app-unifiedResultlist"] = '
        f"{json.dumps(state, ensure_ascii=False)};\n"
        "</script></html>"
    )


def test_stepstone_search_parses_jobs_paginates_and_records_query_error() -> None:
    url1 = "https://www.stepstone.de/jobs/qa-lead/in-m%C3%BCnchen?radius=30&page=1"
    url2 = "https://www.stepstone.de/jobs/qa-lead/in-m%C3%BCnchen?radius=30&page=2"
    page1 = _stepstone_page(
        [
            {
                "harmonisedId": "st-1",
                "id": 1,
                "title": "QA Lead",
                "url": "https://www.stepstone.de/job/1",
                "location": "München",
                "companyName": "Acme GmbH",
                "textSnippet": "Playwright und Testmanagement.",
                "jobBenefitsHtml": "<ul><li>Hybrides Arbeiten</li></ul>",
                "labels": [{"label": "Schnelle Bewerbung"}],
                "datePosted": "2026-12-01T10:00:00Z",
            },
            {"harmonisedId": "", "title": "Broken"},
        ],
        page=1,
        page_count=2,
    )
    page2 = _stepstone_page(
        [
            {
                "harmonisedId": "st-2",
                "id": 2,
                "title": "QA Manager",
                "url": "https://www.stepstone.de/job/2",
                "location": "Hamburg",
                "companyName": "Beta AG",
                "textSnippet": "Qualitätssicherung.",
            },
        ],
        page=2,
        page_count=2,
    )
    http = FakeHttp(text={url1: page1, url2: RuntimeError("timeout")})
    cfg = _aggregators(["QA Lead"])
    src = StepStoneAggregatorSource(cfg, cfg.stepstone, http)  # type: ignore[arg-type]
    jobs = src.list_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "aggregator:stepstone"
    assert job.source_job_id == "st-1"
    assert job.company == "Acme GmbH"
    assert job.title == "QA Lead"
    assert job.locations == ["München"]
    assert job.work_mode == WorkMode.HYBRID
    assert job.url == "https://www.stepstone.de/job/1"
    assert "Playwright" in job.description and "Hybrides Arbeiten" in job.description
    assert "Schnelle Bewerbung" in job.description
    assert job.posted_at == "2026-12-01T10:00:00Z"
    # Page 2 failed: the first page is kept and the error is reported.
    assert len(src.errors) == 1 and "page 2" in src.errors[0]
    assert [url for url, _ in http.text_calls] == [url1, url2]


def test_stepstone_ignores_duplicate_jobs_across_pages() -> None:
    item = {
        "harmonisedId": "same",
        "title": "Test Manager",
        "url": "https://www.stepstone.de/job/same",
        "location": "München",
        "companyName": "Acme",
        "textSnippet": "Test strategy",
    }
    url1 = "https://www.stepstone.de/jobs/test-manager/in-m%C3%BCnchen?radius=30&page=1"
    url2 = "https://www.stepstone.de/jobs/test-manager/in-m%C3%BCnchen?radius=30&page=2"
    http = FakeHttp(
        text={
            url1: _stepstone_page([item], page=1, page_count=2),
            url2: _stepstone_page([item], page=2, page_count=2),
        }
    )
    cfg = _aggregators(["Test Manager"])
    jobs = StepStoneAggregatorSource(cfg, cfg.stepstone, http).list_jobs()  # type: ignore[arg-type]
    assert len(jobs) == 1


XING_HTML = """
<html><body>
<article data-testid="job-search-result">
  <a href="/jobs/muenchen-management-consultant-test-manager-156863359"><h2 data-testid="job-teaser-list-title">Management Consultant Test Manager (m/w/d)</h2></a>
  <p class="job-teaser-list-item-styles__Company-sc-1">QESTIT</p>
  <div class="multi-location-display-styles__Container-sc-1">
    <p><span>München<!-- -->, </span><span>Berlin</span><b>+ 0 weitere</b></p>
  </div>
  <ul class="summary__List-sc-1">
    <li class="summary__Item-sc-1">Teststrategie und Playwright.</li>
    <li class="summary__Item-sc-1">Agile Zusammenarbeit.</li>
  </ul>
  <span>Vollzeit</span><span>95.000 € – 125.000 €</span>
  <span>Einfach bewerben</span>
</article>
<article data-testid="job-search-result">
  <a href="/jobs/munich-qa-manager-158318245"><h2 data-testid="job-teaser-list-title">QA Manager (m/w/d)</h2></a>
  <p class="job-teaser-list-item-styles__Company-sc-1">Beta AG</p>
  <div class="multi-location-display-styles__Container-sc-1"><p>Remote + 2 weitere</p></div>
  <ul class="summary__List-sc-1"><li>Remote work, Jira</li></ul>
</article>
<article data-testid="job-search-result">
  <h2 data-testid="job-teaser-list-title">No link</h2>
</article>
</body></html>
"""


def test_xing_search_parses_articles_and_pagination() -> None:
    http = FakeHttp(text={"https://www.xing.com/jobs/search": XING_HTML})
    cfg = _aggregators(["QA Manager"])
    src = XingAggregatorSource(cfg, cfg.xing, http)  # type: ignore[arg-type]
    jobs = src.list_jobs()

    # Only one page here because the fake returns the same items and dedupe stops paging.
    assert len(jobs) == 2
    first, second = jobs
    assert first.source == "aggregator:xing"
    assert first.source_job_id == "156863359"
    assert first.title == "Management Consultant Test Manager (m/w/d)"
    assert first.company == "QESTIT"
    assert first.locations == ["München", "Berlin"]
    assert first.url == "https://www.xing.com/jobs/muenchen-management-consultant-test-manager-156863359"
    assert first.work_mode == WorkMode.UNKNOWN
    assert "Teststrategie" in first.description and "Vollzeit" in first.description
    assert second.source_job_id == "158318245"
    assert second.locations == ["Remote"]
    assert second.work_mode == WorkMode.REMOTE

    url, kwargs = http.text_calls[0]
    assert url == "https://www.xing.com/jobs/search"
    assert kwargs["params"] == {
        "keywords": "QA Manager",
        "page": 1,
        "location": "München",
        "radius": 30,
    }


def test_workable_global_search_uses_page_token_and_full_description() -> None:
    url = "https://jobs.workable.com/api/v1/jobs"
    calls: list[dict[str, Any]] = []

    class WorkableHttp:
        def get_json(self, url: str, **kwargs: Any) -> Any:
            calls.append(kwargs["params"])
            if "pageToken" not in kwargs["params"]:
                return {
                    "totalSize": 2,
                    "nextPageToken": "token-2",
                    "jobs": [
                        {
                            "id": "w-1",
                            "title": "QA Lead",
                            "company": {"title": "Acme Ltd"},
                            "url": "https://jobs.workable.com/view/w1",
                            "locations": ["Cardiff, Wales, United Kingdom"],
                            "workplace": "hybrid",
                            "description": "<p>Playwright</p>",
                            "requirementsSection": "<p>Agile</p>",
                            "benefitsSection": "<p>Training</p>",
                            "department": "Engineering",
                            "created": "2026-12-14T16:19:57.968Z",
                        }
                    ],
                }
            return {
                "totalSize": 2,
                "jobs": [
                    {
                        "id": "w-2",
                        "title": "Test Manager",
                        "company": {"title": "Beta"},
                        "url": "https://jobs.workable.com/view/w2",
                        "location": {"city": "Berlin", "subregion": "Berlin", "countryName": "Germany"},
                        "workplace": "remote",
                        "description": "<p>Test strategy</p>",
                    }
                ],
            }

    http = WorkableHttp()
    cfg = _aggregators(["QA Manager"])
    src = WorkableAggregatorSource(cfg, cfg.workable, http)  # type: ignore[arg-type]
    jobs = src.list_jobs()

    assert len(jobs) == 2
    assert calls[0] == {"query": "QA Manager", "limit": 20}
    assert calls[1] == {"query": "QA Manager", "limit": 20, "pageToken": "token-2"}
    first, second = jobs
    assert first.source == "aggregator:workable"
    assert first.source_job_id == "w-1"
    assert first.company == "Acme Ltd"
    assert first.work_mode == WorkMode.HYBRID
    assert "Playwright" in first.description and "Agile" in first.description and "Training" in first.description
    assert first.department == "Engineering"
    assert first.posted_at == "2026-12-14T16:19:57.968Z"
    assert second.locations == ["Berlin, Berlin, Germany"]
    assert second.work_mode == WorkMode.REMOTE


def test_smartrecruiters_search_and_detail_description() -> None:
    search_url = "https://jobs.smartrecruiters.com/sr-jobs/search"
    detail_url = "https://api.smartrecruiters.com/v1/companies/Acme/postings/p1"
    search_payload = {
        "totalFound": 2,
        "content": [
            {
                "id": "p1",
                "name": "QA Lead",
                "company": {"identifier": "Acme", "name": "Acme GmbH"},
                "shortLocation": "Munich, Germany",
                "location": {"city": "Munich", "country": "de", "remote": False, "hybrid": True},
                "applyUrl": "https://jobs.smartrecruiters.com/Acme/p1-qa-lead",
                "releasedDate": "2026-12-01T00:00:00Z",
                "actions": {"details": detail_url},
            },
            {
                "id": "p2",
                "name": "QA Manager",
                "company": {"identifier": "Beta", "name": "Beta AG"},
                "shortLocation": "Remote, Germany",
                "location": {"remote": True, "hybrid": False},
                "applyUrl": "https://jobs.smartrecruiters.com/Beta/p2-qa-manager",
            },
            {"id": "", "name": "Broken"},
        ],
    }
    detail_payload = {
        "postingUrl": "https://jobs.smartrecruiters.com/Acme/p1-qa-lead-final",
        "jobAd": {
            "sections": {
                "jobDescription": {"text": "<p>Playwright</p>"},
                "qualifications": {"text": "<ul><li>Agile</li></ul>"},
            }
        },
    }
    calls: list[tuple[str, dict[str, Any]]] = []

    class SrHttp:
        def get_json(self, url: str, **kwargs: Any) -> Any:
            calls.append((url, kwargs))
            if url == search_url:
                return search_payload
            if url == detail_url:
                return detail_payload
            raise AssertionError(url)

    http = SrHttp()
    cfg = _aggregators(["QA Lead", "QA Manager"])
    src = SmartRecruitersAggregatorSource(cfg, cfg.smartrecruiters, http)  # type: ignore[arg-type]
    jobs = src.list_jobs()

    assert len(jobs) == 2
    assert calls[0][1]["params"] == {"keyword": '"QA Lead"'}
    assert calls[1][1]["params"] == {"keyword": '"QA Manager"'}
    first, second = jobs
    assert first.source == "aggregator:smartrecruiters"
    assert first.company == "Acme GmbH"
    assert first.locations == ["Munich, Germany"]
    assert first.work_mode == WorkMode.HYBRID
    assert second.locations == ["Remote, Germany"]
    assert second.work_mode == WorkMode.REMOTE

    desc = src.fetch_description(first)
    assert "Playwright" in desc and "Agile" in desc
    assert first.url == "https://jobs.smartrecruiters.com/Acme/p1-qa-lead-final"


def test_aggregator_stops_after_two_consecutive_failed_queries() -> None:
    http = FakeHttp(text={})
    cfg = _aggregators(["QA Lead", "QA Manager", "Test Lead"])
    src = StepStoneAggregatorSource(cfg, cfg.stepstone, http)  # type: ignore[arg-type]
    assert src.list_jobs() == []
    assert len(src.errors) == 2
    assert len(http.text_calls) == 2


def test_aggregations_queries_skip_blank_values() -> None:
    cfg = _aggregators(["  QA Lead  ", "", "   "])
    assert StepStoneAggregatorSource(
        cfg,
        AggregatorSiteConfig(locations=["München"]),
        FakeHttp(),  # type: ignore[arg-type]
    )._queries() == ["QA Lead"]
