from __future__ import annotations

from .ashby import AshbySource
from .base import CompanySource, SourceError
from .greenhouse import GreenhouseSource
from .smartrecruiters import SmartRecruitersSource
from .workable import WorkableSource

SOURCE_TYPES: dict[str, type[CompanySource]] = {
    "greenhouse": GreenhouseSource,
    "ashby": AshbySource,
    "smartrecruiters": SmartRecruitersSource,
    "workable": WorkableSource,
}

__all__ = [
    "SOURCE_TYPES",
    "CompanySource",
    "SourceError",
    "GreenhouseSource",
    "AshbySource",
    "SmartRecruitersSource",
    "WorkableSource",
]
