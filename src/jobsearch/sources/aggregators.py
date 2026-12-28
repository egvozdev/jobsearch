from __future__ import annotations

import html as html_lib
import json
import logging
import re
import time
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from bs4 import BeautifulSoup

from ..config import AggregatorSiteConfig, AggregatorsConfig
from ..http import HttpClient
from ..models import Job, WorkMode
from ..normalize import detect_work_mode, html_to_text
from .base import SourceError

log = logging.getLogger(__name__)

_SPACES_RE = re.compile(r"\s+")


def _clean(value: Any) -> str:
    if value is None:
        return ""
    text = html_lib.unescape(str(value)).replace("\u00a0", " ")
    return _SPACES_RE.sub(" ", text).strip()


class AggregatorSource:
    """Base class for global keyword searches across an aggregator.

    Each provider implements ``list_jobs`` and collects non-fatal per-query
    errors in ``self.errors`` so one failed query does not hide the rest.
    """

    provider = ""
    REQUEST_TIMEOUT = 15.0
    MAX_CONSECUTIVE_FAILED_QUERIES = 2

    def __init__(
        self,
        cfg: AggregatorsConfig,
        site: AggregatorSiteConfig,
        http: HttpClient,
    ) -> None:
        self.cfg = cfg
        self.site = site
        self.http = http
        self.name = f"aggregator:{self.provider}"
        self.errors: list[str] = []

    def list_jobs(self) -> list[Job]:
        raise NotImplementedError

    def fetch_description(self, job: Job) -> str:
        return job.description

    def _queries(self) -> list[str]:
        return [_clean(q) for q in self.cfg.queries if _clean(q)]

    def _locations(self) -> list[str]:
        return [_clean(loc) for loc in self.site.locations if _clean(loc)]

    def _record_error(self, context: str, exc: Exception) -> None:
        message = f"{self.provider} {context}: {exc}"
        log.warning("%s", message)
        self.errors.append(message)


# ---------------------------------------------------------------------------
# StepStone
# ---------------------------------------------------------------------------

class StepStoneAggregatorSource(AggregatorSource):
    """StepStone Germany public search results page (server-rendered state)."""

    provider = "stepstone"
    BASE_URL = "https://www.stepstone.de/jobs"
    _STATE_RE = re.compile(
        r'window\.__PRELOADED_STATE__\["app-unifiedResultlist"\]\s*=\s*(\{.*?\})\s*;?\s*</script>',
        re.S,
    )

    def _search_url(self, query: str, location: str, page: int) -> str:
        keyword = quote(re.sub(r"\s+", "-", query.strip().lower()), safe="-")
        path = keyword
        if location:
            loc = quote(re.sub(r"\s+", "-", location.strip().lower()), safe="-")
            path += f"/in-{loc}"
        params = urlencode({"radius": self.site.radius, "page": page})
        return f"{self.BASE_URL}/{path}?{params}"

    def _fetch_state(self, query: str, location: str, page: int) -> dict[str, Any]:
        url = self._search_url(query, location, page)
        page_html = self.http.get_text(
            url,
            headers={"Accept-Language": "de-DE,de;q=0.9,en;q=0.8"},
            timeout=self.REQUEST_TIMEOUT,
        )
        match = self._STATE_RE.search(page_html)
        if match is None:
            raise SourceError("resultlist state not found in StepStone response")
        try:
            data = json.loads(match.group(1))
        except ValueError as exc:
            raise SourceError(f"invalid StepStone resultlist state: {exc}") from exc
        if not isinstance(data, dict):
            raise SourceError("unexpected StepStone resultlist state")
        return data

    @staticmethod
    def _to_job(item: dict[str, Any], query: str, location: str) -> Job | None:
        sid = _clean(item.get("harmonisedId") or item.get("id"))
        title = _clean(item.get("title"))
        url = _clean(item.get("url"))
        if not sid or not title or not url:
            return None
        company = _clean(item.get("companyName")) or "StepStone"
        job_location = _clean(item.get("location"))
        locations = [job_location] if job_location else []

        parts: list[str] = []
        snippet = _clean(item.get("textSnippet"))
        if snippet:
            parts.append(snippet)
        benefits = html_to_text(item.get("jobBenefitsHtml") or "")
        if benefits:
            parts.append(benefits)
        labels = [
            _clean(label.get("label"))
            for label in (item.get("labels") or [])
            if isinstance(label, dict) and _clean(label.get("label"))
        ]
        salary = item.get("unifiedSalary") or {}
        if isinstance(salary, dict):
            if _clean(salary.get("description")):
                labels.append(_clean(salary.get("description")))
            elif salary.get("min") or salary.get("max"):
                labels.append(
                    f"{salary.get('min') or '?'} - {salary.get('max') or '?'} "
                    f"{salary.get('currency') or ''} ({salary.get('period') or ''})".strip()
                )
        if labels:
            parts.append(" | ".join(labels))
        description = "\n".join(parts)
        mode = detect_work_mode("\n".join([title, job_location, description]))
        posted_at = _clean(item.get("datePosted") or item.get("publishFromDate")) or None
        return Job(
            source=f"aggregator:{StepStoneAggregatorSource.provider}",
            source_job_id=sid,
            company=company,
            title=title,
            url=url,
            locations=locations,
            work_mode=mode,
            description=description,
            posted_at=posted_at,
            raw={"query": query, "search_location": location},
        )

    def list_jobs(self) -> list[Job]:
        jobs: list[Job] = []
        seen: set[str] = set()
        locations = self._locations() or [""]
        max_pages = max(1, self.site.max_pages)
        consecutive_failures = 0
        for query in self._queries():
            for location in locations:
                page = 1
                failed_first_page = False
                while page <= max_pages:
                    try:
                        state = self._fetch_state(query, location, page)
                    except Exception as exc:  # noqa: BLE001 - one query must not stop the scan
                        self._record_error(f"{query!r} page {page}", exc)
                        if page == 1:
                            failed_first_page = True
                        break
                    if page == 1:
                        consecutive_failures = 0
                    search = state.get("searchResults") or {}
                    items = search.get("items") or []
                    if not items:
                        break
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        job = self._to_job(item, query, location)
                        if job is None or job.source_job_id in seen:
                            continue
                        seen.add(job.source_job_id)
                        jobs.append(job)
                    pagination = search.get("unifiedPagination") or {}
                    try:
                        page_count = int(pagination.get("pageCount") or 1)
                    except (TypeError, ValueError):
                        page_count = 1
                    if page >= page_count:
                        break
                    page += 1
                if failed_first_page:
                    consecutive_failures += 1
                    if consecutive_failures >= self.MAX_CONSECUTIVE_FAILED_QUERIES:
                        log.warning(
                            "%s: stopping after %d failed queries",
                            self.name,
                            consecutive_failures,
                        )
                        return jobs
        return jobs


# ---------------------------------------------------------------------------
# XING
# ---------------------------------------------------------------------------

class XingAggregatorSource(AggregatorSource):
    """XING public job search page."""

    provider = "xing"
    SEARCH_URL = "https://www.xing.com/jobs/search"
    _JOB_HREF_RE = re.compile(r"/jobs/[^?#]+-(\d+)(?:[?#]|$)")
    _LOCATION_OVERFLOW_RE = re.compile(r"\s*\+\s*\d+\s+weitere.*$", re.IGNORECASE)

    def _fetch_articles(self, query: str, location: str, page: int) -> list[Any]:
        params: dict[str, Any] = {"keywords": query, "page": page}
        if location:
            params["location"] = location
        if self.site.radius:
            params["radius"] = self.site.radius
        page_html = self.http.get_text(
            self.SEARCH_URL,
            params=params,
            headers={"Accept-Language": "de-DE,de;q=0.9,en;q=0.8"},
            timeout=self.REQUEST_TIMEOUT,
        )
        soup = BeautifulSoup(page_html, "html.parser")
        return soup.select('article[data-testid="job-search-result"]')

    def _parse_article(self, article: Any, query: str, location: str) -> Job | None:
        title_el = article.select_one('[data-testid="job-teaser-list-title"]')
        if title_el is None:
            title_el = article.find("h2")
        if title_el is None:
            return None
        title = _clean(title_el.get_text(" "))
        if not title:
            return None

        href = ""
        match = None
        for anchor in article.find_all("a", href=True):
            candidate = str(anchor.get("href") or "").strip()
            found = self._JOB_HREF_RE.search(candidate)
            if found is not None:
                href = candidate
                match = found
                break
        if not href or match is None:
            return None
        sid = match.group(1)
        url = urljoin("https://www.xing.com", href)

        company_el = article.select_one('p[class*="Company"]')
        company = _clean(company_el.get_text(" ")) if company_el is not None else ""
        if not company:
            image = article.find("img")
            if image is not None:
                company = _clean(image.get("alt") or image.get("title"))
        company = company or "XING"

        locations: list[str] = []
        loc_container = article.select_one('div[class*="multi-location-display"]')
        if loc_container is not None:
            spans = [
                _clean(span.get_text(" "))
                for span in loc_container.find_all("span")
                if _clean(span.get_text(" "))
            ]
            if spans:
                locations = [
                    cleaned
                    for span in spans
                    if (cleaned := span.strip().rstrip(",").strip())
                ]
            else:
                raw_loc = _clean(loc_container.get_text(" "))
                raw_loc = self._LOCATION_OVERFLOW_RE.sub("", raw_loc)
                locations = [part.strip() for part in raw_loc.split(",") if part.strip()]

        summary = [
            _clean(li.get_text(" "))
            for li in article.select('ul[class*="summary"] li')
            if _clean(li.get_text(" "))
        ]
        meta: list[str] = []
        for span in article.find_all("span"):
            text = _clean(span.get_text(" "))
            if not text:
                continue
            if re.search(r"(Vollzeit|Teilzeit|€|Vor \d+ Tag|veröffentlicht)", text, re.IGNORECASE):
                if text not in meta:
                    meta.append(text)
        description_parts = summary + meta
        description = "\n".join(description_parts)
        mode = detect_work_mode("\n".join([title, *locations, description]))
        return Job(
            source=f"aggregator:{self.provider}",
            source_job_id=sid,
            company=company,
            title=title,
            url=url,
            locations=locations,
            work_mode=mode,
            description=description,
            raw={"query": query, "search_location": location},
        )

    def list_jobs(self) -> list[Job]:
        jobs: list[Job] = []
        seen: set[str] = set()
        locations = self._locations() or [""]
        max_pages = max(1, self.site.max_pages)
        consecutive_failures = 0
        for query in self._queries():
            for location in locations:
                page = 1
                failed_first_page = False
                while page <= max_pages:
                    try:
                        articles = self._fetch_articles(query, location, page)
                    except Exception as exc:  # noqa: BLE001 - one query must not stop the scan
                        self._record_error(f"{query!r} page {page}", exc)
                        if page == 1:
                            failed_first_page = True
                        break
                    if page == 1:
                        consecutive_failures = 0
                    if not articles:
                        break
                    added = 0
                    for article in articles:
                        job = self._parse_article(article, query, location)
                        if job is None or job.source_job_id in seen:
                            continue
                        seen.add(job.source_job_id)
                        jobs.append(job)
                        added += 1
                    if added == 0:
                        break
                    page += 1
                if failed_first_page:
                    consecutive_failures += 1
                    if consecutive_failures >= self.MAX_CONSECUTIVE_FAILED_QUERIES:
                        log.warning(
                            "%s: stopping after %d failed queries",
                            self.name,
                            consecutive_failures,
                        )
                        return jobs
        return jobs


# ---------------------------------------------------------------------------
# Workable (global jobs index)
# ---------------------------------------------------------------------------

class WorkableAggregatorSource(AggregatorSource):
    """Workable cross-company jobs API (keyless public endpoint)."""

    provider = "workable"
    API_URL = "https://jobs.workable.com/api/v1/jobs"
    PAGE_SIZE = 20

    def __init__(
        self,
        cfg: AggregatorsConfig,
        site: AggregatorSiteConfig,
        http: HttpClient,
    ) -> None:
        super().__init__(cfg, site, http)
        self._last_request: float | None = None

    def _throttle(self) -> None:
        delay = max(0.0, float(self.site.delay_seconds or 0.0))
        if delay and self._last_request is not None:
            remaining = delay - (time.monotonic() - self._last_request)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request = time.monotonic()

    def _fetch_page(
        self, query: str, location: str, token: str | None
    ) -> dict[str, Any]:
        self._throttle()
        params: dict[str, Any] = {"query": query, "limit": self.PAGE_SIZE}
        if location:
            params["location"] = location
        if token:
            params["pageToken"] = token
        data = self.http.get_json(
            self.API_URL,
            params=params,
            headers={
                "Accept": "application/json",
                "Referer": "https://jobs.workable.com/",
            },
            timeout=self.REQUEST_TIMEOUT,
        )
        if not isinstance(data, dict):
            raise SourceError("unexpected Workable search response")
        return data

    @staticmethod
    def _to_job(raw: dict[str, Any], query: str, location: str) -> Job | None:
        sid = _clean(raw.get("id") or raw.get("shortcode"))
        title = _clean(raw.get("title"))
        if not sid or not title:
            return None
        company_obj = raw.get("company") or {}
        company = ""
        if isinstance(company_obj, dict):
            company = _clean(company_obj.get("title") or company_obj.get("name"))
        company = company or "Workable"

        locations = [_clean(x) for x in (raw.get("locations") or []) if _clean(x)]
        if not locations:
            loc = raw.get("location") or {}
            if isinstance(loc, dict):
                full = ", ".join(
                    str(x)
                    for x in (loc.get("city"), loc.get("subregion"), loc.get("countryName"))
                    if x
                )
                if _clean(full):
                    locations = [_clean(full)]

        workplace = _clean(raw.get("workplace")).lower()
        if workplace == "remote":
            mode = WorkMode.REMOTE
        elif workplace == "hybrid":
            mode = WorkMode.HYBRID
        elif workplace in ("on_site", "onsite", "on-site"):
            mode = WorkMode.ONSITE
        else:
            mode = detect_work_mode(" ; ".join(locations))

        description_parts = []
        for key in ("description", "requirementsSection", "benefitsSection"):
            text = html_to_text(raw.get(key) or "")
            if text:
                description_parts.append(text)
        description = "\n".join(description_parts)
        url = _clean(raw.get("url")) or f"https://jobs.workable.com/view/{sid}"
        department = _clean(raw.get("department"))
        posted_at = _clean(raw.get("created") or raw.get("published")) or None
        return Job(
            source=f"aggregator:{WorkableAggregatorSource.provider}",
            source_job_id=sid,
            company=company,
            title=title,
            url=url,
            locations=locations,
            work_mode=mode,
            description=description,
            department=department,
            posted_at=posted_at,
            raw={"query": query, "search_location": location},
        )

    def list_jobs(self) -> list[Job]:
        jobs: list[Job] = []
        seen: set[str] = set()
        locations = self._locations() or [""]
        max_pages = max(1, self.site.max_pages)
        consecutive_failures = 0
        for query in self._queries():
            for location in locations:
                token: str | None = None
                failed_first_page = False
                for page in range(1, max_pages + 1):
                    try:
                        data = self._fetch_page(query, location, token)
                    except Exception as exc:  # noqa: BLE001 - one query must not stop the scan
                        self._record_error(f"{query!r} page {page}", exc)
                        if page == 1:
                            failed_first_page = True
                        break
                    if page == 1:
                        consecutive_failures = 0
                    raw_jobs = data.get("jobs") or []
                    if not raw_jobs:
                        break
                    for raw in raw_jobs:
                        if not isinstance(raw, dict):
                            continue
                        job = self._to_job(raw, query, location)
                        if job is None or job.source_job_id in seen:
                            continue
                        seen.add(job.source_job_id)
                        jobs.append(job)
                    next_token = data.get("nextPageToken")
                    if not next_token or next_token == token:
                        break
                    token = str(next_token)
                if failed_first_page:
                    consecutive_failures += 1
                    if consecutive_failures >= self.MAX_CONSECUTIVE_FAILED_QUERIES:
                        log.warning(
                            "%s: stopping after %d failed queries",
                            self.name,
                            consecutive_failures,
                        )
                        return jobs
        return jobs


# ---------------------------------------------------------------------------
# SmartRecruiters (global jobs search index)
# ---------------------------------------------------------------------------

class SmartRecruitersAggregatorSource(AggregatorSource):
    """SmartRecruiters cross-company job search endpoint (keyless)."""

    provider = "smartrecruiters"
    SEARCH_URL = "https://jobs.smartrecruiters.com/sr-jobs/search"
    DETAIL_URL = "https://api.smartrecruiters.com/v1/companies/{company}/postings/{sid}"

    def __init__(
        self,
        cfg: AggregatorsConfig,
        site: AggregatorSiteConfig,
        http: HttpClient,
    ) -> None:
        super().__init__(cfg, site, http)
        self._companies: dict[str, str] = {}
        self._detail_urls: dict[str, str] = {}

    def _to_job(self, raw: dict[str, Any], query: str) -> Job | None:
        sid = _clean(raw.get("id"))
        title = _clean(raw.get("name"))
        if not sid or not title:
            return None
        company_obj = raw.get("company") or {}
        identifier = ""
        company = ""
        if isinstance(company_obj, dict):
            identifier = _clean(company_obj.get("identifier"))
            company = _clean(company_obj.get("name"))
        company = company or "SmartRecruiters"
        if identifier:
            self._companies[sid] = identifier

        actions = raw.get("actions") or {}
        if isinstance(actions, dict) and _clean(actions.get("details")):
            self._detail_urls[sid] = _clean(actions.get("details"))

        loc = raw.get("location") or {}
        if not isinstance(loc, dict):
            loc = {}
        full_location = _clean(raw.get("shortLocation")) or _clean(loc.get("fullLocation"))
        if not full_location:
            parts = [loc.get("city"), loc.get("region"), loc.get("country")]
            full_location = _clean(", ".join(str(x) for x in parts if x))
        locations = [full_location] if full_location else []

        if loc.get("remote") is True:
            mode = WorkMode.REMOTE
        elif loc.get("hybrid") is True:
            mode = WorkMode.HYBRID
        elif loc.get("remote") is False and loc.get("hybrid") is False:
            mode = WorkMode.ONSITE
        else:
            mode = detect_work_mode(" ; ".join(locations))

        url = _clean(raw.get("applyUrl") or raw.get("postingUrl"))
        if not url and identifier:
            url = f"https://jobs.smartrecruiters.com/{quote(identifier)}/{sid}"
        if not url:
            url = f"https://jobs.smartrecruiters.com/{sid}"
        department = raw.get("department")
        dept = ""
        if isinstance(department, dict):
            dept = _clean(department.get("label"))
        return Job(
            source=f"aggregator:{self.provider}",
            source_job_id=sid,
            company=company,
            title=title,
            url=url,
            locations=locations,
            work_mode=mode,
            description="",
            department=dept,
            posted_at=_clean(raw.get("releasedDate")) or None,
            raw={"query": query},
        )

    def list_jobs(self) -> list[Job]:
        jobs: list[Job] = []
        seen: set[str] = set()
        max_pages = max(1, self.site.max_pages)
        consecutive_failures = 0
        for query in self._queries():
            keyword = query
            if not (keyword.startswith('"') and keyword.endswith('"')):
                keyword = f'"{keyword}"'
            page = 1
            failed_first_page = False
            while page <= max_pages:
                try:
                    data = self.http.get_json(
                        self.SEARCH_URL,
                        params={"keyword": keyword},
                        headers={"Accept": "application/json"},
                        timeout=self.REQUEST_TIMEOUT,
                    )
                except Exception as exc:  # noqa: BLE001 - one query must not stop the scan
                    self._record_error(f"{query!r} page {page}", exc)
                    if page == 1:
                        failed_first_page = True
                    break
                if page == 1:
                    consecutive_failures = 0
                content = data.get("content") or [] if isinstance(data, dict) else []
                if not content:
                    break
                added = 0
                for raw in content:
                    if not isinstance(raw, dict):
                        continue
                    job = self._to_job(raw, query)
                    if job is None or job.source_job_id in seen:
                        continue
                    seen.add(job.source_job_id)
                    jobs.append(job)
                    added += 1
                # The public sr-jobs/search endpoint currently ignores offset/page
                # parameters and returns up to 100 items; stop after one page unless
                # a future cursor appears in the response.
                next_page = data.get("nextPageId") or data.get("nextPageToken")
                if not next_page or added == 0:
                    break
                page += 1
            if failed_first_page:
                consecutive_failures += 1
                if consecutive_failures >= self.MAX_CONSECUTIVE_FAILED_QUERIES:
                    log.warning(
                        "%s: stopping after %d failed queries",
                        self.name,
                        consecutive_failures,
                    )
                    return jobs
        return jobs

    def fetch_description(self, job: Job) -> str:
        fallback = "\n".join(
            part for part in (job.title, job.company, ", ".join(job.locations)) if part
        )
        detail_url = self._detail_urls.get(job.source_job_id, "")
        if not detail_url:
            identifier = self._companies.get(job.source_job_id, "")
            if identifier:
                detail_url = self.DETAIL_URL.format(
                    company=quote(identifier), sid=quote(job.source_job_id)
                )
        if not detail_url:
            return fallback
        try:
            detail = self.http.get_json(detail_url, timeout=self.REQUEST_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - card data still lets the title match pass
            self._record_error(f"detail {job.source_job_id}", exc)
            return fallback
        if not isinstance(detail, dict):
            return fallback
        posting_url = _clean(detail.get("postingUrl"))
        if posting_url:
            job.url = posting_url
        parts: list[str] = []
        sections = ((detail.get("jobAd") or {}).get("sections")) or {}
        if isinstance(sections, dict):
            for key in (
                "companyDescription",
                "jobDescription",
                "qualifications",
                "additionalInformation",
            ):
                section = sections.get(key) or {}
                if isinstance(section, dict):
                    text = html_to_text(section.get("text") or "")
                    if text:
                        parts.append(text)
        compensation = detail.get("compensation") or {}
        if isinstance(compensation, dict) and (
            compensation.get("min") or compensation.get("max")
        ):
            parts.append(
                f"Compensation: {compensation.get('min')} - {compensation.get('max')} "
                f"{compensation.get('currency') or ''} ({compensation.get('period') or ''})"
            )
        return "\n".join(parts) or fallback
