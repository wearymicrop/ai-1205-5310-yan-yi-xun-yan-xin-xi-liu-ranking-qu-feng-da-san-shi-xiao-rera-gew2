"""Data contracts for venue tier slot quota allocation and optimistic WAL commits."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class QuotaCommitRequest:
    """Optimistic-locked request to compute and persist Hamilton tier quotas."""

    expected_version: int
    total_slots: int
    tier_weights: dict[str, float]
    updated_at: int | None = None


@dataclass(frozen=True)
class QuotaAllocationPlan:
    """Conserved integer slot allocation across venue tiers."""

    quota_version: int
    total_slots: int
    allocated_slots: dict[str, int]
    exact_targets: dict[str, float]
    remainders: dict[str, float]
    conservation_ok: bool
    # Optional normalised tier weights so cross-page cumulative allocation can be
    # aligned with the same Hamilton ranking criterion that produced this plan.
    tier_weights: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class QuotaCommitResponse:
    """Outcome of committing a venue tier quota allocation to SQLite WAL."""

    accepted: bool
    quota_version: int
    plan: QuotaAllocationPlan | None
    status: str
