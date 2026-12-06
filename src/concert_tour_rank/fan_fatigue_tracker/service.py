"""Service facade managing persisted fan exposure epochs and fatigue computation."""

from __future__ import annotations

from ..core.tour_state_db import TourStateDatabase
from .contracts import (
    ExposureEventRecord,
    ExposureRecordRequest,
    ExposureRecordResponse,
    FanFatigueQuery,
    FanFatigueSnapshot,
)
from .fatigue_ledger import compute_fatigue_and_ips_boosts


class FanFatigueTrackerService:
    """Persists fan exposure logs in SQLite WAL and computes time-decayed fatigue multipliers."""

    def __init__(self, db: TourStateDatabase) -> None:
        self._db = db

    def record_exposures(self, request: ExposureRecordRequest) -> ExposureRecordResponse:
        """Record fan exposures with optimistic epoch verification."""
        serialized = [ev.to_dict() for ev in request.events]
        ok, active_epoch, detail = self._db.record_fan_exposures(
            fan_id=request.fan_id,
            expected_epoch=request.expected_epoch,
            events=serialized,
        )
        return ExposureRecordResponse(
            accepted=ok,
            fan_id=request.fan_id,
            active_epoch=active_epoch,
            status=detail,
        )

    def get_fatigue_snapshot(self, query: FanFatigueQuery) -> FanFatigueSnapshot:
        """Load exposures inside [request_ts - window, request_ts] and compute fatigue + IPS boosts."""
        since_ts = query.request_ts - max(0, int(query.window_seconds))
        epoch, rows = self._db.fetch_fan_exposures(query.fan_id, since_ts=since_ts)
        events = [ExposureEventRecord.from_dict(r) for r in rows]
        artist_p, genre_p, boosts, snips_cvr = compute_fatigue_and_ips_boosts(events, query)
        return FanFatigueSnapshot(
            fan_id=query.fan_id,
            fatigue_epoch=epoch,
            artist_penalties=artist_p,
            genre_penalties=genre_p,
            debiased_show_boosts=boosts,
            ips_snips_cvr=snips_cvr,
            event_count=len(events),
        )
