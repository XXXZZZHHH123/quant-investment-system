"""Immutable append-only ingest_manifest.parquet schema and persistence helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, Field, field_validator


class ValidationStatus(StrEnum):
    """Explicit validation outcomes for each ingested raw artifact."""

    OK = "ok"
    NEEDS_NEXT_DAY_REVIEW = "needs_next_day_review"
    SKIPPED_EXISTING = "skipped_existing"
    HTTP_ERROR = "http_error"
    NETWORK_ERROR = "network_error"
    MISSING_CREDENTIALS = "missing_credentials"
    EMPTY_PAYLOAD = "empty_payload"
    PARSE_ERROR = "parse_error"

    @property
    def is_hard_error(self) -> bool:
        return self in {
            ValidationStatus.HTTP_ERROR,
            ValidationStatus.NETWORK_ERROR,
            ValidationStatus.MISSING_CREDENTIALS,
            ValidationStatus.EMPTY_PAYLOAD,
            ValidationStatus.PARSE_ERROR,
        }


MANIFEST_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        pa.field("run_id", pa.string(), nullable=False),
        pa.field("source_id", pa.string(), nullable=False),
        pa.field("trade_date", pa.date32(), nullable=False),
        pa.field("url", pa.string(), nullable=False),
        pa.field("http_status", pa.int32(), nullable=True),
        pa.field("http_last_modified", pa.timestamp("us", tz="UTC"), nullable=True),
        pa.field("ingested_at_utc", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("byte_size", pa.int64(), nullable=False),
        pa.field("sha256", pa.string(), nullable=False),
        pa.field("row_count", pa.int64(), nullable=True),
        pa.field("validation_status", pa.string(), nullable=False),
        pa.field("raw_path", pa.string(), nullable=True),
        pa.field("notes", pa.string(), nullable=True),
    ]
)

REQUIRED_MANIFEST_COLUMNS: tuple[str, ...] = (
    "run_id",
    "source_id",
    "trade_date",
    "url",
    "http_status",
    "http_last_modified",
    "ingested_at_utc",
    "byte_size",
    "sha256",
    "row_count",
    "validation_status",
)


class ManifestRecord(BaseModel):
    """Single immutable audit row for data/curated/ingest_manifest.parquet."""

    model_config = ConfigDict(frozen=True)

    run_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    trade_date: date
    url: str = Field(min_length=1)
    http_status: int | None = None
    http_last_modified: datetime | None = None
    ingested_at_utc: datetime
    byte_size: int = Field(ge=0)
    sha256: str
    row_count: int | None = Field(default=None, ge=0)
    validation_status: ValidationStatus
    raw_path: str | None = None
    notes: str | None = None

    @field_validator("ingested_at_utc")
    @classmethod
    def _ensure_ingested_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("ingested_at_utc must be timezone-aware")
        return value.astimezone(UTC)

    @field_validator("http_last_modified")
    @classmethod
    def _ensure_last_modified_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("http_last_modified must be timezone-aware when present")
        return value.astimezone(UTC)

    def to_arrow_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "source_id": self.source_id,
            "trade_date": self.trade_date,
            "url": self.url,
            "http_status": self.http_status,
            "http_last_modified": self.http_last_modified,
            "ingested_at_utc": self.ingested_at_utc,
            "byte_size": self.byte_size,
            "sha256": self.sha256,
            "row_count": self.row_count,
            "validation_status": self.validation_status.value,
            "raw_path": self.raw_path,
            "notes": self.notes,
        }


def records_to_arrow_table(records: Sequence[ManifestRecord]) -> pa.Table:
    """Convert manifest records into a strongly-typed PyArrow Table."""
    columns: dict[str, list[Any]] = {field.name: [] for field in MANIFEST_ARROW_SCHEMA}
    for record in records:
        row = record.to_arrow_dict()
        for col_name, col_values in columns.items():
            col_values.append(row[col_name])
    return pa.table(columns, schema=MANIFEST_ARROW_SCHEMA)


def append_manifest_records(
    manifest_path: Path,
    records: Sequence[ManifestRecord],
) -> pa.Table:
    """Append immutable records to ingest_manifest.parquet atomically."""
    if not records:
        if manifest_path.exists():
            return read_manifest(manifest_path)
        return records_to_arrow_table([])

    new_table = records_to_arrow_table(records)
    if manifest_path.exists():
        existing_table = pq.read_table(manifest_path)
        combined = pa.concat_tables(
            [existing_table.cast(MANIFEST_ARROW_SCHEMA), new_table]
        )
    else:
        combined = new_table

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = manifest_path.with_suffix(f"{manifest_path.suffix}.tmp")
    pq.write_table(combined, tmp_path, compression="zstd")
    tmp_path.replace(manifest_path)
    return combined


def read_manifest(manifest_path: Path) -> pa.Table:
    """Read ingest_manifest.parquet as a PyArrow Table."""
    return pq.read_table(manifest_path)
