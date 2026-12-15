"""Vortex Tracker II (.vt2) AY-3-8910 / YM2149 chip-tracker format support."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import (
    DEFAULT_VT2_CHIP_FREQ,
    DEFAULT_VT2_INT_FREQ,
    VT2_NOTE_TABLE_NAMES,
    is_damaged_vt2,
    is_valid_vt2,
    probe_vt2,
)
from .effects import VT2_EFFECT_NAMES, VT2_GLOBAL_EFFECTS, decode_vt2_effect, extract_vt2_timing_events
from .instruments import VT2Ornament, VT2Sample, VT2SampleLine
from .song import VT2Song

__all__ = [
    "DEFAULT_VT2_CHIP_FREQ",
    "DEFAULT_VT2_INT_FREQ",
    "VT2Ornament",
    "VT2Sample",
    "VT2SampleLine",
    "VT2Song",
    "VT2_EFFECT_NAMES",
    "VT2_GLOBAL_EFFECTS",
    "VT2_NOTE_TABLE_NAMES",
    "decode_vt2_effect",
    "extract_vt2_timing_events",
    "is_damaged_vt2",
    "is_valid_vt2",
    "probe_vt2",
]


def _might_be_vt2_head(head: bytes, filename: str = "") -> bool:
    if b"\x00" in head:
        return False
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped:
        low = stripped[:8].lower()
        return low == b"[module]" or b"[module]".startswith(low)
    return filename.lower().endswith(".vt2")


def register() -> None:
    """Register the Vortex Tracker II (.vt2) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="vt2",
            loader_name="VT2Song",
            extensions=(".vt2",),
            check_valid=is_valid_vt2,
            check_damaged=is_damaged_vt2,
            probe=probe_vt2,
            factory=VT2Song,
            might_match_head=_might_be_vt2_head,
        )
    )
