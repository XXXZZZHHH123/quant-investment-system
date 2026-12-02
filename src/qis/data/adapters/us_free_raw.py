"""US Free-Tier Raw Collector -> L02 DuckDB Ingestion Adapter.

Transforms raw files collected by `qis.data.collector` (`sec_company_tickers_exchange`,
`nasdaq_listed`, `nasdaq_otherlisted`, `cta_eodsum`) into immutable L02 Point-in-Time
records and upserts them idempotently into `DuckDBPitStore`.

Enforces QIS iron rules:
- Dual-clock PIT (`available_at` & `ingested_at` in `America/New_York`).
- Unadjusted prices only (`price_basis="unadjusted"`).
- Three-tier identity (`issuer_id`, `security_id`, `listing_id`).
- Missing-value honesty (blank / `_` prices & volumes preserved as `None`).
- Deterministic ordering and 100% cross-platform `pathlib.Path` + UTF-8 I/O.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict

from qis.calendar import NY_TZ, USMarketCalendar
from qis.data.contracts import (
    DailyBarRaw,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)
from qis.data.store import DuckDBPitStore

DIRECTORY_SOURCE_ID = "us_free_collector"
CTA_SOURCE_ID = "cta_eodsum"

OTHERLISTED_EXCHANGE_MIC_MAP: dict[str, str] = {
    "N": "XNYS",
    "A": "XASE",
    "P": "ARCX",
    "Z": "BATS",
    "V": "IEXG",
}

_CONSOLIDATED_MSG_TYPES: frozenset[str] = frozenset(
    {"ConsolidatedEODSummary", "FractionalConsolidatedEODSummary"}
)
_PARTICIPANT_MSG_TYPES: frozenset[str] = frozenset(
    {"ParticipantEODSummary", "FractionalParticipantEODSummary"}
)


class IngestSummary(BaseModel):
    """Immutable summary of a single-day free-tier raw -> L02 ingestion run."""

    model_config = ConfigDict(frozen=True)

    trade_date: date
    issuers_upserted: int
    securities_upserted: int
    listings_upserted: int
    daily_bars_upserted: int
    calendar_days_upserted: int
    skipped_test_issues: int
    sources_loaded: tuple[str, ...]


@dataclass(frozen=True)
class _ManifestTimestamps:
    available_at: datetime
    ingested_at: datetime


@dataclass(frozen=True)
class _ParsedDirectoryRow:
    symbol: str
    security_name: str
    exchange_mic: str
    security_type: str
    is_common_stock: bool
    source_id: str
    available_at: datetime


def _ensure_ny_aware(dt: datetime, field_name: str) -> datetime:
    """Validate that `dt` is timezone-aware and convert to `America/New_York`."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware, got naive datetime: {dt!r}")
    return dt.astimezone(NY_TZ)


def _map_otherlisted_mic(exchange_code: str) -> str:
    """Map Nasdaq `otherlisted.txt` Exchange code to ISO 10383 MIC."""
    code = exchange_code.strip().upper()
    if code in OTHERLISTED_EXCHANGE_MIC_MAP:
        return OTHERLISTED_EXCHANGE_MIC_MAP[code]
    return f"US_{code}" if code else "US_UNKNOWN"


def _source_day_dir(raw_root: Path, source_id: str, trade_date: date) -> Path:
    return raw_root / f"source={source_id}" / f"date={trade_date.isoformat()}"


def _default_close_et(calendar: USMarketCalendar, trade_date: date) -> datetime:
    if calendar.is_trading_day(trade_date):
        return calendar.market_close_et(trade_date)
    return datetime.combine(trade_date, time(16, 0), tzinfo=NY_TZ)


def _read_manifest_timestamps(
    manifest_path: Path | None,
    trade_date: date,
) -> dict[str, _ManifestTimestamps]:
    """Read per-source `available_at` and `ingested_at` from `ingest_manifest.parquet`."""
    if manifest_path is None or not manifest_path.exists():
        return {}

    table = pq.read_table(manifest_path)
    rows: list[dict[str, Any]] = table.to_pylist()
    result: dict[str, _ManifestTimestamps] = {}

    for row in rows:
        row_date = row.get("trade_date")
        if row_date != trade_date:
            continue
        source_id = row.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            continue

        status = str(row.get("validation_status") or "")
        if status in {
            "http_error",
            "network_error",
            "missing_credentials",
            "empty_payload",
            "parse_error",
        }:
            continue

        raw_ingested = row.get("ingested_at_utc") or row.get("fetched_at_utc")
        raw_last_mod = row.get("http_last_modified") or row.get("last_modified_utc")

        if not isinstance(raw_ingested, datetime):
            continue
        ingested_ny = _ensure_ny_aware(raw_ingested, "ingested_at_utc")

        if isinstance(raw_last_mod, datetime):
            avail_ny = _ensure_ny_aware(raw_last_mod, "http_last_modified")
        else:
            avail_ny = ingested_ny

        # Keep first valid record (or upgrade if a later row supplies http_last_modified)
        if source_id not in result or (
            isinstance(raw_last_mod, datetime) and status == "ok"
        ):
            result[source_id] = _ManifestTimestamps(
                available_at=avail_ny,
                ingested_at=ingested_ny,
            )

    return result


def _resolve_source_timestamps(
    source_id: str,
    manifest_map: dict[str, _ManifestTimestamps],
    default_ts: datetime,
    available_at_override: datetime | None,
    ingested_at_override: datetime | None,
) -> _ManifestTimestamps:
    base = manifest_map.get(
        source_id,
        _ManifestTimestamps(available_at=default_ts, ingested_at=default_ts),
    )
    avail = (
        _ensure_ny_aware(available_at_override, "available_at_override")
        if available_at_override is not None
        else base.available_at
    )
    ingested = (
        _ensure_ny_aware(ingested_at_override, "ingested_at_override")
        if ingested_at_override is not None
        else base.ingested_at
    )
    return _ManifestTimestamps(available_at=avail, ingested_at=ingested)


def _parse_sec_tickers(path: Path) -> dict[str, tuple[str, str]]:
    """Parse SEC `company_tickers_exchange.json` into `SYMBOL -> (cik10, legal_name)`."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    mapping: dict[str, tuple[str, str]] = {}

    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        fields_raw = payload.get("fields")
        fields = (
            [str(f).strip().lower() for f in fields_raw]
            if isinstance(fields_raw, list)
            else ["cik", "name", "ticker", "exchange"]
        )
        cik_idx = fields.index("cik") if "cik" in fields else 0
        name_idx = fields.index("name") if "name" in fields else 1
        ticker_idx = fields.index("ticker") if "ticker" in fields else 2

        for row in payload["data"]:
            if not isinstance(row, list):
                continue
            max_idx = max(cik_idx, name_idx, ticker_idx)
            if len(row) <= max_idx:
                continue
            raw_cik = row[cik_idx]
            raw_name = row[name_idx]
            raw_ticker = row[ticker_idx]
            if raw_cik is None or raw_ticker is None:
                continue
            symbol = str(raw_ticker).strip().upper()
            if not symbol:
                continue
            cik10 = f"{int(raw_cik):010d}"
            legal_name = str(raw_name or "").strip() or symbol
            mapping.setdefault(symbol, (cik10, legal_name))
        return mapping

    if isinstance(payload, dict):
        for entry in payload.values():
            if not isinstance(entry, dict):
                continue
            raw_cik = entry.get("cik") if entry.get("cik") is not None else entry.get("cik_str")
            raw_name = entry.get("name") if entry.get("name") is not None else entry.get("title")
            raw_ticker = entry.get("ticker")
            if raw_cik is None or raw_ticker is None:
                continue
            symbol = str(raw_ticker).strip().upper()
            if not symbol:
                continue
            cik10 = f"{int(raw_cik):010d}"
            legal_name = str(raw_name or "").strip() or symbol
            mapping.setdefault(symbol, (cik10, legal_name))

    return mapping


def _parse_nasdaq_directory(
    path: Path,
    *,
    is_otherlisted: bool,
    source_id: str,
    available_at: datetime,
) -> tuple[list[_ParsedDirectoryRow], int]:
    """Parse `nasdaqlisted.txt` or `otherlisted.txt` into directory rows & skipped count."""
    raw_lines = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not raw_lines:
        return [], 0

    if raw_lines[-1].startswith("File Creation Time:"):
        raw_lines = raw_lines[:-1]
    if len(raw_lines) < 2:
        return [], 0

    reader = csv.DictReader(raw_lines, delimiter="|", restval="")
    rows: list[_ParsedDirectoryRow] = []
    skipped_test_issues = 0

    for raw_row in reader:
        norm = {
            (k.strip() if k is not None else ""): (v.strip() if v is not None else "")
            for k, v in raw_row.items()
        }
        test_issue = norm.get("Test Issue", "").upper()
        if test_issue == "Y":
            skipped_test_issues += 1
            continue

        raw_symbol = norm.get("ACT Symbol", "") if is_otherlisted else norm.get("Symbol", "")
        if not raw_symbol and is_otherlisted:
            raw_symbol = norm.get("Symbol", "")
        symbol = raw_symbol.strip().upper()
        if not symbol:
            continue

        security_name = norm.get("Security Name", "").strip() or symbol
        is_etf = norm.get("ETF", "").upper() == "Y"
        is_nextshares = (not is_otherlisted) and (norm.get("NextShares", "").upper() == "Y")

        if is_etf:
            security_type = "etf"
        elif is_nextshares:
            security_type = "nextshares"
        else:
            security_type = "common_stock"

        is_common_stock = security_type == "common_stock"
        exchange_mic = (
            _map_otherlisted_mic(norm.get("Exchange", "")) if is_otherlisted else "XNAS"
        )

        rows.append(
            _ParsedDirectoryRow(
                symbol=symbol,
                security_name=security_name,
                exchange_mic=exchange_mic,
                security_type=security_type,
                is_common_stock=is_common_stock,
                source_id=source_id,
                available_at=available_at,
            )
        )

    return rows, skipped_test_issues


def _parse_decimal_optional(raw: str | None) -> Decimal | None:
    """Parse exact `Decimal` or return `None` for blank / `_` (never silent zero-fill)."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned == "_":
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _parse_volume_optional(raw: str | None) -> int | None:
    """Parse non-negative integer volume or return `None` for blank / `_`."""
    dec = _parse_decimal_optional(raw)
    if dec is None or dec < 0:
        return None
    return int(dec)


def _col_index(col_map: dict[str, int], *candidates: str) -> int | None:
    for name in candidates:
        if name in col_map:
            return col_map[name]
    return None


def _cell(row: list[str], idx: int | None) -> str | None:
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def _parse_cta_eodsum(
    path: Path,
    *,
    trade_date: date,
    symbol_to_security_id: dict[str, str],
    available_at: datetime,
    ingested_at: datetime,
) -> list[DailyBarRaw]:
    """Parse NYSE `CTA.Summary.EODSUM.{yyyymmdd}.csv` with consolidated-first precedence."""
    text = path.read_text(encoding="utf-8")
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)

    # Real NYSE CTA EODSUM files start with a single-column timestamp banner line
    # (e.g. "Tue Dec 01 21:26:29 EDT 2026 prod") before the CSV header row.
    if header is not None and len(header) == 1 and header[0].strip():
        header = next(reader, None)

    if not header or len(header) < 2:
        return []

    col_map = {col.strip().lower(): idx for idx, col in enumerate(header) if col.strip()}
    msg_idx = _col_index(col_map, "msg cat/type", "msgtype", "msg_type")
    sym_idx = _col_index(col_map, "symbol")
    open_idx = _col_index(col_map, "openprice", "open_price")
    high_idx = _col_index(col_map, "highprice", "high_price")
    low_idx = _col_index(col_map, "lowprice", "low_price")
    close_idx = _col_index(col_map, "lastcloseprice", "closeprice", "close_price")
    vol_idx = _col_index(col_map, "totalvolume", "total_volume")

    if msg_idx is None or sym_idx is None:
        return []

    # symbol -> (priority_rank, DailyBarRaw); rank 0 = consolidated, 1 = participant
    selected_by_symbol: dict[str, tuple[int, DailyBarRaw]] = {}

    for row in reader:
        if not any(cell.strip() for cell in row):
            continue
        msg_type = (_cell(row, msg_idx) or "").strip()
        if msg_type in _CONSOLIDATED_MSG_TYPES:
            priority = 0
            volume_scope = "consolidated"
        elif msg_type in _PARTICIPANT_MSG_TYPES:
            priority = 1
            volume_scope = "participant"
        else:
            continue

        symbol = (_cell(row, sym_idx) or "").strip().upper()
        if not symbol:
            continue
        security_id = symbol_to_security_id.get(symbol)
        if security_id is None:
            continue

        existing = selected_by_symbol.get(symbol)
        if existing is not None and existing[0] <= priority:
            continue

        bar = DailyBarRaw(
            security_id=security_id,
            trade_date=trade_date,
            source_id=CTA_SOURCE_ID,
            price_basis="unadjusted",
            open_raw=_parse_decimal_optional(_cell(row, open_idx)),
            high_raw=_parse_decimal_optional(_cell(row, high_idx)),
            low_raw=_parse_decimal_optional(_cell(row, low_idx)),
            close_raw=_parse_decimal_optional(_cell(row, close_idx)),
            volume_raw=_parse_volume_optional(_cell(row, vol_idx)),
            volume_scope=volume_scope,
            available_at=available_at,
            ingested_at=ingested_at,
        )
        selected_by_symbol[symbol] = (priority, bar)

    bars = [pair[1] for pair in selected_by_symbol.values()]
    bars.sort(key=lambda b: b.security_id)
    return bars


def ingest_free_raw_day(
    store: DuckDBPitStore,
    raw_root: Path,
    trade_date: date,
    *,
    calendar: USMarketCalendar | None = None,
    manifest_path: Path | None = None,
    available_at_override: datetime | None = None,
    ingested_at_override: datetime | None = None,
) -> IngestSummary:
    """Ingest one day of US free-tier raw artifacts into L02 `DuckDBPitStore`."""
    cal = calendar if calendar is not None else USMarketCalendar()
    default_ts = _default_close_et(cal, trade_date)
    manifest_map = _read_manifest_timestamps(manifest_path, trade_date)
    sources_loaded: list[str] = []

    # 1. SEC company_tickers_exchange.json
    sec_tickers_path = (
        _source_day_dir(raw_root, "sec_company_tickers_exchange", trade_date)
        / "company_tickers_exchange.json"
    )
    sec_tickers: dict[str, tuple[str, str]] = {}
    if sec_tickers_path.exists():
        sec_tickers = _parse_sec_tickers(sec_tickers_path)
        sources_loaded.append("sec_company_tickers_exchange")

    # 2. Nasdaq & Other Listed Symbol Directories
    directory_rows: list[_ParsedDirectoryRow] = []
    skipped_test_issues = 0

    nasdaq_path = _source_day_dir(raw_root, "nasdaq_listed", trade_date) / "nasdaqlisted.txt"
    if nasdaq_path.exists():
        ts = _resolve_source_timestamps(
            "nasdaq_listed",
            manifest_map,
            default_ts,
            available_at_override,
            ingested_at_override,
        )
        parsed_rows, skipped = _parse_nasdaq_directory(
            nasdaq_path,
            is_otherlisted=False,
            source_id="nasdaq_listed",
            available_at=ts.available_at,
        )
        directory_rows.extend(parsed_rows)
        skipped_test_issues += skipped
        sources_loaded.append("nasdaq_listed")

    other_path = _source_day_dir(raw_root, "nasdaq_otherlisted", trade_date) / "otherlisted.txt"
    if other_path.exists():
        ts = _resolve_source_timestamps(
            "nasdaq_otherlisted",
            manifest_map,
            default_ts,
            available_at_override,
            ingested_at_override,
        )
        parsed_rows, skipped = _parse_nasdaq_directory(
            other_path,
            is_otherlisted=True,
            source_id="nasdaq_otherlisted",
            available_at=ts.available_at,
        )
        directory_rows.extend(parsed_rows)
        skipped_test_issues += skipped
        sources_loaded.append("nasdaq_otherlisted")

    # Build deterministic 3-tier identity records sorted by symbol
    directory_rows.sort(key=lambda r: (r.symbol, r.exchange_mic))

    issuers_by_id: dict[str, IssuerRecord] = {}
    securities_by_id: dict[str, SecurityRecord] = {}
    listings_by_id: dict[str, ListingRecord] = {}
    symbol_to_security_id: dict[str, str] = {}

    for row in directory_rows:
        sec_match = sec_tickers.get(row.symbol)
        if sec_match is not None:
            cik10, sec_legal_name = sec_match
            issuer_id = f"CIK_{cik10}"
            cik: str | None = cik10
            legal_name = sec_legal_name
        else:
            issuer_id = f"SYM_{row.symbol}"
            cik = None
            legal_name = row.security_name

        security_id = f"SEC_{issuer_id}_{row.symbol}"
        listing_id = f"LIST_{row.exchange_mic}_{row.symbol}"

        if issuer_id not in issuers_by_id:
            issuers_by_id[issuer_id] = IssuerRecord(
                issuer_id=issuer_id,
                cik=cik,
                legal_name=legal_name,
                effective_from=trade_date,
                available_at=row.available_at,
                source_id=DIRECTORY_SOURCE_ID,
            )

        if security_id not in securities_by_id:
            securities_by_id[security_id] = SecurityRecord(
                security_id=security_id,
                issuer_id=issuer_id,
                security_type=row.security_type,
                is_common_stock=row.is_common_stock,
                effective_from=trade_date,
                available_at=row.available_at,
                source_id=DIRECTORY_SOURCE_ID,
            )

        if listing_id not in listings_by_id:
            listings_by_id[listing_id] = ListingRecord(
                listing_id=listing_id,
                security_id=security_id,
                exchange_mic=row.exchange_mic,
                symbol=row.symbol,
                is_primary_listing=True,
                trading_status="active",
                effective_from=trade_date,
                available_at=row.available_at,
                source_id=DIRECTORY_SOURCE_ID,
            )

        symbol_to_security_id.setdefault(row.symbol, security_id)

    issuers = sorted(issuers_by_id.values(), key=lambda r: r.issuer_id)
    securities = sorted(securities_by_id.values(), key=lambda r: r.security_id)
    listings = sorted(listings_by_id.values(), key=lambda r: r.listing_id)

    # 3. CTA EODSUM Daily Bars
    yyyymmdd = trade_date.strftime("%Y%m%d")
    cta_path = (
        _source_day_dir(raw_root, CTA_SOURCE_ID, trade_date)
        / f"CTA.Summary.EODSUM.{yyyymmdd}.csv"
    )
    daily_bars: list[DailyBarRaw] = []
    if cta_path.exists():
        cta_ts = _resolve_source_timestamps(
            CTA_SOURCE_ID,
            manifest_map,
            default_ts,
            available_at_override,
            ingested_at_override,
        )
        # Merge existing active listings from store (PIT as of cta_ts.available_at)
        # with today's directory listings (today's directory takes precedence).
        existing_listings = store.snapshot(as_of_et=cta_ts.available_at).get_active_listings(
            cta_ts.available_at
        )
        merged_sym_map: dict[str, str] = {
            lst.symbol.upper(): lst.security_id for lst in existing_listings
        }
        merged_sym_map.update(symbol_to_security_id)

        daily_bars = _parse_cta_eodsum(
            cta_path,
            trade_date=trade_date,
            symbol_to_security_id=merged_sym_map,
            available_at=cta_ts.available_at,
            ingested_at=cta_ts.ingested_at,
        )
        sources_loaded.append(CTA_SOURCE_ID)

    # 4. Idempotent Upserts + Calendar Population
    issuers_upserted = store.upsert_issuers(issuers)
    securities_upserted = store.upsert_securities(securities)
    listings_upserted = store.upsert_listings(listings)
    daily_bars_upserted = store.upsert_daily_bars(daily_bars)
    calendar_days_upserted = store.populate_calendar(cal, trade_date, trade_date)

    return IngestSummary(
        trade_date=trade_date,
        issuers_upserted=issuers_upserted,
        securities_upserted=securities_upserted,
        listings_upserted=listings_upserted,
        daily_bars_upserted=daily_bars_upserted,
        calendar_days_upserted=calendar_days_upserted,
        skipped_test_issues=skipped_test_issues,
        sources_loaded=tuple(sources_loaded),
    )
