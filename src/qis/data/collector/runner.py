"""Daily forward free-tier data collector runner (Stage 4 Track 1)."""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

from qis.data.collector.config import CollectorConfig, SourceConfig
from qis.data.collector.manifest import (
    ManifestRecord,
    ValidationStatus,
    append_manifest_records,
)
from qis.data.collector.parsers import validate_and_count_rows

_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_PLACEHOLDER_UA_MARKERS: tuple[str, ...] = ("your_email@example.com", "example@example.com")


@dataclass(frozen=True)
class CollectionSummary:
    """Result returned by DailyCollector.run()."""

    run_id: str
    trade_date: date
    manifest_path: Path
    records: tuple[ManifestRecord, ...]

    @property
    def has_hard_errors(self) -> bool:
        return any(record.validation_status.is_hard_error for record in self.records)


def load_dotenv_file(env_path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file without mutating os.environ."""
    if not env_path.exists():
        return {}
    result: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key:
            result[key] = value
    return result


def parse_http_last_modified(header_value: str | None) -> datetime | None:
    """Parse an HTTP Last-Modified header into a UTC timezone-aware datetime."""
    if not header_value:
        return None
    try:
        parsed = parsedate_to_datetime(header_value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def compute_sha256(payload: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of raw payload bytes."""
    return hashlib.sha256(payload).hexdigest()


class DailyCollector:
    """Idempotent, rate-limited collector for free-tier US market sources."""

    def __init__(
        self,
        config: CollectorConfig,
        base_dir: Path,
        *,
        http_client: httpx.Client | None = None,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._config = config
        self._base_dir = base_dir
        self._external_client = http_client
        self._env: Mapping[str, str] = os.environ if env is None else env
        self._clock: Callable[[], datetime] = (
            (lambda: datetime.now(UTC)) if clock is None else clock
        )
        self._sleep_fn: Callable[[float], None] = time.sleep if sleep_fn is None else sleep_fn
        self._last_request_by_host: dict[str, float] = {}

    def default_trade_date(self) -> date:
        """Return the current date in the configured market timezone (America/New_York)."""
        now_utc = self._now_utc()
        return now_utc.astimezone(self._config.collector.zone_info()).date()

    def run(
        self,
        trade_date: date | None = None,
        *,
        selected_sources: set[str] | None = None,
        force: bool = False,
        run_id: str | None = None,
    ) -> CollectionSummary:
        """Collect all enabled sources for trade_date and append to ingest_manifest.parquet."""
        effective_date = self.default_trade_date() if trade_date is None else trade_date
        start_utc = self._now_utc()
        effective_run_id = (
            run_id
            if run_id is not None
            else (
                f"{effective_date.isoformat()}_"
                f"{start_utc.strftime('%Y%m%dT%H%M%SZ')}_"
                f"{self._config.config_version}"
            )
        )

        sources = self._config.enabled_sources(selected=selected_sources)
        records: list[ManifestRecord] = []

        if self._external_client is not None:
            for source in sources:
                records.append(
                    self._collect_source(
                        client=self._external_client,
                        source=source,
                        trade_date=effective_date,
                        run_id=effective_run_id,
                        force=force,
                    )
                )
        else:
            with httpx.Client(
                timeout=self._config.collector.timeout_seconds,
                follow_redirects=True,
            ) as client:
                for source in sources:
                    records.append(
                        self._collect_source(
                            client=client,
                            source=source,
                            trade_date=effective_date,
                            run_id=effective_run_id,
                            force=force,
                        )
                    )

        manifest_path = self._config.collector.storage.manifest_path(self._base_dir)
        append_manifest_records(manifest_path, records)

        return CollectionSummary(
            run_id=effective_run_id,
            trade_date=effective_date,
            manifest_path=manifest_path,
            records=tuple(records),
        )

    def _collect_source(
        self,
        *,
        client: httpx.Client,
        source: SourceConfig,
        trade_date: date,
        run_id: str,
        force: bool,
    ) -> ManifestRecord:
        url = source.render_url(trade_date)
        parser = source.format_for(trade_date).parser
        raw_dir = self._config.collector.storage.raw_source_dir(
            self._base_dir, source.source_id, trade_date
        )
        raw_path = raw_dir / source.render_filename(trade_date)
        relative_raw_path = raw_path.relative_to(self._base_dir).as_posix()

        if not force and raw_path.exists() and raw_path.stat().st_size > 0:
            existing_bytes = raw_path.read_bytes()
            parse_result = validate_and_count_rows(parser, existing_bytes)
            if parse_result.ok:
                return ManifestRecord(
                    run_id=run_id,
                    source_id=source.source_id,
                    trade_date=trade_date,
                    url=url,
                    http_status=None,
                    http_last_modified=None,
                    ingested_at_utc=self._now_utc(),
                    byte_size=len(existing_bytes),
                    sha256=compute_sha256(existing_bytes),
                    row_count=parse_result.row_count,
                    validation_status=ValidationStatus.SKIPPED_EXISTING,
                    raw_path=relative_raw_path,
                    notes="raw artifact already exists; skipped network fetch (idempotent rerun)",
                )

        user_agent, cred_error = self._resolve_user_agent(source)
        if cred_error is not None:
            return ManifestRecord(
                run_id=run_id,
                source_id=source.source_id,
                trade_date=trade_date,
                url=url,
                http_status=None,
                http_last_modified=None,
                ingested_at_utc=self._now_utc(),
                byte_size=0,
                sha256=compute_sha256(b""),
                row_count=None,
                validation_status=ValidationStatus.MISSING_CREDENTIALS,
                raw_path=None,
                notes=cred_error,
            )

        response, transport_error = self._fetch_with_retries(
            client=client,
            url=url,
            user_agent=user_agent,
            rate_limit_rps=source.rate_limit_rps,
        )
        ingested_at_utc = self._now_utc()

        if transport_error is not None or response is None:
            return ManifestRecord(
                run_id=run_id,
                source_id=source.source_id,
                trade_date=trade_date,
                url=url,
                http_status=None,
                http_last_modified=None,
                ingested_at_utc=ingested_at_utc,
                byte_size=0,
                sha256=compute_sha256(b""),
                row_count=None,
                validation_status=ValidationStatus.NETWORK_ERROR,
                raw_path=None,
                notes=transport_error or "unknown transport error",
            )

        http_status = response.status_code
        http_last_modified = parse_http_last_modified(response.headers.get("last-modified"))
        payload = response.content

        if http_status < 200 or http_status >= 300:
            return ManifestRecord(
                run_id=run_id,
                source_id=source.source_id,
                trade_date=trade_date,
                url=url,
                http_status=http_status,
                http_last_modified=http_last_modified,
                ingested_at_utc=ingested_at_utc,
                byte_size=len(payload),
                sha256=compute_sha256(payload),
                row_count=None,
                validation_status=ValidationStatus.HTTP_ERROR,
                raw_path=None,
                notes=f"HTTP {http_status}",
            )

        if not payload or not payload.strip():
            return ManifestRecord(
                run_id=run_id,
                source_id=source.source_id,
                trade_date=trade_date,
                url=url,
                http_status=http_status,
                http_last_modified=http_last_modified,
                ingested_at_utc=ingested_at_utc,
                byte_size=len(payload),
                sha256=compute_sha256(payload),
                row_count=None,
                validation_status=ValidationStatus.EMPTY_PAYLOAD,
                raw_path=None,
                notes="HTTP 200 returned empty payload",
            )

        self._write_bytes_atomic(raw_path, payload)
        parse_result = validate_and_count_rows(parser, payload)
        notes_parts: list[str] = []
        if parse_result.note:
            notes_parts.append(parse_result.note)

        if not parse_result.ok:
            return ManifestRecord(
                run_id=run_id,
                source_id=source.source_id,
                trade_date=trade_date,
                url=url,
                http_status=http_status,
                http_last_modified=http_last_modified,
                ingested_at_utc=ingested_at_utc,
                byte_size=len(payload),
                sha256=compute_sha256(payload),
                row_count=None,
                validation_status=ValidationStatus.PARSE_ERROR,
                raw_path=relative_raw_path,
                notes="; ".join(notes_parts) if notes_parts else "payload parse failed",
            )

        status = ValidationStatus.OK
        if source.check_cutoff:
            cutoff_note = self._evaluate_cutoff(
                trade_date=trade_date,
                ingested_at_utc=ingested_at_utc,
                http_last_modified=http_last_modified,
            )
            if cutoff_note is not None:
                status = ValidationStatus.NEEDS_NEXT_DAY_REVIEW
                notes_parts.append(cutoff_note)

        return ManifestRecord(
            run_id=run_id,
            source_id=source.source_id,
            trade_date=trade_date,
            url=url,
            http_status=http_status,
            http_last_modified=http_last_modified,
            ingested_at_utc=ingested_at_utc,
            byte_size=len(payload),
            sha256=compute_sha256(payload),
            row_count=parse_result.row_count,
            validation_status=status,
            raw_path=relative_raw_path,
            notes="; ".join(notes_parts) if notes_parts else None,
        )

    def _resolve_user_agent(self, source: SourceConfig) -> tuple[str, str | None]:
        if source.user_agent_env is None:
            return self._config.collector.default_user_agent, None
        raw_value = self._env.get(source.user_agent_env, "").strip()
        if not raw_value:
            return (
                "",
                f"missing required environment variable {source.user_agent_env} "
                "(SEC Fair Access Policy requires Name/Org + contact email)",
            )
        lower_value = raw_value.lower()
        if any(marker in lower_value for marker in _PLACEHOLDER_UA_MARKERS):
            return (
                "",
                f"environment variable {source.user_agent_env} still uses placeholder email",
            )
        return raw_value, None

    def _fetch_with_retries(
        self,
        *,
        client: httpx.Client,
        url: str,
        user_agent: str,
        rate_limit_rps: float,
    ) -> tuple[httpx.Response | None, str | None]:
        headers = {"User-Agent": user_agent}
        max_retries = self._config.collector.max_retries
        backoff = self._config.collector.retry_backoff_seconds
        last_error: str | None = None
        last_response: httpx.Response | None = None

        for attempt in range(max_retries + 1):
            self._enforce_rate_limit(url, rate_limit_rps)
            try:
                response = client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < max_retries:
                    self._sleep_fn(backoff * (attempt + 1))
                    continue
                return None, last_error

            last_response = response
            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < max_retries:
                self._sleep_fn(backoff * (attempt + 1))
                continue
            return response, None

        return last_response, last_error

    def _enforce_rate_limit(self, url: str, rate_limit_rps: float) -> None:
        host = urlparse(url).netloc.lower()
        min_interval = 1.0 / rate_limit_rps
        now_mono = time.monotonic()
        last_ts = self._last_request_by_host.get(host)
        if last_ts is not None:
            elapsed = now_mono - last_ts
            if elapsed < min_interval:
                self._sleep_fn(min_interval - elapsed)
        self._last_request_by_host[host] = time.monotonic()

    def _evaluate_cutoff(
        self,
        *,
        trade_date: date,
        ingested_at_utc: datetime,
        http_last_modified: datetime | None,
    ) -> str | None:
        tz = self._config.collector.zone_info()
        cutoff_et = datetime.combine(
            trade_date,
            self._config.collector.cutoff_time_et,
            tzinfo=tz,
        )
        reasons: list[str] = []
        if http_last_modified is not None:
            lm_et = http_last_modified.astimezone(tz)
            if lm_et > cutoff_et:
                reasons.append(
                    f"http_last_modified {lm_et.isoformat()} > cutoff {cutoff_et.isoformat()}"
                )
        ingested_et = ingested_at_utc.astimezone(tz)
        if ingested_et > cutoff_et:
            reasons.append(
                f"ingested_at {ingested_et.isoformat()} > cutoff {cutoff_et.isoformat()}"
            )
        if not reasons:
            return None
        return "after 20:00 ET cutoff; next-day review required (" + "; ".join(reasons) + ")"

    def _now_utc(self) -> datetime:
        current = self._clock()
        if current.tzinfo is None:
            return current.replace(tzinfo=UTC)
        return current.astimezone(UTC)

    @staticmethod
    def _write_bytes_atomic(path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f"{path.suffix}.tmp")
        tmp_path.write_bytes(payload)
        tmp_path.replace(path)
