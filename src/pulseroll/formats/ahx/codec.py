"""Shared binary codec and two-stage probing for AHX (.ahx) and HivelyTracker (.hvl)."""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from ..._binary import BinaryReader, BinaryWriter
from ..._validation import note_to_semitone, parse_note, semitone_to_note
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Subsong, Track
from .instruments import AHXInstrument, PListEntry

if TYPE_CHECKING:
    from .song import _AHXBaseSong

__all__ = [
    "is_damaged_ahx",
    "is_damaged_hvl",
    "is_valid_ahx",
    "is_valid_hvl",
    "load_ahx_or_hvl",
    "probe_ahx",
    "probe_hvl",
    "serialize_ahx",
    "serialize_hvl",
]


def _ahx_header_problem(data: bytes) -> str | None:
    if len(data) < 14:
        return "Truncated 14-byte AHX header."
    if data[:3] != b"THX" or data[3] > 2:
        return "Invalid AHX magic/version."
    name_ptr = struct.unpack_from(">H", data, 4)[0]
    posn = ((data[6] & 0x0F) << 8) | data[7]
    trkl = data[10]
    insn = data[12]
    if posn < 1 or posn > 1000:
        return f"Invalid AHX position count {posn}."
    if trkl < 1 or trkl > 64:
        return f"Invalid AHX track length {trkl}."
    if insn > 64:
        return f"Invalid AHX instrument count {insn}."
    if name_ptr >= len(data):
        return f"AHX string table pointer {name_ptr} is past EOF ({len(data)})."
    return None


def _hvl_header_problem(data: bytes) -> str | None:
    if len(data) < 16:
        return "Truncated 16-byte HivelyTracker header."
    if data[:3] != b"HVL" or data[3] > 1:
        return "Invalid HivelyTracker magic/version."
    name_ptr = struct.unpack_from(">H", data, 4)[0]
    posn = ((data[6] & 0x0F) << 8) | data[7]
    chnn = (data[8] >> 2) + 4
    trkl = data[10]
    insn = data[12]
    stereo_mode = data[15]
    if chnn < 4 or chnn > 16:
        return f"Invalid HivelyTracker channel count {chnn}."
    if posn < 1 or posn > 1000:
        return f"Invalid HivelyTracker position count {posn}."
    if trkl < 1 or trkl > 64:
        return f"Invalid HivelyTracker track length {trkl}."
    if insn > 64:
        return f"Invalid HivelyTracker instrument count {insn}."
    if stereo_mode > 4:
        return f"Invalid HivelyTracker stereo mode {stereo_mode}."
    if name_ptr >= len(data):
        return f"HivelyTracker string table pointer {name_ptr} is past EOF ({len(data)})."
    return None


def is_valid_ahx(data: bytes) -> bool:
    return _ahx_header_problem(data) is None


def is_damaged_ahx(data: bytes) -> bool:
    return len(data) >= 4 and data[:3] == b"THX" and data[3] <= 2


def is_valid_hvl(data: bytes) -> bool:
    return _hvl_header_problem(data) is None


def is_damaged_hvl(data: bytes) -> bool:
    return len(data) >= 4 and data[:3] == b"HVL" and data[3] <= 1


def probe_ahx(path: str, data: bytes) -> ProbeResult:
    problem = _ahx_header_problem(data)
    if problem is not None:
        return ProbeResult(path, "ahx", False, "AHXSong", (), (problem,), {})
    posn = ((data[6] & 0x0F) << 8) | data[7]
    meta: dict[str, object] = {
        "version": data[3],
        "n_channels": 4,
        "n_orders": posn,
        "track_length": data[10],
        "n_tracks": data[11],
        "n_instruments": data[12],
        "n_subsongs": data[13] + 1,
        "speed_multiplier": ((data[6] >> 5) & 3) + 1,
    }
    return ProbeResult(path, "ahx", True, "AHXSong", (), (), meta)


def probe_hvl(path: str, data: bytes) -> ProbeResult:
    problem = _hvl_header_problem(data)
    if problem is not None:
        return ProbeResult(path, "hvl", False, "HVLSong", (), (problem,), {})
    posn = ((data[6] & 0x0F) << 8) | data[7]
    meta: dict[str, object] = {
        "version": data[3],
        "n_channels": (data[8] >> 2) + 4,
        "n_orders": posn,
        "track_length": data[10],
        "n_tracks": data[11],
        "n_instruments": data[12],
        "n_subsongs": data[13] + 1,
        "speed_multiplier": ((data[6] >> 5) & 3) + 1,
        "mixgain": data[14],
        "stereo_mode": data[15],
    }
    return ProbeResult(path, "hvl", True, "HVLSong", (), (), meta)


def _decode_ahx_note(val: int) -> str:
    if val == 0:
        return ""
    if 1 <= val <= 60:
        return semitone_to_note(val + 11)  # 1 = C-1 (12) .. 60 = B-5 (71)
    return ""


def _encode_ahx_note(note: str) -> int:
    if not note:
        return 0
    parsed = parse_note(note)
    if parsed is None:
        raise FormatError(f"Invalid AHX/HVL note {note!r}.")
    semi = note_to_semitone(note)
    val = semi - 11
    if not (1 <= val <= 60):
        raise FormatError(f"AHX/HVL note {note!r} is outside C-1..B-5.")
    return val


def _read_string_table(data: bytes, offset: int, count: int) -> list[str]:
    """Read ``count`` NUL-terminated latin-1 strings starting at ``offset``."""
    out: list[str] = []
    pos = offset
    end = len(data)
    for _ in range(count):
        if pos >= end:
            out.append("")
            continue
        nul = data.find(b"\x00", pos)
        if nul < 0:
            raw = data[pos:end]
            pos = end
        else:
            raw = data[pos:nul]
            pos = nul + 1
        out.append(raw.decode("latin-1", errors="replace"))
    return out


def _ahx_fx_decode(code3: int) -> int:
    if code3 == 6:
        return 12
    if code3 == 7:
        return 15
    return code3


def _ahx_fx_encode(code4: int) -> int:
    if code4 == 12:
        return 6
    if code4 == 15:
        return 7
    if 0 <= code4 <= 5:
        return code4
    raise FormatError(f"PList effect code {code4} is not representable in AHX format (valid: 0..5, 12, 15).")


def load_ahx_or_hvl(song: _AHXBaseSong, data: bytes, *, expect_hvl: bool) -> None:
    """Parse an AHX or HivelyTracker binary module into ``song``."""
    if expect_hvl:
        problem = _hvl_header_problem(data)
        if problem is not None:
            raise TruncatedDataError(problem) if "Truncated" in problem else FormatError(problem)
    else:
        problem = _ahx_header_problem(data)
        if problem is not None:
            raise TruncatedDataError(problem) if "Truncated" in problem else FormatError(problem)

    r = BinaryReader(data)
    _magic = r.read_bytes(3)
    version = r.read_u8()
    name_ptr = r.read_u16be()
    b6 = r.read_u8()
    b7 = r.read_u8()
    posn = ((b6 & 0x0F) << 8) | b7
    blank_track0 = bool(b6 & 0x80)
    speed_mult = ((b6 >> 5) & 0x03) + 1

    if expect_hvl:
        b8 = r.read_u8()
        b9 = r.read_u8()
        n_channels = (b8 >> 2) + 4
        restart = ((b8 & 0x03) << 8) | b9
        trkl = r.read_u8()
        trkn = r.read_u8()
        insn = r.read_u8()
        ssn = r.read_u8()
        mixgain = r.read_u8()
        stereo_mode = r.read_u8()
    else:
        n_channels = 4
        restart = r.read_u16be()
        trkl = r.read_u8()
        trkn = r.read_u8()
        insn = r.read_u8()
        ssn = r.read_u8()
        mixgain = 100
        stereo_mode = 2

    if restart >= posn:
        restart = posn - 1

    # Subsong start positions
    extra_starts: list[int] = []
    for _ in range(ssn):
        st = r.read_u16be()
        extra_starts.append(st if st < posn else 0)

    # Order matrix with per-entry transposes
    ord_rows: list[list[int]] = []
    ord_transposes: list[list[int]] = []
    for _ in range(posn):
        row_t: list[int] = []
        row_tr: list[int] = []
        for _ in range(n_channels):
            row_t.append(r.read_u8())
            row_tr.append(r.read_i8())
        ord_rows.append(row_t)
        ord_transposes.append(row_tr)

    orders = OrderMatrix(
        n_channels,
        ord_rows,
        transposes=ord_transposes,
        supports_transposes=True,
        max_track_idx=255,
    )

    # Shared track pool (tracks 0..trkn)
    pool: dict[int, Track] = {}
    for tid in range(trkn + 1):
        if tid == 0 and blank_track0:
            pool[0] = Track._from_cells(trkl, {})
            continue
        cells: dict[int, Cell] = {}
        for row in range(trkl):
            if expect_hvl:
                b0 = r.read_u8()
                if b0 == 0x3F:
                    continue
                nv = b0 & 0x3F
                iv = r.read_u8()
                fx_pair = r.read_u8()
                fx0_cmd = (fx_pair >> 4) & 0x0F
                fx1_cmd = fx_pair & 0x0F
                fx0_param = r.read_u8()
                fx1_param = r.read_u8()
                note = _decode_ahx_note(nv)
                inst: int | None = None if iv == 0 else (iv - 1)
                fxs: list[Effect | None] = [
                    None if (fx0_cmd == 0 and fx0_param == 0) else Effect(f"{fx0_cmd:X}", fx0_param),
                    None if (fx1_cmd == 0 and fx1_param == 0) else Effect(f"{fx1_cmd:X}", fx1_param),
                ]
                cell = Cell(note, inst, None, fxs)
                if not cell.is_empty():
                    cells[row] = cell
            else:
                b0 = r.read_u8()
                b1 = r.read_u8()
                b2 = r.read_u8()
                nv = (b0 >> 2) & 0x3F
                iv = ((b0 & 0x03) << 4) | (b1 >> 4)
                fx_cmd = b1 & 0x0F
                fx_param = b2
                note = _decode_ahx_note(nv)
                inst_a: int | None = None if iv == 0 else (iv - 1)
                fxs_a: list[Effect | None] = (
                    [] if (fx_cmd == 0 and fx_param == 0) else [Effect(f"{fx_cmd:X}", fx_param)]
                )
                cell = Cell(note, inst_a, None, fxs_a)
                if not cell.is_empty():
                    cells[row] = cell
        pool[tid] = Track._from_cells(trkl, cells)

    # Strings: song title + insn instrument names
    names = _read_string_table(data, name_ptr, insn + 1)
    song.title = names[0]

    # Instruments (1..insn -> stored 0-based in song.instruments[0..insn-1])
    instruments: list[AHXInstrument] = []
    for idx in range(insn):
        ib = r.read_bytes(22)
        plist_len = ib[21]
        entries: list[PListEntry] = []
        for _ in range(plist_len):
            if expect_hvl:
                pb = r.read_bytes(5)
                entries.append(
                    PListEntry(
                        fx0=pb[0] & 0x0F,
                        fx1=(pb[1] >> 3) & 0x0F,
                        waveform=pb[1] & 0x07,
                        fixed=bool((pb[2] >> 6) & 1),
                        note=pb[2] & 0x3F,
                        fx0_param=pb[3],
                        fx1_param=pb[4],
                    )
                )
            else:
                pb = r.read_bytes(4)
                fx1 = _ahx_fx_decode((pb[0] >> 5) & 0x07)
                fx0 = _ahx_fx_decode((pb[0] >> 2) & 0x07)
                p0 = pb[2]
                p1 = pb[3]
                if version == 0 and fx0 == 4 and (p0 & 0xF0):
                    p0 &= 0x0F
                if version == 0 and fx1 == 4 and (p1 & 0xF0):
                    p1 &= 0x0F
                entries.append(
                    PListEntry(
                        fx0=fx0,
                        fx1=fx1,
                        waveform=((pb[0] << 1) & 6) | (pb[1] >> 7),
                        fixed=bool((pb[1] >> 6) & 1),
                        note=pb[1] & 0x3F,
                        fx0_param=p0,
                        fx1_param=p1,
                    )
                )
        instruments.append(
            AHXInstrument(
                name=names[idx + 1] if (idx + 1) < len(names) else "",
                volume=ib[0],
                filter_speed=((ib[1] >> 3) & 0x1F) | ((ib[12] >> 2) & 0x20),
                wave_length=ib[1] & 0x07,
                envelope_a_frames=ib[2],
                envelope_a_volume=ib[3],
                envelope_d_frames=ib[4],
                envelope_d_volume=ib[5],
                envelope_s_frames=ib[6],
                envelope_r_frames=ib[7],
                envelope_r_volume=ib[8],
                filter_lower=ib[12] & 0x7F,
                vibrato_delay=ib[13],
                hardcut_release=bool(ib[14] & 0x80),
                hardcut_release_frames=(ib[14] >> 4) & 0x07,
                vibrato_depth=ib[14] & 0x0F,
                vibrato_speed=ib[15],
                square_lower=ib[16],
                square_upper=ib[17],
                square_speed=ib[18],
                filter_upper=ib[19] & 0x3F,
                plist_speed=ib[20],
                plist=entries,
            )
        )

    song.format_version = version
    song.speed_multiplier = speed_mult
    song.mixgain = mixgain
    song.stereo_mode = stereo_mode
    song.track_pool = pool
    song.instruments = instruments
    song.load_warnings = []

    fx_cols = [2 if expect_hvl else 1] * n_channels
    tick_hz = 50.0 * speed_mult
    subsongs: list[Subsong] = [
        Subsong(
            n_channels,
            n_rows=trkl,
            orders=orders,
            tracks=[pool for _ in range(n_channels)],
            shared_track_pool=True,
            effect_columns=fx_cols,
            tick_hz=tick_hz,
            speeds=[6],
            start_order=0,
            restart_order=restart,
            supports_transposes=True,
            max_track_idx=255,
        )
    ]
    for st in extra_starts:
        subsongs.append(
            Subsong(
                n_channels,
                n_rows=trkl,
                orders=orders,
                tracks=[pool for _ in range(n_channels)],
                shared_track_pool=True,
                effect_columns=fx_cols,
                tick_hz=tick_hz,
                speeds=[6],
                start_order=st,
                restart_order=restart,
                supports_transposes=True,
                max_track_idx=255,
            )
        )
    song.subsongs = subsongs
    song.current_subsong = 0


def _encode_hex_fx(code: str) -> int:
    if len(code) != 1 or code not in "0123456789ABCDEF":
        raise FormatError(f"Invalid AHX/HVL effect code {code!r}; expected single hex digit '0'..'F'.")
    return int(code, 16)


def _serialize_common(song: _AHXBaseSong, *, is_hvl: bool) -> bytes:
    sub0 = song.subsongs[0]
    orders = sub0.orders
    n_channels = orders.n_channels
    posn = orders.n_orders
    trkl = sub0.n_rows
    pool = song.track_pool

    if is_hvl:
        if not (4 <= n_channels <= 16):
            raise FormatError(f"HivelyTracker channel count must be 4..16, got {n_channels}.")
    else:
        if n_channels != 4:
            raise FormatError(f"AHX channel count must be 4, got {n_channels}.")
    if not (1 <= posn <= 1000):
        raise FormatError(f"AHX/HVL position count must be 1..1000, got {posn}.")
    if not (1 <= trkl <= 64):
        raise FormatError(f"AHX/HVL track length must be 1..64, got {trkl}.")
    if not (1 <= song.speed_multiplier <= 4):
        raise FormatError(f"AHX/HVL speed_multiplier must be 1..4, got {song.speed_multiplier}.")
    if is_hvl:
        if not (0 <= song.mixgain <= 255):
            raise FormatError(f"HivelyTracker mixgain must be 0..255, got {song.mixgain}.")
        if not (0 <= song.stereo_mode <= 4):
            raise FormatError(f"HivelyTracker stereo_mode must be 0..4, got {song.stereo_mode}.")

    max_order_tid = max((orders.get(o, ch) for o in range(posn) for ch in range(n_channels)), default=0)
    max_tid = max(max(pool, default=0), max_order_tid)
    if max_tid > 255:
        raise FormatError(f"AHX/HVL track index {max_tid} exceeds maximum (255).")

    track0 = pool.get(0)
    blank_track0 = track0 is None or track0.is_empty()
    extra_starts = [s.start_order for s in song.subsongs[1:]]
    if len(extra_starts) > 255:
        raise FormatError(f"AHX/HVL supports at most 255 extra subsongs, got {len(extra_starts)}.")
    insn = len(song.instruments)
    if insn > 64:
        raise FormatError(f"AHX/HVL supports at most 64 instruments, got {insn}.")

    w = BinaryWriter()
    if is_hvl:
        w.write_bytes(b"HVL")
        w.write_u8(max(0, min(1, song.format_version)))
    else:
        w.write_bytes(b"THX")
        w.write_u8(max(0, min(2, song.format_version)))

    name_ptr_pos = w.tell()
    w.write_u16be(0)  # patched once string table offset is known

    b6 = ((1 if blank_track0 else 0) << 7) | (((song.speed_multiplier - 1) & 0x03) << 5) | ((posn >> 8) & 0x0F)
    w.write_u8(b6)
    w.write_u8(posn & 0xFF)

    restart = min(sub0.restart_order, max(0, posn - 1))
    if is_hvl:
        b8 = (((n_channels - 4) & 0x3F) << 2) | ((restart >> 8) & 0x03)
        w.write_u8(b8)
        w.write_u8(restart & 0xFF)
    else:
        w.write_u16be(restart)

    w.write_u8(trkl)
    w.write_u8(max_tid)
    w.write_u8(insn)
    w.write_u8(len(extra_starts))
    if is_hvl:
        w.write_u8(song.mixgain)
        w.write_u8(song.stereo_mode)

    for st in extra_starts:
        if not (0 <= st < posn):
            raise FormatError(f"Subsong start_order {st} out of range 0..{posn - 1}.")
        w.write_u16be(st)

    for o in range(posn):
        for ch in range(n_channels):
            w.write_u8(orders.get(o, ch))
            w.write_i8(orders.get_transpose(o, ch))

    max_cell_inst = 254 if is_hvl else 62
    for tid in range(max_tid + 1):
        if tid == 0 and blank_track0:
            continue
        tr = pool.get(tid)
        for row in range(trkl):
            cell = tr.peek_cell(row) if (tr is not None and row < tr.n_rows) else Cell()
            if cell.instrument is not None and not (0 <= cell.instrument <= max_cell_inst):
                raise FormatError(
                    f"Cell instrument {cell.instrument} out of range 0..{max_cell_inst} for {'HVL' if is_hvl else 'AHX'}."
                )
            if is_hvl:
                if cell.is_empty():
                    w.write_u8(0x3F)
                    continue
                nv = _encode_ahx_note(cell.note)
                iv = 0 if cell.instrument is None else (cell.instrument + 1)
                fx0 = cell.get_effect(0)
                fx1 = cell.get_effect(1)
                c0 = 0 if fx0 is None else _encode_hex_fx(fx0.code)
                p0 = 0 if (fx0 is None or fx0.param is None) else fx0.param
                c1 = 0 if fx1 is None else _encode_hex_fx(fx1.code)
                p1 = 0 if (fx1 is None or fx1.param is None) else fx1.param
                w.write_u8(nv & 0x3F)
                w.write_u8(iv)
                w.write_u8(((c0 & 0x0F) << 4) | (c1 & 0x0F))
                w.write_u8(p0)
                w.write_u8(p1)
            else:
                nv = _encode_ahx_note(cell.note)
                iv = 0 if cell.instrument is None else (cell.instrument + 1)
                fx0 = cell.get_effect(0)
                c0 = 0 if fx0 is None else _encode_hex_fx(fx0.code)
                p0 = 0 if (fx0 is None or fx0.param is None) else fx0.param
                w.write_u8(((nv & 0x3F) << 2) | ((iv >> 4) & 0x03))
                w.write_u8(((iv & 0x0F) << 4) | (c0 & 0x0F))
                w.write_u8(p0)

    # Instruments
    for inst in song.instruments:
        if len(inst.plist) > 255:
            raise FormatError(f"AHX/HVL instrument PList length {len(inst.plist)} exceeds maximum (255).")
        w.write_u8(inst.volume)
        w.write_u8(((inst.filter_speed & 0x1F) << 3) | (inst.wave_length & 0x07))
        w.write_u8(inst.envelope_a_frames)
        w.write_u8(inst.envelope_a_volume)
        w.write_u8(inst.envelope_d_frames)
        w.write_u8(inst.envelope_d_volume)
        w.write_u8(inst.envelope_s_frames)
        w.write_u8(inst.envelope_r_frames)
        w.write_u8(inst.envelope_r_volume)
        w.write_zeros(3)
        w.write_u8((((inst.filter_speed >> 5) & 0x01) << 7) | (inst.filter_lower & 0x7F))
        w.write_u8(inst.vibrato_delay)
        b14 = (
            ((1 if inst.hardcut_release else 0) << 7)
            | ((inst.hardcut_release_frames & 0x07) << 4)
            | (inst.vibrato_depth & 0x0F)
        )
        w.write_u8(b14)
        w.write_u8(inst.vibrato_speed)
        w.write_u8(inst.square_lower)
        w.write_u8(inst.square_upper)
        w.write_u8(inst.square_speed)
        w.write_u8(inst.filter_upper & 0x3F)
        w.write_u8(inst.plist_speed)
        w.write_u8(len(inst.plist))

        for entry in inst.plist:
            if is_hvl:
                w.write_u8(entry.fx0 & 0x0F)
                w.write_u8(((entry.fx1 & 0x0F) << 3) | (entry.waveform & 0x07))
                w.write_u8(((1 if entry.fixed else 0) << 6) | (entry.note & 0x3F))
                w.write_u8(entry.fx0_param & 0xFF)
                w.write_u8(entry.fx1_param & 0xFF)
            else:
                fx0_3 = _ahx_fx_encode(entry.fx0)
                fx1_3 = _ahx_fx_encode(entry.fx1)
                pb0 = ((fx1_3 & 0x07) << 5) | ((fx0_3 & 0x07) << 2) | ((entry.waveform >> 1) & 0x03)
                pb1 = ((entry.waveform & 0x01) << 7) | ((1 if entry.fixed else 0) << 6) | (entry.note & 0x3F)
                w.write_u8(pb0)
                w.write_u8(pb1)
                w.write_u8(entry.fx0_param & 0xFF)
                w.write_u8(entry.fx1_param & 0xFF)

    # Patch big-endian 16-bit string table offset
    str_offset = w.tell()
    if str_offset > 0xFFFF:
        raise FormatError(f"AHX/HVL string table offset {str_offset} exceeds 16-bit format limit (65535).")
    raw_buf = bytearray(w.to_bytes())
    struct.pack_into(">H", raw_buf, name_ptr_pos, str_offset)

    tw = BinaryWriter()
    tw.write_cstr(song.title, encoding="latin-1", what="Title")
    for inst in song.instruments:
        tw.write_cstr(inst.name, encoding="latin-1", what="Instrument name")
    raw_buf.extend(tw.to_bytes())
    return bytes(raw_buf)


def serialize_ahx(song: _AHXBaseSong) -> bytes:
    return _serialize_common(song, is_hvl=False)


def serialize_hvl(song: _AHXBaseSong) -> bytes:
    return _serialize_common(song, is_hvl=True)
