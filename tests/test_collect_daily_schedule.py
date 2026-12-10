"""Clock and source selection checks for the forward and late CLI phases."""

from __future__ import annotations

from datetime import datetime, tzinfo
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

import pytest

from qis.data.collector import SourceConfig, load_collector_config

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs" / "collector_us_free.yaml"


@pytest.fixture
def cli() -> ModuleType:
    spec = spec_from_file_location("collect_daily_cli", ROOT / "scripts" / "collect_daily.py")
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _set_clock(cli: ModuleType, monkeypatch: pytest.MonkeyPatch, instant: str) -> None:
    fixed = datetime.fromisoformat(instant)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return fixed.astimezone(tz)

    monkeypatch.setattr(cli, "datetime", FixedDatetime)


@pytest.mark.parametrize(
    ("instant", "target"),
    [("2026-07-10T23:05:00Z", "2026-07-10"), ("2026-12-04T23:05:00Z", "2026-12-04")],
)
def test_forward_tries_all_configured_sources_inside_the_et_window(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    instant: str,
    target: str,
) -> None:
    _set_clock(cli, monkeypatch, instant)
    assert cli.main(["--config", str(CONFIG), "--phase", "forward", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert f"phase=forward | trade_date={target}" in output
    for source in load_collector_config(CONFIG).enabled_sources():
        assert f"  - {source.source_id}:" in output


@pytest.mark.parametrize(
    ("instant", "status", "notice"),
    [
        ("2026-12-04T22:59:59Z", 1, "Forward window missed"),
        ("2026-12-05T00:30:01Z", 1, "Forward window missed"),
        ("2026-12-25T23:05:00Z", 0, "status=skipped_non_trading_day"),
    ],
)
def test_forward_skips_holidays_and_fails_outside_the_window(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    instant: str,
    status: int,
    notice: str,
) -> None:
    _set_clock(cli, monkeypatch, instant)
    assert cli.main(["--config", str(CONFIG), "--phase", "forward", "--dry-run"]) == status
    captured = capsys.readouterr()
    assert notice in (captured.out if status == 0 else captured.err)


def test_scheduled_forward_distinguishes_window_miss_from_other_errors(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unexpected_collector(*args: object, **kwargs: object) -> None:
        pytest.fail("An out-of-window scheduled attempt must not start collection.")

    monkeypatch.setattr(cli, "DailyCollector", unexpected_collector)
    _set_clock(cli, monkeypatch, "2026-12-09T07:33:12Z")
    args = ["--config", str(CONFIG), "--phase", "forward", "--scheduled-forward"]
    assert cli.main(args) == 75
    assert "Forward window missed" in capsys.readouterr().err
    assert cli.main([*args, "--trade-date", "2026-12-08"]) == 1
    assert "must target today's New York date" in capsys.readouterr().err

    _set_clock(cli, monkeypatch, "2026-12-09T23:30:00Z")
    assert cli.main([*args, "--dry-run"]) == 0
    assert "trade_date=2026-12-09" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("instant", "target"),
    [
        ("2026-07-11T03:20:00Z", "2026-07-10"),
        ("2026-12-05T03:20:00Z", "2026-12-04"),
        ("2026-12-05T05:30:00Z", "2026-12-04"),
    ],
)
def test_late_retains_the_trade_date_and_does_not_fetch_live_directories(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    instant: str,
    target: str,
) -> None:
    _set_clock(cli, monkeypatch, instant)
    assert cli.main(["--config", str(CONFIG), "--phase", "late", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert f"phase=late | trade_date={target}" in output
    assert "  - sec_edgar_daily_index:" in output
    assert "  - cta_eodsum:" in output
    assert output.count("  - ") == 2
    date_key = target.replace("-", "")
    assert f"master.{date_key}.idx" in output
    assert f"CTA.Summary.EODSUM.{date_key}.csv" in output


@pytest.mark.parametrize(
    ("instant", "target"),
    [
        ("2026-12-09T16:46:31Z", "2026-12-08"),
        ("2026-12-10T03:19:59Z", "2026-12-08"),
        ("2026-12-10T03:20:00Z", "2026-12-09"),
        ("2026-07-11T03:20:00Z", "2026-07-10"),
        ("2026-12-13T19:00:00Z", "2026-12-11"),
    ],
)
def test_scheduled_late_targets_latest_elapsed_weekday_slot(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    instant: str,
    target: str,
) -> None:
    _set_clock(cli, monkeypatch, instant)
    args = [
        "--config",
        str(CONFIG),
        "--phase",
        "late",
        "--scheduled-late-utc",
        "03:20",
        "--dry-run",
    ]
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert f"phase=late | trade_date={target}" in output
    date_key = target.replace("-", "")
    expected_index = (
        f"index.{date_key}.json" if target >= "2026-12-07" else f"master.{date_key}.idx"
    )
    assert expected_index in output


def test_scheduled_late_skips_the_target_holiday(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_clock(cli, monkeypatch, "2026-12-26T16:46:31Z")
    assert cli.main(
        ["--config", str(CONFIG), "--phase", "late", "--scheduled-late-utc", "03:20", "--dry-run"]
    ) == 0
    assert "trade_date=2026-12-25 status=skipped_non_trading_day" in capsys.readouterr().out


def test_late_requires_the_target_cutoff_and_checks_source_configuration(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_clock(cli, monkeypatch, "2026-12-05T01:00:00Z")
    args = [
        "--config",
        str(CONFIG),
        "--phase",
        "late",
        "--trade-date",
        "2026-12-04",
        "--dry-run",
    ]
    assert cli.main(args) == 1
    assert "requires the cutoff to have passed" in capsys.readouterr().err

    _set_clock(cli, monkeypatch, "2026-12-08T18:00:00Z")
    late = ["--config", str(CONFIG), "--phase", "late", "--dry-run"]
    assert cli.main(late) == 1
    assert "Pass --trade-date" in capsys.readouterr().err
    assert cli.main([*late, "--trade-date", "2026-12-07"]) == 0
    assert "trade_date=2026-12-07" in capsys.readouterr().out

    config = load_collector_config(CONFIG)
    assert config.sources["sec_edgar_daily_index"].check_cutoff
    assert config.sources["cta_eodsum"].check_cutoff
    current_directory = config.sources["nasdaq_listed"].model_dump()
    with pytest.raises(ValueError, match="require a dated URL"):
        SourceConfig.model_validate(
            {**current_directory, "late_backfill": True, "check_cutoff": True}
        )
