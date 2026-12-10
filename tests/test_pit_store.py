"""Unit and integration tests for L02 `DuckDBPitStore`, `DuckDBDataSnapshot`, and Parquet."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from qis.data import ALL_TABLES, DuckDBDataSnapshot, DuckDBPitStore
from qis.data.adapters.golden_fixture import load_golden_fixture_into_store
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    DataSnapshot,
    FundamentalPitRecord,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "golden_2024_10_11"
NY_TZ = ZoneInfo("America/New_York")


def _golden_store() -> DuckDBPitStore:
    store = DuckDBPitStore(":memory:")
    load_golden_fixture_into_store(store, FIXTURE_DIR)
    return store


def test_snapshot_protocol_conformance_and_tz_normalization() -> None:
    """Verify `DuckDBDataSnapshot` conforms to `DataSnapshot` and normalizes timestamps to NY."""
    with _golden_store() as store:
        utc_as_of = datetime(2024, 11, 30, 14, 0, 0, tzinfo=UTC)
        utc_sealed = datetime(2024, 11, 25, 21, 0, 0, tzinfo=UTC)
        snap = store.snapshot(as_of_et=utc_as_of, sealed_at_et=utc_sealed)

        assert isinstance(snap, DataSnapshot)
        assert isinstance(snap, DuckDBDataSnapshot)
        assert snap.as_of_et.tzinfo == NY_TZ
        assert snap.as_of_et == datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ)
        assert snap.sealed_at_et is not None
        assert snap.sealed_at_et.tzinfo == NY_TZ
        assert snap.sealed_at_et == datetime(2024, 11, 25, 16, 0, 0, tzinfo=NY_TZ)


def test_golden_pit_cutoff_excludes_all_lookahead_traps() -> None:
    """At 2024-10-31 16:00 EDT, only the 4 pre-cutoff fundamental records are returned."""
    cutoff = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)
    with _golden_store() as store:
        snap = store.snapshot(as_of_et=datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ))
        records = snap.get_fundamentals_pit(
            issuer_ids=["ISSUER_AAPL", "ISSUER_MRO"],
            metric_names=["net_income_available_to_common_ttm", "shares_outstanding"],
            as_of_et=cutoff,
        )
        accessions = {rec.accession_no for rec in records}
        assert accessions == {
            "AAPL_TTM_NI_2024Q3",
            "AAPL_SHARES_20240719",
            "MRO_TTM_NI_2024Q2",
            "MRO_SHARES_20240731",
        }
        assert "TRAP_AAPL_8K_20241031_AFTER_CLOSE" not in accessions
        assert "TRAP_AAPL_10K_20241101_PRE_OPEN" not in accessions
        assert "TRAP_MRO_10Q_20241106_AFTER_CLOSE" not in accessions
        assert all(rec.available_at <= cutoff for rec in records)
        assert all(rec.available_at.tzinfo == NY_TZ for rec in records)
        assert all(rec.ingested_at.tzinfo == NY_TZ for rec in records)


def test_sealed_at_et_enforces_hard_ceiling() -> None:
    """`sealed_at_et` caps effective cutoff even if snapshot or query passes a later timestamp."""
    sealed_at = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)
    with _golden_store() as store:
        snap = store.snapshot(
            as_of_et=datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ),
            sealed_at_et=sealed_at,
        )
        later_query = datetime(2024, 11, 15, 16, 0, 0, tzinfo=NY_TZ)
        records = snap.get_fundamentals_pit(
            issuer_ids=["ISSUER_AAPL", "ISSUER_MRO"],
            metric_names=["net_income_available_to_common_ttm", "shares_outstanding"],
            as_of_et=later_query,
        )
        assert len(records) == 4
        assert all(rec.available_at <= sealed_at for rec in records)

        bars = snap.get_daily_bars(
            security_ids=["SEC_AAPL_COM", "SEC_MRO_COM"],
            start_date=date(2024, 10, 31),
            end_date=date(2024, 11, 29),
            as_of_et=later_query,
        )
        assert all(bar.trade_date == date(2024, 10, 31) for bar in bars)


def test_naive_datetime_rejected_on_init_and_all_queries() -> None:
    """Every constructor and query method must reject naive datetimes (including early returns)."""
    naive = datetime(2024, 10, 31, 16, 0, 0)
    aware = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)

    with _golden_store() as store:
        with pytest.raises(ValueError, match="timezone-aware"):
            store.snapshot(as_of_et=naive)
        with pytest.raises(ValueError, match="timezone-aware"):
            store.snapshot(as_of_et=aware, sealed_at_et=naive)

        snap = store.snapshot(as_of_et=aware)
        with pytest.raises(ValueError, match="timezone-aware"):
            snap.get_active_listings(naive)
        with pytest.raises(ValueError, match="timezone-aware"):
            snap.get_issuers([], naive)
        with pytest.raises(ValueError, match="timezone-aware"):
            snap.get_securities([], naive)
        with pytest.raises(ValueError, match="timezone-aware"):
            snap.get_daily_bars([], date(2024, 10, 31), date(2024, 11, 1), naive)
        with pytest.raises(ValueError, match="timezone-aware"):
            snap.get_fundamentals_pit([], [], naive)
        with pytest.raises(ValueError, match="timezone-aware"):
            snap.get_corporate_actions([], date(2024, 10, 31), date(2024, 11, 1), naive)


def test_active_listings_effective_window_and_mro_delisting() -> None:
    """MRO is active on 2024-10-31 and 2024-11-21, and excluded starting 2024-11-22."""
    with _golden_store() as store:
        snap = store.snapshot(as_of_et=datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ))

        listings_1031 = snap.get_active_listings(datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ))
        by_sym_1031 = {rec.symbol: rec for rec in listings_1031}
        assert set(by_sym_1031.keys()) == {"AAPL", "COP", "MRO"}
        assert by_sym_1031["MRO"].effective_to == date(2024, 11, 21)

        listings_1121 = snap.get_active_listings(datetime(2024, 11, 21, 16, 0, 0, tzinfo=NY_TZ))
        assert {rec.symbol for rec in listings_1121} == {"AAPL", "COP", "MRO"}

        listings_1122 = snap.get_active_listings(datetime(2024, 11, 22, 9, 30, 0, tzinfo=NY_TZ))
        assert {rec.symbol for rec in listings_1122} == {"AAPL", "COP"}


def test_dimension_and_corporate_action_revision_handling() -> None:
    """Later `revision_id` overrides earlier revision once its `available_at <= cutoff`."""
    t1 = datetime(2024, 10, 1, 9, 0, 0, tzinfo=NY_TZ)
    t2 = datetime(2024, 10, 15, 9, 0, 0, tzinfo=NY_TZ)

    with DuckDBPitStore(":memory:") as store:
        store.upsert_issuers(
            [
                IssuerRecord(
                    issuer_id="ISSUER_1",
                    legal_name="Old Name Inc.",
                    effective_from=date(2020, 1, 1),
                    available_at=t1,
                    source_id="test",
                    revision_id=1,
                ),
                IssuerRecord(
                    issuer_id="ISSUER_1",
                    legal_name="New Name Corp.",
                    effective_from=date(2020, 1, 1),
                    available_at=t2,
                    source_id="test",
                    revision_id=2,
                ),
            ]
        )
        store.upsert_securities(
            [
                SecurityRecord(
                    security_id="SEC_1",
                    issuer_id="ISSUER_1",
                    security_type="common_stock",
                    is_common_stock=True,
                    effective_from=date(2020, 1, 1),
                    available_at=t1,
                    source_id="test",
                    revision_id=1,
                ),
                SecurityRecord(
                    security_id="SEC_1",
                    issuer_id="ISSUER_1",
                    share_class="A",
                    security_type="common_stock",
                    is_common_stock=True,
                    effective_from=date(2020, 1, 1),
                    available_at=t2,
                    source_id="test",
                    revision_id=2,
                ),
            ]
        )
        store.upsert_listings(
            [
                ListingRecord(
                    listing_id="LIST_1",
                    security_id="SEC_1",
                    exchange_mic="XNYS",
                    symbol="OLD",
                    is_primary_listing=True,
                    trading_status="active",
                    effective_from=date(2020, 1, 1),
                    available_at=t1,
                    source_id="test",
                    revision_id=1,
                ),
                ListingRecord(
                    listing_id="LIST_1",
                    security_id="SEC_1",
                    exchange_mic="XNYS",
                    symbol="NEW",
                    is_primary_listing=True,
                    trading_status="active",
                    effective_from=date(2020, 1, 1),
                    available_at=t2,
                    source_id="test",
                    revision_id=2,
                ),
            ]
        )
        store.upsert_corporate_actions(
            [
                CorporateActionRecord(
                    action_id="DIV_1",
                    revision_id=1,
                    security_id="SEC_1",
                    action_type="cash_dividend",
                    ex_date=date(2024, 11, 8),
                    pay_date=date(2024, 11, 15),
                    cash_amount=Decimal("0.20"),
                    available_at=t1,
                    source_id="test",
                ),
                CorporateActionRecord(
                    action_id="DIV_1",
                    revision_id=2,
                    security_id="SEC_1",
                    action_type="cash_dividend",
                    ex_date=date(2024, 11, 8),
                    pay_date=date(2024, 11, 15),
                    cash_amount=Decimal("0.25"),
                    available_at=t2,
                    source_id="test",
                ),
            ]
        )

        snap = store.snapshot(as_of_et=datetime(2024, 11, 30, 16, 0, 0, tzinfo=NY_TZ))

        # Before t2: revision 1 is visible
        q1 = datetime(2024, 10, 10, 16, 0, 0, tzinfo=NY_TZ)
        assert snap.get_issuers(["ISSUER_1"], q1)[0].legal_name == "Old Name Inc."
        assert snap.get_securities(["SEC_1"], q1)[0].share_class is None
        assert snap.get_active_listings(q1)[0].symbol == "OLD"
        ca1 = snap.get_corporate_actions(["SEC_1"], date(2024, 11, 1), date(2024, 11, 30), q1)
        assert len(ca1) == 1
        assert ca1[0].revision_id == 1
        assert ca1[0].cash_amount == Decimal("0.20")

        # At/after t2: revision 2 overrides revision 1
        q2 = datetime(2024, 10, 15, 9, 0, 0, tzinfo=NY_TZ)
        assert snap.get_issuers(["ISSUER_1"], q2)[0].legal_name == "New Name Corp."
        assert snap.get_securities(["SEC_1"], q2)[0].share_class == "A"
        assert snap.get_active_listings(q2)[0].symbol == "NEW"
        ca2 = snap.get_corporate_actions(["SEC_1"], date(2024, 11, 1), date(2024, 11, 30), q2)
        assert len(ca2) == 1
        assert ca2[0].revision_id == 2
        assert ca2[0].cash_amount == Decimal("0.25")


def test_daily_bars_unadjusted_only_and_decimal_precision() -> None:
    """`get_daily_bars` filters out adjusted bars and preserves exact `Decimal` values."""
    avail = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)
    ingested = datetime(2024, 10, 31, 17, 0, 0, tzinfo=NY_TZ)
    with DuckDBPitStore(":memory:") as store:
        written = store.upsert_daily_bars(
            [
                DailyBarRaw(
                    security_id="SEC_TEST",
                    trade_date=date(2024, 10, 31),
                    source_id="src_a",
                    price_basis="unadjusted",
                    open_raw=Decimal("123.45678901"),
                    close_raw=Decimal("124.98765432"),
                    volume_raw=1_000_000,
                    available_at=avail,
                    ingested_at=ingested,
                ),
                DailyBarRaw(
                    security_id="SEC_TEST",
                    trade_date=date(2024, 10, 31),
                    source_id="src_a",
                    price_basis="split_adjusted",
                    open_raw=Decimal("61.72839450"),
                    close_raw=Decimal("62.49382716"),
                    volume_raw=2_000_000,
                    available_at=avail,
                    ingested_at=ingested,
                ),
            ]
        )
        assert written == 2

        snap = store.snapshot(as_of_et=avail)
        bars = snap.get_daily_bars(
            security_ids=["SEC_TEST"],
            start_date=date(2024, 10, 31),
            end_date=date(2024, 10, 31),
            as_of_et=avail,
        )
        assert len(bars) == 1
        assert bars[0].price_basis == "unadjusted"
        assert isinstance(bars[0].open_raw, Decimal)
        assert isinstance(bars[0].close_raw, Decimal)
        assert bars[0].open_raw == Decimal("123.45678901")
        assert bars[0].close_raw == Decimal("124.98765432")


def test_parquet_roundtrip_and_file_backed_persistence(tmp_path: Path) -> None:
    """Parquet export/import and file-backed DuckDB produce identical deterministic results."""
    snapshot_dir = tmp_path / "parquet_snapshot"
    db_path = tmp_path / "nested" / "pit_store.duckdb"
    as_of = datetime(2024, 11, 29, 13, 0, 0, tzinfo=NY_TZ)

    with DuckDBPitStore(db_path) as source_store:
        load_golden_fixture_into_store(source_store, FIXTURE_DIR)
        exported = source_store.export_parquet(snapshot_dir)
        assert tuple(exported.keys()) == ALL_TABLES
        for table_name, parquet_path in exported.items():
            assert parquet_path == snapshot_dir / f"{table_name}.parquet"
            assert parquet_path.exists()

        src_snap = source_store.snapshot(as_of_et=as_of)
        expected_listings = src_snap.get_active_listings(as_of)
        expected_bars = src_snap.get_daily_bars(
            ["SEC_AAPL_COM", "SEC_MRO_COM", "SEC_COP_COM"],
            date(2024, 10, 31),
            date(2024, 11, 29),
            as_of,
        )
        expected_pit = src_snap.get_fundamentals_pit(
            ["ISSUER_AAPL", "ISSUER_MRO"],
            ["net_income_available_to_common_ttm", "shares_outstanding"],
            as_of,
        )
        expected_ca = src_snap.get_corporate_actions(
            ["SEC_AAPL_COM", "SEC_MRO_COM", "SEC_COP_COM"],
            date(2024, 11, 1),
            date(2024, 12, 15),
            as_of,
        )

    # Re-open file-backed DuckDB to verify persistence
    assert db_path.exists()
    with DuckDBPitStore(db_path) as reopened_store:
        reopened_snap = reopened_store.snapshot(as_of_et=as_of)
        assert reopened_snap.get_active_listings(as_of) == expected_listings
        assert (
            reopened_snap.get_daily_bars(
                ["SEC_AAPL_COM", "SEC_MRO_COM", "SEC_COP_COM"],
                date(2024, 10, 31),
                date(2024, 11, 29),
                as_of,
            )
            == expected_bars
        )

    # Import Parquet into a fresh in-memory store twice (idempotent)
    with DuckDBPitStore(":memory:") as dest_store:
        imported_first = dest_store.import_parquet(snapshot_dir)
        imported_second = dest_store.import_parquet(snapshot_dir)
        assert imported_first == imported_second
        assert set(imported_first.keys()) == set(ALL_TABLES)
        assert imported_first["dim_listing"] == 4
        assert imported_first["fact_fundamental_pit"] == 7
        assert imported_first["fact_corporate_action"] == 4
        assert imported_first["calendar_market_settlement"] == 92

        dest_snap = dest_store.snapshot(as_of_et=as_of)
        assert dest_snap.get_active_listings(as_of) == expected_listings
        assert (
            dest_snap.get_daily_bars(
                ["SEC_AAPL_COM", "SEC_MRO_COM", "SEC_COP_COM"],
                date(2024, 10, 31),
                date(2024, 11, 29),
                as_of,
            )
            == expected_bars
        )
        assert (
            dest_snap.get_fundamentals_pit(
                ["ISSUER_AAPL", "ISSUER_MRO"],
                ["net_income_available_to_common_ttm", "shares_outstanding"],
                as_of,
            )
            == expected_pit
        )
        assert (
            dest_snap.get_corporate_actions(
                ["SEC_AAPL_COM", "SEC_MRO_COM", "SEC_COP_COM"],
                date(2024, 11, 1),
                date(2024, 12, 15),
                as_of,
            )
            == expected_ca
        )


def test_existing_fundamentals_database_migrates_and_keeps_legacy_parquet(tmp_path: Path) -> None:
    db = tmp_path / "legacy.duckdb"
    table = "fact_fundamental_pit"
    with DuckDBPitStore(db) as store:
        load_golden_fixture_into_store(store, FIXTURE_DIR)
        store.conn.execute(
            """
            ALTER TABLE fact_fundamental_pit RENAME TO new_fundamentals;
            CREATE TABLE fact_fundamental_pit (
                issuer_id VARCHAR NOT NULL,
                security_id VARCHAR,
                metric_name VARCHAR NOT NULL,
                period_start DATE NOT NULL,
                period_end DATE NOT NULL,
                accession_no VARCHAR NOT NULL,
                value_numeric DECIMAL(28, 8),
                unit VARCHAR NOT NULL,
                currency VARCHAR,
                fiscal_year INTEGER,
                fiscal_period VARCHAR,
                filing_type VARCHAR NOT NULL,
                filing_date DATE,
                accepted_at TIMESTAMPTZ,
                available_at TIMESTAMPTZ NOT NULL,
                ingested_at TIMESTAMPTZ NOT NULL,
                revision_id INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (issuer_id, metric_name, period_start, period_end, accession_no)
            );
            INSERT INTO fact_fundamental_pit
            SELECT * EXCLUDE (security_scope_key) FROM new_fundamentals;
            UPDATE fact_fundamental_pit
            SET security_id = NULL
            WHERE metric_name = 'net_income_available_to_common_ttm';
            DROP TABLE new_fundamentals;
            """
        )

    cutoff = datetime(2024, 10, 31, 16, 0, tzinfo=NY_TZ)
    issuer_ids = ["ISSUER_AAPL", "ISSUER_MRO"]
    metrics = ["net_income_available_to_common_ttm", "shares_outstanding"]
    legacy_snapshot = tmp_path / "legacy_snapshot"
    with DuckDBPitStore(db, read_only=True) as legacy:
        exported = legacy.export_parquet(legacy_snapshot)[table].read_bytes()
        expected = legacy.snapshot(cutoff).get_fundamentals_pit(issuer_ids, metrics, cutoff)
        assert len(expected) == 4
        assert {record.security_id is None for record in expected} == {True, False}

    for _ in range(2):
        with DuckDBPitStore(db) as migrated:
            actual = migrated.snapshot(cutoff).get_fundamentals_pit(issuer_ids, metrics, cutoff)
            assert actual == expected
            parquet = migrated.export_parquet(tmp_path / "migrated_snapshot")[table]
            assert parquet.read_bytes() == exported
            assert migrated.conn.execute(
                "SELECT COUNT(*) FROM fact_fundamental_pit WHERE security_scope_key IS NOT NULL"
            ).fetchone() == (7,)

    with DuckDBPitStore() as destination:
        assert destination.import_parquet(legacy_snapshot)[table] == 7
        assert destination.import_parquet(legacy_snapshot)[table] == 7
        actual = destination.snapshot(cutoff).get_fundamentals_pit(issuer_ids, metrics, cutoff)
        assert actual == expected


def test_fundamentals_preserve_same_filing_classes_and_cutoffs(tmp_path: Path) -> None:
    table = "fact_fundamental_pit"
    shares_metric = "shares_outstanding"
    income_metric = "net_income_available_to_common_ttm"
    issuer = "ISS_DUAL"
    cutoff = datetime(2024, 8, 9, 9, 30, tzinfo=NY_TZ)
    before = datetime(2024, 8, 9, 9, 29, tzinfo=NY_TZ)
    later = datetime(2024, 8, 12, 9, 30, tzinfo=NY_TZ)
    total = FundamentalPitRecord(
        issuer_id=issuer,
        metric_name=shares_metric,
        period_start=date(2024, 7, 31),
        period_end=date(2024, 7, 31),
        accession_no="filing",
        value_numeric=Decimal("300"),
        unit="shares",
        filing_type="10-Q",
        available_at=cutoff,
        ingested_at=later,
    )
    class_a = total.model_copy(update={"security_id": "SEC_A", "value_numeric": Decimal("100")})
    class_b = total.model_copy(update={"security_id": "SEC_B", "value_numeric": Decimal("200")})
    income = total.model_copy(update={"metric_name": income_metric, "unit": "USD"})
    amended_b = class_b.model_copy(
        update={
            "accession_no": "amendment",
            "available_at": later,
            "filing_type": "10-Q/A",
            "value_numeric": Decimal("250"),
        }
    )
    records = [class_b, total, amended_b, class_a, income]
    snapshot_dir = tmp_path / "forward"
    with DuckDBPitStore() as store:
        store.upsert_fundamentals_pit(records)
        store.upsert_fundamentals_pit(records)
        snapshot = store.snapshot(later)
        args = ([issuer], [shares_metric, income_metric])
        assert snapshot.get_fundamentals_pit(*args, before) == ()
        assert snapshot.get_fundamentals_pit(*args, cutoff) == (income, total, class_a, class_b)
        assert snapshot.get_fundamentals_pit(*args, later) == (
            income,
            total,
            class_a,
            class_b,
            amended_b,
        )
        exported = store.export_parquet(snapshot_dir)[table].read_bytes()

    with DuckDBPitStore() as store:
        store.upsert_fundamentals_pit(list(reversed(records)))
        assert store.export_parquet(tmp_path / "reverse")[table].read_bytes() == exported

    with DuckDBPitStore() as restored:
        assert restored.import_parquet(snapshot_dir)[table] == len(records)
        assert restored.snapshot(later).get_fundamentals_pit(*args, later) == (
            income,
            total,
            class_a,
            class_b,
            amended_b,
        )
