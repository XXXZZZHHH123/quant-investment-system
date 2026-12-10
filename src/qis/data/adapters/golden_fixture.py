"""Loader adapter for the §6.12 golden regression fixture (`tests/fixtures/golden_2024_10_11`)."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from qis.calendar import NY_TZ, USMarketCalendar
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    FundamentalPitRecord,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)
from qis.data.store import DuckDBPitStore

SOURCE_ID = "golden_fixture"
GOLDEN_INPUT_FILES = (
    "entities.json",
    "daily_bars_raw.json",
    "fundamentals_pit.json",
    "corporate_actions.json",
)


def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        data: dict[str, Any] = json.load(f)
    return data


def _build_listing_records(item: dict[str, Any], default_avail: datetime) -> list[ListingRecord]:
    """Map an entity fixture listing entry into PIT/SCD2 `ListingRecord` rows."""
    effective_from = date.fromisoformat(item["effective_from"])
    effective_to = date.fromisoformat(item["effective_to"]) if item["effective_to"] else None
    halt_raw = item.get("halt_before_open_date")

    if item["status"] == "halted_then_delisted" and halt_raw is not None:
        halt_date = date.fromisoformat(halt_raw)
        pre_halt_end = halt_date - timedelta(days=1)
        halt_avail = datetime.combine(pre_halt_end, time(16, 0), tzinfo=NY_TZ)
        return [
            ListingRecord(
                listing_id=item["listing_id"],
                security_id=item["security_id"],
                exchange_mic=item["exchange"],
                symbol=item["ticker"],
                is_primary_listing=bool(item["is_primary_listing"]),
                trading_status="active",
                effective_from=effective_from,
                effective_to=pre_halt_end,
                available_at=default_avail,
                source_id=SOURCE_ID,
            ),
            ListingRecord(
                listing_id=item["listing_id"],
                security_id=item["security_id"],
                exchange_mic=item["exchange"],
                symbol=item["ticker"],
                is_primary_listing=bool(item["is_primary_listing"]),
                trading_status=item["status"],
                effective_from=halt_date,
                effective_to=effective_to,
                available_at=halt_avail,
                source_id=SOURCE_ID,
            ),
        ]

    return [
        ListingRecord(
            listing_id=item["listing_id"],
            security_id=item["security_id"],
            exchange_mic=item["exchange"],
            symbol=item["ticker"],
            is_primary_listing=bool(item["is_primary_listing"]),
            trading_status=item["status"],
            effective_from=effective_from,
            effective_to=effective_to,
            available_at=default_avail,
            source_id=SOURCE_ID,
        )
    ]


def load_golden_fixture_into_store(
    store: DuckDBPitStore,
    fixture_dir: Path,
    calendar: USMarketCalendar | None = None,
) -> None:
    """Load all §6.12 golden fixture files and calendar rows into `store`."""
    default_avail = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)
    ingested_at = datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ)

    entities, bars_data, pit_data, ca_data = (
        _read_json(fixture_dir / name) for name in GOLDEN_INPUT_FILES
    )
    issuers = [
        IssuerRecord(
            issuer_id=item["issuer_id"],
            cik=item["cik"],
            legal_name=item["legal_name"],
            country_inc=item["country"],
            effective_from=date(1980, 1, 1),
            available_at=default_avail,
            source_id=SOURCE_ID,
        )
        for item in entities["dim_issuer"]
    ]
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
            source_id=SOURCE_ID,
        )
        for item in entities["dim_security"]
    ]
    listings: list[ListingRecord] = []
    for item in entities["dim_listing"]:
        listings.extend(_build_listing_records(item, default_avail))

    bars = [
        DailyBarRaw(
            security_id=bar["security_id"],
            trade_date=date.fromisoformat(bar["trade_date"]),
            source_id=SOURCE_ID,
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

    fundamentals = [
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
            available_at=datetime.fromisoformat(rec["available_at"]).astimezone(NY_TZ),
            ingested_at=ingested_at,
        )
        for rec in pit_data["records"]
    ]

    dividends: list[CorporateActionRecord] = []
    for div in ca_data["cash_dividends"]:
        declared_raw = div["declared_at"]
        declared_dt = (
            datetime.fromisoformat(declared_raw).astimezone(NY_TZ)
            if declared_raw is not None
            else None
        )
        dividends.append(
            CorporateActionRecord(
                action_id=div["action_id"],
                security_id=div["security_id"],
                action_type="cash_dividend",
                declared_at=declared_dt,
                ex_date=date.fromisoformat(div["ex_date"]),
                record_date=date.fromisoformat(div["record_date"]),
                pay_date=date.fromisoformat(div["pay_date"]),
                cash_amount=Decimal(div["amount_per_share"]),
                zero_commission=False,
                available_at=declared_dt or default_avail,
                source_id=SOURCE_ID,
            )
        )

    mergers = [
        CorporateActionRecord(
            action_id=m["action_id"],
            security_id=m["target_security_id"],
            action_type=m["action_type"],
            effective_date=date.fromisoformat(m["effective_before_open_date"]),
            cash_amount=Decimal(m["cash_consideration_per_share"]),
            ratio=Decimal(m["exchange_ratio"]),
            successor_security_id=m["acquirer_security_id"],
            zero_commission=bool(m["zero_commission"]),
            available_at=datetime(2024, 11, 21, 16, 0, 0, tzinfo=NY_TZ),
            source_id=SOURCE_ID,
        )
        for m in ca_data["mergers"]
    ]

    store.upsert_issuers(issuers)
    store.upsert_securities(securities)
    store.upsert_listings(listings)
    store.upsert_daily_bars(bars)
    store.upsert_fundamentals_pit(fundamentals)
    store.upsert_corporate_actions([*dividends, *mergers])
    store.populate_calendar(
        calendar or USMarketCalendar(),
        date(2024, 10, 1),
        date(2024, 12, 31),
    )
