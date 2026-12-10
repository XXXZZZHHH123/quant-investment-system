"""Import dated SEC cover-page share counts from a verified XBRL instance."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import yaml
from pydantic import AwareDatetime, BaseModel, Field

from qis.calendar import USMarketCalendar
from qis.data.adapters.sec_research import extract_sec_cover_class_shares
from qis.data.contracts import FundamentalPitRecord, IssuerRecord, ListingRecord, SecurityRecord
from qis.data.store import DuckDBPitStore
from qis.factors.s01_ep import METRIC_SHARES_OUTSTANDING


class ShareClass(BaseModel):
    member: str
    share_class: str
    symbol: str


class FilingSample(BaseModel):
    config_version: str
    cik: str = Field(pattern=r"^\d{10}$")
    legal_name: str
    source_url: str
    accession_no: str
    form: str
    filing_date: date
    accepted_at: AwareDatetime
    observed_on: date
    exchange_mic: str
    classes: tuple[ShareClass, ...] = Field(min_length=1)


class RawReceipt(BaseModel):
    url: str
    http_status: int
    sha256: str
    ingested_at_utc: AwareDatetime


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--instance", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--db-path", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        config = FilingSample.model_validate(
            yaml.safe_load(args.config.read_text(encoding="utf-8"))
        )
        receipt = RawReceipt.model_validate_json(args.receipt.read_bytes())
        payload = args.instance.read_bytes()
        if (
            receipt.url != config.source_url
            or receipt.http_status != 200
            or sha256(payload).hexdigest() != receipt.sha256
        ):
            raise ValueError("The instance and the successful SEC receipt must match the config.")
        members = [item.member for item in config.classes]
        symbols = [item.symbol for item in config.classes]
        if len(set(members)) != len(members) or len(set(symbols)) != len(symbols):
            raise ValueError("Class members and symbols must be unique within the filing.")
        share_counts = extract_sec_cover_class_shares(
            payload, cik=config.cik, observed_on=config.observed_on, class_members=members
        )
        calendar = USMarketCalendar()
        next_open = calendar.market_open_et(calendar.next_trading_day(config.filing_date))
        available_at = max(config.accepted_at, next_open)
        issuer_id = f"CIK_{config.cik}"
        identity = {
            "effective_from": config.filing_date,
            "available_at": available_at,
            "source_id": config.config_version,
        }
        securities = []
        listings = []
        facts = []
        for item in config.classes:
            security_id = f"SEC_{issuer_id}_{item.symbol}"
            securities.append(
                SecurityRecord.model_validate(
                    identity
                    | {
                        "security_id": security_id,
                        "issuer_id": issuer_id,
                        "share_class": item.share_class,
                        "security_type": "common_stock",
                        "is_common_stock": True,
                    }
                )
            )
            listings.append(
                ListingRecord.model_validate(
                    identity
                    | {
                        "listing_id": f"LIST_{config.exchange_mic}_{item.symbol}",
                        "security_id": security_id,
                        "exchange_mic": config.exchange_mic,
                        "symbol": item.symbol,
                        "is_primary_listing": True,
                        "trading_status": "active",
                    }
                )
            )
            facts.append(
                FundamentalPitRecord(
                    issuer_id=issuer_id,
                    security_id=security_id,
                    metric_name=METRIC_SHARES_OUTSTANDING,
                    period_start=config.observed_on,
                    period_end=config.observed_on,
                    accession_no=config.accession_no,
                    value_numeric=Decimal(share_counts[item.member]),
                    unit="shares",
                    filing_type=config.form,
                    filing_date=config.filing_date,
                    accepted_at=config.accepted_at,
                    available_at=available_at,
                    ingested_at=receipt.ingested_at_utc,
                )
            )
        issuer = IssuerRecord.model_validate(
            identity
            | {
                "issuer_id": issuer_id,
                "cik": config.cik,
                "legal_name": config.legal_name,
            }
        )
        with DuckDBPitStore(args.db_path) as store, store.write_transaction():
            store.upsert_issuers([issuer])
            store.upsert_securities(securities)
            store.upsert_listings(listings)
            store.upsert_fundamentals_pit(facts)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(
        json.dumps(
            {
                "accession_no": config.accession_no,
                "observed_on": config.observed_on.isoformat(),
                "accepted_at": config.accepted_at.isoformat(),
                "available_at": available_at.isoformat(),
                "ingested_at": receipt.ingested_at_utc.isoformat(),
                "sha256": receipt.sha256,
                "shares": {item.symbol: share_counts[item.member] for item in config.classes},
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
