"""Service facade executing sliding-window genre mixing with strict batch isolation."""

from __future__ import annotations

from .contracts import (
    DiversityMixRequest,
    DiversityMixResponse,
    MixedBatchRequest,
    MixedBatchResponse,
)
from .window_diversifier import mix_with_genre_window_and_quotas


class GenreWindowMixerService:
    """Re-ranks urgency-adjusted concert candidates per fan without cross-request leakage."""

    def mix_single(self, request: DiversityMixRequest) -> DiversityMixResponse:
        """Re-rank one fan's candidate list under venue quotas and sliding-window genre bounds."""
        slots, relaxed, excluded = mix_with_genre_window_and_quotas(
            candidates=request.candidates,
            tier_quotas=request.quota_plan.allocated_slots,
            total_feed_slots=request.total_feed_slots,
            window_size=request.window_size,
            max_genre_in_window=request.max_genre_in_window,
            max_artist_per_feed=request.max_artist_per_feed,
        )
        status = "OK" if slots else "EMPTY_RANKED_FEED"
        return DiversityMixResponse(
            fan_id=request.fan_id,
            quota_version=request.quota_plan.quota_version,
            fatigue_epoch=request.fatigue_epoch,
            slots=tuple(slots),
            relaxed_slots_count=relaxed,
            excluded_ood_or_invalid=excluded,
            status=status,
        )

    def mix_batch(self, batch: MixedBatchRequest) -> MixedBatchResponse:
        """Re-rank multiple fan sessions identically to invoking mix_single individually."""
        responses: dict[str, DiversityMixResponse] = {}
        for req in batch.requests:
            responses[req.fan_id] = self.mix_single(req)
        return MixedBatchResponse(responses_by_fan=responses)
