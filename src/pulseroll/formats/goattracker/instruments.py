"""GoatTracker 2 (``.sng``) C64 SID synthesis, table, and order-list structures."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import BinaryIO

from ... import _io
from ..._validation import validate_int

__all__ = [
    "DEFAULT_GT_NTSC_HZ",
    "DEFAULT_GT_PAL_HZ",
    "DEFAULT_GT_PATTERN_ROWS",
    "DEFAULT_GT_TEMPO",
    "GT_TABLE_FILTER",
    "GT_TABLE_PULSE",
    "GT_TABLE_SPEED",
    "GT_TABLE_WAVE",
    "GoatInstrument",
    "GoatOrderList",
    "GoatOrderStep",
    "GoatTableEntry",
    "MAX_GT_HEADER_STR_LEN",
    "MAX_GT_INSTRUMENTS",
    "MAX_GT_INSTR_NAME_LEN",
    "MAX_GT_ORDER_BYTES",
    "MAX_GT_PATTERNS",
    "MAX_GT_PATTERN_ROWS",
    "MAX_GT_SONGS",
    "MAX_GT_TABLE_LEN",
]

MAX_GT_SONGS = 32
MAX_GT_INSTRUMENTS = 63
MAX_GT_PATTERNS = 208
MAX_GT_PATTERN_ROWS = 128
MAX_GT_TABLE_LEN = 255
MAX_GT_ORDER_BYTES = 254
MAX_GT_HEADER_STR_LEN = 32
MAX_GT_INSTR_NAME_LEN = 16
DEFAULT_GT_PATTERN_ROWS = 64
DEFAULT_GT_TEMPO = 6
#: Default PAL C64 vertical refresh rate in Hz (``50.0``).
DEFAULT_GT_PAL_HZ = 50.0
#: Default NTSC C64 vertical refresh rate in Hz (``60.0``).
DEFAULT_GT_NTSC_HZ = 60.0

GT_TABLE_WAVE = 0
GT_TABLE_PULSE = 1
GT_TABLE_FILTER = 2
GT_TABLE_SPEED = 3


@dataclass
class GoatTableEntry:
    """One row of a GoatTracker 2 two-column synthesis table (wave, pulse, filter, or speed).

    Each table holds up to 255 entries addressed by 1-based pointers (``1..255``;
    ``0`` means disabled/stop). In wave, pulse, and filter tables, ``left == 0xFF``
    marks a jump/stop command whose target is ``right`` (``0`` stops execution;
    ``1..255`` jumps to that 1-based table row).
    """

    left: int = 0
    right: int = 0

    def __post_init__(self) -> None:
        self.left = validate_int(self.left, min_value=0, max_value=255, name="left")
        self.right = validate_int(self.right, min_value=0, max_value=255, name="right")

    @property
    def is_jump(self) -> bool:
        """Return ``True`` if this entry is a table jump/stop directive (``left == 0xFF``)."""
        return self.left == 0xFF

    @property
    def jump_target(self) -> int | None:
        """Return the 1-based jump target row (``0`` = stop) when :attr:`is_jump`, else ``None``."""
        return self.right if self.left == 0xFF else None

    def copy(self) -> GoatTableEntry:
        return GoatTableEntry(left=self.left, right=self.right)


@dataclass
class GoatInstrument:
    """Format-native GoatTracker 2 SID instrument (25-byte ``GTS5`` record).

    Instrument indices are 1-based (``1..63``) in the binary file and 0-based
    (``0..62``) in :class:`~pulseroll.types.Cell` fields.
    """

    name: str = ""
    ad: int = 0
    sr: int = 0
    wave_ptr: int = 0
    pulse_ptr: int = 0
    filter_ptr: int = 0
    speed_ptr: int = 0
    vib_delay: int = 0
    gate_timer: int = 2
    first_wave: int = 0x09
    wave_table: list[GoatTableEntry] = field(default_factory=list)
    pulse_table: list[GoatTableEntry] = field(default_factory=list)
    filter_table: list[GoatTableEntry] = field(default_factory=list)
    speed_table: list[GoatTableEntry] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError(f"Expected str for name, got {type(self.name).__name__}.")
        self.ad = validate_int(self.ad, min_value=0, max_value=255, name="ad")
        self.sr = validate_int(self.sr, min_value=0, max_value=255, name="sr")
        self.wave_ptr = validate_int(self.wave_ptr, min_value=0, max_value=255, name="wave_ptr")
        self.pulse_ptr = validate_int(self.pulse_ptr, min_value=0, max_value=255, name="pulse_ptr")
        self.filter_ptr = validate_int(self.filter_ptr, min_value=0, max_value=255, name="filter_ptr")
        self.speed_ptr = validate_int(self.speed_ptr, min_value=0, max_value=255, name="speed_ptr")
        self.vib_delay = validate_int(self.vib_delay, min_value=0, max_value=255, name="vib_delay")
        self.gate_timer = validate_int(self.gate_timer, min_value=0, max_value=255, name="gate_timer")
        self.first_wave = validate_int(self.first_wave, min_value=0, max_value=255, name="first_wave")
        for attr in ("wave_table", "pulse_table", "filter_table", "speed_table"):
            tbl = getattr(self, attr)
            if not isinstance(tbl, list):
                raise TypeError(f"Expected list for {attr}, got {type(tbl).__name__}.")
            for i, entry in enumerate(tbl):
                if not isinstance(entry, GoatTableEntry):
                    raise TypeError(f"Expected GoatTableEntry at {attr}[{i}], got {type(entry).__name__}.")

    @property
    def attack(self) -> int:
        """SID envelope attack nibble (``0..15``)."""
        return (self.ad >> 4) & 0x0F

    @property
    def decay(self) -> int:
        """SID envelope decay nibble (``0..15``)."""
        return self.ad & 0x0F

    @property
    def sustain(self) -> int:
        """SID envelope sustain nibble (``0..15``)."""
        return (self.sr >> 4) & 0x0F

    @property
    def release(self) -> int:
        """SID envelope release nibble (``0..15``)."""
        return self.sr & 0x0F

    @property
    def gate_ticks(self) -> int:
        """Hard-restart / gate-off timer ticks (bits 0..5 of :attr:`gate_timer`)."""
        return self.gate_timer & 0x3F

    @property
    def legato(self) -> bool:
        """Whether bit 6 of :attr:`gate_timer` disables gate-off before a new note."""
        return bool(self.gate_timer & 0x40)

    @property
    def no_hardrestart(self) -> bool:
        """Whether bit 7 of :attr:`gate_timer` disables ADSR hard-restart."""
        return bool(self.gate_timer & 0x80)

    def copy(self) -> GoatInstrument:
        return GoatInstrument(
            name=self.name,
            ad=self.ad,
            sr=self.sr,
            wave_ptr=self.wave_ptr,
            pulse_ptr=self.pulse_ptr,
            filter_ptr=self.filter_ptr,
            speed_ptr=self.speed_ptr,
            vib_delay=self.vib_delay,
            gate_timer=self.gate_timer,
            first_wave=self.first_wave,
            wave_table=[e.copy() for e in self.wave_table],
            pulse_table=[e.copy() for e in self.pulse_table],
            filter_table=[e.copy() for e in self.filter_table],
            speed_table=[e.copy() for e in self.speed_table],
        )

    def to_bytes(self) -> bytes:
        """Serialize this instrument (and embedded table slices) to standalone ``GTI5`` ``.ins`` bytes."""
        from .patch import serialize_gti

        return serialize_gti(self)

    def save(self, target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> None:
        """Write this instrument as a standalone ``.ins`` file to a path or writable stream."""
        _io.write(target, self.to_bytes())

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> GoatInstrument:
        """Parse a :class:`GoatInstrument` from in-memory ``.ins`` bytes (including compressed containers)."""
        from ...instruments import _unwrap_instrument_bytes
        from .patch import parse_gti

        return parse_gti(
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
    ) -> GoatInstrument:
        """Load a :class:`GoatInstrument` from a standalone ``.ins`` path or stream (including compressed containers)."""
        from ...instruments import _read_instrument_source_bytes
        from .patch import parse_gti

        raw, _, _ = _read_instrument_source_bytes(
            source,
            filename=filename,
            max_decompressed_bytes=max_decompressed_bytes,
            max_raw_bytes=max_input_bytes,
        )
        return parse_gti(raw)


@dataclass
class GoatOrderStep:
    """One logical entry in a per-channel GoatTracker 2 order list.

    :param pattern: Shared-pool pattern index (``0..207``).
    :param repeat: Consecutive plays of ``pattern`` (``1..17``; values ``2..16``
        emit ``0xD1..0xDF``, and ``17`` emits ``0xD0`` / ``R0`` = 16 extra repeats).
    :param transpose: Optional sticky semitone transpose command (``-16..+14``;
        emits ``0xE0..0xFE`` immediately before this entry), or ``None`` to
        leave the channel's running transpose unchanged.
    :param repeat_before_transpose: When both ``repeat > 1`` and ``transpose``
        are present, emit the repeat byte before the transpose byte (preserving
        real-world GoatTracker 2 modifier order).
    """

    pattern: int = 0
    repeat: int = 1
    transpose: int | None = None
    repeat_before_transpose: bool = False

    def __post_init__(self) -> None:
        self.pattern = validate_int(self.pattern, min_value=0, max_value=MAX_GT_PATTERNS - 1, name="pattern")
        self.repeat = validate_int(self.repeat, min_value=1, max_value=17, name="repeat")
        if self.transpose is not None:
            self.transpose = validate_int(self.transpose, min_value=-16, max_value=14, name="transpose")
        if not isinstance(self.repeat_before_transpose, bool):
            raise TypeError(
                f"Expected bool for repeat_before_transpose, got {type(self.repeat_before_transpose).__name__}."
            )

    def copy(self) -> GoatOrderStep:
        return GoatOrderStep(
            pattern=self.pattern,
            repeat=self.repeat,
            transpose=self.transpose,
            repeat_before_transpose=self.repeat_before_transpose,
        )


@dataclass
class GoatOrderList:
    """Native per-channel GoatTracker 2 order list with repeats, sticky transposes, and loop target.

    :param steps: Ordered list of :class:`GoatOrderStep` entries.
    :param loop_step: Step index (``0..len(steps)``) where playback resumes
        after the final step; ``len(steps)`` encodes a halt/stop marker
        pointing at the ``0xFF`` end byte.
    :param trailing_transpose: Optional sticky transpose byte (``-16..+14``)
        emitted immediately before the ``0xFF`` loop/end marker (used to reset
        sticky transpose before looping).
    :param loop_prefix_skip: Number of leading modifier bytes (``0..2``) skipped
        within ``steps[loop_step]`` when ``loop_offset`` lands mid-group (e.g.,
        jumping past an initial transpose onto the pattern byte itself).
    """

    steps: list[GoatOrderStep] = field(default_factory=lambda: [GoatOrderStep(0)])
    loop_step: int = 0
    trailing_transpose: int | None = None
    loop_prefix_skip: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.steps, list):
            raise TypeError(f"Expected list for steps, got {type(self.steps).__name__}.")
        for idx, step in enumerate(self.steps):
            if not isinstance(step, GoatOrderStep):
                raise TypeError(f"Expected GoatOrderStep at steps[{idx}], got {type(step).__name__}.")
        self.loop_step = validate_int(self.loop_step, min_value=0, max_value=len(self.steps), name="loop_step")
        if self.trailing_transpose is not None:
            self.trailing_transpose = validate_int(
                self.trailing_transpose, min_value=-16, max_value=14, name="trailing_transpose"
            )
        self.loop_prefix_skip = validate_int(self.loop_prefix_skip, min_value=0, max_value=2, name="loop_prefix_skip")

    @property
    def halts(self) -> bool:
        """Return ``True`` when the order list halts at the end instead of looping."""
        return self.loop_step >= len(self.steps)

    def copy(self) -> GoatOrderList:
        return GoatOrderList(
            steps=[s.copy() for s in self.steps],
            loop_step=self.loop_step,
            trailing_transpose=self.trailing_transpose,
            loop_prefix_skip=self.loop_prefix_skip,
        )
