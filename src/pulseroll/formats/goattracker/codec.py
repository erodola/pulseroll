"""Binary parser, two-stage probe, and canonical ``GTS5`` serializer for GoatTracker 2 (``.sng``)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..._binary import BinaryReader, BinaryWriter
from ..._validation import HEX_DIGITS_UPPER, note_to_semitone, semitone_to_note, validate_int
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Subsong, Track
from .instruments import (
    DEFAULT_GT_PAL_HZ,
    DEFAULT_GT_PATTERN_ROWS,
    DEFAULT_GT_TEMPO,
    MAX_GT_HEADER_STR_LEN,
    MAX_GT_INSTR_NAME_LEN,
    MAX_GT_INSTRUMENTS,
    MAX_GT_ORDER_BYTES,
    MAX_GT_PATTERN_ROWS,
    MAX_GT_PATTERNS,
    MAX_GT_SONGS,
    MAX_GT_TABLE_LEN,
    GoatInstrument,
    GoatOrderList,
    GoatOrderStep,
    GoatTableEntry,
)

if TYPE_CHECKING:
    from .song import GoatTrackerSong

__all__ = [
    "GT2_SUPPORTED_MAGICS",
    "GT_ALL_MAGICS",
    "build_subsong_orders",
    "is_damaged_goattracker",
    "is_valid_goattracker",
    "load_goattracker_into",
    "probe_goattracker",
    "serialize_goattracker",
]

GT2_SUPPORTED_MAGICS: frozenset[bytes] = frozenset({b"GTS2", b"GTS3", b"GTS4", b"GTS5"})
GT_ALL_MAGICS: frozenset[bytes] = GT2_SUPPORTED_MAGICS | {b"GTS!"}

_REPEAT_BASE = 0xD0
_REPEAT_END = 0xDF
_TRANS_DOWN = 0xE0
_TRANS_ZERO = 0xF0
_TRANS_MAX = 0xFE
_LOOP_SONG = 0xFF

_FIRST_NOTE = 0x60
_LAST_NOTE = 0xBC
_NOTE_REST = 0xBD
_NOTE_KEYOFF = 0xBE
_NOTE_KEYON = 0xBF
_END_PATT = 0xFF

_GTULTRA_CHUNK_IDS: frozenset[int] = frozenset({0x1F, 0x9A, 0x9B})

_CMD_PORTAUP = 1
_CMD_PORTADOWN = 2
_CMD_TONEPORTA = 3
_CMD_VIBRATO = 4
_CMD_FUNKTEMPO = 14


def _intern_speed_table_entry(speed_table: list[GoatTableEntry], data: int, mode: str) -> int:
    """Convert a ``GTS2`` inline speed/vibrato/funktempo byte into a 1-based speed-table pointer."""
    if data == 0:
        return 0
    if mode == "finevib":
        left = (data & 0x70) >> 4
        right = ((data & 0x0F) << 4) | ((data & 0x80) >> 4)
    elif mode == "nofinevib":
        left = (data & 0xF0) >> 4
        right = (data & 0x0F) << 4
    elif mode == "funktempo":
        left = (data & 0xF0) >> 4
        right = data & 0x0F
    elif mode == "portamento":
        left = (data << 2) >> 8
        right = (data << 2) & 0xFF
    else:  # pragma: no cover - defensive
        raise ValueError(f"Unknown speedtable mode {mode!r}.")

    for idx, entry in enumerate(speed_table):
        if entry.left == left and entry.right == right:
            return idx + 1
    if len(speed_table) < MAX_GT_TABLE_LEN:
        speed_table.append(GoatTableEntry(left=left, right=right))
        return len(speed_table)
    return 0


def _decode_order_list(raw: bytes, *, sub_idx: int, ch_idx: int) -> GoatOrderList:
    """Decode one channel's raw GoatTracker 2 order stream (``length + 1`` bytes)."""
    if len(raw) < 2:
        raise FormatError(f"GoatTracker order list (subsong {sub_idx}, ch {ch_idx}) is too short ({len(raw)} bytes).")
    end_marker = raw[-2]
    loop_offset = raw[-1]
    if end_marker != _LOOP_SONG:
        raise FormatError(
            f"GoatTracker order list (subsong {sub_idx}, ch {ch_idx}) missing 0xFF end marker "
            f"(got 0x{end_marker:02X})."
        )
    body = raw[:-2]

    steps: list[GoatOrderStep] = []
    offset_to_target: dict[int, tuple[int, int]] = {}
    trailing_transpose: int | None = None
    pos = 0
    n_body = len(body)
    while pos < n_body:
        step_idx = len(steps)
        step_start = pos
        transpose: int | None = None
        repeat = 1
        tr_pos: int | None = None
        rep_pos: int | None = None

        while pos < n_body:
            b = body[pos]
            if _TRANS_DOWN <= b <= _TRANS_MAX:
                transpose = b - _TRANS_ZERO
                tr_pos = pos
                pos += 1
            elif _REPEAT_BASE <= b <= _REPEAT_END:
                repeat = 17 if b == _REPEAT_BASE else (b - _REPEAT_BASE) + 1
                rep_pos = pos
                pos += 1
            else:
                break

        if pos >= n_body:
            # Trailing modifier byte(s) before 0xFF (e.g. sticky transpose reset before loop).
            trailing_transpose = transpose
            break

        pat = body[pos]
        if pat >= MAX_GT_PATTERNS:
            raise FormatError(
                f"GoatTracker order list (subsong {sub_idx}, ch {ch_idx}) has invalid byte 0x{pat:02X} at offset {pos}."
            )
        pat_pos = pos
        pos += 1

        has_tr = transpose is not None
        has_rep = repeat > 1
        rep_first = has_tr and has_rep and (rep_pos is not None and tr_pos is not None and rep_pos < tr_pos)
        step_enc_len = 1 + (1 if has_tr else 0) + (1 if has_rep else 0)

        for raw_p in range(step_start, pat_pos + 1):
            if raw_p == pat_pos:
                sub_off = step_enc_len - 1
            elif rep_first:
                if rep_pos is not None and raw_p <= rep_pos:
                    sub_off = 0
                elif tr_pos is not None and raw_p <= tr_pos:
                    sub_off = 1
                else:
                    sub_off = step_enc_len - 1
            else:
                if has_tr and tr_pos is not None and raw_p <= tr_pos:
                    sub_off = 0
                elif has_rep and rep_pos is not None and raw_p <= rep_pos:
                    sub_off = 1 if has_tr else 0
                else:
                    sub_off = step_enc_len - 1
            offset_to_target[raw_p] = (step_idx, sub_off)

        steps.append(
            GoatOrderStep(
                pattern=pat,
                repeat=repeat,
                transpose=transpose,
                repeat_before_transpose=rep_first,
            )
        )

    if loop_offset >= n_body:
        loop_step = len(steps)
        loop_prefix_skip = 0
    elif loop_offset in offset_to_target:
        loop_step, loop_prefix_skip = offset_to_target[loop_offset]
    else:
        loop_step = len(steps)
        loop_prefix_skip = 0
    return GoatOrderList(
        steps=steps,
        loop_step=loop_step,
        trailing_transpose=trailing_transpose,
        loop_prefix_skip=loop_prefix_skip,
    )


def _encode_order_list(order_list: GoatOrderList, *, sub_idx: int, ch_idx: int) -> bytes:
    """Serialize a :class:`GoatOrderList` into ``[length, ...body, 0xFF, loop_offset]``."""
    if not isinstance(order_list, GoatOrderList):
        raise FormatError(
            f"Expected GoatOrderList at order_lists[{sub_idx}][{ch_idx}], got {type(order_list).__name__}."
        )
    if not isinstance(order_list.steps, list):
        raise FormatError(f"Expected list for order_lists[{sub_idx}][{ch_idx}].steps.")
    try:
        loop_step = validate_int(
            order_list.loop_step,
            min_value=0,
            max_value=len(order_list.steps),
            name=f"order_lists[{sub_idx}][{ch_idx}].loop_step",
        )
        trailing_tr = (
            None
            if order_list.trailing_transpose is None
            else validate_int(
                order_list.trailing_transpose,
                min_value=-16,
                max_value=14,
                name=f"order_lists[{sub_idx}][{ch_idx}].trailing_transpose",
            )
        )
        loop_prefix_skip = validate_int(
            order_list.loop_prefix_skip,
            min_value=0,
            max_value=2,
            name=f"order_lists[{sub_idx}][{ch_idx}].loop_prefix_skip",
        )
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    body = bytearray()
    step_offsets: list[int] = []
    step_prefix_lens: list[int] = []
    for s_idx, step in enumerate(order_list.steps):
        if not isinstance(step, GoatOrderStep):
            raise FormatError(
                f"Expected GoatOrderStep at order_lists[{sub_idx}][{ch_idx}].steps[{s_idx}], "
                f"got {type(step).__name__}."
            )
        try:
            pat = validate_int(step.pattern, min_value=0, max_value=MAX_GT_PATTERNS - 1, name="pattern")
            rep = validate_int(step.repeat, min_value=1, max_value=17, name="repeat")
            tr = (
                None
                if step.transpose is None
                else validate_int(step.transpose, min_value=-16, max_value=14, name="transpose")
            )
            if not isinstance(step.repeat_before_transpose, bool):
                raise TypeError("repeat_before_transpose must be a bool.")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        step_offsets.append(len(body))
        rep_byte = (_REPEAT_BASE if rep == 17 else _REPEAT_BASE + (rep - 1)) if rep > 1 else None
        tr_byte = (_TRANS_ZERO + tr) if tr is not None else None
        prefix_len = (1 if rep_byte is not None else 0) + (1 if tr_byte is not None else 0)
        step_prefix_lens.append(prefix_len)
        if step.repeat_before_transpose and rep_byte is not None and tr_byte is not None:
            body.append(rep_byte)
            body.append(tr_byte)
        else:
            if tr_byte is not None:
                body.append(tr_byte)
            if rep_byte is not None:
                body.append(rep_byte)
        body.append(pat)

    if trailing_tr is not None:
        body.append(_TRANS_ZERO + trailing_tr)

    if len(body) > MAX_GT_ORDER_BYTES:
        raise FormatError(
            f"GoatTracker order list (subsong {sub_idx}, ch {ch_idx}) encodes to {len(body)} bytes "
            f"(maximum {MAX_GT_ORDER_BYTES})."
        )
    if loop_step >= len(step_offsets):
        loop_offset = len(body)
    else:
        if loop_prefix_skip > step_prefix_lens[loop_step]:
            raise FormatError(
                f"GoatTracker order list (subsong {sub_idx}, ch {ch_idx}) loop_prefix_skip={loop_prefix_skip} "
                f"exceeds prefix length {step_prefix_lens[loop_step]} of step {loop_step}."
            )
        loop_offset = step_offsets[loop_step] + loop_prefix_skip
    length_byte = len(body) + 1  # number of bytes including 0xFF end marker (1..255)
    return bytes([length_byte]) + bytes(body) + bytes([_LOOP_SONG, loop_offset])


def _decode_gt_note(byte: int) -> str:
    if _FIRST_NOTE <= byte <= _LAST_NOTE:
        return semitone_to_note(byte - _FIRST_NOTE)
    if byte == _NOTE_REST:
        return ""
    if byte == _NOTE_KEYOFF:
        return "off"
    if byte == _NOTE_KEYON:
        return "keyon"
    raise FormatError(f"Invalid GoatTracker 2 pattern note byte 0x{byte:02X}.")


def _encode_gt_note(note: object) -> int:
    if not isinstance(note, str):
        raise FormatError(f"Expected str for GoatTracker 2 note, got {type(note).__name__}.")
    if note == "":
        return _NOTE_REST
    if note == "off":
        return _NOTE_KEYOFF
    if note == "keyon":
        return _NOTE_KEYON
    try:
        semi = note_to_semitone(note)
    except ValueError as exc:
        raise FormatError(str(exc)) from exc
    if not (0 <= semi <= (_LAST_NOTE - _FIRST_NOTE)):
        raise FormatError(f"GoatTracker 2 note {note!r} is outside allowed range C-0..G#7.")
    return _FIRST_NOTE + semi


@dataclass
class _ParsedGT2:
    magic: bytes
    n_channels: int
    title: str
    author: str
    copyright: str
    order_lists: list[list[GoatOrderList]]
    instruments: list[GoatInstrument]
    wave_table: list[GoatTableEntry]
    pulse_table: list[GoatTableEntry]
    filter_table: list[GoatTableEntry]
    speed_table: list[GoatTableEntry]
    patterns: dict[int, Track]


def _parse_gt2_variant(
    data: bytes,
    *,
    n_channels: int,
    progress_out: list[int] | None = None,
) -> tuple[_ParsedGT2, int]:
    """Attempt to parse ``data`` as a GoatTracker 2 module with ``n_channels`` (3 or 6)."""
    if len(data) < 101:
        raise TruncatedDataError(f"Truncated GoatTracker 2 header ({len(data)} bytes; minimum 101).")
    magic = data[:4]
    if magic not in GT2_SUPPORTED_MAGICS:
        raise FormatError(f"Unsupported GoatTracker magic {magic!r}.")

    r = BinaryReader(data)
    try:
        return _parse_gt2_variant_body(r, magic=magic, n_channels=n_channels)
    finally:
        if progress_out is not None:
            progress_out.append(r.tell())


def _parse_gt2_variant_body(r: BinaryReader, *, magic: bytes, n_channels: int) -> tuple[_ParsedGT2, int]:
    r.skip(4)
    title = r.read_fixed_str(MAX_GT_HEADER_STR_LEN, encoding="latin-1", strip_nul=True)
    author = r.read_fixed_str(MAX_GT_HEADER_STR_LEN, encoding="latin-1", strip_nul=True)
    copyright_text = r.read_fixed_str(MAX_GT_HEADER_STR_LEN, encoding="latin-1", strip_nul=True)

    n_subsongs = r.read_u8()
    if not (1 <= n_subsongs <= MAX_GT_SONGS):
        raise FormatError(f"Invalid GoatTracker 2 subsong count {n_subsongs} (expected 1..{MAX_GT_SONGS}).")

    order_lists: list[list[GoatOrderList]] = []
    for sub_idx in range(n_subsongs):
        sub_orders: list[GoatOrderList] = []
        for ch_idx in range(n_channels):
            length = r.read_u8()
            if length < 1:
                raise FormatError(
                    f"Invalid GoatTracker 2 order list length 0 at subsong {sub_idx}, channel {ch_idx}."
                )
            raw_order = r.read_bytes(length + 1)
            sub_orders.append(_decode_order_list(raw_order, sub_idx=sub_idx, ch_idx=ch_idx))
        order_lists.append(sub_orders)

    n_ins = r.read_u8()
    if n_ins > MAX_GT_INSTRUMENTS:
        raise FormatError(f"Invalid GoatTracker 2 instrument count {n_ins} (maximum {MAX_GT_INSTRUMENTS}).")

    speed_table: list[GoatTableEntry] = []
    instruments: list[GoatInstrument] = []
    is_gts2 = magic == b"GTS2"
    for _ in range(n_ins):
        ad = r.read_u8()
        sr = r.read_u8()
        wave_ptr = r.read_u8()
        pulse_ptr = r.read_u8()
        filter_ptr = r.read_u8()
        if is_gts2:
            vib_delay = r.read_u8()
            vib_param = r.read_u8()
            speed_ptr = _intern_speed_table_entry(speed_table, vib_param, "finevib")
        else:
            speed_ptr = r.read_u8()
            vib_delay = r.read_u8()
        gate_timer = r.read_u8()
        first_wave = r.read_u8()
        name = r.read_fixed_str(MAX_GT_INSTR_NAME_LEN, encoding="latin-1", strip_nul=True)
        instruments.append(
            GoatInstrument(
                name=name,
                ad=ad,
                sr=sr,
                wave_ptr=wave_ptr,
                pulse_ptr=pulse_ptr,
                filter_ptr=filter_ptr,
                speed_ptr=speed_ptr,
                vib_delay=vib_delay,
                gate_timer=gate_timer,
                first_wave=first_wave,
            )
        )

    n_tables = 3 if is_gts2 else 4
    tables: list[list[GoatTableEntry]] = []
    for _ in range(n_tables):
        tlen = r.read_u8()
        lbytes = r.read_bytes(tlen)
        rbytes = r.read_bytes(tlen)
        tables.append([GoatTableEntry(left=lbytes[i], right=rbytes[i]) for i in range(tlen)])

    wave_table = tables[0]
    pulse_table = tables[1]
    filter_table = tables[2]
    if not is_gts2:
        speed_table = tables[3]

    n_pats = r.read_u8()
    if not (1 <= n_pats <= MAX_GT_PATTERNS):
        raise FormatError(f"Invalid GoatTracker 2 pattern count {n_pats} (expected 1..{MAX_GT_PATTERNS}).")

    patterns: dict[int, Track] = {}
    for pat_idx in range(n_pats):
        plen = r.read_u8()
        if not (2 <= plen <= MAX_GT_PATTERN_ROWS + 1):
            raise FormatError(
                f"Invalid GoatTracker 2 pattern {pat_idx} stored length {plen} "
                f"(expected 2..{MAX_GT_PATTERN_ROWS + 1})."
            )
        raw_pat = r.read_bytes(plen * 4)
        n_rows = plen - 1
        end_byte = raw_pat[n_rows * 4]
        if end_byte != _END_PATT:
            raise FormatError(
                f"GoatTracker 2 pattern {pat_idx} missing 0xFF end sentinel at row {n_rows} (got 0x{end_byte:02X})."
            )
        cells: dict[int, Cell] = {}
        for row_idx in range(n_rows):
            off = row_idx * 4
            note_b = raw_pat[off]
            ins_b = raw_pat[off + 1]
            cmd_b = raw_pat[off + 2]
            dat_b = raw_pat[off + 3]

            if ins_b > MAX_GT_INSTRUMENTS:
                raise FormatError(
                    f"GoatTracker 2 pattern {pat_idx} row {row_idx} instrument {ins_b} exceeds {MAX_GT_INSTRUMENTS}."
                )
            if cmd_b > 0x0F:
                raise FormatError(
                    f"GoatTracker 2 pattern {pat_idx} row {row_idx} command 0x{cmd_b:02X} exceeds 0x0F."
                )

            if is_gts2:
                if cmd_b == _CMD_FUNKTEMPO:
                    dat_b = _intern_speed_table_entry(speed_table, dat_b, "funktempo")
                elif cmd_b in (_CMD_PORTAUP, _CMD_PORTADOWN, _CMD_TONEPORTA):
                    dat_b = _intern_speed_table_entry(speed_table, dat_b, "portamento")
                elif cmd_b == _CMD_VIBRATO:
                    dat_b = _intern_speed_table_entry(speed_table, dat_b, "finevib")

            note_str = _decode_gt_note(note_b)
            ins_val: int | None = None if ins_b == 0 else (ins_b - 1)
            effects: tuple[Effect | None, ...] = ()
            if cmd_b != 0 or dat_b != 0:
                effects = (Effect(f"{cmd_b:X}", dat_b),)
            if note_str or ins_val is not None or effects:
                cells[row_idx] = Cell(note=note_str, instrument=ins_val, volume=None, effects=effects)
        patterns[pat_idx] = Track._from_cells(n_rows, cells)

    # Upgrade legacy GTS2–GTS4 fields to canonical GTS5 wire representation:
    # 1. < GTS4 (GTS2, GTS3): pulse modulation speed doubled (signed int8 << 1, clamped -128..127)
    if magic in (b"GTS2", b"GTS3"):
        for entry in pulse_table:
            if entry.left < 0x80 and entry.right != 0:
                signed_spd = entry.right - 256 if entry.right >= 128 else entry.right
                doubled = max(-128, min(127, signed_spd << 1))
                entry.right = doubled & 0xFF

    # 2. < GTS5 (GTS2, GTS3, GTS4): firstwave bit 7 -> gate_timer bit 7 (no-HR), firstwave==0 -> bit 6 (legato)
    if magic != b"GTS5":
        for ins in instruments:
            if ins.first_wave >= 0x80:
                ins.gate_timer |= 0x80
                ins.first_wave &= 0x7F
            if ins.first_wave == 0:
                ins.gate_timer |= 0x40

    parsed = _ParsedGT2(
        magic=magic,
        n_channels=n_channels,
        title=title,
        author=author,
        copyright=copyright_text,
        order_lists=order_lists,
        instruments=instruments,
        wave_table=wave_table,
        pulse_table=pulse_table,
        filter_table=filter_table,
        speed_table=speed_table,
        patterns=patterns,
    )
    return parsed, r.remaining


def _parse_gt2(data: bytes) -> _ParsedGT2:
    """Parse ``data`` as GoatTracker 2 (3-channel mono ``GTS2``–``GTS5`` or 6-channel stereo ``GTS3``–``GTS5``)."""
    if len(data) < 4:
        raise TruncatedDataError("Truncated GoatTracker file (fewer than 4 bytes).")
    magic = data[:4]
    if magic == b"GTS!":
        raise UnsupportedFormatError(
            "GoatTracker 1.x ('GTS!') modules are not supported; supported versions are GoatTracker 2 ('GTS2'-'GTS5')."
        )
    if magic not in GT2_SUPPORTED_MAGICS:
        raise FormatError(f"Not a GoatTracker 2 (.sng) module (magic {magic!r}).")

    err_3ch: FormatError | None = None
    prog_3ch: list[int] = []
    err_3ch_trailing = False
    gtultra_detected = False

    try:
        parsed3, rem3 = _parse_gt2_variant(data, n_channels=3, progress_out=prog_3ch)
        if rem3 == 0:
            return parsed3
        if magic == b"GTS5" and data[len(data) - rem3] in _GTULTRA_CHUNK_IDS:
            gtultra_detected = True
        else:
            err_3ch_trailing = True
            err_3ch = FormatError(
                f"Unexpected {rem3} trailing byte(s) in GoatTracker 2 module after pattern data."
            )
    except FormatError as exc:
        err_3ch = exc

    err_6ch: FormatError | None = None
    prog_6ch: list[int] = []
    if magic in (b"GTS3", b"GTS4", b"GTS5"):
        try:
            parsed6, rem6 = _parse_gt2_variant(data, n_channels=6, progress_out=prog_6ch)
            if rem6 == 0:
                return parsed6
            if magic == b"GTS5" and data[len(data) - rem6] in _GTULTRA_CHUNK_IDS:
                gtultra_detected = True
            else:
                err_6ch = FormatError(
                    f"Unexpected {rem6} trailing byte(s) in 6-channel GoatTracker 2 module after pattern data."
                )
        except FormatError as exc:
            err_6ch = exc

    if gtultra_detected:
        raise UnsupportedFormatError(
            "GoatTracker Ultra (.sng) extended metadata chunks are not supported; "
            "standard GoatTracker 2 ('GTS2'-'GTS5') files are supported."
        )
    assert err_3ch is not None
    p3 = prog_3ch[0] if prog_3ch else 0
    p6 = prog_6ch[0] if prog_6ch else 0
    if err_6ch is not None and (p6 > p3 or (err_3ch_trailing and p6 >= p3)):
        raise err_6ch
    raise err_3ch


def _scan_gt2_variant(
    data: bytes,
    *,
    n_channels: int,
    progress_out: list[int] | None = None,
) -> tuple[dict[str, object], int]:
    """Validate GoatTracker 2 structure and collect probe metadata without allocating cells/tracks."""
    n = len(data)
    if n < 101:
        raise TruncatedDataError(f"Truncated GoatTracker 2 header ({n} bytes; minimum 101).")
    magic = data[:4]
    if magic not in GT2_SUPPORTED_MAGICS:
        raise FormatError(f"Unsupported GoatTracker magic {magic!r}.")

    pos = 4
    try:
        title = data[4:36].rstrip(b"\x00").decode("latin-1")
        author = data[36:68].rstrip(b"\x00").decode("latin-1")
        copyright_text = data[68:100].rstrip(b"\x00").decode("latin-1")
        pos = 100

        n_subsongs = data[pos]
        pos += 1
        if not (1 <= n_subsongs <= MAX_GT_SONGS):
            raise FormatError(f"Invalid GoatTracker 2 subsong count {n_subsongs} (expected 1..{MAX_GT_SONGS}).")

        for sub_idx in range(n_subsongs):
            for ch_idx in range(n_channels):
                if pos >= n:
                    raise TruncatedDataError("Truncated GoatTracker 2 order list length.")
                length = data[pos]
                pos += 1
                if length < 1:
                    raise FormatError(
                        f"Invalid GoatTracker 2 order list length 0 at subsong {sub_idx}, channel {ch_idx}."
                    )
                if pos + length + 1 > n:
                    raise TruncatedDataError("Truncated GoatTracker 2 order list body.")
                end_marker = data[pos + length - 1]
                if end_marker != _LOOP_SONG:
                    raise FormatError(
                        f"GoatTracker order list (subsong {sub_idx}, ch {ch_idx}) missing 0xFF end marker "
                        f"(got 0x{end_marker:02X})."
                    )
                body_end = pos + length - 1
                for k in range(pos, body_end):
                    b = data[k]
                    if b >= MAX_GT_PATTERNS and not (_REPEAT_BASE <= b <= _REPEAT_END) and not (_TRANS_DOWN <= b <= _TRANS_MAX):
                        raise FormatError(
                            f"GoatTracker order list (subsong {sub_idx}, ch {ch_idx}) has invalid byte 0x{b:02X} at offset {k - pos}."
                        )
                pos += length + 1

        if pos >= n:
            raise TruncatedDataError("Truncated GoatTracker 2 instrument count.")
        n_ins = data[pos]
        pos += 1
        if n_ins > MAX_GT_INSTRUMENTS:
            raise FormatError(f"Invalid GoatTracker 2 instrument count {n_ins} (maximum {MAX_GT_INSTRUMENTS}).")

        is_gts2 = magic == b"GTS2"
        ins_bytes = n_ins * (9 + MAX_GT_INSTR_NAME_LEN)
        if pos + ins_bytes > n:
            raise TruncatedDataError("Truncated GoatTracker 2 instrument table.")

        speed_table_gts2: list[GoatTableEntry] | None = [] if is_gts2 else None
        if is_gts2:
            assert speed_table_gts2 is not None
            for i in range(n_ins):
                vib_param = data[pos + i * 25 + 6]
                _intern_speed_table_entry(speed_table_gts2, vib_param, "finevib")
        pos += ins_bytes

        n_tables = 3 if is_gts2 else 4
        for _ in range(n_tables):
            if pos >= n:
                raise TruncatedDataError("Truncated GoatTracker 2 table length.")
            tlen = data[pos]
            pos += 1
            if pos + 2 * tlen > n:
                raise TruncatedDataError("Truncated GoatTracker 2 table data.")
            pos += 2 * tlen

        if pos >= n:
            raise TruncatedDataError("Truncated GoatTracker 2 pattern count.")
        n_pats = data[pos]
        pos += 1
        if not (1 <= n_pats <= MAX_GT_PATTERNS):
            raise FormatError(f"Invalid GoatTracker 2 pattern count {n_pats} (expected 1..{MAX_GT_PATTERNS}).")

        for pat_idx in range(n_pats):
            if pos >= n:
                raise TruncatedDataError(f"Truncated GoatTracker 2 pattern {pat_idx} length.")
            plen = data[pos]
            pos += 1
            if not (2 <= plen <= MAX_GT_PATTERN_ROWS + 1):
                raise FormatError(
                    f"Invalid GoatTracker 2 pattern {pat_idx} stored length {plen} "
                    f"(expected 2..{MAX_GT_PATTERN_ROWS + 1})."
                )
            byte_len = plen * 4
            if pos + byte_len > n:
                raise TruncatedDataError(f"Truncated GoatTracker 2 pattern {pat_idx} payload.")
            n_rows = plen - 1
            end_byte = data[pos + n_rows * 4]
            if end_byte != _END_PATT:
                raise FormatError(
                    f"GoatTracker 2 pattern {pat_idx} missing 0xFF end sentinel at row {n_rows} (got 0x{end_byte:02X})."
                )
            p_end = pos + n_rows * 4
            off = pos
            while off < p_end:
                note_b = data[off]
                ins_b = data[off + 1]
                cmd_b = data[off + 2]
                if not (_FIRST_NOTE <= note_b <= _NOTE_KEYON):
                    raise FormatError(f"Invalid GoatTracker 2 pattern note byte 0x{note_b:02X}.")
                if ins_b > MAX_GT_INSTRUMENTS:
                    raise FormatError(
                        f"GoatTracker 2 pattern {pat_idx} row {(off - pos) // 4} instrument {ins_b} exceeds {MAX_GT_INSTRUMENTS}."
                    )
                if cmd_b > 0x0F:
                    raise FormatError(
                        f"GoatTracker 2 pattern {pat_idx} row {(off - pos) // 4} command 0x{cmd_b:02X} exceeds 0x0F."
                    )
                if is_gts2 and cmd_b in (_CMD_PORTAUP, _CMD_PORTADOWN, _CMD_TONEPORTA, _CMD_VIBRATO, _CMD_FUNKTEMPO):
                    assert speed_table_gts2 is not None
                    dat_b = data[off + 3]
                    if cmd_b == _CMD_FUNKTEMPO:
                        _intern_speed_table_entry(speed_table_gts2, dat_b, "funktempo")
                    elif cmd_b == _CMD_VIBRATO:
                        _intern_speed_table_entry(speed_table_gts2, dat_b, "finevib")
                    else:
                        _intern_speed_table_entry(speed_table_gts2, dat_b, "portamento")
                off += 4
            pos += byte_len

        meta: dict[str, object] = {
            "magic": magic.decode("ascii"),
            "title": title,
            "author": author,
            "copyright": copyright_text,
            "n_channels": n_channels,
            "is_stereo": n_channels == 6,
            "n_subsongs": n_subsongs,
            "n_instruments": n_ins,
            "n_patterns": n_pats,
        }
        return meta, n - pos
    finally:
        if progress_out is not None:
            progress_out.append(pos)


def _scan_gt2(data: bytes) -> dict[str, object]:
    """Validate GoatTracker 2 (3ch or 6ch) and extract probe metadata without object allocations."""
    if len(data) < 4:
        raise TruncatedDataError("Truncated GoatTracker file (fewer than 4 bytes).")
    magic = data[:4]
    if magic == b"GTS!":
        raise UnsupportedFormatError(
            "GoatTracker 1.x ('GTS!') modules are not supported; supported versions are GoatTracker 2 ('GTS2'-'GTS5')."
        )
    if magic not in GT2_SUPPORTED_MAGICS:
        raise FormatError(f"Not a GoatTracker 2 (.sng) module (magic {magic!r}).")

    err_3ch: FormatError | None = None
    prog_3ch: list[int] = []
    err_3ch_trailing = False
    gtultra_detected = False

    try:
        meta3, rem3 = _scan_gt2_variant(data, n_channels=3, progress_out=prog_3ch)
        if rem3 == 0:
            return meta3
        if magic == b"GTS5" and data[len(data) - rem3] in _GTULTRA_CHUNK_IDS:
            gtultra_detected = True
        else:
            err_3ch_trailing = True
            err_3ch = FormatError(
                f"Unexpected {rem3} trailing byte(s) in GoatTracker 2 module after pattern data."
            )
    except FormatError as exc:
        err_3ch = exc

    err_6ch: FormatError | None = None
    prog_6ch: list[int] = []
    if magic in (b"GTS3", b"GTS4", b"GTS5"):
        try:
            meta6, rem6 = _scan_gt2_variant(data, n_channels=6, progress_out=prog_6ch)
            if rem6 == 0:
                return meta6
            if magic == b"GTS5" and data[len(data) - rem6] in _GTULTRA_CHUNK_IDS:
                gtultra_detected = True
            else:
                err_6ch = FormatError(
                    f"Unexpected {rem6} trailing byte(s) in 6-channel GoatTracker 2 module after pattern data."
                )
        except FormatError as exc:
            err_6ch = exc

    if gtultra_detected:
        raise UnsupportedFormatError(
            "GoatTracker Ultra (.sng) extended metadata chunks are not supported; "
            "standard GoatTracker 2 ('GTS2'-'GTS5') files are supported."
        )
    assert err_3ch is not None
    p3 = prog_3ch[0] if prog_3ch else 0
    p6 = prog_6ch[0] if prog_6ch else 0
    if err_6ch is not None and (p6 > p3 or (err_3ch_trailing and p6 >= p3)):
        raise err_6ch
    raise err_3ch


def is_valid_goattracker(data: bytes) -> bool:
    """Stage 1 format detector for GoatTracker 2 (``.sng``) modules."""
    if len(data) < 101 or data[:4] not in GT2_SUPPORTED_MAGICS:
        return False
    try:
        _scan_gt2(data)
        return True
    except (FormatError, UnsupportedFormatError):
        return False


def is_damaged_goattracker(data: bytes) -> bool:
    """Stage 2 format detector recognizing damaged or unsupported GoatTracker ``.sng`` files."""
    return len(data) >= 4 and data[:4] in GT_ALL_MAGICS


def probe_goattracker(path: str, data: bytes) -> ProbeResult:
    """Lightweight structural probe for GoatTracker 2 (``.sng``) modules."""
    magic = data[:4]
    if magic == b"GTS!":
        return ProbeResult(
            path=path,
            detected_format="goattracker",
            supported=False,
            loader=None,
            warnings=(),
            errors=(
                "GoatTracker 1.x ('GTS!') modules are not supported; "
                "supported versions are GoatTracker 2 ('GTS2'-'GTS5').",
            ),
            metadata={"magic": "GTS!"},
        )
    try:
        meta = _scan_gt2(data)
    except (UnsupportedFormatError, FormatError) as exc:
        return ProbeResult(
            path=path,
            detected_format="goattracker",
            supported=False,
            loader=None,
            warnings=(),
            errors=(str(exc),),
            metadata={"magic": magic.decode("latin-1")},
        )

    return ProbeResult(
        path=path,
        detected_format="goattracker",
        supported=True,
        loader="GoatTrackerSong",
        warnings=(),
        errors=(),
        metadata=meta,
    )


class _GoatOrderMatrix(OrderMatrix):
    """OrderMatrix view synchronized bidirectionally with a subsong's native :class:`GoatOrderList`s."""

    __slots__ = ("_channel_orders",)

    def __init__(
        self,
        channel_orders: list[GoatOrderList],
        n_channels: int,
        rows: Sequence[Sequence[int]],
        *,
        transposes: Sequence[Sequence[int]] | None = None,
        max_track_idx: int = MAX_GT_PATTERNS - 1,
    ) -> None:
        self._channel_orders: list[GoatOrderList] | None = None
        super().__init__(
            n_channels,
            rows,
            transposes=transposes,
            supports_transposes=True,
            max_track_idx=max_track_idx,
        )
        self._channel_orders = channel_orders

    def _ensure_step(self, ch: int, target_idx: int) -> None:
        assert self._channel_orders is not None
        ol = self._channel_orders[ch]
        if target_idx >= len(ol.steps):
            was_halt = ol.loop_step >= len(ol.steps)
            for k in range(len(ol.steps), target_idx + 1):
                ol.steps.append(GoatOrderStep(pattern=self._rows[k][ch], repeat=1, transpose=None))
            if was_halt:
                ol.loop_step = len(ol.steps)

    def _sync_channel_transposes(self, ch: int) -> None:
        assert self._channel_orders is not None and self._transposes is not None
        ol = self._channel_orders[ch]
        running_tr = 0
        for o in range(len(self._rows)):
            if o < len(ol.steps) and ol.steps[o].transpose is not None:
                running_tr = ol.steps[o].transpose  # type: ignore[assignment]
            self._transposes[o][ch] = running_tr

    def set(self, order_idx: int, channel: int, track_idx: int) -> None:
        super().set(order_idx, channel, track_idx)
        if self._channel_orders is not None:
            o, ch = self._validate_coords(order_idx, channel)
            self._ensure_step(ch, o)
            self._channel_orders[ch].steps[o].pattern = self._rows[o][ch]

    def set_transpose(self, order_idx: int, channel: int, semitones: int) -> None:
        if self._channel_orders is not None:
            validate_int(semitones, min_value=-16, max_value=14, name="semitones")
        super().set_transpose(order_idx, channel, semitones)
        if self._channel_orders is not None:
            o, ch = self._validate_coords(order_idx, channel)
            self._ensure_step(ch, o)
            self._channel_orders[ch].steps[o].transpose = int(semitones)
            self._sync_channel_transposes(ch)

    def append_order(
        self,
        row: Sequence[int],
        *,
        transposes: Sequence[int] | None = None,
    ) -> int:
        if self._channel_orders is not None and transposes is not None:
            if len(transposes) != self._n_channels:
                raise ValueError(f"Expected {self._n_channels} transpose values, got {len(transposes)}.")
            for v in transposes:
                validate_int(v, min_value=-16, max_value=14, name="semitones")
        prev_len = len(self._rows)
        new_idx = super().append_order(row, transposes=transposes)
        if self._channel_orders is not None:
            for ch in range(self._n_channels):
                ol = self._channel_orders[ch]
                was_halt = ol.loop_step >= len(ol.steps)
                for k in range(len(ol.steps), prev_len):
                    ol.steps.append(GoatOrderStep(pattern=self._rows[k][ch], repeat=1, transpose=None))
                tr_val = None if transposes is None else int(transposes[ch])
                ol.steps.append(GoatOrderStep(pattern=self._rows[new_idx][ch], repeat=1, transpose=tr_val))
                if was_halt:
                    ol.loop_step = len(ol.steps)
                self._sync_channel_transposes(ch)
        return new_idx

    def insert_order(
        self,
        order_idx: int,
        row: Sequence[int],
        *,
        transposes: Sequence[int] | None = None,
    ) -> None:
        if self._channel_orders is not None and transposes is not None:
            if len(transposes) != self._n_channels:
                raise ValueError(f"Expected {self._n_channels} transpose values, got {len(transposes)}.")
            for v in transposes:
                validate_int(v, min_value=-16, max_value=14, name="semitones")
        prev_len = len(self._rows)
        super().insert_order(order_idx, row, transposes=transposes)
        if self._channel_orders is not None:
            for ch in range(self._n_channels):
                ol = self._channel_orders[ch]
                was_halt = ol.loop_step >= len(ol.steps)
                for k in range(len(ol.steps), prev_len):
                    row_src = k if k < order_idx else k + 1
                    ol.steps.append(GoatOrderStep(pattern=self._rows[row_src][ch], repeat=1, transpose=None))
                tr_val = None if transposes is None else int(transposes[ch])
                ol.steps.insert(order_idx, GoatOrderStep(pattern=self._rows[order_idx][ch], repeat=1, transpose=tr_val))
                if was_halt:
                    ol.loop_step = len(ol.steps)
                elif ol.loop_step >= order_idx:
                    ol.loop_step += 1
                self._sync_channel_transposes(ch)

    def remove_order(self, order_idx: int) -> None:
        super().remove_order(order_idx)
        if self._channel_orders is not None:
            for ch in range(self._n_channels):
                ol = self._channel_orders[ch]
                if order_idx < len(ol.steps):
                    was_halt = ol.loop_step >= len(ol.steps)
                    orig_loop = ol.loop_step
                    ol.steps.pop(order_idx)
                    if was_halt:
                        ol.loop_step = len(ol.steps)
                        ol.loop_prefix_skip = 0
                    elif orig_loop > order_idx:
                        ol.loop_step = orig_loop - 1
                    elif orig_loop == order_idx:
                        ol.loop_step = min(orig_loop, len(ol.steps))
                        ol.loop_prefix_skip = 0
                self._sync_channel_transposes(ch)


def build_subsong_orders(
    channel_orders: list[GoatOrderList],
    *,
    n_channels: int,
) -> tuple[OrderMatrix, int]:
    """Project per-channel :class:`GoatOrderList` entries into a synchronized :class:`OrderMatrix`."""
    n_orders = max((len(ol.steps) for ol in channel_orders), default=1)
    n_orders = max(1, n_orders)
    per_ch_pats: list[list[int]] = []
    per_ch_trs: list[list[int]] = []

    for ch in range(n_channels):
        ol = channel_orders[ch]
        pats: list[int] = []
        trs: list[int] = []
        running_tr = 0
        for step in ol.steps:
            if step.transpose is not None:
                running_tr = step.transpose
            pats.append(step.pattern)
            trs.append(running_tr)
        if not pats:
            pats = [0]
            trs = [0]
        while len(pats) < n_orders:
            pats.append(pats[-1])
            trs.append(trs[-1])
        per_ch_pats.append(pats)
        per_ch_trs.append(trs)

    rows = [[per_ch_pats[ch][o] for ch in range(n_channels)] for o in range(n_orders)]
    tr_rows = [[per_ch_trs[ch][o] for ch in range(n_channels)] for o in range(n_orders)]
    restart = 0
    if channel_orders and channel_orders[0].loop_step < len(channel_orders[0].steps):
        restart = channel_orders[0].loop_step
    matrix = _GoatOrderMatrix(
        channel_orders,
        n_channels,
        rows,
        transposes=tr_rows,
        max_track_idx=MAX_GT_PATTERNS - 1,
    )
    return matrix, restart


def load_goattracker_into(song: GoatTrackerSong, data: bytes) -> None:
    """Decode a GoatTracker 2 (``GTS2``–``GTS5``) payload into ``song``."""
    parsed = _parse_gt2(data)
    n_channels = parsed.n_channels
    shared_pool = parsed.patterns
    ch_names = [f"SID1 Ch{i + 1}" for i in range(3)]
    if n_channels == 6:
        ch_names.extend(f"SID2 Ch{i + 1}" for i in range(3))

    init_speed = DEFAULT_GT_TEMPO
    if (
        len(parsed.instruments) >= MAX_GT_INSTRUMENTS
        and parsed.instruments[MAX_GT_INSTRUMENTS - 1].ad >= 2
        and parsed.instruments[MAX_GT_INSTRUMENTS - 1].wave_ptr == 0
    ):
        ad_val = parsed.instruments[MAX_GT_INSTRUMENTS - 1].ad
        init_speed = (ad_val - 1 if ad_val >= 3 else ad_val) + 1

    subsongs: list[Subsong] = []
    for sub_idx, ch_orders in enumerate(parsed.order_lists):
        matrix, restart = build_subsong_orders(ch_orders, n_channels=n_channels)
        first_pat = ch_orders[0].steps[0].pattern if ch_orders[0].steps else 0
        default_rows = shared_pool[first_pat].n_rows if first_pat in shared_pool else DEFAULT_GT_PATTERN_ROWS
        subsongs.append(
            Subsong(
                n_channels,
                n_rows=default_rows,
                name="",
                orders=matrix,
                tracks=[shared_pool] * n_channels,
                shared_track_pool=True,
                effect_columns=[1] * n_channels,
                tick_hz=DEFAULT_GT_PAL_HZ,
                speeds=[init_speed],
                highlight_a=4,
                highlight_b=16,
                channel_names=ch_names,
                supports_transposes=True,
                restart_order=restart,
                max_track_idx=MAX_GT_PATTERNS - 1,
            )
        )

    song.title = parsed.title
    song.author = parsed.author
    song.copyright = parsed.copyright
    song._source_version = parsed.magic.decode("ascii")
    song.system = "Commodore 64 Dual SID (6581/8580)" if n_channels == 6 else "Commodore 64 SID (6581/8580)"
    song.tracker = "GoatTracker 2"
    song._pal = True
    song._speed_multiplier = 1
    song.instruments = parsed.instruments
    song.wavetables = []
    song.samples = []
    song.wave_table = parsed.wave_table
    song.pulse_table = parsed.pulse_table
    song.filter_table = parsed.filter_table
    song.speed_table = parsed.speed_table
    song.order_lists = parsed.order_lists
    song.subsongs = subsongs
    song.current_subsong = 0
    song.load_warnings = []


def _validate_table(table: object, name: str) -> list[GoatTableEntry]:
    if not isinstance(table, list):
        raise FormatError(f"Expected list for {name}, got {type(table).__name__}.")
    if len(table) > MAX_GT_TABLE_LEN:
        raise FormatError(f"{name} length {len(table)} exceeds maximum {MAX_GT_TABLE_LEN}.")
    result: list[GoatTableEntry] = []
    for idx, entry in enumerate(table):
        if not isinstance(entry, GoatTableEntry):
            raise FormatError(f"Expected GoatTableEntry at {name}[{idx}], got {type(entry).__name__}.")
        try:
            left = validate_int(entry.left, min_value=0, max_value=255, name=f"{name}[{idx}].left")
            right = validate_int(entry.right, min_value=0, max_value=255, name=f"{name}[{idx}].right")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        result.append(GoatTableEntry(left=left, right=right))
    return result


def serialize_goattracker(song: GoatTrackerSong) -> bytes:
    """Serialize ``song`` into canonical GoatTracker 2 ``GTS5`` bytes."""
    if not isinstance(song.subsongs, list) or not (1 <= len(song.subsongs) <= MAX_GT_SONGS):
        raise FormatError(f"GoatTracker 2 requires 1..{MAX_GT_SONGS} subsongs.")
    if not isinstance(song.order_lists, list) or len(song.order_lists) != len(song.subsongs):
        raise FormatError(
            f"GoatTracker 2 order_lists length ({len(song.order_lists) if isinstance(song.order_lists, list) else 'invalid'}) "
            f"must match subsongs length ({len(song.subsongs)})."
        )

    for s_idx, sub in enumerate(song.subsongs):
        if not isinstance(sub, Subsong):
            raise FormatError(f"Expected Subsong at subsongs[{s_idx}], got {type(sub).__name__}.")
        if not isinstance(sub.orders, OrderMatrix):
            raise FormatError(f"Expected OrderMatrix at subsongs[{s_idx}].orders, got {type(sub.orders).__name__}.")

    n_channels = song.subsongs[0].n_channels
    if n_channels not in (3, 6):
        raise FormatError(f"GoatTracker 2 requires 3 (mono) or 6 (stereo) channels, got {n_channels}.")

    try:
        default_pad_rows = validate_int(
            song.subsongs[0].n_rows, min_value=1, max_value=MAX_GT_PATTERN_ROWS, name="subsongs[0].n_rows"
        )
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    for s_idx, sub in enumerate(song.subsongs):
        if sub.n_channels != n_channels:
            raise FormatError(
                f"Subsong {s_idx} has {sub.n_channels} channels; expected {n_channels} across all subsongs."
            )
        if not isinstance(song.order_lists[s_idx], list) or len(song.order_lists[s_idx]) != n_channels:
            raise FormatError(f"order_lists[{s_idx}] must contain exactly {n_channels} GoatOrderList entries.")

    if not isinstance(song.instruments, list) or len(song.instruments) > MAX_GT_INSTRUMENTS:
        raise FormatError(f"GoatTracker 2 supports 0..{MAX_GT_INSTRUMENTS} instruments.")
    for idx, ins in enumerate(song.instruments):
        if not isinstance(ins, GoatInstrument):
            raise FormatError(f"Expected GoatInstrument at instruments[{idx}], got {type(ins).__name__}.")
        try:
            if not isinstance(ins.name, str):
                raise TypeError(f"Expected str for instruments[{idx}].name.")
            validate_int(ins.ad, min_value=0, max_value=255, name="ad")
            validate_int(ins.sr, min_value=0, max_value=255, name="sr")
            validate_int(ins.wave_ptr, min_value=0, max_value=255, name="wave_ptr")
            validate_int(ins.pulse_ptr, min_value=0, max_value=255, name="pulse_ptr")
            validate_int(ins.filter_ptr, min_value=0, max_value=255, name="filter_ptr")
            validate_int(ins.speed_ptr, min_value=0, max_value=255, name="speed_ptr")
            validate_int(ins.vib_delay, min_value=0, max_value=255, name="vib_delay")
            validate_int(ins.gate_timer, min_value=0, max_value=255, name="gate_timer")
            validate_int(ins.first_wave, min_value=0, max_value=255, name="first_wave")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc

    wave_table = _validate_table(song.wave_table, "wave_table")
    pulse_table = _validate_table(song.pulse_table, "pulse_table")
    filter_table = _validate_table(song.filter_table, "filter_table")
    speed_table = _validate_table(song.speed_table, "speed_table")

    # Validate header strings
    for attr_name, val in (("title", song.title), ("author", song.author), ("copyright", song.copyright)):
        if not isinstance(val, str):
            raise FormatError(f"Expected str for {attr_name}, got {type(val).__name__}.")

    # Encode all order lists and track highest referenced pattern index
    encoded_orders: list[bytes] = []
    highest_pat = 0
    for s_idx, ch_lists in enumerate(song.order_lists):
        for ch_idx, ol in enumerate(ch_lists):
            encoded_orders.append(_encode_order_list(ol, sub_idx=s_idx, ch_idx=ch_idx))
            for step in ol.steps:
                if step.pattern > highest_pat:
                    highest_pat = step.pattern

    # Collect shared track pool across all subsongs
    pool: dict[int, Track] = {}
    for s_idx, sub in enumerate(song.subsongs):
        if not isinstance(sub.tracks, list) or len(sub.tracks) != n_channels:
            raise FormatError(f"Subsong {s_idx} tracks container must have length {n_channels}.")
        for ch_idx in range(n_channels):
            bank = sub.tracks[ch_idx]
            if not isinstance(bank, dict):
                raise FormatError(f"Expected dict for subsongs[{s_idx}].tracks[{ch_idx}].")
            for pid_raw, tr in bank.items():
                try:
                    pid = validate_int(pid_raw, min_value=0, max_value=MAX_GT_PATTERNS - 1, name="pattern_idx")
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc
                if not isinstance(tr, Track):
                    raise FormatError(f"Expected Track for pattern {pid}, got {type(tr).__name__}.")
                try:
                    validate_int(tr.n_rows, min_value=1, max_value=MAX_GT_PATTERN_ROWS, name=f"pattern[{pid}].n_rows")
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc
                if pid in pool and pool[pid] is not tr:
                    raise FormatError(
                        f"GoatTracker 2 patterns share one global pool, but pattern {pid} has conflicting Track objects."
                    )
                pool[pid] = tr
                if pid > highest_pat:
                    highest_pat = pid

    n_pats = highest_pat + 1
    if n_pats > MAX_GT_PATTERNS:
        raise FormatError(f"GoatTracker 2 pattern count {n_pats} exceeds maximum {MAX_GT_PATTERNS}.")

    w = BinaryWriter()
    w.write_bytes(b"GTS5")
    try:
        w.write_fixed_str(song.title, MAX_GT_HEADER_STR_LEN, pad=0, encoding="latin-1", what="Title")
        w.write_fixed_str(song.author, MAX_GT_HEADER_STR_LEN, pad=0, encoding="latin-1", what="Author")
        w.write_fixed_str(song.copyright, MAX_GT_HEADER_STR_LEN, pad=0, encoding="latin-1", what="Copyright")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    w.write_u8(len(song.subsongs))
    for enc_ol in encoded_orders:
        w.write_bytes(enc_ol)

    w.write_u8(len(song.instruments))
    for ins in song.instruments:
        w.write_u8(ins.ad)
        w.write_u8(ins.sr)
        w.write_u8(ins.wave_ptr)
        w.write_u8(ins.pulse_ptr)
        w.write_u8(ins.filter_ptr)
        w.write_u8(ins.speed_ptr)
        w.write_u8(ins.vib_delay)
        w.write_u8(ins.gate_timer)
        w.write_u8(ins.first_wave)
        try:
            w.write_fixed_str(ins.name, MAX_GT_INSTR_NAME_LEN, pad=0, encoding="latin-1", what="Instrument name")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc

    for tbl in (wave_table, pulse_table, filter_table, speed_table):
        w.write_u8(len(tbl))
        w.write_bytes(bytes(e.left for e in tbl))
        w.write_bytes(bytes(e.right for e in tbl))

    w.write_u8(n_pats)
    for pid in range(n_pats):
        tr_opt = pool.get(pid)
        if tr_opt is None:
            n_rows = default_pad_rows
            w.write_u8(n_rows + 1)
            w.write_bytes(bytes([_NOTE_REST, 0, 0, 0]) * n_rows)
            w.write_bytes(bytes([_END_PATT, 0, 0, 0]))
            continue

        n_rows = tr_opt.n_rows
        w.write_u8(n_rows + 1)
        pat_buf = bytearray((n_rows + 1) * 4)
        for r_idx in range(n_rows):
            cell = tr_opt.peek_cell(r_idx)
            if not isinstance(cell, Cell):
                raise FormatError(f"Expected Cell at pattern {pid} row {r_idx}, got {type(cell).__name__}.")
            note_b = _encode_gt_note(cell.note)
            if cell.instrument is None:
                ins_b = 0
            else:
                try:
                    ins_b = validate_int(cell.instrument, min_value=0, max_value=MAX_GT_INSTRUMENTS - 1, name="instrument") + 1
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc
            if cell.volume is not None:
                raise FormatError(f"GoatTracker 2 does not support a cell volume column (pattern {pid} row {r_idx}).")
            if not isinstance(cell.effects, (tuple, list)):
                raise FormatError(f"Expected tuple or list for cell.effects at pattern {pid} row {r_idx}.")
            non_none = [fx for fx in cell.effects if fx is not None]
            if len(non_none) > 1:
                raise FormatError(f"GoatTracker 2 supports at most 1 effect column (pattern {pid} row {r_idx}).")
            cmd_b = 0
            dat_b = 0
            if non_none:
                fx = non_none[0]
                if not isinstance(fx, Effect):
                    raise FormatError(f"Expected Effect at pattern {pid} row {r_idx}, got {type(fx).__name__}.")
                if len(fx.code) != 1 or fx.code.upper() not in HEX_DIGITS_UPPER:
                    raise FormatError(f"Invalid GoatTracker 2 effect code {fx.code!r} at pattern {pid} row {r_idx}.")
                cmd_b = int(fx.code, 16)
                if fx.param is None:
                    raise FormatError(f"GoatTracker 2 effect {fx.code!r} requires a byte parameter (0..255).")
                try:
                    dat_b = validate_int(fx.param, min_value=0, max_value=255, name="effect.param")
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc
            off = r_idx * 4
            pat_buf[off] = note_b
            pat_buf[off + 1] = ins_b
            pat_buf[off + 2] = cmd_b
            pat_buf[off + 3] = dat_b
        pat_buf[n_rows * 4] = _END_PATT
        w.write_bytes(bytes(pat_buf))

    return w.to_bytes()
