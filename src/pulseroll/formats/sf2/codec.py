"""SID Factory II (.sf2) C64 PRG binary parser, serializer, and minimal driver builder."""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..._validation import note_to_semitone, semitone_to_note, validate_int
from ...effects import Effect
from ...errors import FormatError
from ...probe import ProbeResult
from ...types import Cell, Track
from .instruments import (
    DEFAULT_SF2_SEQUENCE_ROWS,
    MAX_SF2_COMMANDS,
    MAX_SF2_INSTRUMENTS,
    MAX_SF2_ORDERLIST_BYTES,
    MAX_SF2_SEQUENCE_EVENTS,
    MAX_SF2_SEQUENCES,
    SF2_LAYOUT_COLUMN_MAJOR,
    SF2_MAGIC,
    SF2_REGION_NTSC,
    SF2_REGION_PAL,
    SF2_SID_6581,
    SF2_SID_8580,
    SF2_TABLE_COMMANDS,
    SF2_TABLE_GENERIC,
    SF2_TABLE_INSTRUMENTS,
    SF2AuxiliaryData,
    SF2DriverCommon,
    SF2DriverDescriptor,
    SF2Instrument,
    SF2MusicData,
    SF2OrderList,
    SF2OrderStep,
    SF2Table,
    SF2TableDefinition,
)

if TYPE_CHECKING:
    from .song import SF2Song

__all__ = [
    "build_minimal_sf2_image",
    "decode_screencode",
    "encode_screencode",
    "is_damaged_sf2",
    "is_valid_sf2",
    "pack_orderlist",
    "pack_sequence",
    "parse_sf2_bytes",
    "probe_sf2",
    "serialize_sf2",
    "unpack_orderlist",
    "unpack_sequence",
]

_ID_DESCRIPTOR = 1
_ID_DRIVER_COMMON = 2
_ID_DRIVER_TABLES = 3
_ID_INSTRUMENT_DESCRIPTOR = 4
_ID_MUSIC_DATA = 5
_ID_END = 0xFF

_AUX_END = 0
_AUX_EDITING_PREFS = 1
_AUX_HARDWARE_PREFS = 2
_AUX_PLAY_MARKERS = 3
_AUX_TABLE_TEXT = 4
_AUX_SONGS = 5

_STANDARD_IRQ_STUB = bytes(
    [
        0xA9, 0x00, 0x20, 0x00, 0x10, 0x78, 0xA2, 0x00,
        0x8E, 0x0E, 0xDC, 0xE8, 0x8E, 0x1A, 0xD0, 0xA9,
        0x20, 0x8D, 0x14, 0x03, 0xA9, 0xC0, 0x8D, 0x15,
        0x03, 0xA9, 0x32, 0x8D, 0x12, 0xD0, 0x58, 0x60,
        0xA9, 0x1B, 0x8D, 0x11, 0xD0, 0xEA, 0xEA, 0xEA,
        0xEA, 0xEA, 0xEA, 0xEE, 0x20, 0xD0, 0x20, 0x06,
        0x10, 0xCE, 0x20, 0xD0, 0x6E, 0x19, 0xD0, 0x4C,
        0x31, 0xEA,
    ]
)


def decode_screencode(raw: bytes | bytearray) -> str:
    """Decode a C64 screencode byte string (used in SF2 header block names) to ASCII text."""
    out: list[str] = []
    for b in raw:
        if 1 <= b <= 26:
            out.append(chr(b + 0x60))
        elif 0x20 <= b <= 0x7E:
            out.append(chr(b))
        elif b != 0:
            out.append("?")
    return "".join(out)


def encode_screencode(text: str) -> bytes:
    """Encode an ASCII string to C64 screencode bytes for SF2 header blocks."""
    out = bytearray()
    for ch in text:
        code = ord(ch)
        if 0x61 <= code <= 0x7A:  # 'a'..'z'
            out.append(code - 0x60)
        elif 0x20 <= code <= 0x5F:
            out.append(code)
        else:
            out.append(0x20)
    return bytes(out)


def _read_u8(buf: bytes | bytearray, pos: int, end: int, ctx: str) -> tuple[int, int]:
    if pos >= end:
        raise FormatError(f"Truncated SF2 {ctx} at offset 0x{pos:04X}.")
    return buf[pos], pos + 1


def _read_u16(buf: bytes | bytearray, pos: int, end: int, ctx: str) -> tuple[int, int]:
    if pos + 2 > end:
        raise FormatError(f"Truncated SF2 {ctx} at offset 0x{pos:04X}.")
    return buf[pos] | (buf[pos + 1] << 8), pos + 2


def _read_cstr_sc(buf: bytes | bytearray, pos: int, end: int, ctx: str) -> tuple[str, int]:
    nul = buf.find(b"\x00", pos, end)
    if nul < 0:
        raise FormatError(f"Unterminated SF2 string in {ctx} at offset 0x{pos:04X}.")
    return decode_screencode(buf[pos:nul]), nul + 1


def unpack_orderlist(raw: bytes | bytearray) -> SF2OrderList:
    """Unpack one SID Factory II packed order list byte buffer into an :class:`SF2OrderList`."""
    limit = min(len(raw), MAX_SF2_ORDERLIST_BYTES)
    end_marker_idx = -1
    end_marker = 0
    packed_loop_offset = 0

    for i in range(limit):
        val = raw[i]
        if val == 0xFF:
            if i + 1 >= limit:
                raise FormatError("Truncated SF2 order list loop offset after 0xFF marker.")
            end_marker_idx = i
            end_marker = 0xFF
            packed_loop_offset = raw[i + 1]
            break
        if val == 0xFE:
            end_marker_idx = i
            end_marker = 0xFE
            break

    if end_marker_idx < 0:
        raise FormatError("SF2 order list is missing an end (0xFE) or loop (0xFF) terminator.")

    steps: list[SF2OrderStep] = []
    cur_transpose = 0
    unpacked_loop_step = 0

    for i in range(end_marker_idx):
        if i == packed_loop_offset:
            unpacked_loop_step = len(steps)
        val = raw[i]
        if val >= 0x80:
            cur_transpose = (val & 0x7F) - 0x20
        else:
            steps.append(SF2OrderStep(sequence=val, transpose=cur_transpose))

    if end_marker == 0xFF:
        loop_step: int | None = min(unpacked_loop_step, max(0, len(steps) - 1)) if steps else 0
    else:
        loop_step = None
    return SF2OrderList(steps=steps, loop_step=loop_step)


def pack_orderlist(ol: SF2OrderList, *, max_bytes: int = MAX_SF2_ORDERLIST_BYTES) -> bytes:
    """Pack an :class:`SF2OrderList` into SID Factory II wire bytes (ending in ``0xFE`` or ``0xFF <off>``)."""
    cap = min(max_bytes, MAX_SF2_ORDERLIST_BYTES)
    out = bytearray()
    cur_raw_tr = -1
    packed_loop_offset = 0
    loop_idx = ol.loop_step

    if loop_idx is not None:
        if ol.steps and not (0 <= loop_idx < len(ol.steps)):
            raise FormatError(f"SF2 order list loop_step {loop_idx} out of range (0..{len(ol.steps) - 1}).")

    for i, step in enumerate(ol.steps):
        seq = validate_int(step.sequence, min_value=0, max_value=MAX_SF2_SEQUENCES - 1, name="sequence")
        tr = validate_int(step.transpose, min_value=-32, max_value=93, name="transpose")
        raw_tr = 0x80 | ((tr + 0x20) & 0x7F)
        if i == loop_idx or raw_tr != cur_raw_tr:
            if i == loop_idx:
                packed_loop_offset = len(out)
            out.append(raw_tr)
            cur_raw_tr = raw_tr
        out.append(seq)

    if loop_idx is not None:
        if packed_loop_offset > 0xFF:
            raise FormatError("SF2 packed order list loop offset exceeds 255 bytes.")
        out.append(0xFF)
        out.append(packed_loop_offset)
    else:
        out.append(0xFE)

    if len(out) > cap:
        raise FormatError(f"SF2 packed order list size ({len(out)} bytes) exceeds slot capacity ({cap} bytes).")
    return bytes(out)


def _decode_sf2_note_byte(val: int) -> str:
    if 0x01 <= val <= 0x6F:
        return semitone_to_note(val)
    raise FormatError(f"Invalid SF2 note byte 0x{val:02X}.")


def _encode_sf2_note(note: str, *, gate_on: bool) -> tuple[int, bool]:
    if note == "":
        return (0x7E if gate_on else 0x00), gate_on
    low = note.lower()
    if low == "off":
        return 0x00, False
    if low == "keyon":
        return 0x7E, True
    try:
        semi = note_to_semitone(note)
    except ValueError as exc:
        raise FormatError(str(exc)) from exc
    if not (0x01 <= semi <= 0x6F):
        raise FormatError(f"SF2 note {note!r} is outside allowed range C#0..D#9 (0x01..0x6F).")
    return semi, True


def unpack_sequence(raw: bytes | bytearray) -> Track:
    """Unpack one SID Factory II packed sequence stream into a sparse :class:`Track`."""
    limit = min(len(raw), 0x100)
    pos = 0
    duration = 0
    row_idx = 0
    gate_on = False
    cells: dict[int, Cell] = {}
    found_end = False

    while pos < limit:
        val = raw[pos]
        pos += 1
        if val == 0x7F:
            found_end = True
            break

        cmd_idx: int | None = None
        inst_idx: int | None = None
        tie_note = False

        if val >= 0xC0:
            cmd_idx = val & 0x3F
            if pos >= limit:
                raise FormatError("Truncated SF2 sequence after command byte.")
            val = raw[pos]
            pos += 1

        if val >= 0xA0:
            inst_idx = val & 0x1F
            if pos >= limit:
                raise FormatError("Truncated SF2 sequence after instrument byte.")
            val = raw[pos]
            pos += 1

        if val >= 0x80:
            duration = val & 0x0F
            tie_note = (val & 0x10) != 0
            if tie_note:
                inst_idx = None
            if pos >= limit:
                raise FormatError("Truncated SF2 sequence after duration byte.")
            val = raw[pos]
            pos += 1

        if val >= 0x80 or (0x70 <= val <= 0x7D):
            raise FormatError(f"Invalid SF2 sequence event byte 0x{val:02X}.")

        if row_idx + 1 + duration > MAX_SF2_SEQUENCE_EVENTS:
            raise FormatError(f"SF2 sequence exceeds maximum length ({MAX_SF2_SEQUENCE_EVENTS} rows).")

        fxs: list[Effect | None] = []
        if cmd_idx is not None:
            fxs.append(Effect("C", cmd_idx))
        if tie_note:
            fxs.append(Effect("L", 0))

        note_str = ""
        if val == 0x00:
            if gate_on:
                note_str = "off"
                gate_on = False
        elif val == 0x7E:
            if not gate_on:
                note_str = "keyon"
                gate_on = True
        else:
            note_str = _decode_sf2_note_byte(val)
            gate_on = True

        if note_str or inst_idx is not None or fxs:
            cells[row_idx] = Cell(note=note_str, instrument=inst_idx, effects=tuple(fxs))

        row_idx += 1 + duration

    if not found_end:
        raise FormatError("SF2 sequence is missing 0x7F end-of-sequence terminator.")

    n_rows = max(1, row_idx)
    return Track._from_cells(n_rows, cells)


def _sf2_sid_label(sid_model: int) -> str:
    return "MOS 6581" if sid_model == SF2_SID_6581 else "MOS 8580"


def _sf2_system_name(n_channels: int, sid_model: int) -> str:
    sid_str = _sf2_sid_label(sid_model)
    n_sids = max(1, (n_channels + 2) // 3)
    if n_sids == 1:
        return f"Commodore 64 SID ({sid_str})"
    if n_sids == 2:
        return f"Commodore 64 Dual SID ({sid_str})"
    return f"Commodore 64 {n_sids}xSID ({sid_str})"


def _sf2_chips(n_channels: int, sid_model: int) -> list[str]:
    sid_str = _sf2_sid_label(sid_model)
    n_sids = max(1, (n_channels + 2) // 3)
    if n_sids == 1:
        return [sid_str]
    return [f"{sid_str} #{i + 1}" for i in range(n_sids)]


def _validate_sf2_cell(
    instrument: int | None,
    effects: Sequence[Effect | None],
    *,
    error_cls: type[Exception] = ValueError,
) -> tuple[Effect, ...]:
    """Validate and canonicalize SF2 cell effects (``C`` before ``L``; no duplicate ``C``/``L``; no ``inst + L00``)."""
    cmd_fx: Effect | None = None
    tie_fx: Effect | None = None
    for fx in effects:
        if fx is None:
            continue
        code = fx.code.upper()
        if code == "C":
            if cmd_fx is not None:
                raise error_cls("SID Factory II supports at most one command effect ('C') per cell.")
            p = 0 if fx.param is None else fx.param
            if not (0 <= p < MAX_SF2_COMMANDS):
                raise error_cls(f"SF2 command index must be in 0..{MAX_SF2_COMMANDS - 1}, got {p}.")
            cmd_fx = Effect("C", p)
        elif code == "L":
            if tie_fx is not None:
                raise error_cls("SID Factory II supports at most one tie-note effect ('L') per cell.")
            p = 0 if fx.param is None else fx.param
            if p != 0:
                raise error_cls(f"SF2 tie-note effect ('L') parameter must be 0, got {p}.")
            tie_fx = Effect("L", 0)
        else:
            raise error_cls(f"Unsupported SF2 sequence effect code {fx.code!r} (expected 'C' or 'L').")
    if tie_fx is not None and instrument is not None:
        raise error_cls(
            "SID Factory II tie-note ('L00') cannot be combined with an instrument trigger on the same cell."
        )
    out: list[Effect] = []
    if cmd_fx is not None:
        out.append(cmd_fx)
    if tie_fx is not None:
        out.append(tie_fx)
    return tuple(out)


def pack_sequence(track: Track, *, max_bytes: int = 0x100) -> bytes:
    """Pack a :class:`Track` into a canonical SID Factory II sequence byte stream ending with ``0x7F``."""
    cap = min(max_bytes, 0x100)
    n_rows = track.n_rows
    if n_rows < 1 or n_rows > MAX_SF2_SEQUENCE_EVENTS:
        raise FormatError(f"SF2 sequence row count must be in 1..{MAX_SF2_SEQUENCE_EVENTS}, got {n_rows}.")

    # Build unpacked event array (cmd_raw, inst_raw, note_raw) matching SF2's canonical representation.
    events: list[tuple[int, int, int]] = []
    gate_on = False
    for r in range(n_rows):
        c = track._peek_fast(r)
        if c is None:
            raw_note = 0x7E if gate_on else 0x00
            events.append((0x80, 0x80, raw_note))
            continue

        norm_fxs = _validate_sf2_cell(c.instrument, c.effects, error_cls=FormatError)
        raw_cmd = 0x80
        tie_note = False
        for fx in norm_fxs:
            if fx.code == "C":
                assert fx.param is not None
                raw_cmd = 0xC0 | fx.param
            elif fx.code == "L":
                tie_note = True

        if tie_note:
            raw_inst = 0x90
        elif c.instrument is not None:
            if not (0 <= c.instrument < MAX_SF2_INSTRUMENTS):
                raise FormatError(
                    f"SF2 instrument index must be in 0..{MAX_SF2_INSTRUMENTS - 1}, got {c.instrument}."
                )
            raw_inst = 0xA0 | c.instrument
        else:
            raw_inst = 0x80

        raw_note, gate_on = _encode_sf2_note(c.note, gate_on=gate_on)
        events.append((raw_cmd, raw_inst, raw_note))

    out = bytearray()
    last_duration = -1
    i = 0
    while i < n_rows:
        cmd, inst, note = events[i]
        duration = 0
        j = i + 1
        while j < n_rows and duration < 0x0F:
            j_cmd, j_inst, j_note = events[j]
            if j_inst != 0x80 or j_cmd != 0x80:
                break
            if note == 0x00:
                if j_note != 0x00:
                    break
            else:
                if j_note != 0x7E:
                    break
            duration += 1
            j += 1

        is_tie = inst == 0x90
        if cmd != 0x80:
            out.append(cmd)
        if inst >= 0xA0:
            out.append(inst)
        if last_duration != duration or is_tie:
            out.append((duration | 0x80) | (0x10 if is_tie else 0x00))
            last_duration = duration
        out.append(note)
        i += 1 + duration

    out.append(0x7F)
    if len(out) > cap:
        raise FormatError(f"SF2 packed sequence size ({len(out)} bytes) exceeds slot capacity ({cap} bytes).")
    return bytes(out)


def _read_table_data(mem: bytes | bytearray, defn: SF2TableDefinition) -> list[list[int]]:
    rows = defn.row_count
    cols = defn.column_count
    base = defn.address
    total = rows * cols
    if base + total > 0x10000:
        raise FormatError(f"SF2 table {defn.name!r} at 0x{base:04X} ({rows}x{cols}) exceeds 64 KiB RAM.")
    out: list[list[int]] = []
    if defn.is_column_major:
        for r in range(rows):
            out.append([mem[base + c * rows + r] for c in range(cols)])
    else:
        for r in range(rows):
            start = base + r * cols
            out.append(list(mem[start : start + cols]))
    return out


def _write_table_data(mem: bytearray, table: SF2Table) -> None:
    defn = table.definition
    rows = defn.row_count
    cols = defn.column_count
    base = defn.address
    if len(table.rows) != rows:
        raise FormatError(f"SF2 table {defn.name!r} expects {rows} rows, got {len(table.rows)}.")
    if base + rows * cols > 0x10000:
        raise FormatError(f"SF2 table {defn.name!r} exceeds 64 KiB C64 RAM.")
    if defn.is_column_major:
        for r in range(rows):
            row = table.rows[r]
            if len(row) != cols:
                raise FormatError(f"SF2 table {defn.name!r} row {r} expects {cols} columns, got {len(row)}.")
            for c in range(cols):
                mem[base + c * rows + r] = validate_int(row[c], min_value=0, max_value=255, name="table cell")
    else:
        for r in range(rows):
            row = table.rows[r]
            if len(row) != cols:
                raise FormatError(f"SF2 table {defn.name!r} row {r} expects {cols} columns, got {len(row)}.")
            start = base + r * cols
            for c in range(cols):
                mem[start + c] = validate_int(row[c], min_value=0, max_value=255, name="table cell")


def _parse_aux_data(mem: bytes | bytearray, aux_ptr: int, end_addr: int) -> SF2AuxiliaryData:
    aux = SF2AuxiliaryData(has_aux=True)
    pos = aux_ptr
    while True:
        if pos + 5 > end_addr:
            raise FormatError(f"Truncated SF2 auxiliary data header at 0x{pos:04X}.")
        a_type = mem[pos]
        a_ver = mem[pos + 1] | (mem[pos + 2] << 8)
        a_size = mem[pos + 3] | (mem[pos + 4] << 8)
        pos += 5
        if a_type == _AUX_END:
            break
        if pos + a_size > end_addr:
            raise FormatError(
                f"Truncated SF2 auxiliary block type {a_type} (size {a_size}) at 0x{pos:04X}."
            )
        payload = bytes(mem[pos : pos + a_size])
        pos += a_size
        aux._raw_blocks.append((a_type, a_ver, payload))

        if a_type == _AUX_HARDWARE_PREFS:
            aux.hw_version = a_ver
            if len(payload) >= 2:
                aux.sid_model = payload[0]
                aux.region = payload[1]
            if a_ver >= 2 and len(payload) >= 5:
                aux.pan_layout = payload[2] & 0x03
                aux.pan_mode = payload[3] & 0x03
                aux.single_sid_pan = payload[4] if payload[4] <= 2 else 0
        elif a_type == _AUX_SONGS:
            aux.has_songs_block = True
            aux.songs_version = a_ver
            if len(payload) < 2:
                raise FormatError("Truncated SF2 Songs auxiliary block.")
            song_count = max(1, payload[0])
            aux.selected_song = payload[1]
            names: list[str] = []
            if a_ver == 1:
                names = [""] * song_count
            else:
                p = 2
                for _ in range(song_count):
                    if p >= len(payload):
                        raise FormatError("Truncated SF2 song name in Songs auxiliary block.")
                    slen = payload[p]
                    p += 1
                    if p + slen > len(payload):
                        raise FormatError("Truncated SF2 song name string in Songs auxiliary block.")
                    names.append(payload[p : p + slen].decode("latin1"))
                    p += slen
            aux.song_names = names
        elif a_type == _AUX_TABLE_TEXT:
            aux.has_table_text_block = True
            aux.table_text_version = a_ver
            if len(payload) < 1:
                continue
            p = 0
            count = payload[p]
            p += 1
            for _ in range(count):
                if p + 6 > len(payload):
                    raise FormatError("Truncated SF2 TableText auxiliary block.")
                tid = struct.unpack_from("<I", payload, p)[0]
                p += 4
                if a_ver == 1:
                    n_entries = struct.unpack_from("<H", payload, p)[0]
                    p += 2
                    layer: list[str] = []
                    for _ in range(n_entries):
                        if p >= len(payload):
                            raise FormatError("Truncated SF2 TableText v1 string length.")
                        slen = payload[p]
                        p += 1
                        if p + slen > len(payload):
                            raise FormatError("Truncated SF2 TableText v1 string.")
                        layer.append(payload[p : p + slen].decode("latin1"))
                        p += slen
                    aux.table_texts[tid] = [layer]
                elif a_ver == 2:
                    n_layers = struct.unpack_from("<H", payload, p)[0]
                    p += 2
                    layers: list[list[str]] = []
                    for _ in range(n_layers):
                        if p + 2 > len(payload):
                            raise FormatError("Truncated SF2 TableText v2 layer count.")
                        n_entries = struct.unpack_from("<H", payload, p)[0]
                        p += 2
                        layer = []
                        for _ in range(n_entries):
                            if p >= len(payload):
                                raise FormatError("Truncated SF2 TableText v2 string length.")
                            slen = payload[p]
                            p += 1
                            if p + slen > len(payload):
                                raise FormatError("Truncated SF2 TableText v2 string.")
                            layer.append(payload[p : p + slen].decode("latin1"))
                            p += slen
                        layers.append(layer)
                    aux.table_texts[tid] = layers

    return aux


def _encode_aux_str256(text: str) -> bytes:
    raw = text.encode("latin1", errors="replace")[:255]
    return bytes([len(raw)]) + raw


def _serialize_aux_hw(aux: SF2AuxiliaryData) -> tuple[int, bytes]:
    if aux.hw_version >= 2 or aux.pan_layout or aux.pan_mode or aux.single_sid_pan:
        ver = max(2, aux.hw_version)
        data = bytes(
            [
                aux.sid_model & 0xFF,
                aux.region & 0xFF,
                aux.pan_layout & 0x03,
                aux.pan_mode & 0x03,
                aux.single_sid_pan & 0xFF,
            ]
        )
        return ver, data
    return 1, bytes([aux.sid_model & 0xFF, aux.region & 0xFF])


def _serialize_aux_songs(aux: SF2AuxiliaryData) -> tuple[int, bytes]:
    names = list(aux.song_names) if aux.song_names else [""]
    count = min(255, len(names))
    sel = max(0, min(aux.selected_song, count - 1)) & 0xFF
    out = bytearray([count, sel])
    if aux.songs_version == 1 and not any(names[:count]):
        return 1, bytes(out)
    for name in names[:count]:
        out.extend(_encode_aux_str256(name))
    return 2, bytes(out)


def _serialize_aux_table_text(aux: SF2AuxiliaryData) -> tuple[int, bytes]:
    if len(aux.table_texts) > 255:
        raise FormatError(f"SF2 auxiliary table text count ({len(aux.table_texts)}) exceeds 255.")
    ver = aux.table_text_version
    if any(len(layers) > 1 for layers in aux.table_texts.values()):
        ver = 2
    out = bytearray([len(aux.table_texts)])
    for tid, layers in aux.table_texts.items():
        out.extend(struct.pack("<I", tid & 0xFFFFFFFF))
        if ver == 1:
            layer0 = layers[0] if layers else []
            if len(layer0) > 0xFFFF:
                raise FormatError(f"SF2 auxiliary table text row count ({len(layer0)}) exceeds 65535.")
            out.extend(struct.pack("<H", len(layer0)))
            for s in layer0:
                out.extend(_encode_aux_str256(s))
        else:
            if len(layers) > 0xFFFF:
                raise FormatError(f"SF2 auxiliary table text layer count ({len(layers)}) exceeds 65535.")
            out.extend(struct.pack("<H", len(layers)))
            for layer in layers:
                if len(layer) > 0xFFFF:
                    raise FormatError(f"SF2 auxiliary table text row count ({len(layer)}) exceeds 65535.")
                out.extend(struct.pack("<H", len(layer)))
                for s in layer:
                    out.extend(_encode_aux_str256(s))
    return ver, bytes(out)


def _serialize_aux_collection(aux: SF2AuxiliaryData) -> bytes:
    out = bytearray()
    emitted_types: set[int] = set()

    def _emit(t_id: int, ver: int, payload: bytes) -> None:
        if len(payload) > 0xFFFF:
            raise FormatError(
                f"SF2 auxiliary block 0x{t_id:02X} payload ({len(payload)} bytes) exceeds 65535-byte limit."
            )
        out.extend(struct.pack("<BHH", t_id & 0xFF, ver & 0xFFFF, len(payload)))
        out.extend(payload)
        emitted_types.add(t_id)

    for t_id, orig_ver, orig_payload in aux._raw_blocks:
        if t_id == _AUX_HARDWARE_PREFS:
            v, p = _serialize_aux_hw(aux)
            _emit(t_id, v, p)
        elif t_id == _AUX_SONGS:
            v, p = _serialize_aux_songs(aux)
            _emit(t_id, v, p)
        elif t_id == _AUX_TABLE_TEXT:
            v, p = _serialize_aux_table_text(aux)
            _emit(t_id, v, p)
        else:
            _emit(t_id, orig_ver, orig_payload)

    if _AUX_HARDWARE_PREFS not in emitted_types:
        v, p = _serialize_aux_hw(aux)
        _emit(_AUX_HARDWARE_PREFS, v, p)
    if (aux.has_table_text_block or aux.table_texts) and _AUX_TABLE_TEXT not in emitted_types:
        v, p = _serialize_aux_table_text(aux)
        _emit(_AUX_TABLE_TEXT, v, p)
    if (aux.has_songs_block or len(aux.song_names) > 1 or any(aux.song_names)) and _AUX_SONGS not in emitted_types:
        v, p = _serialize_aux_songs(aux)
        _emit(_AUX_SONGS, v, p)

    # End marker
    out.extend(struct.pack("<BHH", _AUX_END, 0, 0))
    return bytes(out)


@dataclass
class _ParsedSF2:
    top_address: int
    end_address: int
    descriptor: SF2DriverDescriptor
    driver_common: SF2DriverCommon
    music_data: SF2MusicData
    tables: list[SF2Table]
    instrument_descriptions: list[str]
    instruments: list[SF2Instrument]
    order_lists: list[list[SF2OrderList]]
    sequences: dict[int, Track]
    auxiliary: SF2AuxiliaryData
    raw_mem: bytearray
    orig_music_end: int
    orig_irq_addr: int
    irq_stub: bytes
    orig_ol_snapshots: dict[tuple[int, int], tuple[SF2OrderList, bytes]] = field(default_factory=dict)
    orig_seq_snapshots: dict[int, tuple[Track, bytes]] = field(default_factory=dict)
    orig_aux_bytes: bytes = b""
    orig_aux_snapshot: SF2AuxiliaryData | None = None
    orig_inst_rows: list[list[int]] = field(default_factory=list)
    orig_inst_names: list[str] = field(default_factory=list)


def parse_sf2_bytes(data: bytes | bytearray | memoryview) -> _ParsedSF2:
    """Parse a SID Factory II (``.sf2``) C64 PRG byte buffer into structured components."""
    raw = bytes(data)
    if len(raw) < 6:
        raise FormatError(f"SF2 file too small ({len(raw)} bytes).")
    if raw[:4] == b"RIFF":
        raise FormatError("Input is a RIFF/SoundFont 2 container, not a SID Factory II (.sf2) module.")

    top_addr = raw[0] | (raw[1] << 8)
    payload_len = len(raw) - 2
    end_addr = top_addr + payload_len
    if end_addr > 0x10000:
        raise FormatError(
            f"SF2 PRG load range 0x{top_addr:04X}..0x{end_addr:04X} exceeds 64 KiB C64 memory."
        )

    mem = bytearray(0x10000)
    mem[top_addr:end_addr] = raw[2:]

    magic = mem[top_addr] | (mem[top_addr + 1] << 8)
    if magic != SF2_MAGIC:
        raise FormatError(f"Invalid SF2 magic word 0x{magic:04X} at 0x{top_addr:04X} (expected 0x1337).")

    pos = top_addr + 2
    seen_blocks: set[int] = set()
    descriptor = SF2DriverDescriptor()
    driver_common = SF2DriverCommon()
    music_data = SF2MusicData()
    table_defs: list[SF2TableDefinition] = []
    inst_descs: list[str] = []

    found_end = False
    while pos < end_addr:
        bid, pos = _read_u8(mem, pos, end_addr, "header block ID")
        if bid == _ID_END:
            found_end = True
            break
        if bid in seen_blocks:
            raise FormatError(f"Duplicate SF2 header block ID {bid}.")
        bsize, pos = _read_u8(mem, pos, end_addr, f"header block {bid} size")
        b_end = pos + bsize
        if b_end > end_addr:
            raise FormatError(f"SF2 header block {bid} (size {bsize}) overflows file bounds.")

        if bid == _ID_DESCRIPTOR:
            p = pos
            dtype, p = _read_u8(mem, p, b_end, "Descriptor.driver_type")
            dsize, p = _read_u16(mem, p, b_end, "Descriptor.driver_size")
            dname, p = _read_cstr_sc(mem, p, b_end, "Descriptor.driver_name")
            ctop, p = _read_u16(mem, p, b_end, "Descriptor.code_top")
            csize, p = _read_u16(mem, p, b_end, "Descriptor.code_size")
            vmaj, p = _read_u8(mem, p, b_end, "Descriptor.version_major")
            vmin, p = _read_u8(mem, p, b_end, "Descriptor.version_minor")
            vrev = 0
            if p < b_end:
                vrev, p = _read_u8(mem, p, b_end, "Descriptor.version_revision")
            descriptor = SF2DriverDescriptor(
                driver_type=dtype,
                driver_size=dsize,
                driver_name=dname,
                driver_code_top=ctop,
                driver_code_size=csize,
                version_major=vmaj,
                version_minor=vmin,
                version_revision=vrev,
            )
        elif bid == _ID_DRIVER_COMMON:
            if bsize < 40:
                raise FormatError(f"SF2 DriverCommon block too small ({bsize} bytes; expected >= 40).")
            words = struct.unpack_from("<18H", mem, pos)
            sync_v = mem[pos + 36]
            res_b = mem[pos + 37]
            res_w = mem[pos + 38] | (mem[pos + 39] << 8)
            driver_common = SF2DriverCommon(
                init_address=words[0],
                stop_address=words[1],
                update_address=words[2],
                sid_channel_offset_address=words[3],
                driver_state_address=words[4],
                tick_counter_address=words[5],
                order_list_index_address=words[6],
                sequence_index_address=words[7],
                sequence_in_use_address=words[8],
                current_sequence_address=words[9],
                current_transpose_address=words[10],
                current_sequence_event_duration_address=words[11],
                next_instrument_address=words[12],
                next_command_address=words[13],
                next_note_address=words[14],
                next_note_is_tied_address=words[15],
                tempo_counter_address=words[16],
                trigger_sync_address=words[17],
                note_event_trigger_sync_value=sync_v,
                reserved_byte=res_b,
                reserved_word=res_w,
            )
        elif bid == _ID_DRIVER_TABLES:
            p = pos
            while p < b_end:
                t_type, p = _read_u8(mem, p, b_end, "TableDefinition.type")
                if t_type == 0xFF:
                    break
                t_id, p = _read_u8(mem, p, b_end, "TableDefinition.id")
                t_fs, p = _read_u8(mem, p, b_end, "TableDefinition.text_field_size")
                t_name, p = _read_cstr_sc(mem, p, b_end, "TableDefinition.name")
                t_lay, p = _read_u8(mem, p, b_end, "TableDefinition.layout")
                t_props, p = _read_u8(mem, p, b_end, "TableDefinition.properties")
                t_idr, p = _read_u8(mem, p, b_end, "TableDefinition.insert_delete_rule")
                t_ear, p = _read_u8(mem, p, b_end, "TableDefinition.enter_action_rule")
                t_cr, p = _read_u8(mem, p, b_end, "TableDefinition.color_rule")
                t_addr, p = _read_u16(mem, p, b_end, "TableDefinition.address")
                t_cols, p = _read_u16(mem, p, b_end, "TableDefinition.column_count")
                t_rows, p = _read_u16(mem, p, b_end, "TableDefinition.row_count")
                t_vis, p = _read_u8(mem, p, b_end, "TableDefinition.visible_row_count")
                if t_rows > 0 and t_cols == 0:
                    raise FormatError(f"SF2 table {t_name!r} declares 0 columns with {t_rows} rows.")
                table_defs.append(
                    SF2TableDefinition(
                        table_type=t_type,
                        table_id=t_id,
                        text_field_size=t_fs,
                        name=t_name,
                        data_layout=t_lay,
                        properties=t_props,
                        insert_delete_rule_id=t_idr,
                        enter_action_rule_id=t_ear,
                        color_rule_id=t_cr,
                        address=t_addr,
                        column_count=t_cols,
                        row_count=t_rows,
                        visible_row_count=t_vis,
                    )
                )
        elif bid == _ID_INSTRUMENT_DESCRIPTOR:
            p = pos
            cnt, p = _read_u8(mem, p, b_end, "InstrumentDescriptor.count")
            for _ in range(cnt):
                desc_s, p = _read_cstr_sc(mem, p, b_end, "InstrumentDescriptor.item")
                inst_descs.append(desc_s)
        elif bid == _ID_MUSIC_DATA:
            if bsize < 18:
                raise FormatError(f"SF2 MusicData block too small ({bsize} bytes; expected >= 18).")
            p = pos
            tc, p = _read_u8(mem, p, b_end, "MusicData.track_count")
            ol_lo, p = _read_u16(mem, p, b_end, "MusicData.ol_ptrs_lo")
            ol_hi, p = _read_u16(mem, p, b_end, "MusicData.ol_ptrs_hi")
            sc, p = _read_u8(mem, p, b_end, "MusicData.sequence_count")
            addr_sq_lo = p
            sq_lo, p = _read_u16(mem, p, b_end, "MusicData.seq_ptrs_lo")
            addr_sq_hi = p
            sq_hi, p = _read_u16(mem, p, b_end, "MusicData.seq_ptrs_hi")
            olsz, p = _read_u16(mem, p, b_end, "MusicData.order_list_size")
            addr_ol1 = p
            ol1, p = _read_u16(mem, p, b_end, "MusicData.order_list_track1_addr")
            sqsz, p = _read_u16(mem, p, b_end, "MusicData.sequence_size")
            addr_sq0 = p
            sq0, p = _read_u16(mem, p, b_end, "MusicData.sequence00_addr")
            music_data = SF2MusicData(
                track_count=tc,
                track_order_list_ptrs_lo=ol_lo,
                track_order_list_ptrs_hi=ol_hi,
                sequence_count=sc,
                sequence_ptrs_lo=sq_lo,
                sequence_ptrs_hi=sq_hi,
                order_list_size=olsz,
                order_list_track1_address=ol1,
                sequence_size=sqsz,
                sequence00_address=sq0,
                addr_of_seq_ptrs_lo=addr_sq_lo,
                addr_of_seq_ptrs_hi=addr_sq_hi,
                addr_of_ol_track1=addr_ol1,
                addr_of_seq00=addr_sq0,
            )

        seen_blocks.add(bid)
        pos = b_end

    if not found_end:
        raise FormatError("SF2 header is missing 0xFF end block terminator.")
    required = {_ID_DESCRIPTOR, _ID_DRIVER_COMMON, _ID_DRIVER_TABLES, _ID_INSTRUMENT_DESCRIPTOR, _ID_MUSIC_DATA}
    missing = required - seen_blocks
    if missing:
        raise FormatError(f"SF2 header is missing required block(s): {sorted(missing)}.")
    if not any(t.is_instruments for t in table_defs) or not any(t.is_commands for t in table_defs):
        raise FormatError("SF2 driver tables block must declare both Instruments (0x80) and Commands (0x81) tables.")
    if not (1 <= music_data.track_count <= 16):
        raise FormatError(f"Invalid SF2 track_count {music_data.track_count} (expected 1..16).")
    if not (1 <= music_data.sequence_count <= MAX_SF2_SEQUENCES):
        raise FormatError(f"Invalid SF2 sequence_count {music_data.sequence_count} (expected 1..{MAX_SF2_SEQUENCES}).")
    if music_data.order_list_size < 2 or music_data.sequence_size < 3:
        raise FormatError(
            f"Invalid SF2 order_list_size ({music_data.order_list_size}) or sequence_size ({music_data.sequence_size})."
        )

    # Parse auxiliary data & IRQ stub pointers (stored right before driver_common.init_address).
    aux_ptr_loc = driver_common.init_address - 5
    irq_ptr_loc = driver_common.init_address - 2
    aux_ptr = 0
    irq_ptr = 0
    if top_addr <= aux_ptr_loc and aux_ptr_loc + 2 <= end_addr:
        aux_ptr = mem[aux_ptr_loc] | (mem[aux_ptr_loc + 1] << 8)
    if top_addr <= irq_ptr_loc and irq_ptr_loc + 2 <= end_addr:
        irq_ptr = mem[irq_ptr_loc] | (mem[irq_ptr_loc + 1] << 8)

    if aux_ptr and top_addr <= aux_ptr < end_addr:
        auxiliary = _parse_aux_data(mem, aux_ptr, end_addr)
        orig_aux_bytes = bytes(mem[aux_ptr:end_addr])
    else:
        auxiliary = SF2AuxiliaryData(has_aux=False)
        orig_aux_bytes = b""

    if irq_ptr and top_addr <= irq_ptr <= (aux_ptr if aux_ptr >= top_addr else end_addr):
        irq_end = aux_ptr if (aux_ptr >= irq_ptr and aux_ptr <= end_addr) else end_addr
        irq_stub = bytes(mem[irq_ptr:irq_end])
        orig_music_end = irq_ptr
    else:
        irq_stub = b""
        orig_music_end = aux_ptr if (aux_ptr and top_addr <= aux_ptr <= end_addr) else end_addr

    # Decode driver tables and attach layer-0 table texts from AuxiliaryDataTableText
    tables: list[SF2Table] = []
    instruments: list[SF2Instrument] = []
    orig_inst_rows: list[list[int]] = []
    orig_inst_names: list[str] = []
    for defn in table_defs:
        rows_data = _read_table_data(mem, defn)
        texts: list[str] = []
        if defn.table_id in auxiliary.table_texts and auxiliary.table_texts[defn.table_id]:
            texts = list(auxiliary.table_texts[defn.table_id][0])
        tbl = SF2Table(definition=defn, rows=rows_data, row_texts=texts)
        tables.append(tbl)
        if defn.is_instruments:
            for r_i, r_vals in enumerate(rows_data):
                i_name = texts[r_i] if r_i < len(texts) else ""
                instruments.append(SF2Instrument(raw_bytes=r_vals, name=i_name))
                orig_inst_rows.append(r_vals[:])
                orig_inst_names.append(i_name)

    # Decode order lists for every subsong and channel
    n_subsongs = max(1, len(auxiliary.song_names))
    n_ch = music_data.track_count
    order_lists: list[list[SF2OrderList]] = []
    orig_ol_snapshots: dict[tuple[int, int], tuple[SF2OrderList, bytes]] = {}
    referenced_seqs: set[int] = set()

    for sub_i in range(n_subsongs):
        sub_ols: list[SF2OrderList] = []
        for ch in range(n_ch):
            ol_addr = music_data.order_list_track1_address + (sub_i * n_ch + ch) * music_data.order_list_size
            if ol_addr + music_data.order_list_size > 0x10000:
                raise FormatError(f"SF2 order list (subsong {sub_i}, ch {ch}) overflows 64 KiB RAM.")
            raw_ol = bytes(mem[ol_addr : ol_addr + music_data.order_list_size])
            ol = unpack_orderlist(raw_ol)
            for st in ol.steps:
                referenced_seqs.add(st.sequence)
            sub_ols.append(ol)
            orig_ol_snapshots[(sub_i, ch)] = (ol.copy(), raw_ol)
        order_lists.append(sub_ols)

    # Decode sequences present in the PRG image (plus any referenced sequence slots)
    sequences: dict[int, Track] = {}
    orig_seq_snapshots: dict[int, tuple[Track, bytes]] = {}
    seq_bytes_avail = max(0, orig_music_end - music_data.sequence00_address)
    n_full_seqs = seq_bytes_avail // music_data.sequence_size
    has_partial_tail = (seq_bytes_avail % music_data.sequence_size) >= 3
    n_present = min(music_data.sequence_count, n_full_seqs + (1 if has_partial_tail else 0))
    max_to_load = max(n_present, (max(referenced_seqs) + 1) if referenced_seqs else 0)
    max_to_load = min(max_to_load, music_data.sequence_count)

    for sq_i in range(max_to_load):
        sq_addr = music_data.sequence00_address + sq_i * music_data.sequence_size
        if sq_addr >= orig_music_end:
            sequences[sq_i] = Track(DEFAULT_SF2_SEQUENCE_ROWS)
            continue
        sq_end = min(orig_music_end, sq_addr + music_data.sequence_size)
        raw_sq = bytes(mem[sq_addr:sq_end])
        if 0x7F in raw_sq:
            tr = unpack_sequence(raw_sq)
            sequences[sq_i] = tr
            orig_seq_snapshots[sq_i] = (tr.copy(), raw_sq)
        elif sq_i in referenced_seqs:
            sequences[sq_i] = Track(DEFAULT_SF2_SEQUENCE_ROWS)

    return _ParsedSF2(
        top_address=top_addr,
        end_address=end_addr,
        descriptor=descriptor,
        driver_common=driver_common,
        music_data=music_data,
        tables=tables,
        instrument_descriptions=inst_descs,
        instruments=instruments,
        order_lists=order_lists,
        sequences=sequences,
        auxiliary=auxiliary,
        raw_mem=mem,
        orig_music_end=orig_music_end,
        orig_irq_addr=irq_ptr,
        irq_stub=irq_stub,
        orig_ol_snapshots=orig_ol_snapshots,
        orig_seq_snapshots=orig_seq_snapshots,
        orig_aux_bytes=orig_aux_bytes,
        orig_aux_snapshot=auxiliary.copy(),
        orig_inst_rows=orig_inst_rows,
        orig_inst_names=orig_inst_names,
    )


def _relocate_irq_stub(stub: bytes, new_irq_addr: int, orig_irq_addr: int, driver_common: SF2DriverCommon) -> bytes:
    """Relocate the standard 58-byte SF2 IRQ stub when ``end_of_music_data`` moves."""
    if not stub:
        return b""
    if new_irq_addr == orig_irq_addr:
        return stub
    if len(stub) == len(_STANDARD_IRQ_STUB) and stub[0:3] == b"\xa9\x00\x20":
        buf = bytearray(stub)
        buf[0x03] = driver_common.init_address & 0xFF
        buf[0x04] = (driver_common.init_address >> 8) & 0xFF
        buf[0x2F] = driver_common.update_address & 0xFF
        buf[0x30] = (driver_common.update_address >> 8) & 0xFF
        irq_handler = (new_irq_addr + 0x20) & 0xFFFF
        buf[0x10] = irq_handler & 0xFF
        buf[0x15] = (irq_handler >> 8) & 0xFF
        return bytes(buf)
    return stub


def _resolve_sf2_instruments(song: SF2Song) -> tuple[list[list[int]], list[str]]:
    """Resolve effective instrument rows and texts between ``song.instruments`` and the Instruments table without mutating ``song``."""
    inst_table = song._get_instrument_table()
    if inst_table is None:
        return [], []
    n_rows = inst_table.definition.row_count
    n_cols = inst_table.definition.column_count
    resolved_rows: list[list[int]] = []
    resolved_texts: list[str] = []
    orig_rows = song._orig_inst_rows
    orig_names = song._orig_inst_names

    for i in range(n_rows):
        tbl_row = inst_table.rows[i] if i < len(inst_table.rows) else [0] * n_cols
        tbl_txt = inst_table.row_texts[i] if i < len(inst_table.row_texts) else ""
        if i < len(song.instruments):
            inst = song.instruments[i]
            inst_row = inst.raw_bytes[:n_cols]
            if len(inst_row) < n_cols:
                inst_row = inst_row + [0] * (n_cols - len(inst_row))
            if i < len(orig_rows) and inst_row == orig_rows[i] and tbl_row != orig_rows[i]:
                chosen_row = tbl_row[:n_cols]
            else:
                chosen_row = inst_row
            if len(chosen_row) < n_cols:
                chosen_row = chosen_row + [0] * (n_cols - len(chosen_row))
            resolved_rows.append(
                [validate_int(v, min_value=0, max_value=255, name="instrument byte") for v in chosen_row]
            )

            orig_nm = orig_names[i] if i < len(orig_names) else ""
            if inst.name == orig_nm and tbl_txt != orig_nm:
                resolved_texts.append(tbl_txt)
            else:
                resolved_texts.append(inst.name)
        else:
            chosen_row = tbl_row[:n_cols]
            if len(chosen_row) < n_cols:
                chosen_row = chosen_row + [0] * (n_cols - len(chosen_row))
            resolved_rows.append(
                [validate_int(v, min_value=0, max_value=255, name="instrument byte") for v in chosen_row]
            )
            resolved_texts.append(tbl_txt)

    if not any(resolved_texts) and not inst_table.row_texts:
        return resolved_rows, []
    if not any(resolved_texts):
        return resolved_rows, list(inst_table.row_texts)
    # Match SF2Table.set_text length if original row_texts was shorter and trailing names are blank
    max_len = max(len(inst_table.row_texts), max((idx + 1 for idx, t in enumerate(resolved_texts) if t), default=0))
    return resolved_rows, resolved_texts[:max_len]


def serialize_sf2(song: SF2Song) -> bytes:
    """Serialize an :class:`SF2Song` back into a valid SID Factory II C64 PRG ``.sf2`` binary."""
    mem = bytearray(song._raw_mem)
    top_addr = song._top_address
    md = song.music_data
    dc = song.driver_common
    n_ch = md.track_count
    n_subsongs = len(song.order_lists)

    # Resolve instrument rows & names non-destructively (never mutate song in place on to_bytes()).
    inst_table = song._get_instrument_table()
    resolved_inst_rows, resolved_inst_texts = _resolve_sf2_instruments(song)

    # Write all driver tables into C64 RAM and sync table texts into local auxiliary copy
    aux = song.auxiliary.copy()
    for tbl in song.table_list:
        if tbl is inst_table:
            tmp_tbl = SF2Table(definition=tbl.definition, rows=resolved_inst_rows, row_texts=resolved_inst_texts)
            _write_table_data(mem, tmp_tbl)
            eff_texts = resolved_inst_texts
        else:
            _write_table_data(mem, tbl)
            eff_texts = list(tbl.row_texts)
        tid = tbl.definition.table_id
        if tid in aux.table_texts and aux.table_texts[tid]:
            aux.table_texts[tid][0] = list(eff_texts)
        elif any(eff_texts):
            aux.table_texts[tid] = [list(eff_texts)]

    # Sync hardware preferences & song names
    aux.region = SF2_REGION_PAL if song.pal else SF2_REGION_NTSC
    aux.sid_model = song.sid_model
    song_names = [sub.name for sub in song.subsongs]
    if song_names:
        song_names[0] = song.title
    else:
        song_names = [song.title]
    aux.song_names = song_names
    aux.selected_song = max(0, min(song.current_subsong, max(0, n_subsongs - 1)))
    if n_subsongs > 1 or any(aux.song_names) or aux.selected_song != 0:
        aux.has_songs_block = True

    # Check if sequence00_address needs to move (e.g. if subsongs were added beyond original allocation)
    ol_total_bytes = n_subsongs * n_ch * md.order_list_size
    min_seq00 = md.order_list_track1_address + ol_total_bytes
    seq00_addr = md.sequence00_address
    seq00_moved = False
    if min_seq00 > seq00_addr:
        seq00_addr = min_seq00
        seq00_moved = True
        if md.addr_of_seq00 and top_addr <= md.addr_of_seq00 + 1 < 0x10000:
            mem[md.addr_of_seq00] = seq00_addr & 0xFF
            mem[md.addr_of_seq00 + 1] = (seq00_addr >> 8) & 0xFF

    # Write order lists
    highest_seq = 0
    for sub_i in range(n_subsongs):
        if len(song.order_lists[sub_i]) != n_ch:
            raise FormatError(f"SF2 subsong {sub_i} expects {n_ch} order lists, got {len(song.order_lists[sub_i])}.")
        for ch in range(n_ch):
            ol = song.order_lists[sub_i][ch]
            for st in ol.steps:
                if st.sequence > highest_seq:
                    highest_seq = st.sequence
            ol_addr = md.order_list_track1_address + (sub_i * n_ch + ch) * md.order_list_size
            if ol_addr + md.order_list_size > 0x10000:
                raise FormatError("SF2 order list overflows 64 KiB C64 memory.")
            snap = song._orig_ol_snapshots.get((sub_i, ch))
            if snap is not None and snap[0] == ol and len(snap[1]) == md.order_list_size:
                mem[ol_addr : ol_addr + md.order_list_size] = snap[1]
            else:
                packed_ol = pack_orderlist(ol, max_bytes=md.order_list_size)
                mem[ol_addr : ol_addr + md.order_list_size] = packed_ol.ljust(md.order_list_size, b"\x00")

    # Include any edited non-empty sequence slots above highest_seq
    for sq_i, tr in song.sequences.items():
        if sq_i > highest_seq and (sq_i in song._orig_seq_snapshots or any(True for _ in tr.iter_nonempty())):
            highest_seq = sq_i

    if highest_seq >= md.sequence_count:
        raise FormatError(f"SF2 sequence index {highest_seq} exceeds driver limit ({md.sequence_count}).")

    # Always populate sequence_ptrs_lo/hi for every allocated sequence slot (0..highest_seq) — and
    # all slots when sequence00_address moved — because upstream .prg driver templates ship with
    # sequence_ptrs[1..127] == 0x0000 (which causes real 6510 drivers to read zero page $0000).
    ptr_count = md.sequence_count if seq00_moved else (highest_seq + 1)
    for sq_i in range(ptr_count):
        sq_a = seq00_addr + sq_i * md.sequence_size
        if md.sequence_ptrs_lo and md.sequence_ptrs_lo + sq_i < 0x10000:
            mem[md.sequence_ptrs_lo + sq_i] = sq_a & 0xFF
        if md.sequence_ptrs_hi and md.sequence_ptrs_hi + sq_i < 0x10000:
            mem[md.sequence_ptrs_hi + sq_i] = (sq_a >> 8) & 0xFF

    # Write sequences
    any_seq_changed = seq00_addr != md.sequence00_address
    last_seq_written_len = md.sequence_size
    for sq_i in range(highest_seq + 1):
        sq_addr = seq00_addr + sq_i * md.sequence_size
        tr_opt = song.sequences.get(sq_i)
        snap_sq = song._orig_seq_snapshots.get(sq_i)
        if tr_opt is not None and snap_sq is not None and not any_seq_changed and snap_sq[0] == tr_opt:
            raw_sq = snap_sq[1]
            if sq_addr + len(raw_sq) > 0x10000:
                raise FormatError("SF2 sequence overflows 64 KiB C64 memory.")
            mem[sq_addr : sq_addr + len(raw_sq)] = raw_sq
            last_seq_written_len = len(raw_sq)
        else:
            any_seq_changed = True
            packed_sq = pack_sequence(tr_opt, max_bytes=md.sequence_size) if tr_opt is not None else b"\x80\x00\x7f"
            if sq_i == highest_seq:
                # Match upstream SID Factory II: final sequence ends right after 0x7F (min 3 bytes for parser)
                final_sq = packed_sq if len(packed_sq) >= 3 else packed_sq.ljust(3, b"\x00")
                if sq_addr + len(final_sq) > 0x10000:
                    raise FormatError("SF2 sequence overflows 64 KiB C64 memory.")
                mem[sq_addr : sq_addr + len(final_sq)] = final_sq
                last_seq_written_len = len(final_sq)
            else:
                if sq_addr + md.sequence_size > 0x10000:
                    raise FormatError("SF2 sequence overflows 64 KiB C64 memory.")
                mem[sq_addr : sq_addr + md.sequence_size] = packed_sq.ljust(md.sequence_size, b"\x00")
                last_seq_written_len = md.sequence_size

    needed_music_end = seq00_addr + highest_seq * md.sequence_size + last_seq_written_len
    if not any_seq_changed and song._orig_music_end >= seq00_addr:
        if needed_music_end <= song._orig_music_end - md.sequence_size:
            music_end = needed_music_end
        else:
            music_end = song._orig_music_end
    else:
        music_end = needed_music_end
    if music_end > 0x10000:
        raise FormatError("SF2 music data overflows 64 KiB C64 memory.")

    # Decide IRQ stub and auxiliary tail
    aux_unchanged = (
        song._orig_aux_snapshot is not None
        and aux == song._orig_aux_snapshot
        and bool(song._orig_aux_bytes)
    )
    if aux_unchanged:
        aux_bytes = song._orig_aux_bytes
    elif (
        aux.has_aux
        or aux.has_songs_block
        or aux.has_table_text_block
        or aux.table_texts
        or not song.pal
        or song.sid_model != SF2_SID_8580
        or aux.selected_song != 0
    ):
        aux_bytes = _serialize_aux_collection(aux)
    else:
        aux_bytes = b""

    irq_bytes = _relocate_irq_stub(song._irq_stub, music_end, song._orig_irq_addr, dc)
    aux_addr = music_end + len(irq_bytes) if aux_bytes else 0
    total_end = music_end + len(irq_bytes) + len(aux_bytes)
    if total_end > 0x10000:
        raise FormatError(f"SF2 output PRG overflows 64 KiB C64 memory (end=0x{total_end:04X}).")

    if irq_bytes:
        mem[music_end : music_end + len(irq_bytes)] = irq_bytes
        irq_loc = dc.init_address - 2
        if top_addr <= irq_loc and irq_loc + 2 <= music_end:
            mem[irq_loc] = music_end & 0xFF
            mem[irq_loc + 1] = (music_end >> 8) & 0xFF

    if aux_bytes:
        mem[aux_addr : aux_addr + len(aux_bytes)] = aux_bytes
        aux_loc = dc.init_address - 5
        if top_addr <= aux_loc and aux_loc + 2 <= music_end:
            mem[aux_loc] = aux_addr & 0xFF
            mem[aux_loc + 1] = (aux_addr >> 8) & 0xFF

    return struct.pack("<H", top_addr) + bytes(mem[top_addr:total_end])


def build_minimal_sf2_image(
    *,
    n_channels: int = 3,
    n_rows: int = DEFAULT_SF2_SEQUENCE_ROWS,
    pal: bool = True,
    sid_model: int = SF2_SID_8580,
    tempo_ticks: int = 6,
) -> bytes:
    """Build a minimal, self-describing Driver 11-compatible SF2 PRG binary for ``SF2Song()``."""
    ch_count = validate_int(n_channels, min_value=1, max_value=12, name="n_channels")
    rows = validate_int(n_rows, min_value=1, max_value=MAX_SF2_SEQUENCE_EVENTS, name="n_rows")
    spd = validate_int(tempo_ticks, min_value=1, max_value=127, name="tempo_ticks")

    top_addr = 0x0E00
    init_addr = 0x1000
    mem = bytearray(0x10000)

    # Fixed C64 RAM layout above 0x1000 (clean Driver 11-style tables)
    tbl_init_addr = 0x1100   # 32x2 = 64 bytes
    tbl_inst_addr = 0x1140   # 32x6 = 192 bytes
    tbl_cmd_addr = 0x1200    # 64x3 = 192 bytes
    tbl_hr_addr = 0x12C0     # 16x2 = 32 bytes
    tbl_wave_addr = 0x1300   # 256x2 = 512 bytes
    tbl_pulse_addr = 0x1500  # 256x3 = 768 bytes
    tbl_filt_addr = 0x1800   # 256x3 = 768 bytes
    tbl_arp_addr = 0x1B00    # 256x1 = 256 bytes
    tbl_tempo_addr = 0x1C00  # 256x1 = 256 bytes
    ol_ptrs_lo = 0x1D00
    ol_ptrs_hi = 0x1D10
    sq_ptrs_lo = 0x1D20
    sq_ptrs_hi = 0x1DA0
    ol1_addr = 0x1F00
    ol_size = 0x0100
    sq_size = 0x0100
    sq0_addr = ol1_addr + ch_count * ol_size

    # Minimal 6502 RTS stubs at init/stop/update
    mem[init_addr] = 0x60
    mem[init_addr + 3] = 0x60
    mem[init_addr + 6] = 0x60

    # Build header blocks at top_addr
    hdr = bytearray(struct.pack("<H", SF2_MAGIC))

    # Block 1: Descriptor
    dname = f"Driver 11.05 - {ch_count // 3}SID" if ch_count > 3 and ch_count % 3 == 0 else "Driver 11.05 - The Standard"
    b1 = bytearray(struct.pack("<BH", 0, 0x0300))
    b1.extend(encode_screencode(dname) + b"\x00")
    b1.extend(struct.pack("<HHBBB", init_addr, 0x0100, 11, 5, 0))
    hdr.extend(bytes([_ID_DESCRIPTOR, len(b1)]) + b1)

    # Block 2: DriverCommon
    b2 = struct.pack(
        "<18HBBH",
        init_addr, init_addr + 3, init_addr + 6,
        0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0,
    )
    hdr.extend(bytes([_ID_DRIVER_COMMON, len(b2)]) + b2)

    # Block 3: DriverTables
    def _tdef(tt: int, tid: int, name: str, addr: int, cols: int, rcnt: int, tfs: int = 0) -> bytes:
        return (
            bytes([tt, tid, tfs])
            + encode_screencode(name)
            + b"\x00"
            + bytes([SF2_LAYOUT_COLUMN_MAJOR, 0, 0xFF, 0xFF, 0xFF])
            + struct.pack("<HHHB", addr, cols, rcnt, min(rcnt, 16))
        )

    b3 = bytearray()
    b3.extend(_tdef(SF2_TABLE_COMMANDS, 0, "Commands", tbl_cmd_addr, 3, 64, 16))
    b3.extend(_tdef(SF2_TABLE_INSTRUMENTS, 1, "Instruments", tbl_inst_addr, 6, 32, 16))
    b3.extend(_tdef(SF2_TABLE_GENERIC, 2, "Wave", tbl_wave_addr, 2, 256))
    b3.extend(_tdef(SF2_TABLE_GENERIC, 3, "Pulse", tbl_pulse_addr, 3, 256))
    b3.extend(_tdef(SF2_TABLE_GENERIC, 4, "Filter", tbl_filt_addr, 3, 256))
    b3.extend(_tdef(SF2_TABLE_GENERIC, 5, "HR", tbl_hr_addr, 2, 16))
    b3.extend(_tdef(SF2_TABLE_GENERIC, 6, "Arp", tbl_arp_addr, 1, 256))
    b3.extend(_tdef(SF2_TABLE_GENERIC, 7, "Tempo", tbl_tempo_addr, 1, 256))
    b3.extend(_tdef(SF2_TABLE_GENERIC, 8, "Init", tbl_init_addr, 2, 32))
    b3.append(0xFF)
    hdr.extend(bytes([_ID_DRIVER_TABLES, len(b3)]) + b3)

    # Block 4: InstrumentDescriptor
    b4 = bytearray([6])
    for desc in ("AD", "SR", "Flags", "Filter", "Pulse", "Wave"):
        b4.extend(encode_screencode(desc) + b"\x00")
    hdr.extend(bytes([_ID_INSTRUMENT_DESCRIPTOR, len(b4)]) + b4)

    # Block 5: MusicData
    b5 = struct.pack(
        "<BHHBHHHHHH",
        ch_count,
        ol_ptrs_lo,
        ol_ptrs_hi,
        MAX_SF2_SEQUENCES,
        sq_ptrs_lo,
        sq_ptrs_hi,
        ol_size,
        ol1_addr,
        sq_size,
        sq0_addr,
    )
    hdr.extend(bytes([_ID_MUSIC_DATA, len(b5)]) + b5)
    hdr.append(_ID_END)

    assert top_addr + len(hdr) <= init_addr - 5
    mem[top_addr : top_addr + len(hdr)] = hdr

    # Default Init row 0: tempo index 0, volume 0x0F (column-major 32x2)
    mem[tbl_init_addr + 0] = 0x00
    mem[tbl_init_addr + 32] = 0x0F

    # Default Tempo table: [spd - 1, 0x7F]
    mem[tbl_tempo_addr + 0] = (spd - 1) & 0x7F
    mem[tbl_tempo_addr + 1] = 0x7F

    # Default Wave row 0: pulse waveform 0x41, relative 0x00; row 1: 0x7F jump to 0
    mem[tbl_wave_addr + 0] = 0x41
    mem[tbl_wave_addr + 1] = 0x7F
    mem[tbl_wave_addr + 256 + 0] = 0x00
    mem[tbl_wave_addr + 256 + 1] = 0x00

    # Default Instrument 0: AD=0x09, SR=0xA0, Flags=0x80 (hard restart), Filter=0, Pulse=0, Wave=0
    for col, val in enumerate((0x09, 0xA0, 0x80, 0x00, 0x00, 0x00)):
        mem[tbl_inst_addr + col * 32 + 0] = val

    # Pointer tables
    for ch in range(ch_count):
        oa = ol1_addr + ch * ol_size
        mem[ol_ptrs_lo + ch] = oa & 0xFF
        mem[ol_ptrs_hi + ch] = (oa >> 8) & 0xFF
        # Order list: transpose 0 (0xA0), sequence ch, loop to 0 (0xFF, 0x00)
        mem[oa : oa + 4] = bytes([0xA0, ch, 0xFF, 0x00])

    for sq_i in range(MAX_SF2_SEQUENCES):
        sa = sq0_addr + sq_i * sq_size
        mem[sq_ptrs_lo + sq_i] = sa & 0xFF
        mem[sq_ptrs_hi + sq_i] = (sa >> 8) & 0xFF

    # Empty initial sequences 0..ch_count-1 of length `rows`
    empty_seq = pack_sequence(Track(rows), max_bytes=sq_size)
    for ch in range(ch_count):
        sa = sq0_addr + ch * sq_size
        mem[sa : sa + len(empty_seq)] = empty_seq

    music_end = sq0_addr + ch_count * sq_size
    irq_bytes = _relocate_irq_stub(_STANDARD_IRQ_STUB, music_end, 0, SF2DriverCommon())
    aux = SF2AuxiliaryData(
        has_aux=True,
        sid_model=sid_model,
        region=SF2_REGION_PAL if pal else SF2_REGION_NTSC,
    )
    aux_bytes = _serialize_aux_collection(aux)
    aux_addr = music_end + len(irq_bytes)
    total_end = aux_addr + len(aux_bytes)

    mem[music_end : music_end + len(irq_bytes)] = irq_bytes
    mem[aux_addr : aux_addr + len(aux_bytes)] = aux_bytes
    mem[init_addr - 2] = music_end & 0xFF
    mem[init_addr - 1] = (music_end >> 8) & 0xFF
    mem[init_addr - 5] = aux_addr & 0xFF
    mem[init_addr - 4] = (aux_addr >> 8) & 0xFF

    return struct.pack("<H", top_addr) + bytes(mem[top_addr:total_end])


def is_valid_sf2(data: bytes) -> bool:
    """Return True if ``data`` is a structurally valid SID Factory II (``.sf2``) C64 PRG module."""
    if len(data) < 6 or data[:4] == b"RIFF":
        return False
    if data[2] != (SF2_MAGIC & 0xFF) or data[3] != ((SF2_MAGIC >> 8) & 0xFF):
        return False
    top_addr = data[0] | (data[1] << 8)
    end_addr = top_addr + len(data) - 2
    if end_addr > 0x10000:
        return False
    # Fast header block walk (no 64 KiB allocation) checking required blocks 1..5 + 0xFF terminator
    pos = 4  # file offset right after load_addr (2B) + magic (2B)
    seen: set[int] = set()
    n = len(data)
    while pos < n:
        bid = data[pos]
        pos += 1
        if bid == _ID_END:
            return {_ID_DESCRIPTOR, _ID_DRIVER_COMMON, _ID_DRIVER_TABLES, _ID_INSTRUMENT_DESCRIPTOR, _ID_MUSIC_DATA}.issubset(seen)
        if bid in seen or pos >= n:
            return False
        bsz = data[pos]
        pos += 1
        if pos + bsz > n:
            return False
        seen.add(bid)
        pos += bsz
    return False


def is_damaged_sf2(data: bytes) -> bool:
    """Stage 2 detector returning True if ``data`` carries the SF2 PRG ``0x1337`` magic (valid or damaged)."""
    if len(data) < 4 or data[:4] == b"RIFF":
        return False
    return data[2] == (SF2_MAGIC & 0xFF) and data[3] == ((SF2_MAGIC >> 8) & 0xFF)


def probe_sf2(path: str, data: bytes) -> ProbeResult:
    """Inspect SID Factory II (``.sf2``) headers and return a structured :class:`ProbeResult`."""
    try:
        parsed = parse_sf2_bytes(data)
    except FormatError as exc:
        return ProbeResult(
            path=path,
            detected_format="sf2",
            supported=False,
            loader="SF2Song",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    desc = parsed.descriptor
    md = parsed.music_data
    sid_str = _sf2_sid_label(parsed.auxiliary.sid_model)
    chips = _sf2_chips(md.track_count, parsed.auxiliary.sid_model)
    meta: dict[str, object] = {
        "title": parsed.auxiliary.song_names[0] if parsed.auxiliary.song_names else "",
        "driver_name": desc.driver_name,
        "driver_version": f"{desc.version_major}.{desc.version_minor:02d}.{desc.version_revision:02d}",
        "load_address": parsed.top_address,
        "n_channels": md.track_count,
        "n_subsongs": len(parsed.order_lists),
        "n_sequences": len(parsed.sequences),
        "n_instruments": len(parsed.instruments),
        "n_tables": len(parsed.tables),
        "pal": parsed.auxiliary.region == SF2_REGION_PAL,
        "sid_model": sid_str,
        "chips": chips,
        "system": _sf2_system_name(md.track_count, parsed.auxiliary.sid_model),
        "has_auxiliary_data": parsed.auxiliary.has_aux,
    }
    return ProbeResult(
        path=path,
        detected_format="sf2",
        supported=True,
        loader="SF2Song",
        warnings=(),
        errors=(),
        metadata=meta,
    )
