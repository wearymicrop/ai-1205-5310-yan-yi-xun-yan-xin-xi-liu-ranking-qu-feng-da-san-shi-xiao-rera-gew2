"""SQLite WAL state persistence for venue quota epochs, fan exposure fatigue, and rank chronicles."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class RankPolicyError(RuntimeError):
    """Raised when rank policy configuration is missing or malformed."""


def canonical_digest(obj: Any) -> str:
    """Compute SHA-256 hex digest over deterministic JSON encoding."""
    encoded = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def load_rank_policy(policy_path: str | Path) -> dict[str, Any]:
    """Read and validate concert tour ranking policy JSON."""
    path = Path(policy_path)
    if not path.is_file():
        raise RankPolicyError(f"Rank policy not found: {path}")
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RankPolicyError(f"Failed parsing rank policy {path}: {exc}") from exc
    for key in ("cvr_model", "urgency", "diversity_window", "venue_tier_weights", "fatigue"):
        if key not in cfg:
            raise RankPolicyError(f"Rank policy missing section '{key}'")
    return cfg


class TourStateDatabase:
    """SQLite WAL database storing optimistic-locked quota plans, fatigue epochs, and rank chronicles."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap_tables()

    @contextmanager
    def _open_conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        finally:
            conn.close()

    def _bootstrap_tables(self) -> None:
        with self._open_conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS quota_policy_head (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    quota_version INTEGER NOT NULL,
                    total_slots INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    weights_json TEXT NOT NULL,
                    allocated_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fatigue_epoch_head (
                    fan_id TEXT PRIMARY KEY,
                    epoch INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fan_exposure_events (
                    event_id TEXT PRIMARY KEY,
                    fan_id TEXT NOT NULL,
                    show_id TEXT NOT NULL,
                    artist_id TEXT NOT NULL,
                    genre TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    exposed_ts INTEGER NOT NULL,
                    clicked INTEGER NOT NULL,
                    purchased INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_fan_exposures_lookup
                    ON fan_exposure_events (fan_id, exposed_ts);

                CREATE TABLE IF NOT EXISTS rank_chronicles (
                    chronicle_id TEXT PRIMARY KEY,
                    fan_id TEXT NOT NULL,
                    quota_version INTEGER NOT NULL,
                    fatigue_epoch INTEGER NOT NULL,
                    total_slots INTEGER NOT NULL,
                    quota_conserved INTEGER NOT NULL,
                    window_valid INTEGER NOT NULL,
                    checksum TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS feed_page_sessions (
                    session_id TEXT PRIMARY KEY,
                    fan_id TEXT NOT NULL,
                    quota_version INTEGER NOT NULL,
                    next_page_index INTEGER NOT NULL,
                    delivered_count INTEGER NOT NULL,
                    delivered_show_ids_json TEXT NOT NULL,
                    cumulative_tier_counts_json TEXT NOT NULL,
                    cumulative_artist_counts_json TEXT NOT NULL,
                    trailing_genres_json TEXT NOT NULL,
                    candidate_fingerprint TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                """
            )
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO quota_policy_head (
                        id, quota_version, total_slots, updated_at, weights_json, allocated_json
                    ) VALUES (1, 0, 0, ?, '{}', '{}')
                    """,
                    (int(time.time()),),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def read_quota_state(self) -> dict[str, Any]:
        """Fetch current persisted venue quota version and allocation dictionary."""
        with self._open_conn() as conn:
            row = conn.execute(
                "SELECT quota_version, total_slots, updated_at, weights_json, allocated_json "
                "FROM quota_policy_head WHERE id = 1"
            ).fetchone()
            if row is None:
                return {"quota_version": 0, "total_slots": 0, "weights": {}, "allocated": {}}
            return {
                "quota_version": int(row["quota_version"]),
                "total_slots": int(row["total_slots"]),
                "updated_at": int(row["updated_at"]),
                "weights": json.loads(row["weights_json"]),
                "allocated": json.loads(row["allocated_json"]),
            }

    def commit_quota_allocation(
        self,
        expected_version: int,
        total_slots: int,
        weights: dict[str, float],
        allocated: dict[str, int],
        updated_at: int | None = None,
    ) -> tuple[bool, int, str]:
        """Optimistically commit Hamilton-allocated tier quotas into WAL."""
        ts = int(time.time()) if updated_at is None else int(updated_at)
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT quota_version FROM quota_policy_head WHERE id = 1"
                ).fetchone()
                cur_ver = int(row["quota_version"]) if row else 0
                if expected_version != cur_ver:
                    conn.execute("ROLLBACK")
                    return False, cur_ver, f"STALE_QUOTA_VERSION:expected={expected_version},actual={cur_ver}"
                next_ver = cur_ver + 1
                conn.execute(
                    """
                    UPDATE quota_policy_head
                    SET quota_version = ?, total_slots = ?, updated_at = ?, weights_json = ?, allocated_json = ?
                    WHERE id = 1
                    """,
                    (
                        next_ver,
                        int(total_slots),
                        ts,
                        json.dumps(weights, sort_keys=True),
                        json.dumps(allocated, sort_keys=True),
                    ),
                )
                conn.execute("COMMIT")
                return True, next_ver, "COMMITTED"
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def get_fan_epoch(self, fan_id: str) -> int:
        """Read current persisted exposure fatigue epoch for a fan."""
        with self._open_conn() as conn:
            row = conn.execute(
                "SELECT epoch FROM fatigue_epoch_head WHERE fan_id = ?",
                (fan_id,),
            ).fetchone()
            return int(row["epoch"]) if row else 0

    def record_fan_exposures(
        self,
        fan_id: str,
        expected_epoch: int,
        events: list[dict[str, Any]],
    ) -> tuple[bool, int, str]:
        """Append fan exposure logs with optimistic epoch check."""
        now_ts = int(time.time())
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT epoch FROM fatigue_epoch_head WHERE fan_id = ?",
                    (fan_id,),
                ).fetchone()
                cur_epoch = int(row["epoch"]) if row else 0
                if expected_epoch != cur_epoch:
                    conn.execute("ROLLBACK")
                    return False, cur_epoch, f"STALE_FATIGUE_EPOCH:expected={expected_epoch},actual={cur_epoch}"
                next_epoch = cur_epoch + 1
                for idx, ev in enumerate(events):
                    ev_id = str(
                        ev.get("event_id")
                        or canonical_digest({"fan": fan_id, "epoch": next_epoch, "idx": idx, "ev": ev})[:20]
                    )
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO fan_exposure_events (
                            event_id, fan_id, show_id, artist_id, genre, position, exposed_ts, clicked, purchased
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ev_id,
                            fan_id,
                            str(ev["show_id"]),
                            str(ev["artist_id"]),
                            str(ev["genre"]),
                            max(1, int(ev.get("position", 1))),
                            int(ev.get("exposed_ts", now_ts)),
                            1 if ev.get("clicked") else 0,
                            1 if ev.get("purchased") else 0,
                        ),
                    )
                conn.execute(
                    """
                    INSERT INTO fatigue_epoch_head (fan_id, epoch, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(fan_id) DO UPDATE SET epoch = excluded.epoch, updated_at = excluded.updated_at
                    """,
                    (fan_id, next_epoch, now_ts),
                )
                conn.execute("COMMIT")
                return True, next_epoch, "RECORDED"
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def fetch_fan_exposures(self, fan_id: str, since_ts: int) -> tuple[int, list[dict[str, Any]]]:
        """Fetch current fatigue epoch and recent exposure events >= since_ts."""
        with self._open_conn() as conn:
            row = conn.execute(
                "SELECT epoch FROM fatigue_epoch_head WHERE fan_id = ?",
                (fan_id,),
            ).fetchone()
            epoch = int(row["epoch"]) if row else 0
            rows = conn.execute(
                """
                SELECT event_id, fan_id, show_id, artist_id, genre, position, exposed_ts, clicked, purchased
                FROM fan_exposure_events
                WHERE fan_id = ? AND exposed_ts >= ?
                ORDER BY exposed_ts DESC, event_id ASC
                """,
                (fan_id, int(since_ts)),
            ).fetchall()
            return epoch, [dict(r) for r in rows]

    def save_chronicle(
        self,
        chronicle_id: str,
        fan_id: str,
        quota_version: int,
        fatigue_epoch: int,
        total_slots: int,
        quota_conserved: bool,
        window_valid: bool,
        checksum: str,
        payload: dict[str, Any],
    ) -> None:
        """Persist final ranking chronicle and conservation audit result."""
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO rank_chronicles (
                        chronicle_id, fan_id, quota_version, fatigue_epoch, total_slots,
                        quota_conserved, window_valid, checksum, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chronicle_id,
                        fan_id,
                        int(quota_version),
                        int(fatigue_epoch),
                        int(total_slots),
                        1 if quota_conserved else 0,
                        1 if window_valid else 0,
                        checksum,
                        json.dumps(payload, sort_keys=True, ensure_ascii=False),
                        int(time.time()),
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def list_chronicles(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent persisted ranking chronicles."""
        with self._open_conn() as conn:
            rows = conn.execute(
                """
                SELECT chronicle_id, fan_id, quota_version, fatigue_epoch, total_slots,
                       quota_conserved, window_valid, checksum, created_at
                FROM rank_chronicles
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def read_feed_session(self, session_id: str) -> dict[str, Any] | None:
        """Read persisted cross-page feed session cursor state, if present."""
        with self._open_conn() as conn:
            row = conn.execute(
                """
                SELECT session_id, fan_id, quota_version, next_page_index, delivered_count,
                       delivered_show_ids_json, cumulative_tier_counts_json,
                       cumulative_artist_counts_json, trailing_genres_json, candidate_fingerprint
                FROM feed_page_sessions
                WHERE session_id = ?
                """,
                (str(session_id),),
            ).fetchone()
            if row is None:
                return None
            return {
                "session_id": str(row["session_id"]),
                "fan_id": str(row["fan_id"]),
                "quota_version": int(row["quota_version"]),
                "next_page_index": int(row["next_page_index"]),
                "delivered_count": int(row["delivered_count"]),
                "delivered_show_ids": tuple(json.loads(row["delivered_show_ids_json"])),
                "cumulative_tier_counts": {
                    str(k): int(v) for k, v in json.loads(row["cumulative_tier_counts_json"]).items()
                },
                "cumulative_artist_counts": {
                    str(k): int(v) for k, v in json.loads(row["cumulative_artist_counts_json"]).items()
                },
                "trailing_genres": tuple(json.loads(row["trailing_genres_json"])),
                "candidate_fingerprint": str(row["candidate_fingerprint"]),
            }

    def write_feed_session(
        self,
        session_id: str,
        fan_id: str,
        quota_version: int,
        next_page_index: int,
        delivered_show_ids: list[str] | tuple[str, ...],
        cumulative_tier_counts: dict[str, int],
        cumulative_artist_counts: dict[str, int],
        trailing_genres: list[str] | tuple[str, ...],
        candidate_fingerprint: str,
    ) -> None:
        """Persist (or replace) the cross-page feed session cursor and cumulative ledger."""
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO feed_page_sessions (
                        session_id, fan_id, quota_version, next_page_index, delivered_count,
                        delivered_show_ids_json, cumulative_tier_counts_json,
                        cumulative_artist_counts_json, trailing_genres_json,
                        candidate_fingerprint, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        fan_id = excluded.fan_id,
                        quota_version = excluded.quota_version,
                        next_page_index = excluded.next_page_index,
                        delivered_count = excluded.delivered_count,
                        delivered_show_ids_json = excluded.delivered_show_ids_json,
                        cumulative_tier_counts_json = excluded.cumulative_tier_counts_json,
                        cumulative_artist_counts_json = excluded.cumulative_artist_counts_json,
                        trailing_genres_json = excluded.trailing_genres_json,
                        candidate_fingerprint = excluded.candidate_fingerprint,
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(session_id),
                        str(fan_id),
                        int(quota_version),
                        int(next_page_index),
                        len(tuple(delivered_show_ids)),
                        json.dumps(list(delivered_show_ids), ensure_ascii=False),
                        json.dumps({str(k): int(v) for k, v in cumulative_tier_counts.items()}, sort_keys=True),
                        json.dumps(
                            {str(k): int(v) for k, v in cumulative_artist_counts.items()}, sort_keys=True
                        ),
                        json.dumps(list(trailing_genres), ensure_ascii=False),
                        str(candidate_fingerprint),
                        int(time.time()),
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def delete_feed_session(self, session_id: str) -> None:
        """Drop a stale session so the next request replays from page zero."""
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM feed_page_sessions WHERE session_id = ?", (str(session_id),))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
