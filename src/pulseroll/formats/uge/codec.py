"""hUGETracker (``.uge`` v0–v6) binary codec, structural validator, and fast prober."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..._binary import BinaryReader, BinaryWriter, check_alloc_bound
from ..._validation import note_to_semitone, semitone_to_note, validate_format_int
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Track
from .instruments import (
    UGE_CHANNEL_COUNT,
    UGE_COUNTER_STEPS,
    UGE_FORMAT_VERSION,
    UGE_INSTRUMENT_TYPES,
    UGE_INSTRUMENTS_PER_BANK,
    UGE_MAX_SEMITONE,
    UGE_MAX_VERSION,
    UGE_MIN_SEMITONE,
    UGE_MIN_VERSION,
    UGE_NO_NOTE,
    UGE_PATTERN_ROWS,
    UGE_ROUTINE_COUNT,
    UGE_SWEEP_DIRECTIONS,
    UGE_TOTAL_INSTRUMENTS,
    UGE_VBLANK_HZ,
    UGE_WAVE_COUNT,
    UGE_WAVE_LENGTH,
    UGEInstrument,
    UGESubpatternRow,
    UGEWave,
)

if TYPE_CHECKING:
    from .song import UGESong

__all__ = [
    "UGEParsedData",
    "is_damaged_uge",
    "is_valid_uge",
    "parse_uge_bytes",
    "probe_uge",
    "serialize_uge_bytes",
    "uge_tick_hz",
]

_MAX_UGE_PATTERNS = 65_536
_MAX_UGE_ORDERS = 65_536
_MAX_UGE_ROUTINE_BYTES = 4 * 1024 * 1024
_INST_SIZE_V0_V3 = 304
_INST_SIZE_V4_V5 = 310
_INST_SIZE_V6 = 1385

# Exact hUGETracker constants.pas:174-245 note-code (0..71) -> DMG tone frequency register table
_NOTES_TO_FREQS: tuple[int, ...] = (
    44, 156, 262, 363, 457, 547, 631, 710, 786, 854, 923, 986,
    1046, 1102, 1155, 1205, 1253, 1297, 1339, 1379, 1417, 1452, 1486, 1517,
    1546, 1575, 1602, 1627, 1650, 1673, 1694, 1714, 1732, 1750, 1767, 1783,
    1798, 1812, 1825, 1837, 1849, 1860, 1871, 1881, 1890, 1899, 1907, 1915,
    1923, 1930, 1936, 1943, 1949, 1954, 1959, 1964, 1969, 1974, 1978, 1982,
    1985, 1988, 1992, 1995, 1998, 2001, 2004, 2006, 2009, 2011, 2013, 2015,
)

# Exact hUGETracker constants.pas:549-612 CH4 polynomial frequency -> v4+ noise note code (0..63)
_CH4_FREQ_TO_NOTE_CODE: dict[int, int] = {
    524288: 63, 262144: 62, 131072: 61, 87381: 60, 65536: 59, 52428: 58, 43690: 57, 37449: 56,
    32768: 55, 26214: 54, 21845: 53, 18724: 52, 16384: 51, 13107: 50, 10922: 49, 9362: 48,
    8192: 47, 6553: 46, 5461: 45, 4681: 44, 4096: 43, 3276: 42, 2730: 41, 2340: 40,
    2048: 39, 1638: 38, 1365: 37, 1170: 36, 1024: 35, 819: 34, 682: 33, 585: 32,
    512: 31, 409: 30, 341: 29, 292: 28, 256: 27, 204: 26, 170: 25, 146: 24,
    128: 23, 102: 22, 85: 21, 73: 20, 64: 19, 51: 18, 42: 17, 36: 16,
    32: 15, 25: 14, 21: 13, 18: 12, 16: 11, 12: 10, 10: 9, 9: 8,
    8: 7, 6: 6, 5: 5, 4: 4, 3: 2, 2: 1,
}


def _convert_v1_v3_ch4_note_code(note_code: int) -> int:
    """Convert a legacy v0–v3 CH4 note code (0..71) to v4+ polynomial noise note code (0..63).

    Matches official ``SuperDisk/hUGETracker`` ``song.pas:684-705`` and
    ``instruments.pas:135-138`` (``ShiftClockFrequency = 0xF - (freq >> 7)``,
    ``DividingRatio = 0 -> RealR = 0.5``).
    """
    if not (0 <= note_code < len(_NOTES_TO_FREQS)):
        return note_code
    freq = _NOTES_TO_FREQS[note_code]
    shift = 0xF - (freq >> 7)
    if shift < 0:
        shift = 0
    ch4_freq = int((524288.0 / 0.5) / (2 ** (shift + 1)))
    return _CH4_FREQ_TO_NOTE_CODE.get(ch4_freq, note_code)

_SUBCELL_STRUCT = struct.Struct("<iiiiB")
_CELL_V1_STRUCT = struct.Struct("<iiiB")
_CELL_V6_STRUCT = struct.Struct("<iiiiB")


def uge_tick_hz(timer_enabled: bool, timer_divider: int) -> float:
    """Return hUGETracker playback tick frequency in Hz (DMG VBlank or TAC/TMA timer)."""
    if timer_enabled:
        div = timer_divider & 0xFF
        return 4096.0 / ((0xFF - div) + 1)
    return UGE_VBLANK_HZ


def _decode_short_string(raw: bytes) -> tuple[str, bytes]:
    if len(raw) != 256:
        raise TruncatedDataError(f"Expected 256-byte Pascal ShortString, got {len(raw)} bytes.")
    slen = raw[0]
    payload = raw[1 : 1 + slen]
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        text = payload.decode("latin-1")
    return text, raw


def _encode_short_string(text: str, *, raw_hint: bytes | None = None, field_name: str = "string") -> bytes:
    if raw_hint is not None and len(raw_hint) == 256:
        hint_text, _ = _decode_short_string(raw_hint)
        if hint_text == text:
            return raw_hint
    encoded = text.encode("utf-8")
    if len(encoded) > 255:
        raise FormatError(f"UGE {field_name} exceeds 255-byte Pascal ShortString limit ({len(encoded)} bytes).")
    return bytes((len(encoded),)) + encoded + bytes(255 - len(encoded))


def _is_plausible_short_string(raw: bytes) -> bool:
    if len(raw) < 256:
        return False
    slen = raw[0]
    payload = raw[1 : 1 + slen]
    # Header text should not contain NUL bytes inside declared length
    if 0 in payload:
        return False
    return True


def _note_code_to_str(code: int) -> str:
    if code == UGE_NO_NOTE or code < 0:
        return ""
    if code <= 71:
        return semitone_to_note(UGE_MIN_SEMITONE + code)
    raise FormatError(f"UGE note code {code} out of valid range 0..71 or {UGE_NO_NOTE} (empty).")


def _str_to_note_code(note: str) -> int:
    if not note:
        return UGE_NO_NOTE
    semi = note_to_semitone(note)
    if semi < UGE_MIN_SEMITONE or semi > UGE_MAX_SEMITONE:
        raise FormatError(f"UGE note {note!r} out of valid range C-3..B-8.")
    return semi - UGE_MIN_SEMITONE


def _default_instrument_bank() -> tuple[list[UGEInstrument], list[UGEInstrument], list[UGEInstrument]]:
    duty = [UGEInstrument(instrument_type="duty", duty=2, initial_volume=15) for _ in range(UGE_INSTRUMENTS_PER_BANK)]
    wave = [
        UGEInstrument(instrument_type="wave", output_level=1, waveform=i % UGE_WAVE_COUNT)
        for i in range(UGE_INSTRUMENTS_PER_BANK)
    ]
    noise = [
        UGEInstrument(instrument_type="noise", initial_volume=15, counter_step=15)
        for _ in range(UGE_INSTRUMENTS_PER_BANK)
    ]
    return duty, wave, noise


def _noise_macro_to_subpattern(macro: tuple[int, ...], ticks_per_row: int) -> tuple[bool, list[UGESubpatternRow]]:
    rows = [UGESubpatternRow() for _ in range(UGE_PATTERN_ROWS)]
    enabled = any(v != 0 for v in macro)
    if enabled:
        for idx, offset in enumerate(macro):
            note_val = max(0, min(71, offset + 36))
            rows[idx + 1].note = note_val
        wrap = max(1, min(ticks_per_row, 7))
        rows[wrap - 1].jump = wrap
    return enabled, rows


@dataclass
class UGEParsedData:
    """Complete parsed representation of one hUGETracker ``.uge`` file."""

    format_version: int = UGE_FORMAT_VERSION
    title: str = ""
    artist: str = ""
    comment: str = ""
    duty_instruments: list[UGEInstrument] = field(default_factory=list)
    wave_instruments: list[UGEInstrument] = field(default_factory=list)
    noise_instruments: list[UGEInstrument] = field(default_factory=list)
    wavetables: list[UGEWave] = field(default_factory=list)
    ticks_per_row: int = 7
    timer_enabled: bool = False
    timer_divider: int = 0
    patterns: dict[int, Track] = field(default_factory=dict)
    pattern_key_order: list[int] = field(default_factory=list)
    orders: OrderMatrix | None = None
    routines: list[str] = field(default_factory=lambda: [""] * UGE_ROUTINE_COUNT)
    _raw_title: bytes | None = field(default=None, repr=False)
    _raw_artist: bytes | None = field(default=None, repr=False)
    _raw_comment: bytes | None = field(default=None, repr=False)
    _raw_trailing_orders: tuple[int, int, int, int] = field(default=(0, 0, 0, 0), repr=False)
    _raw_cell_volumes: dict[tuple[int, int], int] = field(default_factory=dict, repr=False)


def _read_instrument(r: BinaryReader, version: int, inst_idx: int) -> UGEInstrument:
    raw_type = r.read_u32le()
    if raw_type not in (0, 1, 2):
        raise FormatError(f"Invalid UGE instrument type {raw_type} at slot {inst_idx}.")
    itype = UGE_INSTRUMENT_TYPES[raw_type]
    name, raw_name = _decode_short_string(r.read_bytes(256))
    length = r.read_u32le()
    if length > 255:
        raise FormatError(f"Invalid UGE instrument length {length} at slot {inst_idx}.")
    if itype != "wave" and length > 63:
        length = min(63, length)
    length_enabled_b = r.read_u8()
    if length_enabled_b > 1:
        raise FormatError(f"Invalid UGE length_enabled byte {length_enabled_b} at slot {inst_idx}.")
    initial_vol = min(15, r.read_u8())
    vol_dir_raw = r.read_u32le()
    if vol_dir_raw > 1:
        raise FormatError(f"Invalid UGE volume sweep direction {vol_dir_raw} at slot {inst_idx}.")
    vol_sweep = r.read_u8()
    if vol_sweep > 7:
        vol_sweep = vol_sweep & 0x07

    sweep_time = r.read_u32le()
    if sweep_time > 7:
        raise FormatError(f"Invalid UGE frequency sweep time {sweep_time} at slot {inst_idx}.")
    sweep_dir_raw = r.read_u32le()
    if sweep_dir_raw > 1:
        raise FormatError(f"Invalid UGE frequency sweep direction {sweep_dir_raw} at slot {inst_idx}.")
    sweep_shift = r.read_u32le()
    if sweep_shift > 7:
        raise FormatError(f"Invalid UGE frequency sweep shift {sweep_shift} at slot {inst_idx}.")
    duty = r.read_u8()
    if duty > 3:
        raise FormatError(f"Invalid UGE duty cycle {duty} at slot {inst_idx}.")
    out_level = r.read_u32le()
    if out_level > 3:
        raise FormatError(f"Invalid UGE wave output level {out_level} at slot {inst_idx}.")
    waveform = r.read_u32le()
    if waveform >= UGE_WAVE_COUNT:
        raise FormatError(f"Invalid UGE waveform index {waveform} at slot {inst_idx}.")

    sub_enabled = False
    sub_rows = [UGESubpatternRow() for _ in range(UGE_PATTERN_ROWS)]
    noise_macro: tuple[int, ...] = (0, 0, 0, 0, 0, 0)
    legacy_shift = 0
    legacy_div = 0

    if version >= 6:
        cstep_raw = r.read_u32le()
        if cstep_raw > 1:
            raise FormatError(f"Invalid UGE noise counter_step {cstep_raw} at slot {inst_idx}.")
        counter_step = UGE_COUNTER_STEPS[cstep_raw]
        sub_en_b = r.read_u8()
        if sub_en_b > 1:
            raise FormatError(f"Invalid UGE subpattern_enabled byte {sub_en_b} at slot {inst_idx}.")
        sub_enabled = sub_en_b != 0
        raw_sub = r.read_bytes(UGE_PATTERN_ROWS * _SUBCELL_STRUCT.size)
        for row_idx in range(UGE_PATTERN_ROWS):
            s_note, s_unused, s_jump, s_ecode, s_eparam = _SUBCELL_STRUCT.unpack_from(
                raw_sub, row_idx * _SUBCELL_STRUCT.size
            )
            note_opt: int | None = None if (s_note == UGE_NO_NOTE or s_note < 0) else s_note
            if note_opt is not None and note_opt > 71:
                raise FormatError(
                    f"Invalid UGE subpattern note {s_note} at instrument {inst_idx} row {row_idx}."
                )
            if s_jump < 0 or s_jump > 64:
                raise FormatError(
                    f"Invalid UGE subpattern jump {s_jump} at instrument {inst_idx} row {row_idx}."
                )
            fx: Effect | None = None
            if s_ecode != 0 or s_eparam != 0:
                if not (0 <= s_ecode <= 15):
                    raise FormatError(
                        f"Invalid UGE subpattern effect code {s_ecode} at instrument {inst_idx} row {row_idx}."
                    )
                fx = Effect(f"{s_ecode:X}", s_eparam)
            sub_rows[row_idx] = UGESubpatternRow(note=note_opt, jump=s_jump, effect=fx, _unused=s_unused)
    else:
        legacy_shift = r.read_u32le()
        cstep_raw = r.read_u32le()
        if cstep_raw > 1:
            raise FormatError(f"Invalid UGE noise counter_step {cstep_raw} at slot {inst_idx}.")
        counter_step = UGE_COUNTER_STEPS[cstep_raw]
        legacy_div = r.read_u32le()
        if version >= 4:
            noise_macro = struct.unpack("<6b", r.read_bytes(6))

    return UGEInstrument(
        name=name,
        instrument_type=itype,
        length=length,
        length_enabled=length_enabled_b != 0,
        initial_volume=initial_vol,
        vol_sweep_direction=UGE_SWEEP_DIRECTIONS[vol_dir_raw],
        vol_sweep_amount=vol_sweep,
        sweep_time=sweep_time,
        sweep_direction=UGE_SWEEP_DIRECTIONS[sweep_dir_raw],
        sweep_shift=sweep_shift,
        duty=duty,
        output_level=out_level,
        waveform=waveform,
        counter_step=counter_step,
        subpattern_enabled=sub_enabled,
        subpattern=sub_rows,
        noise_macro=noise_macro,
        _legacy_shift_clock_freq=legacy_shift,
        _legacy_dividing_ratio=legacy_div,
        _raw_name=raw_name,
    )


def parse_uge_bytes(data: bytes) -> UGEParsedData:
    """Parse a hUGETracker ``.uge`` v0–v6 binary payload into :class:`UGEParsedData`."""
    if len(data) < 4 + 3 * 256:
        raise TruncatedDataError(f"UGE file truncated ({len(data)} bytes).")

    r = BinaryReader(data)
    version = r.read_u32le()
    if version < UGE_MIN_VERSION or version > UGE_MAX_VERSION:
        raise FormatError(f"Unsupported hUGETracker .uge version {version} (supported: 0..6).")

    title, raw_title = _decode_short_string(r.read_bytes(256))
    artist, raw_artist = _decode_short_string(r.read_bytes(256))
    comment, raw_comment = _decode_short_string(r.read_bytes(256))

    inst_count = UGE_INSTRUMENTS_PER_BANK if version < 3 else UGE_TOTAL_INSTRUMENTS
    parsed_insts = [_read_instrument(r, version, idx) for idx in range(inst_count)]

    if version < 3:
        duty_bank, wave_bank, noise_bank = _default_instrument_bank()
        for idx, inst in enumerate(parsed_insts):
            if inst.instrument_type == "duty":
                duty_bank[idx] = inst
            elif inst.instrument_type == "wave":
                wave_bank[idx] = inst
            else:
                noise_bank[idx] = inst
    else:
        duty_bank = parsed_insts[0:15]
        wave_bank = parsed_insts[15:30]
        noise_bank = parsed_insts[30:45]

    # 16 waveforms (33 bytes in v0..v2 due to historical off-by-one, 32 bytes in v3..v6)
    wave_stride = 33 if version < 3 else UGE_WAVE_LENGTH
    wavetables: list[UGEWave] = []
    for _ in range(UGE_WAVE_COUNT):
        raw_w = r.read_bytes(wave_stride)
        wavetables.append(UGEWave.from_raw_bytes(raw_w[:UGE_WAVE_LENGTH]))

    ticks_per_row = r.read_u32le()
    if ticks_per_row < 1 or ticks_per_row > 255:
        raise FormatError(f"Invalid UGE ticks_per_row {ticks_per_row} (expected 1..255).")

    timer_enabled = False
    timer_divider = 0
    if version >= 6:
        te_b = r.read_u8()
        if te_b > 1:
            raise FormatError(f"Invalid UGE timer_enabled byte {te_b}.")
        timer_enabled = te_b != 0
        timer_divider = r.read_u32le()
        if timer_divider > 255:
            raise FormatError(f"Invalid UGE timer_divider {timer_divider} (expected 0..255).")

    # Migrate legacy v4/v5 noise macros into v6 subpatterns (matching song.pas UpgradeSong).
    # Clear legacy noise_macro after migration so song.diff(roundtripped_v6) stays empty.
    if 4 <= version < 6:
        for n_inst in noise_bank:
            en, sub_rows = _noise_macro_to_subpattern(n_inst.noise_macro, ticks_per_row)
            n_inst.subpattern_enabled = en
            n_inst.subpattern = sub_rows
            n_inst.noise_macro = (0, 0, 0, 0, 0, 0)

    # Patterns
    pat_count = r.read_u32le()
    if pat_count > _MAX_UGE_PATTERNS:
        raise FormatError(f"UGE pattern count {pat_count} exceeds safety limit ({_MAX_UGE_PATTERNS}).")
    cell_struct = _CELL_V6_STRUCT if version >= 6 else _CELL_V1_STRUCT
    pat_bytes_each = (4 if version >= 5 else 0) + UGE_PATTERN_ROWS * cell_struct.size
    check_alloc_bound(pat_count, pat_bytes_each, max_bytes=64 * 1024 * 1024, what="UGE patterns")

    patterns: dict[int, Track] = {}
    pattern_key_order: list[int] = []
    raw_cell_volumes: dict[tuple[int, int], int] = {}

    for p_i in range(pat_count):
        pat_id = r.read_u32le() if version >= 5 else p_i
        if pat_id in patterns:
            # Compatibility with old GB Studio 3.0.2 v5 exports that wrote duplicate IDs
            pat_id = p_i
            while pat_id in patterns:
                pat_id += 1
        raw_pat = r.read_bytes(UGE_PATTERN_ROWS * cell_struct.size)
        cells: dict[int, Cell] = {}
        for row_idx in range(UGE_PATTERN_ROWS):
            ofs = row_idx * cell_struct.size
            if version >= 6:
                c_note, c_inst, c_vol, c_ecode, c_eparam = _CELL_V6_STRUCT.unpack_from(raw_pat, ofs)
                if c_vol != 0:
                    raw_cell_volumes[(pat_id, row_idx)] = c_vol
            else:
                c_note, c_inst, c_ecode, c_eparam = _CELL_V1_STRUCT.unpack_from(raw_pat, ofs)

            note_s = _note_code_to_str(c_note)
            inst_val: int | None = None
            if c_inst != 0:
                if not (1 <= c_inst <= UGE_INSTRUMENTS_PER_BANK):
                    raise FormatError(
                        f"UGE pattern {pat_id} row {row_idx} has out-of-range instrument {c_inst} (expected 0..15)."
                    )
                inst_val = c_inst - 1

            fxs: tuple[Effect | None, ...] = ()
            if c_ecode != 0 or c_eparam != 0:
                if not (0 <= c_ecode <= 15):
                    raise FormatError(
                        f"UGE pattern {pat_id} row {row_idx} has invalid effect code {c_ecode}."
                    )
                fxs = (Effect(f"{c_ecode:X}", c_eparam),)

            if note_s or inst_val is not None or fxs:
                cells[row_idx] = Cell(note=note_s, instrument=inst_val, volume=None, effects=fxs)

        patterns[pat_id] = Track._from_cells(UGE_PATTERN_ROWS, cells)
        pattern_key_order.append(pat_id)

    # OrderMatrix: 4 channels, each stored as u32 raw_count + raw_count * u32 (with 1 trailing sentinel)
    ch_orders: list[list[int]] = []
    trailing_sentinels: list[int] = [0, 0, 0, 0]
    for ch in range(UGE_CHANNEL_COUNT):
        raw_cnt = r.read_u32le()
        if raw_cnt == 0 or raw_cnt > _MAX_UGE_ORDERS:
            raise FormatError(f"Invalid UGE order count {raw_cnt} on channel {ch}.")
        check_alloc_bound(raw_cnt, 4, max_bytes=4 * 1024 * 1024, what=f"UGE channel {ch} orders")
        arr = list(struct.unpack(f"<{raw_cnt}I", r.read_bytes(raw_cnt * 4)))
        trailing_sentinels[ch] = arr[-1]
        ch_orders.append(arr[:-1])

    n_orders = max((len(o) for o in ch_orders), default=0)
    if n_orders == 0:
        order_rows = [[0, 0, 0, 0]]
    else:
        for ch in range(UGE_CHANNEL_COUNT):
            if len(ch_orders[ch]) != n_orders:
                raise FormatError(
                    f"Inconsistent UGE order lengths across channels: {[len(o) for o in ch_orders]}."
                )
        order_rows = [[ch_orders[ch][o] for ch in range(UGE_CHANNEL_COUNT)] for o in range(n_orders)]

    # Migrate legacy v0..v3 CH4 (Noise) pattern notes to v4+ polynomial note codes
    # (matching official SuperDisk/hUGETracker song.pas:667-730 UpgradeSong).
    # If a pattern is shared between CH4 and a melodic channel (CH0..CH2), clone it to a
    # fresh ID for CH4 so melodic channels are not altered.
    if version < 4 and order_rows:
        ch4_pat_ids = {row[3] for row in order_rows}
        melodic_pat_ids = {row[ch] for row in order_rows for ch in range(3)}
        next_pat_id = max(patterns.keys(), default=-1) + 1
        shared_remap: dict[int, int] = {}
        for pat_id in sorted(ch4_pat_ids):
            tr = patterns.get(pat_id)
            if tr is None:
                continue
            converted_cells: dict[int, Cell] = {}
            changed = False
            for r_idx, cell in tr.iter_nonempty():
                if cell.note and cell.instrument is not None:
                    old_code = note_to_semitone(cell.note) - UGE_MIN_SEMITONE
                    new_code = _convert_v1_v3_ch4_note_code(old_code)
                    if new_code != old_code:
                        changed = True
                        converted_cells[r_idx] = Cell(
                            note=semitone_to_note(UGE_MIN_SEMITONE + new_code),
                            instrument=cell.instrument,
                            volume=cell.volume,
                            effects=cell.effects,
                        )
                        continue
                converted_cells[r_idx] = cell
            if changed:
                if pat_id in melodic_pat_ids:
                    while next_pat_id in patterns:
                        next_pat_id += 1
                    patterns[next_pat_id] = Track._from_cells(UGE_PATTERN_ROWS, converted_cells)
                    pattern_key_order.append(next_pat_id)
                    shared_remap[pat_id] = next_pat_id
                    next_pat_id += 1
                else:
                    patterns[pat_id] = Track._from_cells(UGE_PATTERN_ROWS, converted_cells)
        if shared_remap:
            for row in order_rows:
                if row[3] in shared_remap:
                    row[3] = shared_remap[row[3]]

    max_tid = max(
        255,
        max(patterns.keys(), default=0),
        max((tid for row in order_rows for tid in row), default=0),
    )
    matrix = OrderMatrix(
        UGE_CHANNEL_COUNT,
        order_rows,
        supports_transposes=False,
        max_track_idx=max_tid,
    )

    # Routines (v2..v6: 16 AnsiStrings)
    routines: list[str] = [""] * UGE_ROUTINE_COUNT
    if version >= 2:
        for idx in range(UGE_ROUTINE_COUNT):
            rlen = r.read_u32le()
            if rlen > _MAX_UGE_ROUTINE_BYTES:
                raise FormatError(f"UGE routine {idx} length {rlen} exceeds safety limit.")
            if rlen > 0:
                rb = r.read_bytes(rlen)
                try:
                    routines[idx] = rb.decode("utf-8")
                except UnicodeDecodeError:
                    routines[idx] = rb.decode("latin-1")

    if r.remaining > 0:
        raise FormatError(f"UGE file contains {r.remaining} unexpected trailing byte(s).")

    return UGEParsedData(
        format_version=version,
        title=title,
        artist=artist,
        comment=comment,
        duty_instruments=duty_bank,
        wave_instruments=wave_bank,
        noise_instruments=noise_bank,
        wavetables=wavetables,
        ticks_per_row=ticks_per_row,
        timer_enabled=timer_enabled,
        timer_divider=timer_divider,
        patterns=patterns,
        pattern_key_order=pattern_key_order,
        orders=matrix,
        routines=routines,
        _raw_title=raw_title,
        _raw_artist=raw_artist,
        _raw_comment=raw_comment,
        _raw_trailing_orders=(
            trailing_sentinels[0],
            trailing_sentinels[1],
            trailing_sentinels[2],
            trailing_sentinels[3],
        ),
        _raw_cell_volumes=raw_cell_volumes,
    )


def _write_instrument_v6(w: BinaryWriter, inst: UGEInstrument, slot_idx: int) -> None:
    if inst.instrument_type not in UGE_INSTRUMENT_TYPES:
        raise FormatError(f"Unsupported UGE instrument_type {inst.instrument_type!r} at slot {slot_idx}.")
    itype_id = UGE_INSTRUMENT_TYPES.index(inst.instrument_type)
    w.write_u32le(itype_id)
    w.write_bytes(_encode_short_string(inst.name, raw_hint=inst._raw_name, field_name=f"instruments[{slot_idx}].name"))
    w.write_u32le(validate_format_int(inst.length, min_value=0, max_value=255, name="instrument.length"))
    w.write_u8(1 if inst.length_enabled else 0)
    w.write_u8(validate_format_int(inst.initial_volume, min_value=0, max_value=15, name="instrument.initial_volume"))
    w.write_u32le(UGE_SWEEP_DIRECTIONS.index(inst.vol_sweep_direction))
    w.write_u8(validate_format_int(inst.vol_sweep_amount, min_value=0, max_value=7, name="instrument.vol_sweep_amount"))
    w.write_u32le(validate_format_int(inst.sweep_time, min_value=0, max_value=7, name="instrument.sweep_time"))
    w.write_u32le(UGE_SWEEP_DIRECTIONS.index(inst.sweep_direction))
    w.write_u32le(validate_format_int(inst.sweep_shift, min_value=0, max_value=7, name="instrument.sweep_shift"))
    w.write_u8(validate_format_int(inst.duty, min_value=0, max_value=3, name="instrument.duty"))
    w.write_u32le(validate_format_int(inst.output_level, min_value=0, max_value=3, name="instrument.output_level"))
    w.write_u32le(validate_format_int(inst.waveform, min_value=0, max_value=UGE_WAVE_COUNT - 1, name="instrument.waveform"))
    if inst.counter_step not in UGE_COUNTER_STEPS:
        raise FormatError(f"Invalid UGE counter_step {inst.counter_step!r}; expected 15 or 7.")
    w.write_u32le(UGE_COUNTER_STEPS.index(inst.counter_step))
    w.write_u8(1 if inst.subpattern_enabled else 0)

    if len(inst.subpattern) != UGE_PATTERN_ROWS:
        raise FormatError(
            f"UGE instrument subpattern must have {UGE_PATTERN_ROWS} rows, got {len(inst.subpattern)}."
        )
    sub_buf = bytearray(UGE_PATTERN_ROWS * _SUBCELL_STRUCT.size)
    for r_idx, row in enumerate(inst.subpattern):
        s_note = UGE_NO_NOTE if row.note is None else validate_format_int(row.note, min_value=0, max_value=71, name="subpattern.note")
        s_jump = validate_format_int(row.jump, min_value=0, max_value=64, name="subpattern.jump")
        if row.effect is None:
            s_ec, s_ep = 0, 0
        else:
            s_ec = int(row.effect.code, 16)
            s_ep = 0 if row.effect.param is None else row.effect.param
        _SUBCELL_STRUCT.pack_into(sub_buf, r_idx * _SUBCELL_STRUCT.size, s_note, row._unused, s_jump, s_ec, s_ep)
    w.write_bytes(bytes(sub_buf))


def serialize_uge_bytes(song: UGESong) -> bytes:
    """Serialize ``song`` to canonical hUGETracker v6 ``.uge`` binary bytes."""
    if len(song.duty_instruments) != UGE_INSTRUMENTS_PER_BANK:
        raise FormatError(f"UGESong requires {UGE_INSTRUMENTS_PER_BANK} duty_instruments.")
    if len(song.wave_instruments) != UGE_INSTRUMENTS_PER_BANK:
        raise FormatError(f"UGESong requires {UGE_INSTRUMENTS_PER_BANK} wave_instruments.")
    if len(song.noise_instruments) != UGE_INSTRUMENTS_PER_BANK:
        raise FormatError(f"UGESong requires {UGE_INSTRUMENTS_PER_BANK} noise_instruments.")
    if len(song.wavetables) != UGE_WAVE_COUNT:
        raise FormatError(f"UGESong requires {UGE_WAVE_COUNT} wavetables.")
    if len(song.routines) != UGE_ROUTINE_COUNT:
        raise FormatError(f"UGESong requires {UGE_ROUTINE_COUNT} routines.")

    w = BinaryWriter()
    w.write_u32le(UGE_FORMAT_VERSION)
    w.write_bytes(_encode_short_string(song.title, raw_hint=song._raw_title, field_name="title"))
    w.write_bytes(_encode_short_string(song.author, raw_hint=song._raw_artist, field_name="author"))
    w.write_bytes(_encode_short_string(song.comment, raw_hint=song._raw_comment, field_name="comment"))

    for bank_name, bank, expected_type in (
        ("duty_instruments", song.duty_instruments, "duty"),
        ("wave_instruments", song.wave_instruments, "wave"),
        ("noise_instruments", song.noise_instruments, "noise"),
    ):
        for slot_idx, inst in enumerate(bank):
            if not isinstance(inst, UGEInstrument):
                raise FormatError(f"{bank_name}[{slot_idx}] must be a UGEInstrument, got {type(inst).__name__}.")
            if inst.instrument_type != expected_type:
                raise FormatError(
                    f"{bank_name}[{slot_idx}] has instrument_type={inst.instrument_type!r}; "
                    f"expected {expected_type!r}."
                )

    all_insts = [*song.duty_instruments, *song.wave_instruments, *song.noise_instruments]
    for slot_idx, inst in enumerate(all_insts):
        _write_instrument_v6(w, inst, slot_idx)

    for wt in song.wavetables:
        w.write_bytes(wt.to_raw_bytes())

    w.write_u32le(validate_format_int(song.ticks_per_row, min_value=1, max_value=255, name="ticks_per_row"))
    w.write_u8(1 if song.timer_enabled else 0)
    w.write_u32le(validate_format_int(song.timer_divider, min_value=0, max_value=255, name="timer_divider"))

    sub = song.subsongs[0]
    pool = sub.tracks[0]
    # Preserve original key order for byte-exact v6 round-trips, appending any newly created pattern IDs sorted
    ordered_keys: list[int] = [k for k in song._pattern_key_order if k in pool]
    seen_keys = set(ordered_keys)
    for k in sorted(pool):
        if k not in seen_keys:
            ordered_keys.append(k)
            seen_keys.add(k)
    # Also ensure every pattern ID referenced by the order matrix exists on disk
    for o in range(sub.n_orders):
        for ch in range(UGE_CHANNEL_COUNT):
            tid = sub.orders.get(o, ch)
            if tid not in seen_keys:
                ordered_keys.append(tid)
                seen_keys.add(tid)

    w.write_u32le(len(ordered_keys))
    for pat_id in ordered_keys:
        w.write_u32le(validate_format_int(pat_id, min_value=0, max_value=0x7FFFFFFF, name="pattern_id"))
        tr = pool.get(pat_id)
        if tr is not None and tr.n_rows > UGE_PATTERN_ROWS:
            raise FormatError(f"UGE pattern {pat_id} has {tr.n_rows} rows (maximum {UGE_PATTERN_ROWS}).")
        pat_buf = bytearray(UGE_PATTERN_ROWS * _CELL_V6_STRUCT.size)
        for r_idx in range(UGE_PATTERN_ROWS):
            cell = None if (tr is None or r_idx >= tr.n_rows) else tr._peek_fast(r_idx)
            c_vol = song._raw_cell_volumes.get((pat_id, r_idx), 0)
            if cell is None or cell.is_empty():
                _CELL_V6_STRUCT.pack_into(pat_buf, r_idx * _CELL_V6_STRUCT.size, UGE_NO_NOTE, 0, c_vol, 0, 0)
            else:
                c_note = _str_to_note_code(cell.note)
                c_inst = (
                    0
                    if cell.instrument is None
                    else validate_format_int(cell.instrument, min_value=0, max_value=14, name="instrument") + 1
                )
                fx0 = cell.get_effect(0)
                if fx0 is None:
                    c_ec, c_ep = 0, 0
                else:
                    c_ec = int(fx0.code, 16)
                    c_ep = 0 if fx0.param is None else fx0.param
                _CELL_V6_STRUCT.pack_into(pat_buf, r_idx * _CELL_V6_STRUCT.size, c_note, c_inst, c_vol, c_ec, c_ep)
        w.write_bytes(bytes(pat_buf))

    # OrderMatrix (4 channels, each with n_orders + 1 sentinel entry)
    n_ord = sub.n_orders
    for ch in range(UGE_CHANNEL_COUNT):
        w.write_u32le(n_ord + 1)
        for o in range(n_ord):
            w.write_u32le(sub.orders.get(o, ch))
        w.write_u32le(song._raw_trailing_orders[ch])

    # 16 routines (Free Pascal AnsiString: u32 len + raw bytes)
    for r_idx, routine in enumerate(song.routines):
        if not isinstance(routine, str):
            raise FormatError(f"UGE routine[{r_idx}] must be str, got {type(routine).__name__}.")
        rb = routine.encode("utf-8")
        w.write_u32le(len(rb))
        if rb:
            w.write_bytes(rb)

    return w.to_bytes()


def _inst_size_for_version(version: int) -> int:
    if version < 4:
        return _INST_SIZE_V0_V3
    if version < 6:
        return _INST_SIZE_V4_V5
    return _INST_SIZE_V6


def _validate_uge_fast(data: bytes) -> bool:
    """Fast structural validator for ``is_valid_uge()`` without allocating Track/Cell objects."""
    n = len(data)
    if n < 4 + 3 * 256:
        return False
    version = struct.unpack_from("<I", data, 0)[0]
    if version > UGE_MAX_VERSION:
        return False
    if not (
        _is_plausible_short_string(data[4:260])
        and _is_plausible_short_string(data[260:516])
        and _is_plausible_short_string(data[516:772])
    ):
        return False

    inst_count = UGE_INSTRUMENTS_PER_BANK if version < 3 else UGE_TOTAL_INSTRUMENTS
    inst_size = _inst_size_for_version(version)
    wave_stride = 33 if version < 3 else UGE_WAVE_LENGTH
    pos = 772
    if pos + inst_count * inst_size + UGE_WAVE_COUNT * wave_stride + 4 > n:
        return False

    for _ in range(inst_count):
        itype = struct.unpack_from("<I", data, pos)[0]
        if itype > 2:
            return False
        if not _is_plausible_short_string(data[pos + 4 : pos + 260]):
            return False
        length_v = struct.unpack_from("<I", data, pos + 260)[0]
        len_en = data[pos + 264]
        vol_dir = struct.unpack_from("<I", data, pos + 266)[0]
        sweep_time = struct.unpack_from("<I", data, pos + 271)[0]
        sweep_dir = struct.unpack_from("<I", data, pos + 275)[0]
        sweep_shift = struct.unpack_from("<I", data, pos + 279)[0]
        duty = data[pos + 283]
        out_lvl = struct.unpack_from("<I", data, pos + 284)[0]
        wf = struct.unpack_from("<I", data, pos + 288)[0]
        if (
            length_v > 255
            or len_en > 1
            or vol_dir > 1
            or sweep_time > 7
            or sweep_dir > 1
            or sweep_shift > 7
            or duty > 3
            or out_lvl > 3
            or wf >= UGE_WAVE_COUNT
        ):
            return False
        if version >= 6:
            cstep_raw = struct.unpack_from("<I", data, pos + 292)[0]
            sub_en = data[pos + 296]
            if cstep_raw > 1 or sub_en > 1:
                return False
        else:
            cstep_raw = struct.unpack_from("<I", data, pos + 296)[0]
            if cstep_raw > 1:
                return False
        pos += inst_size

    pos += UGE_WAVE_COUNT * wave_stride
    if pos + 4 > n:
        return False
    ticks_per_row = struct.unpack_from("<I", data, pos)[0]
    if ticks_per_row < 1 or ticks_per_row > 255:
        return False
    pos += 4

    if version >= 6:
        if pos + 5 > n:
            return False
        if data[pos] > 1:
            return False
        timer_div = struct.unpack_from("<I", data, pos + 1)[0]
        if timer_div > 255:
            return False
        pos += 5

    if pos + 4 > n:
        return False
    pat_count = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if pat_count > _MAX_UGE_PATTERNS:
        return False
    pat_bytes_each = (4 if version >= 5 else 0) + UGE_PATTERN_ROWS * (
        _CELL_V6_STRUCT.size if version >= 6 else _CELL_V1_STRUCT.size
    )
    if pat_count * pat_bytes_each > 64 * 1024 * 1024 or pos + pat_count * pat_bytes_each > n:
        return False
    pos += pat_count * pat_bytes_each

    expected_orders: int | None = None
    for _ in range(UGE_CHANNEL_COUNT):
        if pos + 4 > n:
            return False
        raw_cnt = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if raw_cnt == 0 or raw_cnt > _MAX_UGE_ORDERS:
            return False
        if pos + raw_cnt * 4 > n:
            return False
        if expected_orders is None:
            expected_orders = raw_cnt
        elif raw_cnt != expected_orders:
            return False
        pos += raw_cnt * 4

    if version >= 2:
        for _ in range(UGE_ROUTINE_COUNT):
            if pos + 4 > n:
                return False
            rlen = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            if rlen > _MAX_UGE_ROUTINE_BYTES or pos + rlen > n:
                return False
            pos += rlen

    return True


def is_valid_uge(data: bytes) -> bool:
    """Return ``True`` if ``data`` is a structurally valid hUGETracker ``.uge`` v0–v6 module."""
    return _validate_uge_fast(data)


def is_damaged_uge(data: bytes) -> bool:
    """Return ``True`` if ``data`` looks like a damaged or truncated ``.uge`` file."""
    if len(data) < 4 + 3 * 256 + 292:
        return False
    version = struct.unpack_from("<I", data, 0)[0]
    if version > UGE_MAX_VERSION:
        return False
    # Reject all-zero or near-empty buffers (e.g. blank SRAM/disk images)
    if not any(data[:1064]):
        return False
    if not (
        _is_plausible_short_string(data[4:260])
        and _is_plausible_short_string(data[260:516])
        and _is_plausible_short_string(data[516:772])
    ):
        return False
    off = 772
    itype = struct.unpack_from("<I", data, off)[0]
    # v0..v2 store a single mixed 15-slot bank (itype 0..2); v3+ store Duty bank first (itype == 0)
    if version < 3:
        if itype > 2:
            return False
    elif itype != 0:
        return False
    if not _is_plausible_short_string(data[off + 4 : off + 260]):
        return False
    length_v = struct.unpack_from("<I", data, off + 260)[0]
    len_en = data[off + 264]
    init_vol = data[off + 265]
    vol_dir = struct.unpack_from("<I", data, off + 266)[0]
    sweep_time = struct.unpack_from("<I", data, off + 271)[0]
    sweep_dir = struct.unpack_from("<I", data, off + 275)[0]
    sweep_shift = struct.unpack_from("<I", data, off + 279)[0]
    duty = data[off + 283]
    out_lvl = struct.unpack_from("<I", data, off + 284)[0]
    wf = struct.unpack_from("<I", data, off + 288)[0]
    if not (
        length_v <= 255
        and len_en <= 1
        and vol_dir <= 1
        and sweep_time <= 7
        and sweep_dir <= 1
        and sweep_shift <= 7
        and duty <= 3
        and out_lvl <= 3
        and wf < UGE_WAVE_COUNT
    ):
        return False
    if version == 0 and data[4] == 0 and data[260] == 0 and data[off + 4] == 0 and init_vol == 0:
        return False
    # Exact instrument struct sizes: v0..v3=304, v4..v5=310, v6=1385 (SizeOf(TInstrumentV3))
    inst_size = _inst_size_for_version(version)
    if len(data) >= off + inst_size + 4:
        itype2 = struct.unpack_from("<I", data, off + inst_size)[0]
        if version < 3:
            if itype2 > 2:
                return False
        elif itype2 != 0:
            return False
    return True


def probe_uge(path: str, data: bytes) -> ProbeResult:
    """Probe a hUGETracker ``.uge`` module and return a :class:`~pulseroll.probe.ProbeResult`."""
    try:
        parsed = parse_uge_bytes(data)
    except (FormatError, TruncatedDataError) as exc:
        return ProbeResult(
            path=path,
            detected_format="uge",
            supported=False,
            loader="UGESong",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    tick_hz = uge_tick_hz(parsed.timer_enabled, parsed.timer_divider)
    n_orders = parsed.orders.n_orders if parsed.orders is not None else 0
    return ProbeResult(
        path=path,
        detected_format="uge",
        supported=True,
        loader="UGESong",
        warnings=(),
        errors=(),
        metadata={
            "format_version": parsed.format_version,
            "title": parsed.title,
            "author": parsed.artist,
            "comment": parsed.comment,
            "system": "Game Boy DMG",
            "chips": ["Game Boy DMG"],
            "n_channels": UGE_CHANNEL_COUNT,
            "n_patterns": len(parsed.patterns),
            "n_orders": n_orders,
            "ticks_per_row": parsed.ticks_per_row,
            "timer_enabled": parsed.timer_enabled,
            "timer_divider": parsed.timer_divider,
            "tick_hz": tick_hz,
        },
    )
