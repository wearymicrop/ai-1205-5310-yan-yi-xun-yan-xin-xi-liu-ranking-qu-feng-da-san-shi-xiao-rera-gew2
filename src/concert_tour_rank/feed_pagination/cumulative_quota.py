"""Cumulative Hamilton tier quota alignment across pages.

Per-page independent quotas make the page seam collide with the genre window and
let an early page exhaust a single venue tier (only visible on the last page).
Instead the paginator always derives the *next page's* tier quota from the same
Hamilton largest-remainder criterion used by the ranking entry:

    page_quota(t) = hamilton(delivered_total + page_size)[t] - delivered_cumulative[t]

so the cumulative tier distribution of the whole session stays aligned with the
sorting criterion, no matter how many pages the fan flips through.
"""

from __future__ import annotations

from typing import Mapping

from ..venue_quota_arbiter.quota_allocator import allocate_hamilton_quotas


def resolve_tier_weights(
    tier_weights: Mapping[str, float],
    allocated_slots: Mapping[str, int],
    observed_tiers: Mapping[str, int],
) -> dict[str, float]:
    """Pick the normalised tier weights that define the session ranking criterion.

    Ordered fallbacks: explicit quota-plan weights, then the persisted allocated
    slots, then a uniform weight over tiers that actually appear in candidates.
    """
    explicit = {
        str(k).upper(): float(v)
        for k, v in tier_weights.items()
        if float(v) > 0.0
    }
    if explicit:
        return explicit
    persisted = {
        str(k).upper(): float(v)
        for k, v in allocated_slots.items()
        if int(v) > 0
    }
    if persisted:
        return persisted
    return {str(t).upper(): 1.0 for t in observed_tiers}


def cumulative_tier_targets(total_slots: int, tier_weights: Mapping[str, float]) -> dict[str, int]:
    """Hamilton tier allocation for the cumulative slot count of the session."""
    allocated, _, _ = allocate_hamilton_quotas(max(0, int(total_slots)), tier_weights)
    return {str(k).upper(): int(v) for k, v in allocated.items()}


def page_tier_quota(
    delivered_cumulative: Mapping[str, int],
    page_size: int,
    tier_weights: Mapping[str, float],
    tiers: tuple[str, ...] = (),
) -> tuple[dict[str, int], dict[str, int]]:
    """Return the per-tier slots reserved for this page plus the cumulative targets.

    The cumulative target is computed over ``delivered_total + page_size`` so a
    supply-short earlier page never strands slots on later pages.  A negative
    delta (the tier already overshot its cumulative target through seam
    arbitration) is clamped to zero and reported as a quota debt by the caller.
    """
    delivered_total = sum(int(v) for v in delivered_cumulative.values())
    cumulative_slots = delivered_total + max(0, int(page_size))
    targets = cumulative_tier_targets(cumulative_slots, tier_weights)
    for tier in tiers:
        targets.setdefault(str(tier).upper(), 0)
    quota: dict[str, int] = {}
    for tier in targets:
        delta = int(targets[tier]) - int(delivered_cumulative.get(tier, 0))
        quota[tier] = max(0, delta)
    return quota, targets


def slot_benchmark(global_slot: int, tier_weights: Mapping[str, float]) -> dict[str, int]:
    """Hamilton tier allocation for a single global feed position (1-based)."""
    if global_slot <= 0:
        return {}
    allocated, _, _ = allocate_hamilton_quotas(int(global_slot), tier_weights)
    return {str(k).upper(): int(v) for k, v in allocated.items()}


__all__ = [
    "cumulative_tier_targets",
    "page_tier_quota",
    "resolve_tier_weights",
    "slot_benchmark",
]
