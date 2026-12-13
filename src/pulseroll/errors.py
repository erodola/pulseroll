"""Exception hierarchy for pulseroll."""

from __future__ import annotations

__all__ = [
    "PulserollError",
    "FormatError",
    "TruncatedDataError",
    "UnsupportedFormatError",
]


class PulserollError(Exception):
    """Base exception for all pulseroll errors."""


class FormatError(PulserollError, ValueError):
    """Raised when a module file or binary stream is corrupt, malformed, or violates format bounds."""


class TruncatedDataError(FormatError):
    """Raised when a binary stream or block ends before all expected bytes are present."""


class UnsupportedFormatError(PulserollError, NotImplementedError):
    """Raised when a recognized tracker format, version, or feature is not supported."""
