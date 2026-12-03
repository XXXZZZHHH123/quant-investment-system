"""L03 S01 Earnings-to-Price (E/P) Point-in-Time factor engine."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from qis.data.contracts import DailyBarRaw, DataSnapshot, FundamentalPitRecord
from qis.factors.contracts import FactorScoreRecord
from qis.universe.contracts import UniverseAuditRecord

NY_TZ = ZoneInfo("America/New_York")
FACTOR_NAME = "s01_ep"
METRIC_NET_INCOME = "net_income_available_to_common_ttm"
METRIC_SHARES_OUTSTANDING = "shares_outstanding"
REQUIRED_METRICS: tuple[str, str] = (METRIC_NET_INCOME, METRIC_SHARES_OUTSTANDING)
ZERO = Decimal("0")


def _ensure_ny_aware(dt: datetime, field_name: str = "as_of_et") -> datetime:
    """Validate that `dt` is timezone-aware and normalize to `America/New_York`."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware, got naive datetime: {dt!r}")
    return dt.astimezone(NY_TZ)


def _select_latest_pit(
    records: Sequence[FundamentalPitRecord],
) -> FundamentalPitRecord | None:
    """Pick the latest PIT record by `(period_end, available_at, revision_id, accession_no)`."""
    if not records:
        return None
    return max(
        records,
        key=lambda r: (r.period_end, r.available_at, r.revision_id, r.accession_no),
    )


class S01EpFactorEngine:
    """Point-in-Time S01 Earnings-to-Price (E/P) factor engine (`FactorEngine`)."""

    def compute_s01_ep(
        self,
        snapshot: DataSnapshot,
        universe: Sequence[UniverseAuditRecord],
        as_of_et: datetime,
        *,
        as_of_price_et: datetime | None = None,
    ) -> tuple[FactorScoreRecord, ...]:
        """Compute S01 E/P factor scores strictly at `as_of_et`."""
        cutoff = _ensure_ny_aware(as_of_et, "as_of_et")
        as_of_date = cutoff.date()
        price_cutoff = (
            _ensure_ny_aware(as_of_price_et, "as_of_price_et") if as_of_price_et else cutoff
        )
        if price_cutoff.date() != as_of_date:
            raise ValueError("Price and signal cutoffs must be in the same session.")

        passed = sorted(
            (u for u in universe if u.status == "passed"),
            key=lambda u: u.security_id,
        )
        if not passed:
            return ()

        issuer_ids = list(dict.fromkeys(u.issuer_id for u in passed))
        security_ids = list(dict.fromkeys(u.security_id for u in passed))

        pit_records = snapshot.get_fundamentals_pit(
            issuer_ids=issuer_ids,
            metric_names=REQUIRED_METRICS,
            as_of_et=cutoff,
        )
        pit_by_key: dict[tuple[str, str], list[FundamentalPitRecord]] = defaultdict(list)
        for rec in pit_records:
            if rec.available_at <= cutoff:
                pit_by_key[(rec.issuer_id, rec.metric_name)].append(rec)

        bars = snapshot.get_daily_bars(
            security_ids=security_ids,
            start_date=as_of_date,
            end_date=as_of_date,
            as_of_et=price_cutoff,
        )
        bar_by_sec: dict[str, DailyBarRaw] = {}
        for bar in bars:
            if bar.trade_date == as_of_date and bar.available_at <= price_cutoff:
                prev = bar_by_sec.get(bar.security_id)
                if prev is None or (bar.available_at, bar.source_id) > (
                    prev.available_at,
                    prev.source_id,
                ):
                    bar_by_sec[bar.security_id] = bar

        results: list[FactorScoreRecord] = []
        seen_securities: set[str] = set()
        for u in passed:
            if u.security_id in seen_securities:
                continue
            seen_securities.add(u.security_id)

            ni_rec = _select_latest_pit(pit_by_key.get((u.issuer_id, METRIC_NET_INCOME), ()))
            shares_rec = _select_latest_pit(
                pit_by_key.get((u.issuer_id, METRIC_SHARES_OUTSTANDING), ())
            )
            bar_rec = bar_by_sec.get(u.security_id)

            missing: list[str] = []
            if ni_rec is None or ni_rec.value_numeric is None:
                missing.append(METRIC_NET_INCOME)
            if shares_rec is None or shares_rec.value_numeric is None:
                missing.append(METRIC_SHARES_OUTSTANDING)
            if bar_rec is None or bar_rec.close_raw is None:
                missing.append("close_raw")

            if missing:
                results.append(
                    FactorScoreRecord(
                        as_of_et=cutoff,
                        issuer_id=u.issuer_id,
                        security_id=u.security_id,
                        factor_name=FACTOR_NAME,
                        value=None,
                        status="missing_data",
                        reason="missing_required_inputs",
                        missing_fields=tuple(missing),
                    )
                )
                continue

            assert ni_rec is not None and ni_rec.value_numeric is not None
            assert shares_rec is not None and shares_rec.value_numeric is not None
            assert bar_rec is not None and bar_rec.close_raw is not None

            shares = shares_rec.value_numeric
            close_raw = bar_rec.close_raw
            if shares <= ZERO or close_raw <= ZERO:
                results.append(
                    FactorScoreRecord(
                        as_of_et=cutoff,
                        issuer_id=u.issuer_id,
                        security_id=u.security_id,
                        factor_name=FACTOR_NAME,
                        value=None,
                        status="unratable",
                        reason="non_positive_market_cap",
                    )
                )
                continue

            market_cap = shares * close_raw
            ep = ni_rec.value_numeric / market_cap
            results.append(
                FactorScoreRecord(
                    as_of_et=cutoff,
                    issuer_id=u.issuer_id,
                    security_id=u.security_id,
                    factor_name=FACTOR_NAME,
                    value=ep,
                    status="valid",
                    reason=None,
                )
            )

        return tuple(results)
