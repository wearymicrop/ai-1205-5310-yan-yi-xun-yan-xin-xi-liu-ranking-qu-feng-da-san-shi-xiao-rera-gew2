"""Unit tests for cross-page stable feed pagination, seam diversity, and quota recomputation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from concert_tour_rank.feed_pagination import (
    FeedPaginationService,
    PageFeedRequest,
    candidates_fingerprint,
)
from concert_tour_rank.feed_pagination.seamer import filtered_pool, replay_to_page
from concert_tour_rank.genre_window_mixer.window_diversifier import check_sliding_window_genre_limit
from concert_tour_rank.onsale_urgency_curve.contracts import UrgencyAdjustedShow
from concert_tour_rank.venue_quota_arbiter.contracts import QuotaAllocationPlan
from concert_tour_rank.venue_quota_arbiter.quota_allocator import allocate_hamilton_quotas


GENRES = ("INDIE_ROCK", "MANDOPOP", "JAZZ_FUSION", "FOLK_ACOUSTIC", "ELECTRONIC")
TIERS = ("STADIUM", "ARENA", "LIVEHOUSE", "FESTIVAL")
WEIGHTS = {"STADIUM": 0.30, "ARENA": 0.35, "LIVEHOUSE": 0.25, "FESTIVAL": 0.10}


def _adj(
    show_id: str,
    genre: str,
    tier: str,
    score: float,
    artist_id: str | None = None,
    is_valid: bool = True,
    is_ood: bool = False,
) -> UrgencyAdjustedShow:
    return UrgencyAdjustedShow(
        show_id=show_id,
        artist_id=artist_id or f"ART-{show_id}",
        genre=genre,
        venue_tier=tier,
        calibrated_pcvr=score,
        urgency_multiplier=1.0,
        fatigue_multiplier=1.0,
        ips_boost=1.0,
        adjusted_score=score,
        winning_rule="STANDARD",
        triggered_rules=("STANDARD",),
        is_valid=is_valid,
        is_ood=is_ood,
    )


def _wide_pool(n: int = 30, artist_stride: int = 100) -> tuple[UrgencyAdjustedShow, ...]:
    """Wide pool with enough genre/tier/artist supply to fill several pages."""
    return tuple(
        _adj(
            f"S{i:02d}",
            GENRES[i % len(GENRES)],
            TIERS[i % len(TIERS)],
            0.99 - i * 0.01,
            artist_id=f"ART-{i % artist_stride}",
        )
        for i in range(n)
    )


def _plan(total: int = 8, version: int = 1, tier_weights: dict[str, float] | None = None) -> QuotaAllocationPlan:
    weights = dict(tier_weights or WEIGHTS)
    allocated, _, _ = allocate_hamilton_quotas(total, weights)
    return QuotaAllocationPlan(
        quota_version=version,
        total_slots=total,
        allocated_slots=allocated,
        exact_targets={},
        remainders={},
        conservation_ok=True,
        tier_weights=weights,
    )


class TestFeedPagination(unittest.TestCase):
    """Cross-page cursor, seam diversity, cumulative quota, and recompute semantics."""

    def test_pages_never_repeat_prior_shows_and_seam_window_holds(self) -> None:
        svc = FeedPaginationService()
        cands = _wide_pool(n=40)
        plan = _plan(8)
        seen: list[str] = []
        for page in range(4):
            resp = svc.deliver_page(
                PageFeedRequest(
                    fan_id="FAN-1",
                    session_id="SESS-1",
                    candidates=cands,
                    quota_plan=plan,
                    page_index=page,
                    page_size=8,
                    window_size=3,
                    max_genre_in_window=1,
                    max_artist_per_feed=2,
                )
            )
            ids = [s.show_id for s in resp.slots]
            self.assertEqual(len(ids), 8)
            self.assertEqual(set(ids) & set(seen), set())
            seen.extend(ids)
            self.assertTrue(resp.seam_strictly_valid)
            self.assertEqual(resp.seam_max_genre_in_window, 1)
            # Cursor continuation recomputes exactly one page.
            self.assertEqual(resp.recomputed_pages, 1)
            self.assertTrue(resp.status.startswith("PAGE_OK") or resp.status == "EMPTY_PAGE")

    def test_paused_session_resumes_with_one_page_recompute(self) -> None:
        """A session interrupted after page 1 must recompute only the requested page."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "pages.db"
            from concert_tour_rank.core.tour_state_db import TourStateDatabase

            db = TourStateDatabase(db_path)
            cands = _wide_pool()
            plan = _plan(8)

            first = FeedPaginationService(db).deliver_page(
                PageFeedRequest("FAN-1", "SESS-R", cands, plan, page_index=0, page_size=4)
            )
            self.assertEqual(first.recomputed_pages, 1)

            # Fresh service instance (server restart) reads the persisted cursor.
            resumed = FeedPaginationService(db).deliver_page(
                PageFeedRequest("FAN-1", "SESS-R", cands, plan, page_index=1, page_size=4)
            )
            self.assertEqual(resumed.recomputed_pages, 1)
            self.assertEqual(resumed.status, "PAGE_OK:CURSOR_CONTINUED")
            self.assertEqual(len(set(s.show_id for s in resumed.slots) & set(s.show_id for s in first.slots)), 0)
            snap = FeedPaginationService(db).get_session("SESS-R")
            self.assertIsNotNone(snap)
            assert snap is not None
            self.assertEqual(snap.next_page_index, 2)
            self.assertEqual(snap.delivered_count, 8)

    def test_quota_version_bump_recomputes_whole_session_no_half_page_reuse(self) -> None:
        """Upstream quota version change must discard cursor + cumulative ledger entirely."""
        svc = FeedPaginationService()
        cands = _wide_pool()
        plan_v1 = _plan(8, version=1, tier_weights={"STADIUM": 0.6, "ARENA": 0.4, "LIVEHOUSE": 0.0, "FESTIVAL": 0.0})
        page0 = svc.deliver_page(PageFeedRequest("FAN-1", "S-V", cands, plan_v1, page_index=0, page_size=4))
        self.assertEqual(len(page0.slots), 4)

        plan_v2 = _plan(8, version=2, tier_weights={"LIVEHOUSE": 0.5, "FESTIVAL": 0.5})
        page1 = svc.deliver_page(PageFeedRequest("FAN-1", "S-V", cands, plan_v2, page_index=1, page_size=4))
        # Fully recomputed from genesis: the ledger cannot contain page-0 state.
        self.assertEqual(page1.recomputed_pages, 2)
        self.assertEqual(page1.status, "PAGE_OK:RECOMPUTED_ON_QUOTA_VERSION_CHANGE")
        self.assertNotEqual(
            page1.cumulative_tier_counts,
            page0.cursor.cumulative_tier_counts,
        )
        delivered = [s.show_id for s in page0.slots] + [s.show_id for s in page1.slots]
        self.assertEqual(len(delivered), len(set(delivered)))

    def test_earlier_page_replay_is_deterministic_and_does_not_regress_cursor(self) -> None:
        svc = FeedPaginationService()
        cands = _wide_pool()
        plan = _plan(8)
        p0 = svc.deliver_page(PageFeedRequest("FAN-1", "S-E", cands, plan, page_index=0, page_size=4))
        p1 = svc.deliver_page(PageFeedRequest("FAN-1", "S-E", cands, plan, page_index=1, page_size=4))
        replay = svc.deliver_page(PageFeedRequest("FAN-1", "S-E", cands, plan, page_index=0, page_size=4))
        self.assertEqual([s.show_id for s in replay.slots], [s.show_id for s in p0.slots])
        self.assertEqual(replay.status, "PAGE_OK:REPLAYED_EARLIER_PAGE")
        # The response cursor reflects the live session, not the historical replay.
        self.assertEqual(replay.cursor.next_page_index, 2)
        self.assertEqual(replay.cursor.delivered_show_ids, p1.cursor.delivered_show_ids)
        snap = svc.get_session("S-E")
        assert snap is not None
        self.assertEqual(snap.next_page_index, 2)
        self.assertEqual(snap.delivered_show_ids, p1.cursor.delivered_show_ids)

    def test_cumulative_tiers_track_hamilton_targets_across_pages(self) -> None:
        """Multi-page cumulative tier counts follow the same Hamilton criterion as ranking."""
        cands = _wide_pool(n=40, artist_stride=10)
        plan = _plan(8)
        comp, pages = replay_to_page(
            candidates=cands,
            allocated_slots=plan.allocated_slots,
            tier_weights=plan.tier_weights,
            page_size=8,
            target_page_index=1,
            window_size=3,
            max_genre_in_window=1,
            max_artist_per_feed=2,
        )
        self.assertEqual(pages, 2)
        cumulative = comp.next_state.tier_count_map()
        expected, _, _ = allocate_hamilton_quotas(16, plan.tier_weights)
        # Balanced arbitration keeps cumulative tiers within one slot of target.
        for tier, target in expected.items():
            self.assertLessEqual(abs(int(cumulative.get(tier, 0)) - target), 1, tier)

    def test_arbitration_ledger_records_slack_and_quality_gap(self) -> None:
        svc = FeedPaginationService()
        # Only ARENA tier supply remains after the quota is spent.
        cands = (
            _adj("A1", "INDIE_ROCK", "ARENA", 0.95),
            _adj("A2", "MANDOPOP", "ARENA", 0.90),
            _adj("A3", "JAZZ_FUSION", "ARENA", 0.85),
            _adj("A4", "FOLK_ACOUSTIC", "ARENA", 0.80),
            _adj("A5", "ELECTRONIC", "ARENA", 0.75),
        )
        plan = QuotaAllocationPlan(1, 3, {"ARENA": 1, "STADIUM": 2}, {}, {}, True, {"ARENA": 0.25, "STADIUM": 0.75})
        resp = svc.deliver_page(
            PageFeedRequest("FAN-1", "S-A", cands, plan, page_index=0, page_size=3, window_size=3, max_genre_in_window=1)
        )
        self.assertEqual(len(resp.slots), 3)
        self.assertGreaterEqual(len(resp.arbitration_events), 1)
        for ev in resp.arbitration_events:
            self.assertIn(ev.reason, {"TIER_QUOTA_EXHAUSTED", "QUALITY_GAP_WITHIN_TOLERANCE", "NO_SEAM_WINDOW_FEASIBLE_CANDIDATE"})
            self.assertGreaterEqual(ev.quality_gap, 0.0)
        self.assertTrue(resp.seam_strictly_valid)

    def test_seam_window_is_checked_against_prior_page_genres(self) -> None:
        cands = (
            _adj("P0-1", "INDIE_ROCK", "ARENA", 0.95),
            _adj("P0-2", "JAZZ_FUSION", "STADIUM", 0.90),
            _adj("P1-1", "JAZZ_FUSION", "ARENA", 0.88),
            _adj("P1-2", "MANDOPOP", "LIVEHOUSE", 0.80),
            _adj("P1-3", "INDIE_ROCK", "STADIUM", 0.70),
        )
        plan = _plan(4)
        svc = FeedPaginationService()
        p0 = svc.deliver_page(PageFeedRequest("FAN-1", "S-SEAM", cands, plan, page_index=0, page_size=2, max_artist_per_feed=10))
        p1 = svc.deliver_page(PageFeedRequest("FAN-1", "S-SEAM", cands, plan, page_index=1, page_size=2, max_artist_per_feed=10))
        p0_genres = [s.genre for s in p0.slots]
        p1_genres = [s.genre for s in p1.slots]
        self.assertEqual(p0_genres, ["INDIE_ROCK", "JAZZ_FUSION"])
        # P1-1 (JAZZ_FUSION) would repeat the trailing seam genre; the paginator
        # must skip it and take the next compatible candidate instead.
        self.assertNotIn("P1-1", [s.show_id for s in p1.slots])
        ok, max_seen = check_sliding_window_genre_limit(p0_genres + p1_genres, window_size=3, max_genre_in_window=1)
        self.assertTrue(ok)
        self.assertEqual(max_seen, 1)
        self.assertTrue(p1.seam_strictly_valid)

    def test_ood_invalid_candidates_are_excluded_before_pagination(self) -> None:
        svc = FeedPaginationService()
        cands = (
            _adj("OK-1", "INDIE_ROCK", "ARENA", 0.9),
            _adj("OOD-1", "JAZZ_FUSION", "STADIUM", 0.99, is_ood=True),
            _adj("PAD-1", "UNKNOWN", "ARENA", 0.0, is_valid=False),
        )
        resp = svc.deliver_page(PageFeedRequest("FAN-1", "S-OOD", cands, _plan(2), page_index=0, page_size=3))
        self.assertEqual([s.show_id for s in resp.slots], ["OK-1"])
        self.assertEqual(resp.excluded_ood_or_invalid, 2)

    def test_empty_page_marks_cursor_exhausted(self) -> None:
        svc = FeedPaginationService()
        cands = (_adj("ONLY", "INDIE_ROCK", "ARENA", 0.9),)
        plan = _plan(2)
        svc.deliver_page(PageFeedRequest("FAN-1", "S-EMPTY", cands, plan, page_index=0, page_size=1))
        exhausted = svc.deliver_page(PageFeedRequest("FAN-1", "S-EMPTY", cands, plan, page_index=1, page_size=1))
        self.assertEqual(exhausted.slots, ())
        self.assertEqual(exhausted.status, "EMPTY_PAGE")
        self.assertTrue(exhausted.cursor.exhausted)

    def test_candidate_pool_change_triggers_full_recompute(self) -> None:
        svc = FeedPaginationService()
        plan = _plan(6)
        cands_a = _wide_pool(n=20)
        p0 = svc.deliver_page(PageFeedRequest("FAN-1", "S-POOL", cands_a, plan, page_index=0, page_size=3))
        cands_b = cands_a + (_adj("NEW-1", "JAZZ_FUSION", "LIVEHOUSE", 0.5),)
        p1 = svc.deliver_page(PageFeedRequest("FAN-1", "S-POOL", cands_b, plan, page_index=1, page_size=3))
        self.assertEqual(p1.status, "PAGE_OK:RECOMPUTED_ON_CANDIDATE_CHANGE")
        self.assertEqual(p1.recomputed_pages, 2)
        self.assertEqual(candidates_fingerprint(cands_a) != candidates_fingerprint(cands_b), True)

    def test_negative_page_index_rejected(self) -> None:
        svc = FeedPaginationService()
        with self.assertRaises(ValueError):
            svc.deliver_page(PageFeedRequest("FAN-1", "S-NEG", (), _plan(2), page_index=-1, page_size=2))

    def test_in_memory_and_db_sessions_are_equivalent(self) -> None:
        cands = _wide_pool()
        plan = _plan(6)
        with tempfile.TemporaryDirectory() as tmp:
            from concert_tour_rank.core.tour_state_db import TourStateDatabase

            db_svc = FeedPaginationService(TourStateDatabase(Path(tmp) / "eq.db"))
            mem_svc = FeedPaginationService()
            for page in (0, 1):
                db_resp = db_svc.deliver_page(PageFeedRequest("FAN-1", "S-EQ", cands, plan, page_index=page, page_size=3))
                mem_resp = mem_svc.deliver_page(PageFeedRequest("FAN-1", "S-EQ", cands, plan, page_index=page, page_size=3))
                self.assertEqual([s.show_id for s in db_resp.slots], [s.show_id for s in mem_resp.slots])
                self.assertEqual(db_resp.cumulative_tier_counts, mem_resp.cumulative_tier_counts)
                self.assertEqual(db_resp.seam_max_genre_in_window, mem_resp.seam_max_genre_in_window)


if __name__ == "__main__":
    unittest.main()
