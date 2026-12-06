"""Data contracts for calibrated ticket purchase conversion scoring and OOD checks."""

from __future__ import annotations

from dataclasses import dataclass

from ..show_signal_builder.contracts import ShowSignalVector


@dataclass(frozen=True)
class ShowCVRRequest:
    """Request to score a fan's show signal vectors with temperature calibration and OOD gating."""

    fan_id: str
    signals: tuple[ShowSignalVector, ...]


@dataclass(frozen=True)
class ShowCVRScore:
    """Calibrated ticket conversion prediction with OOD distance diagnostic."""

    show_id: str
    artist_id: str
    genre: str
    venue_tier: str
    onsale_ts: int
    status_flag: str
    raw_logit: float
    uncalibrated_prob: float
    calibrated_pcvr: float
    ood_distance: float
    is_ood: bool
    is_valid: bool
    confidence_status: str


@dataclass(frozen=True)
class ShowCVRResponse:
    """Batch/session CVR scoring output."""

    fan_id: str
    scores: tuple[ShowCVRScore, ...]
    ood_rejected_count: int
    status: str


@dataclass(frozen=True)
class CalibrationEvalResult:
    """Offline calibration & ranking quality report with empty-positive guard."""

    ece: float
    log_loss: float
    pr_auc: float
    sample_count: int
    positive_count: int
    status: str
