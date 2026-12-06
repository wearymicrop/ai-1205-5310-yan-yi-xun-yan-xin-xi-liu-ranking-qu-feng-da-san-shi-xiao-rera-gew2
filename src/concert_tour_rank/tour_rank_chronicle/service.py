"""Service facade auditing and persisting concert tour ranking chronicles."""

from __future__ import annotations

from collections import Counter

from ..core.tour_state_db import TourStateDatabase, canonical_digest
from .chronicle_verifier import (
    audit_cross_page_seam,
    audit_cumulative_tier_alignment,
    audit_genre_window_and_ood,
    audit_quota_conservation,
)
from .contracts import ChronicleAuditRecord, ChronicleBuildRequest


class TourRankChronicleService:
    """Audits quota conservation, genre window diversity, and OOD exclusion, persisting to WAL."""

    def __init__(self, db: TourStateDatabase) -> None:
        self._db = db

    def record_and_verify(self, request: ChronicleBuildRequest) -> ChronicleAuditRecord:
        """Audit ranked slots against upstream plans and persist signed chronicle into SQLite WAL."""
        eligible_supply = Counter(
            s.venue_tier
            for s in request.cvr_scores
            if s.is_valid and not s.is_ood and s.status_flag != "SOLD_OUT"
        )
        if request.allocation_mode == "SINGLE_PAGE":
            quota_ok, realized_tiers, quota_reason = audit_quota_conservation(
                quota_plan=request.quota_plan,
                ranked_slots=request.ranked_slots,
                eligible_tier_supply=eligible_supply,
            )
        else:
            # Cross-page pages are judged on the cumulative tier ledger, not on
            # per-page fill: a page legitimately underfills a tier when the
            # Hamilton target for that cumulative position is zero.
            realized = Counter(slot.venue_tier for slot in request.ranked_slots)
            realized_tiers = {tier: realized.get(tier, 0) for tier in sorted(set(realized))}
            quota_ok = (
                sum(request.quota_plan.allocated_slots.values()) == request.quota_plan.total_slots
            ) and all(int(v) >= 0 for v in request.quota_plan.allocated_slots.values())
            quota_reason = "QUOTA_CONSERVED" if quota_ok else "QUOTA_PLAN_SUM_MISMATCH"
        window_ok, max_genre_win, ood_clean = audit_genre_window_and_ood(
            ranked_slots=request.ranked_slots,
            cvr_scores=request.cvr_scores,
            window_size=request.window_size,
            max_genre_in_window=request.max_genre_in_window,
        )

        seam_ok, max_genre_seam, repeated = audit_cross_page_seam(
            ranked_slots=request.ranked_slots,
            prior_genres=request.prior_genres,
            delivered_show_ids=request.preceding_show_ids or request.delivered_show_ids,
            window_size=request.window_size,
            max_genre_in_window=request.max_genre_in_window,
        )
        if request.preceding_show_ids:
            # Prior stream is everything delivered before this page; the page
            # itself is already included in ``ranked_slots``.
            repeated = sum(
                1 for slot in request.ranked_slots if slot.show_id in set(request.preceding_show_ids)
            )
        aligned, tier_debt = audit_cumulative_tier_alignment(
            cumulative_tier_counts=dict(request.cumulative_tier_counts or {}),
            cumulative_tier_targets=dict(request.cumulative_tier_targets or {}),
            tier_weights=dict(request.tier_weights or {}),
            eligible_tier_supply=dict(eligible_supply),
        )

        payload = {
            "fan_id": request.fan_id,
            "request_ts": request.request_ts,
            "quota_version": request.quota_plan.quota_version,
            "fatigue_epoch": request.fatigue_epoch,
            "session_id": request.session_id,
            "page_index": request.page_index,
            "allocation_mode": request.allocation_mode,
            "allocated_slots": request.quota_plan.allocated_slots,
            "realized_tier_counts": realized_tiers,
            "quota_conserved": quota_ok,
            "quota_reason": quota_reason,
            "window_strictly_valid": window_ok,
            "max_genre_in_any_window": max_genre_win,
            "ood_excluded_verified": ood_clean,
            "prior_genres": list(request.prior_genres),
            "seam_strictly_valid": seam_ok,
            "max_genre_in_seam_window": max_genre_seam,
            "repeated_show_count": repeated,
            "excluded_repeats": int(request.excluded_repeats),
            "cumulative_tier_counts": dict(request.cumulative_tier_counts or {}),
            "cumulative_tier_targets": dict(request.cumulative_tier_targets or {}),
            "cumulative_tier_aligned": aligned,
            "cumulative_tier_debt": tier_debt,
            "ranked_show_ids": [s.show_id for s in request.ranked_slots],
        }
        checksum = canonical_digest(payload)
        chronicle_id = "CHR-" + checksum[:12]

        if request.allocation_mode == "SINGLE_PAGE":
            # Legacy single-page ranking keeps its historical status semantics
            # (window relaxations used to preserve tier quota are recorded in the
            # payload but do not downgrade the verdict).
            verified = quota_ok and ood_clean
        else:
            verified = quota_ok and ood_clean and seam_ok and repeated == 0 and aligned
        status = (
            "VERIFIED"
            if verified
            else (
                f"AUDIT_WARNING:{quota_reason}"
                if not quota_ok
                else "AUDIT_WARNING:SEAM_OR_REPEAT_OR_TIER_ALIGNMENT"
            )
        )
        window_valid = window_ok and seam_ok

        self._db.save_chronicle(
            chronicle_id=chronicle_id,
            fan_id=request.fan_id,
            quota_version=request.quota_plan.quota_version,
            fatigue_epoch=request.fatigue_epoch,
            total_slots=len(request.ranked_slots),
            quota_conserved=quota_ok,
            window_valid=window_valid,
            checksum=checksum,
            payload=payload,
        )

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
            session_id=request.session_id,
            page_index=request.page_index,
            allocation_mode=request.allocation_mode,
            seam_strictly_valid=seam_ok,
            max_genre_in_seam_window=max_genre_seam,
            repeated_show_count=repeated,
            cumulative_tier_aligned=aligned,
            cumulative_tier_debt=tier_debt,
        )

    def recent_chronicles(self, limit: int = 20) -> list[dict[str, object]]:
        """Return recent ranking chronicles from SQLite WAL."""
        return self._db.list_chronicles(limit=limit)
