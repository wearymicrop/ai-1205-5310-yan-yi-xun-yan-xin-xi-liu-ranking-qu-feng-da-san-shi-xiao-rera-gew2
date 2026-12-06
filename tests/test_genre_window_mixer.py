"""Unit tests for genre_window_mixer sliding-window diversity and batch invariance."""

from __future__ import annotations

import unittest

from concert_tour_rank.genre_window_mixer import (
    DiversityMixRequest,
    GenreWindowMixerService,
    MixedBatchRequest,
)
from concert_tour_rank.genre_window_mixer.window_diversifier import check_sliding_window_genre_limit
from concert_tour_rank.onsale_urgency_curve.contracts import UrgencyAdjustedShow
from concert_tour_rank.venue_quota_arbiter.contracts import QuotaAllocationPlan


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


def _plan(total: int, alloc: dict[str, int]) -> QuotaAllocationPlan:
    return QuotaAllocationPlan(
        quota_version=1,
        total_slots=total,
        allocated_slots=alloc,
        exact_targets={},
        remainders={},
        conservation_ok=True,
    )


class TestGenreWindowMixer(unittest.TestCase):
    """Independent tests for sliding-window genre diversity and batch invariance."""

    def test_sliding_window_breaks_consecutive_same_genre_cluster(self) -> None:
        svc = GenreWindowMixerService()
        cands = (
            _adj("S1", "INDIE_ROCK", "ARENA", 0.95),
            _adj("S2", "INDIE_ROCK", "STADIUM", 0.92),
            _adj("S3", "FOLK_ACOUSTIC", "LIVEHOUSE", 0.84),
            _adj("S4", "JAZZ_FUSION", "LIVEHOUSE", 0.78),
            _adj("S5", "MANDOPOP", "STADIUM", 0.75),
            _adj("S6", "ELECTRONIC", "ARENA", 0.70),
        )
        plan = _plan(6, {"ARENA": 2, "STADIUM": 2, "LIVEHOUSE": 2})
        resp = svc.mix_single(
            DiversityMixRequest("FAN-1", cands, plan, fatigue_epoch=1, window_size=3, max_genre_in_window=1, total_feed_slots=6)
        )
        genres = [s.genre for s in resp.slots]
        ok, max_seen = check_sliding_window_genre_limit(genres, window_size=3, max_genre_in_window=1)
        self.assertTrue(ok)
        self.assertEqual(max_seen, 1)
        self.assertEqual(resp.relaxed_slots_count, 0)

    def test_batch_one_vs_mixed_length_batch_rerank_invariance(self) -> None:
        """single-request mix matches mixed-length padded batch mix identically."""
        svc = GenreWindowMixerService()
        plan = _plan(4, {"ARENA": 2, "STADIUM": 1, "LIVEHOUSE": 1})
        cands_a = (
            _adj("A1", "INDIE_ROCK", "ARENA", 0.91),
            _adj("A2", "JAZZ_FUSION", "LIVEHOUSE", 0.85),
            _adj("A3", "MANDOPOP", "STADIUM", 0.80),
            _adj("A4", "ELECTRONIC", "ARENA", 0.72),
        )
        cands_a_padded = cands_a + (
            _adj("PAD-1", "UNKNOWN", "ARENA", 0.0, is_valid=False),
            _adj("PAD-2", "UNKNOWN", "STADIUM", 0.0, is_valid=False),
        )
        cands_b = (
            _adj("B1", "FOLK", "ARENA", 0.88),
            _adj("B2", "MANDOPOP", "STADIUM", 0.77),
        )

        single_resp = svc.mix_single(DiversityMixRequest("FAN-A", cands_a, plan, 1, total_feed_slots=4))
        batch_resp = svc.mix_batch(
            MixedBatchRequest(
                requests=(
                    DiversityMixRequest("FAN-A", cands_a_padded, plan, 1, total_feed_slots=4),
                    DiversityMixRequest("FAN-B", cands_b, plan, 1, total_feed_slots=4),
                )
            )
        )
        batched_a = batch_resp.responses_by_fan["FAN-A"]
        self.assertEqual([s.show_id for s in single_resp.slots], [s.show_id for s in batched_a.slots])
        self.assertEqual(batched_a.excluded_ood_or_invalid, 2)

    def test_ood_and_zero_score_shows_are_excluded(self) -> None:
        svc = GenreWindowMixerService()
        cands = (
            _adj("S-OOD", "INDIE_ROCK", "ARENA", 0.99, is_ood=True),
            _adj("S-SOLD", "MANDOPOP", "ARENA", 0.0),
            _adj("S-GOOD", "JAZZ_FUSION", "ARENA", 0.65),
        )
        resp = svc.mix_single(
            DiversityMixRequest("FAN-1", cands, _plan(1, {"ARENA": 1}), 1, total_feed_slots=3)
        )
        self.assertEqual([s.show_id for s in resp.slots], ["S-GOOD"])
        self.assertEqual(resp.excluded_ood_or_invalid, 2)

    def test_tier_quota_preserved_even_when_genre_window_must_relax(self) -> None:
        svc = GenreWindowMixerService()
        cands = (
            _adj("S1", "INDIE_ROCK", "ARENA", 0.90),
            _adj("S2", "INDIE_ROCK", "ARENA", 0.85),
        )
        resp = svc.mix_single(
            DiversityMixRequest("FAN-1", cands, _plan(2, {"ARENA": 2}), 1, window_size=3, max_genre_in_window=1, total_feed_slots=2)
        )
        self.assertEqual(len(resp.slots), 2)
        self.assertEqual(resp.relaxed_slots_count, 1)
        self.assertEqual(resp.slots[1].placement_mode, "QUOTA_PRESERVED_WINDOW_RELAXED")

    def test_empty_candidates_returns_empty_ranked_feed_status(self) -> None:
        svc = GenreWindowMixerService()
        resp = svc.mix_single(DiversityMixRequest("FAN-1", (), _plan(4, {"ARENA": 4}), 0, total_feed_slots=4))
        self.assertEqual(resp.status, "EMPTY_RANKED_FEED")
        self.assertEqual(resp.slots, ())

    def test_artist_cap_limits_same_artist_stops_when_alternatives_exist(self) -> None:
        svc = GenreWindowMixerService()
        cands = (
            _adj("S1", "INDIE_ROCK", "ARENA", 0.95, artist_id="ART-SAME"),
            _adj("S2", "JAZZ_FUSION", "STADIUM", 0.90, artist_id="ART-SAME"),
            _adj("S3", "MANDOPOP", "LIVEHOUSE", 0.85, artist_id="ART-OTHER"),
        )
        resp = svc.mix_single(
            DiversityMixRequest(
                "FAN-1", cands, _plan(2, {"ARENA": 1, "LIVEHOUSE": 1, "STADIUM": 0}),
                1, max_artist_per_feed=1, total_feed_slots=2
            )
        )
        self.assertEqual([s.show_id for s in resp.slots], ["S1", "S3"])


if __name__ == "__main__":
    unittest.main()
