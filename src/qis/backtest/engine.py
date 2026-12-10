"""L06 Unadjusted-price ledger backtest engine with strict accounting reconciliation."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from qis.backtest.contracts import (
    BacktestConfig,
    BacktestResult,
    DailyLedgerSnapshot,
    DividendReceivable,
    FillRecord,
)
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    DataSnapshot,
    MarketCalendarProtocol,
)
from qis.strategies.s01_value.contracts import TargetPosition

NY_TZ = ZoneInfo("America/New_York")
REGULAR_OPEN_TIME = time(9, 30)
ZERO = Decimal("0")
ONE = Decimal("1")
BPS_DIVISOR = Decimal("10000")
RECON_TOLERANCE = Decimal("1e-8")


def _market_open_et(calendar: MarketCalendarProtocol, trade_date: date) -> datetime:
    """Return timezone-aware America/New_York market open timestamp for `trade_date`."""
    market_open_fn = getattr(calendar, "market_open_et", None)
    if callable(market_open_fn):
        result = market_open_fn(trade_date)
        if isinstance(result, datetime):
            return result.astimezone(NY_TZ)
    return datetime.combine(trade_date, REGULAR_OPEN_TIME, tzinfo=NY_TZ)


def _trading_days_in_window(
    calendar: MarketCalendarProtocol,
    start_date: date,
    end_date: date,
) -> tuple[date, ...]:
    """Enumerate all market trading days in `[start_date, end_date]` inclusive."""
    if start_date > end_date:
        return ()
    days: list[date] = []
    cursor = start_date
    while cursor <= end_date:
        if calendar.is_trading_day(cursor):
            days.append(cursor)
        cursor += timedelta(days=1)
    return tuple(days)


def _bars_by_security(
    snapshot: DataSnapshot,
    security_ids: Sequence[str],
    trade_date: date,
    as_of_et: datetime,
) -> dict[str, DailyBarRaw]:
    """Fetch unadjusted daily bars for `security_ids` on `trade_date` <= `as_of_et`."""
    if not security_ids:
        return {}
    bars = snapshot.get_daily_bars(
        security_ids=list(dict.fromkeys(security_ids)),
        start_date=trade_date,
        end_date=trade_date,
        as_of_et=as_of_et,
    )
    by_sec: dict[str, DailyBarRaw] = {}
    for bar in bars:
        if bar.trade_date == trade_date and bar.available_at <= as_of_et:
            prev = by_sec.get(bar.security_id)
            if prev is None or (bar.available_at, bar.source_id) > (
                prev.available_at,
                prev.source_id,
            ):
                by_sec[bar.security_id] = bar
    return by_sec


@dataclass
class _LedgerState:
    """Mutable internal ledger state for a single backtest run."""

    cash_available: Decimal
    holdings: dict[str, Decimal] = field(default_factory=dict)
    cost_basis: dict[str, Decimal] = field(default_factory=dict)
    realized_and_div_pnl: dict[str, Decimal] = field(default_factory=dict)
    last_mark_price: dict[str, Decimal] = field(default_factory=dict)
    total_commission: Decimal = ZERO
    fills: list[FillRecord] = field(default_factory=list)
    receivables: list[DividendReceivable] = field(default_factory=list)
    accrued_action_ids: set[str] = field(default_factory=set)
    processed_ca_ids: set[str] = field(default_factory=set)
    touched_securities: set[str] = field(default_factory=set)


class UnadjustedLedgerEngine:
    """Unadjusted-price ledger backtest engine (`LedgerBacktestEngine`)."""

    def run(
        self,
        snapshot: DataSnapshot,
        calendar: MarketCalendarProtocol,
        targets: Sequence[TargetPosition],
        config: BacktestConfig,
        start_date: date,
        end_date: date,
        cost_bps: Decimal | None = None,
    ) -> BacktestResult:
        """Execute an unadjusted-price backtest over `[start_date, end_date]`."""
        trading_days = _trading_days_in_window(calendar, start_date, end_date)
        if not trading_days:
            raise ValueError(
                f"No trading days found in [{start_date.isoformat()}, {end_date.isoformat()}]"
            )

        rebalance_dates = (trading_days[0],) if targets else ()
        static_target_secs = [t.security_id for t in targets]

        def _static_target_fn(_trade_date: date, _sizing_nav: Decimal) -> Sequence[TargetPosition]:
            return targets

        return self._run_ledger_loop(
            snapshot=snapshot,
            calendar=calendar,
            trading_days=trading_days,
            target_fn=_static_target_fn,
            rebalance_execution_dates=rebalance_dates,
            config=config,
            cost_bps=cost_bps,
            extra_relevant_secs=static_target_secs,
        )

    def run_multi_period(
        self,
        snapshot: DataSnapshot,
        calendar: MarketCalendarProtocol,
        target_fn: Callable[[date, Decimal], Sequence[TargetPosition]],
        rebalance_execution_dates: Sequence[date],
        config: BacktestConfig,
        start_date: date,
        end_date: date,
        cost_bps: Decimal | None = None,
    ) -> BacktestResult:
        """Execute a multi-period unadjusted-price backtest over `[start_date, end_date]`."""
        trading_days = _trading_days_in_window(calendar, start_date, end_date)
        if not trading_days:
            raise ValueError(
                f"No trading days found in [{start_date.isoformat()}, {end_date.isoformat()}]"
            )

        return self._run_ledger_loop(
            snapshot=snapshot,
            calendar=calendar,
            trading_days=trading_days,
            target_fn=target_fn,
            rebalance_execution_dates=rebalance_execution_dates,
            config=config,
            cost_bps=cost_bps,
            extra_relevant_secs=(),
        )

    def _run_ledger_loop(
        self,
        snapshot: DataSnapshot,
        calendar: MarketCalendarProtocol,
        trading_days: tuple[date, ...],
        target_fn: Callable[[date, Decimal], Sequence[TargetPosition]],
        rebalance_execution_dates: Sequence[date],
        config: BacktestConfig,
        cost_bps: Decimal | None,
        extra_relevant_secs: Sequence[str],
    ) -> BacktestResult:
        """Shared daily ledger simulation loop for single-period and multi-period runs."""
        effective_cost_bps = cost_bps if cost_bps is not None else config.backtest.cost_bps
        slippage_bps = config.backtest.slippage_bps
        initial_cash = config.backtest.initial_cash
        state = _LedgerState(cash_available=initial_cash)
        rebalance_dates_set = set(rebalance_execution_dates)

        daily_snapshots: list[DailyLedgerSnapshot] = []
        max_reconciliation_diff = ZERO

        for idx, trade_date in enumerate(trading_days):
            open_et = _market_open_et(calendar, trade_date)
            price_cutoff = config.market.price_cutoff(calendar.market_close_et(trade_date))

            relevant_secs = sorted(set(state.holdings.keys()) | set(extra_relevant_secs))
            actions = self._fetch_actions(snapshot, relevant_secs, trade_date, open_et)

            # 1. Pre-open mandatory corporate actions (mergers & stock splits).
            self._apply_pre_open_corporate_actions(state, actions, trade_date, open_et)

            # 2. Settle matured dividend receivables (pay_date <= trade_date).
            self._settle_matured_dividends(state, trade_date)

            # 3. Ex-dividend accrual (evaluated BEFORE day's open trades).
            self._accrue_ex_dividends(state, actions, trade_date)

            # 4. At Open on rebalance execution days.
            if trade_date in rebalance_dates_set:
                sizing_nav = initial_cash if not daily_snapshots else daily_snapshots[-1].nav
                targets = target_fn(trade_date, sizing_nav)
                if targets or state.holdings:
                    self._execute_rebalance_open(
                        snapshot=snapshot,
                        state=state,
                        targets=targets,
                        trade_date=trade_date,
                        open_et=open_et,
                        price_cutoff=price_cutoff,
                        cost_bps=effective_cost_bps,
                        slippage_bps=slippage_bps,
                    )

            # 5. End-of-day mark & strict accounting reconciliation.
            is_final_day = idx == len(trading_days) - 1
            snap = self._mark_and_reconcile(
                snapshot=snapshot,
                state=state,
                trade_date=trade_date,
                price_cutoff=price_cutoff,
                initial_cash=initial_cash,
                is_final_day=is_final_day,
            )
            daily_snapshots.append(snap)
            max_reconciliation_diff = max(max_reconciliation_diff, abs(snap.reconciliation_diff))

        return BacktestResult(
            config_version=config.config_version,
            cost_bps=effective_cost_bps,
            daily_snapshots=tuple(daily_snapshots),
            fills=tuple(state.fills),
            receivables=tuple(state.receivables),
            final_nav=daily_snapshots[-1].nav,
            max_reconciliation_diff=max_reconciliation_diff,
        )

    @staticmethod
    def _fetch_actions(
        snapshot: DataSnapshot,
        security_ids: Sequence[str],
        trade_date: date,
        as_of_et: datetime,
    ) -> list[CorporateActionRecord]:
        if not security_ids:
            return []
        raw_actions = snapshot.get_corporate_actions(
            security_ids=security_ids,
            start_date=trade_date,
            end_date=trade_date,
            as_of_et=as_of_et,
        )
        filtered = [a for a in raw_actions if a.available_at <= as_of_et]
        filtered.sort(key=lambda a: a.action_id)
        return filtered

    @staticmethod
    def _apply_pre_open_corporate_actions(
        state: _LedgerState,
        actions: Sequence[CorporateActionRecord],
        trade_date: date,
        open_et: datetime,
    ) -> None:
        for action in actions:
            if action.effective_date != trade_date or action.action_id in state.processed_ca_ids:
                continue

            if action.action_type == "mandatory_stock_for_stock":
                held_qty = state.holdings.get(action.security_id, ZERO)
                if held_qty > ZERO:
                    if action.ratio is None or action.successor_security_id is None:
                        raise ValueError(
                            f"Merger action {action.action_id} missing ratio or successor"
                        )
                    old_qty = state.holdings.pop(action.security_id)
                    new_qty = old_qty * action.ratio
                    succ = action.successor_security_id

                    basis = state.cost_basis.pop(action.security_id, ZERO)
                    state.cost_basis[succ] = state.cost_basis.get(succ, ZERO) + basis

                    if action.cash_amount is not None and action.cash_amount > ZERO:
                        cash_cons = old_qty * action.cash_amount
                        state.cash_available += cash_cons
                        state.realized_and_div_pnl[action.security_id] = (
                            state.realized_and_div_pnl.get(action.security_id, ZERO) + cash_cons
                        )

                    state.holdings[succ] = state.holdings.get(succ, ZERO) + new_qty
                    state.touched_securities.add(action.security_id)
                    state.touched_securities.add(succ)

                    state.fills.append(
                        FillRecord(
                            trade_date=trade_date,
                            executed_at=open_et,
                            security_id=action.security_id,
                            side="merger_out",
                            quantity=old_qty,
                            price_raw=ZERO,
                            notional=ZERO,
                            commission=ZERO,
                            zero_commission=action.zero_commission,
                            source_action_id=action.action_id,
                        )
                    )
                    state.fills.append(
                        FillRecord(
                            trade_date=trade_date,
                            executed_at=open_et,
                            security_id=succ,
                            side="merger_in",
                            quantity=new_qty,
                            price_raw=ZERO,
                            notional=ZERO,
                            commission=ZERO,
                            zero_commission=action.zero_commission,
                            source_action_id=action.action_id,
                        )
                    )
                state.processed_ca_ids.add(action.action_id)

            elif action.action_type == "stock_split":
                held_qty = state.holdings.get(action.security_id, ZERO)
                if held_qty > ZERO:
                    if action.ratio is None or action.ratio <= ZERO:
                        raise ValueError(
                            f"Stock split action {action.action_id} has invalid ratio"
                        )
                    state.holdings[action.security_id] = held_qty * action.ratio
                    if action.security_id in state.last_mark_price:
                        state.last_mark_price[action.security_id] = (
                            state.last_mark_price[action.security_id] / action.ratio
                        )
                state.processed_ca_ids.add(action.action_id)

    @staticmethod
    def _settle_matured_dividends(state: _LedgerState, trade_date: date) -> None:
        for i, rec in enumerate(state.receivables):
            if not rec.is_settled and rec.pay_date <= trade_date:
                state.receivables[i] = rec.model_copy(update={"is_settled": True})
                state.cash_available += rec.total_amount

    @staticmethod
    def _accrue_ex_dividends(
        state: _LedgerState,
        actions: Sequence[CorporateActionRecord],
        trade_date: date,
    ) -> None:
        for action in actions:
            if (
                action.action_type != "cash_dividend"
                or action.ex_date != trade_date
                or action.action_id in state.accrued_action_ids
            ):
                continue
            entitled = state.holdings.get(action.security_id, ZERO)
            if entitled <= ZERO:
                continue
            amt_per_share = action.cash_amount if action.cash_amount is not None else ZERO
            total_amt = entitled * amt_per_share
            pay_date = action.pay_date or trade_date
            record_date = action.record_date or trade_date
            is_settled = pay_date <= trade_date

            state.receivables.append(
                DividendReceivable(
                    action_id=action.action_id,
                    security_id=action.security_id,
                    ex_date=trade_date,
                    record_date=record_date,
                    pay_date=pay_date,
                    shares_entitled=entitled,
                    amount_per_share=amt_per_share,
                    total_amount=total_amt,
                    is_settled=is_settled,
                )
            )
            state.realized_and_div_pnl[action.security_id] = (
                state.realized_and_div_pnl.get(action.security_id, ZERO) + total_amt
            )
            if is_settled:
                state.cash_available += total_amt
            state.accrued_action_ids.add(action.action_id)

    @staticmethod
    def _execute_rebalance_open(
        snapshot: DataSnapshot,
        state: _LedgerState,
        targets: Sequence[TargetPosition],
        trade_date: date,
        open_et: datetime,
        price_cutoff: datetime,
        cost_bps: Decimal,
        slippage_bps: Decimal,
    ) -> None:
        target_qty_by_sec: dict[str, Decimal] = {}
        for t in targets:
            target_qty_by_sec[t.security_id] = t.frozen_target_qty

        all_secs = sorted(set(state.holdings.keys()) | set(target_qty_by_sec.keys()))
        bars = _bars_by_security(snapshot, all_secs, trade_date, price_cutoff)

        sells: list[tuple[str, Decimal, Decimal]] = []
        buys: list[tuple[str, Decimal, Decimal]] = []
        slip_factor = slippage_bps / BPS_DIVISOR

        for sec_id in all_secs:
            current_qty = state.holdings.get(sec_id, ZERO)
            target_qty = target_qty_by_sec.get(sec_id, ZERO)
            delta = target_qty - current_qty
            if delta == ZERO:
                continue
            bar = bars.get(sec_id)
            if (
                bar is None
                or bar.open_raw is None
                or bar.open_raw <= ZERO
                or bar.open_condition_flag == "HALT"
            ):
                continue
            if delta < ZERO:
                exec_price = (
                    bar.open_raw * (ONE - slip_factor) if slippage_bps > ZERO else bar.open_raw
                )
                sells.append((sec_id, -delta, exec_price))
            else:
                exec_price = (
                    bar.open_raw * (ONE + slip_factor) if slippage_bps > ZERO else bar.open_raw
                )
                buys.append((sec_id, delta, exec_price))

        # Execute sells first so proceeds increase cash_available.
        for sec_id, sell_qty, exec_price in sells:
            notional = sell_qty * exec_price
            commission = notional * cost_bps / BPS_DIVISOR
            held_qty = state.holdings[sec_id]
            avg_cost = state.cost_basis.get(sec_id, ZERO) / held_qty
            cost_sold = avg_cost * sell_qty

            state.cash_available += notional - commission
            state.total_commission += commission
            state.realized_and_div_pnl[sec_id] = (
                state.realized_and_div_pnl.get(sec_id, ZERO) + (notional - cost_sold)
            )
            state.cost_basis[sec_id] = state.cost_basis.get(sec_id, ZERO) - cost_sold
            remaining_qty = held_qty - sell_qty
            if remaining_qty <= ZERO:
                state.holdings.pop(sec_id, None)
                state.cost_basis.pop(sec_id, None)
            else:
                state.holdings[sec_id] = remaining_qty

            state.touched_securities.add(sec_id)
            state.last_mark_price[sec_id] = exec_price
            state.fills.append(
                FillRecord(
                    trade_date=trade_date,
                    executed_at=open_et,
                    security_id=sec_id,
                    side="sell",
                    quantity=sell_qty,
                    price_raw=exec_price,
                    notional=notional,
                    commission=commission,
                )
            )

        # Execute buys using ONLY cash_available (never dividend_receivable).
        if not buys or state.cash_available <= ZERO:
            return

        comm_rate = cost_bps / BPS_DIVISOR
        total_required = sum(
            (qty * px * (ONE + comm_rate) for _, qty, px in buys),
            ZERO,
        )
        scale = ONE
        if total_required > state.cash_available:
            scale = state.cash_available / total_required

        for sec_id, raw_qty, exec_price in buys:
            buy_qty = raw_qty * scale
            if buy_qty <= ZERO:
                continue
            notional = buy_qty * exec_price
            commission = notional * comm_rate
            state.cash_available -= notional + commission
            state.total_commission += commission
            state.holdings[sec_id] = state.holdings.get(sec_id, ZERO) + buy_qty
            state.cost_basis[sec_id] = state.cost_basis.get(sec_id, ZERO) + notional
            state.touched_securities.add(sec_id)
            state.last_mark_price[sec_id] = exec_price
            state.fills.append(
                FillRecord(
                    trade_date=trade_date,
                    executed_at=open_et,
                    security_id=sec_id,
                    side="buy",
                    quantity=buy_qty,
                    price_raw=exec_price,
                    notional=notional,
                    commission=commission,
                )
            )

    @staticmethod
    def _mark_and_reconcile(
        snapshot: DataSnapshot,
        state: _LedgerState,
        trade_date: date,
        price_cutoff: datetime,
        initial_cash: Decimal,
        is_final_day: bool,
    ) -> DailyLedgerSnapshot:
        held_secs = sorted(sec for sec, qty in state.holdings.items() if qty > ZERO)
        bars = _bars_by_security(snapshot, held_secs, trade_date, price_cutoff)

        positions_mv: dict[str, Decimal] = {}
        holdings_qty: dict[str, Decimal] = {}
        for sec_id in held_secs:
            qty = state.holdings[sec_id]
            bar = bars.get(sec_id)
            if is_final_day:
                if bar is None or bar.close_raw is None:
                    raise ValueError(
                        f"Missing final close_raw for held security {sec_id} on {trade_date}"
                    )
                mark_price = bar.close_raw
            else:
                if bar is not None and bar.close_raw is not None:
                    mark_price = bar.close_raw
                elif bar is not None and bar.open_raw is not None:
                    mark_price = bar.open_raw
                elif sec_id in state.last_mark_price:
                    mark_price = state.last_mark_price[sec_id]
                else:
                    raise ValueError(
                        f"Missing mark price for held security {sec_id} on {trade_date}"
                    )

            state.last_mark_price[sec_id] = mark_price
            positions_mv[sec_id] = qty * mark_price
            holdings_qty[sec_id] = qty

        holdings_mv = sum(positions_mv.values(), ZERO)
        div_recv = sum(
            (r.total_amount for r in state.receivables if not r.is_settled),
            ZERO,
        )
        nav = state.cash_available + div_recv + holdings_mv

        cumulative_pnl_by_security: dict[str, Decimal] = {
            sec_id: state.realized_and_div_pnl.get(sec_id, ZERO)
            + (positions_mv.get(sec_id, ZERO) - state.cost_basis.get(sec_id, ZERO))
            for sec_id in sorted(state.touched_securities)
        }
        total_pnl = sum(cumulative_pnl_by_security.values(), ZERO)
        reconciliation_diff = (nav - initial_cash) - (total_pnl - state.total_commission)

        if abs(reconciliation_diff) > RECON_TOLERANCE:
            raise ValueError(
                f"Ledger reconciliation failed on {trade_date}: diff={reconciliation_diff!r}"
            )

        return DailyLedgerSnapshot(
            trade_date=trade_date,
            cash_available=state.cash_available,
            dividend_receivable=div_recv,
            holdings_market_value=holdings_mv,
            nav=nav,
            cumulative_pnl_by_security=cumulative_pnl_by_security,
            reconciliation_diff=reconciliation_diff,
            positions_market_value_by_security=positions_mv,
            holdings_qty_by_security=holdings_qty,
        )
