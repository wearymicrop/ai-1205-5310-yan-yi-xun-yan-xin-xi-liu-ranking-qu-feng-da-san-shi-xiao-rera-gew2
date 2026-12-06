"""Service facade applying countdown urgency curves and fan fatigue multipliers."""

from __future__ import annotations

from typing import Any, Mapping

from .contracts import UrgencyAdjustedShow, UrgencyRankRequest, UrgencyRankResponse
from .urgency_reranker import arbitrate_urgency_rules


class OnsaleUrgencyCurveService:
    """Applies priority-arbitrated onsale urgency curves and WAL fatigue penalties."""

    def __init__(self, urgency_cfg: Mapping[str, Any] | None = None) -> None:
        cfg = dict(urgency_cfg or {})
        self.tau_seconds = float(cfg.get("tau_seconds", 7200.0))
        self.presale_boost = float(cfg.get("presale_boost", 1.38))
        self.last_tickets_boost = float(cfg.get("last_tickets_boost", 1.24))
        self.postponed_factor = float(cfg.get("postponed_factor", 0.35))
        self.sold_out_factor = float(cfg.get("sold_out_factor", 0.0))

    def apply_urgency(self, request: UrgencyRankRequest) -> UrgencyRankResponse:
        """Combine calibrated CVR, countdown urgency, fatigue penalty, and IPS boost."""
        return UrgencyRankResponse(
            fan_id=request.fan_id,
            quota_version=request.quota_version,
            fatigue_epoch=request.fatigue.fatigue_epoch,
            adjusted_shows=tuple(self.adjust_shows(request)),
            status="OK" if any(s.is_valid for s in request.cvr_scores) else "NO_VALID_SHOWS",
        )

    def adjust_shows(self, request: UrgencyRankRequest) -> list[UrgencyAdjustedShow]:
        """Per-show urgency/fatigue/IPS combination (reusable across page calls)."""
        adjusted: list[UrgencyAdjustedShow] = []
        for score in request.cvr_scores:
            if not score.is_valid:
                adjusted.append(
                    UrgencyAdjustedShow(
                        show_id=score.show_id,
                        artist_id=score.artist_id,
                        genre=score.genre,
                        venue_tier=score.venue_tier,
                        calibrated_pcvr=0.0,
                        urgency_multiplier=0.0,
                        fatigue_multiplier=1.0,
                        ips_boost=1.0,
                        adjusted_score=0.0,
                        winning_rule="MASKED_PAD",
                        triggered_rules=(),
                        is_valid=False,
                        is_ood=False,
                    )
                )
                continue

            rem_ratio = float(request.remaining_ratio_by_show.get(score.show_id, 1.0))
            urg_mult, win_rule, trig = arbitrate_urgency_rules(
                status_flag=score.status_flag,
                is_ood=score.is_ood,
                request_ts=request.request_ts,
                onsale_ts=score.onsale_ts,
                remaining_ratio=rem_ratio,
                tau_seconds=self.tau_seconds,
                presale_boost=self.presale_boost,
                last_tickets_boost=self.last_tickets_boost,
                postponed_factor=self.postponed_factor,
                sold_out_factor=self.sold_out_factor,
                custom_rules=request.rules_override,
            )
            art_pen = float(request.fatigue.artist_penalties.get(score.artist_id, 1.0))
            gen_pen = float(request.fatigue.genre_penalties.get(score.genre, 1.0))
            fatigue_mult = art_pen * gen_pen
            ips_boost = float(request.fatigue.debiased_show_boosts.get(score.show_id, 1.0))
            final_score = score.calibrated_pcvr * urg_mult * fatigue_mult * ips_boost

            adjusted.append(
                UrgencyAdjustedShow(
                    show_id=score.show_id,
                    artist_id=score.artist_id,
                    genre=score.genre,
                    venue_tier=score.venue_tier,
                    calibrated_pcvr=score.calibrated_pcvr,
                    urgency_multiplier=urg_mult,
                    fatigue_multiplier=round(fatigue_mult, 8),
                    ips_boost=round(ips_boost, 8),
                    adjusted_score=round(final_score, 8),
                    winning_rule=win_rule,
                    triggered_rules=trig,
                    is_valid=True,
                    is_ood=score.is_ood,
                )
            )

        return adjusted
