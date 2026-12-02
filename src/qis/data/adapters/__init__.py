"""L02: External data source adapters (SEC EDGAR, Nasdaq, NYSE CTA, golden fixture)."""

from qis.data.adapters.golden_fixture import load_golden_fixture_into_store
from qis.data.adapters.us_free_raw import IngestSummary, ingest_free_raw_day

__all__ = [
    "IngestSummary",
    "ingest_free_raw_day",
    "load_golden_fixture_into_store",
]
