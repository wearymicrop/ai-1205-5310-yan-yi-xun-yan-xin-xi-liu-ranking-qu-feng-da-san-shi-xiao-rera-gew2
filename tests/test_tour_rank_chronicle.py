"""Unit tests for tour_rank_chronicle quota conservation and diversity auditing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from concert_tour_rank.core.tour_state_db import TourStateDatabase
from concert_tour_rank.genre_window_mixer.contracts import RankedTourSlot
from concert_tour_rank.ticket_cvr_scorer.contracts import ShowCVRScore
from concert_tour_rank.tour_rank_chronicle import ChronicleBuildRequest, TourRankChronicleService
from concert_tour_rank.venue_quota_arbiter.contracts import QuotaAllocationPlan


def _cvr(sid: str, tier: str, is_ood: bool = False) -> ShowCVRScore:
    return ShowCVRScore(
        sid, "ART", "INDIE_ROCK", tier, 1000, "ACTIVE", 0.5, 0.6, 0.0 if is_ood else 0.55,
        5.0 if is_ood else 1.0, is_ood, True, "OOD_REJECTED" if is_ood else "CALIBRATED_OK",
    )


def _slot(idx: int, sid: str, genre: str, tier: str) -> RankedTourSlot:
    return RankedTourSlot(idx, sid, f"ART-{idx}", genre, tier, 0.6, "STANDARD", "STRICT_QUOTA_AND_WINDOW")


class TestTourRankChronicle(unittest.TestCase):
    """Independent tests for chronicle conservation, window validity, and WAL audit."""

    def test_verified_chronicle_passes_quota_window_and_ood_checks(self) -> None:
        """chronicle verifies exact tier quota conservation and clean sliding window."""
        with tempfile.TemporaryDirectory() as tmp:
            svc = TourRankChronicleService(TourStateDatabase(Path(tmp) / "chr.db"))
            plan = QuotaAllocationPlan(1, 3, {"ARENA": 1, "STADIUM": 1, "LIVEHOUSE": 1}, {}, {}, True)
            cvrs = (_cvr("S1", "ARENA"), _cvr("S2", "STADIUM"), _cvr("S3", "LIVEHOUSE"), _cvr("S-OOD", "ARENA", is_ood=True))
            slots = (_slot(1, "S1", "INDIE_ROCK", "ARENA"), _slot(2, "S2", "JAZZ_FUSION", "STADIUM"), _slot(3, "S3", "MANDOPOP", "LIVEHOUSE"))
            audit = svc.record_and_verify(
                ChronicleBuildRequest("FAN-1", 1775500000, plan, 2, cvrs, slots, 3, 1, 0)
            )
            self.assertEqual(audit.status, "VERIFIED")
            self.assertTrue(audit.quota_conserved)
            self.assertTrue(audit.window_strictly_valid)
            self.assertTrue(audit.ood_excluded_verified)

    def test_detects_underfilled_tier_despite_available_supply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = TourRankChronicleService(TourStateDatabase(Path(tmp) / "chr.db"))
            plan = QuotaAllocationPlan(1, 2, {"ARENA": 1, "STADIUM": 1}, {}, {}, True)
            cvrs = (_cvr("S1", "ARENA"), _cvr("S2", "STADIUM"))
            # Ranked output dropped STADIUM despite supply
            slots = (_slot(1, "S1", "INDIE_ROCK", "ARENA"),)
            audit = svc.record_and_verify(
                ChronicleBuildRequest("FAN-1", 1775500000, plan, 1, cvrs, slots, 3, 1, 0)
            )
            self.assertFalse(audit.quota_conserved)
            self.assertIn("UNDERFILLED_TIER_DESPITE_SUPPLY", audit.status)

    def test_detects_ood_leakage_into_ranked_slots(self) -> None:
        """chronicle flags OOD show leakage if upstream mixer failed to exclude it."""
        with tempfile.TemporaryDirectory() as tmp:
            svc = TourRankChronicleService(TourStateDatabase(Path(tmp) / "chr.db"))
            plan = QuotaAllocationPlan(1, 1, {"ARENA": 1}, {}, {}, True)
            cvrs = (_cvr("S-OOD", "ARENA", is_ood=True),)
            slots = (_slot(1, "S-OOD", "INDIE_ROCK", "ARENA"),)
            audit = svc.record_and_verify(
                ChronicleBuildRequest("FAN-1", 1775500000, plan, 1, cvrs, slots, 3, 1, 0)
            )
            self.assertFalse(audit.ood_excluded_verified)
            self.assertTrue(audit.status.startswith("AUDIT_WARNING"))

    def test_flags_sliding_window_genre_cluster_violation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = TourRankChronicleService(TourStateDatabase(Path(tmp) / "chr.db"))
            plan = QuotaAllocationPlan(1, 2, {"ARENA": 2}, {}, {}, True)
            cvrs = (_cvr("S1", "ARENA"), _cvr("S2", "ARENA"))
            slots = (_slot(1, "S1", "INDIE_ROCK", "ARENA"), _slot(2, "S2", "INDIE_ROCK", "ARENA"))
            audit = svc.record_and_verify(
                ChronicleBuildRequest("FAN-1", 1775500000, plan, 1, cvrs, slots, 3, 1, 1)
            )
            self.assertFalse(audit.window_strictly_valid)
            self.assertEqual(audit.max_genre_in_any_window, 2)

    def test_persists_chronicles_and_lists_recent_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = TourRankChronicleService(TourStateDatabase(Path(tmp) / "chr.db"))
            plan = QuotaAllocationPlan(2, 1, {"LIVEHOUSE": 1}, {}, {}, True)
            cvrs = (_cvr("S1", "LIVEHOUSE"),)
            slots = (_slot(1, "S1", "JAZZ_FUSION", "LIVEHOUSE"),)
            audit = svc.record_and_verify(
                ChronicleBuildRequest("FAN-88", 1775500000, plan, 3, cvrs, slots, 3, 1, 0)
            )
            rows = svc.recent_chronicles(limit=5)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["chronicle_id"], audit.chronicle_id)
            self.assertEqual(rows[0]["quota_version"], 2)
            self.assertEqual(rows[0]["fatigue_epoch"], 3)

    def test_non_conserved_plan_sum_fails_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = TourRankChronicleService(TourStateDatabase(Path(tmp) / "chr.db"))
            bad_plan = QuotaAllocationPlan(1, 5, {"ARENA": 2}, {}, {}, False)
            audit = svc.record_and_verify(
                ChronicleBuildRequest("FAN-1", 1775500000, bad_plan, 0, (_cvr("S1", "ARENA"),), (_slot(1, "S1", "INDIE_ROCK", "ARENA"),), 3, 1, 0)
            )
            self.assertFalse(audit.quota_conserved)


if __name__ == "__main__":
    unittest.main()
