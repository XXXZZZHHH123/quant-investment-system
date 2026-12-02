"""Universe construction contracts: audit records and builder protocol."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import AwareDatetime, BaseModel, ConfigDict

from qis.data.contracts import DataSnapshot

UniverseStatus = Literal["passed", "excluded", "missing_data", "proxy_failed"]


class UniverseAuditRecord(BaseModel):
    """Immutable per-security audit trail produced during universe construction."""

    model_config = ConfigDict(frozen=True)

    as_of_et: AwareDatetime
    issuer_id: str
    security_id: str
    listing_id: str | None = None
    symbol: str | None = None
    step_stopped: str
    status: UniverseStatus
    primary_reason: str
    additional_missing_fields: tuple[str, ...] = ()


@runtime_checkable
class UniverseBuilder(Protocol):
    """Protocol for three-tier deduplicated PIT universe construction."""

    def build_universe(
        self,
        snapshot: DataSnapshot,
        as_of_et: datetime,
    ) -> Sequence[UniverseAuditRecord]:
        """Construct and audit the investable universe as of `as_of_et`."""
        ...
