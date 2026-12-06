"""Service facade delivering one page of a stable cross-page tour feed.

Cursoring rules:
* a fresh session replays pages ``0 .. page_index`` from genesis;
* a live cursor continues exactly at ``next_page_index`` with one page recompute;
* a cursor asked for a *later* page replays only the gap (still deterministic);
* an earlier re-request replays from genesis but never regresses the cursor;
* if the upstream ``quota_version`` or the candidate pool changes, the cursor,
  cumulative tier ledger and seam window are thrown away as a whole and every
  requested page is recomputed from page zero — half-page results are never
  reused.
"""

from __future__ import annotations

from typing import Iterable

from ..core.tour_state_db import TourStateDatabase, canonical_digest
from ..onsale_urgency_curve.contracts import UrgencyAdjustedShow
from .contracts import (
    FeedSessionSnapshot,
    PageCursor,
    PageFeedRequest,
    PageFeedResponse,
)
from .seamer import SessionState, replay_to_page


def candidates_fingerprint(candidates: Iterable[UrgencyAdjustedShow]) -> str:
    """Stable digest of the candidate pool that determines page composition."""
    rows = sorted(
        (
            c.show_id,
            c.artist_id,
            c.genre,
            c.venue_tier,
            round(float(c.adjusted_score), 8),
            bool(c.is_valid),
            bool(c.is_ood),
        )
        for c in candidates
    )
    return canonical_digest(rows)


class FeedPaginationService:
    """Delivers cross-page stable tour feeds with cursor and cumulative tier state."""

    def __init__(self, db: TourStateDatabase | None = None) -> None:
        self._db = db
        self._memory_sessions: dict[str, dict[str, object]] = {}

    # ---------------------------- session storage ----------------------------
    def _load_session(self, session_id: str) -> dict[str, object] | None:
        if self._db is None:
            return self._memory_sessions.get(session_id)
        return self._db.read_feed_session(session_id)

    def _store_session(self, snapshot: FeedSessionSnapshot) -> None:
        if self._db is None:
            self._memory_sessions[snapshot.session_id] = {
                "session_id": snapshot.session_id,
                "fan_id": snapshot.fan_id,
                "quota_version": snapshot.quota_version,
                "next_page_index": snapshot.next_page_index,
                "delivered_count": snapshot.delivered_count,
                "delivered_show_ids": snapshot.delivered_show_ids,
                "cumulative_tier_counts": dict(snapshot.cumulative_tier_counts),
                "cumulative_artist_counts": dict(snapshot.cumulative_artist_counts),
                "trailing_genres": snapshot.trailing_genres,
                "candidate_fingerprint": snapshot.candidate_fingerprint,
            }
            return
        self._db.write_feed_session(
            session_id=snapshot.session_id,
            fan_id=snapshot.fan_id,
            quota_version=snapshot.quota_version,
            next_page_index=snapshot.next_page_index,
            delivered_show_ids=snapshot.delivered_show_ids,
            cumulative_tier_counts=snapshot.cumulative_tier_counts,
            cumulative_artist_counts=snapshot.cumulative_artist_counts,
            trailing_genres=snapshot.trailing_genres,
            candidate_fingerprint=snapshot.candidate_fingerprint,
        )

    def _drop_session(self, session_id: str) -> None:
        if self._db is None:
            self._memory_sessions.pop(session_id, None)
            return
        self._db.delete_feed_session(session_id)

    def get_session(self, session_id: str) -> FeedSessionSnapshot | None:
        """Expose current persisted session snapshot (diagnostics / API)."""
        raw = self._load_session(session_id)
        if raw is None:
            return None
        return FeedSessionSnapshot(
            session_id=str(raw["session_id"]),
            fan_id=str(raw["fan_id"]),
            quota_version=int(raw["quota_version"]),
            next_page_index=int(raw["next_page_index"]),
            delivered_count=int(raw["delivered_count"]),
            delivered_show_ids=tuple(raw["delivered_show_ids"]),
            cumulative_tier_counts={str(k): int(v) for k, v in dict(raw["cumulative_tier_counts"]).items()},
            cumulative_artist_counts={str(k): int(v) for k, v in dict(raw["cumulative_artist_counts"]).items()},
            trailing_genres=tuple(raw["trailing_genres"]),
            candidate_fingerprint=str(raw["candidate_fingerprint"]),
        )

    # -------------------------------- delivery -------------------------------
    def deliver_page(self, request: PageFeedRequest) -> PageFeedResponse:
        """Deliver ``request.page_index`` continuing any live session cursor."""
        if request.page_index < 0:
            raise ValueError("page_index must be >= 0")
        fingerprint = candidates_fingerprint(request.candidates)
        quota_version = int(request.quota_plan.quota_version)
        raw = self._load_session(request.session_id)

        start_state = SessionState()
        start_page = 0
        recomputed_reason = "REPLAYED_FROM_GENESIS"

        if raw is not None:
            same_owner = str(raw["fan_id"]) == request.fan_id
            same_quota = int(raw["quota_version"]) == quota_version
            same_pool = str(raw["candidate_fingerprint"]) == fingerprint
            next_page = int(raw["next_page_index"])
            if not (same_owner and same_quota and same_pool):
                self._drop_session(request.session_id)
                if not same_quota:
                    recomputed_reason = "RECOMPUTED_ON_QUOTA_VERSION_CHANGE"
                elif not same_pool:
                    recomputed_reason = "RECOMPUTED_ON_CANDIDATE_CHANGE"
                else:
                    recomputed_reason = "RECOMPUTED_ON_SESSION_OWNER_CHANGE"
            elif request.page_index < next_page:
                # Earlier page re-request: deterministic replay, cursor untouched.
                recomputed_reason = "REPLAYED_EARLIER_PAGE"
            else:
                start_state = SessionState(
                    delivered_show_ids=tuple(raw["delivered_show_ids"]),
                    tier_counts=tuple(sorted(dict(raw["cumulative_tier_counts"]).items())),
                    artist_counts=tuple(sorted(dict(raw["cumulative_artist_counts"]).items())),
                    trailing_genres=tuple(raw["trailing_genres"]),
                )
                start_page = next_page
                recomputed_reason = "CURSOR_CONTINUED" if request.page_index == next_page else "CURSOR_SKIPPED_AHEAD"

        computation, recomputed_pages = replay_to_page(
            candidates=request.candidates,
            allocated_slots=request.quota_plan.allocated_slots,
            tier_weights=getattr(request.quota_plan, "tier_weights", {}) or {},
            page_size=request.page_size,
            target_page_index=request.page_index,
            start_state=start_state,
            start_page_index=start_page,
            window_size=request.window_size,
            max_genre_in_window=request.max_genre_in_window,
            max_artist_per_feed=request.max_artist_per_feed,
            quality_gap_tolerance=request.quality_gap_tolerance,
        )

        state = computation.next_state
        tier_counts = state.tier_count_map()
        artist_counts = state.artist_count_map()
        exhausted = len(computation.slots) == 0
        # Shows already delivered *before* this page (repeats must be zero
        # against this set).
        page_len = len(computation.slots)
        prior_delivered = tuple(state.delivered_show_ids[: len(state.delivered_show_ids) - page_len])

        cursor = PageCursor(
            session_id=request.session_id,
            quota_version=quota_version,
            next_page_index=request.page_index + 1,
            delivered_count=state.delivered_count,
            delivered_show_ids=state.delivered_show_ids,
            cumulative_tier_counts=tier_counts,
            cumulative_artist_counts=artist_counts,
            trailing_genres=state.trailing_genres,
            candidate_fingerprint=fingerprint,
            exhausted=exhausted,
        )

        # An earlier re-request replays deterministically but must not regress the
        # live cursor: report the persisted session cursor instead of the replayed
        # historical one.
        if (
            raw is not None
            and request.page_index < int(raw["next_page_index"])
            and str(raw["fan_id"]) == request.fan_id
            and int(raw["quota_version"]) == quota_version
            and str(raw["candidate_fingerprint"]) == fingerprint
        ):
            cursor = PageCursor(
                session_id=request.session_id,
                quota_version=int(raw["quota_version"]),
                next_page_index=int(raw["next_page_index"]),
                delivered_count=int(raw["delivered_count"]),
                delivered_show_ids=tuple(raw["delivered_show_ids"]),
                cumulative_tier_counts={str(k): int(v) for k, v in dict(raw["cumulative_tier_counts"]).items()},
                cumulative_artist_counts={str(k): int(v) for k, v in dict(raw["cumulative_artist_counts"]).items()},
                trailing_genres=tuple(raw["trailing_genres"]),
                candidate_fingerprint=str(raw["candidate_fingerprint"]),
                exhausted=False,
            )

        # Only a forward-or-equal request owns the persisted cursor.  An earlier
        # page replay for a still-advanced session must not regress it.
        if raw is None or request.page_index >= int(raw["next_page_index"]):
            self._store_session(
                FeedSessionSnapshot(
                    session_id=request.session_id,
                    fan_id=request.fan_id,
                    quota_version=quota_version,
                    next_page_index=cursor.next_page_index,
                    delivered_count=cursor.delivered_count,
                    delivered_show_ids=cursor.delivered_show_ids,
                    cumulative_tier_counts=cursor.cumulative_tier_counts,
                    cumulative_artist_counts=cursor.cumulative_artist_counts,
                    trailing_genres=cursor.trailing_genres,
                    candidate_fingerprint=fingerprint,
                )
            )

        if exhausted:
            status = "EMPTY_PAGE" if recomputed_reason == "CURSOR_CONTINUED" else f"EMPTY_PAGE:{recomputed_reason}"
        elif recomputed_reason == "CURSOR_CONTINUED":
            status = "PAGE_OK:CURSOR_CONTINUED"
        else:
            status = f"PAGE_OK:{recomputed_reason}"

        return PageFeedResponse(
            fan_id=request.fan_id,
            session_id=request.session_id,
            page_index=request.page_index,
            quota_version=quota_version,
            fatigue_epoch=request.fatigue_epoch,
            slots=computation.slots,
            cursor=cursor,
            page_tier_quota=computation.page_tier_quota,
            cumulative_tier_targets=computation.cumulative_tier_targets,
            cumulative_tier_counts=tier_counts,
            prior_genres=computation.prior_genres,
            prior_delivered_show_ids=prior_delivered,
            seam_strictly_valid=computation.seam_strictly_valid,
            seam_max_genre_in_window=computation.seam_max_genre_in_window,
            seam_relaxed_count=computation.seam_relaxed_count,
            excluded_repeats=computation.excluded_repeats,
            excluded_ood_or_invalid=computation.excluded_ood_or_invalid,
            arbitration_events=computation.arbitration_events,
            recomputed_pages=recomputed_pages,
            status=status,
        )
