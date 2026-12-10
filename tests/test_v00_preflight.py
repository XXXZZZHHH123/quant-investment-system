"""The V00 preflight keeps share classes, applies both clocks, and reports scope."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from qis.backtest.contracts import BacktestConfig
from qis.backtest.v00_preflight import check_v00_inputs
from qis.calendar import NY_TZ
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    FundamentalPitRecord,
    ListingRecord,
    SecurityRecord,
)
from qis.data.store import DuckDBPitStore
from qis.factors.s01_ep import METRIC_SHARES_OUTSTANDING

_REPO = Path(__file__).resolve().parents[1]
_TRADE_DATE = date(2024, 10, 31)
_VISIBLE_SINCE = datetime(2024, 5, 1, tzinfo=NY_TZ)


def _shares(
    security_id: str | None, observed_on: date, available_at: datetime, accession: str
) -> FundamentalPitRecord:
    return FundamentalPitRecord(
        issuer_id="ISSUER",
        security_id=security_id,
        metric_name=METRIC_SHARES_OUTSTANDING,
        period_start=observed_on,
        period_end=observed_on,
        accession_no=accession,
        value_numeric=Decimal("15"),
        unit="shares",
        filing_type="10-Q",
        available_at=available_at,
        ingested_at=available_at,
    )


def _bar(security_id: str, source: str, available_at: datetime, price: str | None) -> DailyBarRaw:
    return DailyBarRaw(
        security_id=security_id,
        trade_date=_TRADE_DATE,
        source_id=source,
        close_raw=Decimal(price) if price is not None else None,
        available_at=available_at,
        ingested_at=available_at,
    )


def test_v00_cli_checks_visible_classes_without_certifying_formal_universe(tmp_path: Path) -> None:
    db = tmp_path / "sample.duckdb"
    before_close = datetime(2024, 10, 31, 15, 0, tzinfo=NY_TZ)
    before_seal = datetime(2024, 10, 31, 19, 0, tzinfo=NY_TZ)
    after_seal = datetime(2024, 10, 31, 21, 0, tzinfo=NY_TZ)
    with DuckDBPitStore(db) as store:
        store.upsert_securities(
            [
                SecurityRecord(
                    security_id=security_id,
                    issuer_id="ISSUER",
                    share_class=security_id,
                    security_type="common_stock",
                    is_common_stock=True,
                    effective_from=_VISIBLE_SINCE.date(),
                    available_at=_VISIBLE_SINCE,
                    source_id="fixture",
                )
                for security_id in ("A", "B", "C")
            ]
        )
        store.upsert_listings(
            [
                ListingRecord(
                    listing_id=security_id,
                    security_id=security_id,
                    exchange_mic="XNAS",
                    symbol=security_id,
                    is_primary_listing=True,
                    trading_status="active",
                    effective_from=_VISIBLE_SINCE.date(),
                    available_at=_VISIBLE_SINCE,
                    source_id="fixture",
                )
                for security_id in ("A", "B")
            ]
        )
        store.upsert_daily_bars(
            [
                _bar("A", "early", before_seal, "10.50"),
                _bar("B", "early", before_seal, None),
                _bar("B", "late", after_seal, "99"),
                _bar("C", "late", after_seal, "99"),
            ]
        )
        observed_on = date(2024, 9, 30)
        store.upsert_fundamentals_pit(
            [
                _shares("A", observed_on, before_close, "class-a"),
                _shares(None, observed_on, before_close, "issuer-total"),
                _shares("B", observed_on, before_seal, "class-b-late"),
                _shares("C", date(2024, 3, 31), before_close, "class-c-stale"),
            ]
        )

    original = db.read_bytes()
    output = tmp_path / "reports" / "v00.json"
    args = [
        sys.executable,
        str(_REPO / "scripts/check_v00_inputs.py"),
        "--trade-date",
        str(_TRADE_DATE),
        "--config",
        str(_REPO / "configs/s01_v01_research_sample.yaml"),
        "--data-path",
        str(db),
        "--output-json",
    ]
    result = subprocess.run([*args, str(output)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert output.read_bytes().endswith(b"\n")
    assert b"\r\n" not in output.read_bytes()
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["visible_issuer_count"] == 1
    assert report["visible_class_count"] == 3
    assert report["visible_classes_with_checked_inputs"] == 1
    assert report["formal_v00"]["status"] == "blocked"
    classes = {row["security_id"]: row for row in report["classes"]}
    assert classes["A"]["gaps"] == []
    assert Decimal(classes["A"]["close_raw"]) == Decimal("10.50")
    assert Decimal(classes["A"]["class_share_count"]) == Decimal("15")
    assert classes["B"]["gaps"] == ["empty_close", "missing_class_share_count_at_cutoff"]
    assert classes["B"]["close_raw"] is None
    assert classes["B"]["class_share_count"] is None
    assert classes["C"]["gaps"] == [
        "no_visible_primary_listing",
        "missing_close_at_cutoff",
        "stale_class_share_count",
    ]
    assert classes["C"]["close_raw"] is None

    wal = db.with_name(db.name + ".wal")
    for protected in (db, wal):
        rejected = subprocess.run([*args, str(protected)], capture_output=True, text=True)
        assert rejected.returncode == 2
        assert "must not overwrite" in rejected.stderr
    assert db.read_bytes() == original
    assert not wal.exists()


def test_issuer_provisional_market_cap_requires_valid_evidence_for_every_visible_class() -> None:
    config = BacktestConfig.from_yaml(_REPO / "configs/s01_v01_research_sample.yaml")
    issuers_by_security = dict.fromkeys(("A", "B"), "COMPLETE") | dict.fromkeys(
        ("C", "D", "E", "F"), "INCOMPLETE"
    )
    observed_on = date(2024, 9, 30)
    effective = date(2024, 10, 15)
    known_before_split = datetime(2024, 10, 14, 15, tzinfo=NY_TZ)
    before_close = datetime(2024, 10, 31, 15, tzinfo=NY_TZ)
    before_seal = datetime(2024, 10, 31, 19, tzinfo=NY_TZ)
    after_seal = datetime(2024, 10, 31, 21, tzinfo=NY_TZ)

    def split(
        action_id: str,
        security_id: str,
        effective_date: date,
        ratio: str | None,
        available_at: datetime = known_before_split,
    ) -> CorporateActionRecord:
        return CorporateActionRecord(
            action_id=action_id,
            security_id=security_id,
            action_type="stock_split",
            effective_date=effective_date,
            ratio=Decimal(ratio) if ratio is not None else None,
            available_at=available_at,
            source_id="fixture",
        )

    with DuckDBPitStore() as store:
        store.upsert_securities(
            [
                SecurityRecord(
                    security_id=security_id,
                    issuer_id=issuer_id,
                    share_class=security_id,
                    security_type="common_stock",
                    is_common_stock=True,
                    effective_from=_VISIBLE_SINCE.date(),
                    available_at=_VISIBLE_SINCE,
                    source_id="fixture",
                )
                for security_id, issuer_id in issuers_by_security.items()
            ]
        )
        store.upsert_listings(
            [
                ListingRecord(
                    listing_id=security_id,
                    security_id=security_id,
                    exchange_mic="XNAS",
                    symbol=security_id,
                    is_primary_listing=True,
                    trading_status="active",
                    effective_from=_VISIBLE_SINCE.date(),
                    available_at=_VISIBLE_SINCE,
                    source_id="fixture",
                )
                for security_id in issuers_by_security
            ]
        )
        store.upsert_fundamentals_pit(
            [
                _shares(security_id, observed_on, before_close, "filing").model_copy(
                    update={"issuer_id": issuer_id}
                )
                for security_id, issuer_id in issuers_by_security.items()
            ]
        )
        store.upsert_daily_bars(
            [
                _bar("A", "fixture", before_seal, "10.50"),
                _bar("B", "fixture", before_seal, "20"),
                _bar("C", "fixture", before_seal, "11"),
                _bar("D", "fixture", after_seal, "12"),
                _bar("E", "fixture", before_seal, "13"),
                _bar("F", "fixture", before_seal, "14"),
            ]
        )
        store.upsert_corporate_actions(
            [
                split("applied", "A", effective, "2"),
                split("observed_on_split_date", "B", observed_on, "3"),
                split("late_notice", "B", effective, "4", before_seal),
                split("future_effective", "B", date(2024, 11, 1), "5"),
                split("unverified", "E", effective, None),
                split("duplicate_first", "F", effective, "2"),
                split("duplicate_second", "F", effective, "3"),
            ]
        )
        report = check_v00_inputs(store, _TRADE_DATE, config)

    assert report["formal_v00"]["status"] == "blocked"
    assert report["issuers_with_provisional_market_cap"] == 1
    classes = {row["security_id"]: row for row in report["classes"]}
    assert classes["A"]["class_share_count"] == Decimal("15")
    assert classes["A"]["split_adjusted_share_count"] == Decimal("30")
    assert classes["A"]["share_split_factors"] == [
        {"action_id": "applied", "effective_date": effective, "ratio": Decimal("2")}
    ]
    assert classes["A"]["class_market_cap_usd"] == Decimal("315")
    assert classes["B"]["split_adjusted_share_count"] == Decimal("15")
    assert classes["B"]["share_split_factors"] == []
    assert classes["B"]["class_market_cap_usd"] == Decimal("300")
    assert classes["C"]["class_market_cap_usd"] == Decimal("165")
    assert classes["D"]["market_cap_gaps"] == ["missing_close_at_cutoff"]
    assert "split_ratio_unverified" in classes["E"]["market_cap_gaps"]
    assert "ambiguous_same_day_splits" in classes["F"]["market_cap_gaps"]
    assert all(classes[security]["class_market_cap_usd"] is None for security in ("D", "E", "F"))

    issuers = {row["issuer_id"]: row for row in report["issuers"]}
    assert issuers["COMPLETE"] == {
        "issuer_id": "COMPLETE",
        "visible_class_count": 2,
        "valued_class_count": 2,
        "provisional_visible_market_cap_usd": Decimal("615"),
        "unresolved_class_ids": [],
    }
    assert issuers["INCOMPLETE"] == {
        "issuer_id": "INCOMPLETE",
        "visible_class_count": 4,
        "valued_class_count": 1,
        "provisional_visible_market_cap_usd": None,
        "unresolved_class_ids": ["D", "E", "F"],
    }
