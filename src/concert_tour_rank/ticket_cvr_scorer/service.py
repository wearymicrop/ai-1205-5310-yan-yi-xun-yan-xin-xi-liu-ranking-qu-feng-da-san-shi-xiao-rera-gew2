"""Service facade scoring show signals with temperature calibration and OOD rejection."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .contracts import (
    CalibrationEvalResult,
    ShowCVRRequest,
    ShowCVRResponse,
    ShowCVRScore,
)
from .cvr_calibration import (
    euclidean_ood_distance,
    evaluate_calibration_and_pr_auc,
    stable_sigmoid,
)


class TicketCVRScorerService:
    """Computes calibrated pCVR and enforces OOD centroid distance rejection."""

    def __init__(self, cvr_config: Mapping[str, Any] | None = None) -> None:
        cfg = dict(cvr_config or {})
        weights = dict(cfg.get("weights", {}))
        self.w_pop = float(weights.get("artist_pop_z", 0.95))
        self.w_aff = float(weights.get("fan_genre_affinity", 1.35))
        self.w_city = float(weights.get("same_city_bonus", 0.85))
        self.w_scar = float(weights.get("scarcity_ratio", 0.70))
        self.w_price = float(weights.get("price_accessibility", 0.45))
        self.bias = float(cfg.get("bias", -0.65))
        self.temperature = max(1e-4, float(cfg.get("temperature", 1.45)))
        self.ood_threshold = float(cfg.get("ood_distance_threshold", 4.2))
        self.centroid = tuple(float(x) for x in cfg.get("centroid", (0.0, 0.55, 0.50, 0.40, 0.55)))

    def score_shows(self, request: ShowCVRRequest) -> ShowCVRResponse:
        """Score show signals strictly per-item (batch-invariant) with OOD confidence gating."""
        scored: list[ShowCVRScore] = []
        ood_count = 0
        for sig in request.signals:
            if not sig.is_valid:
                scored.append(
                    ShowCVRScore(
                        show_id=sig.show_id,
                        artist_id=sig.artist_id,
                        genre=sig.genre,
                        venue_tier=sig.venue_tier,
                        onsale_ts=sig.onsale_ts,
                        status_flag=sig.status_flag,
                        raw_logit=0.0,
                        uncalibrated_prob=0.0,
                        calibrated_pcvr=0.0,
                        ood_distance=0.0,
                        is_ood=False,
                        is_valid=False,
                        confidence_status="MASKED_PAD",
                    )
                )
                continue

            logit = (
                self.bias
                + self.w_pop * sig.artist_pop_z
                + self.w_aff * sig.fan_genre_affinity
                + self.w_city * sig.same_city_bonus
                + self.w_scar * sig.scarcity_ratio
                + self.w_price * sig.price_accessibility
            )
            uncal_p = stable_sigmoid(logit)
            cal_p = stable_sigmoid(logit / self.temperature)
            dist = euclidean_ood_distance(sig.as_feature_tuple(), self.centroid)
            is_ood = dist > self.ood_threshold
            if is_ood:
                ood_count += 1
                cal_p = 0.0
                conf_status = "OOD_REJECTED"
            else:
                conf_status = "CALIBRATED_OK"

            scored.append(
                ShowCVRScore(
                    show_id=sig.show_id,
                    artist_id=sig.artist_id,
                    genre=sig.genre,
                    venue_tier=sig.venue_tier,
                    onsale_ts=sig.onsale_ts,
                    status_flag=sig.status_flag,
                    raw_logit=round(logit, 8),
                    uncalibrated_prob=round(uncal_p, 8),
                    calibrated_pcvr=round(cal_p, 8),
                    ood_distance=round(dist, 8) if dist != float("inf") else 9999.0,
                    is_ood=is_ood,
                    is_valid=True,
                    confidence_status=conf_status,
                )
            )

        return ShowCVRResponse(
            fan_id=request.fan_id,
            scores=tuple(scored),
            ood_rejected_count=ood_count,
            status="OK" if any(s.is_valid for s in scored) else "NO_VALID_SHOWS",
        )

    def evaluate_calibration(
        self,
        logits: Sequence[float],
        labels: Sequence[int],
        temperature_override: float | None = None,
    ) -> CalibrationEvalResult:
        """Compute ECE, LogLoss, and PR-AUC under calibrated temperature."""
        temp = self.temperature if temperature_override is None else temperature_override
        return evaluate_calibration_and_pr_auc(logits, labels, temperature=temp)
