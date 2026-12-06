"""Calibrated ticket CVR scoring, temperature scaling, OOD rejection, and ECE metrics."""

from .contracts import (
    CalibrationEvalResult,
    ShowCVRRequest,
    ShowCVRResponse,
    ShowCVRScore,
)
from .service import TicketCVRScorerService

__all__ = [
    "CalibrationEvalResult",
    "ShowCVRRequest",
    "ShowCVRResponse",
    "ShowCVRScore",
    "TicketCVRScorerService",
]
