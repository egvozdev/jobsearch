from __future__ import annotations

from urllib.parse import quote

from ..config import CompanyConfig
from ..http import HttpClient
from ..models import Job, WorkMode
from ..normalize import detect_work_mode, html_to_text
from .base import CompanySource, SourceError


class WorkableSource(CompanySource):
    """Workable public widget API (works for accounts that still expose jobs there)."""

    API = "https://apply.workable.com/api/v1/widget/accounts/{board}?details=true"

    def __init__(self, cfg: CompanyConfig, http: HttpClient) -> None:
        super().__init__(cfg, http)
        self.url = self.API.format(board=quote(cfg.board))

    @staticmethod
    def _work_mode(raw: dict, locations: list[str]) -> WorkMode:
        workplace = str(raw.get("workplace") or "").lower()
        if workplace == "remote" or raw.get("telecommuting") is True:
            return WorkMode.REMOTE
        if workplace == "hybrid":
            return WorkMode.HYBRID
        if workplace in ("on_site", "onsite", "on-site"):
            return WorkMode.ONSITE
        return detect_work_mode(" ; ".join(locations))

    def list_jobs(self) -> list[Job]:
        try:
            data = self.http.get_json(self.url)
        except Exception as exc:
            raise SourceError(f"Workable {self.cfg.board}: {exc}") from exc
        out: list[Job] = []
        for raw in data.get("jobs") or []:
            sid = raw.get("shortcode") or raw.get("id")
            title = (raw.get("title") or "").strip()
            if not sid or not title:
                continue
            loc = raw.get("location") or {}
            if not isinstance(loc, dict):
                loc = {}
            if not loc:
                loc = {
                    "city": raw.get("city"),
                    "region": raw.get("region") or raw.get("state"),
                    "country": raw.get("country"),
                }
            full = ", ".join(
                str(x) for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x
            ) or str(raw.get("location") or "")
            locations = [full] if full else []
            url = raw.get("url") or raw.get("shortlink") or (
                f"https://apply.workable.com/{quote(self.cfg.board)}/j/{sid}/"
            )
            out.append(
                Job(
                    source=self.name,
                    source_job_id=str(sid),
                    company=self.cfg.name,
                    title=title,
                    url=str(url),
                    locations=locations,
                    work_mode=self._work_mode(raw, locations),
                    description=html_to_text(raw.get("description") or ""),
                    department=str(raw.get("department") or ""),
                    posted_at=raw.get("published_on") or raw.get("published"),
                    raw={},
                )
            )
        return out
