"""Configuration schema and loader for the free-tier forward daily data collector."""

from __future__ import annotations

from datetime import date, time
from pathlib import Path
from string import Formatter
from typing import Literal, Self
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ParserType = Literal[
    "nasdaq_pipe_footer",
    "sec_master_idx",
    "sec_daily_index_json",
    "sec_tickers_json",
    "finra_pipe",
    "cta_csv",
]


class StorageConfig(BaseModel):
    """Filesystem layout for raw responses and curated ingest manifest."""

    model_config = ConfigDict(frozen=True)

    raw_dir: Path = Path("data/raw")
    curated_dir: Path = Path("data/curated")
    manifest_filename: str = "ingest_manifest.parquet"
    db_path: Path = Path("data/db/qis.duckdb")

    def manifest_path(self, base_dir: Path) -> Path:
        return base_dir / self.curated_dir / self.manifest_filename

    def raw_source_dir(self, base_dir: Path, source_id: str, trade_date: date) -> Path:
        return base_dir / self.raw_dir / f"source={source_id}" / f"date={trade_date.isoformat()}"


class CollectorSettings(BaseModel):
    """Global runtime settings for the daily collector."""

    model_config = ConfigDict(frozen=True)

    region: str = "US"
    timezone: str = "America/New_York"
    window_start_et: time = time(18, 0, 0)
    window_end_et: time = time(19, 30, 0)
    cutoff_time_et: time = time(20, 0, 0)
    timeout_seconds: float = Field(default=30.0, gt=0.0)
    max_retries: int = Field(default=2, ge=0)
    retry_backoff_seconds: float = Field(default=1.0, ge=0.0)
    default_user_agent: str = "QIS-Collector/0.1"
    storage: StorageConfig = Field(default_factory=StorageConfig)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    @model_validator(mode="after")
    def _validate_window(self) -> Self:
        bounds = (self.window_start_et, self.window_end_et, self.cutoff_time_et)
        if any(bound.tzinfo is not None for bound in bounds):
            raise ValueError("Collector window and cutoff must be local market times.")
        if not self.window_start_et < self.window_end_et < self.cutoff_time_et:
            raise ValueError("Collector window must start and end before the daily cutoff.")
        return self

    def zone_info(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


class SourceFormat(BaseModel):
    """Endpoint, file name, and parser for a source format."""

    model_config = ConfigDict(frozen=True)

    url_template: str = Field(min_length=1)
    filename_template: str = Field(min_length=1)
    parser: ParserType


class SourceFormatChange(SourceFormat):
    """Replacement format used from the configured trading date."""

    effective_from: date


class SourceConfig(SourceFormat):
    """Single free-tier source endpoint definition."""

    enabled: bool = True
    source_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    user_agent_env: str | None = None
    rate_limit_rps: float = Field(default=2.0, gt=0.0)
    check_cutoff: bool = False
    late_backfill: bool = False
    format_change: SourceFormatChange | None = None

    @model_validator(mode="after")
    def _validate_late_backfill(self) -> Self:
        if self.late_backfill:
            formats = (self,) if self.format_change is None else (self, self.format_change)
            for source_format in formats:
                fields = {field for _, field, _, _ in Formatter().parse(source_format.url_template)}
                full_date = fields & {"yyyymmdd", "iso_date"}
                date_parts = {"year", "month", "day"}
                has_full_date = bool(full_date) or date_parts.issubset(fields)
                if not has_full_date or not self.check_cutoff:
                    raise ValueError("Late sources require a dated URL and cutoff checking.")
        return self

    def format_for(self, trade_date: date) -> SourceFormat:
        if self.format_change is not None and trade_date >= self.format_change.effective_from:
            return self.format_change
        return self

    def render_url(self, trade_date: date) -> str:
        return self.format_for(trade_date).url_template.format(**_date_template_vars(trade_date))

    def render_filename(self, trade_date: date) -> str:
        return self.format_for(trade_date).filename_template.format(
            **_date_template_vars(trade_date)
        )


class CollectorConfig(BaseModel):
    """Top-level configuration parsed from configs/collector_us_free.yaml."""

    model_config = ConfigDict(frozen=True)

    config_version: str = Field(min_length=1)
    collector: CollectorSettings
    sources: dict[str, SourceConfig]

    def enabled_sources(self, selected: set[str] | None = None) -> list[SourceConfig]:
        result: list[SourceConfig] = []
        for key, source in self.sources.items():
            if not source.enabled:
                continue
            if selected is not None and source.source_id not in selected and key not in selected:
                continue
            result.append(source)
        return result


def _date_template_vars(trade_date: date) -> dict[str, str]:
    quarter = (trade_date.month - 1) // 3 + 1
    return {
        "year": f"{trade_date.year:04d}",
        "month": f"{trade_date.month:02d}",
        "day": f"{trade_date.day:02d}",
        "quarter": str(quarter),
        "yyyymmdd": trade_date.strftime("%Y%m%d"),
        "iso_date": trade_date.isoformat(),
    }


def load_collector_config(config_path: Path) -> CollectorConfig:
    """Load and validate a collector YAML config file."""
    raw_text = config_path.read_text(encoding="utf-8")
    loaded = yaml.safe_load(raw_text)
    if not isinstance(loaded, dict):
        raise ValueError(f"Collector config must be a YAML mapping: {config_path}")
    return CollectorConfig.model_validate(loaded)
