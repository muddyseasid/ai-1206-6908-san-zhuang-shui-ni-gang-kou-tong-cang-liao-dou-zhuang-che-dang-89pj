"""Integration tests: two-phase retrieval with outage risk receipts and hard gates."""

import unittest

from silo_hopper_index.clog_abort_revoker import ClogAbortRevokerService
from silo_hopper_index.moisture_slot_idx import MoistureIndexPolicy, MoistureSlotIndexService
from silo_hopper_index.sensor_outage_guard import OutageGuardPolicy, SensorOutageGuardService
from silo_hopper_index.silo_load_scorer import SiloLoadScorerService
from silo_hopper_index.spout_berth_search import BerthSearchQuery, RRFSearchConfig, SpoutBerthSearchService


def _build_scene():
    idx = MoistureSlotIndexService(MoistureIndexPolicy(config_hash="cfg-i"))
    idx.seed_hoppers(
        [
            # Online healthy.
            {
                "hopper_id": "S01-H01",
                "cement_grade": "PO42.5",
                "moisture_pct": 0.27,
                "dew_margin_c": 6.5,
                "discharge_tph": 212.0,
                "baghouse_dp_kpa": 1.24,
                "silo_head_m": 19.0,
                "historical_rank": 1,
                "historical_completion": 0.96,
            },
            # Offline probe but remaining readings healthy -> schedulable, RISK_LOW.
            {
                "hopper_id": "S01-H04",
                "cement_grade": "PO42.5",
                "moisture_pct": None,
                "dew_margin_c": None,
                "discharge_tph": 205.0,
                "baghouse_dp_kpa": 1.30,
                "silo_head_m": 18.0,
                "historical_rank": 5,
                "historical_completion": 0.92,
            },
            # Offline probe + baghouse DP at the alarm block -> hard-gated before quota.
            {
                "hopper_id": "S01-H05",
                "cement_grade": "PO42.5",
                "moisture_pct": None,
                "dew_margin_c": None,
                "discharge_tph": 198.0,
                "baghouse_dp_kpa": 2.55,
                "silo_head_m": 17.0,
                "historical_rank": 6,
                "historical_completion": 0.90,
            },
            # Online but wet -> rejected on moisture policy.
            {
                "hopper_id": "S05-WET",
                "cement_grade": "PO42.5",
                "moisture_pct": 1.20,
                "dew_margin_c": 1.0,
                "discharge_tph": 220.0,
                "baghouse_dp_kpa": 1.2,
                "silo_head_m": 18.0,
            },
        ],
        epoch_id=1,
    )
    scorer = SiloLoadScorerService()
    scorer.fit_baseline(
        [
            {"discharge_tph": 205.0, "moisture_pct": 0.28, "dew_margin_c": 6.0, "baghouse_dp_kpa": 1.25, "silo_head_m": 18.0},
            {"discharge_tph": 212.0, "moisture_pct": 0.30, "dew_margin_c": 5.6, "baghouse_dp_kpa": 1.30, "silo_head_m": 19.0},
            {"discharge_tph": 198.0, "moisture_pct": 0.26, "dew_margin_c": 6.3, "baghouse_dp_kpa": 1.20, "silo_head_m": 17.5},
        ]
    )
    # Loosen OOD so the DP headroom gate (not OOD) is the deciding factor for S01-H05.
    guard = SensorOutageGuardService(
        OutageGuardPolicy(
            config_hash="cfg-i",
            baghouse_dp_block_kpa=2.6,
            min_baghouse_headroom_kpa=0.4,
            outage_ood_energy_threshold=1000.0,
        ),
        stats_provider=scorer.stats_snapshot,
    )
    searcher = SpoutBerthSearchService(RRFSearchConfig(config_hash="cfg-i"), outage_guard=guard)
    return searcher, idx.lookup_epoch(1), ClogAbortRevokerService()


class TestOutageRetrievalIntegration(unittest.TestCase):
    """Hard gates remove hoppers before the quota; receipts carry risk levels."""

    def test_offline_hopper_schedulable_with_risk_receipt(self) -> None:
        searcher, lookup, revoker = _build_scene()
        query = BerthSearchQuery(
            query_id="Q-OFFLINE",
            canonical_grade="PO42.5",
            preferred_berth="NORTH-1",
            min_tph=150.0,
            max_moisture_pct=0.60,
            window_start=480,
            window_end=540,
            top_k=5,
        )
        res = searcher.search(query, lookup, revoker)
        self.assertEqual(res.status, "OK")
        hit_ids = [h.hopper_id for h in res.hits]
        # The healthy offline hopper is still recommended; the DP-blocked one is gone.
        self.assertIn("S01-H04", hit_ids)
        self.assertNotIn("S01-H05", hit_ids)
        self.assertNotIn("S05-WET", hit_ids)

        offline_hit = next(h for h in res.hits if h.hopper_id == "S01-H04")
        self.assertTrue(offline_hit.sensor_offline)
        self.assertEqual(offline_hit.risk_level, "RISK_LOW")
        self.assertEqual(offline_hit.missing_fields, ("moisture_pct", "dew_margin_c"))

        # Hard-gated hopper is reported with the dedicated exclusion reason.
        excluded = {e.hopper_id: e.reason_code for e in res.excluded}
        self.assertEqual(excluded.get("S01-H05"), "EXCLUDED_BAGHOUSE_HEADROOM")
        self.assertEqual(excluded.get("S05-WET"), "EXCLUDED_WET_MOISTURE")

        # Receipt-level risk summary present and consistent with per-hit bands.
        summary = res.risk_summary
        self.assertIsNotNone(summary)
        self.assertEqual(summary["offline_candidates"], 2)
        self.assertGreaterEqual(summary["hard_gate_excluded"], 1)
        self.assertEqual(summary["worst_risk_level"], "RISK_HIGH")
        # Pre-quota count only counts hoppers surviving every hard gate.
        self.assertEqual(res.pre_quota_candidate_count, len(hit_ids))

    def test_top_k_quota_applied_after_hard_gates(self) -> None:
        searcher, lookup, revoker = _build_scene()
        query = BerthSearchQuery(
            query_id="Q-QUOTA",
            canonical_grade="PO42.5",
            preferred_berth="NORTH-1",
            min_tph=150.0,
            max_moisture_pct=0.60,
            window_start=480,
            window_end=540,
            top_k=1,
        )
        res = searcher.search(query, lookup, revoker)
        # Two hoppers survive the gates, but the quota returns only one.
        self.assertEqual(res.pre_quota_candidate_count, 2)
        self.assertEqual(len(res.hits), 1)


if __name__ == "__main__":
    unittest.main()
