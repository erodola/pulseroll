"""Format-native Furnace instruments (INS2 / legacy INST), wavetables (WAVE), and lazy samples (SMP2 / SMPL)."""

from __future__ import annotations

import array
import os
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, BinaryIO

from ... import _io
from ..._binary import BinaryReader, BinaryWriter, check_alloc_bound
from ..._validation import validate_format_int, validate_int
from ...errors import FormatError
from ...pcm import SampleBuffer, Wavetable, as_pcm, decode_dpcm_1bit, numpy_to_pcm
from ...types import RawBlock

__all__ = [
    "C64Feature",
    "FDSFeature",
    "FMFeature",
    "FMOperator",
    "FUR_INST_ADPCMA",
    "FUR_INST_ADPCMB",
    "FUR_INST_AMIGA",
    "FUR_INST_AY",
    "FUR_INST_AY8930",
    "FUR_INST_BEEPER",
    "FUR_INST_C64",
    "FUR_INST_ESFM",
    "FUR_INST_FDS",
    "FUR_INST_FM",
    "FUR_INST_GB",
    "FUR_INST_N163",
    "FUR_INST_NES",
    "FUR_INST_OPL",
    "FUR_INST_OPLL",
    "FUR_INST_OPL_DRUMS",
    "FUR_INST_OPM",
    "FUR_INST_OPZ",
    "FUR_INST_PCE",
    "FUR_INST_POKEY",
    "FUR_INST_SAA1099",
    "FUR_INST_SCC",
    "FUR_INST_SID2",
    "FUR_INST_SID3",
    "FUR_INST_SNES",
    "FUR_INST_STD",
    "FUR_INST_SWAN",
    "FUR_INST_T6W28",
    "FUR_INST_TIA",
    "FUR_INST_VRC6",
    "FUR_INST_VRC6_SAW",
    "FUR_MACRO_ALG",
    "FUR_MACRO_AMS",
    "FUR_MACRO_AMS2",
    "FUR_MACRO_ARP",
    "FUR_MACRO_DUTY",
    "FUR_MACRO_EX1",
    "FUR_MACRO_EX2",
    "FUR_MACRO_EX3",
    "FUR_MACRO_EX4",
    "FUR_MACRO_EX5",
    "FUR_MACRO_EX6",
    "FUR_MACRO_EX7",
    "FUR_MACRO_EX8",
    "FUR_MACRO_EX9",
    "FUR_MACRO_EX10",
    "FUR_MACRO_FB",
    "FUR_MACRO_FMS",
    "FUR_MACRO_FMS2",
    "FUR_MACRO_PAN_L",
    "FUR_MACRO_PAN_R",
    "FUR_MACRO_PHASE_RESET",
    "FUR_MACRO_PITCH",
    "FUR_MACRO_VOL",
    "FUR_MACRO_WAVE",
    "FUR_MACRO_WS_I8",
    "FUR_MACRO_WS_I16",
    "FUR_MACRO_WS_I32",
    "FUR_MACRO_WS_U8",
    "FurnaceInstrument",
    "FurnaceMacro",
    "FurnaceSample",
    "FurnaceWavetable",
    "GBFeature",
    "GBHwSeqEntry",
    "N163Feature",
    "NESFeature",
    "OPLDrumsFeature",
    "RawFeatureBlock",
    "SNESFeature",
    "SampleMapFeature",
    "WaveSynthFeature",
]

# Furnace instrument type codes (INS2 ``type`` field / DivInstrumentType)
FUR_INST_STD = 0
FUR_INST_FM = 1
FUR_INST_GB = 2
FUR_INST_C64 = 3
FUR_INST_AMIGA = 4
FUR_INST_PCE = 5
FUR_INST_AY = 6
FUR_INST_AY8930 = 7
FUR_INST_TIA = 8
FUR_INST_SAA1099 = 9
FUR_INST_VRC6 = 12
FUR_INST_OPLL = 13
FUR_INST_OPL = 14
FUR_INST_FDS = 15
FUR_INST_N163 = 17
FUR_INST_SCC = 18
FUR_INST_OPZ = 19
FUR_INST_POKEY = 20
FUR_INST_BEEPER = 21
FUR_INST_SWAN = 22
FUR_INST_VRC6_SAW = 26
FUR_INST_SNES = 29
FUR_INST_OPL_DRUMS = 32
FUR_INST_OPM = 33
FUR_INST_NES = 34
FUR_INST_ADPCMA = 37
FUR_INST_ADPCMB = 38
FUR_INST_T6W28 = 44
FUR_INST_ESFM = 55
FUR_INST_SID2 = 62
FUR_INST_SID3 = 65

# Furnace INS2 ``MA`` standard macro codes
FUR_MACRO_VOL = 0
FUR_MACRO_ARP = 1
FUR_MACRO_DUTY = 2
FUR_MACRO_WAVE = 3
FUR_MACRO_PITCH = 4
FUR_MACRO_EX1 = 5
FUR_MACRO_EX2 = 6
FUR_MACRO_EX3 = 7
FUR_MACRO_ALG = 8
FUR_MACRO_FB = 9
FUR_MACRO_FMS = 10
FUR_MACRO_AMS = 11
FUR_MACRO_PAN_L = 12
FUR_MACRO_PAN_R = 13
FUR_MACRO_PHASE_RESET = 14
FUR_MACRO_EX4 = 15
FUR_MACRO_EX5 = 16
FUR_MACRO_EX6 = 17
FUR_MACRO_EX7 = 18
FUR_MACRO_EX8 = 19
FUR_MACRO_EX9 = 20
FUR_MACRO_EX10 = 21
FUR_MACRO_FMS2 = 22
FUR_MACRO_AMS2 = 23

# Furnace INS2 ``MA`` macro word-size flags (bits 6..7 of ``FurnaceMacro.flags``)
FUR_MACRO_WS_U8 = 0 << 6   # 0x00: unsigned 8-bit (0..255)
FUR_MACRO_WS_I8 = 1 << 6   # 0x40: signed 8-bit (-128..127)
FUR_MACRO_WS_I16 = 2 << 6  # 0x80: signed 16-bit (-32768..32767)
FUR_MACRO_WS_I32 = 3 << 6  # 0xC0: signed 32-bit (-2147483648..2147483647)


@dataclass(slots=True)
class FMOperator:
    """Parameters for one FM operator inside a Furnace ``FM`` feature block."""

    enabled: bool = True
    dt: int = 0
    mult: int = 1
    ksr: int = 0
    tl: int = 0
    sus: int = 0
    rs: int = 0
    vib: int = 0
    ar: int = 31
    am: int = 0
    ksl: int = 0
    dr: int = 0
    egt: int = 0
    kvs: int = 0
    d2r: int = 0
    sl: int = 0
    rr: int = 15
    dvb: int = 0
    ssg: int = 0
    dam: int = 0
    dt2: int = 0
    ws: int = 0


@dataclass(slots=True)
class FMFeature:
    """Typed Furnace ``FM`` feature block (OPN2/YM2612, OPM, OPL, OPLL, OPZ)."""

    alg: int = 0
    fb: int = 0
    fms: int = 0
    ams: int = 0
    opz_t: int = 0
    fms_res: int = 0
    opz_sel: int = 0
    opll_preset: int = 0
    ops_4: bool = True
    block: int = 0
    has_block: bool = True
    operators: list[FMOperator] = field(default_factory=list)


@dataclass(slots=True)
class FurnaceMacro:
    """One macro sequence/ADSR/LFO inside ``MA`` or ``O1``..``O4``."""

    code: int
    loop: int = 255
    release: int = 255
    mode: int = 0
    flags: int = 0
    delay: int = 0
    speed: int = 1
    data: list[int] = field(default_factory=list)
    header_extra: bytes = b""

    def __post_init__(self) -> None:
        if (
            isinstance(self.flags, int)
            and not isinstance(self.flags, bool)
            and ((self.flags >> 6) & 0x03) == 0
            and isinstance(self.data, (list, tuple))
            and self.data
            and all(isinstance(v, int) and not isinstance(v, bool) for v in self.data)
        ):
            lo = min(self.data)
            hi = max(self.data)
            if (lo < 0 or hi > 255) and (-0x80000000 <= lo and hi <= 0x7FFFFFFF):
                if -128 <= lo and hi <= 127:
                    ws_flag = FUR_MACRO_WS_I8
                elif -32768 <= lo and hi <= 32767:
                    ws_flag = FUR_MACRO_WS_I16
                else:
                    ws_flag = FUR_MACRO_WS_I32
                self.flags = (self.flags & 0x3F) | ws_flag

    @property
    def word_size_code(self) -> int:
        return (self.flags >> 6) & 0x03


@dataclass(slots=True)
class C64Feature:
    """Typed Furnace ``64`` (C64 SID 6581/8580) feature block."""

    flags1: int = 0
    flags2: int = 0
    attack: int = 0
    decay: int = 0
    sustain: int = 15
    release: int = 0
    duty: int = 2048
    cutoff_res: int = 0
    extra_byte: int | None = None


@dataclass(slots=True)
class GBHwSeqEntry:
    """One 3-byte hardware sequence entry inside a Furnace ``GB`` feature block."""

    command: int
    param1: int
    param2: int


@dataclass(slots=True)
class GBFeature:
    """Typed Furnace ``GB`` (Game Boy) feature block."""

    env_vol: int = 15
    env_dir: int = 0
    env_len: int = 2
    sound_len: int = 64
    flags: int = 0
    hw_seq: list[GBHwSeqEntry] = field(default_factory=list)


@dataclass(slots=True)
class SampleMapFeature:
    """Typed Furnace ``SM`` (Amiga/sample map) feature block."""

    init_sample: int = 0xFFFF
    flags: int = 0
    wave_len: int = 32
    sample_map: list[tuple[int, int]] = field(default_factory=list)


@dataclass(slots=True)
class OPLDrumsFeature:
    """Typed Furnace ``LD`` (OPL fixed-frequency drums) feature block."""

    fixed_freq: int = 0
    kick_freq: int = 0
    snare_hat_freq: int = 0
    tom_top_freq: int = 0


@dataclass(slots=True)
class SNESFeature:
    """Typed Furnace ``SN`` (SNES DSP envelope/GAIN) feature block."""

    attack_decay: int = 0
    sustain_release: int = 0
    flags: int = 0
    gain: int = 0
    decay2_sustain_mode: int | None = None


@dataclass(slots=True)
class N163Feature:
    """Typed Furnace ``N1`` (Namco 163) feature block."""

    wave: int = 0
    wave_pos: int = 0
    wave_len: int = 32
    wave_mode: int = 0
    per_ch_pos_len: bool = False
    ch_wave_pos: tuple[int, ...] = ()
    ch_wave_len: tuple[int, ...] = ()
    has_extra: bool = False


@dataclass(slots=True)
class FDSFeature:
    """Typed Furnace ``FD`` (FDS / Virtual Boy) feature block."""

    mod_speed: int = 0
    mod_depth: int = 0
    init_mod_table: int = 0
    mod_table: list[int] = field(default_factory=lambda: [0] * 32)


@dataclass(slots=True)
class WaveSynthFeature:
    """Typed Furnace ``WS`` (wavetable synthesizer) feature block."""

    wave1: int = 0
    wave2: int = 0
    rate_divider: int = 1
    effect: int = 0
    enabled: int = 0
    is_global: int = 0
    speed: int = 0
    param1: int = 0
    param2: int = 0
    param3: int = 0
    param4: int = 0


@dataclass(slots=True)
class NESFeature:
    """Typed Furnace ``NE`` (NES DPCM sample map) feature block."""

    use_sample_map: int = 0
    dpcm_map: list[tuple[int, int]] = field(default_factory=list)


@dataclass(slots=True)
class RawFeatureBlock:
    """Lossless raw pass-through feature block for exotic/unknown Furnace chip features."""

    code: bytes
    raw: RawBlock

    @property
    def data(self) -> bytes:
        return b"" if self.raw.payload is None else self.raw.payload


@dataclass(slots=True)
class FurnaceInstrument:
    """Honest format-native Furnace instrument with typed chip feature blocks + raw preservation."""

    name: str = ""
    type: int = 0
    format_version: int = 232
    fm: FMFeature | None = None
    macros: list[FurnaceMacro] = field(default_factory=list)
    op_macros: dict[int, list[FurnaceMacro]] = field(default_factory=dict)
    c64: C64Feature | None = None
    gb: GBFeature | None = None
    sample_map: SampleMapFeature | None = None
    opl_drums: OPLDrumsFeature | None = None
    snes: SNESFeature | None = None
    n163: N163Feature | None = None
    fds: FDSFeature | None = None
    wave_synth: WaveSynthFeature | None = None
    nes_dpcm: NESFeature | None = None
    raw_features: list[RawFeatureBlock] = field(default_factory=list)
    legacy_raw: RawBlock | None = None
    _legacy_snapshot: tuple[str, int] | None = field(default=None, init=False, repr=False, compare=False)

    def to_bytes(self, *, legacy: bool = False) -> bytes:
        """Serialize this instrument to standalone Furnace ``.fui`` bytes."""
        from .patch import serialize_fui

        return serialize_fui(self, legacy=legacy)

    def save(
        self,
        target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        legacy: bool = False,
    ) -> None:
        """Write this instrument as a standalone ``.fui`` file to a path or writable stream."""
        _io.write(target, self.to_bytes(legacy=legacy))

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> FurnaceInstrument:
        """Parse a :class:`FurnaceInstrument` from in-memory ``.fui`` bytes (including compressed containers)."""
        from ...instruments import _unwrap_instrument_bytes
        from .patch import parse_fui

        return parse_fui(
            _unwrap_instrument_bytes(
                data,
                filename=filename,
                max_decompressed_bytes=max_decompressed_bytes,
                max_input_bytes=max_input_bytes,
            ),
            max_decompressed_bytes=max_decompressed_bytes,
        )

    @classmethod
    def from_file(
        cls,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> FurnaceInstrument:
        """Load a :class:`FurnaceInstrument` from a standalone ``.fui`` path or stream (including compressed containers)."""
        from ...instruments import _read_instrument_source_bytes
        from .patch import parse_fui

        raw, _, _ = _read_instrument_source_bytes(
            source,
            filename=filename,
            max_decompressed_bytes=max_decompressed_bytes,
            max_raw_bytes=max_input_bytes,
        )
        return parse_fui(raw, max_decompressed_bytes=max_decompressed_bytes)


def _decode_furnace_wave(raw: bytes) -> list[int]:
    count = len(raw) // 4
    if count == 0:
        return []
    return list(struct.unpack(f"<{count}i", raw[: count * 4]))


class FurnaceWavetable(Wavetable):
    """Furnace ``WAVE`` wavetable with lazy ``_pending`` 32-bit sample decoding."""

    __slots__ = ("name", "reserved")

    def __init__(
        self,
        *,
        name: str = "",
        width: int | None = None,
        max_val: int = 31,
        reserved: int = 0,
        data: list[int] | None = None,
        pending_raw: bytes | None = None,
    ) -> None:
        self.name: str = name
        self.reserved: int = reserved
        if pending_raw is not None:
            super().__init__(width=width, max_val=max_val, pending=(pending_raw, _decode_furnace_wave))
        else:
            super().__init__(width=width, max_val=max_val, data=data)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, FurnaceWavetable):
            return NotImplemented
        if self.name != other.name or self.reserved != other.reserved:
            return False
        return super().__eq__(other)


def _decode_fur_pcm16(raw: bytes) -> array.array[int]:
    usable = raw[:-1] if (len(raw) & 1) else raw
    return as_pcm(usable, sample_width=2)


def _decode_fur_pcm8(raw: bytes) -> array.array[int]:
    return as_pcm(raw, sample_width=1)


def _decode_fur_dpcm1(raw: bytes) -> array.array[int]:
    return decode_dpcm_1bit(raw)


def _decode_fur_raw_i8(raw: bytes) -> array.array[int]:
    return array.array("b", ((b - 256 if b >= 128 else b) for b in raw))


def _decode_fur_sample(depth: int) -> Callable[[bytes], array.array[int]]:
    if depth == 16:
        return _decode_fur_pcm16
    if depth == 8:
        return _decode_fur_pcm8
    if depth == 1:
        return _decode_fur_dpcm1
    return _decode_fur_raw_i8


class FurnaceSample(SampleBuffer):
    """Furnace ``SMP2`` / legacy ``SMPL`` sample with lazy ``_pending`` decoding."""

    __slots__ = ("compat_rate", "_c4_rate", "flags", "flags2", "presence", "_declared_length", "_raw_payload")

    def __init__(
        self,
        *,
        name: str = "",
        declared_length: int = 0,
        compat_rate: int = 8363,
        c4_rate: int = 8363,
        depth: int = 16,
        loop_mode: int = 0,
        flags: int = 0,
        flags2: int = 0,
        loop_start: int | None = None,
        loop_end: int | None = None,
        presence: tuple[int, int, int, int] = (0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF),
        raw_payload: bytes | None = None,
        data: array.array[int] | None = None,
    ) -> None:
        self.compat_rate: int = compat_rate
        self._c4_rate: int = c4_rate
        self.flags: int = flags
        self.flags2: int = flags2
        self.presence: tuple[int, int, int, int] = presence
        self._declared_length: int = len(data) if (data is not None and declared_length == 0) else declared_length
        self._raw_payload: bytes | None = raw_payload
        if raw_payload is not None:
            decoder = _decode_fur_sample(depth)
            super().__init__(
                name=name,
                sample_rate=c4_rate,
                depth=depth,
                loop_start=loop_start,
                loop_end=loop_end,
                loop_mode=loop_mode,
                pending=(raw_payload, decoder),
            )
        else:
            super().__init__(
                name=name,
                sample_rate=c4_rate,
                depth=depth,
                loop_start=loop_start,
                loop_end=loop_end,
                loop_mode=loop_mode,
                data=data,
            )

    @classmethod
    def from_numpy(
        cls,
        arr: Any,
        *,
        name: str = "",
        sample_rate: int = 8363,
        sample_width: int | None = None,
        loop_start: int | None = None,
        loop_end: int | None = None,
        loop_mode: int = 0,
    ) -> FurnaceSample:
        """Construct a :class:`FurnaceSample` from a 1D NumPy array (requires optional NumPy)."""
        pcm = numpy_to_pcm(arr, sample_width=sample_width)
        depth = 16 if pcm.typecode == "h" else 8
        rate = validate_int(sample_rate, min_value=0, name="sample_rate")
        return cls(
            name=name,
            compat_rate=rate,
            c4_rate=rate,
            depth=depth,
            loop_start=loop_start,
            loop_end=loop_end,
            loop_mode=loop_mode,
            data=pcm,
        )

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

    @property
    def c4_rate(self) -> int:
        return self.sample_rate

    @c4_rate.setter
    def c4_rate(self, value: int) -> None:
        self._c4_rate = value
        self.sample_rate = value

    def raw_pending_bytes(self) -> bytes | None:
        if self._pending is not None:
            return self._pending[0]
        if self._raw_payload is not None and not self._data_was_mutated():
            return self._raw_payload
        return None

    def _on_data_mutated(self, value: array.array[int]) -> None:
        self._raw_payload = None
        self._declared_length = len(value)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, FurnaceSample):
            return NotImplemented
        if (
            self.compat_rate != other.compat_rate
            or self.c4_rate != other.c4_rate
            or self.flags != other.flags
            or self.flags2 != other.flags2
            or self.presence != other.presence
            or self.declared_length != other.declared_length
        ):
            return False
        return super().__eq__(other)


# ------------------------------------------------------------------
# Feature block parsers & serializers
# ------------------------------------------------------------------


def _parse_fm_feature(r: BinaryReader) -> FMFeature:
    flags = r.read_u8()
    op_count = flags & 0x0F
    if op_count > 4:
        raise FormatError(f"Invalid FM operator count {op_count} (expected 0..4).")
    op_enabled_bits = (flags >> 4) & 0x0F
    b1 = r.read_u8()
    b2 = r.read_u8()
    b3 = r.read_u8()
    has_block = r.remaining >= 1 + op_count * 8
    block = r.read_u8() if has_block else 0

    ops: list[FMOperator] = []
    for i in range(op_count):
        o0 = r.read_u8()
        o1 = r.read_u8()
        o2 = r.read_u8()
        o3 = r.read_u8()
        o4 = r.read_u8()
        o5 = r.read_u8()
        o6 = r.read_u8()
        o7 = r.read_u8()
        ops.append(
            FMOperator(
                enabled=bool((op_enabled_bits >> i) & 1),
                ksr=(o0 >> 7) & 1,
                dt=(o0 >> 4) & 0x07,
                mult=o0 & 0x0F,
                sus=(o1 >> 7) & 1,
                tl=o1 & 0x7F,
                rs=(o2 >> 6) & 0x03,
                vib=(o2 >> 5) & 1,
                ar=o2 & 0x1F,
                am=(o3 >> 7) & 1,
                ksl=(o3 >> 5) & 0x03,
                dr=o3 & 0x1F,
                egt=(o4 >> 7) & 1,
                kvs=(o4 >> 5) & 0x03,
                d2r=o4 & 0x1F,
                sl=(o5 >> 4) & 0x0F,
                rr=o5 & 0x0F,
                dvb=(o6 >> 4) & 0x0F,
                ssg=o6 & 0x0F,
                dam=(o7 >> 5) & 0x07,
                dt2=(o7 >> 3) & 0x03,
                ws=o7 & 0x07,
            )
        )
    return FMFeature(
        alg=(b1 >> 4) & 0x07,
        fb=b1 & 0x07,
        fms_res=(b2 >> 6) & 0x03,
        opz_t=(b2 >> 5) & 1,
        ams=(b2 >> 3) & 0x03,
        fms=b2 & 0x07,
        opz_sel=(b3 >> 6) & 0x03,
        ops_4=bool((b3 >> 5) & 1),
        opll_preset=b3 & 0x1F,
        block=block,
        has_block=has_block,
        operators=ops,
    )


def _req_int(val: object, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise FormatError(f"Expected int for {name}, got {type(val).__name__}.")
    return val


def _write_fm_feature(fm: FMFeature) -> bytes:
    if not isinstance(fm, FMFeature):
        raise FormatError(f"Expected FMFeature, got {type(fm).__name__}.")
    if not isinstance(fm.operators, (list, tuple)):
        raise FormatError(f"Expected list of FMOperator for FMFeature.operators, got {type(fm.operators).__name__}.")
    if len(fm.operators) > 4:
        raise FormatError(f"FMFeature supports at most 4 operators, got {len(fm.operators)}.")
    w = BinaryWriter()
    op_count = len(fm.operators)
    en_bits = 0
    for i, op in enumerate(fm.operators):
        if not isinstance(op, FMOperator):
            raise FormatError(f"Expected FMOperator at FMFeature.operators[{i}], got {type(op).__name__}.")
        if op.enabled:
            en_bits |= 1 << i
    w.write_u8(((en_bits & 0x0F) << 4) | (op_count & 0x0F))
    w.write_u8(((_req_int(fm.alg, "FMFeature.alg") & 0x07) << 4) | (_req_int(fm.fb, "FMFeature.fb") & 0x07))
    w.write_u8(
        ((_req_int(fm.fms_res, "FMFeature.fms_res") & 0x03) << 6)
        | ((_req_int(fm.opz_t, "FMFeature.opz_t") & 1) << 5)
        | ((_req_int(fm.ams, "FMFeature.ams") & 0x03) << 3)
        | (_req_int(fm.fms, "FMFeature.fms") & 0x07)
    )
    w.write_u8(
        ((_req_int(fm.opz_sel, "FMFeature.opz_sel") & 0x03) << 6)
        | ((1 if fm.ops_4 else 0) << 5)
        | (_req_int(fm.opll_preset, "FMFeature.opll_preset") & 0x1F)
    )
    block = _req_int(fm.block, "FMFeature.block")
    if fm.has_block or block != 0:
        w.write_u8(block & 0xFF)
    for op in fm.operators:
        w.write_u8(
            ((_req_int(op.ksr, "FMOperator.ksr") & 1) << 7)
            | ((_req_int(op.dt, "FMOperator.dt") & 0x07) << 4)
            | (_req_int(op.mult, "FMOperator.mult") & 0x0F)
        )
        w.write_u8(((_req_int(op.sus, "FMOperator.sus") & 1) << 7) | (_req_int(op.tl, "FMOperator.tl") & 0x7F))
        w.write_u8(
            ((_req_int(op.rs, "FMOperator.rs") & 0x03) << 6)
            | ((_req_int(op.vib, "FMOperator.vib") & 1) << 5)
            | (_req_int(op.ar, "FMOperator.ar") & 0x1F)
        )
        w.write_u8(
            ((_req_int(op.am, "FMOperator.am") & 1) << 7)
            | ((_req_int(op.ksl, "FMOperator.ksl") & 0x03) << 5)
            | (_req_int(op.dr, "FMOperator.dr") & 0x1F)
        )
        w.write_u8(
            ((_req_int(op.egt, "FMOperator.egt") & 1) << 7)
            | ((_req_int(op.kvs, "FMOperator.kvs") & 0x03) << 5)
            | (_req_int(op.d2r, "FMOperator.d2r") & 0x1F)
        )
        w.write_u8(((_req_int(op.sl, "FMOperator.sl") & 0x0F) << 4) | (_req_int(op.rr, "FMOperator.rr") & 0x0F))
        w.write_u8(((_req_int(op.dvb, "FMOperator.dvb") & 0x0F) << 4) | (_req_int(op.ssg, "FMOperator.ssg") & 0x0F))
        w.write_u8(
            ((_req_int(op.dam, "FMOperator.dam") & 0x07) << 5)
            | ((_req_int(op.dt2, "FMOperator.dt2") & 0x03) << 3)
            | (_req_int(op.ws, "FMOperator.ws") & 0x07)
        )
    return w.to_bytes()


_MAX_INS2_MACROS_PER_FEATURE = 64


def _parse_macro_feature(r: BinaryReader, *, budget: list[int] | None = None) -> list[FurnaceMacro]:
    hdr_len = r.read_u16le()
    if hdr_len < 8:
        raise FormatError(f"Invalid macro header length {hdr_len} (expected >= 8).")
    macros: list[FurnaceMacro] = []
    while not r.eof:
        code = r.read_u8()
        if code == 0xFF:
            break
        if len(macros) >= _MAX_INS2_MACROS_PER_FEATURE:
            raise FormatError(
                f"Furnace INS2 macro count exceeds maximum ({_MAX_INS2_MACROS_PER_FEATURE})."
            )
        length = r.read_u8()
        if budget is not None:
            mcost = 256 + length * 32
            if mcost > budget[0]:
                raise FormatError("Cumulative Furnace decoded payload for INS2 macros exceeds memory budget.")
            budget[0] -= mcost
        loop = r.read_u8()
        release = r.read_u8()
        mode = r.read_u8()
        flags = r.read_u8()
        delay = r.read_u8()
        speed = r.read_u8()
        header_extra = r.read_bytes(hdr_len - 8) if hdr_len > 8 else b""
        ws_code = (flags >> 6) & 0x03
        vals: list[int] = []
        if ws_code == 0:
            for _ in range(length):
                vals.append(r.read_u8())
        elif ws_code == 1:
            for _ in range(length):
                vals.append(r.read_i8())
        elif ws_code == 2:
            for _ in range(length):
                vals.append(r.read_i16le())
        else:
            for _ in range(length):
                vals.append(r.read_i32le())
        macros.append(
            FurnaceMacro(
                code=code,
                loop=loop,
                release=release,
                mode=mode,
                flags=flags,
                delay=delay,
                speed=speed,
                data=vals,
                header_extra=header_extra,
            )
        )
    return macros


def _write_macro_feature(macros: list[FurnaceMacro]) -> bytes:
    if not isinstance(macros, (list, tuple)):
        raise FormatError(f"Expected list of FurnaceMacro, got {type(macros).__name__}.")
    for i, m in enumerate(macros):
        if not isinstance(m, FurnaceMacro):
            raise FormatError(f"Expected FurnaceMacro at macros[{i}], got {type(m).__name__}.")
        if not isinstance(m.header_extra, (bytes, bytearray)):
            raise FormatError(f"Expected bytes for FurnaceMacro.header_extra, got {type(m.header_extra).__name__}.")
        if not isinstance(m.data, (list, tuple)):
            raise FormatError(f"Expected list of int for FurnaceMacro.data, got {type(m.data).__name__}.")
    extra_len = max((len(m.header_extra) for m in macros), default=0)
    hdr_len = 8 + extra_len
    if hdr_len > 0xFFFF:
        raise FormatError(f"Furnace macro header length {hdr_len} exceeds maximum (65535).")
    w = BinaryWriter()
    w.write_u16le(hdr_len)
    for m in macros:
        if not isinstance(m.code, int) or isinstance(m.code, bool) or not (0 <= m.code <= 254):
            raise FormatError(
                f"Furnace macro code must be 0..254 (0xFF is the list terminator), got {m.code!r}."
            )
        if len(m.data) > 255:
            raise FormatError(f"Furnace macro length {len(m.data)} exceeds maximum (255).")
        vals = [_req_int(v, "FurnaceMacro.data[]") for v in m.data]
        flags = _req_int(m.flags, "FurnaceMacro.flags")
        ws_code = (flags >> 6) & 0x03
        if vals:
            lo = min(vals)
            hi = max(vals)
            if lo < -0x80000000 or hi > 0x7FFFFFFF:
                raise FormatError(
                    f"FurnaceMacro.data values ({lo}..{hi}) exceed signed 32-bit range."
                )
            if ws_code == 0 and (lo < 0 or hi > 255):
                if -128 <= lo and hi <= 127:
                    ws_code = 1
                elif -32768 <= lo and hi <= 32767:
                    ws_code = 2
                else:
                    ws_code = 3
                flags = (flags & 0x3F) | (ws_code << 6)
            elif ws_code == 1 and (lo < -128 or hi > 127):
                raise FormatError(
                    f"FurnaceMacro.data values ({lo}..{hi}) do not fit FUR_MACRO_WS_I8 (-128..127); "
                    f"use FUR_MACRO_WS_I16 or FUR_MACRO_WS_I32."
                )
            elif ws_code == 2 and (lo < -32768 or hi > 32767):
                raise FormatError(
                    f"FurnaceMacro.data values ({lo}..{hi}) do not fit FUR_MACRO_WS_I16 (-32768..32767); "
                    f"use FUR_MACRO_WS_I32."
                )
        w.write_u8(m.code)
        w.write_u8(len(vals))
        w.write_u8(_req_int(m.loop, "FurnaceMacro.loop") & 0xFF)
        w.write_u8(_req_int(m.release, "FurnaceMacro.release") & 0xFF)
        w.write_u8(_req_int(m.mode, "FurnaceMacro.mode") & 0xFF)
        w.write_u8(flags & 0xFF)
        w.write_u8(_req_int(m.delay, "FurnaceMacro.delay") & 0xFF)
        w.write_u8(_req_int(m.speed, "FurnaceMacro.speed") & 0xFF)
        if extra_len > 0:
            w.write_bytes(bytes(m.header_extra))
            if len(m.header_extra) < extra_len:
                w.write_zeros(extra_len - len(m.header_extra))
        if ws_code == 0:
            for iv in vals:
                w.write_u8(iv)
        elif ws_code == 1:
            for iv in vals:
                w.write_i8(iv)
        elif ws_code == 2:
            for iv in vals:
                w.write_i16le(iv)
        else:
            for iv in vals:
                w.write_i32le(iv)
    w.write_u8(0xFF)
    return w.to_bytes()


def _parse_c64_feature(r: BinaryReader) -> C64Feature:
    f1 = r.read_u8()
    f2 = r.read_u8()
    ad = r.read_u8()
    sr = r.read_u8()
    duty = r.read_u16le()
    cut_res = r.read_u16le()
    extra = r.read_u8() if r.remaining >= 1 else None
    return C64Feature(
        flags1=f1,
        flags2=f2,
        attack=(ad >> 4) & 0x0F,
        decay=ad & 0x0F,
        sustain=(sr >> 4) & 0x0F,
        release=sr & 0x0F,
        duty=duty,
        cutoff_res=cut_res,
        extra_byte=extra,
    )


def _write_c64_feature(c: C64Feature) -> bytes:
    if not isinstance(c, C64Feature):
        raise FormatError(f"Expected C64Feature, got {type(c).__name__}.")
    w = BinaryWriter()
    w.write_u8(_req_int(c.flags1, "C64Feature.flags1") & 0xFF)
    w.write_u8(_req_int(c.flags2, "C64Feature.flags2") & 0xFF)
    w.write_u8(((_req_int(c.attack, "C64Feature.attack") & 0x0F) << 4) | (_req_int(c.decay, "C64Feature.decay") & 0x0F))
    w.write_u8(((_req_int(c.sustain, "C64Feature.sustain") & 0x0F) << 4) | (_req_int(c.release, "C64Feature.release") & 0x0F))
    w.write_u16le(_req_int(c.duty, "C64Feature.duty") & 0xFFFF)
    w.write_u16le(_req_int(c.cutoff_res, "C64Feature.cutoff_res") & 0xFFFF)
    if c.extra_byte is not None:
        w.write_u8(_req_int(c.extra_byte, "C64Feature.extra_byte") & 0xFF)
    return w.to_bytes()


def _parse_gb_feature(r: BinaryReader, *, budget: list[int] | None = None) -> GBFeature:
    env = r.read_u8()
    snd_len = r.read_u8()
    flags = r.read_u8()
    hw_len = r.read_u8()
    if budget is not None:
        gcost = hw_len * 128
        if gcost > budget[0]:
            raise FormatError("Cumulative Furnace decoded payload for INS2 GB feature exceeds memory budget.")
        budget[0] -= gcost
    hw_seq: list[GBHwSeqEntry] = []
    for _ in range(hw_len):
        hw_seq.append(GBHwSeqEntry(r.read_u8(), r.read_u8(), r.read_u8()))
    return GBFeature(
        env_len=(env >> 5) & 0x07,
        env_dir=(env >> 4) & 1,
        env_vol=env & 0x0F,
        sound_len=snd_len,
        flags=flags,
        hw_seq=hw_seq,
    )


def _write_gb_feature(g: GBFeature) -> bytes:
    if not isinstance(g, GBFeature):
        raise FormatError(f"Expected GBFeature, got {type(g).__name__}.")
    if not isinstance(g.hw_seq, (list, tuple)):
        raise FormatError(f"Expected list of GBHwSeqEntry for GBFeature.hw_seq, got {type(g.hw_seq).__name__}.")
    if len(g.hw_seq) > 255:
        raise FormatError(f"Game Boy hardware sequence length {len(g.hw_seq)} exceeds maximum (255).")
    w = BinaryWriter()
    w.write_u8(
        ((_req_int(g.env_len, "GBFeature.env_len") & 0x07) << 5)
        | ((_req_int(g.env_dir, "GBFeature.env_dir") & 1) << 4)
        | (_req_int(g.env_vol, "GBFeature.env_vol") & 0x0F)
    )
    w.write_u8(_req_int(g.sound_len, "GBFeature.sound_len") & 0xFF)
    w.write_u8(_req_int(g.flags, "GBFeature.flags") & 0xFF)
    w.write_u8(len(g.hw_seq))
    for i, entry in enumerate(g.hw_seq):
        if not isinstance(entry, GBHwSeqEntry):
            raise FormatError(f"Expected GBHwSeqEntry at GBFeature.hw_seq[{i}], got {type(entry).__name__}.")
        w.write_u8(_req_int(entry.command, "GBHwSeqEntry.command") & 0xFF)
        w.write_u8(_req_int(entry.param1, "GBHwSeqEntry.param1") & 0xFF)
        w.write_u8(_req_int(entry.param2, "GBHwSeqEntry.param2") & 0xFF)
    return w.to_bytes()


def _parse_sm_feature(r: BinaryReader, *, budget: list[int] | None = None) -> SampleMapFeature:
    init_smp = r.read_u16le()
    flags = r.read_u8()
    wave_len = r.read_u8()
    smap: list[tuple[int, int]] = []
    if flags & 1:
        count = r.remaining // 4
        check_alloc_bound(count, 4, max_bytes=4096, what="SM sample map")
        if budget is not None:
            scost = count * 128
            if scost > budget[0]:
                raise FormatError("Cumulative Furnace decoded payload for INS2 SM feature exceeds memory budget.")
            budget[0] -= scost
        for _ in range(count):
            smap.append((r.read_u16le(), r.read_u16le()))
    return SampleMapFeature(init_sample=init_smp, flags=flags, wave_len=wave_len, sample_map=smap)


def _write_sm_feature(s: SampleMapFeature, *, format_version: int = 245) -> bytes:
    if not isinstance(s, SampleMapFeature):
        raise FormatError(f"Expected SampleMapFeature, got {type(s).__name__}.")
    flags = _req_int(s.flags, "SampleMapFeature.flags")
    w = BinaryWriter()
    w.write_u16le(_req_int(s.init_sample, "SampleMapFeature.init_sample") & 0xFFFF)
    w.write_u8(flags & 0xFF)
    w.write_u8(_req_int(s.wave_len, "SampleMapFeature.wave_len") & 0xFF)
    if flags & 1:
        if not isinstance(s.sample_map, (list, tuple)):
            raise FormatError(f"Expected list for SampleMapFeature.sample_map, got {type(s.sample_map).__name__}.")
        expected = 180 if format_version >= 246 else 120
        if len(s.sample_map) > expected:
            raise FormatError(
                f"Furnace SM sample_map length {len(s.sample_map)} exceeds {expected} entries for version {format_version}."
            )
        for idx in range(expected):
            if idx < len(s.sample_map):
                pair = s.sample_map[idx]
                if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                    raise FormatError(f"Expected (note, sample) 2-tuple at sample_map[{idx}].")
                note, smp = _req_int(pair[0], "sample_map.note"), _req_int(pair[1], "sample_map.sample")
            else:
                note, smp = 0, 0xFFFF
            w.write_u16le(note & 0xFFFF)
            w.write_u16le(smp & 0xFFFF)
    return w.to_bytes()


def _parse_ld_feature(r: BinaryReader) -> OPLDrumsFeature:
    return OPLDrumsFeature(
        fixed_freq=r.read_u8(),
        kick_freq=r.read_u16le(),
        snare_hat_freq=r.read_u16le(),
        tom_top_freq=r.read_u16le(),
    )


def _write_ld_feature(ld: OPLDrumsFeature) -> bytes:
    if not isinstance(ld, OPLDrumsFeature):
        raise FormatError(f"Expected OPLDrumsFeature, got {type(ld).__name__}.")
    w = BinaryWriter()
    w.write_u8(_req_int(ld.fixed_freq, "OPLDrumsFeature.fixed_freq") & 0xFF)
    w.write_u16le(_req_int(ld.kick_freq, "OPLDrumsFeature.kick_freq") & 0xFFFF)
    w.write_u16le(_req_int(ld.snare_hat_freq, "OPLDrumsFeature.snare_hat_freq") & 0xFFFF)
    w.write_u16le(_req_int(ld.tom_top_freq, "OPLDrumsFeature.tom_top_freq") & 0xFFFF)
    return w.to_bytes()


def _parse_sn_feature(r: BinaryReader) -> SNESFeature:
    ad = r.read_u8()
    sr = r.read_u8()
    fl = r.read_u8()
    gain = r.read_u8()
    d2 = r.read_u8() if r.remaining >= 1 else None
    return SNESFeature(attack_decay=ad, sustain_release=sr, flags=fl, gain=gain, decay2_sustain_mode=d2)


def _write_sn_feature(sn: SNESFeature) -> bytes:
    if not isinstance(sn, SNESFeature):
        raise FormatError(f"Expected SNESFeature, got {type(sn).__name__}.")
    w = BinaryWriter()
    w.write_u8(_req_int(sn.attack_decay, "SNESFeature.attack_decay") & 0xFF)
    w.write_u8(_req_int(sn.sustain_release, "SNESFeature.sustain_release") & 0xFF)
    w.write_u8(_req_int(sn.flags, "SNESFeature.flags") & 0xFF)
    w.write_u8(_req_int(sn.gain, "SNESFeature.gain") & 0xFF)
    if sn.decay2_sustain_mode is not None:
        w.write_u8(_req_int(sn.decay2_sustain_mode, "SNESFeature.decay2_sustain_mode") & 0xFF)
    return w.to_bytes()


def _parse_n1_feature(r: BinaryReader) -> N163Feature:
    wave = r.read_i32le()
    wpos = r.read_u8()
    wlen = r.read_u8()
    wmode = r.read_u8()
    has_extra = r.remaining >= 1
    per_ch = False
    ch_pos: tuple[int, ...] = ()
    ch_len: tuple[int, ...] = ()
    if has_extra:
        per_ch = bool(r.read_u8())
        if per_ch:
            ch_pos = tuple(r.read_u8() for _ in range(8))
            ch_len = tuple(r.read_u8() for _ in range(8))
    return N163Feature(
        wave=wave,
        wave_pos=wpos,
        wave_len=wlen,
        wave_mode=wmode,
        per_ch_pos_len=per_ch,
        ch_wave_pos=ch_pos,
        ch_wave_len=ch_len,
        has_extra=has_extra,
    )


def _write_n1_feature(n1: N163Feature) -> bytes:
    if not isinstance(n1, N163Feature):
        raise FormatError(f"Expected N163Feature, got {type(n1).__name__}.")
    w = BinaryWriter()
    w.write_i32le(validate_format_int(n1.wave, min_value=-0x80000000, max_value=0x7FFFFFFF, name="N163Feature.wave"))
    w.write_u8(_req_int(n1.wave_pos, "N163Feature.wave_pos") & 0xFF)
    w.write_u8(_req_int(n1.wave_len, "N163Feature.wave_len") & 0xFF)
    w.write_u8(_req_int(n1.wave_mode, "N163Feature.wave_mode") & 0xFF)
    if n1.has_extra or n1.per_ch_pos_len or n1.ch_wave_pos or n1.ch_wave_len:
        if not isinstance(n1.ch_wave_pos, (tuple, list)) or not isinstance(n1.ch_wave_len, (tuple, list)):
            raise FormatError("N163Feature.ch_wave_pos and ch_wave_len must be sequences of int.")
        per_ch = bool(n1.per_ch_pos_len or n1.ch_wave_pos or n1.ch_wave_len)
        w.write_u8(1 if per_ch else 0)
        if per_ch:
            for v in (list(n1.ch_wave_pos) + [0] * 8)[:8]:
                w.write_u8(_req_int(v, "N163Feature.ch_wave_pos[]") & 0xFF)
            for v in (list(n1.ch_wave_len) + [0] * 8)[:8]:
                w.write_u8(_req_int(v, "N163Feature.ch_wave_len[]") & 0xFF)
    return w.to_bytes()


def _parse_fd_feature(r: BinaryReader) -> FDSFeature:
    mod_speed = r.read_i32le()
    mod_depth = r.read_i32le()
    init_mod = r.read_u8()
    mod_table = [r.read_i8() for _ in range(32)]
    return FDSFeature(mod_speed=mod_speed, mod_depth=mod_depth, init_mod_table=init_mod, mod_table=mod_table)


def _write_fd_feature(fd: FDSFeature) -> bytes:
    if not isinstance(fd, FDSFeature):
        raise FormatError(f"Expected FDSFeature, got {type(fd).__name__}.")
    if not isinstance(fd.mod_table, (list, tuple)):
        raise FormatError(f"Expected list of int for FDSFeature.mod_table, got {type(fd.mod_table).__name__}.")
    w = BinaryWriter()
    w.write_i32le(validate_format_int(fd.mod_speed, min_value=-0x80000000, max_value=0x7FFFFFFF, name="FDSFeature.mod_speed"))
    w.write_i32le(validate_format_int(fd.mod_depth, min_value=-0x80000000, max_value=0x7FFFFFFF, name="FDSFeature.mod_depth"))
    w.write_u8(_req_int(fd.init_mod_table, "FDSFeature.init_mod_table") & 0xFF)
    for v in (list(fd.mod_table) + [0] * 32)[:32]:
        iv = _req_int(v, "FDSFeature.mod_table[]")
        w.write_i8(max(-128, min(127, iv)))
    return w.to_bytes()


def _parse_ws_feature(r: BinaryReader) -> WaveSynthFeature:
    return WaveSynthFeature(
        wave1=r.read_i32le(),
        wave2=r.read_i32le(),
        rate_divider=r.read_u8(),
        effect=r.read_u8(),
        enabled=r.read_u8(),
        is_global=r.read_u8(),
        speed=r.read_u8(),
        param1=r.read_u8(),
        param2=r.read_u8(),
        param3=r.read_u8(),
        param4=r.read_u8(),
    )


def _write_ws_feature(ws: WaveSynthFeature) -> bytes:
    if not isinstance(ws, WaveSynthFeature):
        raise FormatError(f"Expected WaveSynthFeature, got {type(ws).__name__}.")
    w = BinaryWriter()
    w.write_i32le(validate_format_int(ws.wave1, min_value=-0x80000000, max_value=0x7FFFFFFF, name="WaveSynthFeature.wave1"))
    w.write_i32le(validate_format_int(ws.wave2, min_value=-0x80000000, max_value=0x7FFFFFFF, name="WaveSynthFeature.wave2"))
    w.write_u8(_req_int(ws.rate_divider, "WaveSynthFeature.rate_divider") & 0xFF)
    w.write_u8(_req_int(ws.effect, "WaveSynthFeature.effect") & 0xFF)
    w.write_u8(_req_int(ws.enabled, "WaveSynthFeature.enabled") & 0xFF)
    w.write_u8(_req_int(ws.is_global, "WaveSynthFeature.is_global") & 0xFF)
    w.write_u8(_req_int(ws.speed, "WaveSynthFeature.speed") & 0xFF)
    w.write_u8(_req_int(ws.param1, "WaveSynthFeature.param1") & 0xFF)
    w.write_u8(_req_int(ws.param2, "WaveSynthFeature.param2") & 0xFF)
    w.write_u8(_req_int(ws.param3, "WaveSynthFeature.param3") & 0xFF)
    w.write_u8(_req_int(ws.param4, "WaveSynthFeature.param4") & 0xFF)
    return w.to_bytes()


def _parse_ne_feature(r: BinaryReader, *, budget: list[int] | None = None) -> NESFeature:
    use_map = r.read_u8()
    dmap: list[tuple[int, int]] = []
    if use_map:
        count = r.remaining // 2
        check_alloc_bound(count, 2, max_bytes=4096, what="NE DPCM map")
        if budget is not None:
            ncost = count * 128
            if ncost > budget[0]:
                raise FormatError("Cumulative Furnace decoded payload for INS2 NE feature exceeds memory budget.")
            budget[0] -= ncost
        for _ in range(count):
            dmap.append((r.read_u8(), r.read_u8()))
    return NESFeature(use_sample_map=use_map, dpcm_map=dmap)


def _write_ne_feature(ne: NESFeature, *, format_version: int = 245) -> bytes:
    if not isinstance(ne, NESFeature):
        raise FormatError(f"Expected NESFeature, got {type(ne).__name__}.")
    use_map = _req_int(ne.use_sample_map, "NESFeature.use_sample_map")
    w = BinaryWriter()
    w.write_u8(use_map & 0xFF)
    if use_map:
        if not isinstance(ne.dpcm_map, (list, tuple)):
            raise FormatError(f"Expected list for NESFeature.dpcm_map, got {type(ne.dpcm_map).__name__}.")
        expected = 180 if format_version >= 246 else 120
        if len(ne.dpcm_map) > expected:
            raise FormatError(
                f"Furnace NE dpcm_map length {len(ne.dpcm_map)} exceeds {expected} entries for version {format_version}."
            )
        for idx in range(expected):
            if idx < len(ne.dpcm_map):
                pair = ne.dpcm_map[idx]
                if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                    raise FormatError(f"Expected (pitch, delta) 2-tuple at dpcm_map[{idx}].")
                pitch, delta = _req_int(pair[0], "dpcm_map.pitch"), _req_int(pair[1], "dpcm_map.delta")
            else:
                pitch, delta = 0, 0
            w.write_u8(pitch & 0xFF)
            w.write_u8(delta & 0xFF)
    return w.to_bytes()


_MAX_INS2_FEATURES = 256


def parse_ins2_block(r: BinaryReader, *, budget: list[int] | None = None) -> FurnaceInstrument:
    """Parse a Furnace ``INS2`` block payload (after the 8-byte tag+size header)."""
    fmt_ver = r.read_u16le()
    ins_type = r.read_u16le()
    inst = FurnaceInstrument(type=ins_type, format_version=fmt_ver)

    feature_count = 0
    while r.remaining >= 2:
        code = r.read_bytes(2)
        if code == b"EN":
            break
        feature_count += 1
        if feature_count > _MAX_INS2_FEATURES:
            raise FormatError(f"Furnace INS2 feature count exceeds maximum ({_MAX_INS2_FEATURES}).")
        feat_len = r.read_u16le()
        if budget is not None:
            cost = feat_len + 256
            if cost > budget[0]:
                raise FormatError("Cumulative Furnace decoded payload for INS2 features exceeds memory budget.")
            budget[0] -= cost
        fr = r.subreader(feat_len)
        if code == b"NA":
            inst.name = fr.read_cstr()
        elif code == b"FM":
            inst.fm = _parse_fm_feature(fr)
        elif code == b"MA":
            inst.macros = _parse_macro_feature(fr, budget=budget)
        elif code in (b"O1", b"O2", b"O3", b"O4"):
            inst.op_macros[code[1] - ord("1")] = _parse_macro_feature(fr, budget=budget)
        elif code == b"64":
            inst.c64 = _parse_c64_feature(fr)
        elif code == b"GB":
            inst.gb = _parse_gb_feature(fr, budget=budget)
        elif code == b"SM":
            inst.sample_map = _parse_sm_feature(fr, budget=budget)
        elif code == b"LD":
            inst.opl_drums = _parse_ld_feature(fr)
        elif code == b"SN":
            inst.snes = _parse_sn_feature(fr)
        elif code == b"N1":
            inst.n163 = _parse_n1_feature(fr)
        elif code == b"FD":
            inst.fds = _parse_fd_feature(fr)
        elif code == b"WS":
            inst.wave_synth = _parse_ws_feature(fr)
        elif code == b"NE":
            inst.nes_dpcm = _parse_ne_feature(fr, budget=budget)
        else:
            raw_bytes = fr.slice_remaining()
            inst.raw_features.append(
                RawFeatureBlock(code=code, raw=RawBlock.capture(code, raw_bytes, expected_len=feat_len))
            )
    return inst


def parse_legacy_inst_block(r: BinaryReader) -> FurnaceInstrument:
    """Parse a legacy (<127) Furnace ``INST`` block payload, preserving raw bytes for pass-through."""
    raw_bytes = r.peek_bytes(r.remaining)
    fmt_ver = r.read_u16le()
    ins_type = r.read_u8()
    _reserved = r.read_u8()
    name = r.read_cstr()
    inst = FurnaceInstrument(
        name=name,
        type=ins_type,
        format_version=fmt_ver,
        legacy_raw=RawBlock.capture(b"INST", raw_bytes, expected_len=len(raw_bytes)),
    )
    inst._legacy_snapshot = (name, ins_type)
    return inst


def _has_modern_features(inst: FurnaceInstrument) -> bool:
    return any(
        (
            inst.fm is not None,
            bool(inst.macros),
            bool(inst.op_macros),
            inst.c64 is not None,
            inst.gb is not None,
            inst.sample_map is not None,
            inst.opl_drums is not None,
            inst.snes is not None,
            inst.n163 is not None,
            inst.fds is not None,
            inst.wave_synth is not None,
            inst.nes_dpcm is not None,
            bool(inst.raw_features),
        )
    )


def _patch_legacy_inst_bytes(raw: bytes, name: str, ins_type: int) -> bytes:
    """Update only ``ins_type`` and ``name`` in a legacy ``INST`` payload while preserving synthesis bytes."""
    ins_type = validate_format_int(ins_type, min_value=0, max_value=255, name="Legacy Furnace INST type")
    if len(raw) < 5:
        raise FormatError("Truncated legacy Furnace INST payload.")
    nul_pos = raw.find(b"\x00", 4)
    if nul_pos < 0:
        raise FormatError("Unterminated instrument name in legacy Furnace INST payload.")
    if not isinstance(name, str):
        raise FormatError(f"Expected str for legacy Furnace INST name, got {type(name).__name__}.")
    try:
        encoded_name = name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise FormatError(f"Invalid UTF-8 in legacy Furnace INST name: {exc}") from exc
    if b"\x00" in encoded_name:
        raise FormatError("Instrument name cannot contain NUL bytes.")
    return raw[:2] + bytes((ins_type, raw[3])) + encoded_name + b"\x00" + raw[nul_pos + 1 :]


def serialize_instrument_block(inst: FurnaceInstrument) -> tuple[bytes, bytes]:
    """Serialize a :class:`FurnaceInstrument` into ``(block_tag, payload_bytes)``."""
    if (
        inst.legacy_raw is not None
        and inst.legacy_raw.can_passthrough
        and not _has_modern_features(inst)
    ):
        assert inst.legacy_raw.payload is not None
        legacy_type = validate_format_int(inst.type, min_value=0, max_value=255, name="Legacy Furnace INST type")
        if not isinstance(inst.name, str):
            raise FormatError(f"Expected str for legacy Furnace INST name, got {type(inst.name).__name__}.")
        if inst._legacy_snapshot is not None and (inst.name, legacy_type) == inst._legacy_snapshot:
            return b"INST", inst.legacy_raw.payload
        return b"INST", _patch_legacy_inst_bytes(inst.legacy_raw.payload, inst.name, legacy_type)

    fmt_ver = validate_format_int(inst.format_version, min_value=0, max_value=0xFFFF, name="FurnaceInstrument.format_version")
    inst_type = validate_format_int(inst.type, min_value=0, max_value=0xFFFF, name="FurnaceInstrument.type")
    out_ver = max(fmt_ver, 127)
    if (
        (
            isinstance(inst.sample_map, SampleMapFeature)
            and isinstance(inst.sample_map.flags, int)
            and not isinstance(inst.sample_map.flags, bool)
            and (inst.sample_map.flags & 1)
            and isinstance(inst.sample_map.sample_map, (list, tuple))
            and len(inst.sample_map.sample_map) > 120
        )
        or (
            isinstance(inst.nes_dpcm, NESFeature)
            and inst.nes_dpcm.use_sample_map
            and isinstance(inst.nes_dpcm.dpcm_map, (list, tuple))
            and len(inst.nes_dpcm.dpcm_map) > 120
        )
    ):
        out_ver = max(out_ver, 246)

    w = BinaryWriter()
    w.write_u16le(out_ver & 0xFFFF)
    w.write_u16le(inst_type)

    def _emit(code: bytes, payload: bytes) -> None:
        if len(code) != 2 or code == b"EN":
            raise FormatError(f"Invalid INS2 feature code {code!r} (must be 2 bytes and not b'EN').")
        if len(payload) > 0xFFFF:
            raise FormatError(f"INS2 feature {code!r} payload size {len(payload)} exceeds 65535.")
        w.write_bytes(code)
        w.write_u16le(len(payload))
        w.write_bytes(payload)

    if inst.name:
        nw = BinaryWriter()
        try:
            nw.write_cstr(inst.name, what="Instrument name")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        _emit(b"NA", nw.to_bytes())
    if inst.fm is not None:
        _emit(b"FM", _write_fm_feature(inst.fm))
    if inst.macros:
        _emit(b"MA", _write_macro_feature(inst.macros))
    for op_idx in sorted(inst.op_macros):
        if op_idx not in (0, 1, 2, 3):
            raise FormatError(f"FM operator macro index must be 0..3, got {op_idx}.")
        if inst.op_macros[op_idx]:
            _emit(f"O{op_idx + 1}".encode("ascii"), _write_macro_feature(inst.op_macros[op_idx]))
    if inst.c64 is not None:
        _emit(b"64", _write_c64_feature(inst.c64))
    if inst.gb is not None:
        _emit(b"GB", _write_gb_feature(inst.gb))
    if inst.sample_map is not None:
        _emit(b"SM", _write_sm_feature(inst.sample_map, format_version=out_ver))
    if inst.opl_drums is not None:
        _emit(b"LD", _write_ld_feature(inst.opl_drums))
    if inst.snes is not None:
        _emit(b"SN", _write_sn_feature(inst.snes))
    if inst.n163 is not None:
        _emit(b"N1", _write_n1_feature(inst.n163))
    if inst.fds is not None:
        _emit(b"FD", _write_fd_feature(inst.fds))
    if inst.wave_synth is not None:
        _emit(b"WS", _write_ws_feature(inst.wave_synth))
    if inst.nes_dpcm is not None:
        _emit(b"NE", _write_ne_feature(inst.nes_dpcm, format_version=out_ver))
    for rf in inst.raw_features:
        if rf.raw.can_passthrough and rf.raw.payload is not None:
            _emit(rf.code, rf.raw.payload)

    w.write_bytes(b"EN")
    return b"INS2", w.to_bytes()
