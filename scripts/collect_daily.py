"""Cross-platform placeholder entrypoint for daily free-tier data collection."""

from __future__ import annotations

import argparse
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run daily QIS data collection.")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/collector_us_free.yaml"),
        help="Path to collector YAML configuration.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    print(f"[collect_daily] Placeholder entrypoint. Config: {args.config}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
