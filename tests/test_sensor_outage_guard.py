"""Unit tests for sensor_outage_guard subpackage."""

import unittest

from silo_hopper_index.moisture_slot_idx import MoistureIndexPolicy, MoistureSlotIndexService
from silo_hopper_index.sensor_outage_guard import (
    OutageGuardPolicy,
    SensorOutageGuardService,
    is_probe_offline,
    partial_ood_energy,
)
from silo_hopper_index.silo_load_scorer import SiloLoadScorerService


def _seed_index():
    idx = MoistureSlotIndexService(MoistureIndexPolicy(config_hash="cfg-s1"))
    idx.seed_hoppers(
        [
            # Offline probe (both moisture readings are sentinels), otherwise
            # healthy: remaining readings sit close to the fitted baseline.
            {
                "hopper_id": "S04-H01",
                "cement_grade": "PC42.5",
                "moisture_pct": None,
                "dew_margin_c": None,
                "discharge_tph": 200.0,
                "baghouse_dp_kpa": 1.30,
                "silo_head_m": 17.8,
            },
            # Offline probe with low silo head -> medium risk band (energy stays
            # under the OOD gate, but the unobservable dwell time escalates it).
            {
                "hopper_id": "S04-H02",
                "cement_grade": "PC42.5",
                "moisture_pct": None,
                "dew_margin_c": None,
                "discharge_tph": 198.0,
                "baghouse_dp_kpa": 1.31,
                "silo_head_m": 9.5,
            },
            # Offline probe but baghouse differential pressure near the alarm block.
            {
                "hopper_id": "S04-H03",
                "cement_grade": "PC42.5",
                "moisture_pct": None,
                "dew_margin_c": None,
                "discharge_tph": 175.0,
                "baghouse_dp_kpa": 2.55,
                "silo_head_m": 15.0,
            },
            # Fully online healthy hopper.
            {
                "hopper_id": "S01-H01",
                "cement_grade": "PO42.5",
                "moisture_pct": 0.28,
                "dew_margin_c": 6.2,
                "discharge_tph": 210.0,
                "baghouse_dp_kpa": 1.25,
                "silo_head_m": 19.0,
            },
        ],
        epoch_id=1,
    )
    return idx.lookup_epoch(1)


def _fitted_scorer():
    scorer = SiloLoadScorerService()
    scorer.fit_baseline(
        [
            {"discharge_tph": 205.0, "moisture_pct": 0.28, "dew_margin_c": 6.0, "baghouse_dp_kpa": 1.25, "silo_head_m": 18.0},
            {"discharge_tph": 212.0, "moisture_pct": 0.30, "dew_margin_c": 5.6, "baghouse_dp_kpa": 1.30, "silo_head_m": 19.0},
            {"discharge_tph": 198.0, "moisture_pct": 0.26, "dew_margin_c": 6.3, "baghouse_dp_kpa": 1.20, "silo_head_m": 17.5},
            {"discharge_tph": 188.0, "moisture_pct": 0.33, "dew_margin_c": 5.3, "baghouse_dp_kpa": 1.38, "silo_head_m": 16.5},
        ]
    )
    return scorer


class TestSensorOutageGuard(unittest.TestCase):
    """Verify offline-probe risk bands, hard gates, and no-imputation semantics."""

    def setUp(self) -> None:
        self.lookup = _seed_index()
        self.scorer = _fitted_scorer()
        self.guard = SensorOutageGuardService(
            OutageGuardPolicy(config_hash="cfg-s1"),
            stats_provider=self.scorer.stats_snapshot,
        )

    def test_is_probe_offline_detects_none_readings(self) -> None:
        self.assertTrue(is_probe_offline(self.lookup.docs["S04-H01"]))
        self.assertFalse(is_probe_offline(self.lookup.docs["S01-H01"]))

    def test_partial_ood_energy_uses_only_present_features(self) -> None:
        stats = self.scorer.stats_snapshot()
        energy = partial_ood_energy(
            {"discharge_tph": 205.0, "baghouse_dp_kpa": 1.25, "silo_head_m": 18.0},
            stats,
        )
        self.assertGreaterEqual(energy, 0.0)
        # No surviving features -> infinite uncertainty, never a zeroed default.
        self.assertEqual(partial_ood_energy({}, stats), float("inf"))

    def test_healthy_offline_hopper_gets_low_risk_and_remains_schedulable(self) -> None:
        assessment = self.guard.assess(self.lookup.docs["S04-H01"])
        self.assertTrue(assessment.sensor_offline)
        self.assertEqual(assessment.missing_fields, ("moisture_pct", "dew_margin_c"))
        self.assertEqual(assessment.risk_level, "RISK_LOW")
        self.assertTrue(assessment.schedulable)
        self.assertFalse(assessment.is_ood_rejected)

    def test_low_silo_head_offline_hopper_escalates_to_medium(self) -> None:
        # Loosen the OOD gate so the low-head hopper stays schedulable; the low
        # silo head alone must still escalate the offline hopper to RISK_MEDIUM.
        loose_guard = SensorOutageGuardService(
            OutageGuardPolicy(
                config_hash="cfg-loose",
                outage_ood_energy_threshold=100.0,
                outage_medium_energy=2.5,
                low_silo_head_m=10.0,
            ),
            stats_provider=self.scorer.stats_snapshot,
        )
        assessment = loose_guard.assess(self.lookup.docs["S04-H02"])
        self.assertTrue(assessment.sensor_offline)
        self.assertFalse(assessment.is_ood_rejected)
        self.assertEqual(assessment.risk_level, "RISK_MEDIUM")
        self.assertTrue(assessment.schedulable)

    def test_insufficient_baghouse_headroom_hard_excludes(self) -> None:
        # Loosen the OOD gate so the differential-pressure gate is the deciding factor.
        policy = OutageGuardPolicy(
            config_hash="cfg-dp",
            baghouse_dp_block_kpa=2.6,
            min_baghouse_headroom_kpa=0.4,
            outage_ood_energy_threshold=1000.0,
        )
        guard = SensorOutageGuardService(policy, stats_provider=self.scorer.stats_snapshot)
        assessment = guard.assess(self.lookup.docs["S04-H03"])
        self.assertFalse(assessment.is_ood_rejected)
        self.assertTrue(assessment.baghouse_headroom_insufficient)
        self.assertFalse(assessment.schedulable)
        self.assertEqual(assessment.risk_level, "RISK_HIGH")
        self.assertIn("BAGHOUSE_HEADROOM_INSUFFICIENT", assessment.reasons)

    def test_online_hopper_risk_none_but_still_subject_to_headroom_gate(self) -> None:
        assessment = self.guard.assess(self.lookup.docs["S01-H01"])
        self.assertFalse(assessment.sensor_offline)
        self.assertEqual(assessment.risk_level, "RISK_NONE")
        self.assertTrue(assessment.schedulable)

    def test_ood_remaining_readings_hard_excludes_offline_hopper(self) -> None:
        # A tight OOD threshold makes the moderately-deviated surviving readings
        # of S04-H03 trip the distribution gate even before its headroom gate.
        strict_guard = SensorOutageGuardService(
            OutageGuardPolicy(
                config_hash="cfg-strict",
                baghouse_dp_block_kpa=5.0,
                min_baghouse_headroom_kpa=0.1,
                outage_ood_energy_threshold=0.5,
            ),
            stats_provider=self.scorer.stats_snapshot,
        )
        assessment = strict_guard.assess(self.lookup.docs["S04-H03"])
        self.assertTrue(assessment.is_ood_rejected)
        self.assertFalse(assessment.schedulable)
        self.assertEqual(assessment.risk_level, "RISK_HIGH")
        self.assertIn("OUTAGE_OOD_REMAINING_READINGS", assessment.reasons)

    def test_summary_aggregates_bands_and_hard_gates(self) -> None:
        assessments = [
            self.guard.assess(self.lookup.docs[hid])
            for hid in ("S04-H01", "S04-H02", "S04-H03", "S01-H01")
        ]
        summary = self.guard.summarize(assessments)
        self.assertEqual(summary.total_candidates, 4)
        self.assertEqual(summary.offline_candidates, 3)
        self.assertGreaterEqual(summary.hard_gate_excluded, 1)
        self.assertEqual(summary.worst_risk_level, "RISK_HIGH")


if __name__ == "__main__":
    unittest.main()
