"""End-to-end pipeline tests for sensor-outage dispatch, early-strength, and restart replay."""

import tempfile
import unittest
from pathlib import Path

from silo_hopper_index.pipeline import SiloDispatchPipeline


def _offline_event(event_id: str, hopper_id: str, grade: str, **overrides):
    event = {
        "event_id": event_id,
        "seq_no": 1,
        "op": "UPSERT",
        "hopper_id": hopper_id,
        "silo_id": "SILO-09",
        "spout_code": "SP-X1",
        "berth_lane": "EAST-1",
        "cement_grade_raw": grade,
        # Both moisture readings are sentinels -> water probe offline.
        "moisture_pct": "N/A",
        "dew_margin_c": "未知",
        "discharge_tph": 205.0,
        "baghouse_dp_kpa": 1.30,
        "silo_head_m": 18.0,
        "window_start": 720,
        "window_end": 780,
    }
    event.update(overrides)
    return event


class TestPipelineOutageDispatch(unittest.TestCase):
    """Full pipeline: offline probe stays schedulable with an explicit risk receipt."""

    def test_offline_hopper_search_receipt_carries_risk_without_default_fill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pipeline = SiloDispatchPipeline(db_path=tmp_dir / "p.sqlite3")
            pipeline.ingest_and_stage(
                [_offline_event("EV-OFF-1", "S09-H01", "复合42.5")],
                auto_commit=True,
            )

            result = pipeline.search_and_score(
                {
                    "query_id": "Q-OFF-E2E",
                    "cement_grade_raw": "复合42.5",
                    "preferred_berth": "EAST-1",
                    "min_tph": 150.0,
                    # A free window distinct from the hopper's booked [720, 780).
                    "window_start": 800,
                    "window_end": 860,
                }
            )
            search = result["search"]
            self.assertEqual(search["status"], "OK")
            hit_ids = [h["hopper_id"] for h in search["hits"]]
            self.assertIn("S09-H01", hit_ids)
            hit = next(h for h in search["hits"] if h["hopper_id"] == "S09-H01")
            self.assertTrue(hit["sensor_offline"])
            self.assertIn(hit["risk_level"], {"RISK_LOW", "RISK_MEDIUM", "RISK_HIGH"})
            self.assertEqual(hit["missing_fields"], ["moisture_pct", "dew_margin_c"])
            self.assertIsNotNone(search["risk_summary"])
            self.assertGreaterEqual(search["risk_summary"]["offline_candidates"], 1)

            # The score card must propagate the missing readings rather than fill defaults.
            card = next(c for c in result["score_cards"] if c["hopper_id"] == "S09-H01")
            self.assertTrue(card["sensor_offline"])
            self.assertEqual(card["missing_features"], ["moisture_pct", "dew_margin_c"])
            z_features = set(card["zscores"].keys())
            self.assertNotIn("moisture_pct", z_features)
            self.assertNotIn("dew_margin_c", z_features)

    def test_early_strength_order_only_matches_early_strength_hopper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pipeline = SiloDispatchPipeline(db_path=tmp_dir / "e.sqlite3")
            pipeline.ingest_and_stage(
                [
                    _offline_event("EV-E-1", "S09-E1", "PO 42.5R"),
                    _offline_event("EV-E-2", "S09-N1", "普硅42.5"),
                ],
                auto_commit=True,
            )
            result = pipeline.search_and_score(
                {
                    "query_id": "Q-EARLY-E2E",
                    "cement_grade_raw": "PO 42.5R",
                    "preferred_berth": "EAST-1",
                    "min_tph": 150.0,
                    "window_start": 800,
                    "window_end": 860,
                }
            )
            hit_ids = [h["hopper_id"] for h in result["search"]["hits"]]
            self.assertEqual(hit_ids, ["S09-E1"])
            excluded = {e["hopper_id"]: e["reason_code"] for e in result["search"]["excluded"]}
            self.assertEqual(excluded.get("S09-N1"), "EXCLUDED_EARLY_STRENGTH_MISMATCH")

    def test_restart_replay_conflict_isolated_without_overwriting_reading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "restart.sqlite3"

            pipeline_one = SiloDispatchPipeline(db_path=db_path)
            first = pipeline_one.ingest_and_stage(
                [_offline_event("EV-RB-1", "S09-H07", "复合42.5", discharge_tph=205.0)],
                auto_commit=True,
            )
            self.assertEqual(first["intake"]["accepted_count"], 1)
            original_digest = first["intake"]["accepted"][0]["content_digest"]

            # Restart: a fresh pipeline bootstraps against the same durable database.
            pipeline_two = SiloDispatchPipeline(db_path=db_path)
            conflict = pipeline_two.ingest_and_stage(
                [_offline_event("EV-RB-1", "S09-H07", "复合42.5", discharge_tph=140.0)],
                auto_commit=True,
            )
            self.assertEqual(conflict["intake"]["accepted_count"], 0)
            self.assertEqual(
                conflict["intake"]["quarantined"][0]["reason_code"],
                "ERR_CONFLICTING_DELTA",
            )

            # The persisted, originally received reading remains intact.
            row = pipeline_two.event_journal.lookup("EV-RB-1")
            self.assertIsNotNone(row)
            assert row is not None
            self.assertEqual(row.content_digest, original_digest)


if __name__ == "__main__":
    unittest.main()
