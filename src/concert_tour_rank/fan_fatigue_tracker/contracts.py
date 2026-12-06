"""Data contracts for fan exposure history, fatigue decay, and IPS debiasing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ExposureEventRecord:
    """Single historical impression/click/purchase event for a fan."""

    show_id: str
    artist_id: str
    genre: str
    position: int
    exposed_ts: int
    clicked: bool = False
    purchased: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Convert to JSON/SQLite dictionary."""
        return {
            "show_id": self.show_id,
            "artist_id": self.artist_id,
            "genre": self.genre.upper(),
            "position": max(1, int(self.position)),
            "exposed_ts": int(self.exposed_ts),
            "clicked": bool(self.clicked),
            "purchased": bool(self.purchased),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ExposureEventRecord":
        """Build from exposure log dictionary."""
        return cls(
            show_id=str(raw["show_id"]),
            artist_id=str(raw["artist_id"]),
            genre=str(raw.get("genre", "UNKNOWN_GENRE")).upper(),
            position=max(1, int(raw.get("position", 1))),
            exposed_ts=int(raw["exposed_ts"]),
            clicked=bool(raw.get("clicked", False)),
            purchased=bool(raw.get("purchased", False)),
        )


@dataclass(frozen=True)
class ExposureRecordRequest:
    """Optimistic-locked request to record fan exposure events into SQLite WAL."""

    fan_id: str
    expected_epoch: int
    events: tuple[ExposureEventRecord, ...]


@dataclass(frozen=True)
class ExposureRecordResponse:
    """Outcome of recording fan exposure events."""

    accepted: bool
    fan_id: str
    active_epoch: int
    status: str


@dataclass(frozen=True)
class FanFatigueQuery:
    """Query parameters for computing fan fatigue multipliers at request_ts."""

    fan_id: str
    request_ts: int
    window_seconds: int = 86400
    half_life_seconds: float = 14400.0
    artist_penalty_gamma: float = 0.22
    genre_penalty_gamma: float = 0.10
    propensity_eta: float = 0.80
    propensity_floor: float = 0.06


@dataclass(frozen=True)
class FanFatigueSnapshot:
    """Computed artist/genre fatigue penalties and IPS exposure weights."""

    fan_id: str
    fatigue_epoch: int
    artist_penalties: dict[str, float]
    genre_penalties: dict[str, float]
    debiased_show_boosts: dict[str, float]
    ips_snips_cvr: float
    event_count: int
