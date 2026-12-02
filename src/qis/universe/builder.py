"""L03 three-tier historical universe builder (`issuer_id`, `security_id`, `listing_id`)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from qis.data.contracts import DataSnapshot, ListingRecord, SecurityRecord
from qis.universe.contracts import UniverseAuditRecord

NY_TZ = ZoneInfo("America/New_York")


@runtime_checkable
class _SupportsGetSecurities(Protocol):
    def get_securities(
        self,
        security_ids: Sequence[str],
        as_of_et: datetime,
    ) -> Sequence[SecurityRecord]: ...


def _ensure_ny_aware(dt: datetime, field_name: str = "as_of_et") -> datetime:
    """Validate that `dt` is timezone-aware and normalize to `America/New_York`."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware, got naive datetime: {dt!r}")
    return dt.astimezone(NY_TZ)


class ThreeTierUniverseBuilder:
    """Three-tier deduplicated Point-in-Time universe builder (`UniverseBuilder`)."""

    def build_universe(
        self,
        snapshot: DataSnapshot,
        as_of_et: datetime,
    ) -> tuple[UniverseAuditRecord, ...]:
        """Construct and audit the investable universe as of `as_of_et`."""
        cutoff = _ensure_ny_aware(as_of_et, "as_of_et")
        listings = list(snapshot.get_active_listings(cutoff))
        if not listings:
            return ()

        sec_by_id: dict[str, SecurityRecord] = {}
        has_security_lookup = isinstance(snapshot, _SupportsGetSecurities)
        if isinstance(snapshot, _SupportsGetSecurities):
            sec_ids = list(dict.fromkeys(lst.security_id for lst in listings))
            sec_records = snapshot.get_securities(sec_ids, cutoff)
            sec_by_id = {sec.security_id: sec for sec in sec_records}

        audit_records: list[UniverseAuditRecord] = []
        eligible_listings: list[tuple[str, ListingRecord]] = []

        for lst in listings:
            if has_security_lookup:
                sec = sec_by_id.get(lst.security_id)
                if sec is None:
                    audit_records.append(
                        UniverseAuditRecord(
                            as_of_et=cutoff,
                            issuer_id=lst.security_id,
                            security_id=lst.security_id,
                            listing_id=lst.listing_id,
                            symbol=lst.symbol,
                            step_stopped="security_lookup",
                            status="missing_data",
                            primary_reason="missing_security_record",
                            additional_missing_fields=("security_record",),
                        )
                    )
                    continue
                if not sec.is_common_stock:
                    audit_records.append(
                        UniverseAuditRecord(
                            as_of_et=cutoff,
                            issuer_id=sec.issuer_id,
                            security_id=lst.security_id,
                            listing_id=lst.listing_id,
                            symbol=lst.symbol,
                            step_stopped="security_type",
                            status="excluded",
                            primary_reason="non_common_stock",
                        )
                    )
                    continue
                issuer_id = sec.issuer_id
            else:
                issuer_id = lst.security_id

            eligible_listings.append((issuer_id, lst))

        # Tier 1 -> Tier 2: deduplicate multiple listings per security_id.
        by_security: dict[str, list[tuple[str, ListingRecord]]] = defaultdict(list)
        for issuer_id, lst in eligible_listings:
            by_security[lst.security_id].append((issuer_id, lst))

        security_winners: list[tuple[str, ListingRecord]] = []
        for _sec_id, group in by_security.items():
            ordered = sorted(
                group,
                key=lambda item: (not item[1].is_primary_listing, item[1].listing_id),
            )
            winner_issuer, winner_lst = ordered[0]
            security_winners.append((winner_issuer, winner_lst))
            for issuer_id, loser_lst in ordered[1:]:
                audit_records.append(
                    UniverseAuditRecord(
                        as_of_et=cutoff,
                        issuer_id=issuer_id,
                        security_id=loser_lst.security_id,
                        listing_id=loser_lst.listing_id,
                        symbol=loser_lst.symbol,
                        step_stopped="listing_dedup",
                        status="excluded",
                        primary_reason="non_primary_listing",
                    )
                )

        # Tier 2 -> Tier 3: deduplicate multiple common-stock share classes per issuer_id.
        by_issuer: dict[str, list[ListingRecord]] = defaultdict(list)
        for issuer_id, lst in security_winners:
            by_issuer[issuer_id].append(lst)

        for issuer_id, lst_group in by_issuer.items():
            ordered_issuer = sorted(
                lst_group,
                key=lambda lst: (not lst.is_primary_listing, lst.security_id, lst.listing_id),
            )
            passed_lst = ordered_issuer[0]
            audit_records.append(
                UniverseAuditRecord(
                    as_of_et=cutoff,
                    issuer_id=issuer_id,
                    security_id=passed_lst.security_id,
                    listing_id=passed_lst.listing_id,
                    symbol=passed_lst.symbol,
                    step_stopped="completed",
                    status="passed",
                    primary_reason="passed",
                )
            )
            for dup_lst in ordered_issuer[1:]:
                audit_records.append(
                    UniverseAuditRecord(
                        as_of_et=cutoff,
                        issuer_id=issuer_id,
                        security_id=dup_lst.security_id,
                        listing_id=dup_lst.listing_id,
                        symbol=dup_lst.symbol,
                        step_stopped="issuer_dedup",
                        status="excluded",
                        primary_reason="duplicate_issuer_share_class",
                    )
                )

        audit_records.sort(
            key=lambda r: (r.issuer_id, r.security_id, r.listing_id or ""),
        )
        return tuple(audit_records)
