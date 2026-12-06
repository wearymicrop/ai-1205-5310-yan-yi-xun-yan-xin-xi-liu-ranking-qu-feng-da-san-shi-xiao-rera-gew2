"""Hamilton / largest-remainder integer slot allocation guaranteeing exact conservation."""

from __future__ import annotations

import math
from typing import Mapping


def allocate_hamilton_quotas(
    total_slots: int,
    tier_weights: Mapping[str, float],
) -> tuple[dict[str, int], dict[str, float], dict[str, float]]:
    """Allocate integer display slots via Hamilton largest-remainder method.

    Guarantees sum(allocated.values()) == max(0, total_slots) for arbitrary positive weights.
    """
    n_slots = max(0, int(total_slots))
    clean_weights = {
        str(tier).upper(): max(0.0, float(w))
        for tier, w in tier_weights.items()
        if math.isfinite(float(w)) and float(w) > 0.0
    }
    if not clean_weights:
        return {}, {}, {}

    weight_sum = sum(clean_weights.values())
    if weight_sum <= 0.0:
        return {t: 0 for t in clean_weights}, {t: 0.0 for t in clean_weights}, {t: 0.0 for t in clean_weights}

    if n_slots == 0:
        return {t: 0 for t in clean_weights}, {t: 0.0 for t in clean_weights}, {t: 0.0 for t in clean_weights}

    exact: dict[str, float] = {}
    floors: dict[str, int] = {}
    remainders: dict[str, float] = {}
    for tier, weight in sorted(clean_weights.items()):
        target = n_slots * (weight / weight_sum)
        fl = int(math.floor(target))
        exact[tier] = round(target, 8)
        floors[tier] = fl
        remainders[tier] = target - fl

    leftover = n_slots - sum(floors.values())
    # Distribute leftover slots by descending fractional remainder, tie-breaking deterministically on tier name
    ranked_tiers = sorted(
        clean_weights.keys(),
        key=lambda t: (-remainders[t], -clean_weights[t], t),
    )
    allocated = dict(floors)
    idx = 0
    while leftover > 0 and ranked_tiers:
        chosen = ranked_tiers[idx % len(ranked_tiers)]
        allocated[chosen] += 1
        leftover -= 1
        idx += 1

    rounded_rem = {t: round(r, 8) for t, r in remainders.items()}
    return allocated, exact, rounded_rem


def compute_quota_rebalance_delta(
    previous_slots: Mapping[str, int],
    target_slots: Mapping[str, int],
) -> dict[str, int]:
    """Compute per-tier signed slot delta between previous and target quota plans."""
    all_tiers = sorted(set(previous_slots) | set(target_slots))
    return {
        tier: int(target_slots.get(tier, 0)) - int(previous_slots.get(tier, 0))
        for tier in all_tiers
    }


def validate_tier_weight_bounds(
    tier_weights: Mapping[str, float],
    min_share: float = 0.0,
    max_share: float = 1.0,
) -> tuple[bool, list[str]]:
    """Verify normalized tier shares fall within [min_share, max_share] policy bounds."""
    clean: dict[str, float] = {}
    for tier, val in tier_weights.items():
        num = float(val)
        if not math.isfinite(num) or num < 0.0:
            return False, [f"INVALID_WEIGHT:{tier}"]
        if num > 0.0:
            clean[str(tier).upper()] = num
    total = sum(clean.values())
    if total <= 0.0:
        return False, ["EMPTY_POSITIVE_WEIGHTS"]
    violations: list[str] = []
    for tier, val in sorted(clean.items()):
        share = val / total
        if share < min_share or share > max_share:
            violations.append(f"SHARE_OUT_OF_BOUNDS:{tier}={share:.4f}")
    return len(violations) == 0, violations
