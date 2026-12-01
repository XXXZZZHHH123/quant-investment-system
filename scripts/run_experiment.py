"""Cross-platform placeholder entrypoint to run a QIS strategy experiment."""

from __future__ import annotations

import argparse
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a QIS backtest experiment.")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/s01_v01_baseline.yaml"),
        help="Path to strategy experiment YAML configuration.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    print(f"[run_experiment] Placeholder entrypoint. Config: {args.config}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
