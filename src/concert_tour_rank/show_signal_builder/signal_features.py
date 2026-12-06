"""Batch-invariant show feature extraction using fixed reference statistics."""

from __future__ import annotations

import math
from typing import Mapping

from .contracts import FanProfile, ShowCandidateInput, ShowSignalVector


class ReferenceSignalStats:
    """Pre-calibrated population statistics ensuring strict batch=1 vs batch=N invariance."""

    def __init__(
        self,
        artist_pop_mean: float = 72.0,
        artist_pop_std: float = 18.0,
        price_spread_mean: float = 480.0,
        price_spread_std: float = 260.0,
    ) -> None:
        self.artist_pop_mean = float(artist_pop_mean)
        self.artist_pop_std = max(1e-6, float(artist_pop_std))
        self.price_spread_mean = float(price_spread_mean)
        self.price_spread_std = max(1e-6, float(price_spread_std))

    @classmethod
    def from_policy(cls, cfg: Mapping[str, float]) -> "ReferenceSignalStats":
        """Instantiate from rank_policy.json signal_normalization block."""
        return cls(
            artist_pop_mean=float(cfg.get("artist_pop_ref_mean", 72.0)),
            artist_pop_std=float(cfg.get("artist_pop_ref_std", 18.0)),
            price_spread_mean=float(cfg.get("price_spread_ref_mean", 480.0)),
            price_spread_std=float(cfg.get("price_spread_ref_std", 260.0)),
        )


def build_single_show_signal(
    fan: FanProfile,
    show: ShowCandidateInput,
    stats: ReferenceSignalStats,
) -> ShowSignalVector:
    """Compute show features strictly from (fan, show, stats) with zero cross-batch coupling."""
    if not show.is_valid or show.status_flag == "PAD":
        return ShowSignalVector(
            show_id=show.show_id,
            artist_id=show.artist_id,
            genre=show.genre,
            city=show.city,
            venue_tier=show.venue_tier,
            onsale_ts=show.onsale_ts,
            status_flag="PAD",
            remaining_seats=0,
            venue_capacity=0,
            is_valid=False,
            artist_pop_z=0.0,
            fan_genre_affinity=0.0,
            same_city_bonus=0.0,
            scarcity_ratio=0.0,
            price_accessibility=0.0,
            degenerate_flags=("MASKED_PAD",),
        )

    flags: list[str] = []
    genre_clean = show.genre.strip().upper() if show.genre else "UNKNOWN_GENRE"
    if genre_clean == "UNKNOWN_GENRE":
        flags.append("MISSING_GENRE")

    cap = show.venue_capacity
    rem = show.remaining_seats
    if cap <= 0:
        flags.append("ZERO_CAPACITY")
    if rem < 0:
        flags.append("NEGATIVE_REMAINING_SEATS")
    safe_cap = max(1, cap)
    safe_rem = max(0, min(safe_cap, rem))
    # Higher scarcity_ratio means fewer seats left relative to capacity (capped in [0, 1])
    scarcity_ratio = 1.0 - (safe_rem / safe_cap) if cap > 0 else 0.0

    pop = float(show.artist_popularity)
    if not math.isfinite(pop):
        pop = stats.artist_pop_mean
        flags.append("NON_FINITE_POPULARITY")
    artist_pop_z = (pop - stats.artist_pop_mean) / stats.artist_pop_std

    min_p = max(0.0, float(show.min_price_cny))
    max_p = max(min_p, float(show.max_price_cny))
    if show.max_price_cny < show.min_price_cny:
        flags.append("INVERTED_PRICE_BAND")
    # Price accessibility decreases gently for very high floor prices and extreme spreads
    spread = max_p - min_p
    spread_z = (spread - stats.price_spread_mean) / stats.price_spread_std
    price_accessibility = 1.0 / (1.0 + math.exp(max(-30.0, min(30.0, (min_p - 450.0) / 300.0 + 0.25 * spread_z))))

    affinity = float(fan.genre_affinities.get(genre_clean, 0.25))
    affinity = max(0.0, min(1.0, affinity))
    same_city = 1.0 if (fan.home_city and show.city == fan.home_city) else 0.0

    return ShowSignalVector(
        show_id=show.show_id,
        artist_id=show.artist_id,
        genre=genre_clean,
        city=show.city,
        venue_tier=show.venue_tier,
        onsale_ts=show.onsale_ts,
        status_flag=show.status_flag,
        remaining_seats=max(0, rem),
        venue_capacity=max(0, cap),
        is_valid=True,
        artist_pop_z=round(artist_pop_z, 8),
        fan_genre_affinity=round(affinity, 8),
        same_city_bonus=same_city,
        scarcity_ratio=round(scarcity_ratio, 8),
        price_accessibility=round(price_accessibility, 8),
        degenerate_flags=tuple(flags),
    )
