"""Cross-page seam-aware constrained paginator.

The paginator delivers consecutive pages of one fan session.  Unlike a
stateless per-page mixer it threads the *whole delivered stream* through the
session state:

* prior delivered show ids are removed from the pool, so a show delivered on
  page ``k`` can never reappear on a later page;
* the trailing ``window_size - 1`` genres of the delivered stream are prepended
  to this page's window, so the genre density cap holds *across the page seam*
  and every page is audited against that combined stream;
* artist consumption is counted over the whole feed, matching
  ``max_artist_per_feed``;
* the page tier quota is derived from cumulative Hamilton targets rather than a
  standalone per-page quota, so multi-page cumulative tiers stay aligned with
  the ranking criterion.

When no remaining candidate fits both the seam window and the page tier quota,
the slot is arbitrated on *future tier surplus/quality tradeoff* first and
*quality gap* second: the candidate whose deferral starves the cumulative tier
ledger the least wins, with adjusted score and then ``show_id`` breaking ties.
Every such decision is written to the arbitration ledger.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Mapping, Sequence

from ..genre_window_mixer.contracts import RankedTourSlot
from ..genre_window_mixer.window_diversifier import check_sliding_window_genre_limit
from ..onsale_urgency_curve.contracts import UrgencyAdjustedShow
from .contracts import ArbitratedPick
from .cumulative_quota import page_tier_quota, resolve_tier_weights
from .cumulative_quota import slot_benchmark as _slot_benchmark


@dataclass
class SessionState:
    """Delivered-stream state threaded across pages of one fan session."""

    delivered_show_ids: tuple[str, ...] = ()
    tier_counts: tuple[tuple[str, int], ...] = ()
    artist_counts: tuple[tuple[str, int], ...] = ()
    trailing_genres: tuple[str, ...] = ()

    @property
    def delivered_count(self) -> int:
        return len(self.delivered_show_ids)

    def tier_count_map(self) -> dict[str, int]:
        return {tier: int(cnt) for tier, cnt in self.tier_counts}

    def artist_count_map(self) -> dict[str, int]:
        return {artist: int(cnt) for artist, cnt in self.artist_counts}


@dataclass(frozen=True)
class PageComputation:
    """One page result plus the post-page session state and audit evidence."""

    slots: tuple[RankedTourSlot, ...]
    next_state: SessionState
    page_tier_quota: dict[str, int]
    cumulative_tier_targets: dict[str, int]
    prior_genres: tuple[str, ...]
    seam_strictly_valid: bool
    seam_max_genre_in_window: int
    seam_relaxed_count: int
    excluded_repeats: int
    excluded_ood_or_invalid: int
    arbitration_events: tuple[ArbitratedPick, ...]


def filtered_pool(
    candidates: Sequence[UrgencyAdjustedShow],
) -> tuple[list[UrgencyAdjustedShow], int]:
    """Drop invalid/OOD/non-positive shows and sort by score then show id."""
    pool: list[UrgencyAdjustedShow] = []
    excluded = 0
    for cand in candidates:
        if not cand.is_valid or cand.is_ood or cand.adjusted_score <= 0.0:
            excluded += 1
            continue
        pool.append(cand)
    pool.sort(key=lambda c: (-c.adjusted_score, c.show_id))
    return pool, excluded


def _trailing_genre_counts(
    prior_genres: Sequence[str],
    page_genres: Sequence[str],
    w_size: int,
) -> Counter[str]:
    """Genre counts of the trailing seam window a new pick would join."""
    stream = list(prior_genres) + list(page_genres)
    tail = stream[-(w_size - 1) :] if w_size > 1 else []
    return Counter(tail)


def deferred_tier_cost(
    tier: str,
    tier_counts: Mapping[str, int],
    page_tier_gain: Mapping[str, int],
    global_slot: int,
    tier_weights: Mapping[str, float],
    slot_cache: dict[int, dict[str, int]],
    horizon: int = 4,
) -> float:
    """Future slot debt (in slots) of deferring ``tier`` for the current pick.

    Slots a tier is *already behind* its Hamilton criterion consume future page
    capacity that can no longer be used by other tiers; the cost is therefore
    negative for a healthy tier (it has slack to lend) and grows in magnitude as
    a tier is starved.  We evaluate the surplus trajectory over the next
    ``horizon`` positions and sum it, so arbitration prefers the tier whose
    deferral starves the cumulative ledger the least.
    """
    borrowed = tier_counts.get(tier, 0) + page_tier_gain.get(tier, 0) + 1
    cost = 0.0
    for delta in range(0, horizon):
        pos = global_slot + delta
        if pos <= 0:
            continue
        if pos not in slot_cache:
            slot_cache[pos] = _slot_benchmark(pos, tier_weights)
        benchmark = int(slot_cache[pos].get(tier, 0))
        cost += float(benchmark - borrowed)
    return round(cost, 6)


def compute_page(
    state: SessionState,
    pool: Sequence[UrgencyAdjustedShow],
    tier_weights: Mapping[str, float],
    page_size: int,
    window_size: int,
    max_genre_in_window: int,
    max_artist_per_feed: int,
    quality_gap_tolerance: float,
) -> PageComputation:
    """Compute exactly one page continuing from ``state``."""
    w_size = max(1, int(window_size))
    g_cap = max(1, int(max_genre_in_window))
    a_cap = max(1, int(max_artist_per_feed))
    page_sz = max(0, int(page_size))

    tier_counts = state.tier_count_map()
    artist_counts = state.artist_count_map()
    delivered = set(state.delivered_show_ids)
    prior_genres = tuple(state.trailing_genres)
    excluded_repeats = sum(1 for c in pool if c.show_id in delivered)

    tier_set = tuple(sorted({c.venue_tier for c in pool}))
    page_quota, _ = page_tier_quota(
        delivered_cumulative=tier_counts,
        page_size=page_sz,
        tier_weights=tier_weights,
        tiers=tier_set,
    )
    # Per-slot global Hamilton benchmark: after the pick at global position
    # ``delivered_count + slot_idx`` the cumulative tier counts may never exceed
    # the criterion allocation for that slot count.  Page boundaries therefore
    # never re-introduce a standalone per-page quota.
    page_tier_gain: Counter[str] = Counter()
    benchmark_cache: dict[int, dict[str, int]] = {}

    def tier_benchmark(global_slot: int) -> dict[str, int]:
        if global_slot not in benchmark_cache:
            benchmark_cache[global_slot] = _slot_benchmark(global_slot, tier_weights)
        return benchmark_cache[global_slot]

    chosen: list[RankedTourSlot] = []
    page_genres: list[str] = []
    arbitration: list[ArbitratedPick] = []
    relaxed = 0

    for slot_idx in range(1, page_sz + 1):
        available = [c for c in pool if c.show_id not in delivered]
        if not available:
            break
        trailing = _trailing_genre_counts(prior_genres, page_genres, w_size)
        global_slot = state.delivered_count + slot_idx
        slot_benchmark = tier_benchmark(global_slot)

        def fits_window(c: UrgencyAdjustedShow) -> bool:
            return trailing[c.genre] < g_cap and artist_counts.get(c.artist_id, 0) < a_cap

        def quota_slack_after(c: UrgencyAdjustedShow) -> int:
            used = tier_counts.get(c.venue_tier, 0) + page_tier_gain.get(c.venue_tier, 0) + 1
            return int(slot_benchmark.get(c.venue_tier, 0)) - used

        def fits_quota(c: UrgencyAdjustedShow) -> bool:
            return quota_slack_after(c) >= 0

        feasible = [c for c in available if fits_window(c)]
        strict = [c for c in feasible if fits_quota(c)]

        pick: UrgencyAdjustedShow
        event: ArbitratedPick | None = None
        if strict:
            pick = strict[0]
            mode = "STRICT_QUOTA_AND_SEAM_WINDOW"
        else:
            # Seam window is kept hard; cumulative tier quota is deferred.  The
            # arbitration hierarchy uses the *surplus mass* implied by deferring
            # each tier, not the binary slack of a single slot: a tier that is
            # already at its cumulative target must borrow the fewest future
            # slots (its deficit is repaid by the least number of later pages).
            best_quality = feasible[0].adjusted_score if feasible else 0.0
            scoring_pool = feasible if feasible else available
            scored: list[tuple[float, int, float, str, UrgencyAdjustedShow]] = []
            for cand in scoring_pool:
                defer_cost = deferred_tier_cost(
                    tier=cand.venue_tier,
                    tier_counts=tier_counts,
                    page_tier_gain=page_tier_gain,
                    global_slot=global_slot,
                    tier_weights=tier_weights,
                    slot_cache=benchmark_cache,
                )
                scored.append((defer_cost, quota_slack_after(cand), cand.adjusted_score, cand.show_id, cand))
            scored.sort(key=lambda item: (item[0], -item[1], -item[2], item[3]))
            defer_cost, surplus, score, _sid, pick = scored[0]
            gap = round(best_quality - score, 12)
            if feasible:
                mode = "SEAM_WINDOW_PRESERVED_TIER_QUOTA_DEFERRED"
                reason = "TIER_QUOTA_EXHAUSTED" if gap > quality_gap_tolerance else "QUALITY_GAP_WITHIN_TOLERANCE"
            else:
                # No candidate can join the seam window without breaching the
                # genre or artist cap (pure supply shortage).  The window is
                # already breached, so record the fallback reason explicitly.
                mode = "UNCONSTRAINED_FALLBACK"
                reason = "NO_SEAM_WINDOW_FEASIBLE_CANDIDATE"
            relaxed += 1
            event = ArbitratedPick(
                slot_index=slot_idx,
                show_id=pick.show_id,
                placement_mode=mode,
                quota_slack=int(surplus),
                quality_gap=max(0.0, gap) if feasible else 0.0,
                reason=reason,
            )

        delivered.add(pick.show_id)
        artist_counts[pick.artist_id] = artist_counts.get(pick.artist_id, 0) + 1
        page_genres.append(pick.genre)
        page_tier_gain[pick.venue_tier] += 1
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
        if event is not None:
            arbitration.append(event)

    full_stream = list(prior_genres) + page_genres
    trailing_after = tuple(full_stream[-(w_size - 1):]) if w_size > 1 else ()
    seam_valid, max_seen = True, 0
    if full_stream:
        seam_valid, max_seen = check_sliding_window_genre_limit(
            full_stream, window_size=w_size, max_genre_in_window=g_cap
        )

    for slot in chosen:
        tier_counts[slot.venue_tier] = tier_counts.get(slot.venue_tier, 0) + 1
    final_global_slot = state.delivered_count + len(chosen)
    final_targets = tier_benchmark(final_global_slot) if final_global_slot > 0 else {}
    for tier in tier_set:
        final_targets.setdefault(tier, 0)
    next_state = SessionState(
        delivered_show_ids=tuple(state.delivered_show_ids) + tuple(s.show_id for s in chosen),
        tier_counts=tuple(sorted(tier_counts.items())),
        artist_counts=tuple(sorted(artist_counts.items())),
        trailing_genres=trailing_after,
    )

    return PageComputation(
        slots=tuple(chosen),
        next_state=next_state,
        page_tier_quota=page_quota,
        cumulative_tier_targets={str(k): int(v) for k, v in final_targets.items()},
        prior_genres=prior_genres,
        seam_strictly_valid=seam_valid,
        seam_max_genre_in_window=max_seen,
        seam_relaxed_count=relaxed,
        excluded_repeats=excluded_repeats,
        excluded_ood_or_invalid=0,
        arbitration_events=tuple(arbitration),
    )


def replay_to_page(
    candidates: Sequence[UrgencyAdjustedShow],
    allocated_slots: Mapping[str, int],
    tier_weights: Mapping[str, float],
    page_size: int,
    target_page_index: int,
    start_state: SessionState | None = None,
    start_page_index: int = 0,
    window_size: int = 3,
    max_genre_in_window: int = 1,
    max_artist_per_feed: int = 2,
    quality_gap_tolerance: float = 0.05,
) -> tuple[PageComputation, int]:
    """Replay pages ``start_page_index .. target_page_index`` and return the last.

    Returns ``(page_computation, pages_recomputed)``.  ``pages_recomputed`` is the
    number of pages replayed before (and including) the target page; a cursor
    continuation that starts exactly at the target page recomputes one page.
    """
    pool, excluded = filtered_pool(candidates)
    weights = resolve_tier_weights(
        tier_weights=tier_weights,
        allocated_slots=allocated_slots,
        observed_tiers={c.venue_tier for c in pool},
    )
    state = start_state or SessionState()
    page_sz = max(0, int(page_size))
    first = max(0, int(start_page_index))
    target = max(first, int(target_page_index))
    recomputed = 0
    last: PageComputation | None = None
    for page_idx in range(first, target + 1):
        last = compute_page(
            state=state,
            pool=pool,
            tier_weights=weights,
            page_size=page_sz,
            window_size=window_size,
            max_genre_in_window=max_genre_in_window,
            max_artist_per_feed=max_artist_per_feed,
            quality_gap_tolerance=quality_gap_tolerance,
        )
        state = last.next_state
        recomputed += 1
    assert last is not None
    return (
        PageComputation(
            slots=last.slots,
            next_state=last.next_state,
            page_tier_quota=last.page_tier_quota,
            cumulative_tier_targets=last.cumulative_tier_targets,
            prior_genres=last.prior_genres,
            seam_strictly_valid=last.seam_strictly_valid,
            seam_max_genre_in_window=last.seam_max_genre_in_window,
            seam_relaxed_count=last.seam_relaxed_count,
            excluded_repeats=last.excluded_repeats,
            excluded_ood_or_invalid=excluded,
            arbitration_events=last.arbitration_events,
        ),
        recomputed,
    )


__all__ = [
    "PageComputation",
    "SessionState",
    "compute_page",
    "filtered_pool",
    "replay_to_page",
]
