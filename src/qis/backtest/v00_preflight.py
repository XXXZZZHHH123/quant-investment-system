"""Read-only coverage diagnostics for the inputs to S01's formal V00 benchmark."""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from qis.backtest.contracts import BacktestConfig
from qis.calendar import USMarketCalendar
from qis.data.contracts import DailyBarRaw, ListingRecord
from qis.data.store import DuckDBPitStore
from qis.factors.s01_ep import METRIC_SHARES_OUTSTANDING

_PRIMARY_EXCHANGES = frozenset({"XNYS", "XASE", "XNAS"})


def check_v00_inputs(
    store: DuckDBPitStore, trade_date: date, config: BacktestConfig
) -> dict[str, object]:
    """Check class-level price and share-count coverage, without certifying the mother universe."""
    calendar = USMarketCalendar()
    if trade_date != calendar.month_end_trading_day(trade_date.year, trade_date.month):
        raise ValueError("--trade-date must be the last US trading session of its month.")

    signal_cutoff = calendar.market_close_et(trade_date)
    price_cutoff = config.market.price_cutoff(signal_cutoff)
    snapshot = store.snapshot(as_of_et=price_cutoff)
    listings: dict[str, list[ListingRecord]] = defaultdict(list)
    for listing in snapshot.get_active_listings(signal_cutoff):
        if listing.is_primary_listing and listing.exchange_mic in _PRIMARY_EXCHANGES:
            listings[listing.security_id].append(listing)

    # Expand the visible issuers before computing any coverage counts. An additional
    # share class may exist in L02 even when its listing is missing from the snapshot.
    listed_securities = snapshot.get_securities(list(listings), signal_cutoff)
    issuer_ids = sorted(
        {
            security.issuer_id
            for security in listed_securities
            if security.is_common_stock and security.currency == "USD"
        }
    )
    listed_security_ids = {security.security_id for security in listed_securities}
    classes = store.conn.execute(
        """
        WITH current_securities AS (
            SELECT issuer_id, security_id, share_class, currency, is_common_stock, effective_to
            FROM dim_security
            WHERE available_at <= ? AND effective_from <= ?
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY security_id
                ORDER BY effective_from DESC, revision_id DESC, available_at DESC
            ) = 1
        )
        SELECT issuer_id, security_id, share_class
        FROM current_securities
        WHERE issuer_id IN (SELECT unnest(?::VARCHAR[]))
          AND is_common_stock AND currency = 'USD'
          AND (effective_to IS NULL OR effective_to >= ?)
        ORDER BY issuer_id, security_id
        """,
        [signal_cutoff, trade_date, issuer_ids, trade_date],
    ).fetchall()
    security_ids = [security_id for _, security_id, _ in classes]

    known_bars: dict[str, DailyBarRaw] = {}
    for candidate_bar in snapshot.get_daily_bars(
        security_ids, trade_date, trade_date, price_cutoff
    ):
        previous = known_bars.get(candidate_bar.security_id)
        if previous is None or (candidate_bar.available_at, candidate_bar.source_id) > (
            previous.available_at,
            previous.source_id,
        ):
            known_bars[candidate_bar.security_id] = candidate_bar

    rows = store.conn.execute(
        """
        SELECT issuer_id, security_id, period_end, value_numeric, unit, available_at, accession_no
        FROM fact_fundamental_pit
        WHERE metric_name = ? AND period_end <= ? AND available_at <= ?
          AND security_id IN (SELECT unnest(?::VARCHAR[]))
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY issuer_id, security_id
            ORDER BY period_end DESC, available_at DESC, revision_id DESC, accession_no DESC,
                     period_start DESC
        ) = 1
        """,
        [METRIC_SHARES_OUTSTANDING, trade_date, signal_cutoff, security_ids],
    ).fetchall()
    known_shares = {(row[0], row[1]): row[2:] for row in rows}

    max_age = config.factors.max_report_staleness_days
    results: list[dict[str, object]] = []
    complete = 0
    for issuer_id, security_id, share_class in classes:
        bar = known_bars.get(security_id)
        reasons: list[str] = []
        if not listings.get(security_id):
            reasons.append("no_visible_primary_listing")
        if bar is None:
            reasons.append("missing_close_at_cutoff")
        elif bar.close_raw is None:
            reasons.append("empty_close")
        elif bar.close_raw <= 0:
            reasons.append("nonpositive_close")

        key = (issuer_id, security_id)
        shares = known_shares.get(key)
        if shares is None:
            reasons.append("missing_class_share_count_at_cutoff")
        else:
            period_end, value, unit, _, _ = shares
            if (trade_date - period_end).days > max_age:
                reasons.append("stale_class_share_count")
            if unit != "shares":
                reasons.append("invalid_class_share_count_unit")
            if value is None:
                reasons.append("empty_class_share_count")
            elif value <= 0:
                reasons.append("nonpositive_class_share_count")

        if not reasons:
            complete += 1
        results.append(
            {
                "issuer_id": issuer_id,
                "security_id": security_id,
                "share_class": share_class,
                "primary_listings": [
                    {
                        "listing_id": listing.listing_id,
                        "exchange_mic": listing.exchange_mic,
                        "symbol": listing.symbol,
                    }
                    for listing in listings.get(security_id, [])
                ],
                "close_raw": bar.close_raw if bar is not None else None,
                "close_source_id": bar.source_id if bar is not None else None,
                "close_available_at": bar.available_at if bar is not None else None,
                "class_share_count": shares[1] if shares is not None else None,
                "share_observed_on": shares[0] if shares is not None else None,
                "share_available_at": (
                    shares[3].astimezone(signal_cutoff.tzinfo) if shares is not None else None
                ),
                "share_accession_no": shares[4] if shares is not None else None,
                "gaps": reasons,
            }
        )

    return {
        "trade_date": trade_date,
        "signal_cutoff_et": signal_cutoff,
        "price_cutoff_et": price_cutoff,
        "config_version": config.config_version,
        "max_share_staleness_days": max_age,
        "coverage_scope": (
            "visible_usd_common_classes_for_issuers_with_a_visible_primary_us_listing"
        ),
        "visible_issuer_count": len(issuer_ids),
        "visible_class_count": len(results),
        "visible_classes_with_checked_inputs": complete,
        "visible_primary_listings_without_security_count": sum(
            len(records)
            for security_id, records in listings.items()
            if security_id not in listed_security_ids
        ),
        "formal_v00": {
            "status": "blocked",
            "reasons": [
                "point_in_time_eligible_mother_universe_unverified",
                "complete_issuer_share_classes_unverified",
                "split_adjustments_and_representative_class_unverified",
                "execution_and_total_return_inputs_unverified",
            ],
        },
        "classes": results,
    }
