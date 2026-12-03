"""L01: US Equity Trading Calendar (NYSE/Nasdaq) & T+1 Settlement Calendar (Fed/DTCC)."""

from __future__ import annotations

import calendar as std_calendar
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import duckdb
from pydantic import BaseModel, ConfigDict

NY_TZ = ZoneInfo("America/New_York")
REGULAR_OPEN_TIME = time(9, 30)
REGULAR_CLOSE_TIME = time(16, 0)
EARLY_CLOSE_TIME = time(13, 0)

SUPPORTED_MARKET = "US"

AD_HOC_CLOSURES: dict[date, str] = {
    date(2001, 9, 11): "September 11 Attacks",
    date(2001, 9, 12): "September 11 Attacks",
    date(2001, 9, 13): "September 11 Attacks",
    date(2001, 9, 14): "September 11 Attacks",
    date(2004, 6, 11): "National Day of Mourning (Ronald Reagan)",
    date(2007, 1, 2): "National Day of Mourning (Gerald Ford)",
    date(2012, 10, 29): "Hurricane Sandy",
    date(2012, 10, 30): "Hurricane Sandy",
    date(2018, 12, 5): "National Day of Mourning (George H.W. Bush)",
    date(2025, 1, 9): "National Day of Mourning (Jimmy Carter)",
}


class MarketDayInfo(BaseModel):
    """Immutable calendar record matching DuckDB `calendar_market_settlement`."""

    model_config = ConfigDict(frozen=True)

    market: str = SUPPORTED_MARKET
    trade_date: date
    is_trading_day: bool
    is_early_close: bool = False
    regular_open_et: time | None = None
    regular_close_et: time | None = None
    is_settlement_day: bool
    holiday_note: str | None = None


class CalendarDayRecord(MarketDayInfo):
    """Calendar record returned by the existing class-based API."""


def _validate_market(market: str) -> None:
    if market != SUPPORTED_MARKET:
        raise ValueError(f"Unsupported market {market!r}; only {SUPPORTED_MARKET!r} is supported.")


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th occurrence (1-indexed) of `weekday` (Mon=0..Sun=6) in `year`/`month`."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of `weekday` (Mon=0..Sun=6) in `year`/`month`."""
    last_day = std_calendar.monthrange(year, month)[1]
    last = date(year, month, last_day)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _easter_sunday(year: int) -> date:
    """Compute Gregorian Easter Sunday using the Anonymous Gregorian algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed_standard_holiday(d: date) -> date:
    """Apply standard NYSE observed-holiday shift (Sat -> Fri, Sun -> Mon)."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=256)
def _year_market_holidays(year: int) -> dict[date, str]:
    """Return mapping of NYSE/Nasdaq full-day market closures for `year` (excluding weekends)."""
    holidays: dict[date, str] = {}

    # New Year's Day: Jan 1; if Sun -> observed Mon Jan 2; if Sat -> NYSE does NOT close Fri Dec 31.
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays[date(year, 1, 2)] = "New Year's Day (Observed)"
    elif nyd.weekday() < 5:
        holidays[nyd] = "New Year's Day"

    # MLK Jr. Day: 3rd Monday of Jan (observed by NYSE starting 1998)
    if year >= 1998:
        holidays[_nth_weekday_of_month(year, 1, 0, 3)] = "Martin Luther King Jr. Day"

    # Presidents' Day: 3rd Monday of Feb
    holidays[_nth_weekday_of_month(year, 2, 0, 3)] = "Presidents' Day"

    # Good Friday: Friday before Gregorian Easter Sunday
    good_friday = _easter_sunday(year) - timedelta(days=2)
    holidays[good_friday] = "Good Friday"

    # Memorial Day: Last Monday of May
    holidays[_last_weekday_of_month(year, 5, 0)] = "Memorial Day"

    # Juneteenth: June 19 (observed by NYSE starting 2022)
    if year >= 2022:
        juneteenth = _observed_standard_holiday(date(year, 6, 19))
        holidays[juneteenth] = "Juneteenth National Independence Day"

    # Independence Day: July 4
    holidays[_observed_standard_holiday(date(year, 7, 4))] = "Independence Day"

    # Labor Day: 1st Monday of Sep
    holidays[_nth_weekday_of_month(year, 9, 0, 1)] = "Labor Day"

    # Thanksgiving Day: 4th Thursday of Nov
    holidays[_nth_weekday_of_month(year, 11, 3, 4)] = "Thanksgiving Day"

    # Christmas Day: Dec 25
    holidays[_observed_standard_holiday(date(year, 12, 25))] = "Christmas Day"

    # Historical ad-hoc NYSE closures in `year`
    for closed_date, note in AD_HOC_CLOSURES.items():
        if closed_date.year == year:
            holidays[closed_date] = note

    return holidays


@lru_cache(maxsize=256)
def _year_bank_holidays(year: int) -> dict[date, str]:
    """Return mapping of Federal Reserve / DTCC non-settlement trading days for `year`."""
    bank_holidays: dict[date, str] = {}

    # Columbus Day: 2nd Monday of Oct
    columbus_day = _nth_weekday_of_month(year, 10, 0, 2)
    bank_holidays[columbus_day] = "Columbus Day (Non-Settlement)"

    # Veterans Day: Nov 11 if weekday; Sun -> Mon Nov 12;
    # Sat -> Fed open Fri Nov 10 (no weekday shift)
    nov11 = date(year, 11, 11)
    if nov11.weekday() < 5:
        bank_holidays[nov11] = "Veterans Day (Non-Settlement)"
    elif nov11.weekday() == 6:
        bank_holidays[date(year, 11, 12)] = "Veterans Day Observed (Non-Settlement)"

    return bank_holidays


@lru_cache(maxsize=256)
def _year_early_closes(year: int) -> dict[date, str]:
    """Return mapping of NYSE/Nasdaq early-close trading days (09:30-13:00 ET) for `year`."""
    holidays = _year_market_holidays(year)
    early_closes: dict[date, str] = {}

    # Day after Thanksgiving (Friday after 4th Thursday of Nov)
    thanksgiving = _nth_weekday_of_month(year, 11, 3, 4)
    black_friday = thanksgiving + timedelta(days=1)
    if black_friday.weekday() < 5 and black_friday not in holidays:
        early_closes[black_friday] = "Day After Thanksgiving (Early Close)"

    # July 3 when Mon-Thu and a trading day
    july3 = date(year, 7, 3)
    if july3.weekday() in (0, 1, 2, 3) and july3 not in holidays:
        early_closes[july3] = "Independence Day Eve (Early Close)"

    # Christmas Eve Dec 24 when Mon-Thu and a trading day
    dec24 = date(year, 12, 24)
    if dec24.weekday() in (0, 1, 2, 3) and dec24 not in holidays:
        early_closes[dec24] = "Christmas Eve (Early Close)"

    return early_closes


class USMarketCalendar:
    """L01 US Equity Trading & T+1 Settlement Calendar implementing `MarketCalendarProtocol`."""

    def is_trading_day(self, trade_date: date, market: str = SUPPORTED_MARKET) -> bool:
        """Return True if `trade_date` is a US equity market trading day."""
        _validate_market(market)
        if trade_date.weekday() >= 5:
            return False
        return trade_date not in _year_market_holidays(trade_date.year)

    def is_settlement_day(self, check_date: date, market: str = SUPPORTED_MARKET) -> bool:
        """Return True if `check_date` is a US securities settlement day (Fed/DTCC open)."""
        _validate_market(market)
        if not self.is_trading_day(check_date, market=market):
            return False
        return check_date not in _year_bank_holidays(check_date.year)

    def is_early_close(self, trade_date: date, market: str = SUPPORTED_MARKET) -> bool:
        """Return True if `trade_date` is a trading day with a 13:00 ET early close."""
        _validate_market(market)
        if not self.is_trading_day(trade_date, market=market):
            return False
        return trade_date in _year_early_closes(trade_date.year)

    def market_open_et(self, trade_date: date, market: str = SUPPORTED_MARKET) -> datetime:
        """Return the timezone-aware America/New_York open timestamp (09:30 ET) for `trade_date`."""
        _validate_market(market)
        if not self.is_trading_day(trade_date, market=market):
            raise ValueError(f"{trade_date.isoformat()} is not a US trading day.")
        return datetime.combine(trade_date, REGULAR_OPEN_TIME, tzinfo=NY_TZ)

    def market_close_et(self, trade_date: date, market: str = SUPPORTED_MARKET) -> datetime:
        """Return the timezone-aware America/New_York close timestamp for `trade_date`."""
        _validate_market(market)
        if not self.is_trading_day(trade_date, market=market):
            raise ValueError(f"{trade_date.isoformat()} is not a US trading day.")
        close_time = (
            EARLY_CLOSE_TIME
            if self.is_early_close(trade_date, market=market)
            else REGULAR_CLOSE_TIME
        )
        return datetime.combine(trade_date, close_time, tzinfo=NY_TZ)

    def next_trading_day(self, trade_date: date, market: str = SUPPORTED_MARKET) -> date:
        """Return the next trading day strictly after `trade_date`."""
        _validate_market(market)
        cursor = trade_date + timedelta(days=1)
        while not self.is_trading_day(cursor, market=market):
            cursor += timedelta(days=1)
        return cursor

    def previous_trading_day(self, trade_date: date, market: str = SUPPORTED_MARKET) -> date:
        """Return the previous trading day strictly before `trade_date`."""
        _validate_market(market)
        cursor = trade_date - timedelta(days=1)
        while not self.is_trading_day(cursor, market=market):
            cursor -= timedelta(days=1)
        return cursor

    def trading_days_between(
        self,
        start_date: date,
        end_date: date,
        market: str = SUPPORTED_MARKET,
    ) -> tuple[date, ...]:
        """Return all trading days in `[start_date, end_date]` inclusive; empty if start > end."""
        _validate_market(market)
        if start_date > end_date:
            return ()
        days: list[date] = []
        cursor = start_date
        while cursor <= end_date:
            if self.is_trading_day(cursor, market=market):
                days.append(cursor)
            cursor += timedelta(days=1)
        return tuple(days)

    def month_end_trading_day(
        self,
        year: int,
        month: int,
        market: str = SUPPORTED_MARKET,
    ) -> date:
        """Return the last trading day of calendar `year`/`month`."""
        _validate_market(market)
        if not 1 <= month <= 12:
            raise ValueError(f"Month must be in 1..12, got {month}.")
        last_cal_day = date(year, month, std_calendar.monthrange(year, month)[1])
        if self.is_trading_day(last_cal_day, market=market):
            return last_cal_day
        return self.previous_trading_day(last_cal_day, market=market)

    def settlement_date(
        self,
        trade_date: date,
        t_plus: int = 1,
        market: str = SUPPORTED_MARKET,
    ) -> date:
        """Return the settlement date `t_plus` settlement days after `trade_date`."""
        _validate_market(market)
        if t_plus < 0:
            raise ValueError(f"t_plus must be non-negative, got {t_plus}.")
        if t_plus == 0:
            cursor = trade_date
            while not self.is_settlement_day(cursor, market=market):
                cursor += timedelta(days=1)
            return cursor

        remaining = t_plus
        cursor = trade_date
        while remaining > 0:
            cursor += timedelta(days=1)
            if self.is_settlement_day(cursor, market=market):
                remaining -= 1
        return cursor

    def ex_dividend_date(
        self,
        record_date: date,
        t_plus: int = 1,
        market: str = SUPPORTED_MARKET,
    ) -> date:
        """Return the earliest trading day `d` where `settlement_date(d, t_plus) > record_date`."""
        _validate_market(market)
        if t_plus < 0:
            raise ValueError(f"t_plus must be non-negative, got {t_plus}.")
        candidate = self.next_trading_day(record_date, market=market)
        while True:
            prev = self.previous_trading_day(candidate, market=market)
            if self.settlement_date(prev, t_plus=t_plus, market=market) > record_date:
                candidate = prev
            else:
                return candidate

    def get_day_record(
        self,
        check_date: date,
        market: str = SUPPORTED_MARKET,
    ) -> CalendarDayRecord:
        """Build an immutable `CalendarDayRecord` for `check_date`."""
        _validate_market(market)
        trading = self.is_trading_day(check_date, market=market)
        settlement = self.is_settlement_day(check_date, market=market)
        early = self.is_early_close(check_date, market=market)

        if trading:
            open_et: time | None = REGULAR_OPEN_TIME
            close_et: time | None = EARLY_CLOSE_TIME if early else REGULAR_CLOSE_TIME
            if early:
                note: str | None = _year_early_closes(check_date.year)[check_date]
            elif not settlement:
                note = _year_bank_holidays(check_date.year)[check_date]
            else:
                note = None
        else:
            open_et = None
            close_et = None
            if check_date.weekday() >= 5:
                note = None
            else:
                note = _year_market_holidays(check_date.year).get(check_date)

        return CalendarDayRecord(
            market=market,
            trade_date=check_date,
            is_trading_day=trading,
            is_early_close=early,
            regular_open_et=open_et,
            regular_close_et=close_et,
            is_settlement_day=settlement,
            holiday_note=note,
        )

    def build_calendar_records(
        self,
        start_date: date,
        end_date: date,
        market: str = SUPPORTED_MARKET,
    ) -> tuple[CalendarDayRecord, ...]:
        """Build `CalendarDayRecord` entries for all calendar days in `[start_date, end_date]`."""
        _validate_market(market)
        if start_date > end_date:
            return ()
        records: list[CalendarDayRecord] = []
        cursor = start_date
        while cursor <= end_date:
            records.append(self.get_day_record(cursor, market=market))
            cursor += timedelta(days=1)
        return tuple(records)


_US_CALENDAR = USMarketCalendar()


def get_market_day(d: date, market: str = "US") -> MarketDayInfo:
    """Return the trading and settlement details for a calendar date."""
    return _US_CALENDAR.get_day_record(d, market)


def is_trading_day(d: date, market: str = "US") -> bool:
    return _US_CALENDAR.is_trading_day(d, market)


def is_settlement_day(d: date, market: str = "US") -> bool:
    return _US_CALENDAR.is_settlement_day(d, market)


def next_trading_day(d: date, market: str = "US") -> date:
    return _US_CALENDAR.next_trading_day(d, market)


def prev_trading_day(d: date, market: str = "US") -> date:
    return _US_CALENDAR.previous_trading_day(d, market)


def prev_settlement_day(d: date, market: str = "US") -> date:
    """Return the last settlement day strictly before d."""
    _validate_market(market)
    candidate = d - timedelta(days=1)
    while not is_settlement_day(candidate, market):
        candidate -= timedelta(days=1)
    return candidate


def month_end_trading_day(year: int, month: int, market: str = "US") -> date:
    return _US_CALENDAR.month_end_trading_day(year, month, market)


def get_market_close_datetime(d: date, market: str = "US") -> datetime:
    """Return the New York session close, including early closes."""
    return _US_CALENDAR.market_close_et(d, market)


def compute_ex_dividend_date(
    record_date: date,
    t_plus_one_effective: date = date(2024, 5, 28),
    market: str = "US",
) -> date:
    """Apply the QIS settlement-calendar convention for ordinary cash dividends.

    Under T+1, use the record date if it is a settlement day, or roll it
    back to the previous settlement day. Under legacy T+2, move back one
    additional settlement day from that settlement-adjusted record date.
    """
    settlement_day = record_date
    if not is_settlement_day(record_date, market):
        settlement_day = prev_settlement_day(record_date, market)
    if record_date < t_plus_one_effective:
        return prev_settlement_day(settlement_day, market)
    return settlement_day


def populate_calendar_table(
    conn: duckdb.DuckDBPyConnection,
    calendar: USMarketCalendar,
    start_date: date,
    end_date: date,
    market: str = SUPPORTED_MARKET,
) -> int:
    """Idempotently populate `calendar_market_settlement` for `[start_date, end_date]`."""
    records = calendar.build_calendar_records(start_date, end_date, market=market)
    if not records:
        return 0
    rows = [
        (
            rec.market,
            rec.trade_date,
            rec.is_trading_day,
            rec.is_early_close,
            rec.regular_open_et,
            rec.regular_close_et,
            rec.is_settlement_day,
            rec.holiday_note,
        )
        for rec in records
    ]
    conn.executemany(
        """
        INSERT OR REPLACE INTO calendar_market_settlement (
            market,
            trade_date,
            is_trading_day,
            is_early_close,
            regular_open_et,
            regular_close_et,
            is_settlement_day,
            holiday_note
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    return len(rows)
