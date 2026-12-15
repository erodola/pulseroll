"""Reality AdLib Tracker (``.rad`` v1.0 & v2.1) binary probe, parser, and canonical v2.1 serializer."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..._binary import BinaryReader, BinaryWriter
from ..._validation import note_to_semitone, semitone_to_note, validate_bool, validate_int
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Subsong, Track
from .effects import rad_effect_code_from_int
from .instruments import (
    RAD_ALG_MIDI,
    RAD_CHANNEL_NAMES,
    RAD_DEFAULT_HZ,
    RAD_MAGIC,
    RAD_MAX_BPM,
    RAD_MAX_INSTRUMENTS,
    RAD_MAX_INSTRUMENTS_V1,
    RAD_MAX_ORDERS,
    RAD_MAX_PATTERNS,
    RAD_MAX_PATTERNS_V1,
    RAD_MAX_RIFF_TRACKS,
    RAD_MIN_BPM,
    RAD_N_CHANNELS,
    RAD_PATTERN_ROWS,
    RAD_SLOW_TIMER_HZ,
    RAD_VERSION_10,
    RAD_VERSION_21,
    RADInstrument,
    RADOPLOperator,
    RADRiff,
    validate_rad_effect,
)

if TYPE_CHECKING:
    from .song import RADSong

__all__ = [
    "decode_rad_description",
    "encode_rad_description",
    "is_damaged_rad",
    "is_valid_rad",
    "load_rad_into",
    "probe_rad",
    "serialize_rad",
]

_MAX_DESC_BYTES = 1 * 1024 * 1024  # 1 MiB sanity cap on RAD descriptions (encoded and decoded)


def decode_rad_description(raw: bytes) -> str:
    """Decode a RAD description byte stream (``0x01`` -> newline, ``0x02..0x1F`` -> RLE spaces)."""
    out: list[str] = []
    total = 0
    for b in raw:
        if b >= 0x20:
            total += 1
            out.append(chr(b))
        elif b == 0x01:
            total += 1
            out.append("\n")
        elif b >= 0x02:
            total += b
            out.append(" " * b)
        if total > _MAX_DESC_BYTES:
            raise FormatError(f"RAD decoded description exceeds {_MAX_DESC_BYTES}-byte limit.")
    return "".join(out)


def encode_rad_description(text: object) -> bytes:
    """Encode a description string into RAD wire bytes (``0x01`` newlines, ``0x02..0x1F`` RLE spaces)."""
    if not isinstance(text, str):
        raise FormatError(f"Expected str for RAD description, got {type(text).__name__}.")
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    out = bytearray()
    i = 0
    n = len(norm)
    while i < n:
        ch = norm[i]
        if ch == "\n":
            out.append(0x01)
            i += 1
        elif ch == " ":
            j = i
            while j < n and norm[j] == " ":
                j += 1
            run = j - i
            while run >= 2:
                chunk = min(run, 31)
                out.append(chunk)
                run -= chunk
            if run == 1:
                out.append(0x20)
            i = j
        else:
            code = ord(ch)
            if code < 0x20 or code > 0xFF:
                raise FormatError(
                    f"RAD description character {ch!r} (U+{code:04X}) is not representable in RAD Latin-1 text."
                )
            out.append(code)
            i += 1
    if len(out) > _MAX_DESC_BYTES:
        raise FormatError(f"RAD description ({len(out)} bytes) exceeds {_MAX_DESC_BYTES}-byte limit.")
    return bytes(out)


def _decode_rad_note(note_byte: int, *, strict: bool) -> tuple[str, bool]:
    retrig = bool(note_byte & 0x80)
    notenum = note_byte & 0x0F
    octave = (note_byte >> 4) & 0x07
    if notenum == 0:
        if strict:
            raise FormatError("Invalid RAD v2 note number 0.")
        return "", False
    if notenum == 15:
        return "off", False
    if notenum in (13, 14):
        if strict:
            raise FormatError(f"Invalid RAD v2 note number {notenum}.")
        return "", False
    semi = octave * 12 + notenum  # 1 (C#0) .. 96 (C-8)
    return semitone_to_note(semi), retrig


def _encode_rad_note(note: object, *, retrigger: bool = False) -> int:
    if not isinstance(note, str):
        raise FormatError(f"Expected str for RAD note, got {type(note).__name__}.")
    if note == "off":
        if retrigger:
            raise FormatError("RAD retrigger flag is not valid on note='off'.")
        return 0x0F
    try:
        semi = note_to_semitone(note)
    except ValueError as exc:
        raise FormatError(str(exc)) from exc
    if not (1 <= semi <= 96):
        raise FormatError(f"RAD note {note!r} is outside allowed range C#0..C-8.")
    octave = (semi - 1) // 12
    notenum = ((semi - 1) % 12) + 1
    return (octave << 4) | notenum | (0x80 if retrigger else 0)


def _parse_v2_pattern(
    r: BinaryReader,
    *,
    allow_chan_ge_9: bool,
    single_cell_per_row: bool = False,
    label: str,
) -> tuple[dict[tuple[int, int], Cell], set[tuple[int, int]]]:
    if r.remaining < 2:
        raise TruncatedDataError(f"Truncated {label} size header in RAD module.")
    pat_size = r.read_u16le()
    if pat_size > r.remaining:
        raise TruncatedDataError(f"Truncated {label} payload ({pat_size} bytes) in RAD module.")
    pat_end = r.tell() + pat_size
    if pat_size == 0:
        raise TruncatedDataError(f"Empty 0-byte {label} payload in RAD v2 module.")

    cells: dict[tuple[int, int], Cell] = {}
    retriggers: set[tuple[int, int]] = set()
    seen_rows: set[int] = set()
    while True:
        if r.tell() >= pat_end:
            raise TruncatedDataError(f"Truncated line header in RAD {label}.")
        linedef = r.read_u8()
        row = linedef & 0x7F
        if row >= RAD_PATTERN_ROWS:
            raise FormatError(f"Invalid row index {row} in RAD {label} (expected 0..63).")
        if single_cell_per_row:
            if row in seen_rows:
                raise FormatError(f"Duplicate row {row} in single-cell RAD channel {label}.")
            seen_rows.add(row)

        while True:
            if r.tell() >= pat_end:
                raise TruncatedDataError(f"Truncated channel header in RAD {label}.")
            chandef = r.read_u8()
            ch = chandef & 0x0F
            if not allow_chan_ge_9 and ch >= RAD_N_CHANNELS:
                raise FormatError(f"Invalid channel {ch} in RAD {label} (expected 0..8).")

            note_str = ""
            retrig = False
            inst_val: int | None = None
            fxs: tuple[Effect | None, ...] = ()

            if chandef & 0x40:
                if r.tell() >= pat_end:
                    raise TruncatedDataError(f"Truncated note byte in RAD {label}.")
                note_str, retrig = _decode_rad_note(r.read_u8(), strict=True)
            if chandef & 0x20:
                if r.tell() >= pat_end:
                    raise TruncatedDataError(f"Truncated instrument byte in RAD {label}.")
                inst_raw = r.read_u8()
                if inst_raw == 0 or inst_raw > RAD_MAX_INSTRUMENTS:
                    raise FormatError(f"Invalid instrument index {inst_raw} in RAD {label} (expected 1..127).")
                inst_val = inst_raw - 1
            if chandef & 0x10:
                if r.tell() + 2 > pat_end:
                    raise TruncatedDataError(f"Truncated effect bytes in RAD {label}.")
                fx_cmd = r.read_u8()
                fx_param = r.read_u8()
                if fx_cmd > 31 or fx_param > 99:
                    raise FormatError(f"Invalid effect ({fx_cmd}, {fx_param}) in RAD {label}.")
                if fx_cmd != 0:
                    fxs = (Effect(rad_effect_code_from_int(fx_cmd), fx_param),)

            cell = Cell(note=note_str, instrument=inst_val, effects=fxs)
            if not cell.is_empty():
                cells[(row, ch)] = cell
                if retrig and inst_val is None and note_str != "off":
                    retriggers.add((row, ch))
                else:
                    retriggers.discard((row, ch))

            if single_cell_per_row or (chandef & 0x80):
                break
        if linedef & 0x80:
            break

    if r.tell() != pat_end:
        raise FormatError(f"Extraneous trailing bytes in RAD {label} ({pat_end - r.tell()} byte(s)).")
    return cells, retriggers


def _parse_v1_pattern(
    data: bytes,
    offset: int,
    *,
    min_offset: int,
    label: str,
) -> dict[tuple[int, int], Cell]:
    if offset < min_offset:
        raise FormatError(
            f"RAD v1 {label} offset {offset} points before pattern data start ({min_offset})."
        )
    if offset >= len(data):
        raise TruncatedDataError(f"RAD v1 {label} offset {offset} is past end of file ({len(data)}).")
    r = BinaryReader(data)
    r.seek(offset)
    cells: dict[tuple[int, int], Cell] = {}
    last_row = -1
    while True:
        if r.remaining < 1:
            raise TruncatedDataError(f"Truncated line header in RAD v1 {label}.")
        linedef = r.read_u8()
        row = linedef & 0x7F
        if row >= RAD_PATTERN_ROWS:
            raise FormatError(f"Invalid row index {row} in RAD v1 {label} (expected 0..63).")
        if row <= last_row:
            raise FormatError(f"Non-ascending or duplicate row {row} in RAD v1 {label} (previous={last_row}).")
        last_row = row
        seen_ch: set[int] = set()
        while True:
            if r.remaining < 3:
                raise TruncatedDataError(f"Truncated cell in RAD v1 {label}.")
            chandef = r.read_u8()
            ch = chandef & 0x0F
            if ch >= RAD_N_CHANNELS:
                raise FormatError(f"Invalid channel {ch} in RAD v1 {label} (expected 0..8).")
            if ch in seen_ch:
                raise FormatError(f"Duplicate channel {ch} on row {row} in RAD v1 {label}.")
            seen_ch.add(ch)
            b_note = r.read_u8()
            b_inst_fx = r.read_u8()
            note_str, _ = _decode_rad_note(b_note & 0x7F, strict=False)
            inst_num = (16 if (b_note & 0x80) else 0) | (b_inst_fx >> 4)
            if inst_num > RAD_MAX_INSTRUMENTS_V1:
                raise FormatError(f"Invalid RAD v1 instrument index {inst_num}.")
            inst_val = (inst_num - 1) if inst_num > 0 else None
            fx_cmd = b_inst_fx & 0x0F
            fxs: tuple[Effect | None, ...] = ()
            if fx_cmd != 0:
                if r.remaining < 1:
                    raise TruncatedDataError(f"Truncated effect parameter in RAD v1 {label}.")
                fx_param = min(99, r.read_u8())
                fxs = (Effect(rad_effect_code_from_int(fx_cmd), fx_param),)
            cell = Cell(note=note_str, instrument=inst_val, effects=fxs)
            if not cell.is_empty():
                cells[(row, ch)] = cell
            if chandef & 0x80:
                break
        if linedef & 0x80:
            break
    return cells


def _parse_rad_raw(data: bytes) -> dict[str, object]:
    """Parse and strictly validate a RAD v1.0 (``0x10``) or v2.1 (``0x21``) binary module."""
    if len(data) < 16:
        raise TruncatedDataError(f"Truncated RAD header ({len(data)} bytes; minimum 18).")
    if data[:16] != RAD_MAGIC:
        raise FormatError("Missing 'RAD by REALiTY!!' magic header.")
    if len(data) < 17:
        raise TruncatedDataError(f"Truncated RAD header ({len(data)} bytes; minimum 18).")

    ver_byte = data[16]
    if ver_byte not in (RAD_VERSION_10, RAD_VERSION_21):
        raise UnsupportedFormatError(
            f"Unsupported RAD format version 0x{ver_byte:02X} (supported: 0x10 v1.0 and 0x21 v2.1)."
        )
    if len(data) < 18:
        raise TruncatedDataError(f"Truncated RAD header ({len(data)} bytes; minimum 18).")
    is_v2 = ver_byte == RAD_VERSION_21

    r = BinaryReader(data)
    r.seek(17)
    flags = r.read_u8()
    if is_v2 and (flags & 0x80):
        raise FormatError(f"Invalid RAD v2 flags byte 0x{flags:02X} (bit 7 must be 0).")
    if (not is_v2) and (flags & 0x20):
        raise FormatError(f"Invalid RAD v1 flags byte 0x{flags:02X} (bit 5 must be 0).")

    speed = flags & 0x1F
    if speed < 1:
        raise FormatError("Invalid RAD initial speed 0 (expected 1..31).")
    slow_timer = bool(flags & 0x40)

    bpm: int | None = None
    if is_v2 and (flags & 0x20):
        if r.remaining < 2:
            raise TruncatedDataError("Truncated RAD v2 BPM field.")
        bpm_val = r.read_u16le()
        if not (RAD_MIN_BPM <= bpm_val <= RAD_MAX_BPM):
            raise FormatError(f"RAD BPM value {bpm_val} out of range {RAD_MIN_BPM}..{RAD_MAX_BPM}.")
        bpm = bpm_val

    description = ""
    if is_v2 or (flags & 0x80):
        nul_pos = data.find(b"\x00", r.tell())
        if nul_pos == -1:
            raise TruncatedDataError("Unterminated RAD description string.")
        desc_len = nul_pos - r.tell()
        if desc_len > _MAX_DESC_BYTES:
            raise FormatError(f"RAD description ({desc_len} bytes) exceeds {_MAX_DESC_BYTES}-byte limit.")
        description = decode_rad_description(data[r.tell() : nul_pos])
        r.seek(nul_pos + 1)

    # Instruments (strictly increasing in v2.1; unique arbitrary order in v1.0; terminated by 0)
    instruments: list[RADInstrument] = []
    last_inst = 0
    seen_insts: set[int] = set()
    max_inst_num = RAD_MAX_INSTRUMENTS if is_v2 else RAD_MAX_INSTRUMENTS_V1
    while True:
        if r.remaining < 1:
            raise TruncatedDataError("Truncated RAD instrument table.")
        inst_num = r.read_u8()
        if inst_num == 0:
            break
        if is_v2:
            if inst_num > max_inst_num or inst_num <= last_inst:
                raise FormatError(
                    f"Invalid or out-of-order RAD instrument number {inst_num} "
                    f"(previous={last_inst}, max={max_inst_num})."
                )
            last_inst = inst_num
        else:
            if inst_num > max_inst_num or inst_num in seen_insts:
                raise FormatError(
                    f"Invalid or duplicate RAD v1 instrument number {inst_num} (max={max_inst_num})."
                )
            seen_insts.add(inst_num)

        if is_v2:
            if r.remaining < 1:
                raise TruncatedDataError(f"Truncated RAD v2 instrument {inst_num} name length.")
            name_len = r.read_u8()
            if r.remaining < name_len + 1:
                raise TruncatedDataError(f"Truncated RAD v2 instrument {inst_num} name/algorithm.")
            name = r.read_bytes(name_len).decode("latin-1")
            alg_byte = r.read_u8()
            alg = alg_byte & 0x07
            pan0 = (alg_byte >> 3) & 0x03
            pan1 = (alg_byte >> 5) & 0x03
            has_riff = bool(alg_byte & 0x80)

            if alg == RAD_ALG_MIDI:
                if r.remaining < 6:
                    raise TruncatedDataError(f"Truncated RAD v2 MIDI instrument {inst_num}.")
                midi_bytes = r.read_bytes(6)
                if (midi_bytes[1] >> 4) != 0:
                    raise UnsupportedFormatError(
                        f"Unsupported RAD MIDI instrument version {midi_bytes[1] >> 4} in instrument {inst_num}."
                    )
                fb0, fb1, detune, riff_speed, vol = 0, 0, 0, 0, 64
                ops = [RADOPLOperator() for _ in range(4)]
            else:
                if r.remaining < 23:
                    raise TruncatedDataError(f"Truncated RAD v2 OPL instrument {inst_num}.")
                fb_byte = r.read_u8()
                fb0 = fb_byte & 0x0F
                fb1 = (fb_byte >> 4) & 0x0F
                det_riff = r.read_u8()
                detune = (det_riff >> 4) & 0x0F
                riff_speed = det_riff & 0x0F
                vol = r.read_u8()
                if vol > 64:
                    raise FormatError(f"Invalid RAD v2 instrument {inst_num} volume {vol} (expected 0..64).")
                ops = []
                for _ in range(4):
                    o0, o1, o2, o3, o4 = r.read_bytes(5)
                    ops.append(RADOPLOperator(reg_20=o0, reg_40=o1, reg_60=o2, reg_80=o3, reg_e0=o4))
                midi_bytes = b"\x00\x00\x00\x00\x00\x00"

            inst_riff: RADRiff | None = None
            if has_riff:
                r_cells, r_retrig = _parse_v2_pattern(
                    r, allow_chan_ge_9=False, label=f"instrument {inst_num} riff"
                )
                if r_cells:
                    inst_riff = RADRiff(cells=r_cells, retrigger_cells=r_retrig)

            instruments.append(
                RADInstrument(
                    index=inst_num,
                    name=name,
                    algorithm=alg,
                    panning=(pan0, pan1),
                    feedback=(fb0, fb1),
                    detune=detune,
                    riff_speed=riff_speed,
                    volume=vol,
                    operators=ops,
                    midi_data=midi_bytes,
                    riff=inst_riff,
                )
            )
        else:
            if r.remaining < 11:
                raise TruncatedDataError(f"Truncated RAD v1 instrument {inst_num}.")
            s = r.read_bytes(11)
            alg = s[8] & 0x01
            fb0 = (s[8] >> 1) & 0x07
            ops = [
                RADOPLOperator(reg_20=s[0], reg_40=s[2], reg_60=s[4], reg_80=s[6], reg_e0=s[9]),
                RADOPLOperator(reg_20=s[1], reg_40=s[3], reg_60=s[5], reg_80=s[7], reg_e0=s[10]),
                RADOPLOperator(reg_20=0, reg_40=0, reg_60=0, reg_80=0, reg_e0=0),
                RADOPLOperator(reg_20=0, reg_40=0, reg_60=0, reg_80=0, reg_e0=0),
            ]
            instruments.append(
                RADInstrument(
                    index=inst_num,
                    name="",
                    algorithm=alg,
                    panning=(0, 0),
                    feedback=(fb0, 0),
                    detune=0,
                    riff_speed=0,
                    volume=64,
                    operators=ops,
                )
            )

    if not is_v2 and len(instruments) > 1:
        instruments.sort(key=lambda ins: ins.index)

    # Order list (0..128 entries; 0x80 | target = jump marker)
    if r.remaining < 1:
        raise TruncatedDataError("Truncated RAD order list size.")
    order_size = r.read_u8()
    if order_size > RAD_MAX_ORDERS:
        raise FormatError(f"RAD order list size {order_size} out of range 0..{RAD_MAX_ORDERS}.")
    if r.remaining < order_size:
        raise TruncatedDataError("Truncated RAD order list entries.")
    raw_orders = list(r.read_bytes(order_size))
    max_pat = RAD_MAX_PATTERNS if is_v2 else RAD_MAX_PATTERNS_V1
    order_jumps: dict[int, int] = {}
    order_pats: list[int] = []
    for o_idx, entry in enumerate(raw_orders):
        if entry & 0x80:
            target = entry & 0x7F
            if target >= order_size:
                raise FormatError(
                    f"RAD order jump marker at position {o_idx} targets out-of-range order {target} (len={order_size})."
                )
            order_jumps[o_idx] = target
            order_pats.append(0)
        else:
            if entry >= max_pat:
                raise FormatError(f"RAD order entry {entry} at position {o_idx} exceeds max pattern {max_pat - 1}.")
            order_pats.append(entry)

    # Patterns
    patterns: dict[int, dict[tuple[int, int], Cell]] = {}
    retrigger_cells: dict[int, set[tuple[int, int]]] = {}
    if is_v2:
        while True:
            if r.remaining < 1:
                raise TruncatedDataError("Truncated RAD v2 pattern table.")
            pat_num = r.read_u8()
            if pat_num == 0xFF:
                break
            if pat_num >= RAD_MAX_PATTERNS:
                raise FormatError(f"Invalid RAD v2 pattern index {pat_num} (expected 0..99).")
            if pat_num in patterns:
                raise FormatError(f"Duplicate RAD v2 pattern index {pat_num}.")
            p_cells, p_retrig = _parse_v2_pattern(r, allow_chan_ge_9=False, label=f"pattern {pat_num}")
            patterns[pat_num] = p_cells
            if p_retrig:
                retrigger_cells[pat_num] = p_retrig
    else:
        if r.remaining < 64:
            raise TruncatedDataError("Truncated RAD v1 32-entry pattern offset table.")
        ptrs = [r.read_u16le() for _ in range(RAD_MAX_PATTERNS_V1)]
        pat_data_start = r.tell()
        v1_cache: dict[int, dict[tuple[int, int], Cell]] = {}
        for pat_num, ptr in enumerate(ptrs):
            if ptr != 0:
                if ptr not in v1_cache:
                    v1_cache[ptr] = _parse_v1_pattern(
                        data,
                        ptr,
                        min_offset=pat_data_start,
                        label=f"pattern {pat_num}",
                    )
                patterns[pat_num] = {k: v.copy() for k, v in v1_cache[ptr].items()}

    # Riffs (v2.1 only)
    riffs: dict[tuple[int, int], RADRiff] = {}
    if is_v2:
        seen_riff_ids: set[int] = set()
        while True:
            if r.remaining < 1:
                raise TruncatedDataError("Truncated RAD v2 riff table.")
            riff_id = r.read_u8()
            if riff_id == 0xFF:
                break
            riff_track = (riff_id >> 4) & 0x0F
            riff_chan = riff_id & 0x0F
            if riff_track >= RAD_MAX_RIFF_TRACKS or riff_chan == 0 or riff_chan > RAD_N_CHANNELS:
                raise FormatError(
                    f"Invalid RAD v2 riff ID 0x{riff_id:02X} (track={riff_track}, chan={riff_chan})."
                )
            if riff_id in seen_riff_ids:
                raise FormatError(f"Duplicate RAD v2 riff ID 0x{riff_id:02X}.")
            seen_riff_ids.add(riff_id)
            key = (riff_track, riff_chan)
            r_cells, r_retrig = _parse_v2_pattern(
                r,
                allow_chan_ge_9=True,
                single_cell_per_row=True,
                label=f"riff 0x{riff_id:02X}",
            )
            if r_cells:
                riffs[key] = RADRiff(cells=r_cells, retrigger_cells=r_retrig)

    return {
        "version_str": "2.1" if is_v2 else "1.0",
        "version_byte": ver_byte,
        "speed": speed,
        "slow_timer": slow_timer,
        "bpm": bpm,
        "description": description,
        "instruments": instruments,
        "order_pats": order_pats,
        "order_jumps": order_jumps,
        "patterns": patterns,
        "retrigger_cells": retrigger_cells,
        "riffs": riffs,
    }


def _scan_v2_pattern(
    data: bytes,
    pos: int,
    *,
    allow_chan_ge_9: bool,
    single_cell_per_row: bool = False,
    label: str,
) -> tuple[int, bool]:
    """Validate a RAD v2 pattern/riff byte-stream without allocating ``Cell`` or ``Effect`` objects."""
    n = len(data)
    if pos + 2 > n:
        raise TruncatedDataError(f"Truncated {label} size header in RAD module.")
    pat_size = data[pos] | (data[pos + 1] << 8)
    pos += 2
    if pat_size > n - pos:
        raise TruncatedDataError(f"Truncated {label} payload ({pat_size} bytes) in RAD module.")
    if pat_size == 0:
        raise TruncatedDataError(f"Empty 0-byte {label} payload in RAD v2 module.")
    pat_end = pos + pat_size

    has_nonempty = False
    seen_rows: set[int] | None = set() if single_cell_per_row else None
    while True:
        if pos >= pat_end:
            raise TruncatedDataError(f"Truncated line header in RAD {label}.")
        linedef = data[pos]
        pos += 1
        row = linedef & 0x7F
        if row >= RAD_PATTERN_ROWS:
            raise FormatError(f"Invalid row index {row} in RAD {label} (expected 0..63).")
        if seen_rows is not None:
            if row in seen_rows:
                raise FormatError(f"Duplicate row {row} in single-cell RAD channel {label}.")
            seen_rows.add(row)

        while True:
            if pos >= pat_end:
                raise TruncatedDataError(f"Truncated channel header in RAD {label}.")
            chandef = data[pos]
            pos += 1
            ch = chandef & 0x0F
            if not allow_chan_ge_9 and ch >= RAD_N_CHANNELS:
                raise FormatError(f"Invalid channel {ch} in RAD {label} (expected 0..8).")

            cell_nonempty = False
            if chandef & 0x40:
                if pos >= pat_end:
                    raise TruncatedDataError(f"Truncated note byte in RAD {label}.")
                notenum = data[pos] & 0x0F
                pos += 1
                if notenum == 0 or notenum in (13, 14):
                    raise FormatError(f"Invalid RAD v2 note number {notenum}.")
                cell_nonempty = True
            if chandef & 0x20:
                if pos >= pat_end:
                    raise TruncatedDataError(f"Truncated instrument byte in RAD {label}.")
                inst_raw = data[pos]
                pos += 1
                if inst_raw == 0 or inst_raw > RAD_MAX_INSTRUMENTS:
                    raise FormatError(f"Invalid instrument index {inst_raw} in RAD {label} (expected 1..127).")
                cell_nonempty = True
            if chandef & 0x10:
                if pos + 2 > pat_end:
                    raise TruncatedDataError(f"Truncated effect bytes in RAD {label}.")
                fx_cmd = data[pos]
                fx_param = data[pos + 1]
                pos += 2
                if fx_cmd > 31 or fx_param > 99:
                    raise FormatError(f"Invalid effect ({fx_cmd}, {fx_param}) in RAD {label}.")
                if fx_cmd != 0:
                    rad_effect_code_from_int(fx_cmd)
                    cell_nonempty = True
            if cell_nonempty:
                has_nonempty = True

            if single_cell_per_row or (chandef & 0x80):
                break
        if linedef & 0x80:
            break

    if pos != pat_end:
        raise FormatError(f"Extraneous trailing bytes in RAD {label} ({pat_end - pos} byte(s)).")
    return pos, has_nonempty


def _scan_v1_pattern(data: bytes, offset: int, *, min_offset: int, label: str) -> None:
    """Validate a RAD v1 pattern byte-stream without allocating ``Cell`` or ``Effect`` objects."""
    n = len(data)
    if offset < min_offset:
        raise FormatError(
            f"RAD v1 {label} offset {offset} points before pattern data start ({min_offset})."
        )
    if offset >= n:
        raise TruncatedDataError(f"RAD v1 {label} offset {offset} is past end of file ({n}).")
    pos = offset
    last_row = -1
    while True:
        if pos >= n:
            raise TruncatedDataError(f"Truncated line header in RAD v1 {label}.")
        linedef = data[pos]
        pos += 1
        row = linedef & 0x7F
        if row >= RAD_PATTERN_ROWS:
            raise FormatError(f"Invalid row index {row} in RAD v1 {label} (expected 0..63).")
        if row <= last_row:
            raise FormatError(f"Non-ascending or duplicate row {row} in RAD v1 {label} (previous={last_row}).")
        last_row = row
        seen_mask = 0
        while True:
            if pos + 3 > n:
                raise TruncatedDataError(f"Truncated cell in RAD v1 {label}.")
            chandef = data[pos]
            b_note = data[pos + 1]
            b_inst_fx = data[pos + 2]
            pos += 3
            ch = chandef & 0x0F
            if ch >= RAD_N_CHANNELS:
                raise FormatError(f"Invalid channel {ch} in RAD v1 {label} (expected 0..8).")
            ch_bit = 1 << ch
            if seen_mask & ch_bit:
                raise FormatError(f"Duplicate channel {ch} on row {row} in RAD v1 {label}.")
            seen_mask |= ch_bit
            inst_num = (16 if (b_note & 0x80) else 0) | (b_inst_fx >> 4)
            if inst_num > RAD_MAX_INSTRUMENTS_V1:
                raise FormatError(f"Invalid RAD v1 instrument index {inst_num}.")
            fx_cmd = b_inst_fx & 0x0F
            if fx_cmd != 0:
                if pos >= n:
                    raise TruncatedDataError(f"Truncated effect parameter in RAD v1 {label}.")
                pos += 1
                rad_effect_code_from_int(fx_cmd)
            if chandef & 0x80:
                break
        if linedef & 0x80:
            break


def _scan_rad_raw(data: bytes) -> dict[str, object]:
    """Structurally validate a RAD v1.0/v2.1 module and extract probe metadata without object allocations."""
    n = len(data)
    if n < 16:
        raise TruncatedDataError(f"Truncated RAD header ({n} bytes; minimum 18).")
    if data[:16] != RAD_MAGIC:
        raise FormatError("Missing 'RAD by REALiTY!!' magic header.")
    if n < 17:
        raise TruncatedDataError(f"Truncated RAD header ({n} bytes; minimum 18).")

    ver_byte = data[16]
    if ver_byte not in (RAD_VERSION_10, RAD_VERSION_21):
        raise UnsupportedFormatError(
            f"Unsupported RAD format version 0x{ver_byte:02X} (supported: 0x10 v1.0 and 0x21 v2.1)."
        )
    if n < 18:
        raise TruncatedDataError(f"Truncated RAD header ({n} bytes; minimum 18).")
    is_v2 = ver_byte == RAD_VERSION_21

    pos = 17
    flags = data[pos]
    pos += 1
    if is_v2 and (flags & 0x80):
        raise FormatError(f"Invalid RAD v2 flags byte 0x{flags:02X} (bit 7 must be 0).")
    if (not is_v2) and (flags & 0x20):
        raise FormatError(f"Invalid RAD v1 flags byte 0x{flags:02X} (bit 5 must be 0).")

    speed = flags & 0x1F
    if speed < 1:
        raise FormatError("Invalid RAD initial speed 0 (expected 1..31).")
    slow_timer = bool(flags & 0x40)

    bpm: int | None = None
    if is_v2 and (flags & 0x20):
        if pos + 2 > n:
            raise TruncatedDataError("Truncated RAD v2 BPM field.")
        bpm_val = data[pos] | (data[pos + 1] << 8)
        pos += 2
        if not (RAD_MIN_BPM <= bpm_val <= RAD_MAX_BPM):
            raise FormatError(f"RAD BPM value {bpm_val} out of range {RAD_MIN_BPM}..{RAD_MAX_BPM}.")
        bpm = bpm_val

    if is_v2 or (flags & 0x80):
        nul_pos = data.find(b"\x00", pos)
        if nul_pos == -1:
            raise TruncatedDataError("Unterminated RAD description string.")
        desc_len = nul_pos - pos
        if desc_len > _MAX_DESC_BYTES:
            raise FormatError(f"RAD description ({desc_len} bytes) exceeds {_MAX_DESC_BYTES}-byte limit.")
        if desc_len * 31 > _MAX_DESC_BYTES:
            decoded_len = 0
            for b in data[pos:nul_pos]:
                decoded_len += b if 0x02 <= b <= 0x1F else 1
                if decoded_len > _MAX_DESC_BYTES:
                    raise FormatError(f"RAD decoded description exceeds {_MAX_DESC_BYTES}-byte limit.")
        pos = nul_pos + 1

    n_instruments = 0
    last_inst = 0
    seen_insts: set[int] | None = None if is_v2 else set()
    max_inst_num = RAD_MAX_INSTRUMENTS if is_v2 else RAD_MAX_INSTRUMENTS_V1
    while True:
        if pos >= n:
            raise TruncatedDataError("Truncated RAD instrument table.")
        inst_num = data[pos]
        pos += 1
        if inst_num == 0:
            break
        if is_v2:
            if inst_num > max_inst_num or inst_num <= last_inst:
                raise FormatError(
                    f"Invalid or out-of-order RAD instrument number {inst_num} "
                    f"(previous={last_inst}, max={max_inst_num})."
                )
            last_inst = inst_num
            if pos >= n:
                raise TruncatedDataError(f"Truncated RAD v2 instrument {inst_num} name length.")
            name_len = data[pos]
            pos += 1
            if pos + name_len + 1 > n:
                raise TruncatedDataError(f"Truncated RAD v2 instrument {inst_num} name/algorithm.")
            pos += name_len
            alg_byte = data[pos]
            pos += 1
            alg = alg_byte & 0x07
            has_riff = bool(alg_byte & 0x80)
            if alg == RAD_ALG_MIDI:
                if pos + 6 > n:
                    raise TruncatedDataError(f"Truncated RAD v2 MIDI instrument {inst_num}.")
                if (data[pos + 1] >> 4) != 0:
                    raise UnsupportedFormatError(
                        f"Unsupported RAD MIDI instrument version {data[pos + 1] >> 4} in instrument {inst_num}."
                    )
                pos += 6
            else:
                if pos + 23 > n:
                    raise TruncatedDataError(f"Truncated RAD v2 OPL instrument {inst_num}.")
                vol = data[pos + 2]
                if vol > 64:
                    raise FormatError(f"Invalid RAD v2 instrument {inst_num} volume {vol} (expected 0..64).")
                pos += 23
            if has_riff:
                pos, _ = _scan_v2_pattern(data, pos, allow_chan_ge_9=False, label=f"instrument {inst_num} riff")
        else:
            assert seen_insts is not None
            if inst_num > max_inst_num or inst_num in seen_insts:
                raise FormatError(
                    f"Invalid or duplicate RAD v1 instrument number {inst_num} (max={max_inst_num})."
                )
            seen_insts.add(inst_num)
            if pos + 11 > n:
                raise TruncatedDataError(f"Truncated RAD v1 instrument {inst_num}.")
            pos += 11
        n_instruments += 1

    if pos >= n:
        raise TruncatedDataError("Truncated RAD order list size.")
    order_size = data[pos]
    pos += 1
    if order_size > RAD_MAX_ORDERS:
        raise FormatError(f"RAD order list size {order_size} out of range 0..{RAD_MAX_ORDERS}.")
    if pos + order_size > n:
        raise TruncatedDataError("Truncated RAD order list entries.")
    max_pat = RAD_MAX_PATTERNS if is_v2 else RAD_MAX_PATTERNS_V1
    for o_idx in range(order_size):
        entry = data[pos + o_idx]
        if entry & 0x80:
            target = entry & 0x7F
            if target >= order_size:
                raise FormatError(
                    f"RAD order jump marker at position {o_idx} targets out-of-range order {target} (len={order_size})."
                )
        elif entry >= max_pat:
            raise FormatError(f"RAD order entry {entry} at position {o_idx} exceeds max pattern {max_pat - 1}.")
    pos += order_size

    n_patterns = 0
    if is_v2:
        seen_pats: set[int] = set()
        while True:
            if pos >= n:
                raise TruncatedDataError("Truncated RAD v2 pattern table.")
            pat_num = data[pos]
            pos += 1
            if pat_num == 0xFF:
                break
            if pat_num >= RAD_MAX_PATTERNS:
                raise FormatError(f"Invalid RAD v2 pattern index {pat_num} (expected 0..99).")
            if pat_num in seen_pats:
                raise FormatError(f"Duplicate RAD v2 pattern index {pat_num}.")
            seen_pats.add(pat_num)
            pos, _ = _scan_v2_pattern(data, pos, allow_chan_ge_9=False, label=f"pattern {pat_num}")
        n_patterns = len(seen_pats)
    else:
        if pos + 64 > n:
            raise TruncatedDataError("Truncated RAD v1 32-entry pattern offset table.")
        pat_data_start = pos + 64
        validated_ptrs: set[int] = set()
        for pat_num in range(RAD_MAX_PATTERNS_V1):
            ptr = data[pos] | (data[pos + 1] << 8)
            pos += 2
            if ptr != 0:
                if ptr not in validated_ptrs:
                    _scan_v1_pattern(data, ptr, min_offset=pat_data_start, label=f"pattern {pat_num}")
                    validated_ptrs.add(ptr)
                n_patterns += 1

    n_riffs = 0
    if is_v2:
        seen_riffs: set[int] = set()
        while True:
            if pos >= n:
                raise TruncatedDataError("Truncated RAD v2 riff table.")
            riff_id = data[pos]
            pos += 1
            if riff_id == 0xFF:
                break
            riff_track = (riff_id >> 4) & 0x0F
            riff_chan = riff_id & 0x0F
            if riff_track >= RAD_MAX_RIFF_TRACKS or riff_chan == 0 or riff_chan > RAD_N_CHANNELS:
                raise FormatError(
                    f"Invalid RAD v2 riff ID 0x{riff_id:02X} (track={riff_track}, chan={riff_chan})."
                )
            if riff_id in seen_riffs:
                raise FormatError(f"Duplicate RAD v2 riff ID 0x{riff_id:02X}.")
            seen_riffs.add(riff_id)
            pos, has_cells = _scan_v2_pattern(
                data,
                pos,
                allow_chan_ge_9=True,
                single_cell_per_row=True,
                label=f"riff 0x{riff_id:02X}",
            )
            if has_cells:
                n_riffs += 1

    return {
        "version_str": "2.1" if is_v2 else "1.0",
        "version_byte": ver_byte,
        "speed": speed,
        "slow_timer": slow_timer,
        "bpm": bpm,
        "n_instruments": n_instruments,
        "n_orders": order_size,
        "n_patterns": n_patterns,
        "n_riffs": n_riffs,
    }


def is_valid_rad(data: bytes) -> bool:
    """Stage 1 format detector for Reality AdLib Tracker (``.rad`` v1.0 & v2.1) modules."""
    if len(data) < 18 or data[:16] != RAD_MAGIC or data[16] not in (RAD_VERSION_10, RAD_VERSION_21):
        return False
    try:
        _scan_rad_raw(data)
    except (FormatError, UnsupportedFormatError):
        return False
    return True


def is_damaged_rad(data: bytes) -> bool:
    """Stage 2 format detector recognizing damaged or unsupported-version ``.rad`` files."""
    return data.startswith(RAD_MAGIC)


def probe_rad(path: str, data: bytes) -> ProbeResult:
    """Lightweight structural probe for Reality AdLib Tracker (``.rad``) modules."""
    try:
        parsed = _scan_rad_raw(data)
    except UnsupportedFormatError as exc:
        ver_meta: dict[str, object] = {}
        if len(data) >= 17:
            ver_meta["version_byte"] = data[16]
        return ProbeResult(
            path=path,
            detected_format="rad",
            supported=False,
            loader=None,
            warnings=(),
            errors=(str(exc),),
            metadata=ver_meta,
        )
    except FormatError as exc:
        return ProbeResult(
            path=path,
            detected_format="rad",
            supported=False,
            loader=None,
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )

    bpm = parsed["bpm"]
    slow = parsed["slow_timer"]
    hz = RAD_SLOW_TIMER_HZ if slow else (RAD_DEFAULT_HZ if bpm is None else (int(bpm) * 2.0 / 5.0))  # type: ignore[call-overload]

    meta: dict[str, object] = {
        "version": parsed["version_str"],
        "version_byte": parsed["version_byte"],
        "n_channels": RAD_N_CHANNELS,
        "speed": parsed["speed"],
        "slow_timer": slow,
        "bpm": bpm,
        "tick_hz": hz,
        "n_instruments": parsed["n_instruments"],
        "n_orders": parsed["n_orders"],
        "n_patterns": parsed["n_patterns"],
        "n_riffs": parsed["n_riffs"],
    }
    return ProbeResult(
        path=path,
        detected_format="rad",
        supported=True,
        loader="RADSong",
        warnings=(),
        errors=(),
        metadata=meta,
    )


class _RADOrderMatrix(OrderMatrix):
    """OrderMatrix supporting RAD v2.1 0-order modules and keeping ``order_jumps`` synchronized."""

    __slots__ = ("_order_jumps",)

    def __init__(
        self,
        order_jumps: dict[int, int],
        n_channels: int,
        rows: Sequence[Sequence[int]],
        *,
        max_track_idx: int = RAD_MAX_PATTERNS - 1,
    ) -> None:
        self._order_jumps: dict[int, int] | None = None
        if len(rows) == 0:
            self._n_channels = validate_int(n_channels, min_value=1, name="n_channels")
            self._max_track_idx = validate_int(max_track_idx, min_value=0, name="max_track_idx")
            self._rows = []
            self._transposes = None
        else:
            super().__init__(n_channels, rows, supports_transposes=False, max_track_idx=max_track_idx)
        self._order_jumps = order_jumps

    def insert_order(
        self,
        order_idx: int,
        row: Sequence[int],
        *,
        transposes: Sequence[int] | None = None,
    ) -> None:
        old_len = len(self._rows)
        super().insert_order(order_idx, row, transposes=transposes)
        if self._order_jumps is not None and self._order_jumps:
            updated: dict[int, int] = {}
            for k, t in self._order_jumps.items():
                nk = k + 1 if k >= order_idx else k
                nt = min(RAD_MAX_ORDERS - 1, t + 1) if order_idx <= t < old_len else t
                updated[nk] = nt
            self._order_jumps.clear()
            self._order_jumps.update(updated)

    def remove_order(self, order_idx: int) -> None:
        old_len = len(self._rows)
        super().remove_order(order_idx)
        if self._order_jumps is not None and self._order_jumps:
            new_len = len(self._rows)
            updated: dict[int, int] = {}
            for k, t in self._order_jumps.items():
                if k == order_idx:
                    continue
                nk = k - 1 if k > order_idx else k
                if t >= old_len:
                    nt = t
                elif t > order_idx:
                    nt = t - 1
                elif t == order_idx:
                    nt = min(t, new_len - 1)
                else:
                    nt = t
                if 0 <= nt < RAD_MAX_ORDERS:
                    updated[nk] = nt
            self._order_jumps.clear()
            self._order_jumps.update(updated)

    def duplicate_order(self, order_idx: int, *, insert_at: int | None = None) -> int:
        old_len = len(self._rows)
        src_jump = self._order_jumps.get(order_idx) if self._order_jumps is not None else None
        dst = super().duplicate_order(order_idx, insert_at=insert_at)
        if self._order_jumps is not None and src_jump is not None:
            nt = min(RAD_MAX_ORDERS - 1, src_jump + 1) if dst <= src_jump < old_len else src_jump
            self._order_jumps[dst] = nt
        return dst

    def copy(self) -> OrderMatrix:
        if not self._rows:
            return _RADOrderMatrix({}, self._n_channels, [], max_track_idx=self._max_track_idx)
        return super().copy()


def load_rad_into(song: RADSong, data: bytes) -> None:
    """Parse a RAD v1.0 or v2.1 binary buffer into ``song``."""
    parsed = _parse_rad_raw(data)

    ver_str = str(parsed["version_str"])
    speed = int(parsed["speed"])  # type: ignore[call-overload]
    slow_timer = bool(parsed["slow_timer"])
    bpm = parsed["bpm"]
    assert bpm is None or isinstance(bpm, int)
    description = str(parsed["description"])
    instruments = parsed["instruments"]
    order_pats = parsed["order_pats"]
    order_jumps = parsed["order_jumps"]
    patterns = parsed["patterns"]
    retrigger_cells = parsed["retrigger_cells"]
    riffs = parsed["riffs"]
    assert isinstance(instruments, list)
    assert isinstance(order_pats, list)
    assert isinstance(order_jumps, dict)
    assert isinstance(patterns, dict)
    assert isinstance(retrigger_cells, dict)
    assert isinstance(riffs, dict)

    tracks: list[dict[int, Track]] = [{} for _ in range(RAD_N_CHANNELS)]
    for pat_idx, pat_cells in patterns.items():
        per_ch: list[dict[int, Cell]] = [{} for _ in range(RAD_N_CHANNELS)]
        for (row, ch), cell in pat_cells.items():
            per_ch[ch][row] = cell
        for ch in range(RAD_N_CHANNELS):
            if per_ch[ch]:
                tracks[ch][pat_idx] = Track._from_cells(RAD_PATTERN_ROWS, per_ch[ch])

    jumps_copy = dict(order_jumps)
    order_rows = [[p] * RAD_N_CHANNELS for p in order_pats]
    orders = _RADOrderMatrix(jumps_copy, RAD_N_CHANNELS, order_rows, max_track_idx=RAD_MAX_PATTERNS - 1)
    tick_hz = RAD_SLOW_TIMER_HZ if slow_timer else (RAD_DEFAULT_HZ if bpm is None else (bpm * 2.0 / 5.0))

    sub = Subsong(
        RAD_N_CHANNELS,
        n_rows=RAD_PATTERN_ROWS,
        name="",
        orders=orders,
        tracks=tracks,
        shared_track_pool=False,
        effect_columns=[1] * RAD_N_CHANNELS,
        tick_hz=tick_hz,
        speeds=[speed],
        highlight_a=4,
        highlight_b=16,
        channel_names=list(RAD_CHANNEL_NAMES),
        supports_transposes=False,
        restart_order=0,
        max_track_idx=RAD_MAX_PATTERNS - 1,
    )

    song.title = ""
    song.author = ""
    song.system = "DOS OPL2/OPL3 (YM3812/YMF262)"
    song.tracker = "Reality AdLib Tracker"
    song._source_version = ver_str
    song._speed = speed
    song._slow_timer = slow_timer
    song._bpm = bpm
    song.description = description
    song.instruments = list(instruments)
    song.wavetables = []
    song.samples = []
    song.order_jumps = jumps_copy
    song.retrigger_cells = {k: set(v) for k, v in retrigger_cells.items()}
    song.riffs = dict(riffs)
    song.subsongs = [sub]
    song.current_subsong = 0
    song.load_warnings = []


def _validate_retrigger_set(
    retriggers: object,
    *,
    max_ch: int,
    label: str,
) -> set[tuple[int, int]]:
    if not isinstance(retriggers, set):
        raise FormatError(f"Expected set for retrigger_cells in RAD {label}, got {type(retriggers).__name__}.")
    validated: set[tuple[int, int]] = set()
    for coord in retriggers:
        if not isinstance(coord, tuple) or len(coord) != 2:
            raise FormatError(f"Invalid retrigger coordinate {coord!r} in RAD {label}.")
        try:
            r_i = validate_int(coord[0], min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="retrigger row")
            c_i = validate_int(coord[1], min_value=0, max_value=max_ch, name="retrigger channel")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        validated.add((r_i, c_i))
    return validated


def _serialize_v2_pattern_cells(
    cells: dict[tuple[int, int], Cell],
    retriggers: set[tuple[int, int]],
    *,
    allow_chan_ge_9: bool,
    single_cell_per_row: bool = False,
    label: str,
) -> bytes:
    max_ch = 15 if allow_chan_ge_9 else (RAD_N_CHANNELS - 1)
    valid_retriggers = _validate_retrigger_set(retriggers, max_ch=max_ch, label=label)

    by_row: dict[int, list[tuple[int, Cell, list[Effect]]]] = {}
    for key, cell in cells.items():
        if not isinstance(key, tuple) or len(key) != 2:
            raise FormatError(f"Invalid cell coordinate {key!r} in RAD {label}.")
        try:
            row = validate_int(key[0], min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="row")
            ch = validate_int(key[1], min_value=0, max_value=max_ch, name="channel")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if not isinstance(cell, Cell):
            raise FormatError(f"Expected Cell at ({row}, {ch}) in RAD {label}, got {type(cell).__name__}.")
        if not isinstance(cell.note, str):
            raise FormatError(f"Expected str for cell.note at ({row}, {ch}) in RAD {label}, got {type(cell.note).__name__}.")
        if cell.volume is not None:
            raise FormatError(f"RAD does not have a cell volume column (use Cxx effect) at ({row}, {ch}) in {label}.")
        if not isinstance(cell.effects, (tuple, list)):
            raise FormatError(
                f"Expected tuple/list for cell.effects at ({row}, {ch}) in RAD {label}, got {type(cell.effects).__name__}."
            )
        non_empty_fxs: list[Effect] = []
        for fx in cell.effects:
            if fx is None:
                continue
            if not isinstance(fx, Effect):
                raise FormatError(f"Expected Effect at ({row}, {ch}) in {label}, got {type(fx).__name__}.")
            non_empty_fxs.append(fx)
        if len(non_empty_fxs) > 1:
            raise FormatError(f"RAD supports at most 1 effect per cell at ({row}, {ch}) in {label}.")
        has_note = bool(cell.note)
        has_inst = cell.instrument is not None
        has_fx = len(non_empty_fxs) == 1
        if not has_note and not has_inst and not has_fx:
            continue
        by_row.setdefault(row, []).append((ch, cell, non_empty_fxs))

    if not by_row:
        return b""

    w = BinaryWriter()
    sorted_rows = sorted(by_row)
    for r_pos, row in enumerate(sorted_rows):
        is_last_row = r_pos == len(sorted_rows) - 1
        ch_entries = sorted(by_row[row], key=lambda pair: pair[0])
        if single_cell_per_row and len(ch_entries) > 1:
            raise FormatError(
                f"RAD channel {label} supports at most 1 cell per row, found {len(ch_entries)} on row {row}."
            )
        w.write_u8(row | (0x80 if is_last_row else 0))
        for c_pos, (ch, cell, non_empty_fxs) in enumerate(ch_entries):
            is_last_ch = c_pos == len(ch_entries) - 1
            has_note = bool(cell.note)
            has_inst = cell.instrument is not None
            has_fx = len(non_empty_fxs) == 1

            chandef = ch
            if is_last_ch:
                chandef |= 0x80
            if has_note:
                chandef |= 0x40
            if has_inst:
                chandef |= 0x20
            if has_fx:
                chandef |= 0x10
            w.write_u8(chandef)

            if has_note:
                retrig = (row, ch) in valid_retriggers and not has_inst and cell.note != "off"
                w.write_u8(_encode_rad_note(cell.note, retrigger=retrig))
            if has_inst:
                try:
                    inst_0 = validate_int(
                        cell.instrument, min_value=0, max_value=RAD_MAX_INSTRUMENTS - 1, name="cell.instrument"
                    )
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc
                w.write_u8(inst_0 + 1)
            if has_fx:
                fx = non_empty_fxs[0]
                try:
                    cmd_i, param_i = validate_rad_effect(fx)
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc
                w.write_u8(cmd_i)
                w.write_u8(param_i)

    payload = w.to_bytes()
    if len(payload) > 0xFFFF:
        raise FormatError(f"RAD {label} payload ({len(payload)} bytes) exceeds 65535-byte limit.")
    return payload


def serialize_rad(song: RADSong) -> bytes:
    """Serialize ``song`` into canonical Reality AdLib Tracker v2.1 (``0x21``) bytes."""
    if not isinstance(song.subsongs, list) or len(song.subsongs) != 1:
        raise FormatError("RAD requires exactly 1 subsong.")
    sub = song.subsongs[0]
    if not isinstance(sub, Subsong):
        raise FormatError(f"Expected Subsong at subsongs[0], got {type(sub).__name__}.")
    if not isinstance(sub.orders, OrderMatrix):
        raise FormatError(f"RAD requires an OrderMatrix, got {type(sub.orders).__name__}.")
    try:
        sub_n_ch = sub.n_channels
        ord_n_ch = sub.orders.n_channels
    except (TypeError, ValueError, AttributeError) as exc:
        raise FormatError(f"Corrupted RAD Subsong/OrderMatrix: {exc}") from exc
    if isinstance(sub_n_ch, bool) or sub_n_ch != RAD_N_CHANNELS:
        raise FormatError(f"RAD requires {RAD_N_CHANNELS} channels, got {sub_n_ch}.")
    if isinstance(ord_n_ch, bool) or ord_n_ch != RAD_N_CHANNELS:
        raise FormatError(f"RAD requires a {RAD_N_CHANNELS}-channel OrderMatrix, got {ord_n_ch}.")
    if not isinstance(sub.tracks, list) or len(sub.tracks) != RAD_N_CHANNELS:
        raise FormatError(f"RAD requires {RAD_N_CHANNELS} channel track banks.")
    if not isinstance(song.instruments, list) or len(song.instruments) > RAD_MAX_INSTRUMENTS:
        raise FormatError(f"RAD supports 0..{RAD_MAX_INSTRUMENTS} instruments.")
    if not isinstance(song.order_jumps, dict):
        raise FormatError("Expected dict for song.order_jumps.")
    if not isinstance(song.riffs, dict):
        raise FormatError("Expected dict for song.riffs.")
    if not isinstance(song.retrigger_cells, dict):
        raise FormatError("Expected dict for song.retrigger_cells.")

    try:
        speed = validate_int(song.speed, min_value=1, max_value=31, name="speed")
        slow_timer = validate_bool(song.slow_timer, name="slow_timer")
        bpm = None if song.bpm is None else validate_int(song.bpm, min_value=RAD_MIN_BPM, max_value=RAD_MAX_BPM, name="bpm")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    desc_bytes = encode_rad_description(song.description)

    w = BinaryWriter()
    w.write_bytes(RAD_MAGIC)
    w.write_u8(RAD_VERSION_21)
    flags = speed | (0x40 if slow_timer else 0) | (0x20 if bpm is not None else 0)
    w.write_u8(flags)
    if bpm is not None:
        w.write_u16le(bpm)
    w.write_bytes(desc_bytes)
    w.write_u8(0)

    # Instruments (sorted by 1-based slot index)
    inst_map: dict[int, RADInstrument] = {}
    for ins in song.instruments:
        if not isinstance(ins, RADInstrument):
            raise FormatError(f"Expected RADInstrument, got {type(ins).__name__}.")
        try:
            idx = validate_int(ins.index, min_value=1, max_value=RAD_MAX_INSTRUMENTS, name="instrument.index")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if idx in inst_map:
            raise FormatError(f"Duplicate RAD instrument index {idx}.")
        inst_map[idx] = ins

    for idx in sorted(inst_map):
        ins = inst_map[idx]
        if not isinstance(ins.name, str):
            raise FormatError(f"Expected str for instrument[{idx}].name.")
        try:
            name_bytes = ins.name.encode("latin-1")
        except UnicodeEncodeError as exc:
            raise FormatError(f"RAD instrument[{idx}].name contains non-Latin-1 characters: {exc}") from exc
        if len(name_bytes) > 255:
            raise FormatError(f"RAD instrument[{idx}].name exceeds 255 bytes.")

        try:
            alg = validate_int(ins.algorithm, min_value=0, max_value=7, name="algorithm")
            if not isinstance(ins.panning, (tuple, list)) or len(ins.panning) != 2:
                raise ValueError("panning must be a 2-tuple of ints (0..3).")
            pan0 = validate_int(ins.panning[0], min_value=0, max_value=3, name="panning[0]")
            pan1 = validate_int(ins.panning[1], min_value=0, max_value=3, name="panning[1]")
            if not isinstance(ins.feedback, (tuple, list)) or len(ins.feedback) != 2:
                raise ValueError("feedback must be a 2-tuple of ints (0..15).")
            fb0 = validate_int(ins.feedback[0], min_value=0, max_value=15, name="feedback[0]")
            fb1 = validate_int(ins.feedback[1], min_value=0, max_value=15, name="feedback[1]")
            det = validate_int(ins.detune, min_value=0, max_value=15, name="detune")
            rspd = validate_int(ins.riff_speed, min_value=0, max_value=15, name="riff_speed")
            vol = validate_int(ins.volume, min_value=0, max_value=64, name="volume")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc

        riff_payload = b""
        if ins.riff is not None:
            if not isinstance(ins.riff, RADRiff):
                raise FormatError(f"Expected RADRiff for instrument[{idx}].riff, got {type(ins.riff).__name__}.")
            if not isinstance(ins.riff.cells, dict) or not isinstance(ins.riff.retrigger_cells, set):
                raise FormatError(f"Corrupted RADRiff containers on instrument[{idx}].")
            riff_payload = _serialize_v2_pattern_cells(
                ins.riff.cells,
                ins.riff.retrigger_cells,
                allow_chan_ge_9=False,
                label=f"instrument {idx} riff",
            )
            if not riff_payload:
                raise FormatError(
                    f"RAD instrument {idx} has an empty attached RADRiff; set instrument.riff = None instead."
                )

        alg_byte = alg | (pan0 << 3) | (pan1 << 5) | (0x80 if riff_payload else 0)
        w.write_u8(idx)
        w.write_u8(len(name_bytes))
        if name_bytes:
            w.write_bytes(name_bytes)
        w.write_u8(alg_byte)

        if alg == RAD_ALG_MIDI:
            if not isinstance(ins.midi_data, bytes) or len(ins.midi_data) != 6:
                raise FormatError(f"RAD MIDI instrument {idx} midi_data must be 6 bytes.")
            if (ins.midi_data[1] >> 4) != 0:
                raise FormatError(f"Unsupported RAD MIDI instrument version {ins.midi_data[1] >> 4}.")
            w.write_bytes(ins.midi_data)
        else:
            if not isinstance(ins.operators, list) or len(ins.operators) != 4:
                raise FormatError(f"RAD OPL instrument {idx} requires 4 RADOPLOperator entries.")
            w.write_u8(fb0 | (fb1 << 4))
            w.write_u8((det << 4) | rspd)
            w.write_u8(vol)
            for op_i, op in enumerate(ins.operators):
                if not isinstance(op, RADOPLOperator):
                    raise FormatError(f"Expected RADOPLOperator at instrument[{idx}].operators[{op_i}].")
                try:
                    w.write_u8(validate_int(op.reg_20, min_value=0, max_value=255, name="reg_20"))
                    w.write_u8(validate_int(op.reg_40, min_value=0, max_value=255, name="reg_40"))
                    w.write_u8(validate_int(op.reg_60, min_value=0, max_value=255, name="reg_60"))
                    w.write_u8(validate_int(op.reg_80, min_value=0, max_value=255, name="reg_80"))
                    w.write_u8(validate_int(op.reg_e0, min_value=0, max_value=255, name="reg_e0"))
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc

        if riff_payload:
            w.write_u16le(len(riff_payload))
            w.write_bytes(riff_payload)
    w.write_u8(0)  # end of instrument list

    # Order list (0..128 entries)
    try:
        n_orders = validate_int(sub.n_orders, min_value=0, max_value=RAD_MAX_ORDERS, name="n_orders")
    except (TypeError, ValueError, AttributeError) as exc:
        raise FormatError(f"Invalid RAD order list length: {exc}") from exc

    validated_jumps: dict[int, int] = {}
    for k, target in song.order_jumps.items():
        if n_orders == 0:
            raise FormatError("RAD order_jumps cannot be non-empty when order list length is 0.")
        try:
            o_idx = validate_int(k, min_value=0, max_value=n_orders - 1, name="order_jump_pos")
            t_idx = validate_int(target, min_value=0, max_value=n_orders - 1, name="order_jump_target")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        validated_jumps[o_idx] = t_idx

    w.write_u8(n_orders)
    for o in range(n_orders):
        if o in validated_jumps:
            w.write_u8(0x80 | validated_jumps[o])
        else:
            try:
                p0 = validate_int(sub.orders.get(o, 0), min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="order pattern")
            except (TypeError, ValueError, IndexError) as exc:
                raise FormatError(f"Invalid RAD order {o} entry: {exc}") from exc
            for ch in range(1, RAD_N_CHANNELS):
                try:
                    pc = validate_int(
                        sub.orders.get(o, ch), min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="order pattern"
                    )
                except (TypeError, ValueError, IndexError) as exc:
                    raise FormatError(f"Invalid RAD order {o} ch {ch} entry: {exc}") from exc
                if pc != p0:
                    raise FormatError(
                        f"RAD uses whole-pattern orders, but order {o} has ch 0 -> pattern {p0} and ch {ch} -> pattern {pc}."
                    )
            w.write_u8(p0)

    # Validate all retrigger_cells entries upfront (reject bool keys/coords and out-of-range indices)
    validated_retriggers: dict[int, set[tuple[int, int]]] = {}
    for rt_k, rt_val in song.retrigger_cells.items():
        try:
            rt_pat = validate_int(rt_k, min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="retrigger pattern_idx")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        validated_retriggers[rt_pat] = _validate_retrigger_set(
            rt_val, max_ch=RAD_N_CHANNELS - 1, label=f"pattern {rt_pat}"
        )

    # Gather non-empty patterns across all 9 channel banks
    pat_cells_map: dict[int, dict[tuple[int, int], Cell]] = {}
    for ch in range(RAD_N_CHANNELS):
        bank = sub.tracks[ch]
        if not isinstance(bank, dict):
            raise FormatError(f"Expected dict for subsong.tracks[{ch}].")
        for pat_k, tr in bank.items():
            try:
                p_idx = validate_int(pat_k, min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="pattern_idx")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            if not isinstance(tr, Track):
                raise FormatError(f"Expected Track at ch {ch} pattern {p_idx}, got {type(tr).__name__}.")
            try:
                validate_int(tr.n_rows, min_value=0, max_value=RAD_PATTERN_ROWS, name="track.n_rows")
                nonempty = list(tr.iter_nonempty())
            except (TypeError, ValueError, AttributeError) as exc:
                raise FormatError(f"Corrupted Track at ch {ch} pattern {p_idx}: {exc}") from exc
            for row_idx, cell in nonempty:
                pat_cells_map.setdefault(p_idx, {})[(row_idx, ch)] = cell

    for p_idx in sorted(pat_cells_map):
        p_payload = _serialize_v2_pattern_cells(
            pat_cells_map[p_idx],
            validated_retriggers.get(p_idx, set()),
            allow_chan_ge_9=False,
            label=f"pattern {p_idx}",
        )
        if p_payload:
            w.write_u8(p_idx)
            w.write_u16le(len(p_payload))
            w.write_bytes(p_payload)
    w.write_u8(0xFF)  # end of patterns

    # Channel riffs (riff_track 0..9, riff_chan 1..9)
    riff_entries: list[tuple[int, RADRiff]] = []
    seen_riff_ids: set[int] = set()
    for r_key, riff_obj in song.riffs.items():
        if not isinstance(r_key, tuple) or len(r_key) != 2:
            raise FormatError(f"Invalid RAD riff key {r_key!r}; expected (riff_track 0..9, riff_chan 1..9).")
        try:
            rt_i = validate_int(r_key[0], min_value=0, max_value=RAD_MAX_RIFF_TRACKS - 1, name="riff_track")
            rc_i = validate_int(r_key[1], min_value=1, max_value=RAD_N_CHANNELS, name="riff_channel")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if not isinstance(riff_obj, RADRiff):
            raise FormatError(f"Expected RADRiff at riffs[{r_key!r}], got {type(riff_obj).__name__}.")
        if not isinstance(riff_obj.cells, dict) or not isinstance(riff_obj.retrigger_cells, set):
            raise FormatError(f"Corrupted RADRiff containers at riffs[{r_key!r}].")
        rid = (rt_i << 4) | rc_i
        if rid in seen_riff_ids:
            raise FormatError(f"Duplicate RAD riff ID 0x{rid:02X}.")
        seen_riff_ids.add(rid)
        riff_entries.append((rid, riff_obj))

    riff_entries.sort(key=lambda pair: pair[0])
    for rid, riff_obj in riff_entries:
        r_payload = _serialize_v2_pattern_cells(
            riff_obj.cells,
            riff_obj.retrigger_cells,
            allow_chan_ge_9=True,
            single_cell_per_row=True,
            label=f"riff 0x{rid:02X}",
        )
        if not r_payload:
            raise FormatError(f"RAD riff 0x{rid:02X} is empty; remove it from song.riffs instead.")
        w.write_u8(rid)
        w.write_u16le(len(r_payload))
        w.write_bytes(r_payload)
    w.write_u8(0xFF)  # end of riffs

    return w.to_bytes()
