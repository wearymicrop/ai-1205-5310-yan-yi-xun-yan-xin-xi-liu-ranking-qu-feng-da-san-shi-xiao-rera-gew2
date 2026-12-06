"""Unit tests for venue_quota_arbiter Hamilton quota conservation and optimistic locking."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from concert_tour_rank.core.tour_state_db import TourStateDatabase
from concert_tour_rank.venue_quota_arbiter import QuotaCommitRequest, VenueQuotaArbiterService
from concert_tour_rank.venue_quota_arbiter.quota_allocator import allocate_hamilton_quotas


class TestVenueQuotaArbiter(unittest.TestCase):
    """Independent tests for Hamilton largest-remainder allocation and WAL locking."""

    def test_hamilton_largest_remainder_exact_conservation_for_prime_and_fractional_weights(self) -> None:
        """sum of allocated integer slots equals total_slots across prime budgets."""
        weights = {"STADIUM": 0.30, "ARENA": 0.35, "LIVEHOUSE": 0.25, "FESTIVAL": 0.10}
        for total in (1, 3, 7, 11, 13, 29):
            alloc, _, _ = allocate_hamilton_quotas(total, weights)
            self.assertEqual(sum(alloc.values()), total)
            self.assertTrue(all(v >= 0 for v in alloc.values()))

    def test_hamilton_breaks_equal_ties_deterministically(self) -> None:
        """equal remainders distribute leftover slots deterministically without rounding loss."""
        alloc, _, _ = allocate_hamilton_quotas(5, {"STADIUM": 1.0, "ARENA": 1.0, "LIVEHOUSE": 1.0})
        self.assertEqual(sum(alloc.values()), 5)
        self.assertEqual(sorted(alloc.values()), [1, 2, 2])

    def test_optimistic_lock_rejects_stale_quota_version_commit(self) -> None:
        """stale expected_version fails without overwriting committed WAL plan."""
        with tempfile.TemporaryDirectory() as tmp:
            svc = VenueQuotaArbiterService(TourStateDatabase(Path(tmp) / "tour.db"))
            weights = {"STADIUM": 0.4, "ARENA": 0.4, "LIVEHOUSE": 0.2}
            r1 = svc.commit_plan(QuotaCommitRequest(expected_version=0, total_slots=8, tier_weights=weights))
            self.assertTrue(r1.accepted)
            self.assertEqual(r1.quota_version, 1)

            r_stale = svc.commit_plan(QuotaCommitRequest(expected_version=0, total_slots=3, tier_weights=weights))
            self.assertFalse(r_stale.accepted)
            self.assertEqual(r_stale.quota_version, 1)
            self.assertTrue(r_stale.status.startswith("STALE_QUOTA_VERSION"))

            cur = svc.current_plan()
            self.assertEqual(cur.total_slots, 8)
            self.assertTrue(cur.conservation_ok)

    def test_zero_slots_allocates_zero_everywhere_with_conservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = VenueQuotaArbiterService(TourStateDatabase(Path(tmp) / "tour.db"))
            resp = svc.commit_plan(QuotaCommitRequest(0, 0, {"STADIUM": 0.5, "ARENA": 0.5}))
            self.assertTrue(resp.accepted)
            assert resp.plan is not None
            self.assertEqual(sum(resp.plan.allocated_slots.values()), 0)
            self.assertTrue(resp.plan.conservation_ok)

    def test_negative_slots_and_empty_weights_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = VenueQuotaArbiterService(TourStateDatabase(Path(tmp) / "tour.db"))
            r_neg = svc.commit_plan(QuotaCommitRequest(0, -2, {"ARENA": 1.0}))
            self.assertFalse(r_neg.accepted)
            self.assertEqual(r_neg.status, "NEGATIVE_SLOTS_FORBIDDEN")

            r_empty = svc.commit_plan(QuotaCommitRequest(0, 5, {}))
            self.assertFalse(r_empty.accepted)
            self.assertEqual(r_empty.status, "EMPTY_TIER_WEIGHTS")

    def test_quota_persists_across_database_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "reopen.db"
            svc1 = VenueQuotaArbiterService(TourStateDatabase(db_path))
            svc1.commit_plan(QuotaCommitRequest(0, 7, {"STADIUM": 0.3, "ARENA": 0.5, "LIVEHOUSE": 0.2}))
            svc2 = VenueQuotaArbiterService(TourStateDatabase(db_path))
            plan = svc2.current_plan()
            self.assertEqual(plan.quota_version, 1)
            self.assertEqual(sum(plan.allocated_slots.values()), 7)


if __name__ == "__main__":
    unittest.main()
