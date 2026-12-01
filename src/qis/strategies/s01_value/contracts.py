"""S01 Value strategy contracts: target positions and target generator protocol."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from pydantic import AwareDatetime, BaseModel, ConfigDict

from qis.data.contracts import DataSnapshot
from qis.factors.contracts import FactorScoreRecord
from qis.universe.contracts import UniverseAuditRecord


class TargetPosition(BaseModel):
    """Immutable target portfolio position sized at signal cutoff."""

    model_config = ConfigDict(frozen=True)

    issuer_id: str
    security_id: str
    target_weight: Decimal
    frozen_target_qty: Decimal
    ref_close_raw: Decimal
    as_of_et: AwareDatetime


@runtime_checkable
class TargetGenerator(Protocol):
    """Protocol for S01 target position generation (supports V00 benchmark & V01 baseline)."""

    def generate_targets(
        self,
        snapshot: DataSnapshot,
        universe: Sequence[UniverseAuditRecord],
        factor_scores: Sequence[FactorScoreRecord],
        as_of_et: datetime,
        nav: Decimal,
        top_n: int = 30,
    ) -> Sequence[TargetPosition]:
        """Generate target positions and frozen share quantities as of `as_of_et`."""
        ...
