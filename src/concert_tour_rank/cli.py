"""Structured CLI entrypoint for concert tour ranking, quota allocation, and degraded diagnostics."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .core.tour_state_db import TourStateDatabase, load_rank_policy
from .fan_fatigue_tracker import (
    ExposureEventRecord,
    ExposureRecordRequest,
    FanFatigueQuery,
    FanFatigueSnapshot,
    FanFatigueTrackerService,
)
from .feed_pagination import FeedPaginationService, PageFeedRequest
from .genre_window_mixer import DiversityMixRequest, GenreWindowMixerService
from .onsale_urgency_curve import (
    OnsaleUrgencyCurveService,
    UrgencyAdjustedShow,
    UrgencyRankRequest,
    UrgencyRankResponse,
)
from .show_signal_builder import FanProfile, ShowCandidateInput, ShowSignalBuilderService
from .ticket_cvr_scorer import ShowCVRRequest, TicketCVRScorerService
from .tour_rank_chronicle import ChronicleBuildRequest, TourRankChronicleService
from .venue_quota_arbiter import (
    QuotaAllocationPlan,
    QuotaCommitRequest,
    VenueQuotaArbiterService,
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


class TourRankingCoordinator:
    """Coordinates the 7-module DAG for concert tour ranking, diversity, and quota conservation."""

    def __init__(self, db_path: str | Path, policy_path: str | Path) -> None:
        self.db = TourStateDatabase(db_path)
        self.policy = load_rank_policy(policy_path)
        self.signal_builder = ShowSignalBuilderService(self.policy.get("signal_normalization"))
        self.cvr_scorer = TicketCVRScorerService(self.policy.get("cvr_model"))
        self.quota_arbiter = VenueQuotaArbiterService(self.db)
        self.fatigue_tracker = FanFatigueTrackerService(self.db)
        self.urgency_curve = OnsaleUrgencyCurveService(self.policy.get("urgency"))
        self.window_mixer = GenreWindowMixerService()
        self.paginator = FeedPaginationService(self.db)
        self.chronicle = TourRankChronicleService(self.db)

    def commit_quotas(
        self,
        expected_version: int,
        total_slots: int | None = None,
        tier_weights: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Allocate Hamilton tier quotas and persist optimistically to WAL."""
        div_cfg = self.policy["diversity_window"]
        slots = int(div_cfg.get("total_feed_slots", 8)) if total_slots is None else int(total_slots)
        weights = dict(self.policy["venue_tier_weights"]) if tier_weights is None else dict(tier_weights)
        resp = self.quota_arbiter.commit_plan(
            QuotaCommitRequest(
                expected_version=expected_version,
                total_slots=slots,
                tier_weights=weights,
            )
        )
        return asdict(resp)

    def log_exposures(
        self,
        fan_id: str,
        expected_epoch: int,
        exposures: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Record fan exposure events into SQLite WAL with optimistic epoch check."""
        records = tuple(ExposureEventRecord.from_dict(ev) for ev in exposures)
        resp = self.fatigue_tracker.record_exposures(
            ExposureRecordRequest(fan_id=fan_id, expected_epoch=expected_epoch, events=records)
        )
        return asdict(resp)

    def rank_tour_feed(
        self,
        fan_raw: dict[str, Any],
        candidates_raw: list[dict[str, Any]],
        request_ts: int,
        total_slots_override: int | None = None,
    ) -> dict[str, Any]:
        """Execute end-to-end 7-module tour ranking and persist chronicle audit."""
        prepared = self._prepare_feed(fan_raw, candidates_raw, request_ts, total_slots_override)
        quota_plan = prepared["quota_plan"]
        div_cfg = self.policy["diversity_window"]
        window_size = int(div_cfg.get("window_size", 3))
        max_genre = int(div_cfg.get("max_genre_in_window", 1))
        max_artist = int(div_cfg.get("max_artist_per_feed", 2))
        feed_slots = quota_plan.total_slots if total_slots_override is None else int(total_slots_override)

        mix_resp = self.window_mixer.mix_single(
            DiversityMixRequest(
                fan_id=prepared["fan_id"],
                candidates=prepared["adjusted_shows"],
                quota_plan=quota_plan,
                fatigue_epoch=prepared["fatigue_snap"].fatigue_epoch,
                window_size=window_size,
                max_genre_in_window=max_genre,
                max_artist_per_feed=max_artist,
                total_feed_slots=feed_slots,
            )
        )

        audit = self.chronicle.record_and_verify(
            ChronicleBuildRequest(
                fan_id=prepared["fan_id"],
                request_ts=request_ts,
                quota_plan=quota_plan,
                fatigue_epoch=prepared["fatigue_snap"].fatigue_epoch,
                cvr_scores=prepared["cvr_scores"],
                ranked_slots=mix_resp.slots,
                window_size=window_size,
                max_genre_in_window=max_genre,
                relaxed_slots_count=mix_resp.relaxed_slots_count,
                allocation_mode="SINGLE_PAGE",
            )
        )

        return {
            "quota_plan": asdict(quota_plan),
            "fatigue_epoch": prepared["fatigue_snap"].fatigue_epoch,
            "ips_snips_cvr": prepared["fatigue_snap"].ips_snips_cvr,
            "ood_rejected_count": prepared["ood_rejected_count"],
            "cvr_scores": [asdict(s) for s in prepared["cvr_scores"]],
            "ranked_feed": asdict(mix_resp),
            "chronicle": asdict(audit),
        }

    def rank_tour_page(
        self,
        fan_raw: dict[str, Any],
        candidates_raw: list[dict[str, Any]],
        request_ts: int,
        session_id: str,
        page_index: int,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        """Deliver one stable cross-page tour feed page and audit the page seam."""
        prepared = self._prepare_feed(fan_raw, candidates_raw, request_ts, None)
        quota_plan: QuotaAllocationPlan = prepared["quota_plan"]
        div_cfg = self.policy["diversity_window"]
        window_size = int(div_cfg.get("window_size", 3))
        max_genre = int(div_cfg.get("max_genre_in_window", 1))
        max_artist = int(div_cfg.get("max_artist_per_feed", 2))
        size = quota_plan.total_slots if page_size is None else int(page_size)
        if size <= 0:
            size = int(div_cfg.get("total_feed_slots", 8))

        page_resp = self.paginator.deliver_page(
            PageFeedRequest(
                fan_id=prepared["fan_id"],
                session_id=session_id,
                candidates=prepared["adjusted_shows"],
                quota_plan=quota_plan,
                page_index=int(page_index),
                page_size=size,
                fatigue_epoch=prepared["fatigue_snap"].fatigue_epoch,
                window_size=window_size,
                max_genre_in_window=max_genre,
                max_artist_per_feed=max_artist,
                quality_gap_tolerance=float(div_cfg.get("quality_gap_tolerance", 0.05)),
            )
        )

        audit = self.chronicle.record_and_verify(
            ChronicleBuildRequest(
                fan_id=prepared["fan_id"],
                request_ts=request_ts,
                quota_plan=quota_plan,
                fatigue_epoch=prepared["fatigue_snap"].fatigue_epoch,
                cvr_scores=prepared["cvr_scores"],
                ranked_slots=page_resp.slots,
                window_size=window_size,
                max_genre_in_window=max_genre,
                relaxed_slots_count=page_resp.seam_relaxed_count,
                session_id=session_id,
                page_index=int(page_index),
                allocation_mode="CROSS_PAGE",
                prior_genres=page_resp.prior_genres,
                delivered_show_ids=page_resp.prior_delivered_show_ids,
                preceding_show_ids=page_resp.prior_delivered_show_ids,
                cumulative_tier_counts=page_resp.cumulative_tier_counts,
                cumulative_tier_targets=page_resp.cumulative_tier_targets,
                tier_weights=quota_plan.tier_weights,
                excluded_repeats=page_resp.excluded_repeats,
            )
        )

        return {
            "quota_plan": asdict(quota_plan),
            "fatigue_epoch": prepared["fatigue_snap"].fatigue_epoch,
            "ips_snips_cvr": prepared["fatigue_snap"].ips_snips_cvr,
            "ood_rejected_count": prepared["ood_rejected_count"],
            "cvr_scores": [asdict(s) for s in prepared["cvr_scores"]],
            "page_feed": asdict(page_resp),
            "chronicle": asdict(audit),
        }

    def _prepare_feed(
        self,
        fan_raw: dict[str, Any],
        candidates_raw: list[dict[str, Any]],
        request_ts: int,
        total_slots_override: int | None,
    ) -> dict[str, Any]:
        """Shared upstream half of the DAG: signals -> CVR -> urgency/fatigue."""
        fan = FanProfile.from_dict(fan_raw)
        candidates = tuple(ShowCandidateInput.from_dict(c) for c in candidates_raw)
        quota_plan = self.quota_arbiter.current_plan()
        if quota_plan.quota_version == 0 and quota_plan.total_slots == 0:
            self.commit_quotas(expected_version=0, total_slots=total_slots_override)
            quota_plan = self.quota_arbiter.current_plan()

        fat_cfg = self.policy["fatigue"]
        fatigue_snap = self.fatigue_tracker.get_fatigue_snapshot(
            FanFatigueQuery(
                fan_id=fan.fan_id,
                request_ts=request_ts,
                window_seconds=int(fat_cfg.get("window_seconds", 86400)),
                half_life_seconds=float(fat_cfg.get("half_life_seconds", 14400.0)),
                artist_penalty_gamma=float(fat_cfg.get("artist_penalty_gamma", 0.22)),
                genre_penalty_gamma=float(fat_cfg.get("genre_penalty_gamma", 0.10)),
                propensity_eta=float(fat_cfg.get("propensity_eta", 0.80)),
                propensity_floor=float(fat_cfg.get("propensity_floor", 0.06)),
            )
        )

        signals = self.signal_builder.build_for_session(fan, candidates)
        cvr_resp = self.cvr_scorer.score_shows(ShowCVRRequest(fan_id=fan.fan_id, signals=signals))
        rem_ratio = {
            c.show_id: (max(0, c.remaining_seats) / max(1, c.venue_capacity)) if c.venue_capacity > 0 else 0.0
            for c in candidates
        }
        urg_resp = self.urgency_curve.apply_urgency(
            UrgencyRankRequest(
                fan_id=fan.fan_id,
                request_ts=request_ts,
                cvr_scores=cvr_resp.scores,
                fatigue=fatigue_snap,
                quota_version=quota_plan.quota_version,
                remaining_ratio_by_show=rem_ratio,
            )
        )
        return {
            "fan_id": fan.fan_id,
            "quota_plan": quota_plan,
            "fatigue_snap": fatigue_snap,
            "cvr_scores": cvr_resp.scores,
            "ood_rejected_count": cvr_resp.ood_rejected_count,
            "adjusted_shows": urg_resp.adjusted_shows,
        }


def build_cli_parser() -> argparse.ArgumentParser:
    """Create CLI parser with demo, degraded, rank, and quota-commit subcommands."""
    root = _repo_root()
    parser = argparse.ArgumentParser(description="Concert Tour Feed Ranking & Quota Conservation CLI")
    parser.add_argument(
        "--db",
        default=os.environ.get("TOUR_RANK_DB", str(root / "tour_rank_state.db")),
        help="Path to SQLite WAL state DB",
    )
    parser.add_argument(
        "--policy",
        default=os.environ.get("TOUR_RANK_POLICY", str(root / "configs/rank_policy.json")),
        help="Path to rank_policy.json",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run normal tour ranking + Hamilton quota + exposure fatigue flow")
    sub.add_parser("degraded", help="Run OOD rejection, all-negative eval, stale quota, and zero-cap edge cases")

    rank_p = sub.add_parser("rank", help="Rank a tour candidates JSON file")
    rank_p.add_argument("--input", default=str(root / "sample_data/tour_candidates.json"))
    rank_p.add_argument("--slots", type=int, default=8)

    page_p = sub.add_parser("feed-page", help="Deliver one stable cross-page tour feed page")
    page_p.add_argument("--input", default=str(root / "sample_data/tour_candidates.json"))
    page_p.add_argument("--session-id", required=True)
    page_p.add_argument("--page-index", type=int, default=0)
    page_p.add_argument("--page-size", type=int, default=8)

    quota_p = sub.add_parser("quota-commit", help="Commit Hamilton venue tier slot quotas")
    quota_p.add_argument("--slots", type=int, required=True)
    quota_p.add_argument("--expected-version", type=int, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI execution entrypoint printing structured JSON."""
    parser = build_cli_parser()
    args = parser.parse_args(argv)
    root = _repo_root()
    coord = TourRankingCoordinator(args.db, args.policy)

    if args.command == "demo":
        cand_data = _read_json(root / "sample_data/tour_candidates.json")
        exp_data = _read_json(root / "sample_data/fan_exposure_events.json")
        cur_ver = coord.quota_arbiter.current_plan().quota_version
        quota_res = coord.commit_quotas(expected_version=cur_ver, total_slots=8)
        fan_id = str(cand_data["fan_profile"]["fan_id"])
        cur_epoch = coord.db.get_fan_epoch(fan_id)
        exp_res = coord.log_exposures(fan_id=fan_id, expected_epoch=cur_epoch, exposures=exp_data["exposures"])
        rank_res = coord.rank_tour_feed(
            fan_raw=cand_data["fan_profile"],
            candidates_raw=cand_data["candidates"],
            request_ts=int(cand_data["request_ts"]),
        )
        calib_eval = asdict(
            coord.cvr_scorer.evaluate_calibration(
                [x["logit"] for x in exp_data["calibration_validation"]],
                [x["purchased"] for x in exp_data["calibration_validation"]],
            )
        )
        print(
            json.dumps(
                {
                    "quota_commit": quota_res,
                    "exposure_sync": exp_res,
                    "calibration_eval": calib_eval,
                    "ranking": rank_res,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "degraded":
        deg_data = _read_json(root / "sample_data/degraded_tour_cases.json")
        cur_ver = coord.quota_arbiter.current_plan().quota_version
        prime_res = coord.commit_quotas(
            expected_version=cur_ver,
            total_slots=int(deg_data["quota_budget_prime"]),
        )
        stale_res = coord.commit_quotas(expected_version=cur_ver, total_slots=5)
        rank_res = coord.rank_tour_feed(
            fan_raw=deg_data["fan_profile"],
            candidates_raw=deg_data["ood_and_degenerate_shows"],
            request_ts=int(deg_data["request_ts"]),
        )
        neg_eval = asdict(
            coord.cvr_scorer.evaluate_calibration(
                [x["logit"] for x in deg_data["all_negative_labels"]],
                [x["purchased"] for x in deg_data["all_negative_labels"]],
            )
        )
        print(
            json.dumps(
                {
                    "prime_quota_commit": prime_res,
                    "stale_quota_rejection": stale_res,
                    "all_negative_eval": neg_eval,
                    "degraded_ranking": rank_res,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "rank":
        payload = _read_json(args.input)
        res = coord.rank_tour_feed(
            fan_raw=payload["fan_profile"],
            candidates_raw=payload["candidates"],
            request_ts=int(payload["request_ts"]),
            total_slots_override=args.slots,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "feed-page":
        payload = _read_json(args.input)
        res = coord.rank_tour_page(
            fan_raw=payload["fan_profile"],
            candidates_raw=payload["candidates"],
            request_ts=int(payload["request_ts"]),
            session_id=args.session_id,
            page_index=args.page_index,
            page_size=args.page_size,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "quota-commit":
        res = coord.commit_quotas(expected_version=args.expected_version, total_slots=args.slots)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("accepted") else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
