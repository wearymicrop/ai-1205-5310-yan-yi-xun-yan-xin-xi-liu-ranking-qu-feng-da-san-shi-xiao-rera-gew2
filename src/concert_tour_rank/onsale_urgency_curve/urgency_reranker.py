"""Bounded countdown urgency curves and order-independent rule arbitration."""

from __future__ import annotations

import math
from typing import Sequence

from .contracts import UrgencyRuleSpec

RULE_PRIORITY_TABLE: dict[str, int] = {
    "SOLD_OUT_SUPPRESS": 100,
    "OOD_SUPPRESS": 95,
    "POSTPONED_DEMOTE": 85,
    "PRESALE_COUNTDOWN_BOOST": 70,
    "LAST_TICKETS_BOOST": 55,
    "STANDARD": 10,
}


def bounded_countdown_boost(
    request_ts: int,
    onsale_ts: int,
    max_boost: float = 1.38,
    tau_seconds: float = 7200.0,
) -> float:
    """Compute overflow-free urgency boost in [1.0, max_boost] as onsale_ts approaches."""
    tau = max(60.0, float(tau_seconds))
    delta = float(onsale_ts - request_ts)
    if delta < 0.0:
        # Already on sale: smooth gentle decay for recent openings
        decay = math.exp(max(-700.0, delta / (3.0 * tau)))
        return 1.0 + 0.5 * (max_boost - 1.0) * decay
    # Upcoming onsale: peaks near delta=0, safely clamped at exp(-700) for huge deltas
    decay = math.exp(-min(700.0, delta / tau))
    return 1.0 + (max_boost - 1.0) * decay


def arbitrate_urgency_rules(
    status_flag: str,
    is_ood: bool,
    request_ts: int,
    onsale_ts: int,
    remaining_ratio: float,
    tau_seconds: float,
    presale_boost: float,
    last_tickets_boost: float,
    postponed_factor: float,
    sold_out_factor: float,
    custom_rules: Sequence[UrgencyRuleSpec] | None = None,
) -> tuple[float, str, tuple[str, ...]]:
    """Evaluate all applicable urgency/status rules with order-independent priority."""
    candidates: list[UrgencyRuleSpec] = []

    if is_ood:
        candidates.append(
            UrgencyRuleSpec("OOD_SUPPRESS", RULE_PRIORITY_TABLE["OOD_SUPPRESS"], 0.0, "OOD_REJECTED")
        )
    if status_flag == "SOLD_OUT":
        candidates.append(
            UrgencyRuleSpec("SOLD_OUT_SUPPRESS", RULE_PRIORITY_TABLE["SOLD_OUT_SUPPRESS"], sold_out_factor, "SOLD_OUT")
        )
    if status_flag == "POSTPONED":
        candidates.append(
            UrgencyRuleSpec("POSTPONED_DEMOTE", RULE_PRIORITY_TABLE["POSTPONED_DEMOTE"], postponed_factor, "POSTPONED")
        )
    if status_flag == "ACTIVE" and onsale_ts >= request_ts and (onsale_ts - request_ts) <= int(4 * tau_seconds):
        mult = bounded_countdown_boost(request_ts, onsale_ts, max_boost=presale_boost, tau_seconds=tau_seconds)
        candidates.append(
            UrgencyRuleSpec("PRESALE_COUNTDOWN_BOOST", RULE_PRIORITY_TABLE["PRESALE_COUNTDOWN_BOOST"], mult, "ONSALE_SOON")
        )
    if status_flag == "ACTIVE" and 0.0 < remaining_ratio <= 0.12:
        candidates.append(
            UrgencyRuleSpec("LAST_TICKETS_BOOST", RULE_PRIORITY_TABLE["LAST_TICKETS_BOOST"], last_tickets_boost, "SCARCE_SEATS")
        )
    if custom_rules:
        candidates.extend(custom_rules)

    if not candidates:
        candidates.append(
            UrgencyRuleSpec("STANDARD", RULE_PRIORITY_TABLE["STANDARD"], 1.0, "STANDARD")
        )

    # Sort by descending priority then rule_id so rule input permutation never alters winner
    candidates.sort(key=lambda r: (-int(r.priority), r.rule_id))
    winner = candidates[0]
    triggered = tuple(c.rule_id for c in candidates)
    return round(float(winner.multiplier), 8), winner.rule_id, triggered
