"""Onsale countdown urgency curve and deterministic multi-rule priority arbitration."""

from .contracts import (
    UrgencyAdjustedShow,
    UrgencyRankRequest,
    UrgencyRankResponse,
    UrgencyRuleSpec,
)
from .service import OnsaleUrgencyCurveService

__all__ = [
    "OnsaleUrgencyCurveService",
    "UrgencyAdjustedShow",
    "UrgencyRankRequest",
    "UrgencyRankResponse",
    "UrgencyRuleSpec",
]
