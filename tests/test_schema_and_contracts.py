"""Contract unit tests for L02 DuckDB DDL, Pydantic v2 models, and YAML configs."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import pytest
from pydantic import ValidationError

from qis.backtest.contracts import BacktestConfig
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    FundamentalPitRecord,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)
from qis.data.schema import apply_schema

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "golden_2024_10_11"
CONFIG_DIR = REPO_ROOT / "configs"
NY_TZ = ZoneInfo("America/New_York")

EXPECTED_TABLES: dict[str, set[str]] = {
    "dim_issuer": {
        "issuer_id",
        "cik",
        "legal_name",
        "country_inc",
        "sic_code",
        "effective_from",
        "effective_to",
        "available_at",
        "source_id",
        "revision_id",
    },
    "dim_security": {
        "security_id",
        "issuer_id",
        "share_class",
        "security_type",
        "currency",
        "is_common_stock",
        "effective_from",
        "effective_to",
        "available_at",
        "source_id",
        "revision_id",
    },
    "dim_listing": {
        "listing_id",
        "security_id",
        "exchange_mic",
        "symbol",
        "is_primary_listing",
        "trading_status",
        "effective_from",
        "effective_to",
        "available_at",
        "source_id",
        "revision_id",
    },
    "calendar_market_settlement": {
        "market",
        "trade_date",
        "is_trading_day",
        "is_early_close",
        "regular_open_et",
        "regular_close_et",
        "is_settlement_day",
        "holiday_note",
    },
    "fact_daily_bar_raw": {
        "security_id",
        "trade_date",
        "source_id",
        "price_basis",
        "open_raw",
        "high_raw",
        "low_raw",
        "close_raw",
        "volume_raw",
        "volume_scope",
        "open_condition_flag",
        "close_condition_flag",
        "available_at",
        "ingested_at",
    },
    "fact_fundamental_pit": {
        "issuer_id",
        "security_id",
        "metric_name",
        "period_start",
        "period_end",
        "accession_no",
        "value_numeric",
        "unit",
        "currency",
        "fiscal_year",
        "fiscal_period",
        "filing_type",
        "filing_date",
        "accepted_at",
        "available_at",
        "ingested_at",
        "revision_id",
        "security_scope_key",
    },
    "fact_corporate_action": {
        "action_id",
        "revision_id",
        "security_id",
        "action_type",
        "declared_at",
        "ex_date",
        "record_date",
        "effective_date",
        "pay_date",
        "cash_amount",
        "ratio",
        "successor_security_id",
        "zero_commission",
        "available_at",
        "source_id",
    },
}

EXPECTED_PKS: dict[str, list[str]] = {
    "dim_issuer": ["issuer_id", "effective_from", "revision_id"],
    "dim_security": ["security_id", "effective_from", "revision_id"],
    "dim_listing": ["listing_id", "effective_from", "revision_id"],
    "calendar_market_settlement": ["market", "trade_date"],
    "fact_daily_bar_raw": ["security_id", "trade_date", "source_id", "price_basis"],
    "fact_fundamental_pit": [
        "issuer_id",
        "metric_name",
        "period_start",
        "period_end",
        "accession_no",
        "security_scope_key",
    ],
    "fact_corporate_action": ["action_id", "revision_id"],
}


def _load_fixture(name: str) -> dict[str, Any]:
    with (FIXTURE_DIR / name).open("r", encoding="utf-8") as f:
        data: dict[str, Any] = json.load(f)
    return data


def test_apply_schema_idempotent_and_complete() -> None:
    """Running `apply_schema()` twice on DuckDB :memory: creates all 7 tables and PKs."""
    conn = duckdb.connect(":memory:")
    try:
        apply_schema(conn)
        apply_schema(conn)

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        assert tables == set(EXPECTED_TABLES.keys())

        for table_name, expected_cols in EXPECTED_TABLES.items():
            cols_info = conn.execute(f"PRAGMA table_info('{table_name}')").fetchall()
            actual_cols = {row[1] for row in cols_info}
            assert actual_cols == expected_cols, f"Column mismatch in {table_name}"

            pk_cols = [
                row[1]
                for row in sorted(cols_info, key=lambda r: int(r[5]))
                if bool(row[5])
            ]
            assert pk_cols == EXPECTED_PKS[table_name], f"PK mismatch in {table_name}"
    finally:
        conn.close()


def test_fixture_entities_instantiate_contracts() -> None:
    """Verify `entities.json` records map cleanly onto L02 entity Pydantic models."""
    entities = _load_fixture("entities.json")
    default_avail = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)

    issuers = [
        IssuerRecord(
            issuer_id=item["issuer_id"],
            cik=item["cik"],
            legal_name=item["legal_name"],
            country_inc=item["country"],
            effective_from=date(1980, 1, 1),
            available_at=default_avail,
            source_id="golden_fixture",
        )
        for item in entities["dim_issuer"]
    ]
    assert len(issuers) == 3

    securities = [
        SecurityRecord(
            security_id=item["security_id"],
            issuer_id=item["issuer_id"],
            share_class=item["share_class"],
            security_type=item["security_type"],
            currency=item["currency"],
            is_common_stock=item["security_type"] == "common_stock",
            effective_from=date(1980, 1, 1),
            available_at=default_avail,
            source_id="golden_fixture",
        )
        for item in entities["dim_security"]
    ]
    assert len(securities) == 3

    listings = [
        ListingRecord(
            listing_id=item["listing_id"],
            security_id=item["security_id"],
            exchange_mic=item["exchange"],
            symbol=item["ticker"],
            is_primary_listing=item["is_primary_listing"],
            trading_status=item["status"],
            effective_from=date.fromisoformat(item["effective_from"]),
            effective_to=(
                date.fromisoformat(item["effective_to"]) if item["effective_to"] else None
            ),
            available_at=default_avail,
            source_id="golden_fixture",
        )
        for item in entities["dim_listing"]
    ]
    assert len(listings) == 3
    assert listings[1].symbol == "MRO"


def test_fixture_daily_bars_instantiate_contracts() -> None:
    """Verify `daily_bars_raw.json` records instantiate `DailyBarRaw` cleanly."""
    bars_data = _load_fixture("daily_bars_raw.json")
    ingested_at = datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ)

    bars = [
        DailyBarRaw(
            security_id=bar["security_id"],
            trade_date=date.fromisoformat(bar["trade_date"]),
            source_id="golden_fixture",
            price_basis=bars_data["price_basis"],
            open_raw=Decimal(bar["open"]) if bar["open"] is not None else None,
            close_raw=Decimal(bar["close"]) if bar["close"] is not None else None,
            volume_raw=bar.get("volume"),
            open_condition_flag="HALT" if bar["is_halted"] else None,
            close_condition_flag="EARLY_CLOSE" if bar["is_early_close"] else None,
            available_at=datetime.fromisoformat(
                f"{bar['trade_date']}T{bar['market_close_et']}"
            ).replace(tzinfo=NY_TZ),
            ingested_at=ingested_at,
        )
        for bar in bars_data["bars"]
    ]
    assert len(bars) == len(bars_data["bars"])
    assert bars[0].close_raw == Decimal("225.91")


def test_fixture_fundamentals_instantiate_contracts() -> None:
    """Verify `fundamentals_pit.json` records instantiate `FundamentalPitRecord` cleanly."""
    pit = _load_fixture("fundamentals_pit.json")
    ingested_at = datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ)

    records = [
        FundamentalPitRecord(
            issuer_id=rec["issuer_id"],
            security_id=rec["security_id"],
            metric_name=rec["metric"],
            period_start=date.fromisoformat(rec["period_start"]),
            period_end=date.fromisoformat(rec["period_end"]),
            accession_no=rec["record_id"],
            value_numeric=Decimal(str(rec["value"])),
            unit=rec["unit"],
            currency=rec["unit"] if rec["unit"] == "USD" else None,
            filing_type=rec["form_type"],
            available_at=rec["available_at"],
            ingested_at=ingested_at,
        )
        for rec in pit["records"]
    ]
    assert len(records) == 7
    assert records[0].available_at.tzinfo is not None


def test_fixture_corporate_actions_instantiate_contracts() -> None:
    """Verify `corporate_actions.json` records instantiate `CorporateActionRecord` cleanly."""
    ca = _load_fixture("corporate_actions.json")
    fallback_avail = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)

    dividends = [
        CorporateActionRecord(
            action_id=div["action_id"],
            security_id=div["security_id"],
            action_type="cash_dividend",
            declared_at=div["declared_at"],
            ex_date=date.fromisoformat(div["ex_date"]),
            record_date=date.fromisoformat(div["record_date"]),
            pay_date=date.fromisoformat(div["pay_date"]),
            cash_amount=Decimal(div["amount_per_share"]),
            zero_commission=False,
            available_at=div["declared_at"] or fallback_avail,
            source_id="golden_fixture",
        )
        for div in ca["cash_dividends"]
    ]
    assert len(dividends) == 3

    mergers = [
        CorporateActionRecord(
            action_id=m["action_id"],
            security_id=m["target_security_id"],
            action_type=m["action_type"],
            effective_date=date.fromisoformat(m["effective_before_open_date"]),
            cash_amount=Decimal(m["cash_consideration_per_share"]),
            ratio=Decimal(m["exchange_ratio"]),
            successor_security_id=m["acquirer_security_id"],
            zero_commission=m["zero_commission"],
            available_at=datetime(2024, 11, 21, 16, 0, 0, tzinfo=NY_TZ),
            source_id="golden_fixture",
        )
        for m in ca["mergers"]
    ]
    assert len(mergers) == 1
    assert mergers[0].ratio == Decimal("0.255")
    assert mergers[0].zero_commission is True


def test_aware_datetime_rejects_naive_timestamps() -> None:
    """Verify contract models reject naive datetimes per AGENTS.md timezone iron rule."""
    with pytest.raises(ValidationError):
        IssuerRecord(
            issuer_id="ISSUER_TEST",
            legal_name="Test Corp",
            effective_from=date(2024, 1, 1),
            available_at=datetime(2024, 10, 31, 16, 0, 0),  # naive datetime must fail
            source_id="test",
        )


def test_configs_deserialize_to_backtest_config() -> None:
    """Verify frozen YAML configs deserialize cleanly into `BacktestConfig`."""
    baseline = BacktestConfig.from_yaml(CONFIG_DIR / "s01_v01_baseline.yaml")
    benchmark = BacktestConfig.from_yaml(CONFIG_DIR / "s01_v00_benchmark.yaml")

    assert baseline.config_version == "s01_v01_baseline"
    assert baseline.strategy.top_n == 30
    assert baseline.market.timezone == "America/New_York"
    assert baseline.backtest.cost_bps == Decimal("10")
    assert baseline.backtest.sensitivity_bps == (
        Decimal("0"),
        Decimal("10"),
        Decimal("25"),
        Decimal("50"),
    )
    assert baseline.backtest.unadjusted_ledger is True

    assert benchmark.config_version == "s01_v00_benchmark"
    assert benchmark.strategy.version == "v00_benchmark"
