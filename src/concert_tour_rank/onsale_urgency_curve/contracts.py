"""Data contracts for onsale countdown urgency multipliers and rule arbitration."""

from __future__ import annotations

from dataclasses import dataclass

from ..fan_fatigue_tracker.contracts import FanFatigueSnapshot
from ..ticket_cvr_scorer.contracts import ShowCVRScore


@dataclass(frozen=True)
class UrgencyRuleSpec:
    """Explicitly prioritized rule governing onsale countdown/status adjustment."""

    rule_id: str
    priority: int
    multiplier: float
    reason_code: str


@dataclass(frozen=True)
class UrgencyRankRequest:
    """Input CVR scores paired with fatigue snapshot and active quota version."""

    fan_id: str
    request_ts: int
    cvr_scores: tuple[ShowCVRScore, ...]
    fatigue: FanFatigueSnapshot
    quota_version: int
    remaining_ratio_by_show: dict[str, float]
    rules_override: tuple[UrgencyRuleSpec, ...] | None = None


@dataclass(frozen=True)
class UrgencyAdjustedShow:
    """Show score adjusted by countdown urgency, fatigue decay, and IPS exposure boost."""

    show_id: str
    artist_id: str
    genre: str
    venue_tier: str
    calibrated_pcvr: float
    urgency_multiplier: float
    fatigue_multiplier: float
    ips_boost: float
    adjusted_score: float
    winning_rule: str
    triggered_rules: tuple[str, ...]
    is_valid: bool
    is_ood: bool


@dataclass(frozen=True)
class UrgencyRankResponse:
    """Urgency-adjusted show list ready for sliding-window genre mixing."""

    fan_id: str
    quota_version: int
    fatigue_epoch: int
    adjusted_shows: tuple[UrgencyAdjustedShow, ...]
    status: str
