"""Unit tests for show_signal_builder feature extraction and batch invariance."""

from __future__ import annotations

import math
import unittest

from concert_tour_rank.show_signal_builder import (
    FanProfile,
    ShowCandidateInput,
    ShowSignalBatchRequest,
    ShowSignalBuilderService,
)


def _fan(fid: str = "FAN-1") -> FanProfile:
    return FanProfile(
        fan_id=fid,
        home_city="SHANGHAI",
        genre_affinities={"INDIE_ROCK": 0.90, "JAZZ_FUSION": 0.75},
    )


def _show(sid: str = "SHOW-1", genre: str = "INDIE_ROCK", city: str = "SHANGHAI") -> ShowCandidateInput:
    return ShowCandidateInput(
        show_id=sid,
        artist_id="ART-1",
        tour_title="测试巡演",
        genre=genre,
        city=city,
        venue_tier="ARENA",
        venue_capacity=10000,
        remaining_seats=500,
        artist_popularity=85.0,
        min_price_cny=380.0,
        max_price_cny=980.0,
        onsale_ts=1775501000,
    )


class TestShowSignalBuilder(unittest.TestCase):
    """Independent tests for show_signal_builder contracts and batch invariance."""

    def test_batch_one_vs_mixed_length_padded_batch_invariance(self) -> None:
        """batch=1 single-show signals match mixed-length padded batch within 1e-9."""
        svc = ShowSignalBuilderService()
        fan_a = _fan("FAN-A")
        fan_b = _fan("FAN-B")
        s1 = _show("S1", "INDIE_ROCK", "SHANGHAI")
        s2 = _show("S2", "JAZZ_FUSION", "HANGZHOU")

        single_a = svc.build_for_session(fan_a, (s1,))
        batch_resp = svc.build_batch(
            ShowSignalBatchRequest(
                sessions=(
                    (fan_a, (s1, ShowCandidateInput.padding_slot("PAD-1"), ShowCandidateInput.padding_slot("PAD-2"))),
                    (fan_b, (s2, s1)),
                ),
                request_ts=1775500000,
            )
        )
        batched_a = batch_resp.signals_by_fan["FAN-A"][0]
        self.assertEqual(batch_resp.masked_pad_count, 2)
        self.assertEqual(batch_resp.valid_count, 3)
        for v1, v2 in zip(single_a[0].as_feature_tuple(), batched_a.as_feature_tuple()):
            self.assertAlmostEqual(v1, v2, places=9)

    def test_zero_capacity_and_negative_seats_handled_without_div_zero(self) -> None:
        svc = ShowSignalBuilderService()
        deg = ShowCandidateInput(
            show_id="S-DEG",
            artist_id="A",
            tour_title="Deg",
            genre="",
            city="SHANGHAI",
            venue_tier="LIVEHOUSE",
            venue_capacity=0,
            remaining_seats=-10,
            artist_popularity=70.0,
            min_price_cny=300.0,
            max_price_cny=200.0,
            onsale_ts=100,
        )
        vec = svc.build_for_session(_fan(), (deg,))[0]
        self.assertTrue(vec.is_valid)
        self.assertEqual(vec.scarcity_ratio, 0.0)
        self.assertIn("ZERO_CAPACITY", vec.degenerate_flags)
        self.assertIn("NEGATIVE_REMAINING_SEATS", vec.degenerate_flags)
        self.assertIn("INVERTED_PRICE_BAND", vec.degenerate_flags)

    def test_padding_slot_produces_masked_zero_vector(self) -> None:
        svc = ShowSignalBuilderService()
        pad = ShowCandidateInput.padding_slot()
        vec = svc.build_for_session(_fan(), (pad,))[0]
        self.assertFalse(vec.is_valid)
        self.assertEqual(vec.as_feature_tuple(), (0.0, 0.0, 0.0, 0.0, 0.0))
        self.assertIn("MASKED_PAD", vec.degenerate_flags)

    def test_same_city_bonus_and_genre_affinity_mapping(self) -> None:
        svc = ShowSignalBuilderService()
        v_local = svc.build_for_session(_fan(), (_show("S-LOC", "INDIE_ROCK", "SHANGHAI"),))[0]
        v_away = svc.build_for_session(_fan(), (_show("S-AWY", "FOLK", "BEIJING"),))[0]
        self.assertEqual(v_local.same_city_bonus, 1.0)
        self.assertEqual(v_away.same_city_bonus, 0.0)
        self.assertAlmostEqual(v_local.fan_genre_affinity, 0.90, places=6)
        self.assertAlmostEqual(v_away.fan_genre_affinity, 0.25, places=6)

    def test_non_finite_popularity_falls_back_to_reference_mean(self) -> None:
        svc = ShowSignalBuilderService()
        nan_show = ShowCandidateInput(
            show_id="S-NAN",
            artist_id="A",
            tour_title="Nan",
            genre="INDIE_ROCK",
            city="SHANGHAI",
            venue_tier="ARENA",
            venue_capacity=1000,
            remaining_seats=100,
            artist_popularity=math.nan,
            min_price_cny=200.0,
            max_price_cny=400.0,
            onsale_ts=100,
        )
        vec = svc.build_for_session(_fan(), (nan_show,))[0]
        self.assertTrue(math.isfinite(vec.artist_pop_z))
        self.assertAlmostEqual(vec.artist_pop_z, 0.0, places=6)
        self.assertIn("NON_FINITE_POPULARITY", vec.degenerate_flags)

    def test_scarcity_ratio_increases_as_remaining_seats_drop(self) -> None:
        svc = ShowSignalBuilderService()
        plenty = ShowCandidateInput(
            "S-P", "A", "T", "INDIE_ROCK", "SHANGHAI", "ARENA", 1000, 900, 75.0, 200.0, 400.0, 100
        )
        scarce = ShowCandidateInput(
            "S-S", "A", "T", "INDIE_ROCK", "SHANGHAI", "ARENA", 1000, 50, 75.0, 200.0, 400.0, 100
        )
        vecs = svc.build_for_session(_fan(), (plenty, scarce))
        self.assertLess(vecs[0].scarcity_ratio, vecs[1].scarcity_ratio)


if __name__ == "__main__":
    unittest.main()
