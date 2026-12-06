"""Service facade for batch-invariant tour signal building."""

from __future__ import annotations

from typing import Mapping

from .contracts import (
    FanProfile,
    ShowCandidateInput,
    ShowSignalBatchRequest,
    ShowSignalBatchResponse,
    ShowSignalVector,
)
from .signal_features import ReferenceSignalStats, build_single_show_signal


class ShowSignalBuilderService:
    """Builds per-show features with strict isolation between batch elements."""

    def __init__(self, norm_config: Mapping[str, float] | None = None) -> None:
        self._stats = ReferenceSignalStats.from_policy(norm_config or {})

    def build_for_session(
        self,
        fan: FanProfile,
        candidates: tuple[ShowCandidateInput, ...],
    ) -> tuple[ShowSignalVector, ...]:
        """Extract features for one fan session (batch=1)."""
        return tuple(build_single_show_signal(fan, cand, self._stats) for cand in candidates)

    def build_batch(self, request: ShowSignalBatchRequest) -> ShowSignalBatchResponse:
        """Extract features across mixed-length padded fan sessions identically to batch=1."""
        out: dict[str, tuple[ShowSignalVector, ...]] = {}
        valid_count = 0
        pad_count = 0
        for fan, cands in request.sessions:
            vecs = self.build_for_session(fan, cands)
            out[fan.fan_id] = vecs
            for v in vecs:
                if v.is_valid:
                    valid_count += 1
                else:
                    pad_count += 1
        return ShowSignalBatchResponse(
            signals_by_fan=out,
            valid_count=valid_count,
            masked_pad_count=pad_count,
        )
