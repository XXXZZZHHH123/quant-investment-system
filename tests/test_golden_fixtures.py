"""Validation tests for the §6.12 golden regression fixtures and frozen configs."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "golden_2024_10_11"
CONFIG_DIR = REPO_ROOT / "configs"

NY_TZ = ZoneInfo("America/New_York")
Q8 = Decimal("0.00000001")


def _load_json(filename: str) -> dict[str, Any]:
    path = FIXTURE_DIR / filename
    with path.open("r", encoding="utf-8") as f:
        data: dict[str, Any] = json.load(f)
    return data


def _load_yaml(filename: str) -> dict[str, Any]:
    path = CONFIG_DIR / filename
    with path.open("r", encoding="utf-8") as f:
        data: dict[str, Any] = yaml.safe_load(f)
    return data


def test_frozen_configs_match_stage4_spec() -> None:
    """Verify baseline and benchmark YAML configs contain all frozen Stage 4 parameters."""
    for cfg_name in ("s01_v01_baseline.yaml", "s01_v00_benchmark.yaml"):
        cfg = _load_yaml(cfg_name)
        assert cfg["config_version"] == cfg_name.removesuffix(".yaml")
        assert cfg["strategy"]["top_n"] == 30
        assert cfg["market"]["timezone"] == "America/New_York"
        assert cfg["market"]["settlement"] == "T+1"
        assert cfg["universe"]["dedup_tiers"] == ["issuer_id", "security_id", "listing_id"]
        assert cfg["universe"]["min_market_cap_usd"] == 1_000_000_000
        assert cfg["universe"]["min_adv20_usd"] == 5_000_000
        assert cfg["factors"]["pit_strict"] is True
        assert cfg["factors"]["max_report_staleness_days"] == 185
        assert cfg["backtest"]["cost_bps"] == 10
        assert cfg["backtest"]["sensitivity_bps"] == [0, 10, 25, 50]
        assert cfg["backtest"]["allow_fractional_shares"] is True
        assert cfg["backtest"]["unadjusted_ledger"] is True


def test_entities_three_tier_structure() -> None:
    """Verify three-tier entity records and MRO halt/delist lifecycle."""
    entities = _load_json("entities.json")
    assert len(entities["dim_issuer"]) == 3
    assert len(entities["dim_security"]) == 3
    assert len(entities["dim_listing"]) == 3

    listings_by_ticker = {item["ticker"]: item for item in entities["dim_listing"]}
    assert set(listings_by_ticker.keys()) == {"AAPL", "MRO", "COP"}
    mro = listings_by_ticker["MRO"]
    assert mro["halt_before_open_date"] == "2024-11-22"
    assert mro["delist_date"] == "2024-12-03"


def test_fundamentals_pit_cutoff_and_timezone_boundaries() -> None:
    """Verify formal records <= 2024-10-31 16:00 EDT and all look-ahead traps > cutoff."""
    pit = _load_json("fundamentals_pit.json")
    cutoff = datetime.fromisoformat(pit["signal_cutoff_at"]).astimezone(NY_TZ)
    assert cutoff == datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)

    formal_records = [r for r in pit["records"] if not r["is_lookahead_trap"]]
    trap_records = [r for r in pit["records"] if r["is_lookahead_trap"]]

    assert len(formal_records) == 4
    assert len(trap_records) == 3

    for rec in formal_records:
        avail = datetime.fromisoformat(rec["available_at"]).astimezone(NY_TZ)
        assert avail <= cutoff, f"Formal record {rec['record_id']} exceeds PIT cutoff"

    for trap in trap_records:
        avail = datetime.fromisoformat(trap["available_at"]).astimezone(NY_TZ)
        assert avail > cutoff, f"Trap record {trap['record_id']} must be strictly after PIT cutoff"


def test_corporate_actions_fixture_completeness() -> None:
    """Verify cash dividends and MRO->COP zero-commission merger fixture fields."""
    ca = _load_json("corporate_actions.json")
    divs = {d["ticker"]: d for d in ca["cash_dividends"]}
    assert set(divs.keys()) == {"AAPL", "MRO", "COP"}
    assert divs["AAPL"]["ex_date"] == "2024-11-08"
    assert divs["AAPL"]["record_date"] == "2024-11-11"
    assert divs["AAPL"]["pay_date"] == "2024-11-14"
    assert divs["MRO"]["ex_date"] == "2024-11-15"
    assert divs["MRO"]["pay_date"] == "2024-12-10"
    assert divs["COP"]["ex_date"] == "2024-11-08"
    assert divs["COP"]["pay_date"] == "2024-12-02"

    assert len(ca["mergers"]) == 1
    merger = ca["mergers"][0]
    assert merger["target_ticker"] == "MRO"
    assert merger["acquirer_ticker"] == "COP"
    assert merger["effective_before_open_date"] == "2024-11-22"
    assert Decimal(merger["exchange_ratio"]) == Decimal("0.255")
    assert merger["zero_commission"] is True


def test_independent_decimal_recalculation_and_reconciliation() -> None:
    """Independently recompute E/P proxies, 4-tier NAVs, and 10 bps balance sheet with Decimal."""
    pit = _load_json("fundamentals_pit.json")
    bars_data = _load_json("daily_bars_raw.json")
    ca = _load_json("corporate_actions.json")
    expected = _load_json("expected_outputs.json")

    cutoff = datetime.fromisoformat(pit["signal_cutoff_at"]).astimezone(NY_TZ)
    pit_valid = [
        r
        for r in pit["records"]
        if datetime.fromisoformat(r["available_at"]).astimezone(NY_TZ) <= cutoff
    ]

    def _get_metric(ticker: str, metric: str) -> Decimal:
        matches = [r["value"] for r in pit_valid if r["ticker"] == ticker and r["metric"] == metric]
        assert len(matches) == 1
        return Decimal(str(matches[0]))

    bars = {(b["trade_date"], b["ticker"]): b for b in bars_data["bars"]}

    # 1. Verify E/P proxies at 2024-10-31 close
    aapl_close_1031 = Decimal(bars[("2024-10-31", "AAPL")]["close"])
    mro_close_1031 = Decimal(bars[("2024-10-31", "MRO")]["close"])

    aapl_mcap = _get_metric("AAPL", "shares_outstanding") * aapl_close_1031
    mro_mcap = _get_metric("MRO", "shares_outstanding") * mro_close_1031

    assert aapl_mcap == Decimal(expected["ep_proxies"]["AAPL"]["market_cap_usd"])
    assert mro_mcap == Decimal(expected["ep_proxies"]["MRO"]["market_cap_usd"])

    aapl_ni = _get_metric("AAPL", "net_income_available_to_common_ttm")
    mro_ni = _get_metric("MRO", "net_income_available_to_common_ttm")
    assert (
        float((aapl_ni / aapl_mcap).quantize(Q8))
        == expected["ep_proxies"]["AAPL"]["ep_ratio_approx"]
    )
    assert (
        float((mro_ni / mro_mcap).quantize(Q8)) == expected["ep_proxies"]["MRO"]["ep_ratio_approx"]
    )

    # 2. Portfolio sizing at 2024-10-31 close & execution at 2024-11-01 open
    nav0 = Decimal(expected["portfolio_construction"]["initial_nav"])
    weight = Decimal("1") / Decimal("30")

    shares_aapl = weight / aapl_close_1031
    shares_mro = weight / mro_close_1031

    aapl_open_1101 = Decimal(bars[("2024-11-01", "AAPL")]["open"])
    mro_open_1101 = Decimal(bars[("2024-11-01", "MRO")]["open"])
    trade_notional = shares_aapl * aapl_open_1101 + shares_mro * mro_open_1101

    # 3. Corporate actions: AAPL div paid 2024-11-14, MRO div receivable (pay 2024-12-10),
    #    MRO -> COP mandatory merger on 2024-11-22 (zero commission), COP 11-08 div NOT counted.
    divs = {d["ticker"]: Decimal(d["amount_per_share"]) for d in ca["cash_dividends"]}
    exchange_ratio = Decimal(ca["mergers"][0]["exchange_ratio"])

    div_aapl_paid = shares_aapl * divs["AAPL"]
    div_mro_receivable = shares_mro * divs["MRO"]
    shares_cop = shares_mro * exchange_ratio

    # 4. End-of-window valuation at 2024-11-29 (13:00 EST early close)
    aapl_close_1129 = Decimal(bars[("2024-11-29", "AAPL")]["close"])
    cop_close_1129 = Decimal(bars[("2024-11-29", "COP")]["close"])

    mv_aapl_end = shares_aapl * aapl_close_1129
    mv_cop_end = shares_cop * cop_close_1129

    # 5. Verify all 4 cost sensitivity tiers & 10 bps balance sheet reconciliation
    for bps_str, expected_nav_str in expected["nav_by_cost_bps"].items():
        bps = Decimal(bps_str)
        commission = trade_notional * bps / Decimal("10000")
        cash_end = nav0 - trade_notional - commission + div_aapl_paid
        nav_end = cash_end + div_mro_receivable + mv_aapl_end + mv_cop_end

        assert nav_end.quantize(Q8) == Decimal(expected_nav_str)

        # P&L decomposition reconciliation (zero diff at 8-decimal ledger precision)
        pnl_aapl = shares_aapl * (aapl_close_1129 - aapl_open_1101) + div_aapl_paid
        pnl_mro_cop = shares_cop * cop_close_1129 - shares_mro * mro_open_1101 + div_mro_receivable
        reconcile_diff = (nav_end - nav0) - (pnl_aapl + pnl_mro_cop - commission)
        assert abs(reconcile_diff) < Decimal("1e-24")
        assert reconcile_diff.quantize(Q8) == Decimal("0")

        if bps_str == "10":
            b10 = expected["ending_10bps_breakdown"]
            assert cash_end.quantize(Q8) == Decimal(b10["available_cash"])
            assert div_mro_receivable.quantize(Q8) == Decimal(b10["dividend_receivable"])
            assert mv_aapl_end.quantize(Q8) == Decimal(b10["positions_market_value"]["AAPL"])
            assert mv_cop_end.quantize(Q8) == Decimal(b10["positions_market_value"]["COP"])
            assert reconcile_diff.quantize(Q8) == Decimal(b10["reconciliation_diff"])
