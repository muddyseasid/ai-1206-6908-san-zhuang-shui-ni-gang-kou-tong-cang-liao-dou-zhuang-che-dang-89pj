"""Public interface for water-probe outage risk adjudication and hard safety gates."""

from .contracts import (
    OUTAGE_REMAINING_FEATURES,
    OutageAssessment,
    OutageGuardPolicy,
    OutageRiskSummary,
)
from .service import SensorOutageGuardService, is_probe_offline, partial_ood_energy

__all__ = [
    "OUTAGE_REMAINING_FEATURES",
    "OutageAssessment",
    "OutageGuardPolicy",
    "OutageRiskSummary",
    "SensorOutageGuardService",
    "is_probe_offline",
    "partial_ood_energy",
]
