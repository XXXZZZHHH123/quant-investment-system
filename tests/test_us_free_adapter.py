"""Comprehensive offline tests for US free-tier raw -> L02 DuckDB adapter."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qis.calendar import NY_TZ, USMarketCalendar
from qis.data import ALL_TABLES, DuckDBPitStore
from qis.data.adapters import IngestSummary, ingest_free_raw_day
from qis.data.collector import (
    ManifestRecord,
    ValidationStatus,
    append_manifest_records,
    compute_sha256,
)
from qis.data.collector.parsers import cta_last_is_carried
from qis.universe import ThreeTierUniverseBuilder

REPO_ROOT = Path(__file__).resolve().parents[1]
TRADE_DATE = date(2026, 12, 1)


def _write_raw_file(
    raw_root: Path,
    source_id: str,
    trade_date: date,
    filename: str,
    content: str,
) -> Path:
    target = raw_root / f"source={source_id}" / f"date={trade_date.isoformat()}" / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _manifest_fetch(
    path: Path,
    source_id: str,
    ingested_at: datetime,
    *,
    last_modified: datetime | None = None,
    status: ValidationStatus = ValidationStatus.OK,
) -> ManifestRecord:
    payload = path.read_bytes()
    return ManifestRecord(
        run_id="run-1",
        source_id=source_id,
        trade_date=TRADE_DATE,
        url="https://example.com/fixture",
        http_status=200,
        http_last_modified=last_modified,
        ingested_at_utc=ingested_at,
        byte_size=len(payload),
        sha256=compute_sha256(payload),
        row_count=1,
        validation_status=status,
    )


def test_dual_class_cik_dedup_and_three_tier_universe(tmp_path: Path) -> None:
    """GOOG & GOOGL share CIK_0001652044; ThreeTierUniverseBuilder keeps 1 and excludes 1."""
    raw_root = tmp_path / "data" / "raw"
    sec_payload = {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [
            [1652044, "Alphabet Inc.", "GOOG", "Nasdaq"],
            [1652044, "Alphabet Inc.", "GOOGL", "Nasdaq"],
            [320193, "Apple Inc.", "AAPL", "Nasdaq"],
        ],
    }
    _write_raw_file(
        raw_root,
        "sec_company_tickers_exchange",
        TRADE_DATE,
        "company_tickers_exchange.json",
        json.dumps(sec_payload),
    )
    _write_raw_file(
        raw_root,
        "nasdaq_listed",
        TRADE_DATE,
        "nasdaqlisted.txt",
        "\n".join(
            [
                "Symbol|Security Name|Market Category|Test Issue|Financial Status|"
                "Round Lot Size|ETF|NextShares",
                "GOOG|Alphabet Inc. - Class C Capital Stock|Q|N|N|100|N|N",
                "GOOGL|Alphabet Inc. - Class A Common Stock|Q|N|N|100|N|N",
                "AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N",
                "File Creation Time: 1201202618:05|||||||",
            ]
        )
        + "\n",
    )

    with DuckDBPitStore(":memory:") as store:
        summary = ingest_free_raw_day(store, raw_root, TRADE_DATE)
        assert isinstance(summary, IngestSummary)
        assert summary.trade_date == TRADE_DATE
        # 2 issuers: CIK_0001652044 (Alphabet) + CIK_0000320193 (Apple)
        assert summary.issuers_upserted == 2
        assert summary.securities_upserted == 3
        assert summary.listings_upserted == 3
        assert summary.calendar_days_upserted == 1
        assert summary.skipped_test_issues == 0
        assert summary.sources_loaded == ("sec_company_tickers_exchange", "nasdaq_listed")

        cutoff = datetime(2026, 12, 1, 17, 0, tzinfo=NY_TZ)
        snapshot = store.snapshot(as_of_et=cutoff)
        audit = ThreeTierUniverseBuilder().build_universe(snapshot, cutoff)

        by_symbol = {rec.symbol: rec for rec in audit}
        assert by_symbol["AAPL"].status == "passed"
        assert by_symbol["AAPL"].issuer_id == "CIK_0000320193"

        # Alphabet dual-class: GOOG < GOOGL lexicographically -> GOOG passes, GOOGL excluded
        assert by_symbol["GOOG"].issuer_id == "CIK_0001652044"
        assert by_symbol["GOOGL"].issuer_id == "CIK_0001652044"
        assert by_symbol["GOOG"].security_id != by_symbol["GOOGL"].security_id
        assert by_symbol["GOOG"].status == "passed"
        assert by_symbol["GOOGL"].status == "excluded"
        assert by_symbol["GOOGL"].step_stopped == "issuer_dedup"
        assert by_symbol["GOOGL"].primary_reason == "duplicate_issuer_share_class"


def test_etf_nextshares_test_issue_and_otherlisted_mics(tmp_path: Path) -> None:
    """ETF/NextShares marked non-common, Test Issue skipped, and otherlisted MICs mapped."""
    raw_root = tmp_path / "data" / "raw"
    _write_raw_file(
        raw_root,
        "sec_company_tickers_exchange",
        TRADE_DATE,
        "company_tickers_exchange.json",
        json.dumps({"0": {"cik_str": 1163165, "ticker": "COP", "title": "CONOCOPHILLIPS"}}),
    )
    _write_raw_file(
        raw_root,
        "nasdaq_listed",
        TRADE_DATE,
        "nasdaqlisted.txt",
        "\n".join(
            [
                "Symbol|Security Name|Market Category|Test Issue|Financial Status|"
                "Round Lot Size|ETF|NextShares",
                "QQQ|Invesco QQQ Trust|Q|N|N|100|Y|N",
                "NXTS|Sample NextShares Fund|G|N|N|100|N|Y",
                "ZWZZT|Nasdaq Test Issue|Q|Y|N|100|N|N",
                "File Creation Time: 1201202618:05|||||||",
            ]
        )
        + "\n",
    )
    _write_raw_file(
        raw_root,
        "nasdaq_otherlisted",
        TRADE_DATE,
        "otherlisted.txt",
        "\n".join(
            [
                "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|"
                "Round Lot Size|Test Issue|NASDAQ Symbol",
                "COP|ConocoPhillips Common Stock|N|COP|N|100|N|COP",
                "SPY|SPDR S&P 500 ETF Trust|P|SPY|Y|100|N|SPY",
                "IEXX|IEX Listed Common|V|IEXX|N|100|N|IEXX",
                "AMEX|NYSE American Common|A|AMEX|N|100|N|AMEX",
                "BATSX|Cboe BZX Common|Z|BATSX|N|100|N|BATSX",
                "OTHR|Unknown Exchange Common|Q|OTHR|N|100|N|OTHR",
                "ZTEST|NYSE Test Issue|N|ZTEST|N|100|Y|ZTEST",
                "File Creation Time: 1201202618:05|||||||",
            ]
        )
        + "\n",
    )

    with DuckDBPitStore(":memory:") as store:
        summary = ingest_free_raw_day(store, raw_root, TRADE_DATE)
        assert summary.skipped_test_issues == 2
        assert summary.issuers_upserted == 8
        assert summary.listings_upserted == 8

        cutoff = datetime(2026, 12, 1, 17, 0, tzinfo=NY_TZ)
        snapshot = store.snapshot(as_of_et=cutoff)
        listings = {lst.symbol: lst for lst in snapshot.get_active_listings(cutoff)}

        assert "ZWZZT" not in listings
        assert "ZTEST" not in listings
        assert listings["QQQ"].exchange_mic == "XNAS"
        assert listings["COP"].exchange_mic == "XNYS"
        assert listings["SPY"].exchange_mic == "ARCX"
        assert listings["IEXX"].exchange_mic == "IEXG"
        assert listings["AMEX"].exchange_mic == "XASE"
        assert listings["BATSX"].exchange_mic == "BATS"
        assert listings["OTHR"].exchange_mic == "US_Q"
        assert listings["OTHR"].security_id == "SEC_SYM_OTHR_OTHR"

        audit = ThreeTierUniverseBuilder().build_universe(snapshot, cutoff)
        by_symbol = {rec.symbol: rec for rec in audit}
        assert by_symbol["QQQ"].status == "excluded"
        assert by_symbol["QQQ"].primary_reason == "non_common_stock"
        assert by_symbol["SPY"].status == "excluded"
        assert by_symbol["SPY"].primary_reason == "non_common_stock"
        assert by_symbol["NXTS"].status == "excluded"
        assert by_symbol["NXTS"].primary_reason == "non_common_stock"
        assert by_symbol["COP"].status == "passed"


@pytest.mark.parametrize(
    ("previous_close_date", "is_carried"),
    [
        (None, False),
        ("\t  ", False),
        (" _ ", False),
        (" 00000000 ", False),
        ("_10/25/2024", True),
        ("2026-11-27", True),
        ("20261201", True),
    ],
)
def test_cta_carry_predicate(previous_close_date: str | None, is_carried: bool) -> None:
    assert cta_last_is_carried(previous_close_date) is is_carried


def test_cta_eodsum_preamble_precedence_and_missing_value_honesty(tmp_path: Path) -> None:
    """CTA preserves consolidated priority and volume when a previous close is carried."""
    raw_root = tmp_path / "data" / "raw"
    _write_raw_file(
        raw_root,
        "sec_company_tickers_exchange",
        TRADE_DATE,
        "company_tickers_exchange.json",
        json.dumps(
            {
                "fields": ["cik", "name", "ticker", "exchange"],
                "data": [
                    [320193, "Apple Inc.", "AAPL", "Nasdaq"],
                    [1163165, "CONOCOPHILLIPS", "COP", "NYSE"],
                    [67887, "Moog Inc.", "MOG.B", "NYSE"],
                ],
            }
        ),
    )
    _write_raw_file(
        raw_root,
        "nasdaq_listed",
        TRADE_DATE,
        "nasdaqlisted.txt",
        "\n".join(
            [
                "Symbol|Security Name|Market Category|Test Issue|Financial Status|"
                "Round Lot Size|ETF|NextShares",
                "AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N",
                "File Creation Time: 1201202618:05|||||||",
            ]
        )
        + "\n",
    )
    _write_raw_file(
        raw_root,
        "nasdaq_otherlisted",
        TRADE_DATE,
        "otherlisted.txt",
        "\n".join(
            [
                "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|"
                "Round Lot Size|Test Issue|NASDAQ Symbol",
                "COP|ConocoPhillips Common Stock|N|COP|N|100|N|COP",
                "MOG.B|Moog Inc. Class B|N|MOG.B|N|100|N|MOG.B",
                "File Creation Time: 1201202618:05|||||||",
            ]
        )
        + "\n",
    )
    _write_raw_file(
        raw_root,
        "cta_eodsum",
        TRADE_DATE,
        "CTA.Summary.EODSUM.20261201.csv",
        "\n".join(
            [
                "Tue Dec 01 21:26:29 EDT 2026 prod",
                "Msg Cat/Type,partiId,Symbol,openPrice,highPrice,"
                "lowPrice,lastClosePrice,prevClosePriceDate,totalVolume",
                "FractionalParticipantEODSummary,N,AAPL,225.00,226.50,224.00,225.75, ,1000",
                "FractionalConsolidatedEODSummary,C,AAPL,,227.00,_,226.10,00000000,5500000",
                "FractionalParticipantEODSummary,N,COP,108.2500,109.0000,107.5000,108.8000,_,987654",
                "FractionalParticipantEODSummary,N,MOG.B,200.00,201.00,199.00,200.75,,24",
                "FractionalConsolidatedEODSummary,C,MOG.B,200.00,201.00,199.00,198.87,_11/27/2026,31",
                "FractionalConsolidatedEODSummary,C,UNKN,10.00,11.00,9.50,10.50,,12345",
            ]
        )
        + "\n",
    )

    with DuckDBPitStore(":memory:") as store:
        summary = ingest_free_raw_day(store, raw_root, TRADE_DATE)
        assert summary.daily_bars_upserted == 3
        assert "cta_eodsum" in summary.sources_loaded

        cutoff = datetime(2026, 12, 1, 17, 0, tzinfo=NY_TZ)
        snapshot = store.snapshot(as_of_et=cutoff)
        bars = {
            bar.security_id: bar
            for bar in snapshot.get_daily_bars(
                ["SEC_CIK_0000320193_AAPL", "SEC_CIK_0001163165_COP", "SEC_CIK_0000067887_MOG.B"],
                TRADE_DATE,
                TRADE_DATE,
                cutoff,
            )
        }

        aapl_bar = bars["SEC_CIK_0000320193_AAPL"]
        assert aapl_bar.price_basis == "unadjusted"
        assert aapl_bar.volume_scope == "consolidated"
        # Blank openPrice and '_' lowPrice MUST stay None (never silent zero-fill!)
        assert aapl_bar.open_raw is None
        assert aapl_bar.low_raw is None
        assert aapl_bar.high_raw == Decimal("227.00")
        assert aapl_bar.close_raw == Decimal("226.10")
        assert aapl_bar.volume_raw == 5500000

        cop_bar = bars["SEC_CIK_0001163165_COP"]
        assert cop_bar.volume_scope == "participant"
        assert cop_bar.open_raw == Decimal("108.2500")
        assert cop_bar.close_raw == Decimal("108.8000")
        assert cop_bar.volume_raw == 987654

        moog_bar = bars["SEC_CIK_0000067887_MOG.B"]
        assert moog_bar.volume_scope == "consolidated"
        assert moog_bar.volume_raw == 31
        assert moog_bar.open_raw == Decimal("200.00")
        assert moog_bar.close_raw is None


def test_manifest_timestamps_and_idempotency(tmp_path: Path) -> None:
    """Manifest UTC timestamps convert to NY TZ; re-ingestion is 100% idempotent."""
    raw_root = tmp_path / "data" / "raw"
    manifest_path = tmp_path / "data" / "curated" / "ingest_manifest.parquet"

    nasdaq_path = _write_raw_file(
        raw_root,
        "nasdaq_listed",
        TRADE_DATE,
        "nasdaqlisted.txt",
        "\n".join(
            [
                "Symbol|Security Name|Market Category|Test Issue|Financial Status|"
                "Round Lot Size|ETF|NextShares",
                "AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N",
                "File Creation Time: 1201202618:05|||||||",
            ]
        )
        + "\n",
    )
    cta_path = _write_raw_file(
        raw_root,
        "cta_eodsum",
        TRADE_DATE,
        "CTA.Summary.EODSUM.20261201.csv",
        "\n".join(
            [
                "msgType,partiId,symbol,openPrice,highPrice,lowPrice,closePrice,totalVolume",
                "ConsolidatedEODSummary,C,AAPL,225.00,227.00,224.50,226.10,4000000",
            ]
        )
        + "\n",
    )

    nasdaq_mod_utc = datetime(2026, 12, 1, 22, 5, 0, tzinfo=UTC)
    nasdaq_ing_utc = datetime(2026, 12, 1, 23, 10, 0, tzinfo=UTC)
    cta_mod_utc = datetime(2026, 12, 2, 0, 6, 35, tzinfo=UTC)  # 19:06:35 EST on Dec 1
    cta_ing_utc = datetime(2026, 12, 2, 2, 15, 0, tzinfo=UTC)

    cta_fetch = _manifest_fetch(
        cta_path,
        "cta_eodsum",
        cta_ing_utc,
        last_modified=cta_mod_utc,
        status=ValidationStatus.NEEDS_NEXT_DAY_REVIEW,
    )

    append_manifest_records(
        manifest_path,
        [
            _manifest_fetch(
                nasdaq_path, "nasdaq_listed", nasdaq_ing_utc, last_modified=nasdaq_mod_utc
            ),
            cta_fetch.model_copy(
                update={
                    "run_id": "early-unmatched",
                    "ingested_at_utc": datetime(2026, 12, 2, 0, 25, tzinfo=UTC),
                    "sha256": "0" * 64,
                    "validation_status": ValidationStatus.OK,
                }
            ),
            cta_fetch,
            cta_fetch.model_copy(
                update={
                    "run_id": "late-identical",
                    "ingested_at_utc": datetime(2026, 12, 2, 3, 0, tzinfo=UTC),
                    "validation_status": ValidationStatus.OK,
                }
            ),
        ],
    )

    with DuckDBPitStore(":memory:") as store:
        cal = USMarketCalendar()
        s1 = ingest_free_raw_day(
            store, raw_root, TRADE_DATE, calendar=cal, manifest_path=manifest_path
        )
        s2 = ingest_free_raw_day(
            store, raw_root, TRADE_DATE, calendar=cal, manifest_path=manifest_path
        )
        assert s1 == s2

        # The header predates the cutoff. The matching payload was only fetched at 21:15 ET.
        before_cta = datetime(2026, 12, 1, 20, 0, 0, tzinfo=NY_TZ)
        snap_before = store.snapshot(as_of_et=before_cta)
        assert len(snap_before.get_active_listings(before_cta)) == 1
        assert (
            len(
                snap_before.get_daily_bars(
                    ["SEC_SYM_AAPL_AAPL"], TRADE_DATE, TRADE_DATE, before_cta
                )
            )
            == 0
        )

        after_cta = datetime(2026, 12, 1, 21, 15, tzinfo=NY_TZ)
        snap_after = store.snapshot(as_of_et=after_cta)
        bars_after = snap_after.get_daily_bars(
            ["SEC_SYM_AAPL_AAPL"], TRADE_DATE, TRADE_DATE, after_cta
        )
        assert len(bars_after) == 1
        assert bars_after[0].available_at == cta_ing_utc.astimezone(NY_TZ)
        assert bars_after[0].ingested_at == cta_ing_utc.astimezone(NY_TZ)

        # Idempotency: exact row counts in DuckDB
        for table_name, expected_count in (
            ("dim_issuer", 1),
            ("dim_security", 1),
            ("dim_listing", 1),
            ("fact_daily_bar_raw", 1),
            ("calendar_market_settlement", 1),
        ):
            row = store.conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()
            assert row is not None and row[0] == expected_count


@pytest.mark.parametrize(
    "invalid_evidence",
    [
        {"sha256": "0" * 64},
        {"trade_date": date(2026, 11, 30)},
        {"source_id": "nasdaq_otherlisted"},
        {"validation_status": ValidationStatus.SKIPPED_EXISTING, "http_status": None},
        {"validation_status": ValidationStatus.PARSE_ERROR},
    ],
)
def test_forward_ingest_rejects_artifact_without_matching_fetch(
    tmp_path: Path, invalid_evidence: dict[str, object]
) -> None:
    raw_root = tmp_path / "raw"
    manifest_path = tmp_path / "ingest_manifest.parquet"
    path = _write_raw_file(
        raw_root,
        "nasdaq_listed",
        TRADE_DATE,
        "nasdaqlisted.txt",
        "Symbol|Security Name\nAAPL|Apple\n",
    )
    fetch = _manifest_fetch(path, "nasdaq_listed", datetime(2026, 12, 1, 18, 5, tzinfo=NY_TZ))
    append_manifest_records(manifest_path, [fetch.model_copy(update=invalid_evidence)])

    with DuckDBPitStore(":memory:") as store:
        with pytest.raises(ValueError, match="No successful manifest fetch matches nasdaq_listed"):
            ingest_free_raw_day(store, raw_root, TRADE_DATE, manifest_path=manifest_path)
        assert store.conn.execute("SELECT COUNT(*) FROM dim_listing").fetchone() == (0,)


@pytest.mark.parametrize("late_source", ["nasdaq_listed", "sec_company_tickers_exchange"])
def test_forward_cta_identity_waits_for_directory_and_sec_mapping(
    tmp_path: Path, late_source: str
) -> None:
    raw_root = tmp_path / "raw"
    manifest_path = tmp_path / "ingest_manifest.parquet"
    early = datetime(2026, 12, 1, 18, 10, tzinfo=NY_TZ)
    late = datetime(2026, 12, 1, 22, 5, tzinfo=NY_TZ)
    cutoff = datetime(2026, 12, 1, 20, 0, tzinfo=NY_TZ)
    fetches: list[ManifestRecord] = []
    for source_id, filename, content in (
        ("nasdaq_listed", "nasdaqlisted.txt", "Symbol|Security Name\nAAPL|Apple\n"),
        (
            "sec_company_tickers_exchange",
            "company_tickers_exchange.json",
            '{"data": [[320193, "Apple Inc.", "AAPL", "Nasdaq"]]}',
        ),
        (
            "cta_eodsum",
            "CTA.Summary.EODSUM.20261201.csv",
            "msgType,symbol,closePrice\nConsolidatedEODSummary,AAPL,226.10\n",
        ),
    ):
        path = _write_raw_file(raw_root, source_id, TRADE_DATE, filename, content)
        last_modified = late if source_id == late_source else None
        fetches.append(_manifest_fetch(path, source_id, early, last_modified=last_modified))
    append_manifest_records(manifest_path, fetches)

    with DuckDBPitStore(":memory:") as store:
        ingest_free_raw_day(store, raw_root, TRADE_DATE, manifest_path=manifest_path)
        security_ids = ["SEC_CIK_0000320193_AAPL"]
        before = store.snapshot(as_of_et=cutoff)
        assert not before.get_active_listings(cutoff)
        assert not before.get_daily_bars(security_ids, TRADE_DATE, TRADE_DATE, cutoff)
        after = store.snapshot(as_of_et=late)
        assert len(after.get_active_listings(late)) == 1
        (bar,) = after.get_daily_bars(security_ids, TRADE_DATE, TRADE_DATE, late)
        assert bar.available_at == late
        assert bar.ingested_at == early


@pytest.mark.parametrize("conflicting_source", ["nasdaq_listed", "cta_eodsum"])
def test_forward_ingest_preserves_existing_version(tmp_path: Path, conflicting_source: str) -> None:
    raw_root = tmp_path / "raw"
    manifest_path = tmp_path / "ingest_manifest.parquet"
    early = datetime(2026, 12, 1, 18, 10, tzinfo=NY_TZ)
    late = datetime(2026, 12, 1, 22, 5, tzinfo=NY_TZ)
    directory = _write_raw_file(
        raw_root,
        "nasdaq_listed",
        TRADE_DATE,
        "nasdaqlisted.txt",
        "Symbol|Security Name\nAAPL|Apple\n",
    )
    cta = _write_raw_file(
        raw_root,
        "cta_eodsum",
        TRADE_DATE,
        "CTA.Summary.EODSUM.20261201.csv",
        "msgType,symbol,closePrice\nConsolidatedEODSummary,AAPL,226.10\n",
    )
    append_manifest_records(
        manifest_path,
        [
            _manifest_fetch(directory, "nasdaq_listed", early),
            _manifest_fetch(cta, "cta_eodsum", early),
        ],
    )

    with DuckDBPitStore(":memory:") as store:
        ingest_free_raw_day(store, raw_root, TRADE_DATE, manifest_path=manifest_path)

        # A fresh manifest can prove the replacement but cannot overwrite the earlier version.
        replacement = cta if conflicting_source == "cta_eodsum" else directory
        if replacement == cta:
            replacement.write_text(
                replacement.read_text(encoding="utf-8").replace("226.10", "227.10"),
                encoding="utf-8",
            )
        late_manifest = tmp_path / "later.parquet"
        append_manifest_records(
            late_manifest, [_manifest_fetch(replacement, conflicting_source, late)]
        )
        (directory if replacement == cta else cta).unlink()

        with pytest.raises(ValueError, match="Forward import would replace a different record"):
            ingest_free_raw_day(store, raw_root, TRADE_DATE, manifest_path=late_manifest)

        snapshot = store.snapshot(as_of_et=late)
        (listing,) = snapshot.get_active_listings(early)
        (bar,) = snapshot.get_daily_bars([listing.security_id], TRADE_DATE, TRADE_DATE, early)
        assert bar.close_raw == Decimal("226.10")
        assert bar.available_at == early


def test_cli_ingest_raw_to_l02_e2e_with_parquet_export(tmp_path: Path) -> None:
    """CLI `scripts/ingest_raw_to_l02.py` ingests raw data into DuckDB & exports Parquet."""
    raw_root = tmp_path / "data" / "raw"
    _write_raw_file(
        raw_root,
        "nasdaq_listed",
        TRADE_DATE,
        "nasdaqlisted.txt",
        "\n".join(
            [
                "Symbol|Security Name|Market Category|Test Issue|Financial Status|"
                "Round Lot Size|ETF|NextShares",
                "MSFT|Microsoft Corporation - Common Stock|Q|N|N|100|N|N",
                "File Creation Time: 1201202618:05|||||||",
            ]
        )
        + "\n",
    )
    _write_raw_file(
        raw_root,
        "cta_eodsum",
        TRADE_DATE,
        "CTA.Summary.EODSUM.20261201.csv",
        "\n".join(
            [
                "msgType,partiId,symbol,openPrice,highPrice,lowPrice,closePrice,totalVolume",
                "ConsolidatedEODSummary,C,MSFT,420.00,425.00,419.00,424.50,15000000",
            ]
        )
        + "\n",
    )

    db_path = tmp_path / "out" / "qis.duckdb"
    export_dir = tmp_path / "out" / "parquet_snapshot"
    cmd = [
        sys.executable,
        str(REPO_ROOT / "scripts" / "ingest_raw_to_l02.py"),
        "--base-dir",
        str(tmp_path),
        "--trade-date",
        TRADE_DATE.isoformat(),
        "--db-path",
        str(db_path),
        "--export-parquet-dir",
        str(export_dir),
    ]
    forward = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8")
    assert forward.returncode == 1
    assert "Forward import requires ingest_manifest.parquet" in forward.stderr
    assert not db_path.exists()

    proc = subprocess.run(
        [*cmd, "--historical"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "[ingest_raw_to_l02] mode=historical" in proc.stdout
    assert "bars=1" in proc.stdout
    assert db_path.exists()
    for table_name in ALL_TABLES:
        assert (export_dir / f"{table_name}.parquet").exists()

    with DuckDBPitStore(db_path) as store:
        cutoff = datetime(2026, 12, 1, 17, 0, tzinfo=NY_TZ)
        bars = store.snapshot(as_of_et=cutoff).get_daily_bars(
            ["SEC_SYM_MSFT_MSFT"], TRADE_DATE, TRADE_DATE, cutoff
        )
        assert len(bars) == 1
        assert bars[0].close_raw == Decimal("424.50")
