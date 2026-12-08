"""Water-probe outage adjudication using only remaining trustworthy readings.

When the moisture/dew-point probe goes dark the system must NOT fabricate default
values. This guard evaluates the surviving telemetry (discharge flow, baghouse
differential pressure, silo head) against the frozen Welford baseline and decides
whether the offline window is schedulable, and at which risk band.
"""

from __future__ import annotations

import math
from typing import Callable, Dict, Mapping, Optional, Sequence, Tuple

from silo_hopper_index.moisture_slot_idx.contracts import HopperIndexDoc
from silo_hopper_index.silo_load_scorer.contracts import WelfordFeatureStats

from .contracts import (
    OUTAGE_REMAINING_FEATURES,
    OutageAssessment,
    OutageGuardPolicy,
    OutageRiskSummary,
)

# A stats provider returns the frozen per-feature Welford snapshot used for
# partial-feature OOD energy computation. Indirection keeps this package free of
# a hard dependency on a fully fitted scorer instance.
StatsProvider = Callable[[], Mapping[str, WelfordFeatureStats]]

_RISK_ORDER: Dict[str, int] = {
    "RISK_NONE": 0,
    "RISK_LOW": 1,
    "RISK_MEDIUM": 2,
    "RISK_HIGH": 3,
}


def is_probe_offline(doc: HopperIndexDoc) -> bool:
    """Return True when either moisture reading is unavailable (SENSOR_UNKNOWN)."""
    return doc.moisture_pct is None or doc.dew_margin_c is None


def partial_ood_energy(
    values: Mapping[str, float],
    stats: Mapping[str, WelfordFeatureStats],
) -> float:
    """Mean squared z-score over the surviving features only.

    Missing probe features are never imputed; the energy denominator is the count
    of features actually present so the gate reflects observed deviation rather
    than a diluted full-width average.
    """
    z_sq_sum = 0.0
    observed = 0
    for name, value in values.items():
        feature_stat = stats.get(name)
        if feature_stat is None or feature_stat.count == 0 or not math.isfinite(value):
            continue
        z = (value - feature_stat.mean) / feature_stat.std
        z_sq_sum += z * z
        observed += 1
    if observed == 0:
        # No surviving baseline-anchored reading: treat as maximally uncertain.
        return float("inf")
    return z_sq_sum / observed


class SensorOutageGuardService:
    """Adjudicates offline-probe hoppers and enforces pre-ranking hard gates."""

    def __init__(
        self,
        policy: Optional[OutageGuardPolicy] = None,
        stats_provider: Optional[StatsProvider] = None,
    ) -> None:
        self._policy = policy or OutageGuardPolicy()
        self._stats_provider: StatsProvider = stats_provider if stats_provider is not None else (lambda: {})

    @property
    def policy(self) -> OutageGuardPolicy:
        """Return active outage guard policy."""
        return self._policy

    def update_policy(self, policy: OutageGuardPolicy) -> None:
        """Swap guard thresholds (e.g. after config_hash propagation)."""
        self._policy = policy

    def bind_stats_provider(self, stats_provider: StatsProvider) -> None:
        """Bind the frozen Welford baseline snapshot source."""
        self._stats_provider = stats_provider

    def _baghouse_headroom(self, baghouse_dp_kpa: float) -> float:
        return self._policy.baghouse_dp_block_kpa - baghouse_dp_kpa

    def assess(self, doc: HopperIndexDoc) -> OutageAssessment:
        """Evaluate one hopper. Online hoppers get RISK_NONE; offline ones are risk-banded."""
        offline = is_probe_offline(doc)
        missing = tuple(
            name
            for name, value in (
                ("moisture_pct", doc.moisture_pct),
                ("dew_margin_c", doc.dew_margin_c),
            )
            if value is None
        )
        headroom = self._baghouse_headroom(doc.baghouse_dp_kpa)
        headroom_insufficient = headroom < self._policy.min_baghouse_headroom_kpa

        reasons: list[str] = []
        if not offline:
            # Online hopper: only the universal differential-pressure hard gate applies.
            if headroom_insufficient:
                reasons.append("BAGHOUSE_HEADROOM_INSUFFICIENT")
            return OutageAssessment(
                hopper_id=doc.hopper_id,
                sensor_offline=False,
                missing_fields=(),
                risk_level="RISK_NONE",
                ood_energy=0.0,
                is_ood_rejected=False,
                baghouse_headroom_kpa=headroom,
                baghouse_headroom_insufficient=headroom_insufficient,
                schedulable=not headroom_insufficient,
                reasons=tuple(reasons),
            )

        remaining_values = {
            "discharge_tph": doc.discharge_tph,
            "baghouse_dp_kpa": doc.baghouse_dp_kpa,
            "silo_head_m": doc.silo_head_m,
        }
        energy = partial_ood_energy(remaining_values, self._stats_provider())
        ood_rejected = energy > self._policy.outage_ood_energy_threshold
        if ood_rejected:
            reasons.append("OUTAGE_OOD_REMAINING_READINGS")
        if headroom_insufficient:
            reasons.append("BAGHOUSE_HEADROOM_INSUFFICIENT")

        hard_blocked = ood_rejected or headroom_insufficient
        risk_level = self._band_risk(energy, doc, hard_blocked)
        if not hard_blocked:
            reasons.append(f"OFFLINE_PROBE_SCHEDULABLE:{risk_level}")

        return OutageAssessment(
            hopper_id=doc.hopper_id,
            sensor_offline=True,
            missing_fields=missing,
            risk_level=risk_level,
            ood_energy=energy,
            is_ood_rejected=ood_rejected,
            baghouse_headroom_kpa=headroom,
            baghouse_headroom_insufficient=headroom_insufficient,
            schedulable=not hard_blocked,
            reasons=tuple(reasons),
        )

    def _band_risk(
        self,
        energy: float,
        doc: HopperIndexDoc,
        hard_blocked: bool,
    ) -> str:
        """Assign RISK_HIGH/MEDIUM/LOW for an offline hopper from remaining readings."""
        if hard_blocked:
            return "RISK_HIGH"
        if energy > self._policy.outage_medium_energy:
            return "RISK_MEDIUM"
        # Low silo head with a dark moisture probe leaves caking dwell unobservable.
        if doc.silo_head_m < self._policy.low_silo_head_m:
            return "RISK_MEDIUM"
        return "RISK_LOW"

    def summarize(self, assessments: Sequence[OutageAssessment]) -> OutageRiskSummary:
        """Aggregate per-hopper assessments into the receipt-level risk summary."""
        risk_low = sum(1 for a in assessments if a.risk_level == "RISK_LOW")
        risk_medium = sum(1 for a in assessments if a.risk_level == "RISK_MEDIUM")
        risk_high = sum(1 for a in assessments if a.risk_level == "RISK_HIGH")
        hard_gate = sum(1 for a in assessments if not a.schedulable)
        offline = sum(1 for a in assessments if a.sensor_offline)
        worst = "RISK_NONE"
        for assessment in assessments:
            if _RISK_ORDER[assessment.risk_level] > _RISK_ORDER[worst]:
                worst = assessment.risk_level
        return OutageRiskSummary(
            total_candidates=len(assessments),
            offline_candidates=offline,
            risk_low=risk_low,
            risk_medium=risk_medium,
            risk_high=risk_high,
            hard_gate_excluded=hard_gate,
            worst_risk_level=worst,
        )
