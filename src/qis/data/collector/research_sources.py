"""Cached, audited public SEC and CTA downloads for a restricted research sample."""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from datetime import time as wall_time
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal

import httpx
import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from qis.calendar import USMarketCalendar
from qis.data.collector.cta_ranges import extract_participants
from qis.data.collector.runner import parse_http_last_modified
from qis.data.contracts import CorporateActionRecord

_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
_SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik}.json"
_CTA = "https://ftp.nyse.com/cts_summary_files/CTA.Summary.EODSUM.{day:%Y%m%d}.csv"


class ResearchSecurity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.]*$")
    cik: str = Field(pattern=r"^\d{10}$")
    legal_name: str = Field(min_length=1)
    exchange_mic: str = Field(pattern=r"^[A-Z0-9]{4}$")
    cta_participant: str = Field(min_length=1)
    net_income_tag: str = Field(min_length=1)
    cta_offset_hint: float = Field(default=0.5, ge=0, le=1)

    @property
    def issuer_id(self) -> str:
        return f"CIK_{self.cik}"

    @property
    def security_id(self) -> str:
        return f"SEC_{self.issuer_id}_{self.symbol}"

    @property
    def listing_id(self) -> str:
        return f"LIST_{self.exchange_mic}_{self.symbol}"


class ResearchSampleConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    config_version: str
    start_date: date
    end_date: date
    market_bar_seal_et: wall_time
    sec_user_agent_env: str
    timeout_seconds: float = Field(gt=0)
    cta_workers: int = Field(ge=1, le=4)
    cta_read_mode: Literal["full", "excerpts"] = "full"
    securities: tuple[ResearchSecurity, ...] = Field(min_length=1)
    corporate_actions: tuple[CorporateActionRecord, ...] = ()

    @model_validator(mode="after")
    def _validate_sample(self) -> ResearchSampleConfig:
        if self.start_date > self.end_date:
            raise ValueError("start_date must be on or before end_date.")
        if self.market_bar_seal_et.tzinfo is not None:
            raise ValueError("market_bar_seal_et must be a local New York wall time.")
        if len({security.cik for security in self.securities}) != len(self.securities):
            raise ValueError("The restricted sample supports one common class per CIK.")
        if len({security.symbol for security in self.securities}) != len(self.securities):
            raise ValueError("The restricted sample requires distinct symbols.")
        security_ids = {security.security_id for security in self.securities}
        for event in self.corporate_actions:
            if event.security_id not in security_ids or (
                event.successor_security_id is not None
                and event.successor_security_id not in security_ids
            ):
                raise ValueError("Corporate action legs must be in the research sample.")
        return self

    @classmethod
    def from_yaml(cls, path: Path) -> ResearchSampleConfig:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


class SourceArtifact(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: str
    key: str
    url: str
    ingested_at: AwareDatetime
    status: str
    http_status: int | None = None
    last_modified: AwareDatetime | None = None
    sha256: str | None = None
    byte_count: int | None = None
    archive_bytes: int | None = None
    byte_ranges: tuple[tuple[int, int], ...] = ()
    detail: str | None = None


def artifact_paths(root: Path, source: str, key: str) -> tuple[Path, Path]:
    base = root / source / key
    return base.with_suffix(".gz"), base.with_suffix(".json")


def read_artifact(root: Path, source: str, key: str) -> SourceArtifact | None:
    payload, meta = artifact_paths(root, source, key)
    if not meta.exists():
        return None
    record = SourceArtifact.model_validate_json(meta.read_text(encoding="utf-8"))
    if record.status == "ok" and not payload.is_file():
        return None
    if record.source != source or record.key != key:
        raise ValueError(f"Inconsistent cache metadata: {meta}")
    return record


def cta_excerpt_key(config: ResearchSampleConfig, day: date) -> str:
    cohort = ",".join(sorted(security.symbol for security in config.securities))
    return f"{day.isoformat()}-{hashlib.sha256(cohort.encode('utf-8')).hexdigest()[:12]}"


def read_cta_artifact(root: Path, config: ResearchSampleConfig, day: date) -> SourceArtifact | None:
    full = read_artifact(root, "cta", day.isoformat())
    if config.cta_read_mode == "full" or (full is not None and full.status == "ok"):
        return full
    excerpt = read_artifact(root, "cta_excerpt", cta_excerpt_key(config, day))
    return excerpt if excerpt is not None else full


class ResearchDownloader:
    """Store an atomic compressed payload and provenance for each acquired source."""

    def __init__(self, client: httpx.Client, root: Path) -> None:
        self.client = client
        self.root = root
        self._lock = Lock()
        self._next_cta_request = 0.0

    def _throttle_cta(self) -> None:
        with self._lock:
            time.sleep(max(0, self._next_cta_request - time.monotonic()))
            self._next_cta_request = time.monotonic() + 1.0

    def _download(
        self,
        source: str,
        key: str,
        url: str,
        user_agent: str | None = None,
        *,
        refresh: bool = False,
    ) -> SourceArtifact:
        cached = read_artifact(self.root, source, key)
        if cached is not None and cached.status == "ok" and not refresh:
            return cached

        payload, meta = artifact_paths(self.root, source, key)
        payload.parent.mkdir(parents=True, exist_ok=True)
        headers = {"User-Agent": user_agent} if user_agent is not None else None
        with TemporaryDirectory(dir=payload.parent) as temporary:
            pending = Path(temporary) / "payload.gz"
            fields: dict[str, object] = {"source": source, "key": key, "url": url}
            try:
                if source == "cta":
                    self._throttle_cta()
                with self.client.stream("GET", url, headers=headers) as response:
                    fields["http_status"] = response.status_code
                    fields["last_modified"] = parse_http_last_modified(
                        response.headers.get("Last-Modified")
                    )
                    response.raise_for_status()
                    digest = hashlib.sha256()
                    size = 0
                    with gzip.open(pending, "wb", compresslevel=3) as output:
                        for chunk in response.iter_bytes(chunk_size=256 * 1024):
                            output.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                    if size:
                        if source in {"sec_facts", "sec_submissions"}:
                            with gzip.open(pending, "rt", encoding="utf-8") as contents:
                                data = json.load(contents)
                            expected = "facts" if source == "sec_facts" else "filings"
                            if (
                                not isinstance(data, dict)
                                or str(data.get("cik")).zfill(10) != key
                                or not isinstance(data.get(expected), dict)
                            ):
                                raise ValueError("SEC response has the wrong CIK or structure.")
                        observed_hash = digest.hexdigest()
                        if cached is not None and cached.status == "ok" and cached.sha256:
                            if cached.sha256 == observed_hash:
                                return cached
                            history = payload.parent / "history" / key
                            history.mkdir(parents=True, exist_ok=True)
                            copyfile(payload, history / f"{cached.sha256}.gz")
                            copyfile(meta, history / f"{cached.sha256}.json")
                        pending.replace(payload)
                        fields.update(status="ok", sha256=observed_hash, byte_count=size)
                    else:
                        fields["status"] = "empty_payload"
            except httpx.HTTPStatusError:
                fields["status"] = "http_error"
            except httpx.RequestError as error:
                fields["status"] = type(error).__name__
            except ValueError as error:
                fields.update(status="parse_error", detail=str(error))
            fields["ingested_at"] = datetime.now(UTC)
            record = SourceArtifact.model_validate(fields)
            if record.status != "ok" and cached is not None and cached.status == "ok":
                return record
            pending_meta = Path(temporary) / "metadata.json"
            pending_meta.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
            pending_meta.replace(meta)
        return record

    def _download_excerpt(self, config: ResearchSampleConfig, day: date) -> SourceArtifact:
        source = "cta_excerpt"
        key = cta_excerpt_key(config, day)
        url = _CTA.format(day=day)
        payload, meta = artifact_paths(self.root, source, key)
        payload.parent.mkdir(parents=True, exist_ok=True)
        fields: dict[str, object] = {"source": source, "key": key, "url": url}
        try:
            body, archive_bytes, ranges, last_modified = extract_participants(
                self.client,
                url,
                {security.symbol: security.cta_offset_hint for security in config.securities},
                self._throttle_cta,
            )
            fields.update(
                status="ok",
                http_status=206,
                byte_count=len(body),
                archive_bytes=archive_bytes,
                byte_ranges=ranges,
                last_modified=parse_http_last_modified(last_modified),
                sha256=hashlib.sha256(body).hexdigest(),
            )
        except httpx.HTTPStatusError as error:
            fields.update(status="http_error", http_status=error.response.status_code)
        except httpx.RequestError as error:
            fields["status"] = type(error).__name__
        except ValueError as error:
            fields.update(status="unverified_excerpt", detail=str(error))

        fields["ingested_at"] = datetime.now(UTC)
        record = SourceArtifact.model_validate(fields)
        with TemporaryDirectory(dir=payload.parent) as temporary:
            if record.status == "ok":
                staged = Path(temporary) / "payload.gz"
                staged.write_bytes(gzip.compress(body, compresslevel=3))
                staged.replace(payload)
            staged_meta = Path(temporary) / "metadata.json"
            staged_meta.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
            staged_meta.replace(meta)
        return record

    def collect(
        self,
        config: ResearchSampleConfig,
        calendar: USMarketCalendar,
        sec_user_agent: str | None,
        *,
        refresh_sec: bool = False,
    ) -> tuple[SourceArtifact, ...]:
        days = calendar.trading_days_between(config.start_date, config.end_date)
        records: list[SourceArtifact] = []

        def cta(day: date) -> SourceArtifact:
            if config.cta_read_mode == "excerpts":
                cached = read_cta_artifact(self.root, config, day)
                if cached is not None and cached.status == "ok":
                    return cached
                return self._download_excerpt(config, day)
            return self._download("cta", day.isoformat(), _CTA.format(day=day))

        with ThreadPoolExecutor(max_workers=config.cta_workers) as pool:
            cta_records = pool.map(cta, days)
            if sec_user_agent:
                for security in config.securities:
                    for source, url in (
                        ("sec_facts", _FACTS),
                        ("sec_submissions", _SUBMISSIONS),
                    ):
                        records.append(
                            self._download(
                                source,
                                security.cik,
                                url.format(cik=security.cik),
                                sec_user_agent,
                                refresh=refresh_sec,
                            )
                        )
                        # SEC fair-access requests are intentionally below the limit.
                        time.sleep(0.25)
            records.extend(cta_records)
        return tuple(records)
