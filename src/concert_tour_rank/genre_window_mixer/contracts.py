"""Data contracts for sliding-window genre diversity mixing and batch invariance."""

from __future__ import annotations

from dataclasses import dataclass

from ..onsale_urgency_curve.contracts import UrgencyAdjustedShow
from ..venue_quota_arbiter.contracts import QuotaAllocationPlan


@dataclass(frozen=True)
class DiversityMixRequest:
    """Single-fan re-ranking request with sliding-window and venue quota constraints."""

    fan_id: str
    candidates: tuple[UrgencyAdjustedShow, ...]
    quota_plan: QuotaAllocationPlan
    fatigue_epoch: int
    window_size: int = 3
    max_genre_in_window: int = 1
    max_artist_per_feed: int = 2
    total_feed_slots: int = 8


@dataclass(frozen=True)
class RankedTourSlot:
    """Final re-ranked concert tour slot with diversity and quota provenance."""

    slot_index: int
    show_id: str
    artist_id: str
    genre: str
    venue_tier: str
    adjusted_score: float
    winning_rule: str
    placement_mode: str


@dataclass(frozen=True)
class DiversityMixResponse:
    """Re-ranked feed output for a single fan request."""

    fan_id: str
    quota_version: int
    fatigue_epoch: int
    slots: tuple[RankedTourSlot, ...]
    relaxed_slots_count: int
    excluded_ood_or_invalid: int
    status: str


@dataclass(frozen=True)
class MixedBatchRequest:
    """Batched fan re-ranking requests for verifying batch=1 vs mixed-length batch invariance."""

    requests: tuple[DiversityMixRequest, ...]


@dataclass(frozen=True)
class MixedBatchResponse:
    """Per-fan re-ranked feeds keyed by fan_id."""

    responses_by_fan: dict[str, DiversityMixResponse]
