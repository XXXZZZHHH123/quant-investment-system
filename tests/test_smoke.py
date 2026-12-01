"""Smoke tests for QIS package structure and cross-platform timezone support."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import qis
from qis import backtest, calendar, data, factors, strategies, universe
from qis.data import adapters
from qis.strategies import s01_value


def test_package_imports() -> None:
    """Verify all core Stage 4 package modules are importable."""
    assert qis.__version__ == "0.1.0"
    assert calendar is not None
    assert data is not None
    assert adapters is not None
    assert universe is not None
    assert factors is not None
    assert strategies is not None
    assert s01_value is not None
    assert backtest is not None


def test_america_new_york_timezone_available() -> None:
    """Verify ZoneInfo('America/New_York') works across macOS, Linux, and Windows (via tzdata)."""
    ny_tz = ZoneInfo("America/New_York")
    dt = datetime(2024, 10, 31, 16, 0, tzinfo=ny_tz)
    assert dt.tzname() == "EDT"
    assert dt.utcoffset() is not None
    assert dt.utcoffset().total_seconds() == -4 * 3600
