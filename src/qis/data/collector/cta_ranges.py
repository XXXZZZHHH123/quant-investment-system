"""Verified byte-range extraction of complete symbol blocks from sorted CTA archives."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import sleep

import httpx

_HEADER_BYTES = 4096
_WINDOW_BYTES = 384 * 1024
_MAX_PROBES = 14


@dataclass(frozen=True)
class _Archive:
    size: int
    last_modified: str
    etag: str | None


def _read_range(
    client: httpx.Client,
    url: str,
    start: int,
    end: int,
    throttle: Callable[[], None],
) -> tuple[bytes, _Archive]:
    throttle()
    # Never read a full response when the upstream ignores the range request.
    with client.stream(
        "GET", url, headers={"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    ) as response:
        response.raise_for_status()
        if response.status_code != 206:
            raise ValueError("CTA server did not honor the byte range.")
        try:
            coordinates = response.headers["Content-Range"]
            last_modified = response.headers["Last-Modified"]
            observed, total = coordinates.removeprefix("bytes ").split("/")
            first, last = map(int, observed.split("-"))
            archive = _Archive(int(total), last_modified, response.headers.get("ETag"))
        except (KeyError, ValueError) as error:
            raise ValueError("Missing or invalid CTA byte range metadata.") from error
        expected_end = min(end, archive.size - 1)
        if (
            first != start
            or last != expected_end
            or response.headers.get("Content-Encoding", "identity") != "identity"
        ):
            raise ValueError("CTA response has unexpected offsets or encoding.")
        content = response.read()
        if len(content) != last - first + 1:
            raise ValueError("CTA byte range was truncated.")
        return content, archive


def _segment(
    client: httpx.Client,
    url: str,
    start: int,
    end: int,
    throttle: Callable[[], None],
) -> tuple[bytes, _Archive]:
    for attempt in range(4):
        delay = 2**attempt
        try:
            return _read_range(client, url, start, end, throttle)
        except httpx.HTTPStatusError as error:
            if attempt == 3 or error.response.status_code not in {429, 502, 503, 504}:
                raise
            retry_after = error.response.headers.get("Retry-After")
            if retry_after:
                try:
                    response_delay = (
                        float(retry_after)
                        if retry_after.isdigit()
                        else (
                            parsedate_to_datetime(retry_after) - datetime.now(UTC)
                        ).total_seconds()
                    )
                except (TypeError, ValueError):
                    response_delay = 0
                if response_delay > 30:
                    raise
                delay = max(delay, int(response_delay) + 1)
        except httpx.RequestError:
            if attempt == 3:
                raise
        sleep(delay)
    raise AssertionError("Unreachable retry state.")


def _symbol(row: bytes) -> bytes | None:
    fields = row.split(b",", 4)
    if len(fields) != 5 or fields[0] not in (
        b"ConsolidatedEODSummary",
        b"ParticipantEODSummary",
        b"FractionalConsolidatedEODSummary",
        b"FractionalParticipantEODSummary",
    ):
        return None
    return fields[3]


def _symbol_block(
    client: httpx.Client,
    url: str,
    target: bytes,
    hint: float,
    archive: _Archive,
    throttle: Callable[[], None],
) -> tuple[list[bytes], tuple[int, int]]:
    lower = 0
    upper = archive.size - 1
    midpoint = int(hint * upper)
    for _ in range(_MAX_PROBES):
        start = max(0, min(midpoint - _WINDOW_BYTES // 2, archive.size - _WINDOW_BYTES))
        end = min(start + _WINDOW_BYTES - 1, archive.size - 1)
        data, observed = _segment(client, url, start, end, throttle)
        if observed != archive:
            raise ValueError("CTA archive changed during excerpt collection.")
        lines = data.split(b"\n")[1:-1]  # Discard possibly truncated leading/trailing lines.
        indexed = [(symbol, line) for line in lines if (symbol := _symbol(line)) is not None]
        symbols = [symbol for symbol, _ in indexed]
        if not symbols or symbols != sorted(symbols):
            raise ValueError("CTA symbol order cannot be verified inside the excerpt.")
        if symbols[0] < target < symbols[-1]:
            for_symbol = [line for symbol, line in indexed if symbol == target]
            if not for_symbol:
                raise ValueError("The symbol is absent inside the verified CTA excerpt.")
            return for_symbol, (start, end)
        if target <= symbols[0]:
            upper = min(upper, start + _WINDOW_BYTES // 4)
        else:
            lower = max(lower, end - _WINDOW_BYTES // 4)
        if upper <= lower or (lower + upper) // 2 == midpoint:
            break
        midpoint = (lower + upper) // 2
    raise ValueError("The CTA excerpt could not bracket the full symbol block.")


def extract_participants(
    client: httpx.Client,
    url: str,
    symbol_offsets: Mapping[str, float],
    throttle: Callable[[], None],
) -> tuple[bytes, int, tuple[tuple[int, int], ...], str]:
    """Extract a small, source-verifiable CSV or fail closed to the full file path."""
    head, archive = _segment(client, url, 0, _HEADER_BYTES - 1, throttle)
    banner, header, *_ = head.split(b"\n")
    if not header.startswith(b"Msg Cat/Type,TransTime,SeqNum,Symbol,"):
        raise ValueError("CTA archive layout differs from the verified layout.")
    picked = [banner, header]
    ranges = [(0, min(_HEADER_BYTES, archive.size) - 1)]
    for ticker, hint in sorted(symbol_offsets.items()):
        rows, bounds = _symbol_block(client, url, ticker.encode("ascii"), hint, archive, throttle)
        picked.extend(rows)
        ranges.append(bounds)
    return b"\n".join(picked) + b"\n", archive.size, tuple(ranges), archive.last_modified
