"""Persistent delta event journal surviving process restarts.

The in-memory dedup map in ``HopperDeltaIntakeService`` is wiped on restart. This
journal persists every *accepted* event_id together with its content digest in
SQLite so that a retried event after restart is still:

* idempotently skipped when the payload is identical, or
* quarantined as ``ERR_CONFLICTING_DELTA`` when the same event_id carries a
  different payload — and crucially the already-received reading is never
  overwritten.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import NamedTuple, Optional

from silo_hopper_index.wal_engine import WalStorageEngine


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JournalLookup(NamedTuple):
    """Result of looking up an event_id in the durable journal."""

    event_id: str
    content_digest: str
    status: str


class DeltaEventJournal:
    """Durable event_id -> content_digest ledger backed by the WAL database."""

    def __init__(self, wal_engine: WalStorageEngine) -> None:
        self._wal = wal_engine

    def lookup(self, event_id: str) -> Optional[JournalLookup]:
        """Return the persisted journal row for event_id, or None when unseen."""
        conn = self._wal.connect()
        try:
            row = conn.execute(
                "SELECT event_id, content_digest, status FROM delta_event_journal WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            if row is None:
                return None
            return JournalLookup(
                event_id=row["event_id"],
                content_digest=row["content_digest"],
                status=row["status"],
            )
        finally:
            conn.close()

    def record_accepted(
        self,
        event_id: str,
        hopper_id: str,
        content_digest: str,
        canonical_grade: str,
        is_early_strength: bool,
        seq_no: int,
    ) -> None:
        """Persist an accepted event. INSERT OR IGNORE guarantees no overwrite of a prior reading."""
        with self._wal.immediate_tx() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO delta_event_journal (
                    event_id, hopper_id, content_digest, canonical_grade,
                    is_early_strength, seq_no, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'ACCEPTED', ?)
                """,
                (
                    event_id,
                    hopper_id,
                    content_digest,
                    canonical_grade,
                    1 if is_early_strength else 0,
                    seq_no,
                    _utc_now_iso(),
                ),
            )

    def accepted_count(self) -> int:
        """Return the number of durable accepted events (mainly for tests/audit)."""
        conn = self._wal.connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM delta_event_journal WHERE status = 'ACCEPTED'"
            ).fetchone()
            return int(row["cnt"])
        finally:
            conn.close()
