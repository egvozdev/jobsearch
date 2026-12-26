from __future__ import annotations

import json
from typing import Any

import pytest

from jobsearch.config import CompanyConfig
from jobsearch.models import WorkMode
from jobsearch.sources import SOURCE_TYPES, SourceError
from jobsearch.sources.ashby import AshbySource
from jobsearch.sources.greenhouse import GreenhouseSource
from jobsearch.sources.smartrecruiters import SmartRecruitersSource
from jobsearch.sources.workable import WorkableSource


class FakeHttp:
    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def get_json(self, url: str, **kwargs: Any) -> Any:
        self.calls.append(url)
        if url not in self.responses:
            raise RuntimeError(f"unexpected url {url}")
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return value


def test_source_registry() -> None:
    assert SOURCE_TYPES["greenhouse"] is GreenhouseSource
    assert SOURCE_TYPES["ashby"] is AshbySource
    assert SOURCE_TYPES["smartrecruiters"] is SmartRecruitersSource
    assert SOURCE_TYPES["workable"] is WorkableSource


def test_greenhouse_parses_jobs() -> None:
    payload = {
        "jobs": [
            {
                "id": 1,
                "title": "QA Lead",
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                "location": {"name": "Munich, Germany"},
                "content": "&lt;p&gt;We need &lt;b&gt;Playwright&lt;/b&gt;.&lt;/p&gt;",
                "departments": [{"name": "Quality"}],
                "updated_at": "2026-12-01T00:00:00Z",
            },
            {"id": 2, "title": "", "absolute_url": "https://x"},
        ]
    }
    http = FakeHttp({"https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true": payload})
    src = GreenhouseSource(CompanyConfig(name="Acme", source="greenhouse", board="acme"), http)  # type: ignore[arg-type]
    jobs = src.list_jobs()
    assert len(jobs) == 1
    j = jobs[0]
    assert j.source == "greenhouse:acme"
    assert j.source_job_id == "1"
    assert j.title == "QA Lead"
    assert j.locations == ["Munich, Germany"]
    assert j.description == "We need Playwright."
    assert j.department == "Quality"
    assert j.work_mode == WorkMode.UNKNOWN


def test_greenhouse_wraps_errors() -> None:
    http = FakeHttp({})
    src = GreenhouseSource(CompanyConfig(name="Acme", source="greenhouse", board="acme"), http)  # type: ignore[arg-type]
    with pytest.raises(SourceError):
        src.list_jobs()


def test_ashby_parses_remote_and_secondary_locations() -> None:
    payload = {
        "jobs": [
            {
                "id": "a1",
                "title": "QA Manager",
                "location": "Germany",
                "secondaryLocations": [{"location": "Poland"}, {"location": "Germany"}],
                "workplaceType": "Remote",
                "isRemote": True,
                "isListed": True,
                "jobUrl": "https://jobs.ashbyhq.com/acme/a1",
                "descriptionPlain": "Playwright",
                "department": "QA",
                "publishedAt": "2026-12-01",
            },
            {
                "id": "a2",
                "title": "QA Lead",
                "location": "Munich",
                "workplaceType": "Hybrid",
                "isRemote": False,
                "isListed": True,
                "jobUrl": "https://jobs.ashbyhq.com/acme/a2",
                "descriptionHtml": "<p>Agile</p>",
            },
            {
                "id": "a3",
                "title": "Unlisted",
                "location": "Munich",
                "isListed": False,
                "jobUrl": "https://jobs.ashbyhq.com/acme/a3",
            },
        ]
    }
    http = FakeHttp({"https://api.ashbyhq.com/posting-api/job-board/acme": payload})
    src = AshbySource(CompanyConfig(name="Acme", source="ashby", board="acme"), http)  # type: ignore[arg-type]
    jobs = src.list_jobs()
    assert [j.source_job_id for j in jobs] == ["a1", "a2"]
    assert jobs[0].work_mode == WorkMode.REMOTE
    assert jobs[0].locations == ["Germany", "Poland"]
    assert jobs[0].posted_at == "2026-12-01"
    assert jobs[1].work_mode == WorkMode.HYBRID
    assert jobs[1].description == "Agile"


def test_smartrecruiters_list_and_detail() -> None:
    list_url = "https://api.smartrecruiters.com/v1/companies/acme/postings?limit=100&offset=0"
    detail_url = "https://api.smartrecruiters.com/v1/companies/acme/postings/p1"
    list_payload = {
        "totalFound": 1,
        "content": [
            {
                "id": "p1",
                "name": "QA Lead",
                "location": {"fullLocation": "Munich, Germany", "remote": False, "hybrid": True},
                "releasedDate": "2026-12-01",
                "ref": "https://api.smartrecruiters.com/v1/companies/acme/postings/p1",
            }
        ],
    }
    detail_payload = {
        "postingUrl": "https://jobs.smartrecruiters.com/acme/p1",
        "jobAd": {
            "sections": {
                "jobDescription": {"text": "<p>Playwright</p>"},
                "qualifications": {"text": "<ul><li>Agile</li></ul>"},
            }
        },
    }
    http = FakeHttp({list_url: list_payload, detail_url: detail_payload})
    src = SmartRecruitersSource(CompanyConfig(name="Acme", source="smartrecruiters", board="acme"), http)  # type: ignore[arg-type]
    jobs = src.list_jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert job.work_mode == WorkMode.HYBRID
    assert job.description == ""
    assert job.url == "https://jobs.smartrecruiters.com/acme/p1"
    desc = src.fetch_description(job)
    assert desc == "Playwright\nAgile"
    assert http.calls == [list_url, detail_url]


def test_smartrecruiters_paginates() -> None:
    def page(offset: int, count: int, total: int) -> dict[str, Any]:
        return {
            "totalFound": total,
            "content": [
                {
                    "id": f"p{offset + i}",
                    "name": "QA Lead",
                    "location": {"fullLocation": "Munich"},
                }
                for i in range(count)
            ],
        }

    base = "https://api.smartrecruiters.com/v1/companies/acme/postings?limit=100&offset="
    http = FakeHttp({base + "0": page(0, 100, 150), base + "100": page(100, 50, 150)})
    src = SmartRecruitersSource(CompanyConfig(name="Acme", source="smartrecruiters", board="acme"), http)  # type: ignore[arg-type]
    jobs = src.list_jobs()
    assert len(jobs) == 150
    assert http.calls == [base + "0", base + "100"]


def test_workable_empty_and_jobs() -> None:
    url = "https://apply.workable.com/api/v1/widget/accounts/acme?details=true"
    http = FakeHttp({url: {"name": "Acme", "jobs": []}})
    src = WorkableSource(CompanyConfig(name="Acme", source="workable", board="acme"), http)  # type: ignore[arg-type]
    assert src.list_jobs() == []

    http = FakeHttp(
        {
            url: {
                "jobs": [
                    {
                        "shortcode": "ABC",
                        "title": "QA Lead",
                        "city": "Munich",
                        "country": "Germany",
                        "workplace": "hybrid",
                        "url": "https://apply.workable.com/acme/j/ABC/",
                    }
                ]
            }
        }
    )
    jobs = WorkableSource(CompanyConfig(name="Acme", source="workable", board="acme"), http).list_jobs()  # type: ignore[arg-type]
    assert len(jobs) == 1
    assert jobs[0].work_mode == WorkMode.HYBRID
    assert jobs[0].locations == ["Munich, Germany"]
