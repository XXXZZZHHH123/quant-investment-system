"""L05 S01 Value strategy target position generator (V00 benchmark & V01 E/P baseline)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from qis.data.contracts import DailyBarRaw, DataSnapshot
from qis.factors.contracts import FactorScoreRecord
from qis.strategies.s01_value.contracts import TargetPosition
from qis.universe.contracts import UniverseAuditRecord

NY_TZ = ZoneInfo("America/New_York")
TargetMode = Literal["v01_ep", "v00_equal_weight"]
ZERO = Decimal("0")
ONE = Decimal("1")


def _ensure_ny_aware(dt: datetime, field_name: str = "as_of_et") -> datetime:
    """Validate that `dt` is timezone-aware and normalize to `America/New_York`."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware, got naive datetime: {dt!r}")
    return dt.astimezone(NY_TZ)


class S01TargetGenerator:
    """Target portfolio generator supporting `v01_ep` and `v00_equal_weight` (`TargetGenerator`)."""

    def __init__(self, mode: TargetMode = "v01_ep") -> None:
        if mode not in ("v01_ep", "v00_equal_weight"):
            raise ValueError(f"Unsupported S01TargetGenerator mode: {mode!r}")
        self._mode: TargetMode = mode

    @property
    def mode(self) -> TargetMode:
        """Configured target generation mode."""
        return self._mode

    def generate_targets(
        self,
        snapshot: DataSnapshot,
        universe: Sequence[UniverseAuditRecord],
        factor_scores: Sequence[FactorScoreRecord],
        as_of_et: datetime,
        nav: Decimal,
        top_n: int = 30,
        *,
        as_of_price_et: datetime | None = None,
    ) -> tuple[TargetPosition, ...]:
        """Generate target positions and frozen share quantities as of `as_of_et`."""
        cutoff = _ensure_ny_aware(as_of_et, "as_of_et")
        as_of_date = cutoff.date()
        price_cutoff = (
            _ensure_ny_aware(as_of_price_et, "as_of_price_et") if as_of_price_et else cutoff
        )
        if price_cutoff.date() != as_of_date:
            raise ValueError("Price and signal cutoffs must be in the same session.")
        if nav < ZERO:
            raise ValueError(f"nav must be non-negative, got {nav!r}")
        if top_n <= 0:
            raise ValueError(f"top_n must be positive, got {top_n!r}")

        passed_universe = [u for u in universe if u.status == "passed"]
        passed_ids = {u.security_id for u in passed_universe}

        selected_pairs: list[tuple[str, str]]
        if self._mode == "v01_ep":
            eligible_scores = [
                s
                for s in factor_scores
                if s.status == "valid"
                and s.value is not None
                and s.value > ZERO
                and (not universe or s.security_id in passed_ids)
            ]
            ranked = sorted(
                eligible_scores,
                key=lambda s: (
                    -(s.value if s.value is not None else ZERO),
                    s.issuer_id,
                    s.security_id,
                ),
            )
            selected_pairs = [(s.issuer_id, s.security_id) for s in ranked[:top_n]]
        else:
            ordered_passed = sorted(passed_universe, key=lambda u: u.security_id)
            selected_pairs = [(u.issuer_id, u.security_id) for u in ordered_passed[:top_n]]

        if not selected_pairs:
            return ()

        sec_ids = [sec_id for _, sec_id in selected_pairs]
        bars = snapshot.get_daily_bars(
            security_ids=sec_ids,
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

        target_weight = ONE / Decimal(top_n)
        targets: list[TargetPosition] = []
        for issuer_id, sec_id in selected_pairs:
            bar_rec = bar_by_sec.get(sec_id)
            if bar_rec is None or bar_rec.close_raw is None or bar_rec.close_raw <= ZERO:
                continue
            ref_close_raw = bar_rec.close_raw
            frozen_target_qty = (nav * target_weight) / ref_close_raw
            targets.append(
                TargetPosition(
                    issuer_id=issuer_id,
                    security_id=sec_id,
                    target_weight=target_weight,
                    frozen_target_qty=frozen_target_qty,
                    ref_close_raw=ref_close_raw,
                    as_of_et=cutoff,
                )
            )

        return tuple(targets)
