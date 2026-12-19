"""Format-native DefleMask (.dmf) instruments, macros, wavetables, and lazy PCM samples."""

from __future__ import annotations

import array
import functools
import os
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, BinaryIO

from ... import _io
from ..._validation import validate_bool, validate_int, validate_optional_int
from ...pcm import SampleBuffer, Wavetable, as_pcm, numpy_to_pcm
from .systems import dmf_rate_to_hz, dmf_scaled_sample_length, hz_to_dmf_rate

__all__ = [
    "DMFC64Params",
    "DMFFMOperator",
    "DMFFMParams",
    "DMFGBParams",
    "DMFInstrument",
    "DMFMacro",
    "DMFSample",
    "DMFWavetable",
]


@dataclass(slots=True)
class DMFFMOperator:
    """One FM operator inside a DefleMask FM instrument."""

    am: int = 0
    ar: int = 31
    dr: int = 0
    mult: int = 1
    rr: int = 15
    sl: int = 0
    tl: int = 0
    dt2: int = 0
    rs: int = 0
    dt: int = 0
    d2r: int = 0
    ssg_eg: int = 0
    # OPLL / legacy (< v19) operator fields
    dam: int = 0
    dvb: int = 0
    egt: int = 0
    ksl: int = 0
    ksr: int = 0
    sus: int = 0
    vib: int = 0
    ws: int = 0


@dataclass(slots=True)
class DMFFMParams:
    """Format-native DefleMask FM synthesis block (YM2612, YM2151, YM2610, OPLL/VRC7)."""

    alg: int = 0
    fb: int = 0
    fms: int = 0
    ams: int = 0
    opll_preset: int = 0
    operators: list[DMFFMOperator] = field(default_factory=lambda: [DMFFMOperator() for _ in range(4)])


@dataclass(slots=True)
class DMFMacro:
    """One DefleMask STD macro envelope (volume, arpeggio, duty/noise, or wavetable)."""

    values: list[int] = field(default_factory=list)
    loop: int = 255
    mode: int = 0  # Arpeggio macro mode: 0 = normal (relative), 1 = fixed


@dataclass(slots=True)
class DMFC64Params:
    """Format-native DefleMask Commodore 64 SID synthesis parameters."""

    tri_on: bool = False
    saw_on: bool = True
    pulse_on: bool = False
    noise_on: bool = False
    attack: int = 0
    decay: int = 0
    sustain: int = 15
    release: int = 0
    duty: int = 50  # Native DefleMask 0..100 percentage
    ring_mod: bool = False
    osc_sync: bool = False
    to_filter: bool = False
    vol_is_cutoff: bool = False
    init_filter: bool = False
    resonance: int = 0
    cutoff: int = 50  # Native DefleMask 0..100 percentage
    hp: bool = False
    bp: bool = False
    lp: bool = False
    ch3_off: bool = False


@dataclass(slots=True)
class DMFGBParams:
    """Format-native DefleMask Game Boy hardware envelope parameters (v18+)."""

    env_vol: int = 15
    env_dir: int = 0
    env_len: int = 2
    sound_len: int = 64  # 64 = infinite


@dataclass(slots=True)
class DMFInstrument:
    """Honest format-native DefleMask instrument (``mode=0`` STD or ``mode=1`` FM)."""

    name: str = ""
    mode: int = 0  # 0 = STD, 1 = FM
    fm: DMFFMParams | None = None
    vol_macro: DMFMacro = field(default_factory=DMFMacro)
    arp_macro: DMFMacro = field(default_factory=DMFMacro)
    duty_macro: DMFMacro = field(default_factory=DMFMacro)
    wave_macro: DMFMacro = field(default_factory=DMFMacro)
    c64: DMFC64Params | None = None
    gb: DMFGBParams | None = None
    _legacy_gb_snapshot: DMFGBParams | None = field(default=None, init=False, repr=False, compare=False)
    dmp_system: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError(f"Expected str for DMFInstrument.name, got {type(self.name).__name__}.")
        self.mode = validate_int(self.mode, min_value=0, max_value=1, name="mode")
        if self.dmp_system is not None:
            sys_val = validate_int(self.dmp_system, min_value=1, max_value=0xFF, name="dmp_system")
            if sys_val not in (1, 2, 3, 4, 5, 6, 7, 8, 9, 0x17):
                from .patch import _EXTENDED_TO_DMP_SYSTEM

                if sys_val in _EXTENDED_TO_DMP_SYSTEM:
                    sys_val = _EXTENDED_TO_DMP_SYSTEM[sys_val]
                else:
                    raise ValueError(f"Unsupported dmp_system code 0x{sys_val:02X}.")
            self.dmp_system = sys_val
        if self.mode == 1 and self.fm is None:
            self.fm = DMFFMParams()

    def to_bytes(self, *, system: int | None = None) -> bytes:
        """Serialize this instrument to standalone DefleMask v11 ``.dmp`` bytes."""
        from .patch import serialize_dmp

        return serialize_dmp(self, system=system)

    def save(
        self,
        target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        system: int | None = None,
    ) -> None:
        """Write this instrument as a standalone ``.dmp`` file to a path or writable stream."""
        _io.write(target, self.to_bytes(system=system))

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> DMFInstrument:
        """Parse a :class:`DMFInstrument` from in-memory ``.dmp`` bytes (including compressed containers)."""
        from ...instruments import _unwrap_instrument_bytes
        from .patch import parse_dmp

        return parse_dmp(
            _unwrap_instrument_bytes(
                data,
                filename=filename,
                max_decompressed_bytes=max_decompressed_bytes,
                max_input_bytes=max_input_bytes,
            )
        )

    @classmethod
    def from_file(
        cls,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> DMFInstrument:
        """Load a :class:`DMFInstrument` from a standalone ``.dmp`` path or stream (including compressed containers)."""
        from ...instruments import _read_instrument_source_bytes
        from .patch import parse_dmp

        raw, _, _ = _read_instrument_source_bytes(
            source,
            filename=filename,
            max_decompressed_bytes=max_decompressed_bytes,
            max_raw_bytes=max_input_bytes,
        )
        return parse_dmp(raw)


@dataclass(frozen=True, slots=True)
class _DMFWaveDecoder:
    """Picklable callable decoder for lazy DefleMask wavetable payloads."""

    max_val: int
    is_i32: bool

    def __call__(self, raw: bytes) -> list[int]:
        mask = self.max_val
        if self.is_i32:
            count = len(raw) // 4
            if count == 0:
                return []
            vals = struct.unpack(f"<{count}i", raw[: count * 4])
            return [v & mask for v in vals] if mask > 0 else [0] * count
        return [v & mask for v in raw] if mask > 0 else [0] * len(raw)


@functools.lru_cache(maxsize=None)
def _dmf_wave_i32_decoder(max_val: int) -> Callable[[bytes], list[int]]:
    return _DMFWaveDecoder(max_val=max_val, is_i32=True)


@functools.lru_cache(maxsize=None)
def _dmf_wave_u8_decoder(max_val: int) -> Callable[[bytes], list[int]]:
    return _DMFWaveDecoder(max_val=max_val, is_i32=False)


def _decode_dmf_wave_fds4_to_6(raw: bytes) -> list[int]:
    """Decode legacy v25 4-bit NES+FDS wavetable (i32le 0..15) into canonical 6-bit (0..63)."""
    count = len(raw) // 4
    if count == 0:
        return []
    return [(v & 15) * 4 for v in struct.unpack(f"<{count}i", raw[: count * 4])]


class DMFWavetable(Wavetable):
    """DefleMask wavetable with lazy ``_pending`` sample decoding."""

    __slots__ = ()

    def __init__(
        self,
        *,
        width: int | None = None,
        max_val: int = 31,
        data: list[int] | None = None,
        pending_raw: bytes | None = None,
        legacy_u8: bool = False,
        fds_4bit: bool = False,
    ) -> None:
        if pending_raw is not None:
            if legacy_u8:
                decoder = _dmf_wave_u8_decoder(max_val)
            elif fds_4bit:
                decoder = _decode_dmf_wave_fds4_to_6
            else:
                decoder = _dmf_wave_i32_decoder(max_val)
            super().__init__(width=width, max_val=max_val, pending=(pending_raw, decoder))
        else:
            super().__init__(width=width, max_val=max_val, data=data)


def _decode_dmf_pcm16(raw: bytes) -> array.array[int]:
    usable = raw[:-1] if (len(raw) & 1) else raw
    return as_pcm(usable, sample_width=2)


def _decode_dmf_pcm8_from_words(raw: bytes) -> array.array[int]:
    """Decode DefleMask's 16-bit-word storage of 8-bit unsigned (0x80-centered) PCM into signed i8."""
    count = len(raw) // 2
    if count == 0:
        return array.array("b")
    words = struct.unpack(f"<{count}h", raw[: count * 2])
    return array.array("b", (max(-128, min(127, w - 0x80)) for w in words))


class DMFSample(SampleBuffer):
    """DefleMask PCM sample with lazy ``_pending`` decoding and lossless raw wire preservation.

    DefleMask stores both 8-bit and 16-bit samples on disk as little-endian
    16-bit words (with 8-bit samples centered at ``0x80``). Untouched wire bytes
    pass through verbatim on save; mutating ``.data`` in place or reassigning it
    re-encodes cleanly.
    """

    __slots__ = (
        "_rate_idx",
        "_dmf_depth",
        "pitch",
        "amp",
        "_cut_start",
        "_cut_end",
        "_declared_length",
        "_raw_payload",
        "_raw_depth",
    )
    _DIFF_PROPERTIES = ("rate_idx", "sample_rate", "depth", "effective_cut_start", "effective_cut_end")

    def __init__(
        self,
        *,
        name: str = "",
        rate_idx: int = 4,
        pitch: int = 5,
        amp: int = 50,
        depth: int = 16,
        cut_start: int | None = None,
        cut_end: int | None = None,
        declared_length: int | None = None,
        raw_payload: bytes | None = None,
        data: array.array[int] | None = None,
    ) -> None:
        r_idx = validate_int(rate_idx, min_value=0, max_value=5, name="rate_idx")
        p_val = validate_int(pitch, min_value=0, max_value=10, name="pitch")
        a_val = validate_int(amp, min_value=0, max_value=100, name="amp")
        d_val = validate_int(depth, min_value=8, max_value=16, name="depth")
        if d_val not in (8, 16):
            raise ValueError(f"DMFSample depth must be 8 or 16, got {d_val}.")
        c_start = validate_optional_int(cut_start, min_value=0, name="cut_start")
        c_end = validate_optional_int(cut_end, min_value=0, name="cut_end")
        if c_start is not None and c_end is not None and c_end < c_start:
            raise ValueError(f"DMFSample cut_end ({c_end}) must be >= cut_start ({c_start}).")
        if raw_payload is not None and data is not None:
            raise ValueError("Cannot pass both raw_payload and data to DMFSample.")
        if declared_length is not None:
            decl_len: int = validate_int(declared_length, min_value=0, name="declared_length")
        elif data is not None:
            decl_len = len(data)
        elif raw_payload is not None:
            decl_len = len(raw_payload) // 2
        else:
            decl_len = 0
        scaled_len = dmf_scaled_sample_length(decl_len, p_val)
        if c_start is not None and c_start > scaled_len:
            raise ValueError(f"DMFSample cut_start ({c_start}) exceeds pitch-scaled length ({scaled_len}).")
        if c_end is not None and c_end > scaled_len:
            raise ValueError(f"DMFSample cut_end ({c_end}) exceeds pitch-scaled length ({scaled_len}).")
        self._rate_idx: int = r_idx
        self.pitch: int = p_val
        self.amp: int = a_val
        self._cut_start: int | None = c_start
        self._cut_end: int | None = c_end
        self._declared_length: int = decl_len
        self._raw_payload: bytes | None = bytes(raw_payload) if raw_payload is not None else None
        self._raw_depth: int | None = d_val if raw_payload is not None else None
        hz = dmf_rate_to_hz(r_idx)
        if raw_payload is not None:
            decoder = _decode_dmf_pcm8_from_words if d_val == 8 else _decode_dmf_pcm16
            super().__init__(
                name=name,
                sample_rate=hz,
                depth=d_val,
                pending=(self._raw_payload, decoder),  # type: ignore[arg-type]
            )
        else:
            super().__init__(
                name=name,
                sample_rate=hz,
                depth=d_val,
                data=data,
            )

    @classmethod
    def from_numpy(
        cls,
        arr: Any,
        *,
        name: str = "",
        sample_rate: int = 22050,
        sample_width: int | None = None,
        loop_start: int | None = None,
        loop_end: int | None = None,
        loop_mode: int = 0,
    ) -> DMFSample:
        """Construct a :class:`DMFSample` from a 1D NumPy array (requires optional NumPy)."""
        del loop_start, loop_end, loop_mode
        pcm = numpy_to_pcm(arr, sample_width=sample_width)
        depth = 16 if pcm.typecode == "h" else 8
        r_idx = hz_to_dmf_rate(validate_int(sample_rate, min_value=0, name="sample_rate"))
        return cls(name=name, rate_idx=r_idx, depth=depth, data=pcm)

    @property
    def depth(self) -> int:
        """Sample bit depth (``8`` or ``16``). Changing depth invalidates cached wire bytes."""
        return self._dmf_depth

    @depth.setter
    def depth(self, value: int) -> None:
        d_val = validate_int(value, min_value=8, max_value=16, name="depth")
        if d_val not in (8, 16):
            raise ValueError(f"DMFSample depth must be 8 or 16, got {d_val}.")
        cur = getattr(self, "_raw_depth", None)
        if getattr(self, "_pending", None) is not None and cur is not None and d_val != cur:
            # Materialize with original decoder before switching target depth
            _ = self.data
        if cur is not None and d_val != cur:
            self._raw_payload = None
            self._raw_depth = None
        self._dmf_depth = d_val

    @property
    def rate_idx(self) -> int:
        """DefleMask 0..5 sample rate index (synchronized with :attr:`sample_rate`)."""
        return self._rate_idx

    @rate_idx.setter
    def rate_idx(self, value: int) -> None:
        self._rate_idx = validate_int(value, min_value=0, max_value=5, name="rate_idx")

    @property
    def sample_rate(self) -> int:
        """Playback sample rate in Hz (synchronized with :attr:`rate_idx`)."""
        return dmf_rate_to_hz(self._rate_idx)

    @sample_rate.setter
    def sample_rate(self, value: int) -> None:
        hz = validate_int(value, min_value=0, name="sample_rate")
        self._rate_idx = hz_to_dmf_rate(hz)

    @property
    def cut_start(self) -> int | None:
        """Optional v27 sample start cut point (or ``None`` when unset)."""
        return self._cut_start

    @cut_start.setter
    def cut_start(self, value: int | None) -> None:
        self._cut_start = validate_optional_int(value, min_value=0, name="cut_start")

    @property
    def cut_end(self) -> int | None:
        """Optional v27 sample end cut point (or ``None`` when unset)."""
        return self._cut_end

    @cut_end.setter
    def cut_end(self, value: int | None) -> None:
        self._cut_end = validate_optional_int(value, min_value=0, name="cut_end")

    @property
    def effective_cut_start(self) -> int:
        """Effective start cut point (``0`` when :attr:`cut_start` is ``None``)."""
        return 0 if self._cut_start is None else self._cut_start

    @property
    def effective_cut_end(self) -> int:
        """Effective end cut point (pitch-scaled length when :attr:`cut_end` is ``None``)."""
        if self._cut_end is not None:
            return self._cut_end
        return dmf_scaled_sample_length(self.declared_length, self.pitch)

    @property
    def declared_length(self) -> int:
        if self._data is not None and self._data_was_mutated():
            return len(self._data)
        return self._declared_length

    @declared_length.setter
    def declared_length(self, value: int) -> None:
        self._declared_length = validate_int(value, min_value=0, name="declared_length")
        if self._data is not None and self._raw_payload is None:
            self._decoded_snapshot = self._data.tobytes()

    def raw_pending_bytes(self) -> bytes | None:
        if self._raw_depth is not None and self.depth != self._raw_depth:
            return None
        if self._pending is not None:
            return self._pending[0]
        if self._raw_payload is not None and not self._data_was_mutated():
            return self._raw_payload
        return None

    def _on_data_mutated(self, value: array.array[int]) -> None:
        self._raw_payload = None
        self._raw_depth = None
        self._declared_length = len(value)
        if self.cut_start is not None or self.cut_end is not None:
            self.cut_start = 0
            self.cut_end = dmf_scaled_sample_length(len(value), self.pitch)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DMFSample):
            return NotImplemented
        if (
            self.rate_idx != other.rate_idx
            or self.pitch != other.pitch
            or self.amp != other.amp
            or self.effective_cut_start != other.effective_cut_start
            or self.effective_cut_end != other.effective_cut_end
            or self.declared_length != other.declared_length
        ):
            return False
        return super().__eq__(other)


def validate_c64_params(c64: DMFC64Params) -> None:
    """Validate every field of :class:`DMFC64Params`."""
    validate_bool(c64.tri_on, name="c64.tri_on")
    validate_bool(c64.saw_on, name="c64.saw_on")
    validate_bool(c64.pulse_on, name="c64.pulse_on")
    validate_bool(c64.noise_on, name="c64.noise_on")
    validate_int(c64.attack, min_value=0, max_value=15, name="c64.attack")
    validate_int(c64.decay, min_value=0, max_value=15, name="c64.decay")
    validate_int(c64.sustain, min_value=0, max_value=15, name="c64.sustain")
    validate_int(c64.release, min_value=0, max_value=15, name="c64.release")
    validate_int(c64.duty, min_value=0, max_value=100, name="c64.duty")
    validate_bool(c64.ring_mod, name="c64.ring_mod")
    validate_bool(c64.osc_sync, name="c64.osc_sync")
    validate_bool(c64.to_filter, name="c64.to_filter")
    validate_bool(c64.vol_is_cutoff, name="c64.vol_is_cutoff")
    validate_bool(c64.init_filter, name="c64.init_filter")
    validate_int(c64.resonance, min_value=0, max_value=15, name="c64.resonance")
    validate_int(c64.cutoff, min_value=0, max_value=100, name="c64.cutoff")
    validate_bool(c64.hp, name="c64.hp")
    validate_bool(c64.bp, name="c64.bp")
    validate_bool(c64.lp, name="c64.lp")
    validate_bool(c64.ch3_off, name="c64.ch3_off")
