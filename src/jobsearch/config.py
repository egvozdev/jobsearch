from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, PrivateAttr


class TelegramConfig(BaseModel):
    bot_token_env: str = "TELEGRAM_BOT_TOKEN"
    chat_id: str = ""
    max_message_length: int = 3900
    disable_notification: bool = False


class EmailAlertsConfig(BaseModel):
    """Read-only IMAP mailbox with Indeed / StepStone / LinkedIn / XING job alert emails."""

    enabled: bool = False
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    user_env: str = "GMAIL_IMAP_USER"
    password_env: str = "GMAIL_IMAP_APP_PASSWORD"
    folder: str = "INBOX"
    # First run / UIDVALIDITY reset: inspect only the newest N messages (0 = all).
    initial_max_messages: int = 50
    providers: list[Literal["indeed", "stepstone", "linkedin", "xing"]] = Field(
        default_factory=lambda: ["indeed", "stepstone", "linkedin", "xing"]
    )


AGGREGATOR_PROVIDERS = ("stepstone", "xing", "workable", "smartrecruiters")

DEFAULT_AGGREGATOR_QUERIES = (
    "QA Manager",
    "Test Manager",
    "QA Lead",
    "Test Lead",
    "QA Engineer",
    "Quality Engineer",
    "Quality Manager",
    "Head of Quality",
    "Project Manager",
    "Program Manager",
    "Transformation Manager",
)


class AggregatorSiteConfig(BaseModel):
    """Options for one aggregator's global keyword search."""

    enabled: bool = True
    locations: list[str] = Field(default_factory=list)
    radius: int = 30
    max_pages: int = Field(default=2, ge=1, le=50)
    delay_seconds: float = Field(default=0.0, ge=0.0)
    notes: str = ""


class AggregatorsConfig(BaseModel):
    """Global search across aggregators, not limited to configured companies.

    Queries are searched on every enabled provider; the usual title, location
    and skills filters are still applied to the results.
    """

    enabled: bool = False
    queries: list[str] = Field(default_factory=lambda: list(DEFAULT_AGGREGATOR_QUERIES))
    stepstone: AggregatorSiteConfig = Field(
        default_factory=lambda: AggregatorSiteConfig(
            locations=["München"], radius=30, max_pages=2
        )
    )
    xing: AggregatorSiteConfig = Field(
        default_factory=lambda: AggregatorSiteConfig(
            locations=["München"], radius=30, max_pages=2
        )
    )
    workable: AggregatorSiteConfig = Field(
        default_factory=lambda: AggregatorSiteConfig(
            locations=[], max_pages=2, delay_seconds=1.0
        )
    )
    smartrecruiters: AggregatorSiteConfig = Field(
        default_factory=lambda: AggregatorSiteConfig(locations=[], max_pages=1)
    )

    def sites(self) -> list[tuple[str, AggregatorSiteConfig]]:
        return [(name, getattr(self, name)) for name in AGGREGATOR_PROVIDERS]


class RunConfig(BaseModel):
    # What to do with matches during the very first run:
    #   notify - send them (default)
    #   silent - only remember them, notify only about future new vacancies
    first_run: Literal["notify", "silent"] = "notify"
    max_messages_per_run: int = 20
    request_timeout: float = 25.0
    http_retries: int = 3
    backfill_on_first_run: int = 20
    channel_max_pages: int = 5


class TitlesConfig(BaseModel):
    include: list[str]
    exclude: list[str] = Field(default_factory=list)


class SkillsConfig(BaseModel):
    mode: Literal["any", "all", "min"] = "any"
    min_matches: int = 1
    groups: dict[str, list[str]] = Field(default_factory=dict)
    exclude: list[str] = Field(default_factory=list)


class LocationConfig(BaseModel):
    home_name: str = "Munich"
    home_aliases: list[str] = Field(default_factory=list)
    remote_allowed: bool = True
    # What to do when work mode (remote/hybrid/onsite) could not be determined:
    #   include - show without warning (default: unknown work type still fits)
    #   flag    - show with a warning marker
    #   exclude - do not show
    unknown: Literal["exclude", "flag", "include"] = "include"
    flag_remote_restrictions: bool = True


class CompanyConfig(BaseModel):
    name: str
    source: str  # greenhouse | ashby | smartrecruiters | workable
    enabled: bool = True
    board: str
    notes: str = ""


class ChannelConfig(BaseModel):
    channel: str
    name: str = ""
    enabled: bool = True
    backfill_on_first_run: int | None = None


class AppConfig(BaseModel):
    database_path: str = "data/jobs.db"
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    email_alerts: EmailAlertsConfig = Field(default_factory=EmailAlertsConfig)
    aggregators: AggregatorsConfig = Field(default_factory=AggregatorsConfig)
    run: RunConfig = Field(default_factory=RunConfig)
    titles: TitlesConfig
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    location: LocationConfig = Field(default_factory=LocationConfig)
    companies: list[CompanyConfig] = Field(default_factory=list)
    telegram_channels: list[ChannelConfig] = Field(default_factory=list)

    _base_dir: Path = PrivateAttr(default=Path("."))

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    @property
    def db_path(self) -> Path:
        p = Path(self.database_path)
        return p if p.is_absolute() else self._base_dir / p


def load_config(path: str | Path) -> AppConfig:
    cfg_path = Path(path).resolve()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    cfg = AppConfig.model_validate(raw)
    # config/config.yaml -> project root is the parent of the config dir
    cfg._base_dir = cfg_path.parent.parent
    return cfg
