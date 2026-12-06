"""Unit tests for ticket_cvr_scorer calibration, OOD rejection, and empty-positive guards."""

from __future__ import annotations

import math
import unittest

from concert_tour_rank.show_signal_builder.contracts import ShowSignalVector
from concert_tour_rank.ticket_cvr_scorer import ShowCVRRequest, TicketCVRScorerService
from concert_tour_rank.ticket_cvr_scorer.cvr_calibration import (
    evaluate_calibration_and_pr_auc,
    stable_sigmoid,
)


def _sig(show_id: str, pop_z: float = 0.5, aff: float = 0.8, is_valid: bool = True) -> ShowSignalVector:
    return ShowSignalVector(
        show_id=show_id,
        artist_id="ART-1",
        genre="INDIE_ROCK",
        city="SHANGHAI",
        venue_tier="ARENA",
        onsale_ts=1775501000,
        status_flag="ACTIVE",
        remaining_seats=100,
        venue_capacity=1000,
        is_valid=is_valid,
        artist_pop_z=pop_z,
        fan_genre_affinity=aff,
        same_city_bonus=1.0,
        scarcity_ratio=0.9,
        price_accessibility=0.6,
        degenerate_flags=(),
    )


class TestTicketCVRScorer(unittest.TestCase):
    """Independent tests for calibrated pCVR, OOD rejection, and numerical safety."""

    def test_extreme_logits_sigmoid_never_overflows(self) -> None:
        """logits at +/-500 yield finite bounded probabilities in [0, 1]."""
        p_hi = stable_sigmoid(500.0)
        p_lo = stable_sigmoid(-500.0)
        self.assertTrue(math.isfinite(p_hi) and math.isfinite(p_lo))
        self.assertAlmostEqual(p_hi, 1.0, places=9)
        self.assertAlmostEqual(p_lo, 0.0, places=9)

    def test_ood_extreme_show_triggers_rejection_instead_of_blind_confidence(self) -> None:
        """anomalous feature spike beyond OOD distance threshold is rejected with confidence 0."""
        svc = TicketCVRScorerService({"temperature": 1.5, "ood_distance_threshold": 4.0})
        in_dist = _sig("SHOW-IN", pop_z=0.5, aff=0.8)
        ood_spike = _sig("SHOW-OOD", pop_z=30.0, aff=0.9)
        resp = svc.score_shows(ShowCVRRequest("FAN-1", (in_dist, ood_spike)))
        self.assertEqual(resp.ood_rejected_count, 1)
        self.assertFalse(resp.scores[0].is_ood)
        self.assertGreater(resp.scores[0].calibrated_pcvr, 0.4)
        self.assertTrue(resp.scores[1].is_ood)
        self.assertEqual(resp.scores[1].calibrated_pcvr, 0.0)
        self.assertEqual(resp.scores[1].confidence_status, "OOD_REJECTED")

    def test_temperature_scaling_reduces_ece_on_overconfident_logits(self) -> None:
        """temperature scaling > 1 lowers ECE on overconfident validation predictions."""
        logits = [4.0, 4.0, 4.0, 4.0, -4.0, -4.0, -4.0, -4.0]
        labels = [1, 1, 1, 0, 1, 0, 0, 0]
        raw_eval = evaluate_calibration_and_pr_auc(logits, labels, temperature=1.0)
        cal_eval = evaluate_calibration_and_pr_auc(logits, labels, temperature=3.5)
        self.assertEqual(cal_eval.status, "OK")
        self.assertLess(cal_eval.ece, raw_eval.ece)

    def test_all_negative_and_empty_eval_sets_guarded(self) -> None:
        """zero positive labels or empty validation list never divide by zero."""
        neg_eval = evaluate_calibration_and_pr_auc([1.5, -0.5, -2.0], [0, 0, 0], temperature=1.4)
        self.assertEqual(neg_eval.status, "EMPTY_POSITIVE_CLASS")
        self.assertEqual(neg_eval.pr_auc, 0.0)
        self.assertEqual(neg_eval.positive_count, 0)

        empty_eval = evaluate_calibration_and_pr_auc([], [])
        self.assertEqual(empty_eval.status, "EMPTY_EVAL_SET")

    def test_masked_pad_slot_is_preserved_as_invalid_zero(self) -> None:
        svc = TicketCVRScorerService()
        pad = _sig("PAD-1", is_valid=False)
        resp = svc.score_shows(ShowCVRRequest("FAN-1", (pad,)))
        self.assertEqual(resp.status, "NO_VALID_SHOWS")
        self.assertFalse(resp.scores[0].is_valid)
        self.assertEqual(resp.scores[0].confidence_status, "MASKED_PAD")

    def test_scoring_is_order_and_batch_independent(self) -> None:
        svc = TicketCVRScorerService()
        s_a = _sig("S-A", pop_z=1.1, aff=0.9)
        s_b = _sig("S-B", pop_z=-0.5, aff=0.3)
        r_single = svc.score_shows(ShowCVRRequest("FAN-1", (s_a,)))
        r_pair = svc.score_shows(ShowCVRRequest("FAN-1", (s_b, s_a)))
        self.assertAlmostEqual(r_single.scores[0].calibrated_pcvr, r_pair.scores[1].calibrated_pcvr, places=9)


if __name__ == "__main__":
    unittest.main()
