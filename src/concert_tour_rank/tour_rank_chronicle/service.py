"""Service facade auditing and persisting concert tour ranking chronicles."""

from __future__ import annotations

from collections import Counter

from ..core.tour_state_db import TourStateDatabase, canonical_digest
from .chronicle_verifier import audit_genre_window_and_ood, audit_quota_conservation
from .contracts import ChronicleAuditRecord, ChronicleBuildRequest


class TourRankChronicleService:
    """Audits quota conservation, genre window diversity, and OOD exclusion, persisting to WAL."""

    def __init__(self, db: TourStateDatabase) -> None:
        self._db = db

    def record_and_verify(self, request: ChronicleBuildRequest) -> ChronicleAuditRecord:
        """Audit ranked slots against upstream plans and persist signed chronicle into SQLite WAL."""
        eligible_supply = Counter(
            s.venue_tier for s in request.cvr_scores if s.is_valid and not s.is_ood and s.status_flag != "SOLD_OUT"
        )
        quota_ok, realized_tiers, quota_reason = audit_quota_conservation(
            quota_plan=request.quota_plan,
            ranked_slots=request.ranked_slots,
            eligible_tier_supply=eligible_supply,
        )
        window_ok, max_genre_win, ood_clean = audit_genre_window_and_ood(
            ranked_slots=request.ranked_slots,
            cvr_scores=request.cvr_scores,
            window_size=request.window_size,
            max_genre_in_window=request.max_genre_in_window,
        )

        payload = {
            "fan_id": request.fan_id,
            "request_ts": request.request_ts,
            "quota_version": request.quota_plan.quota_version,
            "fatigue_epoch": request.fatigue_epoch,
            "allocated_slots": request.quota_plan.allocated_slots,
            "realized_tier_counts": realized_tiers,
            "quota_conserved": quota_ok,
            "quota_reason": quota_reason,
            "window_strictly_valid": window_ok,
            "max_genre_in_any_window": max_genre_win,
            "ood_excluded_verified": ood_clean,
            "ranked_show_ids": [s.show_id for s in request.ranked_slots],
        }
        checksum = canonical_digest(payload)
        chronicle_id = "CHR-" + checksum[:12]

        self._db.save_chronicle(
            chronicle_id=chronicle_id,
            fan_id=request.fan_id,
            quota_version=request.quota_plan.quota_version,
            fatigue_epoch=request.fatigue_epoch,
            total_slots=len(request.ranked_slots),
            quota_conserved=quota_ok,
            window_valid=window_ok,
            checksum=checksum,
            payload=payload,
        )

        status = "VERIFIED" if (quota_ok and ood_clean) else f"AUDIT_WARNING:{quota_reason}"
        return ChronicleAuditRecord(
            chronicle_id=chronicle_id,
            fan_id=request.fan_id,
            quota_version=request.quota_plan.quota_version,
            fatigue_epoch=request.fatigue_epoch,
            total_slots_planned=request.quota_plan.total_slots,
            realized_slots=len(request.ranked_slots),
            quota_conserved=quota_ok,
            realized_tier_counts=realized_tiers,
            window_strictly_valid=window_ok,
            max_genre_in_any_window=max_genre_win,
            ood_excluded_verified=ood_clean,
            checksum=checksum,
            status=status,
        )

    def recent_chronicles(self, limit: int = 20) -> list[dict[str, object]]:
        """Return recent ranking chronicles from SQLite WAL."""
        return self._db.list_chronicles(limit=limit)
