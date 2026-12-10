"""Read-only coverage diagnostics for the inputs to S01's formal V00 benchmark."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import TypedDict

from qis.backtest.contracts import BacktestConfig
from qis.calendar import USMarketCalendar
from qis.data.contracts import CorporateActionRecord, DailyBarRaw, ListingRecord
from qis.data.store import DuckDBPitStore
from qis.factors.s01_ep import METRIC_SHARES_OUTSTANDING

_PRIMARY_EXCHANGES = frozenset({"XNYS", "XASE", "XNAS"})


class _SplitFactor(TypedDict):
    action_id: str
    effective_date: date
    ratio: Decimal


def _adjust_for_splits(
    shares: Decimal,
    observed_on: date,
    trade_date: date,
    splits: Sequence[CorporateActionRecord],
) -> tuple[Decimal | None, list[_SplitFactor], list[str]]:
    factors: list[_SplitFactor] = []
    gaps: set[str] = set()
    seen_dates: set[date] = set()
    adjusted = shares
    for split in splits:
        effective = split.effective_date
        if effective is None:
            if any(
                observed_on < day <= trade_date
                for day in (split.ex_date, split.record_date, split.pay_date)
                if day is not None
            ):
                gaps.add("split_effective_date_unverified")
            continue
        if not observed_on < effective <= trade_date:
            continue
        if effective in seen_dates:
            gaps.add("ambiguous_same_day_splits")
        seen_dates.add(effective)
        ratio = split.ratio
        if ratio is None or not ratio.is_finite() or ratio <= 0:
            gaps.add("split_ratio_unverified")
            continue
        factors.append({"action_id": split.action_id, "effective_date": effective, "ratio": ratio})
        adjusted *= ratio
    return (adjusted if not gaps else None), factors, sorted(gaps)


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

    splits_by_security: dict[str, list[CorporateActionRecord]] = defaultdict(list)
    if known_shares:
        earliest_observation = min(shares[0] for shares in known_shares.values())
        actions = snapshot.get_corporate_actions(
            security_ids, earliest_observation, trade_date, signal_cutoff
        )
        for action in actions:
            if action.action_type == "stock_split":
                splits_by_security[action.security_id].append(action)

    max_age = config.factors.max_report_staleness_days
    results: list[dict[str, object]] = []
    class_values: dict[str, list[tuple[str, Decimal | None]]] = defaultdict(list)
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
        share_gaps: list[str] = []
        split_factors: list[_SplitFactor] = []
        split_gaps: list[str] = []
        adjusted_shares = None
        if shares is None:
            share_gaps.append("missing_class_share_count_at_cutoff")
        else:
            period_end, value, unit, _, _ = shares
            if (trade_date - period_end).days > max_age:
                share_gaps.append("stale_class_share_count")
            if unit != "shares":
                share_gaps.append("invalid_class_share_count_unit")
            if value is None:
                share_gaps.append("empty_class_share_count")
            elif value <= 0:
                share_gaps.append("nonpositive_class_share_count")
            elif not share_gaps:
                adjusted_shares, split_factors, split_gaps = _adjust_for_splits(
                    value, period_end, trade_date, splits_by_security[security_id]
                )

        reasons.extend(share_gaps)
        if not reasons:
            complete += 1
        market_cap_gaps = reasons + split_gaps
        class_cap = None
        if not market_cap_gaps and adjusted_shares is not None:
            assert bar is not None and bar.close_raw is not None
            class_cap = bar.close_raw * adjusted_shares
        class_values[issuer_id].append((security_id, class_cap))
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
                "split_adjusted_share_count": adjusted_shares,
                "share_split_factors": split_factors,
                "class_market_cap_usd": class_cap,
                "market_cap_gaps": market_cap_gaps,
            }
        )

    issuers: list[dict[str, object]] = []
    issuers_with_cap = 0
    for issuer_id in issuer_ids:
        valuations = class_values[issuer_id]
        unresolved = [security_id for security_id, cap in valuations if cap is None]
        priced = [cap for _, cap in valuations if cap is not None]
        provisional_cap = sum(priced, Decimal(0)) if priced and not unresolved else None
        if provisional_cap is not None:
            issuers_with_cap += 1
        issuers.append({
            "issuer_id": issuer_id,
            "visible_class_count": len(valuations),
            "valued_class_count": len(priced),
            "provisional_visible_market_cap_usd": provisional_cap,
            "unresolved_class_ids": unresolved,
        })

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
        "issuers_with_provisional_market_cap": issuers_with_cap,
        "market_cap_scope": "visible_usd_classes_and_recorded_splits_only",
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
        "issuers": issuers,
    }
