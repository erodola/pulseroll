"""BambooTracker (``.btm``) PC-98 YM2608 (OPNA) synthesis and module structures."""

from __future__ import annotations

import array
import copy as _copy
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, BinaryIO

from ... import _io
from ..._validation import validate_bool, validate_float, validate_int, validate_optional_int
from ...pcm import SampleBuffer, numpy_to_pcm
from ...types import OrderMatrix, Subsong, Track

__all__ = [
    "BTMADPCMSample",
    "BTMBookmark",
    "BTMDrumkitEntry",
    "BTMFMEnvelope",
    "BTMFMLFO",
    "BTMFMOperator",
    "BTMInstrument",
    "BTMKeySignature",
    "BTMProperties",
    "BTMRawSection",
    "BTMSequence",
    "BTMSequenceLoop",
    "BTMSubsong",
    "BTM_FM3_EXPANDED_CHANNEL_NAMES",
    "BTM_INST_ADPCM",
    "BTM_INST_DRUMKIT",
    "BTM_INST_FM",
    "BTM_INST_SSG",
    "BTM_LATEST_VERSION_BCD",
    "BTM_MAGIC",
    "BTM_MIXER_CUSTOM",
    "BTM_MIXER_PC88_01",
    "BTM_MIXER_PC88_VA2",
    "BTM_MIXER_PC9821_PC9801_86",
    "BTM_MIXER_PC9821_SPEAK_BOARD",
    "BTM_MIXER_UNSPECIFIED",
    "BTM_SONG_FM3_EXPANDED",
    "BTM_SONG_STANDARD",
    "BTM_STANDARD_CHANNEL_NAMES",
    "DEFAULT_BTM_PATTERN_ROWS",
    "DEFAULT_BTM_SPEED",
    "DEFAULT_BTM_TEMPO",
    "DEFAULT_BTM_TICK_HZ",
    "FM_OPSEQ_PARAM_NAMES",
    "MAX_BTM_GROOVES",
    "MAX_BTM_INSTRUMENTS",
    "MAX_BTM_ORDERS",
    "MAX_BTM_PATTERNS",
    "MAX_BTM_PATTERN_ROWS",
    "MAX_BTM_SONGS",
    "PROP_ADPCM_ARPEGGIO",
    "PROP_ADPCM_ENVELOPE",
    "PROP_ADPCM_PAN",
    "PROP_ADPCM_PITCH",
    "PROP_ADPCM_SAMPLE",
    "PROP_FM_ARPEGGIO",
    "PROP_FM_ENVELOPE",
    "PROP_FM_LFO",
    "PROP_FM_OPSEQ_END",
    "PROP_FM_OPSEQ_START",
    "PROP_FM_PAN",
    "PROP_FM_PITCH",
    "PROP_SSG_ARPEGGIO",
    "PROP_SSG_ENVELOPE",
    "PROP_SSG_PITCH",
    "PROP_SSG_TONE_NOISE",
    "PROP_SSG_WAVEFORM",
    "VALID_SEQUENCE_PROP_IDS",
    "decode_ym2608_adpcm",
    "encode_ym2608_adpcm",
    "validate_mixer_level",
]

BTM_MAGIC = b"BambooTrackerMod"
BTM_LATEST_VERSION_BCD = 0x010601  # v1.6.1

#: Standard 16-channel YM2608 song mode (6 FM + 3 SSG + 6 Rhythm + 1 ADPCM).
BTM_SONG_STANDARD = 0
#: FM3-expanded 19-channel YM2608 song mode (FM3 split into 4 independent operator channels).
BTM_SONG_FM3_EXPANDED = 1

#: Instrument type code for YM2608 4-operator FM instruments.
BTM_INST_FM = 0
#: Instrument type code for YM2608 SSG (PSG) instruments.
BTM_INST_SSG = 1
#: Instrument type code for YM2608 ADPCM sample instruments.
BTM_INST_ADPCM = 2
#: Instrument type code for YM2608 ADPCM drumkit instruments.
BTM_INST_DRUMKIT = 3

#: Mixer preset code indicating unspecified/default FM/SSG balance.
BTM_MIXER_UNSPECIFIED = 0
#: Mixer preset code indicating custom dB FM/SSG balance levels.
BTM_MIXER_CUSTOM = 1
BTM_MIXER_PC9821_PC9801_86 = 2
BTM_MIXER_PC9821_SPEAK_BOARD = 3
BTM_MIXER_PC88_VA2 = 4
BTM_MIXER_PC88_01 = 5

DEFAULT_BTM_TICK_HZ = 60
DEFAULT_BTM_TEMPO = 150
DEFAULT_BTM_SPEED = 6
DEFAULT_BTM_PATTERN_ROWS = 64

MAX_BTM_INSTRUMENTS = 128
MAX_BTM_PATTERNS = 256
MAX_BTM_ORDERS = 256
MAX_BTM_PATTERN_ROWS = 256
MAX_BTM_GROOVES = 128
MAX_BTM_SONGS = 255

FM_OPSEQ_PARAM_NAMES: tuple[str, ...] = (
    "AL", "FB",
    "AR1", "DR1", "SR1", "RR1", "SL1", "TL1", "KS1", "ML1", "DT1",
    "AR2", "DR2", "SR2", "RR2", "SL2", "TL2", "KS2", "ML2", "DT2",
    "AR3", "DR3", "SR3", "RR3", "SL3", "TL3", "KS3", "ML3", "DT3",
    "AR4", "DR4", "SR4", "RR4", "SL4", "TL4", "KS4", "ML4", "DT4",
)

BTM_STANDARD_CHANNEL_NAMES: tuple[str, ...] = (
    "FM1", "FM2", "FM3", "FM4", "FM5", "FM6",
    "SSG1", "SSG2", "SSG3",
    "BD", "SD", "TOP", "HH", "TOM", "RIM",
    "ADPCM",
)

BTM_FM3_EXPANDED_CHANNEL_NAMES: tuple[str, ...] = (
    "FM1", "FM2",
    "FM3-OP1", "FM3-OP2", "FM3-OP3", "FM3-OP4",
    "FM4", "FM5", "FM6",
    "SSG1", "SSG2", "SSG3",
    "BD", "SD", "TOP", "HH", "TOM", "RIM",
    "ADPCM",
)

# Property type IDs inside the INSTPROP section
PROP_FM_ENVELOPE = 0x00
PROP_FM_LFO = 0x01
PROP_FM_OPSEQ_START = 0x02  # 0x02..0x27 (38 params matching FM_OPSEQ_PARAM_NAMES)
PROP_FM_OPSEQ_END = 0x27
PROP_FM_ARPEGGIO = 0x28
PROP_FM_PITCH = 0x29
PROP_FM_PAN = 0x2A
PROP_SSG_WAVEFORM = 0x30
PROP_SSG_TONE_NOISE = 0x31
PROP_SSG_ENVELOPE = 0x32
PROP_SSG_ARPEGGIO = 0x33
PROP_SSG_PITCH = 0x34
PROP_ADPCM_SAMPLE = 0x40
PROP_ADPCM_ENVELOPE = 0x41
PROP_ADPCM_ARPEGGIO = 0x42
PROP_ADPCM_PITCH = 0x43
PROP_ADPCM_PAN = 0x44

VALID_SEQUENCE_PROP_IDS: frozenset[int] = frozenset(
    list(range(PROP_FM_OPSEQ_START, PROP_FM_OPSEQ_END + 1))
    + [
        PROP_FM_ARPEGGIO,
        PROP_FM_PITCH,
        PROP_FM_PAN,
        PROP_SSG_WAVEFORM,
        PROP_SSG_TONE_NOISE,
        PROP_SSG_ENVELOPE,
        PROP_SSG_ARPEGGIO,
        PROP_SSG_PITCH,
        PROP_ADPCM_ENVELOPE,
        PROP_ADPCM_ARPEGGIO,
        PROP_ADPCM_PITCH,
        PROP_ADPCM_PAN,
    ]
)

_YM2608_STEP_SCALE: tuple[int, ...] = (
    57, 57, 57, 57, 77, 102, 128, 153,
    57, 57, 57, 57, 77, 102, 128, 153,
)


def decode_ym2608_adpcm(raw: bytes) -> array.array[int]:
    """Decode YM2608 (OPNA) 4-bit Delta-T ADPCM bytes into signed 16-bit PCM samples."""
    out = array.array("h")
    x = 0
    step = 127
    for byte in raw:
        for nib in ((byte >> 4) & 0x0F, byte & 0x0F):
            delta = ((2 * (nib & 7) + 1) * step) >> 3
            if nib & 8:
                x -= delta
            else:
                x += delta
            if x > 32767:
                x = 32767
            elif x < -32768:
                x = -32768
            out.append(x)
            step = (step * _YM2608_STEP_SCALE[nib]) >> 6
            if step < 127:
                step = 127
            elif step > 24576:
                step = 24576
    return out


def _coerce_adpcm_pcm(
    data: array.array[int] | Sequence[int],
) -> array.array[int]:
    """Normalize signed/unsigned 8-bit or signed 16-bit PCM to signed 16-bit ``array('h')``."""
    if isinstance(data, array.array):
        if data.typecode == "h":
            return data
        if data.typecode == "b":
            return array.array("h", (v << 8 for v in data))
        if data.typecode == "B":
            return array.array("h", ((v - 128) << 8 for v in data))
        raise ValueError(f"Unsupported PCM array typecode {data.typecode!r} (expected 'b', 'B', or 'h').")
    if isinstance(data, (list, tuple)):
        return array.array(
            "h",
            (validate_int(v, min_value=-32768, max_value=32767, name="sample") for v in data),
        )
    raise TypeError(f"Expected array.array, list, or tuple for ADPCM PCM data, got {type(data).__name__}.")


def encode_ym2608_adpcm(samples: array.array[int] | Sequence[int]) -> bytes:
    """Encode signed/unsigned 8-bit or signed 16-bit PCM samples into YM2608 (OPNA) 4-bit Delta-T ADPCM bytes."""
    pcm16 = _coerce_adpcm_pcm(samples)
    buf = bytearray()
    x = 0
    step = 127
    n = len(pcm16)
    for i in range(0, n, 2):
        byte_val = 0
        for j in range(2):
            target = int(pcm16[i + j]) if (i + j) < n else x
            diff = target - x
            sign = 0
            if diff < 0:
                sign = 8
                diff = -diff
            code = min(7, (diff * 4) // step) if step > 0 else 0
            nib = sign | code
            delta = ((2 * code + 1) * step) >> 3
            x = x - delta if sign else x + delta
            if x > 32767:
                x = 32767
            elif x < -32768:
                x = -32768
            step = (step * _YM2608_STEP_SCALE[nib]) >> 6
            if step < 127:
                step = 127
            elif step > 24576:
                step = 24576
            if j == 0:
                byte_val = nib << 4
            else:
                byte_val |= nib
        buf.append(byte_val)
    return bytes(buf)


@dataclass
class BTMFMOperator:
    """One YM2608 (OPNA) 4-operator FM channel operator."""

    enabled: bool = True
    ar: int = 31
    dr: int = 0
    sr: int = 0
    rr: int = 7
    sl: int = 0
    tl: int = 0
    ks: int = 0
    ml: int = 1
    dt: int = 0
    ssg_eg: int = -1

    def __post_init__(self) -> None:
        self.enabled = validate_bool(self.enabled, name="enabled")
        self.ar = validate_int(self.ar, min_value=0, max_value=31, name="ar")
        self.dr = validate_int(self.dr, min_value=0, max_value=31, name="dr")
        self.sr = validate_int(self.sr, min_value=0, max_value=31, name="sr")
        self.rr = validate_int(self.rr, min_value=0, max_value=15, name="rr")
        self.sl = validate_int(self.sl, min_value=0, max_value=15, name="sl")
        self.tl = validate_int(self.tl, min_value=0, max_value=127, name="tl")
        self.ks = validate_int(self.ks, min_value=0, max_value=3, name="ks")
        self.ml = validate_int(self.ml, min_value=0, max_value=15, name="ml")
        self.dt = validate_int(self.dt, min_value=0, max_value=7, name="dt")
        self.ssg_eg = validate_int(self.ssg_eg, min_value=-1, max_value=7, name="ssg_eg")


@dataclass
class BTMFMEnvelope:
    """Shared FM envelope patch entry in ``INSTPROP`` (property ID ``0x00``)."""

    index: int = 0
    al: int = 0
    fb: int = 0
    operators: list[BTMFMOperator] = field(default_factory=lambda: [BTMFMOperator() for _ in range(4)])

    def __post_init__(self) -> None:
        self.index = validate_int(self.index, min_value=0, max_value=127, name="index")
        self.al = validate_int(self.al, min_value=0, max_value=7, name="al")
        self.fb = validate_int(self.fb, min_value=0, max_value=7, name="fb")
        if not isinstance(self.operators, list) or len(self.operators) != 4:
            raise ValueError("BTMFMEnvelope requires a list of exactly 4 BTMFMOperator entries.")
        for i, op in enumerate(self.operators):
            if not isinstance(op, BTMFMOperator):
                raise TypeError(f"Expected BTMFMOperator at operators[{i}], got {type(op).__name__}.")


@dataclass
class BTMFMLFO:
    """Shared FM hardware LFO entry in ``INSTPROP`` (property ID ``0x01``)."""

    index: int = 0
    freq: int = 0
    pms: int = 0
    ams: int = 0
    am: tuple[bool, bool, bool, bool] = (False, False, False, False)
    count: int = 0

    def __post_init__(self) -> None:
        self.index = validate_int(self.index, min_value=0, max_value=127, name="index")
        self.freq = validate_int(self.freq, min_value=0, max_value=7, name="freq")
        self.pms = validate_int(self.pms, min_value=0, max_value=7, name="pms")
        self.ams = validate_int(self.ams, min_value=0, max_value=3, name="ams")
        if not isinstance(self.am, (tuple, list)) or len(self.am) != 4:
            raise ValueError("BTMFMLFO.am must contain exactly 4 booleans.")
        self.am = (
            validate_bool(self.am[0], name="am[0]"),
            validate_bool(self.am[1], name="am[1]"),
            validate_bool(self.am[2], name="am[2]"),
            validate_bool(self.am[3], name="am[3]"),
        )
        self.count = validate_int(self.count, min_value=0, max_value=255, name="count")


@dataclass
class BTMSequenceLoop:
    """Loop region inside a BambooTracker instrument macro sequence."""

    begin: int = 0
    end: int = 0
    times: int = 0  # 0 = infinite loop

    def __post_init__(self) -> None:
        self.begin = validate_int(self.begin, min_value=0, max_value=0xFFFF, name="begin")
        self.end = validate_int(self.end, min_value=0, max_value=0xFFFF, name="end")
        self.times = validate_int(self.times, min_value=0, max_value=255, name="times")


@dataclass
class BTMSequence:
    """Shared macro sequence in ``INSTPROP`` (FM opseq/arp/pitch/pan, SSG, or ADPCM)."""

    prop_id: int
    index: int = 0
    data: list[int] = field(default_factory=lambda: [0])
    subdata: list[int] | None = None
    loops: list[BTMSequenceLoop] = field(default_factory=list)
    release_type: int = 0  # 0=NoRelease, 1=Fixed, 2=Absolute, 3=Relative
    release_pos: int = 0
    seq_type: int = 0  # 0=Absolute, 1=Fixed, 2=Relative

    def __post_init__(self) -> None:
        self.prop_id = validate_int(self.prop_id, min_value=0, max_value=255, name="prop_id")
        if self.prop_id not in VALID_SEQUENCE_PROP_IDS:
            raise ValueError(f"Unsupported BambooTracker sequence prop_id 0x{self.prop_id:02X}.")
        self.index = validate_int(self.index, min_value=0, max_value=127, name="index")
        if not isinstance(self.data, list):
            raise TypeError(f"Expected list for data, got {type(self.data).__name__}.")
        self.data = [validate_int(v, min_value=0, max_value=0xFFFF, name="data[]") for v in self.data]
        if self.subdata is not None:
            if not isinstance(self.subdata, list) or len(self.subdata) != len(self.data):
                raise ValueError("subdata length must match data length when provided.")
            self.subdata = [
                validate_int(v, min_value=-0x80000000, max_value=0x7FFFFFFF, name="subdata[]")
                for v in self.subdata
            ]
        elif self.prop_id in (PROP_SSG_WAVEFORM, PROP_SSG_ENVELOPE):
            self.subdata = [-1] * len(self.data)
        if not isinstance(self.loops, list):
            raise TypeError(f"Expected list for loops, got {type(self.loops).__name__}.")
        for i, lp in enumerate(self.loops):
            if not isinstance(lp, BTMSequenceLoop):
                raise TypeError(f"Expected BTMSequenceLoop at loops[{i}], got {type(lp).__name__}.")
        self.release_type = validate_int(self.release_type, min_value=0, max_value=3, name="release_type")
        if self.release_type in (2, 3) and self.prop_id not in (PROP_SSG_ENVELOPE, PROP_ADPCM_ENVELOPE):
            raise ValueError(
                f"release_type {self.release_type} is only supported for SSG/ADPCM envelopes, "
                f"not INSTPROP 0x{self.prop_id:02X}."
            )
        self.release_pos = validate_int(self.release_pos, min_value=0, max_value=0xFFFF, name="release_pos")
        if self.release_type != 0 and self.release_pos >= len(self.data):
            raise ValueError(
                f"BTMSequence release_pos ({self.release_pos}) must be < len(data) ({len(self.data)}) "
                f"when release_type={self.release_type}."
            )
        self.seq_type = validate_int(self.seq_type, min_value=0, max_value=2, name="seq_type")


class BTMADPCMSample(SampleBuffer):
    """Lazy YM2608 4-bit Delta-T ADPCM sample entry in ``INSTPROP`` (property ID ``0x40``).

    Raw ADPCM bytes remain undecoded until :attr:`data`, :meth:`to_floats`, or
    :meth:`to_numpy` is accessed, preserving exact raw wire bytes on save when
    unedited.
    """

    __slots__ = (
        "index",
        "root_key",
        "_root_delta_n",
        "_repeat",
        "_repeat_begin",
        "_repeat_end",
        "_raw_adpcm",
    )
    _DIFF_PROPERTIES = (
        "root_delta_n",
        "sample_rate",
        "repeat",
        "repeat_begin",
        "repeat_end",
        "loop_start",
        "loop_end",
    )
    _DIFF_SKIP = frozenset({"name"})

    def __init__(
        self,
        *,
        index: int = 0,
        name: str = "",
        root_key: int = 60,
        root_delta_n: int = 0x49BA,
        repeat: bool = False,
        repeat_begin: int = 0,
        repeat_end: int = 0,
        raw_adpcm: bytes | None = None,
        data: array.array[int] | list[int] | tuple[int, ...] | None = None,
    ) -> None:
        self.index = validate_int(index, min_value=0, max_value=127, name="index")
        self.root_key = validate_int(root_key, min_value=0, max_value=95, name="root_key")
        dn = validate_int(root_delta_n, min_value=0, max_value=0xFFFF, name="root_delta_n")
        rep = validate_bool(repeat, name="repeat")
        rep_b = validate_int(repeat_begin, min_value=0, max_value=0xFFFF, name="repeat_begin")
        rep_e = validate_int(repeat_end, min_value=0, max_value=0xFFFF, name="repeat_end")
        self._root_delta_n = dn
        self._repeat = rep
        self._repeat_begin = rep_b
        self._repeat_end = rep_e

        sample_rate = max(1, round(55466.0 * dn / 65536.0))
        if raw_adpcm is not None and data is not None:
            raise ValueError("Provide either raw_adpcm or data, not both.")
        self._raw_adpcm: bytes | None = None
        if raw_adpcm is not None:
            if not isinstance(raw_adpcm, (bytes, bytearray, memoryview)):
                raise TypeError(f"Expected bytes-like for raw_adpcm, got {type(raw_adpcm).__name__}.")
            payload = bytes(raw_adpcm)
            self._raw_adpcm = payload
            super().__init__(
                name=name,
                sample_rate=sample_rate,
                depth=16,
                loop_start=rep_b * 64 if rep else None,
                loop_end=(rep_e + 1) * 64 if rep else None,
                pending=(payload, decode_ym2608_adpcm),
            )
        else:
            pcm_arr = None if data is None else _coerce_adpcm_pcm(data)
            super().__init__(
                name=name,
                sample_rate=sample_rate,
                depth=16,
                loop_start=rep_b * 64 if rep else None,
                loop_end=(rep_e + 1) * 64 if rep else None,
                data=pcm_arr,
            )
        # Restore exact wire values after SampleBuffer.__init__ runs property setters
        self._root_delta_n = dn
        self._repeat = rep
        self._repeat_begin = rep_b
        self._repeat_end = rep_e

    def _clone_btm_into(self, dup: BTMADPCMSample) -> None:
        dup.name = self.name
        dup.depth = self.depth
        dup.loop_mode = self.loop_mode
        dup._pending = self._pending
        dup._data = None if self._data is None else array.array(self._data.typecode, self._data)
        dup._decoded_snapshot = self._decoded_snapshot
        dup.index = self.index
        dup.root_key = self.root_key
        dup._root_delta_n = self._root_delta_n
        dup._repeat = self._repeat
        dup._repeat_begin = self._repeat_begin
        dup._repeat_end = self._repeat_end
        dup._raw_adpcm = self._raw_adpcm

    def __copy__(self) -> BTMADPCMSample:
        cls = type(self)
        dup = cls.__new__(cls)
        self._clone_btm_into(dup)
        for base in cls.__mro__:
            if base is BTMADPCMSample:
                break
            slots = getattr(base, "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot not in ("__dict__", "__weakref__") and hasattr(self, slot):
                    setattr(dup, slot, getattr(self, slot))
        if hasattr(self, "__dict__"):
            dup.__dict__.update(self.__dict__)
        return dup

    def __deepcopy__(self, memo: dict[int, Any]) -> BTMADPCMSample:
        cls = type(self)
        dup = cls.__new__(cls)
        memo[id(self)] = dup
        self._clone_btm_into(dup)
        for base in cls.__mro__:
            if base is BTMADPCMSample:
                break
            slots = getattr(base, "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot not in ("__dict__", "__weakref__") and hasattr(self, slot):
                    val = getattr(self, slot)
                    if isinstance(val, (int, float, str, bytes, bool, type(None))):
                        setattr(dup, slot, val)
                    else:
                        setattr(dup, slot, _copy.deepcopy(val, memo))
        if hasattr(self, "__dict__"):
            dup.__dict__.update(_copy.deepcopy(self.__dict__, memo))
        return dup

    def __getstate__(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "depth": self.depth,
            "loop_mode": self.loop_mode,
            "_pending": self._pending,
            "_data": self._data,
            "_decoded_snapshot": self._decoded_snapshot,
            "index": self.index,
            "root_key": self.root_key,
            "_root_delta_n": self._root_delta_n,
            "_repeat": self._repeat,
            "_repeat_begin": self._repeat_begin,
            "_repeat_end": self._repeat_end,
            "_raw_adpcm": self._raw_adpcm,
        }

    def __setstate__(self, state: dict[str, Any]) -> None:
        for k, v in state.items():
            setattr(self, k, v)

    @property
    def root_delta_n(self) -> int:
        """YM2608 Delta-N pitch multiplier at :attr:`root_key` (synchronized with :attr:`sample_rate`)."""
        return self._root_delta_n

    @root_delta_n.setter
    def root_delta_n(self, value: int) -> None:
        self._root_delta_n = validate_int(value, min_value=0, max_value=0xFFFF, name="root_delta_n")

    @property
    def sample_rate(self) -> int:
        """Derived playback sample rate in Hz (synchronized with :attr:`root_delta_n`)."""
        return max(1, round(55466.0 * self._root_delta_n / 65536.0))

    @sample_rate.setter
    def sample_rate(self, value: int) -> None:
        hz = validate_int(value, min_value=1, name="sample_rate")
        self._root_delta_n = max(1, min(0xFFFF, round(hz * 65536.0 / 55466.0)))

    @property
    def repeat(self) -> bool:
        """Whether ADPCM sample looping is enabled (synchronized with :attr:`loop_start`/:attr:`loop_end`)."""
        return self._repeat

    @repeat.setter
    def repeat(self, value: bool) -> None:
        self._repeat = validate_bool(value, name="repeat")

    @property
    def repeat_begin(self) -> int:
        """ADPCM loop start address in 32-byte / 64-sample units."""
        return self._repeat_begin

    @repeat_begin.setter
    def repeat_begin(self, value: int) -> None:
        self._repeat_begin = validate_int(value, min_value=0, max_value=0xFFFF, name="repeat_begin")

    @property
    def repeat_end(self) -> int:
        """ADPCM loop end address in 32-byte / 64-sample units (inclusive)."""
        return self._repeat_end

    @repeat_end.setter
    def repeat_end(self, value: int) -> None:
        self._repeat_end = validate_int(value, min_value=0, max_value=0xFFFF, name="repeat_end")

    @property
    def loop_start(self) -> int | None:
        """Loop start sample index (``repeat_begin * 64`` when looping, else ``None``)."""
        return self._repeat_begin * 64 if self._repeat else None

    @loop_start.setter
    def loop_start(self, value: int | None) -> None:
        v = validate_optional_int(value, min_value=0, name="loop_start")
        if v is None:
            self._repeat = False
        else:
            self._repeat = True
            self._repeat_begin = min(0xFFFF, v // 64)

    @property
    def loop_end(self) -> int | None:
        """Loop end sample index (``(repeat_end + 1) * 64`` when looping, else ``None``)."""
        return (self._repeat_end + 1) * 64 if self._repeat else None

    @loop_end.setter
    def loop_end(self, value: int | None) -> None:
        v = validate_optional_int(value, min_value=0, name="loop_end")
        if v is None:
            self._repeat = False
        else:
            self._repeat = True
            self._repeat_end = min(0xFFFF, max(0, (v - 1) // 64))

    @property
    def data(self) -> array.array[int]:
        """Decoded 16-bit signed PCM ``array('h')`` (lazily decoded on first access)."""
        return super().data

    @data.setter
    def data(self, value: array.array[int]) -> None:
        pcm16 = _coerce_adpcm_pcm(value)
        self._data = pcm16
        self._decoded_snapshot = None
        self._pending = None
        self._on_data_mutated(pcm16)

    @classmethod
    def from_numpy(
        cls,
        arr: Any,
        *,
        name: str = "",
        sample_rate: int = 16000,
        sample_width: int | None = None,
        loop_start: int | None = None,
        loop_end: int | None = None,
        loop_mode: int = 0,
        index: int = 0,
        root_key: int = 60,
        root_delta_n: int | None = None,
    ) -> BTMADPCMSample:
        """Construct a :class:`BTMADPCMSample` from a 1D NumPy array (requires optional NumPy)."""
        del loop_mode
        sr = validate_int(sample_rate, min_value=1, name="sample_rate")
        ls = validate_optional_int(loop_start, min_value=0, name="loop_start")
        le = validate_optional_int(loop_end, min_value=0, name="loop_end")
        pcm = _coerce_adpcm_pcm(numpy_to_pcm(arr, sample_width=2 if sample_width is None else sample_width))
        dn = (
            validate_int(root_delta_n, min_value=0, max_value=0xFFFF, name="root_delta_n")
            if root_delta_n is not None
            else max(1, min(0xFFFF, round(sr * 65536.0 / 55466.0)))
        )
        rep = ls is not None or le is not None
        rep_b = min(0xFFFF, (ls or 0) // 64) if rep else 0
        rep_e = min(0xFFFF, max(0, ((le if le is not None else len(pcm)) - 1) // 64)) if rep else 0
        return cls(
            index=index,
            name=name,
            root_key=root_key,
            root_delta_n=dn,
            repeat=rep,
            repeat_begin=rep_b,
            repeat_end=rep_e,
            data=pcm,
        )

    def _on_data_mutated(self, value: array.array[int]) -> None:
        del value
        self._raw_adpcm = None

    def raw_adpcm_bytes(self) -> bytes:
        """Return the YM2608 4-bit ADPCM byte payload (passing through raw bytes when unedited)."""
        if self._raw_adpcm is not None and not self._data_was_mutated():
            if not isinstance(self._raw_adpcm, bytes):
                raise TypeError(f"Expected bytes for _raw_adpcm, got {type(self._raw_adpcm).__name__}.")
            return self._raw_adpcm
        return encode_ym2608_adpcm(self.data)

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other):
            return NotImplemented
        assert isinstance(other, BTMADPCMSample)
        if (
            self.index != other.index
            or self.root_key != other.root_key
            or self.root_delta_n != other.root_delta_n
            or self.repeat != other.repeat
            or self.repeat_begin != other.repeat_begin
            or self.repeat_end != other.repeat_end
        ):
            return False
        return super().__eq__(other)


@dataclass
class BTMDrumkitEntry:
    """One mapped key in a BambooTracker ADPCM drumkit instrument."""

    key: int = 0
    sample_idx: int = 0
    pitch: int = 0
    pan: int = 3

    def __post_init__(self) -> None:
        self.key = validate_int(self.key, min_value=0, max_value=95, name="key")
        self.sample_idx = validate_int(self.sample_idx, min_value=0, max_value=127, name="sample_idx")
        self.pitch = validate_int(self.pitch, min_value=-128, max_value=127, name="pitch")
        self.pan = validate_int(self.pan, min_value=0, max_value=3, name="pan")


@dataclass
class BTMInstrument:
    """Format-native BambooTracker instrument entry (FM, SSG, ADPCM, or Drumkit)."""

    index: int = 0
    name: str = ""
    inst_type: int = BTM_INST_FM

    # FM fields (inst_type == BTM_INST_FM)
    env_idx: int = 0
    lfo_enabled: bool = False
    lfo_idx: int = 0
    opseq_enabled: list[bool] = field(default_factory=lambda: [False] * 38)
    opseq_idx: list[int] = field(default_factory=lambda: [0] * 38)
    arp_enabled: list[bool] = field(default_factory=lambda: [False] * 5)   # All, Op1..Op4
    arp_idx: list[int] = field(default_factory=lambda: [0] * 5)
    pitch_enabled: list[bool] = field(default_factory=lambda: [False] * 5)  # All, Op1..Op4
    pitch_idx: list[int] = field(default_factory=lambda: [0] * 5)
    env_reset: list[bool] = field(default_factory=lambda: [False] * 5)      # All, Op1..Op4
    pan_enabled: bool = False
    pan_idx: int = 0

    # SSG fields (inst_type == BTM_INST_SSG)
    ssg_wave_enabled: bool = False
    ssg_wave_idx: int = 0
    ssg_tn_enabled: bool = False
    ssg_tn_idx: int = 0
    ssg_env_enabled: bool = False
    ssg_env_idx: int = 0
    ssg_arp_enabled: bool = False
    ssg_arp_idx: int = 0
    ssg_pitch_enabled: bool = False
    ssg_pitch_idx: int = 0

    # ADPCM fields (inst_type == BTM_INST_ADPCM)
    adpcm_sample_idx: int = 0
    adpcm_env_enabled: bool = False
    adpcm_env_idx: int = 0
    adpcm_arp_enabled: bool = False
    adpcm_arp_idx: int = 0
    adpcm_pitch_enabled: bool = False
    adpcm_pitch_idx: int = 0
    adpcm_pan_enabled: bool = False
    adpcm_pan_idx: int = 0

    # Drumkit fields (inst_type == BTM_INST_DRUMKIT)
    drumkit: list[BTMDrumkitEntry] = field(default_factory=list)

    # Standalone .bti embedded synthesis properties and ADPCM samples
    embedded_properties: BTMProperties | None = None
    embedded_samples: list[BTMADPCMSample] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.index = validate_int(self.index, min_value=0, max_value=127, name="index")
        if not isinstance(self.name, str):
            raise TypeError(f"Expected str for name, got {type(self.name).__name__}.")
        self.inst_type = validate_int(self.inst_type, min_value=0, max_value=3, name="inst_type")
        self.env_idx = validate_int(self.env_idx, min_value=0, max_value=127, name="env_idx")
        self.lfo_enabled = validate_bool(self.lfo_enabled, name="lfo_enabled")
        self.lfo_idx = validate_int(self.lfo_idx, min_value=0, max_value=127, name="lfo_idx")
        if not isinstance(self.opseq_enabled, list) or len(self.opseq_enabled) != 38:
            raise ValueError("opseq_enabled must be a list of 38 booleans.")
        self.opseq_enabled = [validate_bool(b, name="opseq_enabled[]") for b in self.opseq_enabled]
        if not isinstance(self.opseq_idx, list) or len(self.opseq_idx) != 38:
            raise ValueError("opseq_idx must be a list of 38 ints (0..127).")
        self.opseq_idx = [validate_int(v, min_value=0, max_value=127, name="opseq_idx[]") for v in self.opseq_idx]
        for attr_name in ("arp_enabled", "pitch_enabled", "env_reset"):
            val = getattr(self, attr_name)
            if not isinstance(val, list) or len(val) != 5:
                raise ValueError(f"{attr_name} must be a list of 5 booleans.")
            setattr(self, attr_name, [validate_bool(b, name=f"{attr_name}[]") for b in val])
        for attr_name in ("arp_idx", "pitch_idx"):
            val = getattr(self, attr_name)
            if not isinstance(val, list) or len(val) != 5:
                raise ValueError(f"{attr_name} must be a list of 5 ints (0..127).")
            setattr(self, attr_name, [validate_int(v, min_value=0, max_value=127, name=f"{attr_name}[]") for v in val])
        self.pan_enabled = validate_bool(self.pan_enabled, name="pan_enabled")
        self.pan_idx = validate_int(self.pan_idx, min_value=0, max_value=127, name="pan_idx")

        for b_attr in (
            "ssg_wave_enabled", "ssg_tn_enabled", "ssg_env_enabled", "ssg_arp_enabled", "ssg_pitch_enabled",
            "adpcm_env_enabled", "adpcm_arp_enabled", "adpcm_pitch_enabled", "adpcm_pan_enabled",
        ):
            setattr(self, b_attr, validate_bool(getattr(self, b_attr), name=b_attr))
        for i_attr in (
            "ssg_wave_idx", "ssg_tn_idx", "ssg_env_idx", "ssg_arp_idx", "ssg_pitch_idx",
            "adpcm_sample_idx", "adpcm_env_idx", "adpcm_arp_idx", "adpcm_pitch_idx", "adpcm_pan_idx",
        ):
            setattr(self, i_attr, validate_int(getattr(self, i_attr), min_value=0, max_value=127, name=i_attr))

        if not isinstance(self.drumkit, list):
            raise TypeError(f"Expected list for drumkit, got {type(self.drumkit).__name__}.")
        for i, entry in enumerate(self.drumkit):
            if not isinstance(entry, BTMDrumkitEntry):
                raise TypeError(f"Expected BTMDrumkitEntry at drumkit[{i}], got {type(entry).__name__}.")
        if self.embedded_properties is not None and not isinstance(self.embedded_properties, BTMProperties):
            raise TypeError(
                f"Expected BTMProperties or None for embedded_properties, got {type(self.embedded_properties).__name__}."
            )
        if not isinstance(self.embedded_samples, list):
            raise TypeError(f"Expected list for embedded_samples, got {type(self.embedded_samples).__name__}.")
        for i, smp in enumerate(self.embedded_samples):
            if not isinstance(smp, BTMADPCMSample):
                raise TypeError(f"Expected BTMADPCMSample at embedded_samples[{i}], got {type(smp).__name__}.")

    def to_bytes(self) -> bytes:
        """Serialize this instrument to standalone BambooTracker ``.bti`` bytes."""
        from .patch import serialize_bti

        return serialize_bti(self)

    def save(self, target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> None:
        """Write this instrument as a standalone ``.bti`` file to a path or writable stream."""
        _io.write(target, self.to_bytes())

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> BTMInstrument:
        """Parse a :class:`BTMInstrument` from in-memory ``.bti`` bytes (including compressed containers)."""
        from ...instruments import _unwrap_instrument_bytes
        from .patch import parse_bti

        return parse_bti(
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
    ) -> BTMInstrument:
        """Load a :class:`BTMInstrument` from a standalone ``.bti`` path or stream (including compressed containers)."""
        from ...instruments import _read_instrument_source_bytes
        from .patch import parse_bti

        raw, _, _ = _read_instrument_source_bytes(
            source,
            filename=filename,
            max_decompressed_bytes=max_decompressed_bytes,
            max_raw_bytes=max_input_bytes,
        )
        return parse_bti(raw)


@dataclass
class BTMProperties:
    """Shared ``INSTPROP`` synthesis tables referenced by :class:`BTMInstrument` slots."""

    fm_envelopes: dict[int, BTMFMEnvelope] = field(default_factory=dict)
    fm_lfos: dict[int, BTMFMLFO] = field(default_factory=dict)
    sequences: dict[tuple[int, int], BTMSequence] = field(default_factory=dict)


@dataclass
class BTMBookmark:
    """Subsong navigation bookmark stored inside the ``SONG`` section."""

    name: str = ""
    order: int = 0
    step: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError(f"Expected str for name, got {type(self.name).__name__}.")
        self.order = validate_int(self.order, min_value=0, max_value=255, name="order")
        self.step = validate_int(self.step, min_value=0, max_value=255, name="step")


@dataclass
class BTMKeySignature:
    """Subsong key-signature marker stored inside the ``SONG`` section (v1.6.0+)."""

    sig_type: int = 0
    order: int = 0
    step: int = 0

    def __post_init__(self) -> None:
        self.sig_type = validate_int(self.sig_type, min_value=0, max_value=255, name="sig_type")
        self.order = validate_int(self.order, min_value=0, max_value=255, name="order")
        self.step = validate_int(self.step, min_value=0, max_value=255, name="step")


@dataclass
class BTMRawSection:
    """Lossless pass-through container for unknown/future 8-byte-tagged ``.btm`` sections."""

    tag: bytes
    payload: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.tag, bytes) or len(self.tag) != 8:
            raise ValueError("BTMRawSection.tag must be an 8-byte bytes object.")
        if not isinstance(self.payload, bytes):
            raise TypeError(f"Expected bytes for payload, got {type(self.payload).__name__}.")


class BTMSubsong(Subsong):
    """BambooTracker subsong carrying YM2608 song type, tempo/speed/groove, bookmarks, and key signatures."""

    _DIFF_PROPERTIES = ("tempo", "speed", "use_tempo", "groove_idx", "speeds", "tick_hz")

    def __init__(
        self,
        n_channels: int | None = None,
        *,
        song_type: int = BTM_SONG_STANDARD,
        tempo: int = DEFAULT_BTM_TEMPO,
        speed: int = DEFAULT_BTM_SPEED,
        groove_idx: int = 0,
        use_tempo: bool = True,
        bookmarks: list[BTMBookmark] | None = None,
        key_signatures: list[BTMKeySignature] | None = None,
        n_rows: int = DEFAULT_BTM_PATTERN_ROWS,
        name: str = "",
        orders: OrderMatrix | None = None,
        tracks: list[dict[int, Track]] | None = None,
        effect_columns: list[int] | None = None,
        highlight_a: int = 4,
        highlight_b: int = 16,
        channel_names: list[str] | None = None,
        channel_enabled: list[bool] | None = None,
        start_order: int = 0,
        restart_order: int = 0,
    ) -> None:
        stype = validate_int(song_type, min_value=0, max_value=1, name="song_type")
        expected_ch = 16 if stype == BTM_SONG_STANDARD else 19
        ch_count = expected_ch if n_channels is None else validate_int(n_channels, min_value=1, name="n_channels")
        if ch_count != expected_ch:
            raise ValueError(
                f"BTMSubsong with song_type={stype} requires {expected_ch} channels, got {ch_count}."
            )
        rows = validate_int(n_rows, min_value=1, max_value=MAX_BTM_PATTERN_ROWS, name="n_rows")
        tmp = validate_int(tempo, min_value=1, max_value=65535, name="tempo")
        spd = validate_int(speed, min_value=1, max_value=65535, name="speed")
        grv = validate_int(groove_idx, min_value=0, max_value=127, name="groove_idx")
        use_t = validate_bool(use_tempo, name="use_tempo")

        if bookmarks is None:
            bm_list: list[BTMBookmark] = []
        else:
            if not isinstance(bookmarks, list):
                raise TypeError(f"Expected list for bookmarks, got {type(bookmarks).__name__}.")
            for i, bm in enumerate(bookmarks):
                if not isinstance(bm, BTMBookmark):
                    raise TypeError(f"Expected BTMBookmark at bookmarks[{i}], got {type(bm).__name__}.")
            bm_list = list(bookmarks)

        if key_signatures is None:
            ks_list: list[BTMKeySignature] = []
        else:
            if not isinstance(key_signatures, list):
                raise TypeError(f"Expected list for key_signatures, got {type(key_signatures).__name__}.")
            for i, ks in enumerate(key_signatures):
                if not isinstance(ks, BTMKeySignature):
                    raise TypeError(f"Expected BTMKeySignature at key_signatures[{i}], got {type(ks).__name__}.")
            ks_list = list(key_signatures)

        if effect_columns is not None:
            if len(effect_columns) != expected_ch:
                raise ValueError(f"effect_columns must have {expected_ch} entries, got {len(effect_columns)}.")
            for c_i, ec in enumerate(effect_columns):
                validate_int(ec, min_value=1, max_value=4, name=f"effect_columns[{c_i}]")

        ch_names = (
            list(BTM_STANDARD_CHANNEL_NAMES if stype == BTM_SONG_STANDARD else BTM_FM3_EXPANDED_CHANNEL_NAMES)
            if channel_names is None
            else list(channel_names)
        )
        self.song_type: int = stype
        self._tempo: int = tmp
        self._speed: int = spd
        self._groove_idx: int = grv
        self._use_tempo: bool = use_t
        self._tick_hz: float = tmp / 2.5
        self._speeds: list[int] = [spd]
        self._owner: Any = None
        self._sub_highlight_a: int = validate_int(highlight_a, min_value=0, max_value=255, name="highlight_a")
        self._sub_highlight_b: int = validate_int(highlight_b, min_value=0, max_value=255, name="highlight_b")
        self.bookmarks: list[BTMBookmark] = bm_list
        self.key_signatures: list[BTMKeySignature] = ks_list

        super().__init__(
            expected_ch,
            n_rows=rows,
            name=name,
            orders=orders,
            tracks=tracks if tracks is not None else [{} for _ in range(expected_ch)],
            shared_track_pool=False,
            effect_columns=effect_columns,
            tick_hz=tmp / 2.5,
            speeds=[spd],
            highlight_a=highlight_a,
            highlight_b=highlight_b,
            channel_names=ch_names,
            channel_enabled=channel_enabled,
            supports_transposes=False,
            start_order=start_order,
            restart_order=restart_order,
            max_track_idx=MAX_BTM_PATTERNS - 1,
        )
        self._tempo = tmp
        self._speed = spd
        self._tick_hz = tmp / 2.5
        self._speeds = [spd]

    @property
    def tempo(self) -> int:
        """Initial subsong tempo in BPM (synchronized with :attr:`tick_hz`)."""
        return self._tempo

    @tempo.setter
    def tempo(self, value: int) -> None:
        tmp = validate_int(value, min_value=1, max_value=65535, name="tempo")
        self._tempo = tmp
        self._tick_hz = tmp / 2.5

    @property
    def tick_hz(self) -> float:
        """Derived tempo-mode tick rate ``tempo / 2.5`` Hz (synchronized with :attr:`tempo`)."""
        return self._tick_hz

    @tick_hz.setter
    def tick_hz(self, value: float) -> None:
        hz = validate_float(value, min_value=0.4, name="tick_hz")
        self._tick_hz = hz
        self._tempo = max(1, min(65535, round(hz * 2.5)))

    @property
    def speed(self) -> int:
        """Initial ticks per row in tempo mode (synchronized with :attr:`speeds`)."""
        return self._speed

    @speed.setter
    def speed(self, value: int) -> None:
        spd = validate_int(value, min_value=1, max_value=65535, name="speed")
        self._speed = spd
        self._speeds = [spd]

    @property
    def speeds(self) -> list[int]:
        """Base speed list ``[speed]`` (synchronized with :attr:`speed`)."""
        return self._speeds

    @speeds.setter
    def speeds(self, value: list[int]) -> None:
        if not isinstance(value, list) or not value:
            raise ValueError("Subsong speeds must be a non-empty list of ints.")
        seq = [validate_int(s, min_value=1, max_value=65535, name="speed") for s in value]
        self._speeds = seq
        if len(seq) == 1:
            self._speed = seq[0]

    @property
    def use_tempo(self) -> bool:
        """True for BPM/speed tempo mode, False for groove mode."""
        return self._use_tempo

    @use_tempo.setter
    def use_tempo(self, value: bool) -> None:
        self._use_tempo = validate_bool(value, name="use_tempo")

    @property
    def groove_idx(self) -> int:
        """Selected groove index (``0..127``) used when :attr:`use_tempo` is ``False``."""
        return self._groove_idx

    @groove_idx.setter
    def groove_idx(self, value: int) -> None:
        self._groove_idx = validate_int(value, min_value=0, max_value=127, name="groove_idx")

    @property
    def highlight_a(self) -> int:
        """Primary pattern highlight interval (synchronized with owning :class:`BambooTrackerSong`)."""
        return self._sub_highlight_a

    @highlight_a.setter
    def highlight_a(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=255, name="highlight_a")
        self._sub_highlight_a = v
        owner = self._owner
        if owner is not None:
            owner._highlight_a = v
            for sibling in owner.subsongs:
                if sibling is not self and isinstance(sibling, BTMSubsong):
                    sibling._sub_highlight_a = v

    @property
    def highlight_b(self) -> int:
        """Secondary pattern highlight interval (synchronized with owning :class:`BambooTrackerSong`)."""
        return self._sub_highlight_b

    @highlight_b.setter
    def highlight_b(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=255, name="highlight_b")
        self._sub_highlight_b = v
        owner = self._owner
        if owner is not None:
            owner._highlight_b = v
            for sibling in owner.subsongs:
                if sibling is not self and isinstance(sibling, BTMSubsong):
                    sibling._sub_highlight_b = v


def validate_mixer_level(value: float, name: str) -> float:
    """Validate a custom mixer dB level (``-12.8..12.7`` dB stored as ``int8 * 0.1``)."""
    return validate_float(value, min_value=-12.8, max_value=12.7, name=name)
