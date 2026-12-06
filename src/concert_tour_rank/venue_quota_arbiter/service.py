"""Service facade for Hamilton venue quota allocation and SQLite WAL persistence."""

from __future__ import annotations

from ..core.tour_state_db import TourStateDatabase
from .contracts import QuotaAllocationPlan, QuotaCommitRequest, QuotaCommitResponse
from .quota_allocator import allocate_hamilton_quotas


class VenueQuotaArbiterService:
    """Computes and persists conserved venue tier slot quotas in TourStateDatabase."""

    def __init__(self, db: TourStateDatabase) -> None:
        self._db = db

    def current_plan(self) -> QuotaAllocationPlan:
        """Read active persisted venue quota plan from WAL."""
        state = self._db.read_quota_state()
        allocated = {str(k): int(v) for k, v in state.get("allocated", {}).items()}
        total_slots = int(state.get("total_slots", 0))
        weights = {str(k): float(v) for k, v in state.get("weights", {}).items()}
        _, exact, remainders = allocate_hamilton_quotas(total_slots, weights) if weights else ({}, {}, {})
        conserved = (sum(allocated.values()) == total_slots) if allocated else (total_slots == 0)
        return QuotaAllocationPlan(
            quota_version=int(state.get("quota_version", 0)),
            total_slots=total_slots,
            allocated_slots=allocated,
            exact_targets=exact,
            remainders=remainders,
            conservation_ok=conserved,
            tier_weights=weights,
        )

    def commit_plan(self, request: QuotaCommitRequest) -> QuotaCommitResponse:
        """Compute Hamilton slot quotas and commit with optimistic version lock."""
        if request.total_slots < 0:
            return QuotaCommitResponse(
                accepted=False,
                quota_version=self._db.read_quota_state()["quota_version"],
                plan=None,
                status="NEGATIVE_SLOTS_FORBIDDEN",
            )
        allocated, exact, remainders = allocate_hamilton_quotas(
            total_slots=request.total_slots,
            tier_weights=request.tier_weights,
        )
        if not allocated and request.total_slots > 0:
            return QuotaCommitResponse(
                accepted=False,
                quota_version=self._db.read_quota_state()["quota_version"],
                plan=None,
                status="EMPTY_TIER_WEIGHTS",
            )

        conserved = sum(allocated.values()) == request.total_slots
        ok, active_ver, detail = self._db.commit_quota_allocation(
            expected_version=request.expected_version,
            total_slots=request.total_slots,
            weights={str(k).upper(): float(v) for k, v in request.tier_weights.items()},
            allocated=allocated,
            updated_at=request.updated_at,
        )
        if not ok:
            return QuotaCommitResponse(
                accepted=False,
                quota_version=active_ver,
                plan=None,
                status=detail,
            )
        plan = QuotaAllocationPlan(
            quota_version=active_ver,
            total_slots=request.total_slots,
            allocated_slots=allocated,
            exact_targets=exact,
            remainders=remainders,
            conservation_ok=conserved,
            tier_weights={str(k).upper(): float(v) for k, v in request.tier_weights.items()},
        )
        return QuotaCommitResponse(
            accepted=True,
            quota_version=active_ver,
            plan=plan,
            status="COMMITTED",
        )
