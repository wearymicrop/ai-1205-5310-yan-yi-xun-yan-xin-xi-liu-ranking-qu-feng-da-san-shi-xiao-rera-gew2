"""Pure stdlib ThreadingHTTPServer JSON API for concert tour ranking and quota control."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .cli import TourRankingCoordinator, _read_json, _repo_root
from .show_signal_builder import FanProfile, ShowCandidateInput
from .ticket_cvr_scorer import ShowCVRRequest

TOUR_API_ROUTES: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "module": "core", "summary": "Liveness and WAL quota version"},
    {"method": "GET", "path": "/routes", "module": "core", "summary": "Registered HTTP JSON endpoints"},
    {"method": "GET", "path": "/api/quotas/plan", "module": "venue_quota_arbiter", "summary": "Inspect active Hamilton quota allocation"},
    {"method": "POST", "path": "/api/quotas/commit", "module": "venue_quota_arbiter", "summary": "Commit venue tier quotas with optimistic lock"},
    {"method": "POST", "path": "/api/fatigue/exposures", "module": "fan_fatigue_tracker", "summary": "Record fan exposure events with epoch check"},
    {"method": "POST", "path": "/api/cvr/score", "module": "ticket_cvr_scorer", "summary": "Score show signals with calibration and OOD gating"},
    {"method": "POST", "path": "/api/tour/rank", "module": "genre_window_mixer", "summary": "Execute full 7-module tour ranking and chronicle audit"},
    {"method": "POST", "path": "/api/tour/feed-page", "module": "feed_pagination", "summary": "Deliver one cross-page stable feed page with seam audit"},
    {"method": "GET", "path": "/api/feed-sessions/{session_id}", "module": "feed_pagination", "summary": "Inspect a fan's cross-page feed session cursor"},
    {"method": "GET", "path": "/api/chronicles", "module": "tour_rank_chronicle", "summary": "List recent persisted ranking chronicles"},
)


class TourRankRouter:
    """Pure-Python HTTP route dispatcher decoupled from TCP server binding."""

    def __init__(self, coordinator: TourRankingCoordinator) -> None:
        self.coordinator = coordinator

    def handle(self, method: str, raw_path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        """Dispatch an HTTP request to the appropriate concert tour ranking module."""
        path = urlparse(raw_path).path
        body = payload or {}

        if method == "GET" and path == "/healthz":
            plan = self.coordinator.quota_arbiter.current_plan()
            return HTTPStatus.OK, {
                "status": "ok",
                "service": "concert_tour_rank",
                "quota_version": plan.quota_version,
                "total_slots": plan.total_slots,
            }

        if method == "GET" and path == "/routes":
            return HTTPStatus.OK, {"routes": list(TOUR_API_ROUTES)}

        if method == "GET" and path == "/api/quotas/plan":
            return HTTPStatus.OK, asdict(self.coordinator.quota_arbiter.current_plan())

        if method == "POST" and path == "/api/quotas/commit":
            if "expected_version" not in body or "total_slots" not in body:
                return HTTPStatus.BAD_REQUEST, {"error": "MISSING_EXPECTED_VERSION_OR_TOTAL_SLOTS"}
            res = self.coordinator.commit_quotas(
                expected_version=int(body["expected_version"]),
                total_slots=int(body["total_slots"]),
                tier_weights=body.get("tier_weights"),
            )
            return (HTTPStatus.OK if res["accepted"] else HTTPStatus.CONFLICT), res

        if method == "POST" and path == "/api/fatigue/exposures":
            if "fan_id" not in body or "expected_epoch" not in body:
                return HTTPStatus.BAD_REQUEST, {"error": "MISSING_FAN_ID_OR_EXPECTED_EPOCH"}
            res = self.coordinator.log_exposures(
                fan_id=str(body["fan_id"]),
                expected_epoch=int(body["expected_epoch"]),
                exposures=list(body.get("exposures", [])),
            )
            return (HTTPStatus.OK if res["accepted"] else HTTPStatus.CONFLICT), res

        if method == "POST" and path == "/api/cvr/score":
            fan = FanProfile.from_dict(body.get("fan_profile", {}))
            cands = tuple(ShowCandidateInput.from_dict(c) for c in body.get("candidates", []))
            signals = self.coordinator.signal_builder.build_for_session(fan, cands)
            cvr = self.coordinator.cvr_scorer.score_shows(ShowCVRRequest(fan_id=fan.fan_id, signals=signals))
            return HTTPStatus.OK, asdict(cvr)

        if method == "POST" and path == "/api/tour/rank":
            if "fan_profile" not in body or "candidates" not in body:
                return HTTPStatus.BAD_REQUEST, {"error": "MISSING_FAN_PROFILE_OR_CANDIDATES"}
            res = self.coordinator.rank_tour_feed(
                fan_raw=dict(body["fan_profile"]),
                candidates_raw=list(body["candidates"]),
                request_ts=int(body.get("request_ts", 1775500000)),
                total_slots_override=body.get("total_slots"),
            )
            return HTTPStatus.OK, res

        if method == "POST" and path == "/api/tour/feed-page":
            if "fan_profile" not in body or "candidates" not in body:
                return HTTPStatus.BAD_REQUEST, {"error": "MISSING_FAN_PROFILE_OR_CANDIDATES"}
            if "session_id" not in body:
                return HTTPStatus.BAD_REQUEST, {"error": "MISSING_SESSION_ID"}
            page_index = int(body.get("page_index", 0))
            if page_index < 0:
                return HTTPStatus.BAD_REQUEST, {"error": "NEGATIVE_PAGE_INDEX"}
            res = self.coordinator.rank_tour_page(
                fan_raw=dict(body["fan_profile"]),
                candidates_raw=list(body["candidates"]),
                request_ts=int(body.get("request_ts", 1775500000)),
                session_id=str(body["session_id"]),
                page_index=page_index,
                page_size=body.get("page_size"),
            )
            return HTTPStatus.OK, res

        if method == "GET" and path.startswith("/api/feed-sessions/"):
            session_id = path[len("/api/feed-sessions/") :].strip("/")
            snap = self.coordinator.paginator.get_session(session_id)
            if snap is None:
                return HTTPStatus.NOT_FOUND, {"error": f"SESSION_NOT_FOUND:{session_id}"}
            return HTTPStatus.OK, asdict(snap)

        if method == "GET" and path == "/api/chronicles":
            return HTTPStatus.OK, {"chronicles": self.coordinator.chronicle.recent_chronicles(limit=20)}

        return HTTPStatus.NOT_FOUND, {"error": f"ROUTE_NOT_FOUND:{method} {path}"}


def create_tour_http_server(
    host: str,
    port: int,
    db_path: str | Path,
    policy_path: str | Path,
    seed_defaults: bool = True,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to (host, port) with optional initial quota seed."""
    coordinator = TourRankingCoordinator(db_path=db_path, policy_path=policy_path)
    if seed_defaults and coordinator.quota_arbiter.current_plan().quota_version == 0:
        coordinator.commit_quotas(expected_version=0)

    router = TourRankRouter(coordinator)

    class TourHandler(BaseHTTPRequestHandler):
        def _reply(self, code: HTTPStatus | int, data: dict[str, Any]) -> None:
            encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(int(code))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            code, data = router.handle("GET", self.path)
            self._reply(code, data)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_bytes = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
                if not isinstance(parsed, dict):
                    self._reply(HTTPStatus.BAD_REQUEST, {"error": "JSON_OBJECT_REQUIRED"})
                    return
            except json.JSONDecodeError as exc:
                self._reply(HTTPStatus.BAD_REQUEST, {"error": f"MALFORMED_JSON:{exc}"})
                return
            code, data = router.handle("POST", self.path, parsed)
            self._reply(code, data)

        def log_message(self, format: str, *args: object) -> None:
            return

    return ThreadingHTTPServer((host, port), TourHandler)


def main(argv: list[str] | None = None) -> int:
    """Serve Concert Tour Rank HTTP API."""
    root = _repo_root()
    parser = argparse.ArgumentParser(description="Concert Tour Rank HTTP API server")
    parser.add_argument("--host", default=os.environ.get("TOUR_RANK_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("TOUR_RANK_PORT", "8000")))
    parser.add_argument("--db", default=os.environ.get("TOUR_RANK_DB", str(root / "tour_rank_state.db")))
    parser.add_argument("--policy", default=os.environ.get("TOUR_RANK_POLICY", str(root / "configs/rank_policy.json")))
    args = parser.parse_args(argv)

    server = create_tour_http_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        policy_path=args.policy,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
