"""Collect or replay a versioned restricted US research data sample."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

import httpx

from qis.calendar import USMarketCalendar
from qis.data.adapters.research_sample import import_research_sample, write_coverage
from qis.data.collector.research_sources import ResearchDownloader, ResearchSampleConfig
from qis.data.collector.runner import load_dotenv_file
from qis.data.store import DuckDBPitStore


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("configs/us_research_sample.yaml"))
    parser.add_argument("--raw-dir", type=Path, default=Path("data/raw/us_research_sample"))
    parser.add_argument("--db-path", type=Path, default=Path("data/db/us_research_sample.duckdb"))
    parser.add_argument(
        "--coverage-csv", type=Path, default=Path("data/curated/us_research_sample_coverage.csv")
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    fetch = parser.add_mutually_exclusive_group()
    fetch.add_argument("--offline", action="store_true", help="Import cached downloads only.")
    fetch.add_argument(
        "--refresh-sec", action="store_true", help="Refresh SEC sources and archive prior versions."
    )
    args = parser.parse_args(argv)
    config = ResearchSampleConfig.from_yaml(args.config)
    calendar = USMarketCalendar()

    failed = ()
    if not args.offline:
        env = load_dotenv_file(args.env_file) | os.environ
        user_agent = env.get(config.sec_user_agent_env, "").strip()
        if not user_agent or "@" not in user_agent or "example.com" in user_agent.lower():
            parser.error(
                f"Set {config.sec_user_agent_env} to a real contact before SEC collection."
            )
        limits = httpx.Limits(max_connections=config.cta_workers + 1, max_keepalive_connections=0)
        with httpx.Client(
            timeout=config.timeout_seconds, follow_redirects=True, limits=limits
        ) as client:
            collected = ResearchDownloader(client, args.raw_dir).collect(
                config, calendar, user_agent, refresh_sec=args.refresh_sec
            )
            failed = tuple(record for record in collected if record.status != "ok")

    with DuckDBPitStore(args.db_path) as store:
        rows = import_research_sample(store, calendar, config, args.raw_dir)
    write_coverage(args.coverage_csv, rows)
    for kind in ("source", "bar", "fundamental"):
        count = sum(row.kind == kind for row in rows)
        ready = sum(row.kind == kind and row.status == "ok" for row in rows)
        print(f"{kind}: {ready}/{count} ok")
    print(f"DuckDB {args.db_path}\nCoverage {args.coverage_csv}")
    for record in failed:
        print(f"Fetch failed: {record.source} {record.key} {record.status}")
    return 0 if not failed and all(row.status == "ok" for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
