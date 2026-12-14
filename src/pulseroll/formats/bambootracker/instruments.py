"""BambooTracker (``.btm``) PC-98 YM2608 (OPNA) synthesis and module structures."""

from __future__ import annotations

import array
from dataclasses import dataclass, field
from typing import Any

from ..._validation import validate_bool, validate_float, validate_int
from ...pcm import SampleBuffer, numpy_to_pcm
from ...types import Subsong

BTM_MAGIC = b"BambooTrackerMod"
BTM_LATEST_VERSION_BCD = 0x010601  # v1.6.1

BTM_SONG_STANDARD = 0       # 16 channels: 6 FM + 3 SSG + 6 Rhythm + 1 ADPCM
BTM_SONG_FM3_EXPANDED = 1   # 19 channels: FM1-2 + 4xFM3-OP + FM4-6 + 3 SSG + 6 Rhythm + 1 ADPCM

BTM_INST_FM = 0
BTM_INST_SSG = 1
BTM_INST_ADPCM = 2
BTM_INST_DRUMKIT = 3

BTM_MIXER_UNSPECIFIED = 0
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
MAX_BTM_GROOVES = 256
MAX_BTM_SONGS = 256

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


def encode_ym2608_adpcm(samples: array.array[int] | list[int] | tuple[int, ...]) -> bytes:
    """Encode signed 16-bit PCM samples into YM2608 (OPNA) 4-bit Delta-T ADPCM bytes."""
    buf = bytearray()
    x = 0
    step = 127
    n = len(samples)
    for i in range(0, n, 2):
        byte_val = 0
        for j in range(2):
            target = int(samples[i + j]) if (i + j) < n else x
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
        if not isinstance(self.loops, list):
            raise TypeError(f"Expected list for loops, got {type(self.loops).__name__}.")
        for i, lp in enumerate(self.loops):
            if not isinstance(lp, BTMSequenceLoop):
                raise TypeError(f"Expected BTMSequenceLoop at loops[{i}], got {type(lp).__name__}.")
        self.release_type = validate_int(self.release_type, min_value=0, max_value=3, name="release_type")
        self.release_pos = validate_int(self.release_pos, min_value=0, max_value=0xFFFF, name="release_pos")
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
        "root_delta_n",
        "repeat",
        "repeat_begin",
        "repeat_end",
        "_raw_adpcm",
    )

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
        self.root_delta_n = validate_int(root_delta_n, min_value=0, max_value=0xFFFF, name="root_delta_n")
        self.repeat = validate_bool(repeat, name="repeat")
        self.repeat_begin = validate_int(repeat_begin, min_value=0, max_value=0xFFFF, name="repeat_begin")
        self.repeat_end = validate_int(repeat_end, min_value=0, max_value=0xFFFF, name="repeat_end")

        sample_rate = max(1, round(55466.0 * self.root_delta_n / 65536.0))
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
                loop_start=self.repeat_begin * 64 if self.repeat else None,
                loop_end=(self.repeat_end + 1) * 64 if self.repeat else None,
                pending=(payload, decode_ym2608_adpcm),
            )
        else:
            pcm_arr = None if data is None else (data if isinstance(data, array.array) else array.array("h", data))
            super().__init__(
                name=name,
                sample_rate=sample_rate,
                depth=16,
                loop_start=self.repeat_begin * 64 if self.repeat else None,
                loop_end=(self.repeat_end + 1) * 64 if self.repeat else None,
                data=pcm_arr,
            )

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
        del loop_start, loop_end, loop_mode
        pcm = numpy_to_pcm(arr, sample_width=2 if sample_width is None else sample_width)
        dn = root_delta_n if root_delta_n is not None else max(1, min(0xFFFF, round(sample_rate * 65536.0 / 55466.0)))
        return cls(index=index, name=name, root_key=root_key, root_delta_n=dn, data=pcm)

    def _on_data_mutated(self, value: array.array[int]) -> None:
        del value
        self._raw_adpcm = None

    def raw_adpcm_bytes(self) -> bytes:
        """Return the YM2608 4-bit ADPCM byte payload (passing through raw bytes when unedited)."""
        if self._raw_adpcm is not None and not self._data_was_mutated():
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

    def __init__(
        self,
        n_channels: int = 16,
        *,
        song_type: int = BTM_SONG_STANDARD,
        tempo: int = DEFAULT_BTM_TEMPO,
        speed: int = DEFAULT_BTM_SPEED,
        groove_idx: int = 0,
        use_tempo: bool = True,
        bookmarks: list[BTMBookmark] | None = None,
        key_signatures: list[BTMKeySignature] | None = None,
        **kwargs: object,
    ) -> None:
        self.song_type: int = validate_int(song_type, min_value=0, max_value=1, name="song_type")
        self.tempo: int = validate_int(tempo, min_value=1, max_value=65535, name="tempo")
        self.speed: int = validate_int(speed, min_value=1, max_value=65535, name="speed")
        self.groove_idx: int = validate_int(groove_idx, min_value=0, max_value=127, name="groove_idx")
        self.use_tempo: bool = validate_bool(use_tempo, name="use_tempo")
        self.bookmarks: list[BTMBookmark] = [] if bookmarks is None else list(bookmarks)
        self.key_signatures: list[BTMKeySignature] = [] if key_signatures is None else list(key_signatures)
        super().__init__(n_channels, **kwargs)  # type: ignore[arg-type]


def validate_mixer_level(value: float, name: str) -> float:
    """Validate a custom mixer dB level (``-12.8..12.7`` dB stored as ``int8 * 0.1``)."""
    return validate_float(value, min_value=-12.8, max_value=12.7, name=name)
