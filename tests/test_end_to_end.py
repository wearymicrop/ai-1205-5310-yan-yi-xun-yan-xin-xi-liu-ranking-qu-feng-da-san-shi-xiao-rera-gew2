"""End-to-end integration tests for concert_tour_rank CLI, WAL propagation, and HTTP API."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from concert_tour_rank.cli import TourRankingCoordinator, main as cli_main
from concert_tour_rank.server import TourRankRouter, create_tour_http_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = PROJECT_ROOT / "configs/rank_policy.json"
CANDIDATES_PATH = PROJECT_ROOT / "sample_data/tour_candidates.json"
EXPOSURES_PATH = PROJECT_ROOT / "sample_data/fan_exposure_events.json"
DEGRADED_PATH = PROJECT_ROOT / "sample_data/degraded_tour_cases.json"


class TestEndToEndConcertTourRank(unittest.TestCase):
    """End-to-end tests covering all 7 modules, CLI subcommands, and ThreadingHTTPServer."""

    def test_full_pipeline_conserves_quotas_diversifies_genres_and_excludes_sold_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            coord = TourRankingCoordinator(Path(tmp) / "e2e.db", POLICY_PATH)
            cand_data = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
            exp_data = json.loads(EXPOSURES_PATH.read_text(encoding="utf-8"))

            q_res = coord.commit_quotas(expected_version=0, total_slots=8)
            self.assertTrue(q_res["accepted"])
            self.assertEqual(sum(q_res["plan"]["allocated_slots"].values()), 8)

            fan_id = cand_data["fan_profile"]["fan_id"]
            e_res = coord.log_exposures(fan_id, expected_epoch=0, exposures=exp_data["exposures"])
            self.assertTrue(e_res["accepted"])

            rank_res = coord.rank_tour_feed(
                fan_raw=cand_data["fan_profile"],
                candidates_raw=cand_data["candidates"],
                request_ts=int(cand_data["request_ts"]),
            )
            self.assertEqual(rank_res["chronicle"]["status"], "VERIFIED")
            self.assertTrue(rank_res["chronicle"]["quota_conserved"])
            self.assertTrue(rank_res["chronicle"]["ood_excluded_verified"])
            ranked_ids = [s["show_id"] for s in rank_res["ranked_feed"]["slots"]]
            self.assertEqual(len(ranked_ids), 8)
            self.assertNotIn("SHOW-109", ranked_ids)  # SOLD_OUT excluded

    def test_degraded_cases_reject_ood_and_protect_all_negative_eval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            coord = TourRankingCoordinator(Path(tmp) / "deg.db", POLICY_PATH)
            deg_data = json.loads(DEGRADED_PATH.read_text(encoding="utf-8"))
            coord.commit_quotas(expected_version=0, total_slots=int(deg_data["quota_budget_prime"]))
            rank_res = coord.rank_tour_feed(
                fan_raw=deg_data["fan_profile"],
                candidates_raw=deg_data["ood_and_degenerate_shows"],
                request_ts=int(deg_data["request_ts"]),
            )
            self.assertEqual(rank_res["ood_rejected_count"], 1)
            ranked_ids = [s["show_id"] for s in rank_res["ranked_feed"]["slots"]]
            self.assertNotIn("SHOW-OOD-SPIKE", ranked_ids)
            self.assertIn("SHOW-VALID-SAFE", ranked_ids)

    def test_cli_demo_and_degraded_exit_zero_with_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db1 = Path(tmp) / "demo.db"
            buf1 = io.StringIO()
            with contextlib.redirect_stdout(buf1):
                rc1 = cli_main(["--db", str(db1), "--policy", str(POLICY_PATH), "demo"])
            self.assertEqual(rc1, 0)
            out1 = json.loads(buf1.getvalue())
            self.assertTrue(out1["ranking"]["chronicle"]["quota_conserved"])

            db2 = Path(tmp) / "deg.db"
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = cli_main(["--db", str(db2), "--policy", str(POLICY_PATH), "degraded"])
            self.assertEqual(rc2, 0)
            out2 = json.loads(buf2.getvalue())
            self.assertFalse(out2["stale_quota_rejection"]["accepted"])
            self.assertEqual(out2["all_negative_eval"]["status"], "EMPTY_POSITIVE_CLASS")

    def test_cli_rank_and_quota_commit_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cli_sub.db"
            with contextlib.redirect_stdout(io.StringIO()):
                rc_q = cli_main([
                    "--db", str(db), "--policy", str(POLICY_PATH),
                    "quota-commit", "--slots", "7", "--expected-version", "0",
                ])
                self.assertEqual(rc_q, 0)
                rc_stale = cli_main([
                    "--db", str(db), "--policy", str(POLICY_PATH),
                    "quota-commit", "--slots", "5", "--expected-version", "0",
                ])
                self.assertEqual(rc_stale, 1)
                buf_r = io.StringIO()
                with contextlib.redirect_stdout(buf_r):
                    rc_r = cli_main([
                        "--db", str(db), "--policy", str(POLICY_PATH),
                        "rank", "--input", str(CANDIDATES_PATH), "--slots", "7",
                    ])
                self.assertEqual(rc_r, 0)
                rank_json = json.loads(buf_r.getvalue())
                self.assertEqual(rank_json["chronicle"]["realized_slots"], 7)

    def test_router_dispatch_covers_health_routes_and_module_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            coord = TourRankingCoordinator(Path(tmp) / "router.db", POLICY_PATH)
            router = TourRankRouter(coord)

            c_h, h = router.handle("GET", "/healthz")
            self.assertEqual(c_h, 200)
            self.assertEqual(h["service"], "concert_tour_rank")

            c_r, r = router.handle("GET", "/routes")
            self.assertEqual(c_r, 200)
            self.assertGreaterEqual(len(r["routes"]), 6)

            c_q, q = router.handle("POST", "/api/quotas/commit", {"expected_version": 0, "total_slots": 6})
            self.assertEqual(c_q, 200)
            self.assertTrue(q["accepted"])

            c_q_stale, _ = router.handle("POST", "/api/quotas/commit", {"expected_version": 0, "total_slots": 4})
            self.assertEqual(c_q_stale, 409)

    def test_router_feed_page_delivers_consecutive_pages_without_repeats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            coord = TourRankingCoordinator(Path(tmp) / "router_pages.db", POLICY_PATH)
            router = TourRankRouter(coord)
            cand_data = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
            payload = {
                "fan_profile": cand_data["fan_profile"],
                "candidates": cand_data["candidates"],
                "request_ts": cand_data["request_ts"],
                "session_id": "SESS-HTTP",
                "page_size": 4,
            }
            seen: list[str] = []
            for page in range(2):
                code, body = router.handle(
                    "POST", "/api/tour/feed-page", {**payload, "page_index": page}
                )
                self.assertEqual(code, 200)
                ids = [s["show_id"] for s in body["page_feed"]["slots"]]
                self.assertEqual(len(ids), 4)
                self.assertEqual(body["chronicle"]["repeated_show_count"], 0)
                self.assertTrue(body["chronicle"]["seam_strictly_valid"])
                seen.extend(ids)
            self.assertEqual(len(seen), 8)
            self.assertEqual(len(set(seen)), 8)

            code_s, snap = router.handle("GET", "/api/feed-sessions/SESS-HTTP")
            self.assertEqual(code_s, 200)
            self.assertEqual(snap["next_page_index"], 2)
            self.assertEqual(snap["delivered_count"], 8)

            code_bad, err = router.handle(
                "POST", "/api/tour/feed-page", {**payload, "page_index": -1}
            )
            self.assertEqual(code_bad, 400)
            self.assertEqual(err["error"], "NEGATIVE_PAGE_INDEX")

    def test_live_threading_http_server_ephemeral_port(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server = create_tour_http_server(
                host="127.0.0.1",
                port=0,
                db_path=Path(tmp) / "http.db",
                policy_path=POLICY_PATH,
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    h = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(h["quota_version"], 1)

                cand_data = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/tour/rank",
                    data=json.dumps({
                        "fan_profile": cand_data["fan_profile"],
                        "candidates": cand_data["candidates"],
                        "request_ts": cand_data["request_ts"],
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp2:
                    self.assertEqual(resp2.status, 200)
                    body = json.loads(resp2.read().decode("utf-8"))
                    self.assertEqual(body["chronicle"]["status"], "VERIFIED")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
