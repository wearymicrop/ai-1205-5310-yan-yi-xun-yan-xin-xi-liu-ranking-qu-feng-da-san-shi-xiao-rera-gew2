"""Unit tests for fan_fatigue_tracker IPS debiasing, decay, and epoch locking."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from concert_tour_rank.core.tour_state_db import TourStateDatabase
from concert_tour_rank.fan_fatigue_tracker import (
    ExposureEventRecord,
    ExposureRecordRequest,
    FanFatigueQuery,
    FanFatigueTrackerService,
)
from concert_tour_rank.fan_fatigue_tracker.fatigue_ledger import exposure_propensity


class TestFanFatigueTracker(unittest.TestCase):
    """Independent tests for fan exposure fatigue tracking and IPS debiasing."""

    def test_ips_gives_higher_debiased_boost_to_lower_position_purchase(self) -> None:
        """purchase at position=8 gets higher IPS weight and boosts SNIPS recovery over pos=1."""
        with tempfile.TemporaryDirectory() as tmp:
            svc = FanFatigueTrackerService(TourStateDatabase(Path(tmp) / "tour.db"))
            now = 1775500000
            events = (
                ExposureEventRecord("SHOW-TOP", "ART-1", "INDIE_ROCK", position=1, exposed_ts=now - 600, clicked=True, purchased=False),
                ExposureEventRecord("SHOW-TAIL", "ART-2", "JAZZ_FUSION", position=8, exposed_ts=now - 600, clicked=True, purchased=True),
            )
            svc.record_exposures(ExposureRecordRequest("FAN-1", expected_epoch=0, events=events))
            snap = svc.get_fatigue_snapshot(FanFatigueQuery("FAN-1", request_ts=now))
            self.assertGreater(snap.debiased_show_boosts["SHOW-TAIL"], snap.debiased_show_boosts["SHOW-TOP"])
            self.assertGreater(snap.ips_snips_cvr, 0.5)

    def test_optimistic_epoch_rejects_stale_exposure_write(self) -> None:
        """stale expected_epoch fails without clobbering newer fan exposure epoch."""
        with tempfile.TemporaryDirectory() as tmp:
            svc = FanFatigueTrackerService(TourStateDatabase(Path(tmp) / "tour.db"))
            ev1 = (ExposureEventRecord("S1", "A1", "INDIE_ROCK", 1, 1000, True, False),)
            r1 = svc.record_exposures(ExposureRecordRequest("FAN-1", 0, ev1))
            self.assertTrue(r1.accepted)
            self.assertEqual(r1.active_epoch, 1)

            r_stale = svc.record_exposures(ExposureRecordRequest("FAN-1", 0, ev1))
            self.assertFalse(r_stale.accepted)
            self.assertEqual(r_stale.active_epoch, 1)
            self.assertTrue(r_stale.status.startswith("STALE_FATIGUE_EPOCH"))

    def test_recent_unpurchased_exposure_penalizes_artist_more_than_old_exposure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FanFatigueTrackerService(TourStateDatabase(Path(tmp) / "tour.db"))
            now = 1775500000
            events = (
                ExposureEventRecord("S-REC", "ART-RECENT", "INDIE_ROCK", 1, now - 300, True, False),
                ExposureEventRecord("S-OLD", "ART-OLD", "MANDOPOP", 1, now - 50000, True, False),
            )
            svc.record_exposures(ExposureRecordRequest("FAN-1", 0, events))
            snap = svc.get_fatigue_snapshot(FanFatigueQuery("FAN-1", request_ts=now))
            self.assertLess(snap.artist_penalties["ART-RECENT"], snap.artist_penalties["ART-OLD"])

    def test_exposures_outside_window_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FanFatigueTrackerService(TourStateDatabase(Path(tmp) / "tour.db"))
            now = 1775500000
            events = (
                ExposureEventRecord("S-EXP", "ART-EXP", "INDIE_ROCK", 1, now - 200000, True, False),
            )
            svc.record_exposures(ExposureRecordRequest("FAN-1", 0, events))
            snap = svc.get_fatigue_snapshot(FanFatigueQuery("FAN-1", request_ts=now, window_seconds=86400))
            self.assertEqual(snap.event_count, 0)
            self.assertEqual(snap.artist_penalties, {})

    def test_empty_fan_history_returns_zero_snips_and_no_penalties(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FanFatigueTrackerService(TourStateDatabase(Path(tmp) / "tour.db"))
            snap = svc.get_fatigue_snapshot(FanFatigueQuery("FAN-NEW", request_ts=1775500000))
            self.assertEqual(snap.fatigue_epoch, 0)
            self.assertEqual(snap.ips_snips_cvr, 0.0)
            self.assertEqual(snap.event_count, 0)

    def test_propensity_floor_bounds_extreme_position(self) -> None:
        p = exposure_propensity(position=5000, eta=1.2, floor=0.06)
        self.assertAlmostEqual(p, 0.06, places=6)


if __name__ == "__main__":
    unittest.main()
