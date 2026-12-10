"""Historical source normalization, ingestion and both PIT clocks end to end."""

from __future__ import annotations

import gzip
import json
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from qis.backtest.comparison import run_s01_filter_comparison
from qis.backtest.contracts import BacktestConfig
from qis.calendar import NY_TZ, USMarketCalendar
from qis.data.adapters.cta_research import parse_cta_research_bars
from qis.data.adapters.research_sample import import_research_sample
from qis.data.collector.research_sources import (
    ResearchSampleConfig,
    ResearchSecurity,
    SourceArtifact,
    artifact_paths,
)
from qis.data.store import DuckDBPitStore
from qis.strategies.s01_value.filters import S01FilterConfig

ROOT = Path(__file__).resolve().parents[1]
FILED = datetime(2026, 12, 3, tzinfo=UTC)


def _artifact(root: Path, source: str, key: str, text: str) -> None:
    path, meta = artifact_paths(root, source, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(text.encode("utf-8")))
    meta.write_text(
        SourceArtifact(
            source=source, key=key, url="https://example.com", ingested_at=FILED, status="ok"
        ).model_dump_json(),
        encoding="utf-8",
    )


def _sec_fixture(root: Path) -> None:
    def fact(accession: str, form: str, begin: str | None, end: str, number: int) -> dict[str, Any]:
        data = {"accn": accession, "form": form, "end": end, "val": number}
        return data if begin is None else data | {"start": begin}

    _artifact(
        root,
        "sec_submissions",
        "0000034088",
        json.dumps(
            {
                "cik": "0000034088",
                "filings": {
                    "recent": {
                        "accessionNumber": ["annual", "q2", "q3_late"],
                        "form": ["10-K", "10-Q", "10-Q"],
                        "reportDate": ["2023-12-31", "2024-06-30", "2024-09-30"],
                        "filingDate": ["2024-02-15", "2024-08-05", "2024-10-31"],
                        "acceptanceDateTime": [
                            "2024-02-15T20:00:00Z",
                            "2024-08-05T20:00:00Z",
                            "2024-10-31T20:30:00Z",
                        ],
                    }
                },
            }
        ),
    )

    net = [
        fact("annual", "10-K", "2023-01-01", "2023-12-31", 1100),
        fact("q2", "10-Q", "2024-01-01", "2024-06-30", 600),
        fact("q2", "10-Q", "2023-01-01", "2023-06-30", 500),
        fact("q3_late", "10-Q", "2024-01-01", "2024-09-30", -7000),
        fact("q3_late", "10-Q", "2023-01-01", "2023-09-30", 950),
    ]
    cash = [item | {"val": item["val"] * 2} for item in net]
    shares = [fact("q2", "10-Q", None, "2024-06-30", 100)]
    _artifact(
        root,
        "sec_facts",
        "0000034088",
        json.dumps(
            {
                "cik": 34088,
                "facts": {
                    "us-gaap": {
                        "NetIncomeLoss": {"units": {"USD": net}},
                        "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": cash}},
                    },
                    "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": shares}}},
                },
            }
        ),
    )


def _cta_fixture(root: Path, day: date, closing: int) -> None:
    banner = day.strftime("%a %b %d 21:25:00 EDT %Y")
    header = (
        "Msg Cat/Type,Symbol,partiId,TransTime,SeqNum,"
        "openPrice,highPrice,lowPrice,lastClosePrice,totalVolume"
    )
    text = (
        f"{banner} prod\n{header}\n"
        f"ParticipantEODSummary,XOM,NYSE,_18:40:00.550,_9,100,110,90,{closing},40\n"
        "ParticipantEODSummary,XOM,NYSE,_20:04:00.520,_10,400,500,300,450,200\n"
        "ParticipantEODSummary,XOM,ARCA,_18:40:00.551,_11,600,700,500,650,490\n"
    )
    _artifact(root, "cta", day.isoformat(), text)


def test_sample_replay_uses_early_financial_version_and_pre_seal_nyse_price(tmp_path: Path) -> None:
    _sec_fixture(tmp_path)
    for day, close in ((30, 98), (31, 100)):
        _cta_fixture(tmp_path, date(2024, 10, day), close)
    _cta_fixture(tmp_path, date(2024, 11, 1), 105)

    calendar = USMarketCalendar()
    sample = ResearchSampleConfig.from_yaml(ROOT / "configs" / "us_research_sample.yaml")
    sample = sample.model_copy(
        update={
            "start_date": date(2024, 10, 30),
            "end_date": date(2024, 11, 1),
            "securities": sample.securities[:1],
        }
    )
    config = BacktestConfig.from_yaml(ROOT / "configs" / "s01_v01_research_sample.yaml")
    filters = S01FilterConfig.from_yaml(ROOT / "configs" / "s01_filter_comparison.yaml")
    filters = filters.model_copy(update={"technical_lookback_trading_days": 2})
    with DuckDBPitStore(tmp_path / "sample.duckdb") as store:
        coverage = import_research_sample(store, calendar, sample, tmp_path)
        assert all(row.status == "ok" for row in coverage)
        assert import_research_sample(store, calendar, sample, tmp_path) == coverage
        bar_count = store.conn.execute("SELECT count(*) FROM fact_daily_bar_raw").fetchone()
        assert bar_count == (3,)

        snapshot = store.snapshot(datetime(2024, 11, 1, 23, 59, tzinfo=NY_TZ))
        report = run_s01_filter_comparison(
            snapshot, calendar, config, filters, date(2024, 11, 1), date(2024, 11, 1)
        )
        (rebalance,) = report.rebalances
        assert rebalance.signal_cutoff.hour == 16
        assert rebalance.price_cutoff.hour == 20
        (candidate,) = rebalance.candidates
        assert candidate.ep == Decimal("0.12")
        assert candidate.quality.value == 2400
        assert candidate.technical.status == "passed"
        assert report.variants["value_quality_technical"]["0"].final_nav == Decimal("1.025")


def test_historical_cta_keeps_latest_summary_without_carried_close() -> None:
    trade_date = date(2024, 10, 31)
    class_a = ResearchSecurity(
        symbol="MOG.A",
        cik="0000067887",
        legal_name="Moog Inc.",
        exchange_mic="XNYS",
        cta_participant="NYSE",
        net_income_tag="NetIncomeLoss",
    )
    class_b = class_a.model_copy(update={"symbol": "MOG.B"})
    artifact = SourceArtifact(
        source="cta",
        key=trade_date.isoformat(),
        url="https://example.com",
        ingested_at=FILED,
        status="ok",
    )
    lines = (
        "Thu Oct 31 21:37:01 EDT 2024 prod",
        "Msg Cat/Type,TransTime,SeqNum,Symbol,partiId,prevClosePriceDate,"
        "lastClosePrice,highPrice,lowPrice,openPrice,totalVolume",
        # An earlier valid close must not replace the selected summary's missing close.
        "ParticipantEODSummary,_17:05:00.433,_3736715,MOG.B,NYSE,_,195.91,195.91,195.91,195.91,1",
        "ParticipantEODSummary,_18:40:00.444,_3756036,MOG.A,NYSE,_,188.60,193.15,188.37,193.15,50400",
        "ParticipantEODSummary,_18:40:00.444,_3756046,MOG.B,NYSE,_10/25/2024,191.02,"
        "195.91,195.91,195.91,2",
        "ParticipantEODSummary,_20:04:00.434,_3771838,MOG.B,NYSE,,195.91,195.91,195.91,195.91,3",
    )

    bar_a, bar_b = parse_cta_research_bars(
        lines, (class_a, class_b), artifact, trade_date, time(20), USMarketCalendar()
    )

    assert bar_a.close_raw == Decimal("188.60")
    assert bar_b.available_at == datetime(2024, 10, 31, 18, 40, 0, 444000, tzinfo=NY_TZ)
    assert bar_b.ingested_at == FILED
    assert bar_b.close_raw is None
    assert bar_b.open_raw == Decimal("195.91")
    assert bar_b.volume_raw == 2


def test_cta_ranges_extract_bracketed_symbol_and_skip_other_symbols() -> None:
    import httpx

    from qis.data.collector.cta_ranges import extract_participants

    banner = b"Thu Oct 31 21:25:00 EDT 2024 prod\n"
    header = b"Msg Cat/Type,TransTime,SeqNum,Symbol,partiId,openPrice\n"

    def line(symbol: bytes) -> bytes:
        return b"ParticipantEODSummary,_18:40:00.550,_123," + symbol + b",NYSE,110\n"

    archive = banner + header + b"".join(line(symbol) for symbol in (b"AAA", b"XOM", b"ZZZ"))

    def respond(request: httpx.Request) -> httpx.Response:
        start, end = map(int, request.headers["Range"].removeprefix("bytes=").split("-"))
        end = min(end, len(archive) - 1)
        return httpx.Response(
            status_code=206,
            headers={
                "Content-Range": f"bytes {start}-{end}/{len(archive)}",
                "Last-Modified": "Fri, 01 Nov 2024 01:26:00 GMT",
            },
            content=archive[start : end + 1],
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        content, size, ranges, _ = extract_participants(
            client, "https://example.com", {"XOM": 0.85}, lambda: None
        )
    assert content == banner + header + line(b"XOM")
    assert size == len(archive)
    assert len(ranges) == 2


def test_sec_refresh_preserves_prior_payload_and_rejects_bad_response(tmp_path: Path) -> None:
    import httpx

    from qis.data.collector.research_sources import ResearchDownloader, read_artifact

    # A valid refresh archives its predecessor. An unrelated HTML response
    # cannot replace the last successful cache despite reporting HTTP 200.
    responses = iter(
        (
            b'{"cik":34088,"facts":{}}',
            b'{"cik":34088,"facts":{"dei":{}}}',
            b"<html>invalid</html>",
        )
    )

    def response(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=next(responses))

    with httpx.Client(transport=httpx.MockTransport(response)) as client:
        downloader = ResearchDownloader(client, tmp_path)
        url = "https://example.com/facts"
        cik = "0000034088"
        original = downloader._download("sec_facts", cik, url)
        refreshed = downloader._download("sec_facts", cik, url, refresh=True)
        failed = downloader._download("sec_facts", cik, url, refresh=True)

    history = tmp_path / "sec_facts" / "history" / cik / f"{original.sha256}.gz"
    assert gzip.decompress(history.read_bytes()) == b'{"cik":34088,"facts":{}}'
    assert refreshed.sha256 != original.sha256
    assert failed.status == "parse_error"
    assert read_artifact(tmp_path, "sec_facts", cik) == refreshed
