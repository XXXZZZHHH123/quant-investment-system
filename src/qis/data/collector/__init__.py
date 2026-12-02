"""Free-tier forward daily data collector package (Stage 4 Track 1)."""

from qis.data.collector.config import (
    CollectorConfig,
    CollectorSettings,
    ParserType,
    SourceConfig,
    StorageConfig,
    load_collector_config,
)
from qis.data.collector.manifest import (
    MANIFEST_ARROW_SCHEMA,
    REQUIRED_MANIFEST_COLUMNS,
    ManifestRecord,
    ValidationStatus,
    append_manifest_records,
    read_manifest,
    records_to_arrow_table,
)
from qis.data.collector.parsers import ParseResult, validate_and_count_rows
from qis.data.collector.runner import (
    CollectionSummary,
    DailyCollector,
    compute_sha256,
    load_dotenv_file,
    parse_http_last_modified,
)

__all__ = [
    "MANIFEST_ARROW_SCHEMA",
    "REQUIRED_MANIFEST_COLUMNS",
    "CollectionSummary",
    "CollectorConfig",
    "CollectorSettings",
    "DailyCollector",
    "ManifestRecord",
    "ParseResult",
    "ParserType",
    "SourceConfig",
    "StorageConfig",
    "ValidationStatus",
    "append_manifest_records",
    "compute_sha256",
    "load_collector_config",
    "load_dotenv_file",
    "parse_http_last_modified",
    "read_manifest",
    "records_to_arrow_table",
    "validate_and_count_rows",
]
