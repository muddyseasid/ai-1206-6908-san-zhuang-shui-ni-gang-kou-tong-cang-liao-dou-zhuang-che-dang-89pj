"""Restart-safe delta event journal: conflict isolation without overwriting readings."""

import tempfile
import unittest
from pathlib import Path

from silo_hopper_index.hopper_delta_intake import DeltaEventJournal, HopperDeltaIntakeService
from silo_hopper_index.wal_engine import WalStorageEngine


def _base_event(**overrides):
    event = {
        "event_id": "EV-PERSIST-1",
        "seq_no": 1,
        "op": "UPSERT",
        "hopper_id": "S04-H01",
        "silo_id": "SILO-04",
        "spout_code": "SP-E1",
        "berth_lane": "EAST-1",
        "cement_grade_raw": "复合42.5",
        "moisture_pct": 0.42,
        "dew_margin_c": 4.8,
        "discharge_tph": 175.0,
        "window_start": 540,
        "window_end": 600,
    }
    event.update(overrides)
    return event


class TestRestartSafeDeltaJournal(unittest.TestCase):
    """The same event_id replayed after restart must stay idempotent or quarantined."""

    def test_journal_persists_accepted_event_across_service_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "journal.sqlite3"
            wal = WalStorageEngine(db_path)
            journal = DeltaEventJournal(wal)

            svc_first = HopperDeltaIntakeService(event_journal=journal)
            first = svc_first.ingest_batch([_base_event()])
            self.assertEqual(len(first.accepted), 1)
            self.assertEqual(journal.accepted_count(), 1)

            # Simulate a process restart: brand-new intake service over the same DB.
            wal_restarted = WalStorageEngine(db_path)
            journal_restarted = DeltaEventJournal(wal_restarted)
            svc_second = HopperDeltaIntakeService(event_journal=journal_restarted)

            # Identical replay -> idempotent duplicate, not re-accepted.
            replay = svc_second.ingest_batch([_base_event()])
            self.assertEqual(len(replay.accepted), 0)
            self.assertEqual(replay.duplicate_event_ids, ("EV-PERSIST-1",))
            self.assertEqual(journal_restarted.accepted_count(), 1)

    def test_conflicting_replay_after_restart_is_quarantined_and_never_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "conflict.sqlite3"
            wal = WalStorageEngine(db_path)
            journal = DeltaEventJournal(wal)

            svc_first = HopperDeltaIntakeService(event_journal=journal)
            svc_first.ingest_batch([_base_event()])
            original_row = journal.lookup("EV-PERSIST-1")
            self.assertIsNotNone(original_row)
            assert original_row is not None
            original_digest = original_row.content_digest

            # Restart, then replay the SAME event_id with DIFFERENT content.
            wal_restarted = WalStorageEngine(db_path)
            journal_restarted = DeltaEventJournal(wal_restarted)
            svc_second = HopperDeltaIntakeService(event_journal=journal_restarted)
            conflicting = svc_second.ingest_batch(
                [_base_event(moisture_pct=0.91, discharge_tph=140.0)]
            )

            self.assertEqual(len(conflicting.accepted), 0)
            self.assertEqual(len(conflicting.quarantined), 1)
            quarantined = conflicting.quarantined[0]
            self.assertEqual(quarantined.reason_code, "ERR_CONFLICTING_DELTA")
            self.assertIn("persisted journal", quarantined.detail)

            # The originally received reading/digest must remain untouched.
            surviving_row = journal_restarted.lookup("EV-PERSIST-1")
            self.assertIsNotNone(surviving_row)
            assert surviving_row is not None
            self.assertEqual(surviving_row.content_digest, original_digest)
            self.assertEqual(journal_restarted.accepted_count(), 1)

    def test_conflicting_early_strength_marker_changes_digest_and_is_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "early.sqlite3"
            wal = WalStorageEngine(db_path)
            journal = DeltaEventJournal(wal)
            svc = HopperDeltaIntakeService(event_journal=journal)

            svc.ingest_batch([_base_event(cement_grade_raw="普硅42.5")])
            before = journal.lookup("EV-PERSIST-1")
            assert before is not None

            # Same event_id replayed claiming early-strength material -> distinct digest.
            conflict = svc.ingest_batch([_base_event(cement_grade_raw="PO 42.5R")])
            self.assertEqual(len(conflict.quarantined), 1)
            self.assertEqual(conflict.quarantined[0].reason_code, "ERR_CONFLICTING_DELTA")
            after = journal.lookup("EV-PERSIST-1")
            assert after is not None
            self.assertEqual(after.content_digest, before.content_digest)

    def test_in_memory_service_without_journal_keeps_legacy_behavior(self) -> None:
        # No journal supplied: dedup still works in-process but is not durable.
        svc = HopperDeltaIntakeService()
        first = svc.ingest_batch([_base_event()])
        replay = svc.ingest_batch([_base_event()])
        self.assertEqual(len(first.accepted), 1)
        self.assertEqual(replay.duplicate_event_ids, ("EV-PERSIST-1",))


if __name__ == "__main__":
    unittest.main()
