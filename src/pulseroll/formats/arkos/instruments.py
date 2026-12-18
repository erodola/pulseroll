"""Arkos Tracker 2/3 (``.aks``) native PSG/digi synthesis, table, and subsong structures."""

from __future__ import annotations

import array
from dataclasses import dataclass, field
from typing import Literal

from ..._validation import validate_bool, validate_float, validate_int
from ...pcm import SampleBuffer
from ...types import Subsong

__all__ = [
    "ARKOS_CHANNEL_LINKS",
    "ARKOS_DEFAULT_DIGIDRUM_NOTE",
    "ARKOS_DEFAULT_PSG_FREQUENCY_HZ",
    "ARKOS_DEFAULT_REPLAY_HZ",
    "ARKOS_MIXING_OUTPUTS",
    "ARKOS_PSG_TYPES",
    "ArkosArpeggio",
    "ArkosAutoSpread",
    "ArkosInstrument",
    "ArkosInstrumentCell",
    "ArkosPSGConfig",
    "ArkosPattern",
    "ArkosPitchTable",
    "ArkosPosition",
    "ArkosSampleData",
    "ArkosSpecialTrack",
    "ArkosSubsong",
]

ARKOS_DEFAULT_PSG_FREQUENCY_HZ: int = 2_000_000
ARKOS_DEFAULT_REPLAY_HZ: float = 50.0
ARKOS_DEFAULT_DIGIDRUM_NOTE: int = 72  # C-6 per AT3 PsgValues.h:91 (12 * 6)

ARKOS_PSG_TYPES: tuple[str, ...] = ("ay", "ym")
ARKOS_MIXING_OUTPUTS: tuple[str, ...] = ("ABC", "ACB", "BAC", "BCA", "CAB", "CBA", "left", "center", "right")
_MIXING_OUTPUT_CANON: dict[str, str] = {m.lower(): m for m in ARKOS_MIXING_OUTPUTS}
ARKOS_CHANNEL_LINKS: tuple[str, ...] = (
    "noSoftwareNoHardware",
    "softwareOnly",
    "hardwareOnly",
    "softwareAndHardware",
    "softwareToHardware",
    "hardwareToSoftware",
)


def _check_str(value: object, *, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"Expected str for {name}, got {type(value).__name__}.")
    return value


@dataclass(slots=True)
class ArkosPSGConfig:
    """Configuration for one AY-3-8912 / YM2149F PSG chip inside an Arkos subsong."""

    psg_type: Literal["ay", "ym"] | str = "ym"
    frequency_hz: int = ARKOS_DEFAULT_PSG_FREQUENCY_HZ
    reference_frequency_hz: float = 440.0
    sample_player_frequency_hz: int = 11_025
    mixing_output: str = "ABC"

    def __post_init__(self) -> None:
        psg_t = _check_str(self.psg_type, name="psg_type").lower()
        if psg_t not in ARKOS_PSG_TYPES:
            raise ValueError(f"psg_type must be one of {ARKOS_PSG_TYPES}, got {self.psg_type!r}.")
        self.psg_type = psg_t
        self.frequency_hz = validate_int(self.frequency_hz, min_value=1, max_value=100_000_000, name="frequency_hz")
        self.reference_frequency_hz = validate_float(
            self.reference_frequency_hz,
            min_value=1.0,
            max_value=100_000.0,
            name="reference_frequency_hz",
        )
        self.sample_player_frequency_hz = validate_int(
            self.sample_player_frequency_hz,
            min_value=1,
            max_value=1_000_000,
            name="sample_player_frequency_hz",
        )
        raw_mix = _check_str(self.mixing_output, name="mixing_output").strip()
        canon_mix = _MIXING_OUTPUT_CANON.get(raw_mix.lower())
        if canon_mix is None:
            raise ValueError(f"mixing_output must be one of {ARKOS_MIXING_OUTPUTS}, got {self.mixing_output!r}.")
        self.mixing_output = canon_mix

    @classmethod
    def cpc(cls) -> ArkosPSGConfig:
        """Return an Amstrad CPC AY-3-8912 (1 MHz) PSG configuration."""
        return cls(psg_type="ay", frequency_hz=1_000_000)

    @classmethod
    def atari_st(cls) -> ArkosPSGConfig:
        """Return an Atari ST YM2149F (2 MHz) PSG configuration."""
        return cls(psg_type="ym", frequency_hz=2_000_000)

    @classmethod
    def spectrum(cls) -> ArkosPSGConfig:
        """Return a ZX Spectrum AY-3-8912 (1.7734 MHz) PSG configuration."""
        return cls(psg_type="ay", frequency_hz=1_773_400)


@dataclass(slots=True)
class ArkosAutoSpread:
    """Arkos Tracker 3 envelope section auto-spread loop configuration."""

    psg_section: str = ""
    loop_start_index: int = 0
    end_index: int = 0
    is_looping: bool = False

    def __post_init__(self) -> None:
        self.psg_section = _check_str(self.psg_section, name="psg_section")
        self.loop_start_index = validate_int(self.loop_start_index, min_value=0, name="loop_start_index")
        self.end_index = validate_int(self.end_index, min_value=0, name="end_index")
        self.is_looping = validate_bool(self.is_looping, name="is_looping")


@dataclass(slots=True)
class ArkosInstrumentCell:
    """One tick/step frame inside a PSG :class:`ArkosInstrument`."""

    volume: int = 0
    noise: int = 0
    primary_period: int = 0
    primary_arpeggio_note_in_octave: int = 0
    primary_arpeggio_octave: int = 0
    primary_pitch: int = 0
    link: str = "noSoftwareNoHardware"
    ratio: int = 4
    hardware_envelope: int = 8
    secondary_period: int = 0
    secondary_arpeggio_note_in_octave: int = 0
    secondary_arpeggio_octave: int = 0
    secondary_pitch: int = 0
    is_retrig: bool = False
    extra_fields: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.volume = validate_int(self.volume, min_value=0, max_value=15, name="volume")
        self.noise = validate_int(self.noise, min_value=0, max_value=31, name="noise")
        self.primary_period = validate_int(self.primary_period, min_value=-65535, max_value=65535, name="primary_period")
        self.primary_arpeggio_note_in_octave = validate_int(
            self.primary_arpeggio_note_in_octave,
            min_value=-12,
            max_value=12,
            name="primary_arpeggio_note_in_octave",
        )
        self.primary_arpeggio_octave = validate_int(
            self.primary_arpeggio_octave,
            min_value=-16,
            max_value=16,
            name="primary_arpeggio_octave",
        )
        self.primary_pitch = validate_int(self.primary_pitch, min_value=-65535, max_value=65535, name="primary_pitch")
        link = _check_str(self.link, name="link")
        if link not in ARKOS_CHANNEL_LINKS:
            raise ValueError(f"link must be one of {ARKOS_CHANNEL_LINKS}, got {self.link!r}.")
        self.link = link
        self.ratio = validate_int(self.ratio, min_value=0, max_value=15, name="ratio")
        self.hardware_envelope = validate_int(
            self.hardware_envelope, min_value=0, max_value=15, name="hardware_envelope"
        )
        self.secondary_period = validate_int(
            self.secondary_period, min_value=-65535, max_value=65535, name="secondary_period"
        )
        self.secondary_arpeggio_note_in_octave = validate_int(
            self.secondary_arpeggio_note_in_octave,
            min_value=-12,
            max_value=12,
            name="secondary_arpeggio_note_in_octave",
        )
        self.secondary_arpeggio_octave = validate_int(
            self.secondary_arpeggio_octave,
            min_value=-16,
            max_value=16,
            name="secondary_arpeggio_octave",
        )
        self.secondary_pitch = validate_int(
            self.secondary_pitch, min_value=-65535, max_value=65535, name="secondary_pitch"
        )
        self.is_retrig = validate_bool(self.is_retrig, name="is_retrig")
        self.extra_fields = {
            _check_str(k, name="extra_fields key"): _check_str(v, name="extra_fields value")
            for k, v in self.extra_fields.items()
        }


@dataclass(slots=True)
class ArkosSampleData:
    """Unsigned 8-bit PCM digi-drum / sample payload attached to a ``"digi"``/``"sample"`` instrument."""

    frequency_hz: int = 44_100
    amplification_ratio: float = 1.0
    original_filename: str = ""
    loop_start_index: int = 0
    end_index: int = 0
    is_looping: bool = False
    digidrum_note: int = ARKOS_DEFAULT_DIGIDRUM_NOTE
    pcm_u8: bytes = b""

    def __post_init__(self) -> None:
        self.frequency_hz = validate_int(self.frequency_hz, min_value=1, max_value=1_000_000, name="frequency_hz")
        self.amplification_ratio = validate_float(
            self.amplification_ratio, min_value=0.0, max_value=1000.0, name="amplification_ratio"
        )
        self.original_filename = _check_str(self.original_filename, name="original_filename")
        self.loop_start_index = validate_int(self.loop_start_index, min_value=0, name="loop_start_index")
        self.end_index = validate_int(self.end_index, min_value=0, name="end_index")
        self.is_looping = validate_bool(self.is_looping, name="is_looping")
        self.digidrum_note = validate_int(self.digidrum_note, min_value=0, max_value=127, name="digidrum_note")
        if not isinstance(self.pcm_u8, (bytes, bytearray, memoryview)):
            raise TypeError(f"pcm_u8 must be bytes-like, got {type(self.pcm_u8).__name__}.")
        self.pcm_u8 = bytes(self.pcm_u8)

    def to_sample_buffer(self) -> SampleBuffer:
        """Convert this unsigned 8-bit PCM payload into a :class:`~pulseroll.SampleBuffer`."""
        return SampleBuffer(
            name=self.original_filename,
            sample_rate=self.frequency_hz,
            depth=8,
            loop_start=self.loop_start_index if self.is_looping else None,
            loop_end=self.end_index if self.is_looping else None,
            loop_mode=1 if self.is_looping else 0,
            data=array.array("B", self.pcm_u8),
        )


@dataclass(slots=True)
class ArkosInstrument:
    """Arkos Tracker PSG or digi-sample instrument (slot 0 is the empty/RST sentinel)."""

    name: str = ""
    instrument_type: Literal["psg", "digi", "sample"] | str = "psg"
    color_argb: int = 0xFFC0C0C0
    speed: int = 0
    is_retrig: bool = False
    loop_start_index: int = 0
    end_index: int = 0
    is_looping: bool = False
    is_sfx_exported: bool = True
    cells: list[ArkosInstrumentCell] = field(default_factory=list)
    sample: ArkosSampleData | None = None
    auto_spreads: list[ArkosAutoSpread] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.name = _check_str(self.name, name="name")
        itype = _check_str(self.instrument_type, name="instrument_type").lower()
        if itype == "sample":
            itype = "digi"
        if itype not in ("psg", "digi"):
            raise ValueError(f"instrument_type must be 'psg', 'digi', or 'sample', got {self.instrument_type!r}.")
        self.instrument_type = itype
        self.color_argb = validate_int(self.color_argb, min_value=0, max_value=0xFFFFFFFF, name="color_argb")
        self.speed = validate_int(self.speed, min_value=0, max_value=255, name="speed")
        self.is_retrig = validate_bool(self.is_retrig, name="is_retrig")
        self.loop_start_index = validate_int(self.loop_start_index, min_value=0, name="loop_start_index")
        self.end_index = validate_int(self.end_index, min_value=0, name="end_index")
        self.is_looping = validate_bool(self.is_looping, name="is_looping")
        self.is_sfx_exported = validate_bool(self.is_sfx_exported, name="is_sfx_exported")
        if self.instrument_type == "digi" and self.sample is not None:
            smp = self.sample
            if self.loop_start_index == 0 and smp.loop_start_index != 0:
                self.loop_start_index = smp.loop_start_index
            elif smp.loop_start_index == 0 and self.loop_start_index != 0:
                smp.loop_start_index = self.loop_start_index
            if self.end_index == 0 and smp.end_index != 0:
                self.end_index = smp.end_index
            elif smp.end_index == 0 and self.end_index != 0:
                smp.end_index = self.end_index
            elif self.end_index == 0 and smp.end_index == 0 and smp.pcm_u8:
                resolved_end = len(smp.pcm_u8) - 1
                self.end_index = resolved_end
                smp.end_index = resolved_end
            looping = self.is_looping or smp.is_looping
            self.is_looping = looping
            smp.is_looping = looping

    @classmethod
    def empty(cls) -> ArkosInstrument:
        """Create the canonical slot-0 ``Empty`` (RST) sentinel instrument."""
        return cls(
            name="Empty",
            instrument_type="psg",
            color_argb=0xFFC0C0C0,
            speed=255,
            is_retrig=False,
            loop_start_index=0,
            end_index=0,
            is_looping=True,
            is_sfx_exported=True,
            cells=[ArkosInstrumentCell(volume=0, link="noSoftwareNoHardware")],
        )


@dataclass(slots=True)
class ArkosArpeggio:
    """Song-global arpeggio expression table (slot 0 is the empty default)."""

    name: str = ""
    speed: int = 0
    shift: int = 0
    loop_start_index: int = 0
    end_index: int = 0
    values: list[int] = field(default_factory=lambda: [0])

    def __post_init__(self) -> None:
        self.name = _check_str(self.name, name="name")
        self.speed = validate_int(self.speed, min_value=0, max_value=255, name="speed")
        self.shift = validate_int(self.shift, min_value=0, max_value=255, name="shift")
        self.loop_start_index = validate_int(self.loop_start_index, min_value=0, name="loop_start_index")
        self.end_index = validate_int(self.end_index, min_value=0, name="end_index")
        self.values = [validate_int(v, min_value=-128, max_value=127, name="value") for v in self.values]

    @classmethod
    def empty(cls) -> ArkosArpeggio:
        """Create the canonical slot-0 empty arpeggio expression."""
        return cls(name="Empty", speed=0, shift=0, loop_start_index=0, end_index=0, values=[0])


@dataclass(slots=True)
class ArkosPitchTable:
    """Song-global pitch expression table (slot 0 is the empty default)."""

    name: str = ""
    speed: int = 0
    shift: int = 0
    loop_start_index: int = 0
    end_index: int = 0
    values: list[int] = field(default_factory=lambda: [0])

    def __post_init__(self) -> None:
        self.name = _check_str(self.name, name="name")
        self.speed = validate_int(self.speed, min_value=0, max_value=255, name="speed")
        self.shift = validate_int(self.shift, min_value=0, max_value=255, name="shift")
        self.loop_start_index = validate_int(self.loop_start_index, min_value=0, name="loop_start_index")
        self.end_index = validate_int(self.end_index, min_value=0, name="end_index")
        self.values = [validate_int(v, min_value=-32768, max_value=32767, name="value") for v in self.values]

    @classmethod
    def empty(cls) -> ArkosPitchTable:
        """Create the canonical slot-0 empty pitch expression."""
        return cls(name="Empty", speed=0, shift=0, loop_start_index=0, end_index=0, values=[0])


@dataclass(slots=True)
class ArkosSpecialTrack:
    """Sparse row-indexed speed or event track inside an Arkos subsong."""

    index: int = 0
    cells: dict[int, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.index = validate_int(self.index, min_value=0, name="index")
        cleaned: dict[int, int] = {}
        for row, val in self.cells.items():
            r = validate_int(row, min_value=0, max_value=255, name="row")
            v = validate_int(val, min_value=0, max_value=255, name="value")
            cleaned[r] = v
        self.cells = cleaned

    def value_at(self, row: int) -> int | None:
        """Return the value at exact ``row``, or ``None``."""
        return self.cells.get(row)

    def latest_value(self, row: int) -> int | None:
        """Return the most recent value at or before ``row``, or ``None``."""
        best_row = -1
        best_val: int | None = None
        for r, v in self.cells.items():
            if r <= row and r >= best_row:
                best_row = r
                best_val = v
        return best_val


@dataclass(slots=True)
class ArkosPattern:
    """Arkos Tracker pattern definition linking channel tracks and special tracks."""

    track_indexes: list[int] = field(default_factory=list)
    speed_track_index: int = 0
    event_track_index: int = 0
    color_argb: int = 0xFF808080

    def __post_init__(self) -> None:
        self.track_indexes = [validate_int(t, min_value=0, max_value=0xFFFF, name="track_index") for t in self.track_indexes]
        self.speed_track_index = validate_int(self.speed_track_index, min_value=0, name="speed_track_index")
        self.event_track_index = validate_int(self.event_track_index, min_value=0, name="event_track_index")
        self.color_argb = validate_int(self.color_argb, min_value=0, max_value=0xFFFFFFFF, name="color_argb")


@dataclass(slots=True)
class ArkosPosition:
    """One linker position referencing an :class:`ArkosPattern` with height and per-channel transposes."""

    pattern_index: int = 0
    height: int = 64
    marker_name: str = ""
    marker_color: int = 0xFF808080
    transpositions: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.pattern_index = validate_int(self.pattern_index, min_value=0, name="pattern_index")
        self.height = validate_int(self.height, min_value=1, max_value=256, name="height")
        self.marker_name = _check_str(self.marker_name, name="marker_name")
        self.marker_color = validate_int(self.marker_color, min_value=0, max_value=0xFFFFFFFF, name="marker_color")
        self.transpositions = [validate_int(t, min_value=-128, max_value=127, name="transposition") for t in self.transpositions]


class ArkosSubsong(Subsong):
    """Subsong within an :class:`~pulseroll.formats.arkos.ArkosSong`.

    Extends :class:`~pulseroll.Subsong` with multi-PSG chip configurations,
    linker positions (variable heights, markers, per-channel transpositions),
    pattern definitions, and sparse speed/event special tracks.
    """

    def __init__(
        self,
        *,
        name: str = "Main",
        psgs: list[ArkosPSGConfig] | None = None,
        initial_speed: int = 6,
        replay_frequency_hz: float = ARKOS_DEFAULT_REPLAY_HZ,
        loop_start_position: int = 0,
        end_position: int = 0,
        digi_channel: int = 0,
        highlight_spacing: int = 4,
        secondary_highlight: int = 4,
        n_rows: int = 64,
        positions: list[ArkosPosition] | None = None,
        patterns: list[ArkosPattern] | None = None,
        speed_tracks: dict[int, ArkosSpecialTrack] | None = None,
        event_tracks: dict[int, ArkosSpecialTrack] | None = None,
        track_metadata: dict[int, dict[str, str]] | None = None,
    ) -> None:
        if psgs is None:
            psg_list = [ArkosPSGConfig.atari_st()]
        else:
            if not isinstance(psgs, list) or not psgs:
                raise TypeError("psgs must be a non-empty list of ArkosPSGConfig instances.")
            for i, p in enumerate(psgs):
                if not isinstance(p, ArkosPSGConfig):
                    raise TypeError(f"Expected ArkosPSGConfig at psgs[{i}], got {type(p).__name__}.")
            psg_list = list(psgs)
        n_channels = 3 * len(psg_list)
        spd = validate_int(initial_speed, min_value=1, max_value=255, name="initial_speed")
        hz = validate_float(replay_frequency_hz, min_value=1.0, max_value=1000.0, name="replay_frequency_hz")
        hl1 = validate_int(highlight_spacing, min_value=1, max_value=255, name="highlight_spacing")
        hl2 = validate_int(secondary_highlight, min_value=1, max_value=255, name="secondary_highlight")
        super().__init__(
            n_channels,
            n_rows=n_rows,
            name=name,
            tick_hz=hz,
            speeds=[spd],
            restart_order=max(0, loop_start_position),
            highlight_a=hl1,
            highlight_b=hl2,
            effect_columns=[4] * n_channels,
            supports_transposes=True,
        )
        self.psgs: list[ArkosPSGConfig] = psg_list
        self.digi_channel: int = validate_int(
            digi_channel, min_value=0, max_value=max(0, n_channels - 1), name="digi_channel"
        )
        self.highlight_spacing: int = hl1
        self.secondary_highlight: int = hl2
        self.loop_start_position: int = validate_int(loop_start_position, min_value=0, name="loop_start_position")
        self.end_position: int = validate_int(end_position, min_value=0, name="end_position")
        self.positions: list[ArkosPosition] = list(positions) if positions is not None else []
        self.patterns: list[ArkosPattern] = list(patterns) if patterns is not None else []
        self.speed_tracks: dict[int, ArkosSpecialTrack] = dict(speed_tracks) if speed_tracks is not None else {}
        self.event_tracks: dict[int, ArkosSpecialTrack] = dict(event_tracks) if event_tracks is not None else {}
        self.track_metadata: dict[int, dict[str, str]] = (
            {k: dict(v) for k, v in track_metadata.items()} if track_metadata is not None else {}
        )

    @property
    def initial_speed(self) -> int:
        """Initial ticks-per-row speed for this subsong."""
        return self.speeds[0] if self.speeds else 6

    @initial_speed.setter
    def initial_speed(self, value: int) -> None:
        v = validate_int(value, min_value=1, max_value=255, name="initial_speed")
        self.speeds = [v]

    @property
    def replay_frequency_hz(self) -> float:
        """Replay tick rate in Hz (e.g. ``50.0`` for PAL, ``60.0`` for NTSC)."""
        return self.tick_hz

    @replay_frequency_hz.setter
    def replay_frequency_hz(self, value: float) -> None:
        self.tick_hz = validate_float(value, min_value=1.0, max_value=1000.0, name="replay_frequency_hz")
