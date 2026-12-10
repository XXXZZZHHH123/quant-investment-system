"""Offline coverage of the CTA participant liquidity evidence report."""

from __future__ import annotations

import gzip
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import yaml

from qis.data.collector.research_sources import SourceArtifact, artifact_paths

ROOT = Path(__file__).resolve().parents[1]
HEADER = (
    "Msg Cat/Type,Symbol,partiId,TransTime,SeqNum,openPrice,highPrice,lowPrice,"
    "lastClosePrice,totalVolume,prevClosePriceDate"
)


def test_cta_liquidity_window_uses_only_verified_same_session_participant_last(
    tmp_path: Path,
) -> None:
    config = tmp_path / "liquidity.yaml"
    cache = tmp_path / "cache"
    output = tmp_path / "report.json"
    config.write_text(
        yaml.safe_dump(
            {
                "config_version": "test_liquidity_v1",
                "end_date": "2024-10-31",
                "window_sessions": 2,
                "bar_seal_et": "20:00:00",
                "securities": [
                    {
                        "symbol": symbol,
                        "cik": "0000067887",
                        "legal_name": "Moog Inc.",
                        "exchange_mic": "XNYS",
                        "cta_participant": "NYSE",
                        "net_income_tag": "NetIncomeLoss",
                    }
                    for symbol in ("MOG.A", "MOG.B")
                ],
            }
        ),
        encoding="utf-8",
    )

    def write_archive(day: str, banner: str, lines: list[str]) -> Path:
        payload, receipt = artifact_paths(cache, "cta", day)
        payload.parent.mkdir(parents=True, exist_ok=True)
        content = ("\n".join([banner, HEADER, *lines]) + "\n").encode("utf-8")
        payload.write_bytes(gzip.compress(content, mtime=0))
        archive_name = f"CTA.Summary.EODSUM.{day.replace('-', '')}.csv"
        artifact = SourceArtifact(
            source="cta",
            key=day,
            url=f"https://ftp.nyse.com/cts_summary_files/{archive_name}",
            ingested_at=datetime(2024, 11, 1, 3, tzinfo=UTC),
            status="ok",
            http_status=200,
            sha256=hashlib.sha256(content).hexdigest(),
            byte_count=len(content),
        )
        receipt.write_text(artifact.model_dump_json(), encoding="utf-8")
        return receipt

    first_receipt = write_archive(
        "2024-10-30",
        "Wed Oct 30 21:37:01 EDT 2024 prod",
        [
            "ParticipantEODSummary,MOG.A,NYSE,_18:40:00.000,_1,10,11,9,10,10,_",
            "ParticipantEODSummary,MOG.B,NYSE,_18:40:00.000,_2,20,23,19,21.25,4,_",
        ],
    )
    write_archive(
        "2024-10-31",
        "Thu Oct 31 21:37:01 EDT 2024 prod",
        [
            "ParticipantEODSummary,MOG.A,NYSE,_18:40:00.000,_1,10,13,9,12.50,20,_",
            "ParticipantEODSummary,MOG.B,NYSE,_17:05:00.000,_2,22,23,21,22,5,_",
            "ParticipantEODSummary,MOG.B,NYSE,_19:59:00.000,_3,22,23,21,21.25,7,_10/25/2024",
            "ParticipantEODSummary,MOG.B,ARCA,_19:59:10.000,_4,24,25,23,24,25,_",
            "ParticipantEODSummary,MOG.B,NYSE,_20:04:00.000,_5,25,31,19,30,33,_",
        ],
    )

    def run_report() -> dict:
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "check_cta_liquidity_window.py"),
                "--config",
                str(config),
                "--cache-dir",
                str(cache),
                "--output-json",
                str(output),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(output.read_text(encoding="utf-8"))

    report = run_report()
    first, second = report["sessions"]
    assert [first["trade_date"], second["trade_date"]] == ["2024-10-30", "2024-10-31"]
    assert first["archive_status"] == second["archive_status"] == "ok"
    second_by_symbol = {row["symbol"]: row for row in second["classes"]}
    valid = second_by_symbol["MOG.A"]
    assert valid["status"] == "ok"
    assert Decimal(str(valid["participant_value_proxy_usd"])) == Decimal("250")
    carried = second_by_symbol["MOG.B"]
    assert carried["status"] == "carried_previous_close"
    assert carried["participant_volume"] == 7
    assert Decimal(str(carried["reported_last"])) == Decimal("21.25")
    assert carried["previous_close_date"] == "10/25/2024"
    assert carried["same_session_last"] is None
    assert carried["participant_value_proxy_usd"] is None

    symbols = {row["symbol"]: row for row in report["symbols"]}
    assert symbols["MOG.A"]["complete_sessions"] == 2
    assert Decimal(str(symbols["MOG.A"]["average_participant_value_proxy_usd"])) == Decimal("175")
    assert symbols["MOG.B"]["complete_sessions"] == 1
    assert symbols["MOG.B"]["average_participant_value_proxy_usd"] is None
    assert symbols["MOG.B"]["status_counts"]["carried_previous_close"] == 1

    receipt = SourceArtifact.model_validate_json(first_receipt.read_text(encoding="utf-8"))
    first_receipt.write_text(
        receipt.model_copy(update={"sha256": "0" * 64}).model_dump_json(), encoding="utf-8"
    )
    tampered = run_report()["sessions"][0]
    assert tampered["archive_status"] == "archive_hash_mismatch"
    assert {row["status"] for row in tampered["classes"]} == {"archive_hash_mismatch"}
    assert all(row["participant_value_proxy_usd"] is None for row in tampered["classes"])
