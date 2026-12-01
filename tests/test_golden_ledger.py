"""End-to-end §6.12 golden regression acceptance test contract (T4-04).

These 5 acceptance tests define the verification gate for L02 (PIT data layer),
L03 (factors), and L06 (unadjusted-price ledger backtest engine).
They are marked xfail until T4-03 and T4-06 implementations are merged.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "golden_2024_10_11"


def _load_fixture(name: str) -> dict[str, Any]:
    with (FIXTURE_DIR / name).open("r", encoding="utf-8") as f:
        data: dict[str, Any] = json.load(f)
    return data


@pytest.mark.xfail(reason="Pending T4-03 and T4-06 implementation", strict=False)
def test_pit_cutoff_excludes_lookahead_traps() -> None:
    """PIT query at 2024-10-31 16:00 EDT must exclude post-cutoff 8-K/10-K/10-Q records."""
    _ = _load_fixture("fundamentals_pit.json")
    _ = _load_fixture("expected_outputs.json")
    raise NotImplementedError("Requires L02 PIT query and L03 E/P factor implementation")


@pytest.mark.xfail(reason="Pending T4-03 and T4-06 implementation", strict=False)
def test_t1_non_settlement_day_ex_dividend() -> None:
    """AAPL 2024-11-08 ex-div & 2024-11-11 Veterans Day non-settlement record date handling."""
    _ = _load_fixture("corporate_actions.json")
    raise NotImplementedError("Requires L01 T+1 calendar and L06 dividend accrual implementation")


@pytest.mark.xfail(reason="Pending T4-03 and T4-06 implementation", strict=False)
def test_merger_exchange_prevents_double_counting() -> None:
    """MRO->COP 2024-11-22 zero-commission merger must not double-count COP 2024-11-08 dividend."""
    _ = _load_fixture("corporate_actions.json")
    _ = _load_fixture("daily_bars_raw.json")
    raise NotImplementedError("Requires L06 corporate action merger handler implementation")


@pytest.mark.xfail(reason="Pending T4-03 and T4-06 implementation", strict=False)
def test_cash_and_dividend_receivable_isolation() -> None:
    """MRO 0.11 dividend receivable (pay 2024-12-10) must be excluded from 2024-12-02 buy cash."""
    _ = _load_fixture("expected_outputs.json")
    raise NotImplementedError("Requires L06 cash vs receivable ledger isolation implementation")


@pytest.mark.xfail(reason="Pending T4-03 and T4-06 implementation", strict=False)
def test_golden_nav_reconciliation_all_cost_tiers() -> None:
    """End-to-end backtest must match 0/10/25/50 bps NAVs with exact zero balance-sheet diff."""
    _ = _load_fixture("expected_outputs.json")
    raise NotImplementedError("Requires L06 unadjusted ledger backtest engine implementation")
