"""Conservation, sliding-window diversity, and OOD exclusion audit checks."""

from __future__ import annotations

from collections import Counter
from typing import Sequence

from ..genre_window_mixer.contracts import RankedTourSlot
from ..ticket_cvr_scorer.contracts import ShowCVRScore
from ..venue_quota_arbiter.contracts import QuotaAllocationPlan


def audit_quota_conservation(
    quota_plan: QuotaAllocationPlan,
    ranked_slots: Sequence[RankedTourSlot],
    eligible_tier_supply: Counter[str],
) -> tuple[bool, dict[str, int], str]:
    """Verify Hamilton quota sum conservation and realized tier distribution."""
    allocated = quota_plan.allocated_slots
    sum_conserved = sum(allocated.values()) == quota_plan.total_slots
    realized = Counter(slot.venue_tier for slot in ranked_slots)
    realized_dict = {tier: realized.get(tier, 0) for tier in sorted(set(allocated) | set(realized))}

    if not sum_conserved:
        return False, realized_dict, "QUOTA_PLAN_SUM_MISMATCH"

    # When eligible supply for every tier meets allocated quota, realized tier counts must match
    for tier, target in allocated.items():
        if eligible_tier_supply.get(tier, 0) >= target and realized.get(tier, 0) < target:
            return False, realized_dict, f"UNDERFILLED_TIER_DESPITE_SUPPLY:{tier}"

    return True, realized_dict, "QUOTA_CONSERVED"


def audit_genre_window_and_ood(
    ranked_slots: Sequence[RankedTourSlot],
    cvr_scores: Sequence[ShowCVRScore],
    window_size: int,
    max_genre_in_window: int,
) -> tuple[bool, int, bool]:
    """Check sliding-window genre density and verify zero OOD shows leaked into ranked output."""
    ood_ids = {s.show_id for s in cvr_scores if s.is_ood}
    ranked_ids = {slot.show_id for slot in ranked_slots}
    ood_clean = len(ood_ids & ranked_ids) == 0

    w = max(1, int(window_size))
    cap = max(1, int(max_genre_in_window))
    genres = [slot.genre for slot in ranked_slots]
    max_seen = 0
    strictly_valid = True
    for i in range(len(genres)):
        win = genres[max(0, i - w + 1) : i + 1]
        top_cnt = Counter(win).most_common(1)[0][1]
        if top_cnt > max_seen:
            max_seen = top_cnt
        if top_cnt > cap:
            strictly_valid = False
    return strictly_valid, max_seen, ood_clean


def verify_chronicle_checksum(
    payload: dict[str, object],
    expected_checksum: str,
    digest_fn: object,
) -> bool:
    """Verify persisted chronicle payload matches its cryptographic checksum."""
    if not callable(digest_fn):
        return False
    recomputed = str(digest_fn(payload))
    return recomputed == expected_checksum


def compute_tier_fill_rates(
    allocated_slots: dict[str, int],
    realized_tier_counts: dict[str, int],
) -> dict[str, float]:
    """Compute per-tier realization ratio realized / allocated."""
    rates: dict[str, float] = {}
    for tier in sorted(set(allocated_slots) | set(realized_tier_counts)):
        target = int(allocated_slots.get(tier, 0))
        realized = int(realized_tier_counts.get(tier, 0))
        if target <= 0:
            rates[tier] = 1.0 if realized == 0 else float(realized)
        else:
            rates[tier] = round(realized / target, 6)
    return rates
