"""Reality AdLib Tracker (``.rad``) DOS OPL2/OPL3 synthesis and riff structures."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..._validation import validate_bool, validate_int
from ...effects import Effect
from ...types import Cell

__all__ = [
    "RADInstrument",
    "RADOPLOperator",
    "RADRiff",
    "RAD_ALG_2OP_ADD",
    "RAD_ALG_2OP_FM",
    "RAD_ALG_4OP_ADD_ADD",
    "RAD_ALG_4OP_ADD_FM",
    "RAD_ALG_4OP_ALL_ADD",
    "RAD_ALG_4OP_FM_ADD",
    "RAD_ALG_4OP_FM_FM",
    "RAD_ALG_MIDI",
    "RAD_CHANNEL_NAMES",
    "RAD_DEFAULT_HZ",
    "RAD_DEFAULT_SPEED",
    "RAD_MAGIC",
    "RAD_MAX_BPM",
    "RAD_MAX_INSTRUMENTS",
    "RAD_MAX_INSTRUMENTS_V1",
    "RAD_MAX_ORDERS",
    "RAD_MAX_PATTERNS",
    "RAD_MAX_PATTERNS_V1",
    "RAD_MAX_RIFF_TRACKS",
    "RAD_MIN_BPM",
    "RAD_N_CHANNELS",
    "RAD_PATTERN_ROWS",
    "RAD_SLOW_TIMER_HZ",
    "RAD_VERSION_10",
    "RAD_VERSION_21",
    "validate_rad_effect",
]

RAD_MAGIC = b"RAD by REALiTY!!"
RAD_VERSION_10 = 0x10
RAD_VERSION_21 = 0x21

RAD_N_CHANNELS = 9
RAD_PATTERN_ROWS = 64
RAD_MAX_ORDERS = 128
RAD_MAX_PATTERNS = 100
RAD_MAX_PATTERNS_V1 = 32
RAD_MAX_INSTRUMENTS = 127
RAD_MAX_INSTRUMENTS_V1 = 31
RAD_MAX_RIFF_TRACKS = 10
RAD_DEFAULT_SPEED = 6
RAD_DEFAULT_HZ = 50.0
RAD_SLOW_TIMER_HZ = 18.2
RAD_MIN_BPM = 46
RAD_MAX_BPM = 300

RAD_ALG_2OP_FM = 0
RAD_ALG_2OP_ADD = 1
RAD_ALG_4OP_FM_FM = 2
RAD_ALG_4OP_FM_ADD = 3
RAD_ALG_4OP_ADD_FM = 4
RAD_ALG_4OP_ADD_ADD = 5
RAD_ALG_4OP_ALL_ADD = 6
RAD_ALG_MIDI = 7

RAD_CHANNEL_NAMES: tuple[str, ...] = (
    "OPL1", "OPL2", "OPL3", "OPL4", "OPL5", "OPL6", "OPL7", "OPL8", "OPL9",
)


@dataclass
class RADOPLOperator:
    """One OPL2/OPL3 operator register set stored inside a :class:`RADInstrument`.

    Fields store raw OPL register bytes ``reg_20`` (AM/VIB/EGT/KSR/MULT),
    ``reg_40`` (KSL/TL, default ``0x3F`` silent), ``reg_60`` (AR/DR),
    ``reg_80`` (SL/RR), and ``reg_e0`` (OPL3 waveform select ``0..7``).
    """

    reg_20: int = 0
    reg_40: int = 0x3F
    reg_60: int = 0
    reg_80: int = 0xF0
    reg_e0: int = 0

    def __post_init__(self) -> None:
        self.reg_20 = validate_int(self.reg_20, min_value=0, max_value=255, name="reg_20")
        self.reg_40 = validate_int(self.reg_40, min_value=0, max_value=255, name="reg_40")
        self.reg_60 = validate_int(self.reg_60, min_value=0, max_value=255, name="reg_60")
        self.reg_80 = validate_int(self.reg_80, min_value=0, max_value=255, name="reg_80")
        self.reg_e0 = validate_int(self.reg_e0, min_value=0, max_value=255, name="reg_e0")

    @property
    def mult(self) -> int:
        """Frequency multiplier nibble (``reg_20 & 0x0F``)."""
        return self.reg_20 & 0x0F

    @property
    def tl(self) -> int:
        """Total attenuation level (``reg_40 & 0x3F``, where ``0`` is loudest and ``63`` is silent)."""
        return self.reg_40 & 0x3F

    @property
    def ar(self) -> int:
        """Attack rate (``reg_60 >> 4``)."""
        return (self.reg_60 >> 4) & 0x0F

    @property
    def dr(self) -> int:
        """Decay rate (``reg_60 & 0x0F``)."""
        return self.reg_60 & 0x0F

    @property
    def sl(self) -> int:
        """Sustain level (``reg_80 >> 4``)."""
        return (self.reg_80 >> 4) & 0x0F

    @property
    def rr(self) -> int:
        """Release rate (``reg_80 & 0x0F``)."""
        return self.reg_80 & 0x0F

    @property
    def waveform(self) -> int:
        """OPL waveform select (``reg_e0 & 0x07``)."""
        return self.reg_e0 & 0x07


@dataclass
class RADRiff:
    """Sparse 64-row RAD v2.1 riff pattern (attached to a channel riff slot or an instrument).

    ``cells`` maps ``(row, col)`` (``row`` in ``0..63``) to :class:`~pulseroll.types.Cell`,
    and ``retrigger_cells`` records coordinates whose RAD v2.1 note byte carries bit 7
    (``0x80``) to retrigger the channel's last instrument.
    """

    cells: dict[tuple[int, int], Cell] = field(default_factory=dict)
    retrigger_cells: set[tuple[int, int]] = field(default_factory=set)

    def __post_init__(self) -> None:
        if not isinstance(self.cells, dict):
            raise TypeError(f"Expected dict for cells, got {type(self.cells).__name__}.")
        cleaned: dict[tuple[int, int], Cell] = {}
        for key, cell in self.cells.items():
            if not isinstance(key, tuple) or len(key) != 2:
                raise ValueError(f"Invalid riff cell coordinate {key!r}; expected (row, col).")
            row = validate_int(key[0], min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="row")
            col = validate_int(key[1], min_value=0, max_value=15, name="col")
            if not isinstance(cell, Cell):
                raise TypeError(f"Expected Cell at riff[{row}, {col}], got {type(cell).__name__}.")
            cleaned[(row, col)] = cell
        self.cells = cleaned

        if not isinstance(self.retrigger_cells, set):
            raise TypeError(f"Expected set for retrigger_cells, got {type(self.retrigger_cells).__name__}.")
        cleaned_rt: set[tuple[int, int]] = set()
        for key in self.retrigger_cells:
            if not isinstance(key, tuple) or len(key) != 2:
                raise ValueError(f"Invalid retrigger coordinate {key!r}; expected (row, col).")
            row = validate_int(key[0], min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="row")
            col = validate_int(key[1], min_value=0, max_value=15, name="col")
            cleaned_rt.add((row, col))
        self.retrigger_cells = cleaned_rt

    def get_cell(self, row: int, col: int = 0) -> Cell:
        """Return the :class:`Cell` at ``(row, col)``, or an empty cell if absent."""
        r = validate_int(row, min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="row")
        c = validate_int(col, min_value=0, max_value=15, name="col")
        cell = self.cells.get((r, c))
        return Cell() if cell is None else cell.copy()

    def set_cell(self, row: int, col: int, cell: Cell, *, retrigger: bool = False) -> None:
        """Store or clear a :class:`Cell` at ``(row, col)``."""
        r = validate_int(row, min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="row")
        c = validate_int(col, min_value=0, max_value=15, name="col")
        retrig = validate_bool(retrigger, name="retrigger")
        if not isinstance(cell, Cell):
            raise TypeError(f"Expected Cell, got {type(cell).__name__}.")
        if cell.is_empty():
            if retrig:
                raise ValueError("Cannot set retrigger=True on an empty RADRiff cell.")
            self.cells.pop((r, c), None)
            self.retrigger_cells.discard((r, c))
        else:
            if retrig and (not cell.note or cell.note == "off" or cell.instrument is not None):
                raise ValueError("RAD retrigger=True requires a pitch note (not 'off') and instrument=None.")
            self.cells[(r, c)] = cell.copy()
            if retrig:
                self.retrigger_cells.add((r, c))
            else:
                self.retrigger_cells.discard((r, c))

    def clear_cell(self, row: int, col: int = 0) -> None:
        """Clear the cell and any retrigger flag at ``(row, col)``."""
        r = validate_int(row, min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="row")
        c = validate_int(col, min_value=0, max_value=15, name="col")
        self.cells.pop((r, c), None)
        self.retrigger_cells.discard((r, c))

    def is_empty(self) -> bool:
        """Return True when the riff contains no non-empty cells."""
        return not any(not cell.is_empty() for cell in self.cells.values())


@dataclass
class RADInstrument:
    """Honest format-native Reality AdLib Tracker OPL2/OPL3 or MIDI instrument (slots ``1..127``).

    Slot ``index`` is 1-based (``1..127``, referenced 0-based as ``index - 1`` in
    pattern cells). Supports 2-op OPL2 algorithms (``0..1``), 4-op OPL3 algorithms
    (``2..6``), MIDI instruments (``7``, storing raw 6-byte ``midi_data``),
    stereo ``panning``, dual ``feedback``, ``detune``, ``riff_speed``, ``volume``,
    four :class:`RADOPLOperator` register blocks, and an optional attached
    v2.1 instrument :class:`RADRiff`.
    """

    index: int = 1
    name: str = ""
    algorithm: int = RAD_ALG_2OP_FM
    panning: tuple[int, int] = (0, 0)
    feedback: tuple[int, int] = (0, 0)
    detune: int = 0
    riff_speed: int = 0
    volume: int = 64
    operators: list[RADOPLOperator] = field(
        default_factory=lambda: [RADOPLOperator() for _ in range(4)]
    )
    midi_data: bytes = b"\x00\x00\x00\x00\x00\x00"
    riff: RADRiff | None = None

    def __post_init__(self) -> None:
        self.index = validate_int(self.index, min_value=1, max_value=RAD_MAX_INSTRUMENTS, name="index")
        if not isinstance(self.name, str):
            raise TypeError(f"Expected str for name, got {type(self.name).__name__}.")
        self.algorithm = validate_int(self.algorithm, min_value=0, max_value=7, name="algorithm")
        if not isinstance(self.panning, (tuple, list)) or len(self.panning) != 2:
            raise ValueError("panning must be a 2-tuple of ints (0..3).")
        self.panning = (
            validate_int(self.panning[0], min_value=0, max_value=3, name="panning[0]"),
            validate_int(self.panning[1], min_value=0, max_value=3, name="panning[1]"),
        )
        if not isinstance(self.feedback, (tuple, list)) or len(self.feedback) != 2:
            raise ValueError("feedback must be a 2-tuple of ints (0..15).")
        self.feedback = (
            validate_int(self.feedback[0], min_value=0, max_value=15, name="feedback[0]"),
            validate_int(self.feedback[1], min_value=0, max_value=15, name="feedback[1]"),
        )
        self.detune = validate_int(self.detune, min_value=0, max_value=15, name="detune")
        self.riff_speed = validate_int(self.riff_speed, min_value=0, max_value=15, name="riff_speed")
        self.volume = validate_int(self.volume, min_value=0, max_value=64, name="volume")
        if not isinstance(self.operators, list) or len(self.operators) != 4:
            raise ValueError("RADInstrument requires exactly 4 RADOPLOperator entries.")
        for i, op in enumerate(self.operators):
            if not isinstance(op, RADOPLOperator):
                raise TypeError(f"Expected RADOPLOperator at operators[{i}], got {type(op).__name__}.")
        if not isinstance(self.midi_data, bytes) or len(self.midi_data) != 6:
            raise ValueError("midi_data must be a 6-byte bytes object.")
        if self.algorithm == RAD_ALG_MIDI and (self.midi_data[1] >> 4) != 0:
            raise ValueError(f"Unsupported RAD MIDI instrument version {self.midi_data[1] >> 4}.")
        if self.riff is not None and not isinstance(self.riff, RADRiff):
            raise TypeError(f"Expected RADRiff or None for riff, got {type(self.riff).__name__}.")

    @property
    def is_midi(self) -> bool:
        """Return True if this instrument uses MIDI output (``algorithm == 7``)."""
        return self.algorithm == RAD_ALG_MIDI

    @property
    def is_4op(self) -> bool:
        """Return True if this instrument uses an OPL3 4-operator algorithm (``2..6``)."""
        return 2 <= self.algorithm <= 6


def validate_rad_effect(effect: Effect) -> tuple[int, int]:
    """Validate and convert an :class:`Effect` into RAD ``(cmd_int, param)`` bytes."""
    from .effects import rad_effect_int_from_code

    if not isinstance(effect.code, str):
        raise TypeError(f"Expected str for effect.code, got {type(effect.code).__name__}.")
    cmd = rad_effect_int_from_code(effect.code)
    if effect.param is None:
        raise ValueError(f"RAD effect {effect.code.upper()!r} requires a decimal parameter (0..99).")
    param = validate_int(effect.param, min_value=0, max_value=99, name="effect.param")
    return cmd, param
