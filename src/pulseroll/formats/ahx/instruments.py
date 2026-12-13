"""Format-native AHX and HivelyTracker synthesis instruments and PList script entries."""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "AHXInstrument",
    "PListEntry",
]


@dataclass(slots=True)
class PListEntry:
    """One per-tick PList script entry inside an :class:`AHXInstrument`."""

    note: int = 0            # 0..60 (0 = none, 1 = C-1 .. 60 = B-5)
    fixed: bool = False      # True = ignore track note/transpose
    waveform: int = 0        # 0 = none, 1 = triangle, 2 = saw, 3 = square, 4 = noise
    fx0: int = 0             # 0..15 (AHX uses 0..5, 12, 15; HVL uses 0..15)
    fx0_param: int = 0       # 0..255
    fx1: int = 0             # 0..15
    fx1_param: int = 0       # 0..255


@dataclass(slots=True)
class AHXInstrument:
    """Honest format-native AHX / HivelyTracker synthesis instrument."""

    name: str = ""
    volume: int = 64
    wave_length: int = 0
    envelope_a_frames: int = 1
    envelope_a_volume: int = 64
    envelope_d_frames: int = 1
    envelope_d_volume: int = 64
    envelope_s_frames: int = 1
    envelope_r_frames: int = 1
    envelope_r_volume: int = 0
    filter_lower: int = 1
    filter_upper: int = 63
    filter_speed: int = 0
    square_lower: int = 32
    square_upper: int = 32
    square_speed: int = 0
    vibrato_delay: int = 0
    vibrato_depth: int = 0
    vibrato_speed: int = 0
    hardcut_release: bool = False
    hardcut_release_frames: int = 0
    plist_speed: int = 1
    plist: list[PListEntry] = field(default_factory=list)
