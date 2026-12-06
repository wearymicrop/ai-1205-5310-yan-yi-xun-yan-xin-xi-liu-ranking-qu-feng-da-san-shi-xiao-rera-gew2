"""Data contracts for concert tour show signal vectors and batch padding isolation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FanProfile:
    """Fan location and genre affinity profile."""

    fan_id: str
    home_city: str
    genre_affinities: dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "FanProfile":
        """Build a FanProfile from request JSON."""
        return cls(
            fan_id=str(raw.get("fan_id", "FAN-ANON")),
            home_city=str(raw.get("home_city", "")).upper(),
            genre_affinities={str(k).upper(): float(v) for k, v in dict(raw.get("genre_affinities", {})).items()},
        )


@dataclass(frozen=True)
class ShowCandidateInput:
    """Raw tour stop candidate metadata (including optional padding slot marker)."""

    show_id: str
    artist_id: str
    tour_title: str
    genre: str
    city: str
    venue_tier: str
    venue_capacity: int
    remaining_seats: int
    artist_popularity: float
    min_price_cny: float
    max_price_cny: float
    onsale_ts: int
    status_flag: str = "ACTIVE"
    is_valid: bool = True

    @classmethod
    def padding_slot(cls, pad_id: str = "__PAD__") -> "ShowCandidateInput":
        """Create a masked padding slot for mixed-length batch invariance tests."""
        return cls(
            show_id=pad_id,
            artist_id="__PAD_ARTIST__",
            tour_title="",
            genre="UNKNOWN_GENRE",
            city="",
            venue_tier="ARENA",
            venue_capacity=0,
            remaining_seats=0,
            artist_popularity=0.0,
            min_price_cny=0.0,
            max_price_cny=0.0,
            onsale_ts=0,
            status_flag="PAD",
            is_valid=False,
        )

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ShowCandidateInput":
        """Build a ShowCandidateInput from candidate JSON."""
        return cls(
            show_id=str(raw["show_id"]),
            artist_id=str(raw.get("artist_id", "")),
            tour_title=str(raw.get("tour_title", "")),
            genre=str(raw.get("genre", "")).strip().upper() or "UNKNOWN_GENRE",
            city=str(raw.get("city", "")).strip().upper(),
            venue_tier=str(raw.get("venue_tier", "ARENA")).strip().upper(),
            venue_capacity=int(raw.get("venue_capacity", 0)),
            remaining_seats=int(raw.get("remaining_seats", 0)),
            artist_popularity=float(raw.get("artist_popularity", 0.0)),
            min_price_cny=float(raw.get("min_price_cny", 0.0)),
            max_price_cny=float(raw.get("max_price_cny", 0.0)),
            onsale_ts=int(raw.get("onsale_ts", 0)),
            status_flag=str(raw.get("status_flag", "ACTIVE")).strip().upper(),
            is_valid=bool(raw.get("is_valid", True)),
        )


@dataclass(frozen=True)
class ShowSignalVector:
    """Normalized feature vector for a single tour show (batch-independent)."""

    show_id: str
    artist_id: str
    genre: str
    city: str
    venue_tier: str
    onsale_ts: int
    status_flag: str
    remaining_seats: int
    venue_capacity: int
    is_valid: bool
    artist_pop_z: float
    fan_genre_affinity: float
    same_city_bonus: float
    scarcity_ratio: float
    price_accessibility: float
    degenerate_flags: tuple[str, ...]

    def as_feature_tuple(self) -> tuple[float, float, float, float, float]:
        """Return ordered 5-D numerical feature vector."""
        return (
            self.artist_pop_z,
            self.fan_genre_affinity,
            self.same_city_bonus,
            self.scarcity_ratio,
            self.price_accessibility,
        )


@dataclass(frozen=True)
class ShowSignalBatchRequest:
    """Single or batched fan-session candidate lists for feature extraction."""

    sessions: tuple[tuple[FanProfile, tuple[ShowCandidateInput, ...]], ...]
    request_ts: int


@dataclass(frozen=True)
class ShowSignalBatchResponse:
    """Extracted feature vectors grouped by fan_id with validity mask counts."""

    signals_by_fan: dict[str, tuple[ShowSignalVector, ...]]
    valid_count: int
    masked_pad_count: int
