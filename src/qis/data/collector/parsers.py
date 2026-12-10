"""Payload validators and row counters for free-tier US market data sources.

Follows QIS Rule 4 (Missing-Value Honesty): never silently zero-fills malformed
or unparseable payloads; returns explicit ParseResult with row_count=None on failure.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass

from qis.data.collector.config import ParserType


@dataclass(frozen=True)
class ParseResult:
    """Outcome of lightweight structural validation on raw response bytes."""

    ok: bool
    row_count: int | None
    note: str | None = None


def validate_and_count_rows(parser: ParserType, payload: bytes) -> ParseResult:
    """Validate raw payload structure and return honest data row count."""
    if not payload or not payload.strip():
        return ParseResult(ok=False, row_count=None, note="empty payload")

    if parser == "nasdaq_pipe_footer":
        return _parse_nasdaq_pipe_footer(payload)
    if parser == "sec_master_idx":
        return _parse_sec_master_idx(payload)
    if parser == "sec_daily_index_json":
        return _parse_sec_daily_index_json(payload)
    if parser == "sec_tickers_json":
        return _parse_sec_tickers_json(payload)
    if parser == "finra_pipe":
        return _parse_finra_pipe(payload)
    return _parse_cta_csv(payload)


def _decode_text(payload: bytes) -> str:
    return payload.decode("utf-8", errors="replace")


def _parse_nasdaq_pipe_footer(payload: bytes) -> ParseResult:
    lines = [line.strip() for line in _decode_text(payload).splitlines() if line.strip()]
    if len(lines) < 2 or "|" not in lines[0]:
        return ParseResult(
            ok=False,
            row_count=None,
            note="missing pipe-delimited header in Nasdaq directory file",
        )

    note: str | None = None
    body_lines = lines[1:]
    if body_lines and body_lines[-1].startswith("File Creation Time:"):
        note = body_lines[-1]
        body_lines = body_lines[:-1]

    data_rows = sum(1 for line in body_lines if "|" in line)
    return ParseResult(ok=True, row_count=data_rows, note=note)


def _parse_sec_master_idx(payload: bytes) -> ParseResult:
    lines = _decode_text(payload).splitlines()
    separator_idx: int | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("---") and set(stripped) == {"-"}:
            separator_idx = idx
            break

    if separator_idx is None:
        return ParseResult(
            ok=False,
            row_count=None,
            note="missing header separator in SEC EDGAR master.idx",
        )

    data_rows = sum(
        1
        for line in lines[separator_idx + 1 :]
        if line.strip() and line.count("|") >= 4
    )
    return ParseResult(ok=True, row_count=data_rows, note=None)


def _parse_sec_daily_index_json(payload: bytes) -> ParseResult:
    try:
        filings = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return ParseResult(ok=False, row_count=None, note="invalid SEC EDGAR daily index JSON")

    if not isinstance(filings, list):
        return ParseResult(ok=False, row_count=None, note="expected a list of SEC EDGAR filings")

    master_fields = ("cik", "companyName", "formType", "dateFiled", "fileName")
    for index, filing in enumerate(filings, start=1):
        if not isinstance(filing, dict) or not all(
            isinstance(filing.get(field), str) and filing[field].strip() for field in master_fields
        ):
            return ParseResult(
                ok=False, row_count=None, note=f"invalid SEC EDGAR filing at row {index}"
            )
    return ParseResult(ok=True, row_count=len(filings))


def _parse_sec_tickers_json(payload: bytes) -> ParseResult:
    try:
        parsed = json.loads(_decode_text(payload))
    except json.JSONDecodeError as exc:
        return ParseResult(ok=False, row_count=None, note=f"invalid JSON: {exc.msg}")

    if isinstance(parsed, dict) and isinstance(parsed.get("data"), list):
        return ParseResult(ok=True, row_count=len(parsed["data"]), note=None)
    if isinstance(parsed, dict) and all(isinstance(v, dict) for v in parsed.values()):
        return ParseResult(ok=True, row_count=len(parsed), note=None)
    return ParseResult(
        ok=False,
        row_count=None,
        note="unexpected JSON structure for SEC company_tickers_exchange",
    )


def _parse_finra_pipe(payload: bytes) -> ParseResult:
    lines = [line.strip() for line in _decode_text(payload).splitlines() if line.strip()]
    if len(lines) < 2 or "|" not in lines[0]:
        return ParseResult(
            ok=False,
            row_count=None,
            note="missing pipe-delimited header in FINRA CNMS file",
        )

    header = lines[0]
    if "Symbol" not in header:
        return ParseResult(
            ok=False,
            row_count=None,
            note="unexpected header in FINRA CNMS file (missing Symbol column)",
        )

    data_rows = 0
    for line in lines[1:]:
        parts = line.split("|")
        # Exclude trailing footer lines such as total count lines without full columns
        if len(parts) >= 5 and parts[0].isdigit():
            data_rows += 1
    return ParseResult(ok=True, row_count=data_rows, note=None)


def cta_last_is_carried(previous_close_date: str | None) -> bool:
    """Recognize the CTA EOD Summary marker for a carried last price."""
    # The CTS Output Specification (sections 6.7 and 6.8) uses a populated
    # previous-close date when no trade qualified to update the Last Price.
    return bool((previous_close_date or "").strip().strip("_0"))


def _parse_cta_csv(payload: bytes) -> ParseResult:
    text = _decode_text(payload)
    reader = csv.reader(io.StringIO(text))
    note: str | None = None
    header = next(reader, None)

    # Real NYSE CTA EODSUM files start with a single-column timestamp banner line
    # (e.g. "Tue Dec 01 21:26:29 EDT 2026 prod") before the CSV header row.
    if header is not None and len(header) == 1 and header[0].strip():
        note = header[0].strip()
        header = next(reader, None)

    if not header or len(header) < 2:
        return ParseResult(
            ok=False,
            row_count=None,
            note="missing CSV header in CTA EODSUM file",
        )

    row_count = sum(1 for row in reader if any(cell.strip() for cell in row))
    return ParseResult(ok=True, row_count=row_count, note=note)
