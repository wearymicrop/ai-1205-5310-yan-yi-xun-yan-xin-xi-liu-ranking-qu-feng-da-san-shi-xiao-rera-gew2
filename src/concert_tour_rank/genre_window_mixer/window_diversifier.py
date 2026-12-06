"""Constrained greedy sliding-window genre diversifier honoring venue tier quotas."""

from __future__ import annotations

from collections import Counter
from typing import Mapping, Sequence

from ..onsale_urgency_curve.contracts import UrgencyAdjustedShow
from .contracts import RankedTourSlot


def check_sliding_window_genre_limit(
    selected_genres: Sequence[str],
    window_size: int,
    max_genre_in_window: int,
) -> tuple[bool, int]:
    """Verify every contiguous window of length window_size respects max_genre_in_window."""
    w = max(1, int(window_size))
    cap = max(1, int(max_genre_in_window))
    if not selected_genres:
        return True, 0
    max_seen = 0
    for i in range(len(selected_genres)):
        win = selected_genres[max(0, i - w + 1) : i + 1]
        cnt = Counter(win).most_common(1)[0][1]
        if cnt > max_seen:
            max_seen = cnt
        if cnt > cap:
            return False, max_seen
    return True, max_seen


def mix_with_genre_window_and_quotas(
    candidates: Sequence[UrgencyAdjustedShow],
    tier_quotas: Mapping[str, int],
    total_feed_slots: int,
    window_size: int = 3,
    max_genre_in_window: int = 1,
    max_artist_per_feed: int = 2,
) -> tuple[list[RankedTourSlot], int, int]:
    """Re-rank valid non-OOD shows subject to venue tier quotas and sliding-window genre diversity."""
    pool: list[UrgencyAdjustedShow] = []
    excluded = 0
    for cand in candidates:
        if not cand.is_valid or cand.is_ood or cand.adjusted_score <= 0.0:
            excluded += 1
            continue
        pool.append(cand)

    # Sort deterministically by descending score, then ascending show_id
    pool.sort(key=lambda c: (-c.adjusted_score, c.show_id))

    target_slots = max(0, int(total_feed_slots))
    if target_slots == 0 or not pool:
        return [], 0, excluded

    remaining_quota = {str(k).upper(): max(0, int(v)) for k, v in tier_quotas.items()}
    w_size = max(1, int(window_size))
    g_cap = max(1, int(max_genre_in_window))
    a_cap = max(1, int(max_artist_per_feed))

    chosen: list[RankedTourSlot] = []
    used_ids: set[str] = set()
    artist_counts: Counter[str] = Counter()
    recent_genres: list[str] = []
    relaxed_count = 0

    for slot_idx in range(1, target_slots + 1):
        available = [c for c in pool if c.show_id not in used_ids]
        if not available:
            break

        trailing = recent_genres[-(w_size - 1) :] if w_size > 1 else []
        trailing_counts = Counter(trailing)

        def fits_window(c: UrgencyAdjustedShow) -> bool:
            return trailing_counts[c.genre] < g_cap and artist_counts[c.artist_id] < a_cap

        def fits_quota(c: UrgencyAdjustedShow) -> bool:
            return remaining_quota.get(c.venue_tier, 0) > 0

        # Priority 1: fits both remaining tier quota and sliding-window genre + artist cap
        pick = next((c for c in available if fits_quota(c) and fits_window(c)), None)
        mode = "STRICT_QUOTA_AND_WINDOW"

        if pick is None:
            # Priority 2: fits tier quota (relaxes genre window to preserve tier quota conservation)
            pick = next((c for c in available if fits_quota(c)), None)
            if pick is not None:
                mode = "QUOTA_PRESERVED_WINDOW_RELAXED"
                relaxed_count += 1

        if pick is None:
            # Priority 3: tier quota supply shortfall -> fill while respecting genre window if possible
            pick = next((c for c in available if fits_window(c)), None)
            if pick is not None:
                mode = "SUPPLY_SHORTFALL_WINDOW_OK"
                relaxed_count += 1

        if pick is None:
            # Priority 4: unconstrained best remaining valid candidate
            pick = available[0]
            mode = "UNCONSTRAINED_FALLBACK"
            relaxed_count += 1

        used_ids.add(pick.show_id)
        artist_counts[pick.artist_id] += 1
        recent_genres.append(pick.genre)
        if remaining_quota.get(pick.venue_tier, 0) > 0:
            remaining_quota[pick.venue_tier] -= 1

        chosen.append(
            RankedTourSlot(
                slot_index=slot_idx,
                show_id=pick.show_id,
                artist_id=pick.artist_id,
                genre=pick.genre,
                venue_tier=pick.venue_tier,
                adjusted_score=pick.adjusted_score,
                winning_rule=pick.winning_rule,
                placement_mode=mode,
            )
        )

    return chosen, relaxed_count, excluded
