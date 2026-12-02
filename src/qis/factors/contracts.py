"""L03 factor contracts: factor score records and factor engine protocol."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable

from pydantic import AwareDatetime, BaseModel, ConfigDict

from qis.data.contracts import DataSnapshot
from qis.universe.contracts import UniverseAuditRecord

FactorStatus = Literal["valid", "unratable", "missing_data"]


class FactorScoreRecord(BaseModel):
    """Immutable factor score record with explicit missing/unratable status."""

    model_config = ConfigDict(frozen=True)

    as_of_et: AwareDatetime
    issuer_id: str
    security_id: str
    factor_name: str
    value: Decimal | None = None
    status: FactorStatus
    reason: str | None = None
    missing_fields: tuple[str, ...] = ()


@runtime_checkable
class FactorEngine(Protocol):
    """Protocol for Point-in-Time factor computation."""

    def compute_s01_ep(
        self,
        snapshot: DataSnapshot,
        universe: Sequence[UniverseAuditRecord],
        as_of_et: datetime,
    ) -> Sequence[FactorScoreRecord]:
        """Compute S01 Earnings-to-Price (E/P) factor scores strictly at `as_of_et`."""
        ...
