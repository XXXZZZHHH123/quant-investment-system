"""Report visible V00 input coverage from a read-only L02 DuckDB."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from qis.backtest.contracts import BacktestConfig
from qis.backtest.v00_preflight import check_v00_inputs
from qis.data.store import DuckDBPitStore


def _check_output_path(output: Path, config: Path, database: Path) -> None:
    resolved = database.resolve()
    inputs = (
        config,
        database,
        database.with_name(database.name + ".wal"),
        resolved.with_name(resolved.name + ".wal"),
    )
    for protected in inputs:
        if output.resolve() == protected.resolve() or (
            output.exists() and protected.exists() and output.samefile(protected)
        ):
            raise ValueError("--output-json must not overwrite an input file or its DuckDB WAL.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", required=True, type=date.fromisoformat)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--data-path", required=True, type=Path)
    parser.add_argument("--output-json", type=Path, help="Write UTF-8 JSON instead of stdout.")
    args = parser.parse_args(argv)

    try:
        if args.output_json is not None:
            _check_output_path(args.output_json, args.config, args.data_path)
        if not args.data_path.is_file():
            raise ValueError(f"DuckDB input file does not exist: {args.data_path}")
        config = BacktestConfig.from_yaml(args.config)
        with DuckDBPitStore(args.data_path, read_only=True) as store:
            report = check_v00_inputs(store, args.trade_date, config)
        rendered = json.dumps(report, ensure_ascii=False, indent=2, default=str)
        if args.output_json is None:
            print(rendered)
        else:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_text(rendered + "\n", encoding="utf-8", newline="\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
