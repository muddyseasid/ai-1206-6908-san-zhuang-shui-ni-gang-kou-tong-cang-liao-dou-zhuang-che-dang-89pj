"""Data contracts for Welford telemetry normalization and batch-invariant load scoring."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Tuple

DEFAULT_FEATURE_ORDER: Tuple[str, ...] = (
    "discharge_tph",
    "moisture_pct",
    "dew_margin_c",
    "baghouse_dp_kpa",
    "silo_head_m",
)


@dataclass(frozen=True)
class ScorerPolicy:
    """Parameters governing Welford standardization, logit calibration, and OOD energy gate."""

    welford_eps: float = 1e-8
    ood_energy_threshold: float = 6.2
    temperature: float = 1.15
    min_baghouse_headroom_kpa: float = 0.4
    config_hash: str = "default-scorer-cfg"

    @classmethod
    def from_policy_dict(cls, raw: Mapping[str, Any], config_hash: str) -> "ScorerPolicy":
        """Construct ScorerPolicy from silo_policy.json fields."""
        sc = raw.get("scorer", {})
        return cls(
            welford_eps=max(1e-12, float(sc.get("welford_eps", 1e-8))),
            ood_energy_threshold=float(sc.get("ood_energy_threshold", 6.2)),
            temperature=max(0.05, float(sc.get("temperature", 1.15))),
            min_baghouse_headroom_kpa=float(sc.get("min_baghouse_headroom_kpa", 0.4)),
            config_hash=config_hash,
        )


@dataclass(frozen=True)
class WelfordFeatureStats:
    """Frozen single-pass Welford summary statistics for one telemetry feature."""

    feature_name: str
    count: int
    mean: float
    m2: float
    variance: float
    std: float


@dataclass(frozen=True)
class LoadCandidateSample:
    """Single truck/hopper pairing telemetry vector for inference scoring.

    ``moisture_pct`` and ``dew_margin_c`` are Optional because a water-probe
    outage must propagate as a genuine missing reading rather than a fabricated
    default. The scorer standardizes only the features actually present.
    """

    sample_id: str
    hopper_id: str
    discharge_tph: float
    moisture_pct: Optional[float]
    dew_margin_c: Optional[float]
    baghouse_dp_kpa: float
    silo_head_m: float
    is_padded: bool = False

    @property
    def missing_features(self) -> Tuple[str, ...]:
        """Return the names of telemetry features unavailable for this sample."""
        missing: list[str] = []
        if self.moisture_pct is None:
            missing.append("moisture_pct")
        if self.dew_margin_c is None:
            missing.append("dew_margin_c")
        return tuple(missing)

    @property
    def sensor_offline(self) -> bool:
        """Return True when at least one water-probe reading is missing."""
        return bool(self.missing_features)

    def as_feature_dict(self) -> dict[str, Optional[float]]:
        """Extract ordered telemetry features, preserving None for dark probes."""
        return {
            "discharge_tph": float(self.discharge_tph),
            "moisture_pct": None if self.moisture_pct is None else float(self.moisture_pct),
            "dew_margin_c": None if self.dew_margin_c is None else float(self.dew_margin_c),
            "baghouse_dp_kpa": float(self.baghouse_dp_kpa),
            "silo_head_m": float(self.silo_head_m),
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any], hopper_id: str = "TRUCK-PROBE") -> "LoadCandidateSample":
        """Build LoadCandidateSample from a dictionary payload."""

        def _optional_float(key: str, default: Optional[float]) -> Optional[float]:
            if key not in raw or raw[key] is None:
                return default
            return float(raw[key])

        return cls(
            sample_id=str(raw.get("vehicle_id", raw.get("sample_id", hopper_id))),
            hopper_id=str(raw.get("hopper_id", hopper_id)).upper(),
            discharge_tph=float(raw.get("discharge_tph", 180.0)),
            moisture_pct=_optional_float("moisture_pct", 0.35),
            dew_margin_c=_optional_float("dew_margin_c", 5.0),
            baghouse_dp_kpa=float(raw.get("baghouse_dp_kpa", 1.3)),
            silo_head_m=float(raw.get("silo_head_m", 16.0)),
            is_padded=bool(raw.get("is_padded", False)),
        )


@dataclass(frozen=True)
class LoadScoreCard:
    """Batch-invariant scoring output including calibrated probability and OOD flag."""

    sample_id: str
    hopper_id: str
    raw_logit: float
    calibrated_prob: float
    ood_energy: float
    is_ood_rejected: bool
    rejection_reason: str
    zscores: Tuple[Tuple[str, float], ...]
    is_padded: bool = False
    sensor_offline: bool = False
    missing_features: Tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize score card for JSON responses."""
        return {
            "sample_id": self.sample_id,
            "hopper_id": self.hopper_id,
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_prob": round(self.calibrated_prob, 6),
            "ood_energy": round(self.ood_energy, 6),
            "is_ood_rejected": self.is_ood_rejected,
            "rejection_reason": self.rejection_reason,
            "zscores": {k: round(v, 6) for k, v in self.zscores},
            "is_padded": self.is_padded,
            "sensor_offline": self.sensor_offline,
            "missing_features": list(self.missing_features),
        }
