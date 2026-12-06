"""Data contracts for tour ranking chronicle persistence and invariant verification."""

from __future__ import annotations

from dataclasses import dataclass

from ..genre_window_mixer.contracts import RankedTourSlot
from ..ticket_cvr_scorer.contracts import ShowCVRScore
from ..venue_quota_arbiter.contracts import QuotaAllocationPlan


@dataclass(frozen=True)
class ChronicleBuildRequest:
    """Inputs from CVR scorer, quota arbiter, fatigue tracker, and window mixer for audit."""

    fan_id: str
    request_ts: int
    quota_plan: QuotaAllocationPlan
    fatigue_epoch: int
    cvr_scores: tuple[ShowCVRScore, ...]
    ranked_slots: tuple[RankedTourSlot, ...]
    window_size: int
    max_genre_in_window: int
    relaxed_slots_count: int
    session_id: str = ""
    page_index: int = 0
    allocation_mode: str = "SINGLE_PAGE"
    prior_genres: tuple[str, ...] = ()
    delivered_show_ids: tuple[str, ...] = ()
    cumulative_tier_counts: dict[str, int] | None = None
    cumulative_tier_targets: dict[str, int] | None = None
    tier_weights: dict[str, float] | None = None
    excluded_repeats: int = 0
    preceding_show_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChronicleAuditRecord:
    """Verified ranking ledger entry persisted in SQLite WAL."""

    chronicle_id: str
    fan_id: str
    quota_version: int
    fatigue_epoch: int
    total_slots_planned: int
    realized_slots: int
    quota_conserved: bool
    realized_tier_counts: dict[str, int]
    window_strictly_valid: bool
    max_genre_in_any_window: int
    ood_excluded_verified: bool
    checksum: str
    status: str
    session_id: str = ""
    page_index: int = 0
    allocation_mode: str = "SINGLE_PAGE"
    seam_strictly_valid: bool = True
    max_genre_in_seam_window: int = 0
    repeated_show_count: int = 0
    cumulative_tier_aligned: bool = True
    cumulative_tier_debt: dict[str, int] | None = None
