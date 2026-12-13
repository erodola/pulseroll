"""Format-native AHX and HivelyTracker synthesis instruments and PList script entries."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..._validation import validate_bool, validate_int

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

    def __post_init__(self) -> None:
        self.note = validate_int(self.note, min_value=0, max_value=63, name="note")
        self.fixed = validate_bool(self.fixed, name="fixed")
        self.waveform = validate_int(self.waveform, min_value=0, max_value=7, name="waveform")
        self.fx0 = validate_int(self.fx0, min_value=0, max_value=15, name="fx0")
        self.fx0_param = validate_int(self.fx0_param, min_value=0, max_value=255, name="fx0_param")
        self.fx1 = validate_int(self.fx1, min_value=0, max_value=15, name="fx1")
        self.fx1_param = validate_int(self.fx1_param, min_value=0, max_value=255, name="fx1_param")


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

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError(f"Expected str for name, got {type(self.name).__name__}.")
        self.volume = validate_int(self.volume, min_value=0, max_value=255, name="volume")
        self.wave_length = validate_int(self.wave_length, min_value=0, max_value=7, name="wave_length")
        self.envelope_a_frames = validate_int(self.envelope_a_frames, min_value=0, max_value=255, name="envelope_a_frames")
        self.envelope_a_volume = validate_int(self.envelope_a_volume, min_value=0, max_value=255, name="envelope_a_volume")
        self.envelope_d_frames = validate_int(self.envelope_d_frames, min_value=0, max_value=255, name="envelope_d_frames")
        self.envelope_d_volume = validate_int(self.envelope_d_volume, min_value=0, max_value=255, name="envelope_d_volume")
        self.envelope_s_frames = validate_int(self.envelope_s_frames, min_value=0, max_value=255, name="envelope_s_frames")
        self.envelope_r_frames = validate_int(self.envelope_r_frames, min_value=0, max_value=255, name="envelope_r_frames")
        self.envelope_r_volume = validate_int(self.envelope_r_volume, min_value=0, max_value=255, name="envelope_r_volume")
        self.filter_lower = validate_int(self.filter_lower, min_value=0, max_value=127, name="filter_lower")
        self.filter_upper = validate_int(self.filter_upper, min_value=0, max_value=63, name="filter_upper")
        self.filter_speed = validate_int(self.filter_speed, min_value=0, max_value=63, name="filter_speed")
        self.square_lower = validate_int(self.square_lower, min_value=0, max_value=255, name="square_lower")
        self.square_upper = validate_int(self.square_upper, min_value=0, max_value=255, name="square_upper")
        self.square_speed = validate_int(self.square_speed, min_value=0, max_value=255, name="square_speed")
        self.vibrato_delay = validate_int(self.vibrato_delay, min_value=0, max_value=255, name="vibrato_delay")
        self.vibrato_depth = validate_int(self.vibrato_depth, min_value=0, max_value=15, name="vibrato_depth")
        self.vibrato_speed = validate_int(self.vibrato_speed, min_value=0, max_value=255, name="vibrato_speed")
        self.hardcut_release = validate_bool(self.hardcut_release, name="hardcut_release")
        self.hardcut_release_frames = validate_int(
            self.hardcut_release_frames, min_value=0, max_value=7, name="hardcut_release_frames"
        )
        self.plist_speed = validate_int(self.plist_speed, min_value=0, max_value=255, name="plist_speed")
