"""Exponential-decay fan fatigue scoring and IPS exposure debiasing."""

from __future__ import annotations

import math
from typing import Sequence

from .contracts import ExposureEventRecord, FanFatigueQuery


def exposure_propensity(position: int, eta: float = 0.80, floor: float = 0.06) -> float:
    """Compute position examination probability p(pos) = max(floor, pos^(-eta))."""
    pos = max(1, int(position))
    return max(min(1.0, max(1e-4, float(floor))), min(1.0, float(pos) ** (-max(0.0, float(eta)))))


def compute_fatigue_and_ips_boosts(
    events: Sequence[ExposureEventRecord],
    query: FanFatigueQuery,
) -> tuple[dict[str, float], dict[str, float], dict[str, float], float]:
    """Compute decayed artist/genre fatigue penalties and IPS-debiased show boosts."""
    half_life = max(60.0, float(query.half_life_seconds))
    artist_load: dict[str, float] = {}
    genre_load: dict[str, float] = {}

    show_num: dict[str, float] = {}
    show_den: dict[str, float] = {}
    total_num = 0.0
    total_den = 0.0

    for ev in events:
        age = query.request_ts - ev.exposed_ts
        if age < 0 or age >= query.window_seconds:
            continue
        decay = math.exp(-math.log(2.0) * age / half_life)
        # Clicked-but-unpurchased exposures contribute full fatigue; purchased contributes lower repeat fatigue
        fatigue_unit = decay * (0.4 if ev.purchased else 1.0)
        artist_load[ev.artist_id] = artist_load.get(ev.artist_id, 0.0) + fatigue_unit
        genre_load[ev.genre] = genre_load.get(ev.genre, 0.0) + fatigue_unit

        prop = exposure_propensity(ev.position, eta=query.propensity_eta, floor=query.propensity_floor)
        ips_w = min(16.0, 1.0 / prop)
        outcome = 1.0 if ev.purchased else (0.25 if ev.clicked else 0.0)
        show_num[ev.show_id] = show_num.get(ev.show_id, 0.0) + outcome * ips_w
        show_den[ev.show_id] = show_den.get(ev.show_id, 0.0) + ips_w
        total_num += (1.0 if ev.purchased else 0.0) * ips_w
        total_den += ips_w

    artist_penalties = {
        aid: round(math.exp(-max(0.0, float(query.artist_penalty_gamma)) * load), 8)
        for aid, load in artist_load.items()
    }
    genre_penalties = {
        g: round(math.exp(-max(0.0, float(query.genre_penalty_gamma)) * load), 8)
        for g, load in genre_load.items()
    }
    debiased_boosts = {
        sid: round(1.0 + 0.35 * (show_num[sid] / show_den[sid]), 8)
        for sid in show_den
        if show_den[sid] > 0.0
    }
    snips_cvr = round(total_num / total_den, 8) if total_den > 0.0 else 0.0
    return artist_penalties, genre_penalties, debiased_boosts, snips_cvr


def summarize_genre_exposure_share(
    events: Sequence[ExposureEventRecord],
    request_ts: int,
    window_seconds: int = 86400,
) -> dict[str, float]:
    """Compute normalized genre exposure share inside the active lookback window."""
    counts: dict[str, int] = {}
    total = 0
    for ev in events:
        age = request_ts - ev.exposed_ts
        if 0 <= age < window_seconds:
            g = ev.genre.upper()
            counts[g] = counts.get(g, 0) + 1
            total += 1
    if total == 0:
        return {}
    return {g: round(cnt / total, 6) for g, cnt in sorted(counts.items())}
