"""Unit tests for early-strength (早强) marker preservation and dispatch gating."""

import unittest

from silo_hopper_index.hopper_delta_intake import (
    GradeAliasDisjointSet,
    HopperDeltaIntakeService,
    detect_early_strength,
)
from silo_hopper_index.moisture_slot_idx import MoistureIndexPolicy, MoistureSlotIndexService
from silo_hopper_index.clog_abort_revoker import ClogAbortRevokerService
from silo_hopper_index.sensor_outage_guard import SensorOutageGuardService
from silo_hopper_index.spout_berth_search import BerthSearchQuery, RRFSearchConfig, SpoutBerthSearchService


class TestEarlyStrength(unittest.TestCase):
    """Early-strength orders must only reach hoppers physically holding early-strength cement."""

    def test_detect_early_strength_surfaces_and_tokens(self) -> None:
        self.assertTrue(detect_early_strength("PO 42.5R"))
        self.assertTrue(detect_early_strength("P.O42.5R"))
        self.assertTrue(detect_early_strength("早强PO42.5"))
        self.assertFalse(detect_early_strength("P.O 42.5"))
        self.assertFalse(detect_early_strength("普硅42.5"))

    def test_early_marker_preserved_while_base_grade_merges(self) -> None:
        dsu = GradeAliasDisjointSet()
        # R-suffix variant still canonicalizes to the base grade for grade matching.
        self.assertEqual(dsu.canonical("PO 42.5R"), "PO42.5")
        svc = HopperDeltaIntakeService()
        summary = svc.ingest_batch(
            [
                {
                    "event_id": "EV-R1",
                    "seq_no": 1,
                    "op": "UPSERT",
                    "hopper_id": "S01-H07",
                    "cement_grade_raw": "PO 42.5R",
                    "discharge_tph": 205.0,
                    "window_start": 480,
                    "window_end": 540,
                },
                {
                    "event_id": "EV-R2",
                    "seq_no": 2,
                    "op": "UPSERT",
                    "hopper_id": "S01-H08",
                    "cement_grade_raw": "普硅42.5",
                    "discharge_tph": 200.0,
                    "window_start": 480,
                    "window_end": 540,
                },
            ]
        )
        by_id = {r.hopper_id: r for r in summary.accepted}
        # Both share the base canonical grade, but the early-strength fact survives.
        self.assertEqual(by_id["S01-H07"].canonical_grade, "PO42.5")
        self.assertTrue(by_id["S01-H07"].is_early_strength)
        self.assertEqual(by_id["S01-H08"].canonical_grade, "PO42.5")
        self.assertFalse(by_id["S01-H08"].is_early_strength)

    def _build_search(self):
        idx = MoistureSlotIndexService(MoistureIndexPolicy(config_hash="cfg-e"))
        idx.seed_hoppers(
            [
                {
                    "hopper_id": "S01-E1",
                    "cement_grade": "PO42.5",
                    "is_early_strength": True,
                    "moisture_pct": 0.26,
                    "dew_margin_c": 6.4,
                    "discharge_tph": 215.0,
                    "baghouse_dp_kpa": 1.2,
                    "silo_head_m": 19.0,
                },
                {
                    "hopper_id": "S01-N1",
                    "cement_grade": "PO42.5",
                    "is_early_strength": False,
                    "moisture_pct": 0.30,
                    "dew_margin_c": 6.0,
                    "discharge_tph": 210.0,
                    "baghouse_dp_kpa": 1.25,
                    "silo_head_m": 18.0,
                },
            ],
            epoch_id=1,
        )
        searcher = SpoutBerthSearchService(
            RRFSearchConfig(config_hash="cfg-e"),
            outage_guard=SensorOutageGuardService(),
        )
        return searcher, idx.lookup_epoch(1), ClogAbortRevokerService()

    def test_early_strength_order_excludes_non_early_hopper(self) -> None:
        searcher, lookup, revoker = self._build_search()
        query = BerthSearchQuery(
            query_id="Q-EARLY",
            canonical_grade="PO42.5",
            preferred_berth="NORTH-1",
            min_tph=150.0,
            max_moisture_pct=0.60,
            window_start=480,
            window_end=540,
            early_strength_required=True,
        )
        res = searcher.search(query, lookup, revoker)
        self.assertEqual([h.hopper_id for h in res.hits], ["S01-E1"])
        excluded = {e.hopper_id: e.reason_code for e in res.excluded}
        self.assertEqual(excluded.get("S01-N1"), "EXCLUDED_EARLY_STRENGTH_MISMATCH")
        self.assertTrue(res.hits[0].is_early_strength)

    def test_ordinary_order_still_accepts_both_hoppers(self) -> None:
        searcher, lookup, revoker = self._build_search()
        query = BerthSearchQuery(
            query_id="Q-ORD",
            canonical_grade="PO42.5",
            preferred_berth="NORTH-1",
            min_tph=150.0,
            max_moisture_pct=0.60,
            window_start=480,
            window_end=540,
            early_strength_required=False,
        )
        res = searcher.search(query, lookup, revoker)
        self.assertEqual(sorted(h.hopper_id for h in res.hits), ["S01-E1", "S01-N1"])


if __name__ == "__main__":
    unittest.main()
