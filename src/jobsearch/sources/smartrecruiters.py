from __future__ import annotations

from urllib.parse import quote

from ..config import CompanyConfig
from ..http import HttpClient
from ..models import Job, WorkMode
from ..normalize import detect_work_mode, html_to_text
from .base import CompanySource, SourceError


class SmartRecruitersSource(CompanySource):
    """SmartRecruiters public postings API (list + per-job details)."""

    LIST = "https://api.smartrecruiters.com/v1/companies/{board}/postings?limit=100&offset={offset}"
    DETAIL = "https://api.smartrecruiters.com/v1/companies/{board}/postings/{sid}"

    def __init__(self, cfg: CompanyConfig, http: HttpClient) -> None:
        super().__init__(cfg, http)
        self._id_cache: dict[str, str] = {}  # source_job_id -> identifier for detail calls

    def _to_job(self, raw: dict) -> Job | None:
        sid = raw.get("id")
        title = (raw.get("name") or "").strip()
        if not sid or not title:
            return None
        loc = raw.get("location") or {}
        full = (loc.get("fullLocation") or "").strip()
        if not full:
            full = ", ".join(
                str(x) for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x
            )
        locations = [full] if full else []
        if loc.get("remote") is True:
            mode = WorkMode.REMOTE
        elif loc.get("hybrid") is True:
            mode = WorkMode.HYBRID
        elif loc.get("remote") is False and loc.get("hybrid") is False:
            mode = WorkMode.ONSITE
        else:
            mode = detect_work_mode(" ; ".join(locations))
        identifier = ((raw.get("company") or {}).get("identifier") or self.cfg.board)
        url = f"https://jobs.smartrecruiters.com/{quote(str(identifier))}/{sid}"
        dept = (raw.get("department") or {}).get("label") or ""
        self._id_cache[str(sid)] = str(identifier)
        return Job(
            source=self.name,
            source_job_id=str(sid),
            company=self.cfg.name,
            title=title,
            url=url,
            locations=locations,
            work_mode=mode,
            description="",
            department=str(dept),
            posted_at=raw.get("releasedDate"),
            raw={"typeOfEmployment": raw.get("typeOfEmployment"), "ref": raw.get("ref")},
        )

    def list_jobs(self) -> list[Job]:
        out: list[Job] = []
        offset = 0
        while True:
            url = self.LIST.format(board=quote(self.cfg.board), offset=offset)
            try:
                data = self.http.get_json(url)
            except Exception as exc:
                raise SourceError(f"SmartRecruiters {self.cfg.board}: {exc}") from exc
            content = data.get("content") or []
            if not content:
                break
            for raw in content:
                job = self._to_job(raw)
                if job is not None:
                    out.append(job)
            offset += len(content)
            total = data.get("totalFound")
            if total is not None and offset >= int(total):
                break
            if len(content) < 100:
                break
        return out

    def fetch_description(self, job: Job) -> str:
        identifier = self._id_cache.get(job.source_job_id, self.cfg.board)
        url = self.DETAIL.format(board=quote(identifier), sid=quote(job.source_job_id))
        try:
            detail = self.http.get_json(url)
        except Exception as exc:
            raise SourceError(f"SmartRecruiters detail {job.source_job_id}: {exc}") from exc
        posting_url = detail.get("postingUrl")
        if posting_url:
            job.url = str(posting_url)
        parts: list[str] = []
        sections = ((detail.get("jobAd") or {}).get("sections")) or {}
        for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
            section = sections.get(key) or {}
            text = html_to_text(section.get("text") or "")
            if text:
                parts.append(text)
        comp = detail.get("compensation") or {}
        if comp.get("min") or comp.get("max"):
            parts.append(
                f"Compensation: {comp.get('min')} - {comp.get('max')} {comp.get('currency') or ''} "
                f"({comp.get('period') or ''})"
            )
        return "\n".join(parts)
