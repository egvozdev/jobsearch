from __future__ import annotations

from urllib.parse import quote

from ..config import CompanyConfig
from ..http import HttpClient
from ..models import Job, WorkMode
from ..normalize import detect_work_mode, html_to_text
from .base import CompanySource, SourceError


class AshbySource(CompanySource):
    """Ashby public job board API."""

    API = "https://api.ashbyhq.com/posting-api/job-board/{board}"

    def __init__(self, cfg: CompanyConfig, http: HttpClient) -> None:
        super().__init__(cfg, http)
        self.url = self.API.format(board=quote(cfg.board))

    @staticmethod
    def _work_mode(raw: dict, locations: list[str]) -> WorkMode:
        wt = str(raw.get("workplaceType") or "").strip().lower()
        if wt == "remote":
            return WorkMode.REMOTE
        if wt == "hybrid":
            return WorkMode.HYBRID
        if wt in ("onsite", "on-site", "on_site"):
            return WorkMode.ONSITE
        if raw.get("isRemote") is True:
            return WorkMode.REMOTE
        return detect_work_mode(" ; ".join(locations))

    def list_jobs(self) -> list[Job]:
        try:
            data = self.http.get_json(self.url)
        except Exception as exc:
            raise SourceError(f"Ashby {self.cfg.board}: {exc}") from exc
        if not isinstance(data, dict):
            raise SourceError(f"Ashby {self.cfg.board}: unexpected response")
        out: list[Job] = []
        for raw in data.get("jobs") or []:
            if raw.get("isListed") is False:
                continue
            url = raw.get("jobUrl") or raw.get("applyUrl") or ""
            title = (raw.get("title") or "").strip()
            if not url or not title:
                continue
            locations: list[str] = []
            if raw.get("location"):
                locations.append(str(raw["location"]))
            for sec in raw.get("secondaryLocations") or []:
                loc = sec.get("location") if isinstance(sec, dict) else sec
                if loc and str(loc) not in locations:
                    locations.append(str(loc))
            description = raw.get("descriptionPlain") or html_to_text(raw.get("descriptionHtml") or "")
            out.append(
                Job(
                    source=self.name,
                    source_job_id=str(raw.get("id")),
                    company=self.cfg.name,
                    title=title,
                    url=url,
                    locations=locations,
                    work_mode=self._work_mode(raw, locations),
                    description=description,
                    department=str(raw.get("department") or raw.get("team") or ""),
                    posted_at=raw.get("publishedAt"),
                    raw={"workplaceType": raw.get("workplaceType"), "isRemote": raw.get("isRemote")},
                )
            )
        return out
