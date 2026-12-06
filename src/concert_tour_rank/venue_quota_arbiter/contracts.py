"""Data contracts for venue tier slot quota allocation and optimistic WAL commits."""

from __future__ import annotations

from dataclasses import dataclass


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


@dataclass(frozen=True)
class QuotaCommitResponse:
    """Outcome of committing a venue tier quota allocation to SQLite WAL."""

    accepted: bool
    quota_version: int
    plan: QuotaAllocationPlan | None
    status: str
