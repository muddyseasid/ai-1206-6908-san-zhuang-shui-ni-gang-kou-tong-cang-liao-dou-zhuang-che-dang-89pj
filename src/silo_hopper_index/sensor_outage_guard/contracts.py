"""Data contracts for water-probe outage risk adjudication and hard safety gates."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Tuple

# Risk bands surfaced on every search receipt. A hopper whose moisture/dew-point
# probe is offline can still be scheduled, but the dispatcher must see the band.
RiskLevel = str  # "RISK_LOW" | "RISK_MEDIUM" | "RISK_HIGH" | "RISK_NONE"

# Telemetry features still trustworthy when the moisture/dew-point probe is dark.
# These three remaining readings drive the outage-window adjudication.
OUTAGE_REMAINING_FEATURES: Tuple[str, ...] = (
    "discharge_tph",
    "baghouse_dp_kpa",
    "silo_head_m",
)


@dataclass(frozen=True)
class OutageGuardPolicy:
    """Thresholds governing offline-probe risk bands and pre-ranking hard gates."""

    # Baghouse differential-pressure headroom hard gate: a reading at/above
    # baghouse_dp_block_kpa leaves less than min headroom and the hopper is
    # removed before any recommendation slot is consumed.
    baghouse_dp_block_kpa: float = 2.6
    min_baghouse_headroom_kpa: float = 0.4
    # Outage risk-band cutoffs over the remaining-readings OOD energy.
    outage_ood_energy_threshold: float = 6.2
    outage_medium_energy: float = 2.5
    # Low silo head means the cone is running low; combined with a dark probe it
    # raises caking uncertainty because residual dwell time is unobservable.
    low_silo_head_m: float = 10.0
    config_hash: str = "default-outage-cfg"

    @classmethod
    def from_policy_dict(cls, raw: Mapping[str, Any], config_hash: str) -> "OutageGuardPolicy":
        """Build OutageGuardPolicy from the optional ``outage_guard`` policy section."""
        og = raw.get("outage_guard", {})
        sc = raw.get("scorer", {})
        return cls(
            baghouse_dp_block_kpa=float(
                og.get("baghouse_dp_block_kpa", og.get("baghouse_dp_alarm_kpa", 2.6))
            ),
            min_baghouse_headroom_kpa=float(
                og.get("min_baghouse_headroom_kpa", sc.get("min_baghouse_headroom_kpa", 0.4))
            ),
            outage_ood_energy_threshold=float(
                og.get("outage_ood_energy_threshold", sc.get("ood_energy_threshold", 6.2))
            ),
            outage_medium_energy=float(og.get("outage_medium_energy", 2.5)),
            low_silo_head_m=float(og.get("low_silo_head_m", 10.0)),
            config_hash=config_hash,
        )


@dataclass(frozen=True)
class OutageAssessment:
    """Risk adjudication for one hopper, computed without fabricating probe values."""

    hopper_id: str
    sensor_offline: bool
    missing_fields: Tuple[str, ...] = field(default_factory=tuple)
    risk_level: RiskLevel = "RISK_NONE"
    ood_energy: float = 0.0
    is_ood_rejected: bool = False
    baghouse_headroom_kpa: float = 0.0
    baghouse_headroom_insufficient: bool = False
    schedulable: bool = True
    reasons: Tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize assessment for search receipts and audit logs."""
        return {
            "hopper_id": self.hopper_id,
            "sensor_offline": self.sensor_offline,
            "missing_fields": list(self.missing_fields),
            "risk_level": self.risk_level,
            "ood_energy": round(self.ood_energy, 6),
            "is_ood_rejected": self.is_ood_rejected,
            "baghouse_headroom_kpa": round(self.baghouse_headroom_kpa, 6),
            "baghouse_headroom_insufficient": self.baghouse_headroom_insufficient,
            "schedulable": self.schedulable,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class OutageRiskSummary:
    """Aggregate risk counters attached to each search response receipt."""

    total_candidates: int = 0
    offline_candidates: int = 0
    risk_low: int = 0
    risk_medium: int = 0
    risk_high: int = 0
    hard_gate_excluded: int = 0
    worst_risk_level: RiskLevel = "RISK_NONE"

    def to_dict(self) -> dict[str, Any]:
        """Serialize aggregate risk summary for JSON receipts."""
        return {
            "total_candidates": self.total_candidates,
            "offline_candidates": self.offline_candidates,
            "risk_low": self.risk_low,
            "risk_medium": self.risk_medium,
            "risk_high": self.risk_high,
            "hard_gate_excluded": self.hard_gate_excluded,
            "worst_risk_level": self.worst_risk_level,
        }
