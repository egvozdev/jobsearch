from __future__ import annotations

from ..config import CompanyConfig
from ..http import HttpClient
from ..models import Job


class SourceError(Exception):
    pass


class CompanySource:
    """Base class for career-site sources (one instance per company)."""

    def __init__(self, cfg: CompanyConfig, http: HttpClient) -> None:
        self.cfg = cfg
        self.http = http
        self.name = f"{cfg.source}:{cfg.board}"

    def list_jobs(self) -> list[Job]:
        raise NotImplementedError

    def fetch_description(self, job: Job) -> str:
        """Override when the listing endpoint does not include the full description."""
        return job.description
