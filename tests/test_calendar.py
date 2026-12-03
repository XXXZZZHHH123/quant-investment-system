"""Unit and DuckDB integration tests for L01 US equity trading & T+1 settlement calendar."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import duckdb
import pytest

from qis.calendar import (
    EARLY_CLOSE_TIME,
    NY_TZ,
    REGULAR_CLOSE_TIME,
    REGULAR_OPEN_TIME,
    CalendarDayRecord,
    MarketDayInfo,
    USMarketCalendar,
    compute_ex_dividend_date,
    get_market_close_datetime,
    get_market_day,
    is_settlement_day,
    is_trading_day,
    month_end_trading_day,
    next_trading_day,
    populate_calendar_table,
    prev_settlement_day,
    prev_trading_day,
)
from qis.data.contracts import MarketCalendarProtocol
from qis.data.schema import apply_schema


def test_us_calendar_implements_market_calendar_protocol() -> None:
    """USMarketCalendar must structurally satisfy MarketCalendarProtocol."""
    cal = USMarketCalendar()
    assert isinstance(cal, MarketCalendarProtocol)
    assert NY_TZ.key == "America/New_York"


def test_golden_calendar_2024_10_31_to_2024_11_29() -> None:
    """Verify all §6.12 golden regression calendar dates, DST transitions, and T+1 rules."""
    cal = USMarketCalendar()

    # 2024-10-31: EDT (UTC-4), regular close 16:00
    close_oct31 = cal.market_close_et(date(2024, 10, 31))
    assert close_oct31 == datetime(2024, 10, 31, 16, 0, tzinfo=NY_TZ)
    assert close_oct31.utcoffset() == timedelta(hours=-4)
    assert cal.is_early_close(date(2024, 10, 31)) is False

    # 2024-11-01: EDT (UTC-4), 09:30 open / 16:00 close
    open_nov01 = cal.market_open_et(date(2024, 11, 1))
    close_nov01 = cal.market_close_et(date(2024, 11, 1))
    assert open_nov01 == datetime(2024, 11, 1, 9, 30, tzinfo=NY_TZ)
    assert close_nov01 == datetime(2024, 11, 1, 16, 0, tzinfo=NY_TZ)
    assert open_nov01.utcoffset() == timedelta(hours=-4)

    # 2024-11-04: EST (UTC-5) after DST ends on Sunday 2024-11-03
    close_nov04 = cal.market_close_et(date(2024, 11, 4))
    assert close_nov04 == datetime(2024, 11, 4, 16, 0, tzinfo=NY_TZ)
    assert close_nov04.utcoffset() == timedelta(hours=-5)

    # 2024-11-11: Veterans Day — market OPEN for trading, Fed/DTCC CLOSED for settlement
    assert cal.is_trading_day(date(2024, 11, 11)) is True
    assert cal.is_settlement_day(date(2024, 11, 11)) is False
    assert cal.settlement_date(date(2024, 11, 8), t_plus=1) == date(2024, 11, 12)
    assert cal.ex_dividend_date(date(2024, 11, 11), t_plus=1) == date(2024, 11, 8)

    # 2024-11-28: Thanksgiving Day — closed
    assert cal.is_trading_day(date(2024, 11, 28)) is False
    assert cal.is_settlement_day(date(2024, 11, 28)) is False
    assert cal.is_early_close(date(2024, 11, 28)) is False

    # 2024-11-29: Black Friday — early close 13:00 EST
    assert cal.is_trading_day(date(2024, 11, 29)) is True
    assert cal.is_settlement_day(date(2024, 11, 29)) is True
    assert cal.is_early_close(date(2024, 11, 29)) is True
    close_nov29 = cal.market_close_et(date(2024, 11, 29))
    assert close_nov29 == datetime(2024, 11, 29, 13, 0, tzinfo=NY_TZ)
    assert close_nov29.utcoffset() == timedelta(hours=-5)

    # Month-end trading days
    assert cal.month_end_trading_day(2024, 10) == date(2024, 10, 31)
    assert cal.month_end_trading_day(2024, 11) == date(2024, 11, 29)
    # November 2024 has 20 trading days (21 weekdays minus Thanksgiving)
    nov_days = cal.trading_days_between(date(2024, 11, 1), date(2024, 11, 29))
    assert len(nov_days) == 20


def test_columbus_day_and_veterans_day_settlement_rules() -> None:
    """Bank-only holidays allow equity trading while skipping settlement."""
    cal = USMarketCalendar()

    # Columbus Day 2024-10-14 (2nd Monday of October)
    assert cal.is_trading_day(date(2024, 10, 14)) is True
    assert cal.is_settlement_day(date(2024, 10, 14)) is False
    assert cal.settlement_date(date(2024, 10, 11), t_plus=1) == date(2024, 10, 15)
    assert cal.settlement_date(date(2024, 10, 14), t_plus=0) == date(2024, 10, 15)

    # Veterans Day on Saturday 2023-11-11: Fed is open Fri 2023-11-10
    assert cal.is_trading_day(date(2023, 11, 10)) is True
    assert cal.is_settlement_day(date(2023, 11, 10)) is True
    assert cal.is_trading_day(date(2023, 11, 11)) is False
    assert cal.is_settlement_day(date(2023, 11, 11)) is False

    # Veterans Day on Sunday 2018-11-11: observed Mon 2018-11-12 is non-settlement
    assert cal.is_trading_day(date(2018, 11, 12)) is True
    assert cal.is_settlement_day(date(2018, 11, 12)) is False


def test_multi_year_holidays_early_closes_and_adhoc_closures() -> None:
    """Verify multi-year NYSE holiday rules, observed dates, early closes, and ad-hoc closures."""
    cal = USMarketCalendar()

    # New Year's Day 2022-01-01 Saturday: NYSE does NOT close Fri 2021-12-31 or Mon 2022-01-03
    assert cal.is_trading_day(date(2021, 12, 31)) is True
    assert cal.is_settlement_day(date(2021, 12, 31)) is True
    assert cal.is_trading_day(date(2022, 1, 1)) is False
    assert cal.is_trading_day(date(2022, 1, 3)) is True

    # New Year's Day 2023-01-01 Sunday -> observed Mon 2023-01-02 closed
    assert cal.is_trading_day(date(2023, 1, 2)) is False
    assert cal.is_settlement_day(date(2023, 1, 2)) is False

    # MLK Day introduced at NYSE in 1998
    assert cal.is_trading_day(date(1997, 1, 20)) is True
    assert cal.is_trading_day(date(1998, 1, 19)) is False

    # Juneteenth 2022-2025 (including 2022-06-20 observed Monday; 2021-06-18 was open)
    assert cal.is_trading_day(date(2021, 6, 18)) is True
    assert cal.is_trading_day(date(2022, 6, 20)) is False
    assert cal.is_trading_day(date(2023, 6, 19)) is False
    assert cal.is_trading_day(date(2024, 6, 19)) is False
    assert cal.is_trading_day(date(2025, 6, 19)) is False

    # Good Friday
    assert cal.is_trading_day(date(2024, 3, 29)) is False
    assert cal.is_trading_day(date(2025, 4, 18)) is False

    # Early closes: July 3 and Dec 24 when Mon-Thu and trading day
    assert cal.is_early_close(date(2024, 7, 3)) is True
    assert cal.market_close_et(date(2024, 7, 3)).time() == EARLY_CLOSE_TIME
    assert cal.is_early_close(date(2024, 12, 24)) is True
    assert cal.market_close_et(date(2024, 12, 24)).time() == EARLY_CLOSE_TIME
    # 2026-07-03 is Friday (observed July 4th full closure, NOT early close)
    assert cal.is_trading_day(date(2026, 7, 3)) is False
    assert cal.is_early_close(date(2026, 7, 3)) is False

    # Historical ad-hoc NYSE closures
    for closed in (
        date(2001, 9, 11),
        date(2001, 9, 14),
        date(2004, 6, 11),
        date(2007, 1, 2),
        date(2012, 10, 29),
        date(2012, 10, 30),
        date(2018, 12, 5),
        date(2025, 1, 9),
    ):
        assert cal.is_trading_day(closed) is False
        assert cal.is_settlement_day(closed) is False
    rec_carter = cal.get_day_record(date(2025, 1, 9))
    assert rec_carter.holiday_note == "National Day of Mourning (Jimmy Carter)"


def test_navigation_and_ex_dividend_rules() -> None:
    """Verify next/previous trading days, range queries, and T+0/T+1/T+2 ex-dividend dates."""
    cal = USMarketCalendar()

    assert cal.next_trading_day(date(2024, 11, 27)) == date(2024, 11, 29)
    assert cal.previous_trading_day(date(2024, 11, 29)) == date(2024, 11, 27)
    assert cal.trading_days_between(date(2024, 11, 5), date(2024, 11, 1)) == ()
    assert cal.month_end_trading_day(2024, 8) == date(2024, 8, 30)  # Aug 31 is Saturday

    # Normal settlement day record_date=2024-11-15 with T+1 -> ex_date=2024-11-15
    assert cal.ex_dividend_date(date(2024, 11, 15), t_plus=1) == date(2024, 11, 15)
    # Non-settlement day record_date=2024-11-11 with T+1 -> ex_date=2024-11-08
    assert cal.ex_dividend_date(date(2024, 11, 11), t_plus=1) == date(2024, 11, 8)
    # T+2 legacy comparison
    assert cal.ex_dividend_date(date(2024, 11, 15), t_plus=2) == date(2024, 11, 14)
    assert cal.ex_dividend_date(date(2024, 11, 11), t_plus=2) == date(2024, 11, 7)
    # T+0 same-day settlement
    assert cal.settlement_date(date(2024, 11, 15), t_plus=0) == date(2024, 11, 15)
    assert cal.ex_dividend_date(date(2024, 11, 11), t_plus=0) == date(2024, 11, 11)


def test_error_handling_for_invalid_inputs() -> None:
    """Validate ValueError on non-trading days, negative t_plus, bad months, and other markets."""
    cal = USMarketCalendar()

    with pytest.raises(ValueError):
        cal.market_open_et(date(2024, 11, 28))
    with pytest.raises(ValueError):
        cal.market_close_et(date(2024, 11, 30))
    with pytest.raises(ValueError):
        cal.settlement_date(date(2024, 11, 1), t_plus=-1)
    with pytest.raises(ValueError):
        cal.ex_dividend_date(date(2024, 11, 1), t_plus=-1)
    with pytest.raises(ValueError):
        cal.month_end_trading_day(2024, 13)
    with pytest.raises(ValueError):
        cal.is_trading_day(date(2024, 11, 1), market="CN")
    with pytest.raises(ValueError):
        cal.is_settlement_day(date(2024, 11, 1), market="CN")
    with pytest.raises(ValueError):
        cal.build_calendar_records(date(2024, 11, 1), date(2024, 11, 2), market="CN")


def test_duckdb_populate_calendar_table_idempotent() -> None:
    """Verify `populate_calendar_table` idempotently populates `calendar_market_settlement`."""
    cal = USMarketCalendar()
    conn = duckdb.connect(":memory:")
    try:
        apply_schema(conn)
        start = date(2024, 10, 31)
        end = date(2024, 11, 29)

        assert populate_calendar_table(conn, cal, end, start) == 0

        written_1 = populate_calendar_table(conn, cal, start, end)
        written_2 = populate_calendar_table(conn, cal, start, end)
        assert written_1 == 30
        assert written_2 == 30

        total = conn.execute("SELECT COUNT(*) FROM calendar_market_settlement").fetchone()
        assert total is not None and total[0] == 30

        rows = conn.execute(
            """
            SELECT trade_date, is_trading_day, is_early_close,
                   regular_open_et, regular_close_et, is_settlement_day, holiday_note
            FROM calendar_market_settlement
            WHERE trade_date IN (
                DATE '2024-11-11',
                DATE '2024-11-28',
                DATE '2024-11-29',
                DATE '2024-11-15'
            )
            ORDER BY trade_date
            """
        ).fetchall()
        by_date = {row[0]: row for row in rows}

        # Veterans Day 2024-11-11
        nov11 = by_date[date(2024, 11, 11)]
        assert nov11[1] is True
        assert nov11[2] is False
        assert nov11[3] == REGULAR_OPEN_TIME
        assert nov11[4] == REGULAR_CLOSE_TIME
        assert nov11[5] is False
        assert nov11[6] is not None

        # Regular day 2024-11-15
        nov15 = by_date[date(2024, 11, 15)]
        assert nov15[1] is True
        assert nov15[2] is False
        assert nov15[3] == REGULAR_OPEN_TIME
        assert nov15[4] == REGULAR_CLOSE_TIME
        assert nov15[5] is True
        assert nov15[6] is None

        # Thanksgiving 2024-11-28
        nov28 = by_date[date(2024, 11, 28)]
        assert nov28[1] is False
        assert nov28[2] is False
        assert nov28[3] is None
        assert nov28[4] is None
        assert nov28[5] is False
        assert nov28[6] == "Thanksgiving Day"

        # Black Friday 2024-11-29
        nov29 = by_date[date(2024, 11, 29)]
        assert nov29[1] is True
        assert nov29[2] is True
        assert nov29[3] == time(9, 30)
        assert nov29[4] == time(13, 0)
        assert nov29[5] is True
        assert nov29[6] == "Day After Thanksgiving (Early Close)"

        # Verify CalendarDayRecord immutability
        rec = cal.get_day_record(date(2024, 11, 29))
        assert isinstance(rec, CalendarDayRecord)
        assert rec.regular_close_et == EARLY_CLOSE_TIME
    finally:
        conn.close()


def test_public_calendar_functions() -> None:
    october_end = month_end_trading_day(2024, 10)
    assert october_end == date(2024, 10, 31)
    assert next_trading_day(october_end) == date(2024, 11, 1)
    assert prev_trading_day(date(2024, 11, 1)) == october_end
    close = get_market_close_datetime(october_end)
    assert close == datetime(2024, 10, 31, 16, tzinfo=NY_TZ)
    assert close.tzinfo == NY_TZ
    assert close.utcoffset() == timedelta(hours=-4)

    veterans_day = date(2024, 11, 11)
    assert is_trading_day(veterans_day) is True
    assert is_settlement_day(veterans_day) is False
    assert prev_settlement_day(veterans_day) == date(2024, 11, 8)
    assert compute_ex_dividend_date(veterans_day) == date(2024, 11, 8)
    assert compute_ex_dividend_date(date(2024, 11, 15)) == date(2024, 11, 15)

    assert is_trading_day(date(2024, 11, 28)) is False
    black_friday = date(2024, 11, 29)
    info = get_market_day(black_friday)
    assert isinstance(info, MarketDayInfo)
    assert info.is_early_close is True
    close = get_market_close_datetime(black_friday)
    assert close == datetime(2024, 11, 29, 13, tzinfo=NY_TZ)
    assert close.tzinfo == NY_TZ
    assert close.utcoffset() == timedelta(hours=-5)


def test_public_calendar_year_and_observance_boundaries() -> None:
    assert next_trading_day(date(2020, 12, 31)) == date(2021, 1, 4)
    assert prev_settlement_day(date(2027, 1, 4)) == date(2026, 12, 31)
    assert month_end_trading_day(2024, 2) == date(2024, 2, 29)
    assert is_trading_day(date(2021, 6, 18)) is True
    assert is_trading_day(date(2022, 6, 20)) is False
    assert is_trading_day(date(2027, 6, 18)) is False
    assert is_trading_day(date(2027, 7, 5)) is False
    assert get_market_day(date(2027, 11, 26)).regular_close_et == time(13)
    assert is_settlement_day(date(2023, 11, 10)) is True
    assert is_settlement_day(date(2018, 11, 12)) is False


def test_ex_dividend_date_settlement_cutover() -> None:
    assert compute_ex_dividend_date(date(2024, 5, 28)) == date(2024, 5, 28)
    assert compute_ex_dividend_date(date(2024, 5, 27)) == date(2024, 5, 23)
    assert compute_ex_dividend_date(date(2024, 5, 24)) == date(2024, 5, 23)
    assert compute_ex_dividend_date(date(2024, 11, 16)) == date(2024, 11, 15)
    assert compute_ex_dividend_date(date(2024, 11, 15), date(2024, 11, 16)) == date(2024, 11, 14)
