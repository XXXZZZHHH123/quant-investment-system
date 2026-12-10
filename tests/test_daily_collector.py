"""Deterministic offline tests for T4-05 free-tier forward daily collector."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import duckdb
import httpx
import pytest

from qis.data.collector import (
    REQUIRED_MANIFEST_COLUMNS,
    DailyCollector,
    ValidationStatus,
    load_collector_config,
    load_dotenv_file,
    read_manifest,
    validate_and_count_rows,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "configs" / "collector_us_free.yaml"

SAMPLE_NASDAQ_LISTED = (
    b"Symbol|Security Name|Market Category|Test Issue|Financial Status|"
    b"Round Lot Size|ETF|NextShares\n"
    b"AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N\n"
    b"MSFT|Microsoft Corporation - Common Stock|Q|N|N|100|N|N\n"
    b"File Creation Time: 1101202418:05|||||||\n"
)

SAMPLE_OTHER_LISTED = (
    b"ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
    b"MRO|Marathon Oil Corporation Common Stock|N|MRO|N|100|N|MRO\n"
    b"COP|ConocoPhillips Common Stock|N|COP|N|100|N|COP\n"
    b"File Creation Time: 1101202418:05|||||||\n"
)

SAMPLE_SEC_MASTER_IDX = (
    b"Description:           Master Index of EDGAR Dissemination Feed\n"
    b"Last Data Received:    November 1, 2024\n"
    b"CIK|Company Name|Form Type|Date Filed|Filename\n"
    b"--------------------------------------------------------------------------------\n"
    b"320193|Apple Inc.|10-K|2024-11-01|edgar/data/320193/0000320193-24-000123.txt\n"
    b"101778|MARATHON OIL CORP|8-K|2024-11-01|edgar/data/101778/0000101778-24-000145.txt\n"
)

SAMPLE_SEC_DAILY_INDEX_JSON = json.dumps(
    [
        {
            "cik": "320193",
            "companyName": "Apple Inc.",
            "formType": "8-K",
            "dateFiled": "20261207",
            "fileName": "edgar/data/320193/sample.txt",
            "url": "https://www.sec.gov/Archives/edgar/data/320193/sample-index.htm",
        },
        {
            "cik": "1163165",
            "companyName": "ConocoPhillips",
            "formType": "4",
            "dateFiled": "20261204",
            "fileName": "edgar/data/1163165/sample.txt",
            "url": "https://www.sec.gov/Archives/edgar/data/1163165/sample-index.htm",
        },
    ]
).encode("utf-8")

SAMPLE_SEC_TICKERS_JSON = json.dumps(
    {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [
            [320193, "Apple Inc.", "AAPL", "Nasdaq"],
            [101778, "MARATHON OIL CORP", "MRO", "NYSE"],
            [1163165, "CONOCOPHILLIPS", "COP", "NYSE"],
        ],
    }
).encode("utf-8")

SAMPLE_FINRA_CNMS = (
    b"Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n"
    b"20241101|AAPL|1000000|1000|5000000|Q\n"
    b"20241101|MRO|500000|500|6165758|N\n"
    b"2\n"
)

SAMPLE_CTA_EODSUM = (
    b"msgType,partiId,symbol,openPrice,closePrice,totalVolume\n"
    b"ParticipantEODSummary,NYSE,MRO,27.800000,27.950000,12345678\n"
    b"ParticipantEODSummary,NYSE,COP,109.500000,110.100000,9876543\n"
)


def _make_happy_transport(
    request_log: list[httpx.Request],
    *,
    cta_last_modified: str = "Fri, 01 Nov 2024 23:05:00 GMT",
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        request_log.append(request)
        url = str(request.url)
        if url.endswith("nasdaqlisted.txt"):
            return httpx.Response(
                200,
                content=SAMPLE_NASDAQ_LISTED,
                headers={"Last-Modified": "Fri, 01 Nov 2024 22:05:00 GMT"},
            )
        if url.endswith("otherlisted.txt"):
            return httpx.Response(
                200,
                content=SAMPLE_OTHER_LISTED,
                headers={"Last-Modified": "Fri, 01 Nov 2024 22:05:00 GMT"},
            )
        if "master.20241101.idx" in url:
            assert request.headers["User-Agent"] == "QISResearch test@qis.local"
            return httpx.Response(
                200,
                content=SAMPLE_SEC_MASTER_IDX,
                headers={"Last-Modified": "Fri, 01 Nov 2024 22:30:00 GMT"},
            )
        if url.endswith("company_tickers_exchange.json"):
            assert request.headers["User-Agent"] == "QISResearch test@qis.local"
            return httpx.Response(
                200,
                content=SAMPLE_SEC_TICKERS_JSON,
                headers={"Last-Modified": "Fri, 01 Nov 2024 22:15:00 GMT"},
            )
        if "CNMSshvol20241101.txt" in url:
            return httpx.Response(
                200,
                content=SAMPLE_FINRA_CNMS,
                headers={"Last-Modified": "Fri, 01 Nov 2024 22:00:00 GMT"},
            )
        if "CTA.Summary.EODSUM.20241101.csv" in url or "CTA.Summary.EODSUM.20241129.csv" in url:
            return httpx.Response(
                200,
                content=SAMPLE_CTA_EODSUM,
                headers={"Last-Modified": cta_last_modified},
            )
        return httpx.Response(404, content=b"Not Found")

    return httpx.MockTransport(handler)


def test_config_loads_and_renders_urls() -> None:
    config = load_collector_config(CONFIG_PATH)
    assert config.config_version == "collector_us_free_v0.4"
    assert config.collector.timezone == "America/New_York"
    enabled = config.enabled_sources()
    assert len(enabled) == 6

    trade_date = date(2024, 11, 1)
    rendered = {src.source_id: src.render_url(trade_date) for src in enabled}
    assert rendered["sec_edgar_daily_index"].endswith("/2024/QTR4/master.20241101.idx")
    assert rendered["finra_cnms_shvol"].endswith("/CNMSshvol20241101.txt")
    assert rendered["cta_eodsum"].endswith("/CTA.Summary.EODSUM.20241101.csv")


@pytest.mark.parametrize(
    ("trade_date", "filename", "payload"),
    [
        (date(2026, 12, 4), "master.20261204.idx", SAMPLE_SEC_MASTER_IDX),
        (date(2026, 12, 7), "index.20261207.json", SAMPLE_SEC_DAILY_INDEX_JSON),
    ],
)
def test_sec_daily_index_cutover_preserves_original_format_and_evidence(
    tmp_path: Path, trade_date: date, filename: str, payload: bytes
) -> None:
    config = load_collector_config(CONFIG_PATH)
    received_at = datetime.combine(trade_date + timedelta(days=1), time(3, 20), UTC)
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(200, content=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        collector = DailyCollector(
            config=config,
            base_dir=tmp_path,
            http_client=client,
            env={"SEC_USER_AGENT": "QISResearch test@qis.local"},
            clock=lambda: received_at,
        )
        selected = {"sec_edgar_daily_index"}
        (record,) = collector.run(trade_date=trade_date, selected_sources=selected).records
        (cached,) = collector.run(trade_date=trade_date, selected_sources=selected).records

    assert requests == [f"/Archives/edgar/daily-index/2026/QTR4/{filename}"]
    assert record.row_count == cached.row_count == 2
    assert record.validation_status == ValidationStatus.NEEDS_NEXT_DAY_REVIEW
    assert cached.validation_status == ValidationStatus.SKIPPED_EXISTING
    assert record.ingested_at_utc == received_at
    assert record.sha256 == hashlib.sha256(payload).hexdigest()
    assert record.raw_path is not None
    raw = tmp_path / record.raw_path
    assert raw.name == filename
    assert raw.read_bytes() == payload


@pytest.mark.parametrize("payload", [b"<html>Denied</html>", b'{"data": []}', b"[{}]"])
def test_sec_daily_index_json_rejects_invalid_payloads(payload: bytes) -> None:
    result = validate_and_count_rows("sec_daily_index_json", payload)
    assert not result.ok
    assert result.row_count is None


def test_end_to_end_happy_path_and_duckdb_manifest(tmp_path: Path) -> None:
    config = load_collector_config(CONFIG_PATH)
    requests_seen: list[httpx.Request] = []
    transport = _make_happy_transport(requests_seen)
    # 2024-11-01 23:15:00 UTC == 19:15:00 EDT (before 20:00 ET cutoff)
    fixed_clock = lambda: datetime(2024, 11, 1, 23, 15, 0, tzinfo=UTC)  # noqa: E731

    with httpx.Client(transport=transport) as client:
        collector = DailyCollector(
            config=config,
            base_dir=tmp_path,
            http_client=client,
            env={"SEC_USER_AGENT": "QISResearch test@qis.local"},
            clock=fixed_clock,
            sleep_fn=lambda _: None,
        )
        summary = collector.run(trade_date=date(2024, 11, 1), run_id="test_run_001")

    assert not summary.has_hard_errors
    assert len(summary.records) == 6
    assert len(requests_seen) == 6

    by_source = {rec.source_id: rec for rec in summary.records}
    assert by_source["nasdaq_listed"].row_count == 2
    assert by_source["nasdaq_otherlisted"].row_count == 2
    assert by_source["sec_edgar_daily_index"].row_count == 2
    assert by_source["sec_company_tickers_exchange"].row_count == 3
    assert by_source["finra_cnms_shvol"].row_count == 2
    assert by_source["cta_eodsum"].row_count == 2
    assert all(rec.validation_status == ValidationStatus.OK for rec in summary.records)

    # Verify raw file layout and verbatim SHA-256
    cta_raw = (
        tmp_path
        / "data"
        / "raw"
        / "source=cta_eodsum"
        / "date=2024-11-01"
        / "CTA.Summary.EODSUM.20241101.csv"
    )
    assert cta_raw.exists()
    assert cta_raw.read_bytes() == SAMPLE_CTA_EODSUM
    assert by_source["cta_eodsum"].sha256 == hashlib.sha256(SAMPLE_CTA_EODSUM).hexdigest()

    # Verify Parquet schema and DuckDB readability
    manifest_path = tmp_path / "data" / "curated" / "ingest_manifest.parquet"
    assert manifest_path.exists()
    table = read_manifest(manifest_path)
    for col in REQUIRED_MANIFEST_COLUMNS:
        assert col in table.column_names
    assert table.num_rows == 6

    con = duckdb.connect()
    row_count = con.execute(
        "SELECT COUNT(*) FROM read_parquet(?)", [str(manifest_path)]
    ).fetchone()
    assert row_count == (6,)


def test_cta_after_2000_et_cutoff_flagged_for_next_day_review(tmp_path: Path) -> None:
    """Matches §6.12 real case: 2024-11-29 CTA Last-Modified 2024-11-30 02:06:35 GMT (21:06 EST)."""
    config = load_collector_config(CONFIG_PATH)
    requests_seen: list[httpx.Request] = []
    transport = _make_happy_transport(
        requests_seen,
        cta_last_modified="Sat, 30 Nov 2024 02:06:35 GMT",
    )
    # 2024-11-30 02:10:00 UTC == 2024-11-29 21:10:00 EST (> 20:00 EST)
    fixed_clock = lambda: datetime(2024, 11, 30, 2, 10, 0, tzinfo=UTC)  # noqa: E731

    with httpx.Client(transport=transport) as client:
        collector = DailyCollector(
            config=config,
            base_dir=tmp_path,
            http_client=client,
            env={"SEC_USER_AGENT": "QISResearch test@qis.local"},
            clock=fixed_clock,
            sleep_fn=lambda _: None,
        )
        summary = collector.run(
            trade_date=date(2024, 11, 29),
            selected_sources={"cta_eodsum"},
            run_id="cutoff_test",
        )

    assert not summary.has_hard_errors
    assert len(summary.records) == 1
    rec = summary.records[0]
    assert rec.validation_status == ValidationStatus.NEEDS_NEXT_DAY_REVIEW
    assert rec.row_count == 2
    assert rec.notes is not None
    assert "20:00 ET" in rec.notes


def test_idempotent_rerun_and_append_only_manifest(tmp_path: Path) -> None:
    config = load_collector_config(CONFIG_PATH)
    requests_seen: list[httpx.Request] = []
    transport = _make_happy_transport(requests_seen)
    fixed_clock = lambda: datetime(2024, 11, 1, 23, 15, 0, tzinfo=UTC)  # noqa: E731

    with httpx.Client(transport=transport) as client:
        collector = DailyCollector(
            config=config,
            base_dir=tmp_path,
            http_client=client,
            env={"SEC_USER_AGENT": "QISResearch test@qis.local"},
            clock=fixed_clock,
            sleep_fn=lambda _: None,
        )
        first = collector.run(
            trade_date=date(2024, 11, 1),
            selected_sources={"nasdaq_listed", "finra_cnms_shvol"},
            run_id="run_1",
        )
        second = collector.run(
            trade_date=date(2024, 11, 1),
            selected_sources={"nasdaq_listed", "finra_cnms_shvol"},
            run_id="run_2",
        )
        third = collector.run(
            trade_date=date(2024, 11, 1),
            selected_sources={"nasdaq_listed", "finra_cnms_shvol"},
            force=True,
            run_id="run_3",
        )

    assert len(first.records) == 2
    assert all(r.validation_status == ValidationStatus.OK for r in first.records)
    assert all(r.validation_status == ValidationStatus.SKIPPED_EXISTING for r in second.records)
    assert all(r.validation_status == ValidationStatus.OK for r in third.records)
    # 2 HTTP calls in run_1, 0 in run_2, 2 in run_3
    assert len(requests_seen) == 4

    manifest_table = read_manifest(first.manifest_path)
    assert manifest_table.num_rows == 6
    assert manifest_table.column("run_id").to_pylist() == [
        "run_1",
        "run_1",
        "run_2",
        "run_2",
        "run_3",
        "run_3",
    ]


@pytest.mark.parametrize("sec_ua", ["", "QISResearch your_email@example.com"])
def test_missing_or_placeholder_sec_user_agent_is_honest(
    tmp_path: Path, sec_ua: str
) -> None:
    config = load_collector_config(CONFIG_PATH)
    requests_seen: list[httpx.Request] = []
    transport = _make_happy_transport(requests_seen)
    fixed_clock = lambda: datetime(2024, 11, 1, 23, 15, 0, tzinfo=UTC)  # noqa: E731

    with httpx.Client(transport=transport) as client:
        collector = DailyCollector(
            config=config,
            base_dir=tmp_path,
            http_client=client,
            env={"SEC_USER_AGENT": sec_ua} if sec_ua else {},
            clock=fixed_clock,
            sleep_fn=lambda _: None,
        )
        summary = collector.run(
            trade_date=date(2024, 11, 1),
            selected_sources={"sec_edgar_daily_index"},
            run_id="cred_test",
        )

    assert summary.has_hard_errors
    assert len(requests_seen) == 0
    rec = summary.records[0]
    assert rec.validation_status == ValidationStatus.MISSING_CREDENTIALS
    assert rec.http_status is None
    assert rec.row_count is None


def test_http_error_empty_payload_parse_error_and_retry(tmp_path: Path) -> None:
    config = load_collector_config(CONFIG_PATH)
    attempts_finra = 0
    sleep_calls: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts_finra
        url = str(request.url)
        if url.endswith("nasdaqlisted.txt"):
            return httpx.Response(404, content=b"not found")
        if url.endswith("otherlisted.txt"):
            return httpx.Response(200, content=b"   ")
        if url.endswith("company_tickers_exchange.json"):
            return httpx.Response(200, content=b"{not-valid-json")
        if "CNMSshvol20241101.txt" in url:
            attempts_finra += 1
            if attempts_finra == 1:
                return httpx.Response(503, content=b"temporarily unavailable")
            return httpx.Response(200, content=SAMPLE_FINRA_CNMS)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    fixed_clock = lambda: datetime(2024, 11, 1, 23, 15, 0, tzinfo=UTC)  # noqa: E731

    with httpx.Client(transport=transport) as client:
        collector = DailyCollector(
            config=config,
            base_dir=tmp_path,
            http_client=client,
            env={"SEC_USER_AGENT": "QISResearch test@qis.local"},
            clock=fixed_clock,
            sleep_fn=sleep_calls.append,
        )
        summary = collector.run(
            trade_date=date(2024, 11, 1),
            selected_sources={
                "nasdaq_listed",
                "nasdaq_otherlisted",
                "sec_company_tickers_exchange",
                "finra_cnms_shvol",
            },
            run_id="error_test",
        )

    assert summary.has_hard_errors
    by_source = {rec.source_id: rec for rec in summary.records}

    assert by_source["nasdaq_listed"].validation_status == ValidationStatus.HTTP_ERROR
    assert by_source["nasdaq_listed"].http_status == 404
    assert by_source["nasdaq_listed"].row_count is None
    assert by_source["nasdaq_listed"].raw_path is None

    assert by_source["nasdaq_otherlisted"].validation_status == ValidationStatus.EMPTY_PAYLOAD
    assert by_source["nasdaq_otherlisted"].row_count is None

    assert (
        by_source["sec_company_tickers_exchange"].validation_status
        == ValidationStatus.PARSE_ERROR
    )
    assert by_source["sec_company_tickers_exchange"].row_count is None

    assert by_source["finra_cnms_shvol"].validation_status == ValidationStatus.OK
    assert by_source["finra_cnms_shvol"].row_count == 2
    assert attempts_finra == 2
    assert any(delay > 0 for delay in sleep_calls)


def test_rerun_refetches_an_invalid_cached_payload(tmp_path: Path) -> None:
    config = load_collector_config(CONFIG_PATH)
    payloads = iter([b"<html>temporary error</html>", SAMPLE_CTA_EODSUM])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=next(payloads), request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        collector = DailyCollector(
            config=config,
            base_dir=tmp_path,
            http_client=client,
            clock=lambda: datetime(2024, 11, 1, 23, 15, tzinfo=UTC),
            sleep_fn=lambda _: None,
        )
        trade_date = date(2024, 11, 1)
        failed = collector.run(trade_date, selected_sources={"cta_eodsum"}, run_id="first")
        recovered = collector.run(trade_date, selected_sources={"cta_eodsum"}, run_id="retry")

    assert failed.records[0].validation_status is ValidationStatus.PARSE_ERROR
    assert recovered.records[0].validation_status is ValidationStatus.OK
    assert recovered.records[0].row_count == 2
    assert read_manifest(recovered.manifest_path).num_rows == 2


def test_load_dotenv_file_and_cli_dry_run(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nSEC_USER_AGENT="QISResearch cli@qis.local"\nEMPTY_KEY=\n',
        encoding="utf-8",
    )
    parsed = load_dotenv_file(env_file)
    assert parsed["SEC_USER_AGENT"] == "QISResearch cli@qis.local"
    assert parsed["EMPTY_KEY"] == ""

    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "collect_daily.py"),
            "--config",
            str(CONFIG_PATH),
            "--base-dir",
            str(tmp_path),
            "--trade-date",
            "2024-11-01",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0
    assert "dry-run" in proc.stdout
    assert "CTA.Summary.EODSUM.20241101.csv" in proc.stdout


def test_cta_csv_parser_handles_nyse_timestamp_preamble() -> None:
    payload = (
        b"Tue Dec 01 21:26:29 EDT 2026 prod\n"
        b"Msg Cat/Type,TransTime,SeqNum,Symbol,instrumentType,partiId,lastClosePrice\n"
        b"FractionalConsolidatedEODSummary,_16:15:00.,_1,A,Equity,NYSE,179.810000\n"
        b"FractionalParticipantEODSummary,_16:15:00.,_2,A,Equity,FINRA,179.887500\n"
    )
    res = validate_and_count_rows("cta_csv", payload)
    assert res.ok is True
    assert res.row_count == 2
    assert res.note == "Tue Dec 01 21:26:29 EDT 2026 prod"

    bad = validate_and_count_rows("cta_csv", b"Tue Dec 01 21:26:29 EDT 2026 prod\n")
    assert bad.ok is False
    assert bad.row_count is None
