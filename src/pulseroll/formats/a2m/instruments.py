"""AdLib Tracker II (``.a2m``) OPL2/OPL3 instrument, FM macro, and arpeggio/vibrato table types."""

from __future__ import annotations

import os
import struct
from collections.abc import Sequence
from typing import BinaryIO

from ... import _io
from ..._validation import validate_bool, validate_int

__all__ = [
    "A2MArpeggioTable",
    "A2MFMOPLData",
    "A2MFMRegEntry",
    "A2MFMRegTable",
    "A2MInstrument",
    "A2MVibratoTable",
    "A2M_CANONICAL_VERSION",
    "A2M_CHANNEL_NAMES",
    "A2M_DEFAULT_CHANNELS",
    "A2M_DEFAULT_PATT_LEN",
    "A2M_DEFAULT_SPEED",
    "A2M_DEFAULT_TEMPO",
    "A2M_DIS_FMREG_COLS",
    "A2M_MAGIC",
    "A2M_MAX_CHANNELS",
    "A2M_MAX_INSTRUMENTS",
    "A2M_MAX_MACRO_STEPS",
    "A2M_MAX_MACRO_TABLES",
    "A2M_MAX_ORDERS",
    "A2M_MAX_PATTERNS",
    "A2M_MAX_ROWS",
    "A2M_MAX_VERSION",
    "A2M_MIN_VERSION",
    "A2M_PERCUSSION_CHANNEL_NAMES",
]

A2M_MAGIC: bytes = b"_A2module_"
A2M_MIN_VERSION: int = 1
A2M_MAX_VERSION: int = 14
#: Canonical AdLib Tracker II format version emitted by :func:`serialize_a2m` (v14).
A2M_CANONICAL_VERSION: int = 14

#: Maximum number of channels in an AdLib Tracker II module (20).
A2M_MAX_CHANNELS: int = 20
#: Maximum number of rows per pattern in an AdLib Tracker II module (256).
A2M_MAX_ROWS: int = 256
#: Maximum number of patterns in an AdLib Tracker II module (128).
A2M_MAX_PATTERNS: int = 128
#: Maximum number of order-list entries in an AdLib Tracker II module (128).
A2M_MAX_ORDERS: int = 128
#: Maximum number of instruments in an AdLib Tracker II module (255).
A2M_MAX_INSTRUMENTS: int = 255
A2M_MAX_MACRO_TABLES: int = 255
A2M_MAX_MACRO_STEPS: int = 255
A2M_DIS_FMREG_COLS: int = 28

A2M_DEFAULT_TEMPO: int = 50
A2M_DEFAULT_SPEED: int = 6
A2M_DEFAULT_PATT_LEN: int = 64
A2M_DEFAULT_CHANNELS: int = 18

#: Default melodic channel names (``"OPL 1"`` through ``"OPL 20"``).
A2M_CHANNEL_NAMES: tuple[str, ...] = tuple(f"OPL {i}" for i in range(1, A2M_MAX_CHANNELS + 1))
#: Channel names in OPL percussion mode (15 melodic channels plus ``BD``, ``SD``, ``TT``, ``TC``, ``HH``).
A2M_PERCUSSION_CHANNEL_NAMES: tuple[str, ...] = (
    *(f"OPL {i}" for i in range(1, 16)),
    "BD",
    "SD",
    "TT",
    "TC",
    "HH",
)


class A2MFMOPLData:
    """11-byte AdLib Tracker II 2-operator OPL2/OPL3 FM register set."""

    __slots__ = (
        "am_vib_eg_mod",
        "am_vib_eg_car",
        "ksl_vol_mod",
        "ksl_vol_car",
        "attck_dec_mod",
        "attck_dec_car",
        "sustn_rel_mod",
        "sustn_rel_car",
        "waveform_mod",
        "waveform_car",
        "feedback_fm",
    )

    def __init__(
        self,
        *,
        am_vib_eg_mod: int = 0,
        am_vib_eg_car: int = 0,
        ksl_vol_mod: int = 0,
        ksl_vol_car: int = 0,
        attck_dec_mod: int = 0,
        attck_dec_car: int = 0,
        sustn_rel_mod: int = 0,
        sustn_rel_car: int = 0,
        waveform_mod: int = 0,
        waveform_car: int = 0,
        feedback_fm: int = 0,
    ) -> None:
        self.am_vib_eg_mod = validate_int(am_vib_eg_mod, min_value=0, max_value=255, name="am_vib_eg_mod")
        self.am_vib_eg_car = validate_int(am_vib_eg_car, min_value=0, max_value=255, name="am_vib_eg_car")
        self.ksl_vol_mod = validate_int(ksl_vol_mod, min_value=0, max_value=255, name="ksl_vol_mod")
        self.ksl_vol_car = validate_int(ksl_vol_car, min_value=0, max_value=255, name="ksl_vol_car")
        self.attck_dec_mod = validate_int(attck_dec_mod, min_value=0, max_value=255, name="attck_dec_mod")
        self.attck_dec_car = validate_int(attck_dec_car, min_value=0, max_value=255, name="attck_dec_car")
        self.sustn_rel_mod = validate_int(sustn_rel_mod, min_value=0, max_value=255, name="sustn_rel_mod")
        self.sustn_rel_car = validate_int(sustn_rel_car, min_value=0, max_value=255, name="sustn_rel_car")
        self.waveform_mod = validate_int(waveform_mod, min_value=0, max_value=255, name="waveform_mod")
        self.waveform_car = validate_int(waveform_car, min_value=0, max_value=255, name="waveform_car")
        self.feedback_fm = validate_int(feedback_fm, min_value=0, max_value=255, name="feedback_fm")

    @property
    def mod_mult(self) -> int:
        return self.am_vib_eg_mod & 0x0F

    @property
    def car_mult(self) -> int:
        return self.am_vib_eg_car & 0x0F

    @property
    def mod_tl(self) -> int:
        return self.ksl_vol_mod & 0x3F

    @property
    def car_tl(self) -> int:
        return self.ksl_vol_car & 0x3F

    @property
    def connection(self) -> int:
        return self.feedback_fm & 0x01

    @property
    def feedback(self) -> int:
        return (self.feedback_fm >> 1) & 0x07

    def is_zero(self) -> bool:
        return (
            self.am_vib_eg_mod == 0
            and self.am_vib_eg_car == 0
            and self.ksl_vol_mod == 0
            and self.ksl_vol_car == 0
            and self.attck_dec_mod == 0
            and self.attck_dec_car == 0
            and self.sustn_rel_mod == 0
            and self.sustn_rel_car == 0
            and self.waveform_mod == 0
            and self.waveform_car == 0
            and self.feedback_fm == 0
        )

    def to_bytes(self) -> bytes:
        return bytes(
            (
                validate_int(self.am_vib_eg_mod, min_value=0, max_value=255, name="am_vib_eg_mod"),
                validate_int(self.am_vib_eg_car, min_value=0, max_value=255, name="am_vib_eg_car"),
                validate_int(self.ksl_vol_mod, min_value=0, max_value=255, name="ksl_vol_mod"),
                validate_int(self.ksl_vol_car, min_value=0, max_value=255, name="ksl_vol_car"),
                validate_int(self.attck_dec_mod, min_value=0, max_value=255, name="attck_dec_mod"),
                validate_int(self.attck_dec_car, min_value=0, max_value=255, name="attck_dec_car"),
                validate_int(self.sustn_rel_mod, min_value=0, max_value=255, name="sustn_rel_mod"),
                validate_int(self.sustn_rel_car, min_value=0, max_value=255, name="sustn_rel_car"),
                validate_int(self.waveform_mod, min_value=0, max_value=255, name="waveform_mod"),
                validate_int(self.waveform_car, min_value=0, max_value=255, name="waveform_car"),
                validate_int(self.feedback_fm, min_value=0, max_value=255, name="feedback_fm"),
            )
        )

    @classmethod
    def from_bytes(cls, raw: bytes | memoryview) -> A2MFMOPLData:
        if len(raw) != 11:
            raise ValueError(f"Expected 11 bytes for A2MFMOPLData, got {len(raw)}.")
        return cls(
            am_vib_eg_mod=raw[0],
            am_vib_eg_car=raw[1],
            ksl_vol_mod=raw[2],
            ksl_vol_car=raw[3],
            attck_dec_mod=raw[4],
            attck_dec_car=raw[5],
            sustn_rel_mod=raw[6],
            sustn_rel_car=raw[7],
            waveform_mod=raw[8],
            waveform_car=raw[9],
            feedback_fm=raw[10],
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, A2MFMOPLData):
            return NotImplemented
        return (
            self.am_vib_eg_mod == other.am_vib_eg_mod
            and self.am_vib_eg_car == other.am_vib_eg_car
            and self.ksl_vol_mod == other.ksl_vol_mod
            and self.ksl_vol_car == other.ksl_vol_car
            and self.attck_dec_mod == other.attck_dec_mod
            and self.attck_dec_car == other.attck_dec_car
            and self.sustn_rel_mod == other.sustn_rel_mod
            and self.sustn_rel_car == other.sustn_rel_car
            and self.waveform_mod == other.waveform_mod
            and self.waveform_car == other.waveform_car
            and self.feedback_fm == other.feedback_fm
        )

    def __repr__(self) -> str:
        return (
            f"A2MFMOPLData(mod_tl={self.mod_tl}, car_tl={self.car_tl}, "
            f"fb={self.feedback}, conn={self.connection})"
        )


class A2MFMRegEntry:
    """Single 15-byte step inside an :class:`A2MFMRegTable` FM register macro."""

    __slots__ = ("fm_data", "freq_slide", "panning", "duration")

    def __init__(
        self,
        *,
        fm_data: A2MFMOPLData | None = None,
        freq_slide: int = 0,
        panning: int = 0,
        duration: int = 0,
    ) -> None:
        if fm_data is None:
            self.fm_data = A2MFMOPLData()
        elif isinstance(fm_data, A2MFMOPLData):
            self.fm_data = fm_data
        else:
            raise TypeError(f"Expected A2MFMOPLData or None, got {type(fm_data).__name__}.")
        self.freq_slide = validate_int(freq_slide, min_value=-32768, max_value=32767, name="freq_slide")
        self.panning = validate_int(panning, min_value=0, max_value=255, name="panning")
        self.duration = validate_int(duration, min_value=0, max_value=255, name="duration")

    def is_zero(self) -> bool:
        return self.fm_data.is_zero() and self.freq_slide == 0 and self.panning == 0 and self.duration == 0

    def to_bytes(self) -> bytes:
        if not isinstance(self.fm_data, A2MFMOPLData):
            raise TypeError(f"Expected A2MFMOPLData for fm_data, got {type(self.fm_data).__name__}.")
        fslide = validate_int(self.freq_slide, min_value=-32768, max_value=32767, name="freq_slide")
        pan = validate_int(self.panning, min_value=0, max_value=255, name="panning")
        dur = validate_int(self.duration, min_value=0, max_value=255, name="duration")
        return self.fm_data.to_bytes() + struct.pack("<hBB", fslide, pan, dur)

    @classmethod
    def from_bytes(cls, raw: bytes | memoryview) -> A2MFMRegEntry:
        if len(raw) != 15:
            raise ValueError(f"Expected 15 bytes for A2MFMRegEntry, got {len(raw)}.")
        fslide, pan, dur = struct.unpack_from("<hBB", raw, 11)
        return cls(fm_data=A2MFMOPLData.from_bytes(raw[:11]), freq_slide=fslide, panning=pan, duration=dur)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, A2MFMRegEntry):
            return NotImplemented
        return (
            self.fm_data == other.fm_data
            and self.freq_slide == other.freq_slide
            and self.panning == other.panning
            and self.duration == other.duration
        )

    def __repr__(self) -> str:
        return f"A2MFMRegEntry(freq_slide={self.freq_slide}, panning={self.panning}, duration={self.duration})"


class A2MFMRegTable:
    """Per-instrument AdLib Tracker II FM register macro table."""

    __slots__ = (
        "length",
        "loop_begin",
        "loop_length",
        "keyoff_pos",
        "arpeggio_table",
        "vibrato_table",
        "entries",
    )

    def __init__(
        self,
        *,
        length: int = 0,
        loop_begin: int = 0,
        loop_length: int = 0,
        keyoff_pos: int = 0,
        arpeggio_table: int = 0,
        vibrato_table: int = 0,
        entries: Sequence[A2MFMRegEntry] = (),
    ) -> None:
        self.length = validate_int(length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="length")
        self.loop_begin = validate_int(loop_begin, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="loop_begin")
        self.loop_length = validate_int(loop_length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="loop_length")
        self.keyoff_pos = validate_int(keyoff_pos, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="keyoff_pos")
        self.arpeggio_table = validate_int(
            arpeggio_table, min_value=0, max_value=A2M_MAX_MACRO_TABLES, name="arpeggio_table"
        )
        self.vibrato_table = validate_int(
            vibrato_table, min_value=0, max_value=A2M_MAX_MACRO_TABLES, name="vibrato_table"
        )
        if len(entries) > A2M_MAX_MACRO_STEPS:
            raise ValueError(f"A2MFMRegTable supports at most {A2M_MAX_MACRO_STEPS} entries.")
        checked: list[A2MFMRegEntry] = []
        for entry in entries:
            if not isinstance(entry, A2MFMRegEntry):
                raise TypeError(f"Expected A2MFMRegEntry, got {type(entry).__name__}.")
            checked.append(entry)
        self.entries = checked

    def is_empty(self) -> bool:
        return (
            self.length == 0
            and self.loop_begin == 0
            and self.loop_length == 0
            and self.keyoff_pos == 0
            and self.arpeggio_table == 0
            and self.vibrato_table == 0
            and all(e.is_zero() for e in self.entries)
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, A2MFMRegTable):
            return NotImplemented
        return (
            self.length == other.length
            and self.loop_begin == other.loop_begin
            and self.loop_length == other.loop_length
            and self.keyoff_pos == other.keyoff_pos
            and self.arpeggio_table == other.arpeggio_table
            and self.vibrato_table == other.vibrato_table
            and self.entries == other.entries
        )

    def __repr__(self) -> str:
        return (
            f"A2MFMRegTable(length={self.length}, arp={self.arpeggio_table}, "
            f"vib={self.vibrato_table}, entries={len(self.entries)})"
        )


class A2MArpeggioTable:
    """Shared AdLib Tracker II arpeggio macro table (slots 1..255)."""

    __slots__ = ("length", "speed", "loop_begin", "loop_length", "keyoff_pos", "data")

    def __init__(
        self,
        *,
        length: int = 0,
        speed: int = 0,
        loop_begin: int = 0,
        loop_length: int = 0,
        keyoff_pos: int = 0,
        data: Sequence[int] = (),
    ) -> None:
        self.length = validate_int(length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="length")
        self.speed = validate_int(speed, min_value=0, max_value=255, name="speed")
        self.loop_begin = validate_int(loop_begin, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="loop_begin")
        self.loop_length = validate_int(loop_length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="loop_length")
        self.keyoff_pos = validate_int(keyoff_pos, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="keyoff_pos")
        if len(data) > A2M_MAX_MACRO_STEPS:
            raise ValueError(f"A2MArpeggioTable supports at most {A2M_MAX_MACRO_STEPS} steps.")
        self.data = [validate_int(v, min_value=0, max_value=255, name="arpeggio data") for v in data]

    def is_empty(self) -> bool:
        return (
            self.length == 0
            and self.speed == 0
            and self.loop_begin == 0
            and self.loop_length == 0
            and self.keyoff_pos == 0
            and all(v == 0 for v in self.data)
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, A2MArpeggioTable):
            return NotImplemented
        return (
            self.length == other.length
            and self.speed == other.speed
            and self.loop_begin == other.loop_begin
            and self.loop_length == other.loop_length
            and self.keyoff_pos == other.keyoff_pos
            and self.data == other.data
        )

    def __repr__(self) -> str:
        return f"A2MArpeggioTable(length={self.length}, speed={self.speed}, steps={len(self.data)})"


class A2MVibratoTable:
    """Shared AdLib Tracker II vibrato macro table (slots 1..255)."""

    __slots__ = ("length", "speed", "delay", "loop_begin", "loop_length", "keyoff_pos", "data")

    def __init__(
        self,
        *,
        length: int = 0,
        speed: int = 0,
        delay: int = 0,
        loop_begin: int = 0,
        loop_length: int = 0,
        keyoff_pos: int = 0,
        data: Sequence[int] = (),
    ) -> None:
        self.length = validate_int(length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="length")
        self.speed = validate_int(speed, min_value=0, max_value=255, name="speed")
        self.delay = validate_int(delay, min_value=0, max_value=255, name="delay")
        self.loop_begin = validate_int(loop_begin, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="loop_begin")
        self.loop_length = validate_int(loop_length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="loop_length")
        self.keyoff_pos = validate_int(keyoff_pos, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="keyoff_pos")
        if len(data) > A2M_MAX_MACRO_STEPS:
            raise ValueError(f"A2MVibratoTable supports at most {A2M_MAX_MACRO_STEPS} steps.")
        self.data = [validate_int(v, min_value=-128, max_value=127, name="vibrato data") for v in data]

    def is_empty(self) -> bool:
        return (
            self.length == 0
            and self.speed == 0
            and self.delay == 0
            and self.loop_begin == 0
            and self.loop_length == 0
            and self.keyoff_pos == 0
            and all(v == 0 for v in self.data)
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, A2MVibratoTable):
            return NotImplemented
        return (
            self.length == other.length
            and self.speed == other.speed
            and self.delay == other.delay
            and self.loop_begin == other.loop_begin
            and self.loop_length == other.loop_length
            and self.keyoff_pos == other.keyoff_pos
            and self.data == other.data
        )

    def __repr__(self) -> str:
        return f"A2MVibratoTable(length={self.length}, speed={self.speed}, delay={self.delay}, steps={len(self.data)})"


class A2MInstrument:
    """AdLib Tracker II (``.a2m``) OPL2/OPL3 instrument with optional FM macro table.

    Stored densely in :attr:`A2MSong.instruments` (0-based list index ``i``
    corresponds to 1-based ``.a2m`` instrument slot ``i + 1``, ``1..255``).
    """

    __slots__ = (
        "name",
        "fm_data",
        "panning",
        "fine_tune",
        "perc_voice",
        "fmreg_table",
        "disabled_fmreg_cols",
        "second_voice",
    )

    def __init__(
        self,
        *,
        name: str = "",
        fm_data: A2MFMOPLData | None = None,
        panning: int = 0,
        fine_tune: int = 0,
        perc_voice: int = 0,
        fmreg_table: A2MFMRegTable | None = None,
        disabled_fmreg_cols: Sequence[bool] | None = None,
        second_voice: A2MInstrument | None = None,
    ) -> None:
        if not isinstance(name, str):
            raise TypeError(f"Expected str for name, got {type(name).__name__}.")
        self.name = name
        if fm_data is None:
            self.fm_data = A2MFMOPLData()
        elif isinstance(fm_data, A2MFMOPLData):
            self.fm_data = fm_data
        else:
            raise TypeError(f"Expected A2MFMOPLData or None, got {type(fm_data).__name__}.")
        self.panning = validate_int(panning, min_value=0, max_value=255, name="panning")
        self.fine_tune = validate_int(fine_tune, min_value=-128, max_value=127, name="fine_tune")
        self.perc_voice = validate_int(perc_voice, min_value=0, max_value=255, name="perc_voice")
        if fmreg_table is not None and not isinstance(fmreg_table, A2MFMRegTable):
            raise TypeError(f"Expected A2MFMRegTable or None, got {type(fmreg_table).__name__}.")
        self.fmreg_table = fmreg_table
        if disabled_fmreg_cols is None:
            self.disabled_fmreg_cols = [False] * A2M_DIS_FMREG_COLS
        else:
            if len(disabled_fmreg_cols) != A2M_DIS_FMREG_COLS:
                raise ValueError(
                    f"disabled_fmreg_cols must have {A2M_DIS_FMREG_COLS} booleans, got {len(disabled_fmreg_cols)}."
                )
            self.disabled_fmreg_cols = [validate_bool(b, name="disabled_fmreg_cols") for b in disabled_fmreg_cols]
        if second_voice is not None and not isinstance(second_voice, A2MInstrument):
            raise TypeError(f"Expected A2MInstrument or None for second_voice, got {type(second_voice).__name__}.")
        self.second_voice = second_voice

    def to_bytes(self) -> bytes:
        """Serialize this instrument (and optional 4-op ``second_voice``) to standalone ``.a2i`` v10 bytes."""
        from .patch import serialize_a2i

        return serialize_a2i(self)

    def save(self, target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> None:
        """Write this instrument as a standalone ``.a2i`` file to a path or writable stream."""
        _io.write(target, self.to_bytes())

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> A2MInstrument:
        """Parse an :class:`A2MInstrument` from in-memory ``.a2i`` bytes (including compressed containers)."""
        from ...instruments import _unwrap_instrument_bytes
        from .patch import parse_a2i

        return parse_a2i(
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
    ) -> A2MInstrument:
        """Load an :class:`A2MInstrument` from a standalone ``.a2i`` path or stream (including compressed containers)."""
        from ...instruments import _read_instrument_source_bytes
        from .patch import parse_a2i

        raw, _, _ = _read_instrument_source_bytes(
            source,
            filename=filename,
            max_decompressed_bytes=max_decompressed_bytes,
            max_raw_bytes=max_input_bytes,
        )
        return parse_a2i(raw)

    def is_empty(self) -> bool:
        return (
            self.name == ""
            and self.fm_data.is_zero()
            and self.panning == 0
            and self.fine_tune == 0
            and self.perc_voice == 0
            and (self.fmreg_table is None or self.fmreg_table.is_empty())
            and not any(self.disabled_fmreg_cols)
            and self.second_voice is None
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, A2MInstrument):
            return NotImplemented
        return (
            self.name == other.name
            and self.fm_data == other.fm_data
            and self.panning == other.panning
            and self.fine_tune == other.fine_tune
            and self.perc_voice == other.perc_voice
            and self.fmreg_table == other.fmreg_table
            and self.disabled_fmreg_cols == other.disabled_fmreg_cols
            and self.second_voice == other.second_voice
        )

    def __repr__(self) -> str:
        return (
            f"A2MInstrument(name={self.name!r}, panning={self.panning}, "
            f"fine_tune={self.fine_tune}, perc_voice={self.perc_voice})"
        )
