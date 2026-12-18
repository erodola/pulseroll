"""Format-native Little Sound DJ (LSDJ) instruments, synths, wavetables, tables, chains, and bank diagnostics."""

from __future__ import annotations

import copy as _copy
from dataclasses import dataclass, field

from ..._validation import validate_bool, validate_format_int, validate_int, validate_optional_int
from ...errors import FormatError, TruncatedDataError
from ...pcm import Wavetable
from .compression import LSDJ_DEFAULT_WAVE
from .effects import decode_lsdj_command_byte, encode_lsdj_command_code

__all__ = [
    "LSDJ_CHAIN_COUNT",
    "LSDJ_CHAIN_LENGTH",
    "LSDJ_CHANNEL_NAMES",
    "LSDJ_GROOVE_COUNT",
    "LSDJ_GROOVE_LENGTH",
    "LSDJ_INSTRUMENT_COUNT",
    "LSDJ_INSTRUMENT_NAME_LENGTH",
    "LSDJ_INSTRUMENT_TYPES",
    "LSDJ_PHRASE_COUNT",
    "LSDJ_PHRASE_LENGTH",
    "LSDJ_SONG_ROW_COUNT",
    "LSDJ_SYNTH_COUNT",
    "LSDJ_TABLE_COUNT",
    "LSDJ_TABLE_LENGTH",
    "LSDJ_WAVE_COUNT",
    "LSDJBankInfo",
    "LSDJChain",
    "LSDJChainStep",
    "LSDJInstrument",
    "LSDJProjectSlot",
    "LSDJSynth",
    "LSDJTable",
    "LSDJTableStep",
    "LSDJWave",
]

LSDJ_CHANNEL_NAMES: tuple[str, ...] = ("PU1", "PU2", "WAV", "NOI")
LSDJ_SONG_ROW_COUNT: int = 256
LSDJ_CHAIN_COUNT: int = 128
LSDJ_CHAIN_LENGTH: int = 16
LSDJ_PHRASE_COUNT: int = 255
LSDJ_PHRASE_LENGTH: int = 16
LSDJ_INSTRUMENT_COUNT: int = 64
LSDJ_INSTRUMENT_NAME_LENGTH: int = 5
LSDJ_TABLE_COUNT: int = 32
LSDJ_TABLE_LENGTH: int = 16
LSDJ_GROOVE_COUNT: int = 32
LSDJ_GROOVE_LENGTH: int = 16
LSDJ_SYNTH_COUNT: int = 16
LSDJ_WAVE_COUNT: int = 256

LSDJ_INSTRUMENT_TYPES: tuple[str, ...] = ("pulse", "wave", "kit", "noise")
LSDJ_PANNING_NAMES: tuple[str, ...] = ("none", "left", "right", "both")
LSDJ_PULSE_WIDTH_NAMES: tuple[str, ...] = ("12.5%", "25%", "50%", "75%")
LSDJ_VIBRATO_SHAPES: tuple[str, ...] = ("triangle", "sawtooth", "square")
LSDJ_VIBRATO_DIRECTIONS: tuple[str, ...] = ("down", "up")
LSDJ_PLV_SPEEDS: tuple[str, ...] = ("fast", "tick", "step", "drum")
LSDJ_WAVE_PLAY_MODES: tuple[str, ...] = ("once", "loop", "ping_pong", "manual")
LSDJ_KIT_LOOP_MODES: tuple[str, ...] = ("off", "on", "attack")
LSDJ_KIT_DISTORTION_MODES: tuple[str, ...] = ("clip", "shape", "shape2", "wrap")
LSDJ_NOISE_STABILITY_MODES: tuple[str, ...] = ("free", "stable")
LSDJ_SYNTH_WAVEFORMS: tuple[str, ...] = ("saw", "square", "triangle")
LSDJ_SYNTH_FILTERS: tuple[str, ...] = ("lowpass", "highpass", "bandpass", "allpass")
LSDJ_SYNTH_DISTORTIONS: tuple[str, ...] = ("clip", "wrap", "fold")
LSDJ_SYNTH_PHASE_MODES: tuple[str, ...] = ("normal", "resync", "resync2")

_INSTRUMENT_PATCH_MAGIC = b"LSDJINS1"
_TABLE_PATCH_MAGIC = b"LSDJTBL1"
_WAVE_PATCH_MAGIC = b"LSDJWAV1"


def _signed_i8(byte: int) -> int:
    return byte - 256 if byte >= 0x80 else byte


def _unsigned_u8(val: int) -> int:
    return val & 0xFF


def _decode_lsdj_wave_4bit(raw: bytes) -> list[int]:
    """Unpack 16 bytes of 4-bit Game Boy wave RAM into 32 unsigned samples (0..15)."""
    out: list[int] = []
    out_extend = out.extend
    for b in raw[:16]:
        out_extend(((b >> 4) & 0x0F, b & 0x0F))
    return out


def _encode_lsdj_wave_4bit(samples: list[int]) -> bytes:
    """Pack 32 4-bit Game Boy wave samples (0..15) into 16 raw bytes."""
    if len(samples) != 32:
        raise FormatError(f"LSDJ wavetable must have 32 samples, got {len(samples)}.")
    out = bytearray(16)
    for i in range(16):
        hi = validate_format_int(samples[i * 2], min_value=0, max_value=15, name=f"samples[{i * 2}]")
        lo = validate_format_int(samples[i * 2 + 1], min_value=0, max_value=15, name=f"samples[{i * 2 + 1}]")
        out[i] = (hi << 4) | lo
    return bytes(out)


class LSDJWave(Wavetable):
    """Game Boy 4-bit 32-sample LSDJ wavetable with lazy ``_pending`` sample decoding."""

    __slots__ = ()

    def __init__(
        self,
        *,
        data: list[int] | None = None,
        pending_raw: bytes | None = None,
    ) -> None:
        if pending_raw is not None:
            raw = bytes(pending_raw)
            if len(raw) != 16:
                raise FormatError(f"LSDJ raw wavetable must be 16 bytes, got {len(raw)}.")
            super().__init__(width=32, max_val=15, pending=(raw, _decode_lsdj_wave_4bit))
        elif data is not None:
            if len(data) != 32:
                raise ValueError(f"LSDJWave requires 32 samples, got {len(data)}.")
            for idx, v in enumerate(data):
                validate_int(v, min_value=0, max_value=15, name=f"data[{idx}]")
            super().__init__(width=32, max_val=15, data=list(data))
        else:
            super().__init__(width=32, max_val=15, pending=(LSDJ_DEFAULT_WAVE, _decode_lsdj_wave_4bit))

    def to_raw_bytes(self) -> bytes:
        """Pack this wavetable into its 16-byte Game Boy wave RAM representation."""
        pending = self._pending
        if pending is not None:
            raw, _ = pending
            if len(raw) == 16:
                return raw
        return _encode_lsdj_wave_4bit(self.data)

    @classmethod
    def from_raw_bytes(cls, data: bytes | bytearray | memoryview) -> LSDJWave:
        """Construct an :class:`LSDJWave` from 16 packed 4-bit Game Boy wave RAM bytes."""
        raw = bytes(data)
        if len(raw) != 16:
            raise FormatError(f"LSDJ raw wavetable must be 16 bytes, got {len(raw)}.")
        return cls(pending_raw=raw)

    def to_bytes(self) -> bytes:
        """Serialize this wavetable to a self-describing standalone binary patch."""
        return _WAVE_PATCH_MAGIC + self.to_raw_bytes()

    @classmethod
    def from_bytes(cls, data: bytes | bytearray | memoryview) -> LSDJWave:
        """Load an :class:`LSDJWave` from standalone patch bytes (or raw 16-byte wave RAM)."""
        raw = bytes(data)
        if len(raw) == 16:
            return cls.from_raw_bytes(raw)
        if len(raw) != len(_WAVE_PATCH_MAGIC) + 16 or not raw.startswith(_WAVE_PATCH_MAGIC):
            raise FormatError("Invalid LSDJ wavetable patch payload (expected 16 raw bytes or LSDJWAV1 patch).")
        return cls.from_raw_bytes(raw[len(_WAVE_PATCH_MAGIC) :])

    @property
    def is_default(self) -> bool:
        """Return ``True`` if this wavetable matches LSDJ's default triangle-like wave."""
        return self.to_raw_bytes() == LSDJ_DEFAULT_WAVE


@dataclass(slots=True)
class LSDJInstrument:
    """Format-native Little Sound DJ instrument (Pulse, Wave, Kit, or Noise).

    Preserves the 16-byte backing record across all LSDJ format versions so
    untouched version-specific or reserved bits round-trip losslessly.
    """

    name: str = ""
    instrument_type: str = "pulse"  # "pulse", "wave", "kit", "noise"
    allocated: bool = False

    # Common parameters
    envelope: int = 0xA8  # Raw byte 1 (NRx2 / initial_level<<4 | attack_speed)
    panning: str = "both"  # "none", "right", "left", "both"
    transpose: bool = True
    table: int | None = None  # 0..31 when enabled, None when disabled
    table_mode: str = "play"  # "play" or "step"
    vibrato_shape: str = "triangle"  # "triangle", "sawtooth", "square"
    vibrato_direction: str = "down"  # "down" or "up"
    plv_speed: str = "fast"  # "fast", "tick", "step"
    command_rate: int = 0  # Byte 8 (or kit pitch on kit instruments)

    # ADSR fields (format_version >= 11, bytes 1, 9, 10)
    attack_level: int = 0
    decay_speed: int = 0
    sustain_level: int = 0
    release_speed: int = 0

    # Pulse-specific parameters
    pulse_width: int = 0  # 0=12.5%, 1=25%, 2=50%, 3=75%
    length: int | None = None  # 0..63 or None (infinite)
    sweep: int = 0xFF
    pulse2_tune: int = 0
    finetune: int = 0

    # Wave-specific parameters
    wave_volume: int = 0xA8
    synth: int = 0  # 0..15
    wave: int = 0  # 0..255
    play_mode: str = "once"  # "once", "loop", "ping_pong", "manual"
    wave_length: int = 0x0F  # 0..15
    wave_speed: int = 4  # 1..256
    loop_pos: int = 0  # 0..15

    # Kit-specific parameters
    kit1: int = 0
    kit2: int = 0
    half_speed: bool = False
    loop1: str = "off"  # "off", "on", "attack"
    loop2: str = "off"  # "off", "on", "attack"
    distortion: str = "clip"  # "clip", "shape", "shape2", "wrap"
    kit_pitch: int = 0
    kit_length1: int = 0
    kit_length2: int = 0
    kit_offset1: int = 0
    kit_offset2: int = 0

    # Noise-specific parameters
    noise_length: int | None = None  # 0..63 or None (infinite)
    noise_shape: int = 0xFF
    noise_stability: str = "free"  # "free" or "stable"

    # Untouched 16-byte raw backing snapshot & ADSR speed bit-width (3 on v11..v12, 4 on v13+)
    _raw_bytes: bytes = field(
        default=b"\x00\xa8\x00\x00\xff\x00\x00\x03\x00\x00\xd0\x00\x00\x00\xf3\x00",
        repr=False,
    )
    _adsr_speed_bits: int = field(default=4, repr=False)

    @property
    def initial_level(self) -> int:
        """ADSR initial volume nibble (0..15, upper nibble of :attr:`envelope`)."""
        return (self.envelope >> 4) & 0x0F

    @initial_level.setter
    def initial_level(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=15, name="initial_level")
        self.envelope = (v << 4) | (self.envelope & 0x0F)

    @property
    def attack_speed(self) -> int:
        """ADSR attack speed / envelope step (0..7 on format v11–v12, 0..15 on v13+)."""
        mask = (1 << self._adsr_speed_bits) - 1
        return self.envelope & mask

    @attack_speed.setter
    def attack_speed(self, value: int) -> None:
        mask = (1 << self._adsr_speed_bits) - 1
        v = validate_int(value, min_value=0, max_value=mask, name="attack_speed")
        self.envelope = (self.envelope & ~mask) | v

    def copy(self) -> LSDJInstrument:
        """Return an independent copy of this instrument."""
        return _copy.copy(self)

    def to_raw_bytes(self, format_version: int = 0x16) -> bytes:
        """Encode this instrument into its 16-byte LSDJ SRAM parameter block."""
        validate_int(format_version, min_value=0, max_value=255, name="format_version")
        raw = bytearray(self._raw_bytes if len(self._raw_bytes) == 16 else bytes(16))

        def _set_bits(byte_idx: int, bit_pos: int, bit_count: int, value: int) -> None:
            mask = (1 << bit_count) - 1
            raw[byte_idx] = (raw[byte_idx] & ~(mask << bit_pos)) | ((value & mask) << bit_pos)

        if self.instrument_type not in LSDJ_INSTRUMENT_TYPES:
            raise FormatError(f"Unsupported LSDJ instrument_type {self.instrument_type!r}.")
        if self.panning not in LSDJ_PANNING_NAMES:
            raise FormatError(f"Unsupported LSDJ panning {self.panning!r}.")
        if self.table_mode not in ("play", "step"):
            raise FormatError(f"Unsupported LSDJ table_mode {self.table_mode!r}.")
        if self.vibrato_shape not in LSDJ_VIBRATO_SHAPES:
            raise FormatError(f"Unsupported LSDJ vibrato_shape {self.vibrato_shape!r}.")
        if self.vibrato_direction not in LSDJ_VIBRATO_DIRECTIONS:
            raise FormatError(f"Unsupported LSDJ vibrato_direction {self.vibrato_direction!r}.")
        if self.plv_speed not in LSDJ_PLV_SPEEDS:
            raise FormatError(f"Unsupported LSDJ plv_speed {self.plv_speed!r}.")

        itype = LSDJ_INSTRUMENT_TYPES.index(self.instrument_type)
        raw[0] = itype

        # Common fields: panning, table_mode, table
        _set_bits(7, 0, 2, LSDJ_PANNING_NAMES.index(self.panning))
        _set_bits(5, 3, 1, 1 if self.table_mode == "step" else 0)
        if self.table is not None:
            tbl = validate_int(self.table, min_value=0, max_value=LSDJ_TABLE_COUNT - 1, name="table")
            _set_bits(6, 5, 1, 1)
            _set_bits(6, 0, 5, tbl)
        else:
            _set_bits(6, 5, 1, 0)

        def _encode_vibrato() -> None:
            _set_bits(5, 0, 1, LSDJ_VIBRATO_DIRECTIONS.index(self.vibrato_direction))
            if format_version >= 4:
                _set_bits(5, 1, 2, LSDJ_VIBRATO_SHAPES.index(self.vibrato_shape))
                _set_bits(5, 7, 1, 1 if self.plv_speed in ("step", "drum") else 0)
                _set_bits(5, 4, 1, 1 if self.plv_speed in ("tick", "drum") else 0)
            else:
                bits = 0
                if self.plv_speed == "tick":
                    if self.vibrato_shape == "sawtooth":
                        bits = 1
                    elif self.vibrato_shape == "triangle":
                        bits = 2
                    else:
                        bits = 3
                _set_bits(5, 1, 2, bits)

        def _encode_adsr() -> None:
            raw[1] = validate_int(self.envelope, min_value=0, max_value=255, name="envelope")
            if format_version >= 11:
                adsr_bits = 4 if format_version >= 13 else 3
                adsr_max = (1 << adsr_bits) - 1
                _set_bits(9, 4, 4, validate_int(self.attack_level, min_value=0, max_value=15, name="attack_level"))
                _set_bits(9, 0, adsr_bits, validate_int(self.decay_speed, min_value=0, max_value=adsr_max, name="decay_speed"))
                _set_bits(10, 4, 4, validate_int(self.sustain_level, min_value=0, max_value=15, name="sustain_level"))
                _set_bits(
                    10,
                    0,
                    adsr_bits,
                    validate_int(self.release_speed, min_value=0, max_value=adsr_max, name="release_speed"),
                )

        def _encode_length(length_val: int | None) -> None:
            if length_val is None:
                _set_bits(3, 6, 1, 0)
            else:
                lv = validate_int(length_val, min_value=0, max_value=63, name="length")
                _set_bits(3, 6, 1, 1)
                _set_bits(3, 0, 6, (~lv) & 0x3F)

        if itype == 0:  # PULSE
            _encode_adsr()
            _encode_vibrato()
            _set_bits(5, 5, 1, 0 if self.transpose else 1)
            _set_bits(7, 6, 2, validate_int(self.pulse_width, min_value=0, max_value=3, name="pulse_width"))
            _set_bits(7, 2, 4, validate_int(self.finetune, min_value=0, max_value=15, name="finetune"))
            raw[2] = validate_int(self.pulse2_tune, min_value=0, max_value=255, name="pulse2_tune")
            raw[4] = validate_int(self.sweep, min_value=0, max_value=255, name="sweep")
            _encode_length(self.length)
            raw[8] = validate_int(self.command_rate, min_value=0, max_value=255, name="command_rate")
        elif itype == 1:  # WAVE
            _encode_vibrato()
            _set_bits(5, 5, 1, 0 if self.transpose else 1)
            raw[1] = validate_int(self.wave_volume, min_value=0, max_value=255, name="wave_volume")
            wave_v = validate_int(self.wave, min_value=0, max_value=255, name="wave")
            synth_v = validate_int(self.synth, min_value=0, max_value=15, name="synth")
            raw[3] = wave_v
            if format_version >= 16:
                # In v16+, synth is the upper nibble of raw[3] (wave). Only apply synth when wave was not
                # explicitly changed (or wave == 0 with non-zero synth), so wave=0x52 with default synth=0
                # never gets clobbered to 0x02.
                if synth_v != ((wave_v >> 4) & 0x0F):
                    orig_wave = self._raw_bytes[3] if len(self._raw_bytes) == 16 else 0
                    if wave_v == 0 or (wave_v == orig_wave and ((orig_wave >> 4) & 0x0F) != synth_v):
                        _set_bits(3, 4, 4, synth_v)
            else:
                _set_bits(2, 4, 4, synth_v)
            if self.play_mode not in LSDJ_WAVE_PLAY_MODES:
                raise FormatError(f"Unsupported LSDJ wave play_mode {self.play_mode!r}.")
            pm_idx = LSDJ_WAVE_PLAY_MODES.index(self.play_mode)
            _set_bits(9, 0, 2, (pm_idx + 1) & 0x03 if format_version >= 10 else pm_idx)
            wlen = validate_int(self.wave_length, min_value=0, max_value=15, name="wave_length")
            if format_version >= 7:
                _set_bits(10, 0, 4, 0x0F - wlen)
            elif format_version == 6:
                _set_bits(10, 0, 4, wlen)
            else:
                _set_bits(14, 4, 4, wlen)
            wspd = validate_int(self.wave_speed, min_value=1, max_value=256, name="wave_speed")
            if format_version >= 7:
                raw[11] = (wspd - 4) & 0xFF
            elif format_version == 6:
                raw[11] = (wspd - 1) & 0xFF
            else:
                if wspd > 16:
                    raise FormatError(
                        f"LSDJ wave_speed must be in 1..16 for format_version < 6 (got {wspd})."
                    )
                _set_bits(14, 0, 4, wspd - 1)
            lpos = validate_int(self.loop_pos, min_value=0, max_value=15, name="loop_pos")
            _set_bits(2, 0, 4, lpos if format_version >= 9 else (lpos ^ 0x0F))
            raw[8] = validate_int(self.command_rate, min_value=0, max_value=255, name="command_rate")
        elif itype == 2:  # KIT
            _encode_vibrato()
            raw[1] = validate_int(self.wave_volume, min_value=0, max_value=255, name="wave_volume")
            _set_bits(2, 0, 5, validate_int(self.kit1, min_value=0, max_value=31, name="kit1"))
            _set_bits(9, 0, 5, validate_int(self.kit2, min_value=0, max_value=31, name="kit2"))
            _set_bits(2, 6, 1, 1 if self.half_speed else 0)
            if self.loop1 not in LSDJ_KIT_LOOP_MODES or self.loop2 not in LSDJ_KIT_LOOP_MODES:
                raise FormatError(f"Unsupported LSDJ kit loop mode ({self.loop1!r}, {self.loop2!r}).")
            _set_bits(2, 7, 1, 1 if self.loop1 == "attack" else 0)
            _set_bits(5, 6, 1, 1 if self.loop1 == "on" else 0)
            _set_bits(9, 7, 1, 1 if self.loop2 == "attack" else 0)
            _set_bits(5, 5, 1, 1 if self.loop2 == "on" else 0)
            if self.distortion not in LSDJ_KIT_DISTORTION_MODES:
                raise FormatError(f"Unsupported LSDJ kit distortion {self.distortion!r}.")
            _set_bits(10, 0, 2, LSDJ_KIT_DISTORTION_MODES.index(self.distortion))
            raw[8] = validate_int(self.kit_pitch, min_value=0, max_value=255, name="kit_pitch")
            raw[3] = validate_int(self.kit_length1, min_value=0, max_value=255, name="kit_length1")
            raw[11] = validate_int(self.kit_length2, min_value=0, max_value=255, name="kit_length2")
            raw[12] = validate_int(self.kit_offset1, min_value=0, max_value=255, name="kit_offset1")
            raw[13] = validate_int(self.kit_offset2, min_value=0, max_value=255, name="kit_offset2")
        else:  # NOISE
            _encode_adsr()
            _encode_vibrato()
            if self.noise_stability not in LSDJ_NOISE_STABILITY_MODES:
                raise FormatError(f"Unsupported LSDJ noise_stability {self.noise_stability!r}.")
            _set_bits(2, 0, 1, LSDJ_NOISE_STABILITY_MODES.index(self.noise_stability))
            _encode_length(self.noise_length)
            raw[4] = validate_int(self.noise_shape, min_value=0, max_value=255, name="noise_shape")
            raw[8] = validate_int(self.command_rate, min_value=0, max_value=255, name="command_rate")

        return bytes(raw)

    @classmethod
    def from_raw_bytes(
        cls,
        raw_bytes: bytes,
        *,
        name: str = "",
        allocated: bool = True,
        format_version: int = 0x16,
    ) -> LSDJInstrument:
        """Decode a 16-byte LSDJ SRAM instrument parameter record."""
        raw = bytes(raw_bytes)
        if len(raw) != 16:
            raise FormatError(f"LSDJ instrument record must be 16 bytes, got {len(raw)}.")

        def _bits(byte_idx: int, bit_pos: int, bit_count: int) -> int:
            return (raw[byte_idx] >> bit_pos) & ((1 << bit_count) - 1)

        itype_val = raw[0]
        itype = LSDJ_INSTRUMENT_TYPES[itype_val] if itype_val < len(LSDJ_INSTRUMENT_TYPES) else "pulse"
        panning = LSDJ_PANNING_NAMES[_bits(7, 0, 2)]
        table_mode = "step" if _bits(5, 3, 1) == 1 else "play"
        table_idx: int | None = _bits(6, 0, 5) if _bits(6, 5, 1) == 1 else None
        transpose = _bits(5, 5, 1) == 0

        # Vibrato & PLV speed
        vib_dir = LSDJ_VIBRATO_DIRECTIONS[_bits(5, 0, 1)]
        if format_version >= 4:
            shape_raw = _bits(5, 1, 2)
            vib_shape = LSDJ_VIBRATO_SHAPES[shape_raw] if shape_raw < len(LSDJ_VIBRATO_SHAPES) else "triangle"
            b5 = raw[5]
            if (b5 & 0x90) == 0x90:
                plv_speed = "drum"
            elif b5 & 0x80:
                plv_speed = "step"
            elif b5 & 0x10:
                plv_speed = "tick"
            else:
                plv_speed = "fast"
        else:
            vbits = _bits(5, 1, 2)
            if vbits == 0:
                vib_shape, plv_speed = "triangle", "fast"
            elif vbits == 1:
                vib_shape, plv_speed = "sawtooth", "tick"
            elif vbits == 2:
                vib_shape, plv_speed = "triangle", "tick"
            else:
                vib_shape, plv_speed = "square", "tick"

        # Length decoding (6-bit inverted counter when bit 6 is set)
        length_val: int | None = None if _bits(3, 6, 1) == 0 else ((~_bits(3, 0, 6)) & 0x3F)
        adsr_speed_bits = 4 if format_version >= 13 else 3

        inst = cls(
            name=name,
            instrument_type=itype,
            allocated=allocated,
            envelope=raw[1],
            panning=panning,
            transpose=transpose,
            table=table_idx,
            table_mode=table_mode,
            vibrato_shape=vib_shape,
            vibrato_direction=vib_dir,
            plv_speed=plv_speed,
            command_rate=raw[8],
            attack_level=_bits(9, 4, 4) if format_version >= 11 else 0,
            decay_speed=_bits(9, 0, adsr_speed_bits) if format_version >= 11 else 0,
            sustain_level=_bits(10, 4, 4) if format_version >= 11 else 0,
            release_speed=_bits(10, 0, adsr_speed_bits) if format_version >= 11 else 0,
            _raw_bytes=raw,
            _adsr_speed_bits=adsr_speed_bits,
        )

        if itype == "pulse":
            inst.pulse_width = _bits(7, 6, 2)
            inst.finetune = _bits(7, 2, 4)
            inst.pulse2_tune = raw[2]
            inst.sweep = raw[4]
            inst.length = length_val
        elif itype == "wave":
            inst.wave_volume = raw[1]
            inst.wave = raw[3]
            inst.synth = _bits(3, 4, 4) if format_version >= 16 else _bits(2, 4, 4)
            pm_raw = _bits(9, 0, 2)
            pm_idx = (pm_raw - 1) & 0x03 if format_version >= 10 else pm_raw
            inst.play_mode = LSDJ_WAVE_PLAY_MODES[pm_idx]
            if format_version >= 7:
                inst.wave_length = 0x0F - _bits(10, 0, 4)
                inst.wave_speed = ((raw[11] + 4) & 0xFF) or 256
            elif format_version == 6:
                inst.wave_length = _bits(10, 0, 4)
                inst.wave_speed = ((raw[11] + 1) & 0xFF) or 256
            else:
                inst.wave_length = _bits(14, 4, 4)
                inst.wave_speed = _bits(14, 0, 4) + 1
            inst.loop_pos = _bits(2, 0, 4) if format_version >= 9 else (_bits(2, 0, 4) ^ 0x0F)
        elif itype == "kit":
            inst.wave_volume = raw[1]
            inst.kit1 = _bits(2, 0, 5)
            inst.kit2 = _bits(9, 0, 5)
            inst.half_speed = _bits(2, 6, 1) == 1
            inst.loop1 = "attack" if _bits(2, 7, 1) else ("on" if _bits(5, 6, 1) else "off")
            inst.loop2 = "attack" if _bits(9, 7, 1) else ("on" if _bits(5, 5, 1) else "off")
            inst.distortion = LSDJ_KIT_DISTORTION_MODES[_bits(10, 0, 2)]
            inst.kit_pitch = raw[8]
            inst.kit_length1 = raw[3]
            inst.kit_length2 = raw[11]
            inst.kit_offset1 = raw[12]
            inst.kit_offset2 = raw[13]
        else:  # noise
            inst.noise_stability = LSDJ_NOISE_STABILITY_MODES[_bits(2, 0, 1)]
            inst.noise_length = length_val
            inst.noise_shape = raw[4]

        return inst

    def to_bytes(self, *, format_version: int = 0x16) -> bytes:
        """Export this instrument to a portable standalone binary patch (27 bytes)."""
        raw_name = self.name.encode("ascii", errors="replace")[:LSDJ_INSTRUMENT_NAME_LENGTH].ljust(
            LSDJ_INSTRUMENT_NAME_LENGTH, b"\x00"
        )
        ver = validate_int(format_version, min_value=0, max_value=255, name="format_version")
        return _INSTRUMENT_PATCH_MAGIC + bytes((ver, 1 if self.allocated else 0)) + raw_name + self.to_raw_bytes(ver)

    @classmethod
    def from_bytes(cls, data: bytes | bytearray | memoryview) -> LSDJInstrument:
        """Import an :class:`LSDJInstrument` from standalone patch bytes."""
        raw = bytes(data)
        expected = len(_INSTRUMENT_PATCH_MAGIC) + 2 + LSDJ_INSTRUMENT_NAME_LENGTH + 16
        if len(raw) != expected or not raw.startswith(_INSTRUMENT_PATCH_MAGIC):
            raise FormatError(f"Invalid LSDJ instrument patch payload (expected {expected} bytes with LSDJINS1 magic).")
        pos = len(_INSTRUMENT_PATCH_MAGIC)
        fmt_ver = raw[pos]
        allocated = raw[pos + 1] != 0
        pos += 2
        name_raw = raw[pos : pos + LSDJ_INSTRUMENT_NAME_LENGTH]
        name = name_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").rstrip(" ")
        pos += LSDJ_INSTRUMENT_NAME_LENGTH
        return cls.from_raw_bytes(raw[pos : pos + 16], name=name, allocated=allocated, format_version=fmt_ver)


@dataclass(slots=True)
class LSDJSynth:
    """Format-native LSDJ 16-byte wave-channel softsynth parameter patch."""

    waveform: str = "saw"  # "saw", "square", "triangle"
    filter: str = "lowpass"  # "lowpass", "highpass", "bandpass", "allpass"
    distortion: str = "clip"  # "clip", "wrap"
    phase_compression: str = "normal"  # "normal", "resync", "resync2"
    volume_start: int = 0x10
    volume_end: int = 0x10
    resonance_start: int = 0
    resonance_end: int = 0
    cutoff_start: int = 0xFF
    cutoff_end: int = 0xFF
    phase_start: int = 0
    phase_end: int = 0
    vshift_start: int = 0
    vshift_end: int = 0
    limit_start: int = 0x0F
    limit_end: int = 0x0F
    wave_overwritten: bool = False
    _raw_bytes: bytes = field(
        default=b"\x00\x00\x00\x00\x00\x10\xff\x00\x00\x10\xff\x00\x00\x00\x00\x00",
        repr=False,
    )

    def copy(self) -> LSDJSynth:
        """Return an independent copy of this softsynth patch."""
        return _copy.copy(self)

    def to_raw_bytes(self, format_version: int = 0x16) -> bytes:
        """Encode this softsynth into its 16-byte LSDJ SRAM block."""
        raw = bytearray(self._raw_bytes if len(self._raw_bytes) == 16 else bytes(16))
        if self.waveform not in LSDJ_SYNTH_WAVEFORMS:
            raise FormatError(f"Unsupported LSDJ synth waveform {self.waveform!r}.")
        if self.filter not in LSDJ_SYNTH_FILTERS:
            raise FormatError(f"Unsupported LSDJ synth filter {self.filter!r}.")
        if self.distortion not in LSDJ_SYNTH_DISTORTIONS:
            raise FormatError(f"Unsupported LSDJ synth distortion {self.distortion!r}.")
        if self.phase_compression not in LSDJ_SYNTH_PHASE_MODES:
            raise FormatError(f"Unsupported LSDJ synth phase_compression {self.phase_compression!r}.")

        raw[0] = LSDJ_SYNTH_WAVEFORMS.index(self.waveform)
        raw[1] = LSDJ_SYNTH_FILTERS.index(self.filter)
        res_s = validate_int(self.resonance_start, min_value=0, max_value=15, name="resonance_start")
        res_e = validate_int(self.resonance_end, min_value=0, max_value=15, name="resonance_end")
        if format_version >= 5:
            raw[2] = (res_s << 4) | res_e
        else:
            raw[2] = (raw[2] & 0xF0) | (res_s & 0x0F)
        raw[3] = LSDJ_SYNTH_DISTORTIONS.index(self.distortion)
        raw[4] = LSDJ_SYNTH_PHASE_MODES.index(self.phase_compression)
        raw[5] = validate_int(self.volume_start, min_value=0, max_value=255, name="volume_start")
        raw[6] = validate_int(self.cutoff_start, min_value=0, max_value=255, name="cutoff_start")
        raw[7] = validate_int(self.phase_start, min_value=0, max_value=255, name="phase_start")
        raw[8] = validate_int(self.vshift_start, min_value=0, max_value=255, name="vshift_start")
        raw[9] = validate_int(self.volume_end, min_value=0, max_value=255, name="volume_end")
        raw[10] = validate_int(self.cutoff_end, min_value=0, max_value=255, name="cutoff_end")
        raw[11] = validate_int(self.phase_end, min_value=0, max_value=255, name="phase_end")
        raw[12] = validate_int(self.vshift_end, min_value=0, max_value=255, name="vshift_end")
        lim_s = validate_int(self.limit_start, min_value=0, max_value=15, name="limit_start")
        lim_e = validate_int(self.limit_end, min_value=0, max_value=15, name="limit_end")
        raw[13] = ((0x0F - lim_s) << 4) | (0x0F - lim_e)
        return bytes(raw)

    @classmethod
    def from_raw_bytes(
        cls,
        raw_bytes: bytes,
        *,
        wave_overwritten: bool = False,
        format_version: int = 0x16,
    ) -> LSDJSynth:
        """Decode a 16-byte LSDJ SRAM softsynth record."""
        raw = bytes(raw_bytes)
        if len(raw) != 16:
            raise FormatError(f"LSDJ synth record must be 16 bytes, got {len(raw)}.")
        wf = LSDJ_SYNTH_WAVEFORMS[raw[0]] if raw[0] < len(LSDJ_SYNTH_WAVEFORMS) else "saw"
        flt = LSDJ_SYNTH_FILTERS[raw[1]] if raw[1] < len(LSDJ_SYNTH_FILTERS) else "lowpass"
        dist = LSDJ_SYNTH_DISTORTIONS[raw[3]] if raw[3] < len(LSDJ_SYNTH_DISTORTIONS) else "clip"
        ph = LSDJ_SYNTH_PHASE_MODES[raw[4]] if raw[4] < len(LSDJ_SYNTH_PHASE_MODES) else "normal"
        res_s = (raw[2] >> 4) & 0x0F if format_version >= 5 else (raw[2] & 0x0F)
        res_e = raw[2] & 0x0F
        return cls(
            waveform=wf,
            filter=flt,
            distortion=dist,
            phase_compression=ph,
            volume_start=raw[5],
            volume_end=raw[9],
            resonance_start=res_s,
            resonance_end=res_e,
            cutoff_start=raw[6],
            cutoff_end=raw[10],
            phase_start=raw[7],
            phase_end=raw[11],
            vshift_start=raw[8],
            vshift_end=raw[12],
            limit_start=0x0F - ((raw[13] >> 4) & 0x0F),
            limit_end=0x0F - (raw[13] & 0x0F),
            wave_overwritten=wave_overwritten,
            _raw_bytes=raw,
        )


@dataclass(slots=True)
class LSDJTableStep:
    """One step (row 0..15) inside an LSDJ 16-step macro table."""

    envelope: int = 0
    transpose: int = 0  # Unsigned 0..255 semitone/offset byte (LSDJ tables wrap mod 256)
    cmd1: str = ""
    val1: int = 0
    cmd2: str = ""
    val2: int = 0

    def copy(self) -> LSDJTableStep:
        return LSDJTableStep(
            envelope=self.envelope,
            transpose=self.transpose,
            cmd1=self.cmd1,
            val1=self.val1,
            cmd2=self.cmd2,
            val2=self.val2,
        )


@dataclass(slots=True)
class LSDJTable:
    """One LSDJ 16-step macro table (envelope, transpose, and 2 effect columns)."""

    steps: list[LSDJTableStep] = field(
        default_factory=lambda: [LSDJTableStep() for _ in range(LSDJ_TABLE_LENGTH)]
    )
    allocated: bool = False

    def copy(self) -> LSDJTable:
        """Return an independent deep copy of this table."""
        return LSDJTable(
            steps=[s.copy() for s in self.steps],
            allocated=self.allocated,
        )

    def to_bytes(self, *, format_version: int = 0x16) -> bytes:
        """Export this table to a portable standalone binary patch (106 bytes)."""
        if len(self.steps) != LSDJ_TABLE_LENGTH:
            raise FormatError(f"LSDJTable must have {LSDJ_TABLE_LENGTH} steps, got {len(self.steps)}.")
        ver = validate_int(format_version, min_value=0, max_value=255, name="format_version")
        out = bytearray(_TABLE_PATCH_MAGIC)
        out.append(ver)
        out.append(1 if self.allocated else 0)
        for s in self.steps:
            out.append(validate_int(s.envelope, min_value=0, max_value=255, name="envelope"))
            out.append(validate_int(s.transpose, min_value=0, max_value=255, name="transpose"))
            out.append(encode_lsdj_command_code(s.cmd1, ver))
            out.append(validate_int(s.val1, min_value=0, max_value=255, name="val1"))
            out.append(encode_lsdj_command_code(s.cmd2, ver))
            out.append(validate_int(s.val2, min_value=0, max_value=255, name="val2"))
        return bytes(out)

    @classmethod
    def from_bytes(cls, data: bytes | bytearray | memoryview) -> LSDJTable:
        """Import an :class:`LSDJTable` from standalone patch bytes."""
        raw = bytes(data)
        expected = len(_TABLE_PATCH_MAGIC) + 2 + LSDJ_TABLE_LENGTH * 6
        if len(raw) < expected:
            raise TruncatedDataError(
                f"LSDJ table patch too short ({len(raw)} bytes; expected {expected})."
            )
        if len(raw) != expected or not raw.startswith(_TABLE_PATCH_MAGIC):
            raise FormatError("Invalid LSDJ table patch payload (expected LSDJTBL1 magic).")
        pos = len(_TABLE_PATCH_MAGIC)
        ver = raw[pos]
        allocated = raw[pos + 1] != 0
        pos += 2
        steps: list[LSDJTableStep] = []
        for _ in range(LSDJ_TABLE_LENGTH):
            steps.append(
                LSDJTableStep(
                    envelope=raw[pos],
                    transpose=raw[pos + 1],
                    cmd1=decode_lsdj_command_byte(raw[pos + 2], ver),
                    val1=raw[pos + 3],
                    cmd2=decode_lsdj_command_byte(raw[pos + 4], ver),
                    val2=raw[pos + 5],
                )
            )
            pos += 6
        return cls(steps=steps, allocated=allocated)


@dataclass(slots=True)
class LSDJChainStep:
    """One step (0..15) inside an LSDJ chain: phrase index (or ``None``) and signed semitone transpose."""

    phrase: int | None = None
    transpose: int = 0

    def __post_init__(self) -> None:
        self.phrase = validate_optional_int(
            self.phrase, min_value=0, max_value=LSDJ_PHRASE_COUNT - 1, name="phrase"
        )
        self.transpose = validate_int(self.transpose, min_value=-128, max_value=127, name="transpose")

    def copy(self) -> LSDJChainStep:
        return LSDJChainStep(phrase=self.phrase, transpose=self.transpose)


@dataclass(slots=True)
class LSDJChain:
    """One LSDJ chain (16 phrase+transpose slots; playback stops at the first ``None`` phrase)."""

    steps: list[LSDJChainStep] = field(
        default_factory=lambda: [LSDJChainStep() for _ in range(LSDJ_CHAIN_LENGTH)]
    )
    allocated: bool = False

    def active_steps(self) -> list[LSDJChainStep]:
        """Return leading active steps up to (excluding) the first empty (``None``) phrase."""
        out: list[LSDJChainStep] = []
        for st in self.steps:
            if st.phrase is None:
                break
            out.append(st)
        return out

    def copy(self) -> LSDJChain:
        """Return an independent deep copy of this chain."""
        return LSDJChain(
            steps=[s.copy() for s in self.steps],
            allocated=validate_bool(self.allocated, name="allocated"),
        )


@dataclass(frozen=True, slots=True)
class LSDJProjectSlot:
    """Diagnostic metadata for one occupied project slot (``0..31``) in a 128 KiB ``.sav`` bank."""

    slot: int
    name: str
    version: int
    block_count: int
    blocks: tuple[int, ...]
    format_version: int
    subsong_index: int = 0


@dataclass(frozen=True, slots=True)
class LSDJBankInfo:
    """Flashcart SRAM block usage and project-slot diagnostics for an LSDJ ``.sav`` bank."""

    total_blocks: int
    used_blocks: int
    free_blocks: int
    active_project: int | None
    projects: tuple[LSDJProjectSlot, ...]

    @property
    def project_count(self) -> int:
        """Number of occupied project slots in the ``.sav`` filesystem (``0..32``)."""
        return len(self.projects)

    @property
    def free_slots(self) -> int:
        """Number of free project slots remaining in the 32-slot ``.sav`` filesystem."""
        return 32 - len(self.projects)
