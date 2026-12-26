from __future__ import annotations

from urllib.parse import quote

from ..http import HttpClient
from ..models import Job, WorkMode
from ..normalize import detect_work_mode, html_to_text
from .base import CompanySource, SourceError
from ..config import CompanyConfig


class GreenhouseSource(CompanySource):
    """Greenhouse job board API (public, no auth)."""

    API = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"

    def __init__(self, cfg: CompanyConfig, http: HttpClient) -> None:
        super().__init__(cfg, http)
        self.url = self.API.format(board=quote(cfg.board))

    def list_jobs(self) -> list[Job]:
        try:
            data = self.http.get_json(self.url)
        except Exception as exc:
            raise SourceError(f"Greenhouse {self.cfg.board}: {exc}") from exc
        if not isinstance(data, dict):
            raise SourceError(f"Greenhouse {self.cfg.board}: unexpected response")
        out: list[Job] = []
        for raw in data.get("jobs") or []:
            url = raw.get("absolute_url") or ""
            title = (raw.get("title") or "").strip()
            if not url or not title:
                continue
            loc_name = ((raw.get("location") or {}).get("name") or "").strip()
            locations = [p.strip() for p in loc_name.split(";") if p.strip()]
            mode: WorkMode = detect_work_mode(" ; ".join(locations))
            departments = raw.get("departments") or []
            dept = ", ".join(d.get("name", "") for d in departments if isinstance(d, dict))
            out.append(
                Job(
                    source=self.name,
                    source_job_id=str(raw.get("id")),
                    company=self.cfg.name,
                    title=title,
                    url=url,
                    locations=locations,
                    work_mode=mode,
                    description=html_to_text(raw.get("content") or ""),
                    department=dept,
                    posted_at=raw.get("first_published") or raw.get("updated_at"),
                    raw={"updated_at": raw.get("updated_at"), "offices": raw.get("offices")},
                )
            )
        return out
