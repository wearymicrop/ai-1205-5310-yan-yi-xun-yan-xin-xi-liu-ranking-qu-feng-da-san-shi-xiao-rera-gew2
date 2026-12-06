"""Unit tests for onsale_urgency_curve bounded countdown and rule arbitration."""

from __future__ import annotations

import math
import unittest

from concert_tour_rank.fan_fatigue_tracker.contracts import FanFatigueSnapshot
from concert_tour_rank.onsale_urgency_curve import (
    OnsaleUrgencyCurveService,
    UrgencyRankRequest,
    UrgencyRuleSpec,
)
from concert_tour_rank.onsale_urgency_curve.urgency_reranker import (
    arbitrate_urgency_rules,
    bounded_countdown_boost,
)
from concert_tour_rank.ticket_cvr_scorer.contracts import ShowCVRScore


def _cvr_score(
    show_id: str,
    onsale_ts: int,
    status_flag: str = "ACTIVE",
    is_ood: bool = False,
    pcvr: float = 0.6,
) -> ShowCVRScore:
    return ShowCVRScore(
        show_id=show_id,
        artist_id="ART-1",
        genre="INDIE_ROCK",
        venue_tier="ARENA",
        onsale_ts=onsale_ts,
        status_flag=status_flag,
        raw_logit=0.5,
        uncalibrated_prob=0.62,
        calibrated_pcvr=pcvr,
        ood_distance=1.2,
        is_ood=is_ood,
        is_valid=True,
        confidence_status="OOD_REJECTED" if is_ood else "CALIBRATED_OK",
    )


class TestOnsaleUrgencyCurve(unittest.TestCase):
    """Independent tests for countdown urgency curve and rule priority arbitration."""

    def test_rule_permutation_invariance_under_multiple_hits(self) -> None:
        """permuting custom rule order yields identical winning rule and multiplier."""
        r_high = UrgencyRuleSpec("VIP_PROMO", 90, 1.50, "VIP")
        r_mid = UrgencyRuleSpec("CITY_FEST", 50, 1.20, "FEST")
        m1, w1, t1 = arbitrate_urgency_rules(
            "ACTIVE", False, 1000, 1500, 0.05, 7200.0, 1.38, 1.24, 0.35, 0.0, (r_mid, r_high)
        )
        m2, w2, t2 = arbitrate_urgency_rules(
            "ACTIVE", False, 1000, 1500, 0.05, 7200.0, 1.38, 1.24, 0.35, 0.0, (r_high, r_mid)
        )
        self.assertEqual(m1, m2)
        self.assertEqual(w1, w2)
        self.assertEqual(w1, "VIP_PROMO")
        self.assertEqual(t1, t2)

    def test_extreme_countdown_deltas_never_overflow_or_nan(self) -> None:
        """huge positive/negative countdown deltas stay finite in [1.0, max_boost]."""
        b_future = bounded_countdown_boost(1000, 10**9, max_boost=1.4, tau_seconds=7200.0)
        b_past = bounded_countdown_boost(10**9, 1000, max_boost=1.4, tau_seconds=7200.0)
        b_now = bounded_countdown_boost(1000, 1000, max_boost=1.4, tau_seconds=7200.0)
        for val in (b_future, b_past, b_now):
            self.assertTrue(math.isfinite(val))
            self.assertGreaterEqual(val, 1.0)
            self.assertLessEqual(val, 1.400001)
        self.assertAlmostEqual(b_now, 1.4, places=6)

    def test_imminent_onsale_receives_higher_boost_than_distant_onsale(self) -> None:
        svc = OnsaleUrgencyCurveService()
        now = 1775500000
        fat = FanFatigueSnapshot("FAN-1", 1, {}, {}, {}, 0.0, 0)
        req = UrgencyRankRequest(
            fan_id="FAN-1",
            request_ts=now,
            cvr_scores=(_cvr_score("SOON", now + 600), _cvr_score("LATER", now + 20000)),
            fatigue=fat,
            quota_version=1,
            remaining_ratio_by_show={"SOON": 0.4, "LATER": 0.4},
        )
        resp = svc.apply_urgency(req)
        self.assertGreater(resp.adjusted_shows[0].adjusted_score, resp.adjusted_shows[1].adjusted_score)

    def test_sold_out_and_postponed_override_countdown_boost(self) -> None:
        svc = OnsaleUrgencyCurveService()
        now = 1775500000
        fat = FanFatigueSnapshot("FAN-1", 1, {}, {}, {}, 0.0, 0)
        req = UrgencyRankRequest(
            fan_id="FAN-1",
            request_ts=now,
            cvr_scores=(
                _cvr_score("SOLD", now + 100, status_flag="SOLD_OUT"),
                _cvr_score("POST", now + 100, status_flag="POSTPONED"),
            ),
            fatigue=fat,
            quota_version=1,
            remaining_ratio_by_show={"SOLD": 0.0, "POST": 0.05},
        )
        resp = svc.apply_urgency(req)
        self.assertEqual(resp.adjusted_shows[0].winning_rule, "SOLD_OUT_SUPPRESS")
        self.assertEqual(resp.adjusted_shows[0].adjusted_score, 0.0)
        self.assertEqual(resp.adjusted_shows[1].winning_rule, "POSTPONED_DEMOTE")
        self.assertLess(resp.adjusted_shows[1].urgency_multiplier, 0.5)

    def test_fatigue_penalty_and_ips_boost_propagate_into_adjusted_score(self) -> None:
        svc = OnsaleUrgencyCurveService()
        now = 1775500000
        fat = FanFatigueSnapshot(
            fan_id="FAN-1",
            fatigue_epoch=2,
            artist_penalties={"ART-1": 0.70},
            genre_penalties={"INDIE_ROCK": 0.90},
            debiased_show_boosts={"S1": 1.25},
            ips_snips_cvr=0.4,
            event_count=2,
        )
        resp = svc.apply_urgency(
            UrgencyRankRequest("FAN-1", now, (_cvr_score("S1", now + 50000),), fat, 1, {"S1": 0.5})
        )
        item = resp.adjusted_shows[0]
        self.assertAlmostEqual(item.fatigue_multiplier, 0.63, places=6)
        self.assertAlmostEqual(item.ips_boost, 1.25, places=6)
        self.assertAlmostEqual(item.adjusted_score, 0.6 * 1.0 * 0.63 * 1.25, places=5)

    def test_ood_show_receives_ood_suppress_and_zero_score(self) -> None:
        svc = OnsaleUrgencyCurveService()
        fat = FanFatigueSnapshot("FAN-1", 0, {}, {}, {}, 0.0, 0)
        resp = svc.apply_urgency(
            UrgencyRankRequest("FAN-1", 1000, (_cvr_score("OOD", 1500, is_ood=True, pcvr=0.0),), fat, 1, {"OOD": 0.5})
        )
        self.assertEqual(resp.adjusted_shows[0].winning_rule, "OOD_SUPPRESS")
        self.assertEqual(resp.adjusted_shows[0].adjusted_score, 0.0)


if __name__ == "__main__":
    unittest.main()
