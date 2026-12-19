"""SID Factory II (.sf2) native driver descriptors, tables, instruments, order lists, and auxiliary data."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import ClassVar

from ..._validation import validate_int

__all__ = [
    "DEFAULT_SF2_NTSC_HZ",
    "DEFAULT_SF2_PAL_HZ",
    "DEFAULT_SF2_SEQUENCE_ROWS",
    "MAX_SF2_COMMANDS",
    "MAX_SF2_INSTRUMENTS",
    "MAX_SF2_ORDERLIST_BYTES",
    "MAX_SF2_SEQUENCES",
    "MAX_SF2_SEQUENCE_EVENTS",
    "SF2_AUX_PTR_ADDR",
    "SF2_LAYOUT_COLUMN_MAJOR",
    "SF2_LAYOUT_ROW_MAJOR",
    "SF2_MAGIC",
    "SF2_REGION_NTSC",
    "SF2_REGION_PAL",
    "SF2_SID_6581",
    "SF2_SID_8580",
    "SF2_TABLE_COMMANDS",
    "SF2_TABLE_GENERIC",
    "SF2_TABLE_INSTRUMENTS",
    "SF2AuxiliaryData",
    "SF2DriverCommon",
    "SF2DriverDescriptor",
    "SF2Instrument",
    "SF2MusicData",
    "SF2OrderList",
    "SF2OrderStep",
    "SF2Table",
    "SF2TableDefinition",
]

SF2_MAGIC = 0x1337
SF2_AUX_PTR_ADDR = 0x0FFB

DEFAULT_SF2_PAL_HZ = 50.0
DEFAULT_SF2_NTSC_HZ = 60.0
DEFAULT_SF2_SEQUENCE_ROWS = 32

MAX_SF2_SEQUENCES = 128
MAX_SF2_INSTRUMENTS = 32
MAX_SF2_COMMANDS = 64
MAX_SF2_ORDERLIST_BYTES = 256
MAX_SF2_SEQUENCE_EVENTS = 1024

SF2_TABLE_GENERIC = 0x00
SF2_TABLE_INSTRUMENTS = 0x80
SF2_TABLE_COMMANDS = 0x81

SF2_LAYOUT_ROW_MAJOR = 0
SF2_LAYOUT_COLUMN_MAJOR = 1

SF2_SID_6581 = 0
SF2_SID_8580 = 1

SF2_REGION_PAL = 0
SF2_REGION_NTSC = 1


@dataclass(slots=True)
class SF2DriverDescriptor:
    """Header block 1 (``ID_Descriptor``) describing the embedded 6502 C64 driver."""

    driver_type: int = 0
    driver_size: int = 0
    driver_name: str = "Driver 11.00 - The Standard"
    driver_code_top: int = 0x1000
    driver_code_size: int = 0
    version_major: int = 11
    version_minor: int = 0
    version_revision: int = 0

    @property
    def version_tuple(self) -> tuple[int, int, int]:
        """Driver semantic version triple ``(major, minor, revision)``."""
        return (self.version_major, self.version_minor, self.version_revision)

    def copy(self) -> SF2DriverDescriptor:
        return SF2DriverDescriptor(
            driver_type=self.driver_type,
            driver_size=self.driver_size,
            driver_name=self.driver_name,
            driver_code_top=self.driver_code_top,
            driver_code_size=self.driver_code_size,
            version_major=self.version_major,
            version_minor=self.version_minor,
            version_revision=self.version_revision,
        )


@dataclass(slots=True)
class SF2DriverCommon:
    """Header block 2 (``ID_DriverCommon``) entry points and runtime state addresses."""

    init_address: int = 0x1000
    stop_address: int = 0x1003
    update_address: int = 0x1006
    sid_channel_offset_address: int = 0
    driver_state_address: int = 0
    tick_counter_address: int = 0
    order_list_index_address: int = 0
    sequence_index_address: int = 0
    sequence_in_use_address: int = 0
    current_sequence_address: int = 0
    current_transpose_address: int = 0
    current_sequence_event_duration_address: int = 0
    next_instrument_address: int = 0
    next_command_address: int = 0
    next_note_address: int = 0
    next_note_is_tied_address: int = 0
    tempo_counter_address: int = 0
    trigger_sync_address: int = 0
    note_event_trigger_sync_value: int = 0
    reserved_byte: int = 0
    reserved_word: int = 0

    def copy(self) -> SF2DriverCommon:
        return SF2DriverCommon(
            init_address=self.init_address,
            stop_address=self.stop_address,
            update_address=self.update_address,
            sid_channel_offset_address=self.sid_channel_offset_address,
            driver_state_address=self.driver_state_address,
            tick_counter_address=self.tick_counter_address,
            order_list_index_address=self.order_list_index_address,
            sequence_index_address=self.sequence_index_address,
            sequence_in_use_address=self.sequence_in_use_address,
            current_sequence_address=self.current_sequence_address,
            current_transpose_address=self.current_transpose_address,
            current_sequence_event_duration_address=self.current_sequence_event_duration_address,
            next_instrument_address=self.next_instrument_address,
            next_command_address=self.next_command_address,
            next_note_address=self.next_note_address,
            next_note_is_tied_address=self.next_note_is_tied_address,
            tempo_counter_address=self.tempo_counter_address,
            trigger_sync_address=self.trigger_sync_address,
            note_event_trigger_sync_value=self.note_event_trigger_sync_value,
            reserved_byte=self.reserved_byte,
            reserved_word=self.reserved_word,
        )


@dataclass(slots=True)
class SF2MusicData:
    """Header block 5 (``ID_MusicData``) defining order list and sequence memory geometry."""

    _DIFF_SKIP: ClassVar[frozenset[str]] = frozenset({"sequence00_address"})

    track_count: int = 3
    track_order_list_ptrs_lo: int = 0
    track_order_list_ptrs_hi: int = 0
    sequence_count: int = 128
    sequence_ptrs_lo: int = 0
    sequence_ptrs_hi: int = 0
    order_list_size: int = 0x0100
    order_list_track1_address: int = 0
    sequence_size: int = 0x0100
    sequence00_address: int = 0
    # Header emulation addresses used when reallocating multi-song order lists
    addr_of_seq_ptrs_lo: int = 0
    addr_of_seq_ptrs_hi: int = 0
    addr_of_ol_track1: int = 0
    addr_of_seq00: int = 0

    def copy(self) -> SF2MusicData:
        return SF2MusicData(
            track_count=self.track_count,
            track_order_list_ptrs_lo=self.track_order_list_ptrs_lo,
            track_order_list_ptrs_hi=self.track_order_list_ptrs_hi,
            sequence_count=self.sequence_count,
            sequence_ptrs_lo=self.sequence_ptrs_lo,
            sequence_ptrs_hi=self.sequence_ptrs_hi,
            order_list_size=self.order_list_size,
            order_list_track1_address=self.order_list_track1_address,
            sequence_size=self.sequence_size,
            sequence00_address=self.sequence00_address,
            addr_of_seq_ptrs_lo=self.addr_of_seq_ptrs_lo,
            addr_of_seq_ptrs_hi=self.addr_of_seq_ptrs_hi,
            addr_of_ol_track1=self.addr_of_ol_track1,
            addr_of_seq00=self.addr_of_seq00,
        )


@dataclass(slots=True)
class SF2TableDefinition:
    """One driver-defined table descriptor from header block 3 (``ID_DriverTables``)."""

    table_type: int
    table_id: int
    text_field_size: int
    name: str
    data_layout: int
    properties: int
    insert_delete_rule_id: int
    enter_action_rule_id: int
    color_rule_id: int
    address: int
    column_count: int
    row_count: int
    visible_row_count: int = 0

    @property
    def is_column_major(self) -> bool:
        """True when table data is stored column-major in C64 memory."""
        return self.data_layout == SF2_LAYOUT_COLUMN_MAJOR

    @property
    def is_instruments(self) -> bool:
        """True when this table is the driver's instrument table (type ``0x80``)."""
        return self.table_type == SF2_TABLE_INSTRUMENTS

    @property
    def is_commands(self) -> bool:
        """True when this table is the driver's command table (type ``0x81``)."""
        return self.table_type == SF2_TABLE_COMMANDS

    def copy(self) -> SF2TableDefinition:
        return SF2TableDefinition(
            table_type=self.table_type,
            table_id=self.table_id,
            text_field_size=self.text_field_size,
            name=self.name,
            data_layout=self.data_layout,
            properties=self.properties,
            insert_delete_rule_id=self.insert_delete_rule_id,
            enter_action_rule_id=self.enter_action_rule_id,
            color_rule_id=self.color_rule_id,
            address=self.address,
            column_count=self.column_count,
            row_count=self.row_count,
            visible_row_count=self.visible_row_count,
        )


@dataclass
class SF2Table:
    """Decoded 2D byte table (``row_count x column_count``) backed by an SF2 driver definition."""

    definition: SF2TableDefinition
    rows: list[list[int]] = field(default_factory=list)
    row_texts: list[str] = field(default_factory=list)
    _on_change: Callable[[], None] | None = field(default=None, repr=False, compare=False)

    @property
    def name(self) -> str:
        return self.definition.name

    @property
    def table_id(self) -> int:
        return self.definition.table_id

    @property
    def row_count(self) -> int:
        return self.definition.row_count

    @property
    def column_count(self) -> int:
        return self.definition.column_count

    def get_row(self, index: int) -> list[int]:
        """Return a copy of row ``index`` (``0 .. row_count - 1``)."""
        idx = validate_int(index, min_value=0, max_value=len(self.rows) - 1, name="index")
        return list(self.rows[idx])

    def set_row(self, index: int, values: list[int] | tuple[int, ...]) -> None:
        """Overwrite row ``index`` with ``column_count`` byte values (``0..255``)."""
        idx = validate_int(index, min_value=0, max_value=len(self.rows) - 1, name="index")
        if len(values) != self.definition.column_count:
            raise ValueError(
                f"Table {self.definition.name!r} expects {self.definition.column_count} columns, got {len(values)}."
            )
        validated = [validate_int(v, min_value=0, max_value=255, name="value") for v in values]
        if len(self.rows[idx]) == len(validated):
            self.rows[idx][:] = validated
        else:
            self.rows[idx] = validated
        if self._on_change is not None:
            self._on_change()

    def get_text(self, index: int) -> str:
        """Return the optional editor description string for row ``index``."""
        if 0 <= index < len(self.row_texts):
            return self.row_texts[index]
        return ""

    def set_text(self, index: int, text: str) -> None:
        """Set the optional editor description string for row ``index``."""
        idx = validate_int(index, min_value=0, max_value=max(0, self.definition.row_count - 1), name="index")
        if not isinstance(text, str):
            raise TypeError(f"Expected str for table text, got {type(text).__name__}.")
        if idx >= len(self.row_texts):
            self.row_texts.extend([""] * (idx - len(self.row_texts) + 1))
        self.row_texts[idx] = text
        if self._on_change is not None:
            self._on_change()

    def copy(self) -> SF2Table:
        return SF2Table(
            definition=self.definition.copy(),
            rows=[row[:] for row in self.rows],
            row_texts=self.row_texts[:],
        )

    def __deepcopy__(self, memo: dict[int, object]) -> SF2Table:
        clone = self.copy()
        memo[id(self)] = clone
        return clone

    def __getstate__(self) -> dict[str, object]:
        state = dict(self.__dict__)
        state["_on_change"] = None
        return state

    def __setstate__(self, state: dict[str, object]) -> None:
        self.__dict__.update(state)
        self._on_change = None


@dataclass
class SF2Instrument:
    """Driver-native SID Factory II instrument row (variable width per driver, e.g. 4..7 bytes)."""

    raw_bytes: list[int] = field(default_factory=lambda: [0x00, 0xF0, 0x80, 0x00, 0x00, 0x00])
    name: str = ""

    @property
    def ad(self) -> int:
        """SID Attack/Decay byte (byte 0, ``0x00..0xFF``)."""
        return self.raw_bytes[0] if len(self.raw_bytes) > 0 else 0

    @ad.setter
    def ad(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=255, name="ad")
        if len(self.raw_bytes) > 0:
            self.raw_bytes[0] = v

    @property
    def sr(self) -> int:
        """SID Sustain/Release byte (byte 1, ``0x00..0xFF``)."""
        return self.raw_bytes[1] if len(self.raw_bytes) > 1 else 0

    @sr.setter
    def sr(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=255, name="sr")
        if len(self.raw_bytes) > 1:
            self.raw_bytes[1] = v

    @property
    def attack(self) -> int:
        return (self.ad >> 4) & 0x0F

    @property
    def decay(self) -> int:
        return self.ad & 0x0F

    @property
    def sustain(self) -> int:
        return (self.sr >> 4) & 0x0F

    @property
    def release(self) -> int:
        return self.sr & 0x0F

    @property
    def flags(self) -> int:
        """Driver flags/control byte (byte 2, e.g. hard restart / filter flags on Driver 11/14)."""
        return self.raw_bytes[2] if len(self.raw_bytes) > 2 else 0

    @flags.setter
    def flags(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=255, name="flags")
        if len(self.raw_bytes) > 2:
            self.raw_bytes[2] = v

    @property
    def filter_ptr(self) -> int:
        """Filter table index (byte 3 on Driver 11/14)."""
        return self.raw_bytes[3] if len(self.raw_bytes) > 3 else 0

    @filter_ptr.setter
    def filter_ptr(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=255, name="filter_ptr")
        if len(self.raw_bytes) > 3:
            self.raw_bytes[3] = v

    @property
    def pulse_ptr(self) -> int:
        """Pulse table index (byte 4 on Driver 11/14)."""
        return self.raw_bytes[4] if len(self.raw_bytes) > 4 else 0

    @pulse_ptr.setter
    def pulse_ptr(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=255, name="pulse_ptr")
        if len(self.raw_bytes) > 4:
            self.raw_bytes[4] = v

    @property
    def wave_ptr(self) -> int:
        """Wave table index (byte 5 on Driver 11/14, byte 4 on Driver 15/16)."""
        return self.raw_bytes[-1] if len(self.raw_bytes) >= 5 else 0

    @wave_ptr.setter
    def wave_ptr(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=255, name="wave_ptr")
        if len(self.raw_bytes) >= 5:
            self.raw_bytes[-1] = v

    def is_empty(self) -> bool:
        """Return True when all instrument parameter bytes are zero and name is blank."""
        return not any(self.raw_bytes) and not self.name

    def copy(self) -> SF2Instrument:
        return SF2Instrument(raw_bytes=self.raw_bytes[:], name=self.name)


@dataclass(slots=True)
class SF2OrderStep:
    """Single entry in one SID Factory II channel order list."""

    sequence: int = 0
    transpose: int = 0

    def __post_init__(self) -> None:
        self.sequence = validate_int(self.sequence, min_value=0, max_value=MAX_SF2_SEQUENCES - 1, name="sequence")
        self.transpose = validate_int(self.transpose, min_value=-32, max_value=93, name="transpose")

    def copy(self) -> SF2OrderStep:
        return SF2OrderStep(sequence=self.sequence, transpose=self.transpose)


@dataclass
class SF2OrderList:
    """Per-channel order list of sequence references, transpositions, and loop/stop terminator."""

    steps: list[SF2OrderStep] = field(default_factory=list)
    loop_step: int | None = 0  # None => 0xFE (stop/end); int => 0xFF (loop to steps[loop_step])

    def copy(self) -> SF2OrderList:
        return SF2OrderList(
            steps=[s.copy() for s in self.steps],
            loop_step=self.loop_step,
        )


@dataclass
class SF2AuxiliaryData:
    """Editor auxiliary metadata stored at the tail of an ``.sf2`` PRG file."""

    _DIFF_SKIP: ClassVar[frozenset[str]] = frozenset({
        "has_aux",
        "has_songs_block",
        "has_table_text_block",
        "hw_version",
        "songs_version",
        "table_text_version",
        "region",
        "sid_model",
        "song_names",
        "table_texts",
    })

    has_aux: bool = False
    sid_model: int = SF2_SID_8580
    region: int = SF2_REGION_PAL
    pan_layout: int = 0
    pan_mode: int = 0
    single_sid_pan: int = 0
    hw_version: int = 1
    song_names: list[str] = field(default_factory=lambda: [""])
    selected_song: int = 0
    songs_version: int = 2
    has_songs_block: bool = False
    table_texts: dict[int, list[list[str]]] = field(default_factory=dict)
    table_text_version: int = 1
    has_table_text_block: bool = False
    # Raw pass-through chunks (type_id, version, payload_bytes) preserving exact block order & non-music editor prefs
    _raw_blocks: list[tuple[int, int, bytes]] = field(default_factory=list, repr=False, compare=False)

    def copy(self) -> SF2AuxiliaryData:
        return SF2AuxiliaryData(
            has_aux=self.has_aux,
            sid_model=self.sid_model,
            region=self.region,
            pan_layout=self.pan_layout,
            pan_mode=self.pan_mode,
            single_sid_pan=self.single_sid_pan,
            hw_version=self.hw_version,
            song_names=self.song_names[:],
            selected_song=self.selected_song,
            songs_version=self.songs_version,
            has_songs_block=self.has_songs_block,
            table_texts={
                tid: [layer[:] for layer in layers] for tid, layers in self.table_texts.items()
            },
            table_text_version=self.table_text_version,
            has_table_text_block=self.has_table_text_block,
            _raw_blocks=list(self._raw_blocks),
        )
