"""Data contracts for cross-page stable concert tour feed pagination.

The paginator sits between ``genre_window_mixer`` (constraint re-ranking) and
``tour_rank_chronicle`` (audit persistence).  A *session* is one fan's continuous
page-flipping stream: the cursor, the already delivered show ids, the cumulative
venue tier slots and the trailing genre window all live in a persisted session
snapshot, so page ``k + 1`` can be delivered without repeating page ``k`` and
without breaking the genre density limit across the page seam.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..genre_window_mixer.contracts import RankedTourSlot
from ..onsale_urgency_curve.contracts import UrgencyAdjustedShow
from ..venue_quota_arbiter.contracts import QuotaAllocationPlan


@dataclass(frozen=True)
class PageCursor:
    """Opaque, session-pinned cursor describing the next page to deliver."""

    session_id: str
    quota_version: int
    next_page_index: int
    delivered_count: int
    delivered_show_ids: tuple[str, ...] = ()
    cumulative_tier_counts: dict[str, int] = field(default_factory=dict)
    cumulative_artist_counts: dict[str, int] = field(default_factory=dict)
    trailing_genres: tuple[str, ...] = ()
    candidate_fingerprint: str = ""
    exhausted: bool = False


@dataclass(frozen=True)
class ArbitratedPick:
    """One seam arbitration decision recorded for the audit ledger."""

    slot_index: int
    show_id: str
    placement_mode: str
    quota_slack: int
    quality_gap: float
    reason: str


@dataclass(frozen=True)
class PageFeedRequest:
    """Request for one page of a fan's stable cross-page tour feed."""

    fan_id: str
    session_id: str
    candidates: tuple[UrgencyAdjustedShow, ...]
    quota_plan: QuotaAllocationPlan
    page_index: int = 0
    page_size: int = 8
    fatigue_epoch: int = 0
    window_size: int = 3
    max_genre_in_window: int = 1
    max_artist_per_feed: int = 2
    quality_gap_tolerance: float = 0.05


@dataclass(frozen=True)
class PageFeedResponse:
    """One delivered page plus the fresh cursor and cross-page audit evidence."""

    fan_id: str
    session_id: str
    page_index: int
    quota_version: int
    fatigue_epoch: int
    slots: tuple[RankedTourSlot, ...]
    cursor: PageCursor
    page_tier_quota: dict[str, int]
    cumulative_tier_targets: dict[str, int]
    cumulative_tier_counts: dict[str, int]
    prior_genres: tuple[str, ...]
    prior_delivered_show_ids: tuple[str, ...]
    seam_strictly_valid: bool
    seam_max_genre_in_window: int
    seam_relaxed_count: int
    excluded_repeats: int
    excluded_ood_or_invalid: int
    arbitration_events: tuple[ArbitratedPick, ...]
    recomputed_pages: int
    status: str


@dataclass(frozen=True)
class FeedSessionSnapshot:
    """Persisted session state used to continue or recompute pagination."""

    session_id: str
    fan_id: str
    quota_version: int
    next_page_index: int
    delivered_count: int
    delivered_show_ids: tuple[str, ...]
    cumulative_tier_counts: dict[str, int]
    cumulative_artist_counts: dict[str, int]
    trailing_genres: tuple[str, ...]
    candidate_fingerprint: str
