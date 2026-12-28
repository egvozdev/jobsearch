from __future__ import annotations

from .aggregators import (
    AggregatorSource,
    SmartRecruitersAggregatorSource,
    StepStoneAggregatorSource,
    WorkableAggregatorSource,
    XingAggregatorSource,
)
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

AGGREGATOR_TYPES: dict[str, type[AggregatorSource]] = {
    "stepstone": StepStoneAggregatorSource,
    "xing": XingAggregatorSource,
    "workable": WorkableAggregatorSource,
    "smartrecruiters": SmartRecruitersAggregatorSource,
}

__all__ = [
    "SOURCE_TYPES",
    "AGGREGATOR_TYPES",
    "CompanySource",
    "AggregatorSource",
    "SourceError",
    "GreenhouseSource",
    "AshbySource",
    "SmartRecruitersSource",
    "WorkableSource",
    "StepStoneAggregatorSource",
    "XingAggregatorSource",
    "WorkableAggregatorSource",
    "SmartRecruitersAggregatorSource",
]
