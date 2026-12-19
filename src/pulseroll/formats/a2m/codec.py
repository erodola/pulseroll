"""AdLib Tracker II (``.a2m`` v1–v14) CRC32, probe, parser, and canonical v14 serializer."""

from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..._binary import DEFAULT_MAX_DECOMPRESSED_BYTES, BinaryWriter
from ..._validation import note_to_semitone, semitone_to_note, validate_bool, validate_int
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Subsong, Track
from .compression import (
    compress_lzh,
    decompress_aplib,
    decompress_lzh,
    decompress_lzss,
    decompress_lzw,
    decompress_sixpack,
    decompress_unpacked,
)
from .effects import a2m_effect_code_from_int, validate_a2m_effect
from .instruments import (
    A2M_CANONICAL_VERSION,
    A2M_CHANNEL_NAMES,
    A2M_DIS_FMREG_COLS,
    A2M_MAGIC,
    A2M_MAX_CHANNELS,
    A2M_MAX_INSTRUMENTS,
    A2M_MAX_MACRO_STEPS,
    A2M_MAX_MACRO_TABLES,
    A2M_MAX_ORDERS,
    A2M_MAX_PATTERNS,
    A2M_MAX_ROWS,
    A2M_MAX_VERSION,
    A2M_MIN_VERSION,
    A2M_PERCUSSION_CHANNEL_NAMES,
    A2MArpeggioTable,
    A2MFMOPLData,
    A2MFMRegEntry,
    A2MFMRegTable,
    A2MInstrument,
    A2MVibratoTable,
)

if TYPE_CHECKING:
    from .song import A2MSong

__all__ = [
    "compute_a2m_crc32",
    "is_damaged_a2m",
    "is_valid_a2m",
    "load_a2m_into",
    "probe_a2m",
    "serialize_a2m",
]

# Uncompressed A2M song-data block sizes (v1–v8 legacy and v9–v14 modern wire layouts)
_OLD_SONGDATA_SIZE = 11_717
_NEW_SONGDATA_V9_SIZE = 1_124_517
_NEW_SONGDATA_V10_SIZE = 1_124_538
_NEW_SONGDATA_V11_SIZE = 1_137_182
_NEW_SONGDATA_V12_SIZE = 1_138_335
_NEW_SONGDATA_V14_SIZE = 1_138_338

_FMREG_TABLE_SIZE = 6 + 255 * 15  # 3831
_ARPVIB_TABLE_SIZE = 260 + 261  # 521
_ZERO_FMREG_TABLE = b"\x00" * _FMREG_TABLE_SIZE
_ZERO_FMREG_STEPS = b"\x00" * (255 * 15)
_ZERO_ARPVIB_TABLE = b"\x00" * _ARPVIB_TABLE_SIZE
_ZERO_PAT_CHAN = b"\x00" * (256 * 6)
_V1_4_PAT_BLOCK_SIZE = 16 * 64 * 9 * 4  # 36864
_V5_8_PAT_BLOCK_SIZE = 8 * 18 * 64 * 4  # 36864
_V9_14_PAT_BLOCK_SIZE = 8 * 20 * 256 * 6  # 245760
_MAX_A2M_CELLS = 262_144

_FIXED_NOTE_FLAG = 0x90
_KEYOFF_NOTE = 0xFF
_INS_4OP_FLAGS_SIZE = 129
_RESERVED_DATA_SIZE = 1024


def _crc32_step(buf: bytes | memoryview, crc: int) -> int:
    """Un-inverted IEEE 802.3 CRC32 accumulation step used by the A2M header checksum."""
    return (zlib.crc32(buf, crc ^ 0xFFFFFFFF) ^ 0xFFFFFFFF) & 0xFFFFFFFF


def compute_a2m_crc32(blocks: list[bytes], header_lens: list[int]) -> int:
    """Compute the exact AdLib Tracker II header CRC32 over compressed blocks and low 16-bit lengths."""
    crc = 0xFFFFFFFF
    for blk in blocks:
        crc = _crc32_step(blk, crc)
    for length in header_lens:
        crc = _crc32_step(struct.pack("<H", length & 0xFFFF), crc)
    return crc


def _depack_block(ffver: int, raw: bytes, max_output: int) -> bytes:
    if ffver in (1, 5):
        return decompress_sixpack(raw, max_output)
    if ffver in (2, 6):
        return decompress_lzw(raw, max_output)
    if ffver in (3, 7):
        return decompress_lzss(raw, max_output)
    if ffver in (4, 8):
        return decompress_unpacked(raw, max_output)
    if ffver in (9, 10, 11):
        return decompress_aplib(raw, max_output)
    if ffver in (12, 13, 14):
        return decompress_lzh(raw, max_output)
    raise UnsupportedFormatError(f"Unsupported AdLib Tracker II (.a2m) version {ffver}.")


def _read_pascal_str(buf: bytes | memoryview, offset: int, max_chars: int) -> str:
    length = min(buf[offset], max_chars)
    return bytes(buf[offset + 1 : offset + 1 + length]).decode("latin-1")


def _write_pascal_str(buf: bytearray, offset: int, text: object, max_chars: int, *, label: str) -> None:
    if not isinstance(text, str):
        raise FormatError(f"Expected str for {label}, got {type(text).__name__}.")
    try:
        encoded = text.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise FormatError(f"{label} contains characters not representable in Latin-1: {exc}") from exc
    if len(encoded) > max_chars:
        raise FormatError(f"{label} ({len(encoded)} bytes) exceeds A2M {max_chars}-byte Pascal string limit.")
    buf[offset] = len(encoded)
    if encoded:
        buf[offset + 1 : offset + 1 + len(encoded)] = encoded


def _parse_a2m_header(data: bytes) -> tuple[int, int, int, list[int], list[bytes], int]:
    """Validate ``.a2m`` header, version, block bounds, and CRC32.

    Returns ``(ffver, npatt, stored_crc, header_lens, active_blocks, data_end)``.
    """
    if len(data) < 10:
        raise TruncatedDataError(f"Truncated A2M header ({len(data)} bytes; minimum 16).")
    if data[:10] != A2M_MAGIC:
        raise FormatError("Missing '_A2module_' magic header.")
    if len(data) < 15:
        raise TruncatedDataError(f"Truncated A2M header ({len(data)} bytes; minimum 16).")

    ffver = data[14]
    if not (A2M_MIN_VERSION <= ffver <= A2M_MAX_VERSION):
        raise UnsupportedFormatError(
            f"Unsupported AdLib Tracker II (.a2m) format version {ffver} (supported: 1..14)."
        )
    if len(data) < 16:
        raise TruncatedDataError(f"Truncated A2M header ({len(data)} bytes; minimum 16).")

    stored_crc = struct.unpack_from("<I", data, 10)[0]
    npatt = data[15]

    if ffver <= 4:
        hdr_size = 26
        max_patts = 64
        pats_per_block = 16
        n_len_fields = 5
        len_fmt = "<5H"
    elif ffver <= 8:
        hdr_size = 34
        max_patts = 64
        pats_per_block = 8
        n_len_fields = 9
        len_fmt = "<9H"
    else:
        hdr_size = 84
        max_patts = 128
        pats_per_block = 8
        n_len_fields = 17
        len_fmt = "<17I"

    if len(data) < hdr_size:
        raise TruncatedDataError(f"Truncated A2M v{ffver} header ({len(data)} bytes; expected {hdr_size}).")
    if npatt == 0 or npatt > max_patts:
        raise FormatError(f"Invalid A2M v{ffver} pattern count {npatt} (expected 1..{max_patts}).")

    header_lens = list(struct.unpack_from(len_fmt, data, 16))
    n_pat_blocks = (npatt - 1) // pats_per_block + 1
    if 1 + n_pat_blocks > n_len_fields:
        raise FormatError(f"A2M v{ffver} pattern count {npatt} exceeds available block length slots.")

    pos = hdr_size
    active_blocks: list[bytes] = []
    for idx in range(1 + n_pat_blocks):
        blen = header_lens[idx]
        if blen == 0:
            raise FormatError(f"A2M v{ffver} active block {idx} has zero length.")
        if pos + blen > len(data):
            raise TruncatedDataError(
                f"Truncated A2M v{ffver} block {idx} (need {blen} bytes at offset {pos}, file size {len(data)})."
            )
        active_blocks.append(data[pos : pos + blen])
        pos += blen

    calc_crc = compute_a2m_crc32(active_blocks, header_lens)
    if calc_crc != stored_crc:
        raise FormatError(f"A2M CRC32 mismatch (header=0x{stored_crc:08X}, computed=0x{calc_crc:08X}).")

    return ffver, npatt, stored_crc, header_lens, active_blocks, pos


def _convert_v1_4_effect(def_b: int, val_b: int) -> tuple[int, int]:
    """Migrate legacy v1–v4 effect bytes to modern AdLib Tracker II effect numbering.

    Returns ``(-1, 1)`` for legacy ``F5`` (switch ADSR to carrier) and ``(-1, 0)``
    for legacy ``F6`` (switch ADSR to modulator); ADSR operator selection is
    resolved in playback order during pattern unpacking.
    """
    simple = {
        0x00: 0,   # Arpeggio
        0x01: 1,   # Frequency slide up
        0x02: 2,   # Frequency slide down
        0x03: 7,   # Fine frequency slide up
        0x04: 8,   # Fine frequency slide down
        0x05: 3,   # Tone portamento
        0x06: 5,   # Tone portamento + volume slide
        0x07: 4,   # Vibrato
        0x08: 6,   # Vibrato + volume slide
        0x0A: 12,  # Set instrument volume (C)
        0x0B: 13,  # Pattern break (D)
        0x0C: 11,  # Position jump (B)
        0x0D: 15,  # Set speed (F)
        0x0E: 14,  # Set tempo (E)
    }
    if def_b in simple:
        return simple[def_b], val_b
    if def_b == 0x09:  # Set operator intensity
        if val_b & 0xF0:
            return 18, ((val_b >> 4) * 4 + 3)  # I: set carrier volume
        if val_b & 0x0F:
            return 9, ((val_b & 0x0F) * 4 + 3)  # 9: set modulator volume
        return 0, 0
    if def_b == 0x0F:  # Extended
        hi = (val_b >> 4) & 0x0F
        lo = val_b & 0x0F
        if hi == 0x00:  # AM depth -> Z0x
            return 35, (0x00 | lo)
        if hi == 0x01:  # Vibrato depth -> Z1x
            return 35, (0x10 | lo)
        if hi == 0x02:  # Waveform -> Jxy
            return 19, ((lo << 4) | 0x0F) if lo < 4 else (((lo - 4) & 0x0F) | 0xF0)
        if hi == 0x03:  # Manual frequency slide up -> &4x
            return 36, (0x40 | lo)
        if hi == 0x04:  # Manual frequency slide down -> &5x
            return 36, (0x50 | lo)
        if hi == 0x05:  # Volume slide up -> Ax0
            return 10, (lo << 4)
        if hi == 0x06:  # Volume slide down -> A0x
            return 10, lo
        if hi == 0x07:  # Fine volume slide up -> Kx0
            return 20, (lo << 4)
        if hi == 0x08:  # Fine volume slide down -> K0x
            return 20, lo
        if hi == 0x09:  # Retrigger note -> Lxx
            return 21, min(255, lo + 1)
        if hi == 0x0A:  # Attack rate -> initially Z2x (upgraded to Z6x if carrier active)
            return 35, (0x20 | lo)
        if hi == 0x0B:  # Decay rate -> initially Z3x
            return 35, (0x30 | lo)
        if hi == 0x0C:  # Sustain level -> initially Z4x
            return 35, (0x40 | lo)
        if hi == 0x0D:  # Release rate -> initially Z5x
            return 35, (0x50 | lo)
        if hi == 0x0E:  # Feedback -> ZAx
            return 35, (0xA0 | lo)
        if hi == 0x0F:  # Extended command 2 -> ZFx
            sub_map = {
                0: 0,  # Release sustaining sound
                1: 2,  # Lock volume
                2: 3,  # Unlock volume
                3: 4,  # Lock volume and peak
                4: 5,  # Unlock volume and peak
                7: 7,  # Carrier volume slide
                8: 6,  # Modulator volume slide
                9: 8,  # Default volume slide
            }
            if lo == 5:
                return -1, 1  # carrier ADSR toggle sentinel
            if lo == 6:
                return -1, 0  # modulator ADSR toggle sentinel
            if lo in sub_map:
                return 35, (0xF0 | sub_map[lo])
            return 0, 0
    return 0, 0


def _decode_a2m_note(note_byte: int) -> tuple[str, bool]:
    """Decode a raw A2M note byte into ``(note_str, is_fixed_note)``."""
    if note_byte == 0:
        return "", False
    if note_byte == _KEYOFF_NOTE or note_byte == 0x80:
        return "off", False
    if 1 <= note_byte <= 97:
        return semitone_to_note(11 + note_byte), False  # 1 -> C-1 (12) .. 97 -> C-9 (108)
    if _FIXED_NOTE_FLAG + 1 <= note_byte <= _FIXED_NOTE_FLAG + 97:
        return semitone_to_note(11 + (note_byte - _FIXED_NOTE_FLAG)), True
    if 0x81 <= note_byte < _FIXED_NOTE_FLAG:
        return "off", False
    return "", False


def _encode_a2m_note(note: object, *, fixed: bool = False) -> int:
    if not isinstance(note, str):
        raise FormatError(f"Expected str for A2M note, got {type(note).__name__}.")
    if note == "":
        if fixed:
            raise FormatError("A2M fixed-note flag cannot be set on an empty note.")
        return 0
    if note == "off":
        if fixed:
            raise FormatError("A2M fixed-note flag cannot be set on key-off ('off').")
        return _KEYOFF_NOTE
    try:
        semi = note_to_semitone(note)
    except ValueError as exc:
        raise FormatError(str(exc)) from exc
    if not (12 <= semi <= 108):
        raise FormatError(f"A2M note {note!r} is outside allowed range C-1..C-9.")
    idx = semi - 11  # 1..97
    return (_FIXED_NOTE_FLAG + idx) if fixed else idx


def _decode_effect_pair(def_b: int, val_b: int) -> Effect | None:
    if def_b == 0 and val_b == 0:
        return None
    if def_b >= 48:
        return None
    return Effect(a2m_effect_code_from_int(def_b), val_b)


def _import_old_flags(common_flag: int, lock_flags: list[int]) -> None:
    if common_flag & 0x02:
        for i in range(A2M_MAX_CHANNELS):
            lock_flags[i] |= 0x10
    if common_flag & 0x04:
        for i in range(A2M_MAX_CHANNELS):
            lock_flags[i] |= 0x20
    if common_flag & 0x20:
        for i in range(A2M_MAX_CHANNELS):
            lock_flags[i] &= ~0x03


def _parse_a2m_songdata(ffver: int, unpacked: bytes) -> dict[str, object]:
    if ffver <= 8:
        min_old = 11_716 if ffver <= 4 else _OLD_SONGDATA_SIZE
        if len(unpacked) < min_old:
            raise TruncatedDataError(
                f"A2M v{ffver} songdata block is truncated: got {len(unpacked)} bytes, expected at least {min_old}."
            )
        padded = unpacked if len(unpacked) >= _OLD_SONGDATA_SIZE else (unpacked + bytes(_OLD_SONGDATA_SIZE - len(unpacked)))
        title = _read_pascal_str(padded, 0, 42)
        author = _read_pascal_str(padded, 43, 42)

        raw_insts: list[A2MInstrument] = []
        for i in range(250):
            iname = _read_pascal_str(padded, 86 + i * 33, 32)
            ioff = 8336 + i * 13
            fm = A2MFMOPLData.from_bytes(padded[ioff : ioff + 11])
            pan = 0 if ffver <= 4 else padded[ioff + 11]
            ftune = struct.unpack_from("<b", padded, ioff + 12)[0]
            raw_insts.append(A2MInstrument(name=iname, fm_data=fm, panning=pan, fine_tune=ftune, perc_voice=0))
        while raw_insts and raw_insts[-1].is_empty():
            raw_insts.pop()

        raw_orders = list(padded[11586 : 11586 + A2M_MAX_ORDERS])
        tempo = padded[11714] or 50
        speed = padded[11715] or 6
        common_flag = 0 if ffver <= 4 else padded[11716]
        n_channels = 9 if ffver <= 4 else 18
        lock_flags = [0] * A2M_MAX_CHANNELS
        _import_old_flags(common_flag, lock_flags)

        return {
            "title": title,
            "author": author,
            "instruments": raw_insts,
            "arpeggio_tables": {},
            "vibrato_tables": {},
            "raw_orders": raw_orders,
            "tempo": tempo,
            "speed": speed,
            "common_flag": common_flag,
            "patt_len": 64,
            "n_channels": n_channels,
            "macro_speedup": 1,
            "flag_4op": 0,
            "lock_flags": lock_flags,
            "pattern_names": {},
            "ins_4op_flags": bytes(_INS_4OP_FLAGS_SIZE),
            "reserved_data": bytes(_RESERVED_DATA_SIZE),
            "bpm_rows_per_beat": 4,
            "bpm_tempo_finetune": 0,
        }

    # v9..v14
    min_sizes = {
        9: _NEW_SONGDATA_V9_SIZE,
        10: _NEW_SONGDATA_V10_SIZE,
        11: _NEW_SONGDATA_V11_SIZE,
        12: _NEW_SONGDATA_V12_SIZE,
        13: _NEW_SONGDATA_V12_SIZE,
        14: _NEW_SONGDATA_V14_SIZE,
    }
    min_expected = min_sizes[ffver]
    if len(unpacked) < min_expected:
        raise TruncatedDataError(
            f"Decompressed A2M v{ffver} songdata ({len(unpacked)} bytes) is shorter than minimum {min_expected} bytes."
        )
    padded = unpacked + bytes(max(0, _NEW_SONGDATA_V14_SIZE - len(unpacked)))
    mv = memoryview(padded)

    title = _read_pascal_str(mv, 0, 42)
    author = _read_pascal_str(mv, 43, 42)

    raw_insts = []
    for i in range(A2M_MAX_INSTRUMENTS):
        iname = _read_pascal_str(mv, 86 + i * 43, 42)
        ioff = 11051 + i * 14
        fm = A2MFMOPLData.from_bytes(mv[ioff : ioff + 11])
        pan = mv[ioff + 11]
        ftune = struct.unpack_from("<b", mv, ioff + 12)[0]
        pvoice = mv[ioff + 13]

        moff = 14621 + i * _FMREG_TABLE_SIZE
        if padded[moff : moff + _FMREG_TABLE_SIZE] == _ZERO_FMREG_TABLE:
            fmreg: A2MFMRegTable | None = None
        else:
            mlen, mlbeg, mllen, mkoff, marp, mvib = mv[moff : moff + 6]
            step_base = moff + 6
            last_nz = mlen
            raw_steps = padded[step_base : step_base + 255 * 15]
            if raw_steps != _ZERO_FMREG_STEPS:
                nz_end = len(raw_steps.rstrip(b"\x00"))
                inferred = (nz_end + 14) // 15
                if inferred > last_nz:
                    last_nz = inferred
            entries = [
                A2MFMRegEntry.from_bytes(mv[step_base + s * 15 : step_base + (s + 1) * 15])
                for s in range(last_nz)
            ]
            fmreg_obj = A2MFMRegTable(
                length=mlen,
                loop_begin=mlbeg,
                loop_length=mllen,
                keyoff_pos=mkoff,
                arpeggio_table=marp,
                vibrato_table=mvib,
                entries=entries,
            )
            fmreg = None if fmreg_obj.is_empty() else fmreg_obj

        dis_cols = [False] * A2M_DIS_FMREG_COLS
        if ffver >= 11:
            doff = 1130042 + i * A2M_DIS_FMREG_COLS
            dis_cols = [bool(mv[doff + c]) for c in range(A2M_DIS_FMREG_COLS)]

        raw_insts.append(
            A2MInstrument(
                name=iname,
                fm_data=fm,
                panning=pan,
                fine_tune=ftune,
                perc_voice=pvoice,
                fmreg_table=fmreg,
                disabled_fmreg_cols=dis_cols,
            )
        )
    ins_4op_flags = bytes(mv[1137182 : 1137182 + _INS_4OP_FLAGS_SIZE]) if ffver >= 12 else bytes(_INS_4OP_FLAGS_SIZE)
    min_keep_insts = 0
    if ffver >= 12:
        n_4op = min(ins_4op_flags[0], _INS_4OP_FLAGS_SIZE - 1, 128)
        for k in range(n_4op):
            idx1 = ins_4op_flags[1 + k]
            if 1 <= idx1 <= A2M_MAX_INSTRUMENTS - 1:
                min_keep_insts = max(min_keep_insts, idx1 + 1)
    while len(raw_insts) > min_keep_insts and raw_insts[-1].is_empty():
        raw_insts.pop()

    # Shared arpeggio & vibrato macro tables (1..255)
    arpeggio_tables: dict[int, A2MArpeggioTable] = {}
    vibrato_tables: dict[int, A2MVibratoTable] = {}
    for i in range(A2M_MAX_MACRO_TABLES):
        aoff = 991526 + i * _ARPVIB_TABLE_SIZE
        if padded[aoff : aoff + _ARPVIB_TABLE_SIZE] == _ZERO_ARPVIB_TABLE:
            continue
        # Arpeggio: 5 header bytes + 255 uint8
        al, aspd, albeg, allen, akoff = mv[aoff : aoff + 5]
        adata_raw = padded[aoff + 5 : aoff + 260].rstrip(b"\x00")
        a_take = max(al, len(adata_raw))
        if al or aspd or albeg or allen or akoff or a_take:
            arpeggio_tables[i + 1] = A2MArpeggioTable(
                length=al,
                speed=aspd,
                loop_begin=albeg,
                loop_length=allen,
                keyoff_pos=akoff,
                data=list(mv[aoff + 5 : aoff + 5 + a_take]),
            )
        # Vibrato: 6 header bytes + 255 int8
        voff = aoff + 260
        vl, vspd, vdel, vlbeg, vllen, vkoff = mv[voff : voff + 6]
        vdata_raw = padded[voff + 6 : voff + 261].rstrip(b"\x00")
        v_take = max(vl, len(vdata_raw))
        if vl or vspd or vdel or vlbeg or vllen or vkoff or v_take:
            vvals = list(struct.unpack_from(f"<{v_take}b", mv, voff + 6)) if v_take else []
            vibrato_tables[i + 1] = A2MVibratoTable(
                length=vl,
                speed=vspd,
                delay=vdel,
                loop_begin=vlbeg,
                loop_length=vllen,
                keyoff_pos=vkoff,
                data=vvals,
            )

    raw_orders = list(mv[1124381 : 1124381 + A2M_MAX_ORDERS])
    tempo = mv[1124509] or 50
    speed = mv[1124510] or 6
    common_flag = mv[1124511]
    patt_len = struct.unpack_from("<H", mv, 1124512)[0]
    if not (1 <= patt_len <= A2M_MAX_ROWS):
        raise FormatError(f"Invalid A2M pattern length {patt_len} (expected 1..{A2M_MAX_ROWS}).")
    nm_tracks = mv[1124514]
    if not (1 <= nm_tracks <= A2M_MAX_CHANNELS):
        raise FormatError(f"Invalid A2M channel count {nm_tracks} (expected 1..{A2M_MAX_CHANNELS}).")
    macro_speedup = struct.unpack_from("<H", mv, 1124515)[0] or 1

    flag_4op = mv[1124517] if ffver >= 10 else 0
    lock_flags = list(mv[1124518 : 1124518 + A2M_MAX_CHANNELS]) if ffver >= 10 else [0] * A2M_MAX_CHANNELS
    if ffver == 9:
        _import_old_flags(common_flag, lock_flags)

    pattern_names: dict[int, str] = {}
    if ffver >= 11:
        for p_idx in range(A2M_MAX_PATTERNS):
            pname = _read_pascal_str(mv, 1124538 + p_idx * 43, 42)
            if pname:
                pattern_names[p_idx] = pname

    reserved_data = bytes(mv[1137311 : 1137311 + _RESERVED_DATA_SIZE]) if ffver >= 12 else bytes(_RESERVED_DATA_SIZE)
    if ffver >= 14:
        bpm_rpb = mv[1138335]
        bpm_ft = struct.unpack_from("<h", mv, 1138336)[0]
    else:
        bpm_rpb = 4
        bpm_ft = 0

    return {
        "title": title,
        "author": author,
        "instruments": raw_insts,
        "arpeggio_tables": arpeggio_tables,
        "vibrato_tables": vibrato_tables,
        "raw_orders": raw_orders,
        "tempo": tempo,
        "speed": speed,
        "common_flag": common_flag,
        "patt_len": patt_len,
        "n_channels": nm_tracks,
        "macro_speedup": macro_speedup,
        "flag_4op": flag_4op,
        "lock_flags": lock_flags,
        "pattern_names": pattern_names,
        "ins_4op_flags": ins_4op_flags,
        "reserved_data": reserved_data,
        "bpm_rows_per_beat": bpm_rpb,
        "bpm_tempo_finetune": bpm_ft,
    }


def _parse_a2m_patterns(
    ffver: int,
    npatt: int,
    n_channels: int,
    patt_len: int,
    pat_blocks: list[bytes],
    *,
    raw_orders: list[int] | None = None,
    max_decompressed_bytes: int | None = None,
) -> tuple[list[dict[int, Track]], dict[int, set[tuple[int, int]]]]:
    tracks: list[dict[int, Track]] = [{} for _ in range(n_channels)]
    fixed_notes: dict[int, set[tuple[int, int]]] = {}
    rem_budget = max_decompressed_bytes

    def _depack_pat(comp: bytes, fixed_cap: int) -> bytes:
        nonlocal rem_budget
        blk_cap = fixed_cap if rem_budget is None else min(fixed_cap, rem_budget)
        if blk_cap < 0:
            raise FormatError("A2M decompressed pattern data exceeds max_decompressed_bytes limit.")
        out = _depack_block(ffver, comp, blk_cap)
        if rem_budget is not None:
            rem_budget -= len(out)
            if rem_budget < 0:
                raise FormatError("A2M decompressed pattern data exceeds max_decompressed_bytes limit.")
        return out

    if ffver <= 4:
        # First pass: unpack raw v1-v4 pattern events with ADSR toggle sentinels (-1, 0|1)
        # raw_pats[pat_idx][(r, ch)] = (note_s, is_fixed, ins_val, m_def, m_val)
        raw_pats: dict[int, dict[tuple[int, int], tuple[str, bool, int | None, int, int]]] = {}
        for blk_i, comp in enumerate(pat_blocks):
            raw = _depack_pat(comp, _V1_4_PAT_BLOCK_SIZE)
            if len(raw) < _V1_4_PAT_BLOCK_SIZE:
                raw = raw + bytes(_V1_4_PAT_BLOCK_SIZE - len(raw))
            for p_off in range(16):
                pat_idx = blk_i * 16 + p_off
                if pat_idx >= npatt:
                    break
                ev_map: dict[tuple[int, int], tuple[str, bool, int | None, int, int]] = {}
                pat_base = p_off * 64 * 9 * 4
                for r in range(64):
                    row_base = pat_base + r * 9 * 4
                    for ch in range(9):
                        off = row_base + ch * 4
                        note_b, ins_b, def_b, val_b = raw[off], raw[off + 1], raw[off + 2], raw[off + 3]
                        if not (note_b or ins_b or def_b or val_b):
                            continue
                        note_s, is_fixed = _decode_a2m_note(note_b)
                        ins_val = (ins_b - 1) if (1 <= ins_b <= A2M_MAX_INSTRUMENTS) else None
                        m_def, m_val = _convert_v1_4_effect(def_b, val_b)
                        ev_map[(r, ch)] = (note_s, is_fixed, ins_val, m_def, m_val)
                raw_pats[pat_idx] = ev_map

        # Second pass: resolve legacy v1–v4 ADSR carrier/modulator operator toggles in playback order.
        # Walk raw_orders following 0x80|target jumps without cycling, and keep (-1, m_val) sentinels
        # intact until track building so revisited patterns re-apply their F5/F6 toggles.
        adsr_carrier = [False] * 9
        rewritten_pats: set[int] = set()
        order_seq: list[int] = []
        if raw_orders:
            seen_order_pos: set[int] = set()
            o_pos = 0
            while 0 <= o_pos < len(raw_orders) and o_pos not in seen_order_pos:
                seen_order_pos.add(o_pos)
                entry = raw_orders[o_pos]
                if entry >= 0x80:
                    target = entry & 0x7F
                    if target in seen_order_pos:
                        break
                    o_pos = target
                    continue
                if entry in raw_pats:
                    order_seq.append(entry)
                o_pos += 1
        for pat_idx in order_seq:
            ev_map = raw_pats[pat_idx]
            first_visit = pat_idx not in rewritten_pats
            rewritten_pats.add(pat_idx)
            patt_break = 64
            for r in range(64):
                for ch in range(9):
                    ev = ev_map.get((r, ch))
                    if ev is None:
                        continue
                    note_s, is_fixed, ins_val, m_def, m_val = ev
                    if m_def in (11, 13) and patt_break == 64:
                        patt_break = r
                    if m_def == -1:
                        if r <= patt_break:
                            adsr_carrier[ch] = bool(m_val)
                    elif first_visit and m_def == 35 and (0x20 <= m_val <= 0x5F) and adsr_carrier[ch]:
                        ev_map[(r, ch)] = (note_s, is_fixed, ins_val, 35, m_val + 0x40)

        # Build sparse tracks (stripping any remaining sentinels in unvisited patterns)
        for pat_idx, ev_map in raw_pats.items():
            per_ch: list[dict[int, Cell]] = [{} for _ in range(n_channels)]
            for (r, ch), (note_s, is_fixed, ins_val, m_def, m_val) in ev_map.items():
                if m_def == -1:
                    m_def, m_val = 0, 0
                fx0 = _decode_effect_pair(m_def, m_val)
                fxs: tuple[Effect | None, ...] = (fx0,) if fx0 is not None else ()
                cell = Cell(note=note_s, instrument=ins_val, effects=fxs)
                if not cell.is_empty():
                    per_ch[ch][r] = cell
                    if is_fixed and note_s and note_s != "off":
                        fixed_notes.setdefault(pat_idx, set()).add((r, ch))
            for ch in range(n_channels):
                if per_ch[ch]:
                    tracks[ch][pat_idx] = Track._from_cells(patt_len, per_ch[ch])
        return tracks, fixed_notes

    if ffver <= 8:
        for blk_i, comp in enumerate(pat_blocks):
            raw = _depack_pat(comp, _V5_8_PAT_BLOCK_SIZE)
            if len(raw) < _V5_8_PAT_BLOCK_SIZE:
                raw = raw + bytes(_V5_8_PAT_BLOCK_SIZE - len(raw))
            for p_off in range(8):
                pat_idx = blk_i * 8 + p_off
                if pat_idx >= npatt:
                    break
                pat_base = p_off * 18 * 64 * 4
                for ch in range(n_channels):
                    ch_base = pat_base + ch * 64 * 4
                    cells: dict[int, Cell] = {}
                    for r in range(64):
                        off = ch_base + r * 4
                        note_b, ins_b, def_b, val_b = raw[off], raw[off + 1], raw[off + 2], raw[off + 3]
                        if not (note_b or ins_b or def_b or val_b):
                            continue
                        note_s, is_fixed = _decode_a2m_note(note_b)
                        ins_val = (ins_b - 1) if (1 <= ins_b <= A2M_MAX_INSTRUMENTS) else None
                        if def_b == 22:  # legacy v5–v8 manual frequency slide (Mxy) -> &4x / &5x (M00 is a no-op)
                            if val_b >> 4:
                                def_b = 36
                                val_b = 0x40 | (val_b >> 4)
                            elif val_b & 0x0F:
                                def_b = 36
                                val_b = 0x50 | (val_b & 0x0F)
                            else:
                                def_b = 0
                                val_b = 0
                        fx0 = _decode_effect_pair(def_b, val_b)
                        fxs = (fx0,) if fx0 is not None else ()
                        cell = Cell(note=note_s, instrument=ins_val, effects=fxs)
                        if not cell.is_empty():
                            cells[r] = cell
                            if is_fixed and note_s and note_s != "off":
                                fixed_notes.setdefault(pat_idx, set()).add((r, ch))
                    if cells:
                        tracks[ch][pat_idx] = Track._from_cells(patt_len, cells)
        return tracks, fixed_notes

    # v9..v14: 8 patterns x 20 channels x 256 rows x 6 bytes
    total_cells = 0
    for blk_i, comp in enumerate(pat_blocks):
        raw = _depack_pat(comp, _V9_14_PAT_BLOCK_SIZE)
        if len(raw) < _V9_14_PAT_BLOCK_SIZE:
            raw = raw + bytes(_V9_14_PAT_BLOCK_SIZE - len(raw))
        mv = memoryview(raw)
        for p_off in range(8):
            pat_idx = blk_i * 8 + p_off
            if pat_idx >= npatt:
                break
            pat_base = p_off * 20 * 256 * 6
            for ch in range(n_channels):
                ch_base = pat_base + ch * 256 * 6
                # Fast skip if entire channel track is zero
                if raw[ch_base : ch_base + patt_len * 6] == _ZERO_PAT_CHAN[: patt_len * 6]:
                    continue
                cells = {}
                for r in range(patt_len):
                    off = ch_base + r * 6
                    note_b = mv[off]
                    ins_b = mv[off + 1]
                    d0 = mv[off + 2]
                    v0 = mv[off + 3]
                    d1 = mv[off + 4]
                    v1 = mv[off + 5]
                    if not (note_b or ins_b or d0 or v0 or d1 or v1):
                        continue
                    note_s, is_fixed = _decode_a2m_note(note_b)
                    ins_val = (ins_b - 1) if (1 <= ins_b <= A2M_MAX_INSTRUMENTS) else None
                    fx0 = _decode_effect_pair(d0, v0)
                    fx1 = _decode_effect_pair(d1, v1)
                    if fx1 is not None:
                        fxs = (fx0, fx1)
                    elif fx0 is not None:
                        fxs = (fx0,)
                    else:
                        fxs = ()
                    cell = Cell(note=note_s, instrument=ins_val, effects=fxs)
                    if not cell.is_empty():
                        total_cells += 1
                        if total_cells > _MAX_A2M_CELLS:
                            raise FormatError(
                                f"AdLib Tracker II decoded non-empty cell count exceeds safety limit ({_MAX_A2M_CELLS})."
                            )
                        cells[r] = cell
                        if is_fixed and note_s and note_s != "off":
                            fixed_notes.setdefault(pat_idx, set()).add((r, ch))
                if cells:
                    tracks[ch][pat_idx] = Track._from_cells(patt_len, cells)
    return tracks, fixed_notes


def is_valid_a2m(data: bytes) -> bool:
    """Stage 1 format detector for AdLib Tracker II (``.a2m`` v1–v14) modules."""
    if len(data) < 26 or data[:10] != A2M_MAGIC:
        return False
    if not (A2M_MIN_VERSION <= data[14] <= A2M_MAX_VERSION):
        return False
    try:
        _parse_a2m_header(data)
    except (FormatError, UnsupportedFormatError):
        return False
    return True


def is_damaged_a2m(data: bytes) -> bool:
    """Stage 2 format detector recognizing damaged or unsupported-version ``.a2m`` files."""
    return data.startswith(A2M_MAGIC)


_ZERO_14 = bytes(14)
_ZERO_13 = bytes(13)
_ZERO_11 = bytes(11)
_ZERO_DIS_COLS = bytes(A2M_DIS_FMREG_COLS)


def _probe_a2m_songdata(ffver: int, unpacked: bytes) -> dict[str, object]:
    """Validate A2M songdata bounds and extract probe metadata without constructing dataclasses."""
    if ffver <= 8:
        min_old = 11_716 if ffver <= 4 else _OLD_SONGDATA_SIZE
        if len(unpacked) < min_old:
            raise TruncatedDataError(
                f"A2M v{ffver} songdata block is truncated: got {len(unpacked)} bytes, expected at least {min_old}."
            )
        title = _read_pascal_str(unpacked, 0, 42)
        author = _read_pascal_str(unpacked, 43, 42)

        n_instruments = 0
        for i in range(249, -1, -1):
            ioff = 8336 + i * 13
            has_body = (
                (unpacked[ioff : ioff + 11] != _ZERO_11 or unpacked[ioff + 12] != 0)
                if ffver <= 4
                else (unpacked[ioff : ioff + 13] != _ZERO_13)
            )
            if has_body or _read_pascal_str(unpacked, 86 + i * 33, 32) != "":
                n_instruments = i + 1
                break

        tempo = unpacked[11714] or 50
        speed = unpacked[11715] or 6
        n_channels = 9 if ffver <= 4 else 18
        return {
            "title": title,
            "author": author,
            "n_instruments": n_instruments,
            "tempo": tempo,
            "speed": speed,
            "patt_len": 64,
            "n_channels": n_channels,
            "flag_4op": 0,
        }

    min_sizes = {
        9: _NEW_SONGDATA_V9_SIZE,
        10: _NEW_SONGDATA_V10_SIZE,
        11: _NEW_SONGDATA_V11_SIZE,
        12: _NEW_SONGDATA_V12_SIZE,
        13: _NEW_SONGDATA_V12_SIZE,
        14: _NEW_SONGDATA_V14_SIZE,
    }
    min_expected = min_sizes[ffver]
    if len(unpacked) < min_expected:
        raise TruncatedDataError(
            f"Decompressed A2M v{ffver} songdata ({len(unpacked)} bytes) is shorter than minimum {min_expected} bytes."
        )

    title = _read_pascal_str(unpacked, 0, 42)
    author = _read_pascal_str(unpacked, 43, 42)
    tempo = unpacked[1124509] or 50
    speed = unpacked[1124510] or 6
    patt_len = struct.unpack_from("<H", unpacked, 1124512)[0]
    if not (1 <= patt_len <= A2M_MAX_ROWS):
        raise FormatError(f"Invalid A2M pattern length {patt_len} (expected 1..{A2M_MAX_ROWS}).")
    nm_tracks = unpacked[1124514]
    if not (1 <= nm_tracks <= A2M_MAX_CHANNELS):
        raise FormatError(f"Invalid A2M channel count {nm_tracks} (expected 1..{A2M_MAX_CHANNELS}).")
    flag_4op = unpacked[1124517] if ffver >= 10 else 0

    min_keep_insts = 0
    if ffver >= 12:
        n_4op = min(unpacked[1137182], _INS_4OP_FLAGS_SIZE - 1, 128)
        for k in range(n_4op):
            idx1 = unpacked[1137183 + k]
            if 1 <= idx1 <= A2M_MAX_INSTRUMENTS - 1:
                min_keep_insts = max(min_keep_insts, idx1 + 1)

    n_instruments = min_keep_insts
    for i in range(A2M_MAX_INSTRUMENTS - 1, min_keep_insts - 1, -1):
        ioff = 11051 + i * 14
        moff = 14621 + i * _FMREG_TABLE_SIZE
        nonempty = (
            unpacked[ioff : ioff + 14] != _ZERO_14
            or unpacked[moff : moff + _FMREG_TABLE_SIZE] != _ZERO_FMREG_TABLE
            or _read_pascal_str(unpacked, 86 + i * 43, 42) != ""
        )
        if not nonempty and ffver >= 11:
            doff = 1130042 + i * A2M_DIS_FMREG_COLS
            nonempty = unpacked[doff : doff + A2M_DIS_FMREG_COLS] != _ZERO_DIS_COLS
        if nonempty:
            n_instruments = i + 1
            break

    return {
        "title": title,
        "author": author,
        "n_instruments": n_instruments,
        "tempo": tempo,
        "speed": speed,
        "patt_len": patt_len,
        "n_channels": nm_tracks,
        "flag_4op": flag_4op,
    }


def _validate_block_header(ffver: int, block: bytes, max_output: int) -> None:
    """Fast O(1) structural header check for compressed A2M pattern blocks during probing."""
    if ffver in (12, 13, 14):
        if len(block) < 5:
            raise TruncatedDataError("Truncated LZH header in A2M module.")
        size_unpacked = struct.unpack_from("<I", block, 1)[0]
        if size_unpacked > max_output:
            raise FormatError(
                f"LZH declared unpacked size ({size_unpacked} bytes) exceeds limit ({max_output} bytes)."
            )
        if size_unpacked > 0 and len(block) <= 5:
            raise TruncatedDataError("Unexpected end of LZH compressed bitstream.")
    elif ffver in (1, 5):
        if len(block) < 2 or len(block) % 2 != 0:
            raise TruncatedDataError("Truncated Sixpack block in A2M module.")
    elif ffver in (2, 6):
        if len(block) < 2:
            raise TruncatedDataError("Truncated LZW block in A2M module.")
    elif ffver in (4, 8):
        if len(block) > max_output:
            raise FormatError(f"Unpacked A2M block ({len(block)} bytes) exceeds limit ({max_output} bytes).")
    elif ffver in (9, 10, 11):
        if len(block) < 2:
            raise TruncatedDataError("Truncated aPLib block in A2M module.")


def probe_a2m(
    path: str,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> ProbeResult:
    """Structural probe for AdLib Tracker II (``.a2m`` v1–v14) modules."""
    try:
        ffver, npatt, stored_crc, _, active_blocks, _ = _parse_a2m_header(data)
        max_sd = min(_OLD_SONGDATA_SIZE if ffver <= 8 else _NEW_SONGDATA_V14_SIZE, max_decompressed_bytes)
        sd_raw = _depack_block(ffver, active_blocks[0], max_sd)
        sd = _probe_a2m_songdata(ffver, sd_raw)
        rem_budget = max_decompressed_bytes - len(sd_raw)
        max_pat = (
            _V1_4_PAT_BLOCK_SIZE
            if ffver <= 4
            else (_V5_8_PAT_BLOCK_SIZE if ffver <= 8 else _V9_14_PAT_BLOCK_SIZE)
        )
        for pat_blk in active_blocks[1:]:
            blk_cap = min(max_pat, rem_budget)
            if blk_cap < 0:
                raise FormatError("A2M decompressed pattern data exceeds max_decompressed_bytes limit.")
            _validate_block_header(ffver, pat_blk, blk_cap)
            if ffver in (12, 13, 14) and len(pat_blk) >= 5:
                rem_budget -= struct.unpack_from("<I", pat_blk, 1)[0]
            elif ffver in (4, 8):
                rem_budget -= len(pat_blk)
    except UnsupportedFormatError as exc:
        meta: dict[str, object] = {}
        if len(data) >= 15:
            meta["version"] = data[14]
        return ProbeResult(
            path=path,
            detected_format="a2m",
            supported=False,
            loader=None,
            warnings=(),
            errors=(str(exc),),
            metadata=meta,
        )
    except FormatError as exc:
        return ProbeResult(
            path=path,
            detected_format="a2m",
            supported=False,
            loader=None,
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )

    tempo = int(sd["tempo"])  # type: ignore[call-overload]
    hz = 18.2 if tempo == 18 else float(tempo)
    return ProbeResult(
        path=path,
        detected_format="a2m",
        supported=True,
        loader="A2MSong",
        warnings=(),
        errors=(),
        metadata={
            "version": ffver,
            "title": sd["title"],
            "author": sd["author"],
            "n_channels": sd["n_channels"],
            "n_rows": sd["patt_len"],
            "n_patterns": npatt,
            "n_instruments": sd["n_instruments"],
            "tempo": tempo,
            "speed": sd["speed"],
            "tick_hz": hz,
            "flag_4op": sd["flag_4op"],
            "crc32": stored_crc,
        },
    )


class _A2MOrderMatrix(OrderMatrix):
    """OrderMatrix keeping A2M ``order_jumps`` synchronized on order insertions and removals."""

    __slots__ = ("_order_jumps",)

    def __init__(
        self,
        order_jumps: dict[int, int],
        n_channels: int,
        rows: Sequence[Sequence[int]],
        *,
        max_track_idx: int = A2M_MAX_PATTERNS - 1,
    ) -> None:
        self._order_jumps: dict[int, int] | None = None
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
                nt = min(A2M_MAX_ORDERS - 1, t + 1) if order_idx <= t < old_len else t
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
                    nt = t  # preserve out-of-range stop-jumps (e.g. jump past end / 127)
                elif t > order_idx:
                    nt = t - 1
                elif t == order_idx:
                    nt = min(t, new_len - 1)
                else:
                    nt = t
                if 0 <= nt < A2M_MAX_ORDERS:
                    updated[nk] = nt
            self._order_jumps.clear()
            self._order_jumps.update(updated)

    def duplicate_order(self, order_idx: int, *, insert_at: int | None = None) -> int:
        old_len = len(self._rows)
        src_jump = self._order_jumps.get(order_idx) if self._order_jumps is not None else None
        dst = super().duplicate_order(order_idx, insert_at=insert_at)
        if self._order_jumps is not None and src_jump is not None:
            nt = min(A2M_MAX_ORDERS - 1, src_jump + 1) if dst <= src_jump < old_len else src_jump
            self._order_jumps[dst] = nt
        return dst


def load_a2m_into(
    song: A2MSong,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> None:
    """Parse an AdLib Tracker II ``.a2m`` (v1–v14) binary buffer into ``song``."""
    ffver, npatt, _, _, active_blocks, _ = _parse_a2m_header(data)
    max_sd = min(_OLD_SONGDATA_SIZE if ffver <= 8 else _NEW_SONGDATA_V14_SIZE, max_decompressed_bytes)
    sd_raw = _depack_block(ffver, active_blocks[0], max_sd)
    sd = _parse_a2m_songdata(ffver, sd_raw)
    rem_budget = max_decompressed_bytes - len(sd_raw)

    n_channels = int(sd["n_channels"])  # type: ignore[call-overload]
    patt_len = int(sd["patt_len"])  # type: ignore[call-overload]
    tempo = int(sd["tempo"])  # type: ignore[call-overload]
    speed = int(sd["speed"])  # type: ignore[call-overload]
    common_flag = int(sd["common_flag"])  # type: ignore[call-overload]
    macro_speedup = int(sd["macro_speedup"])  # type: ignore[call-overload]
    flag_4op = int(sd["flag_4op"])  # type: ignore[call-overload]
    raw_orders = sd["raw_orders"]
    instruments = sd["instruments"]
    arpeggio_tables = sd["arpeggio_tables"]
    vibrato_tables = sd["vibrato_tables"]
    lock_flags = sd["lock_flags"]
    pattern_names = sd["pattern_names"]
    ins_4op_flags = sd["ins_4op_flags"]
    reserved_data = sd["reserved_data"]
    bpm_rpb = int(sd["bpm_rows_per_beat"])  # type: ignore[call-overload]
    bpm_ft = int(sd["bpm_tempo_finetune"])  # type: ignore[call-overload]
    assert isinstance(raw_orders, list)
    assert isinstance(instruments, list)
    assert isinstance(arpeggio_tables, dict)
    assert isinstance(vibrato_tables, dict)
    assert isinstance(lock_flags, list)
    assert isinstance(pattern_names, dict)
    assert isinstance(ins_4op_flags, bytes)
    assert isinstance(reserved_data, bytes)

    tracks, fixed_notes = _parse_a2m_patterns(
        ffver,
        npatt,
        n_channels,
        patt_len,
        active_blocks[1:],
        raw_orders=raw_orders,
        max_decompressed_bytes=rem_budget,
    )

    # Trim trailing 0x80 end-of-song padding while keeping at least 1 order
    n_orders = len(raw_orders)
    while n_orders > 1 and raw_orders[n_orders - 1] == 0x80:
        n_orders -= 1

    order_jumps: dict[int, int] = {}
    order_rows: list[list[int]] = []
    for o_idx in range(n_orders):
        entry = raw_orders[o_idx]
        if entry & 0x80:
            order_jumps[o_idx] = entry & 0x7F
            order_rows.append([0] * n_channels)
        else:
            order_rows.append([entry] * n_channels)

    orders = _A2MOrderMatrix(order_jumps, n_channels, order_rows, max_track_idx=A2M_MAX_PATTERNS - 1)
    perc_mode = bool(common_flag & 0x40)
    ch_names = list((A2M_PERCUSSION_CHANNEL_NAMES if perc_mode else A2M_CHANNEL_NAMES)[:n_channels])
    tick_hz = 18.2 if tempo == 18 else float(tempo)

    sub = Subsong(
        n_channels,
        n_rows=patt_len,
        name="",
        orders=orders,
        tracks=tracks,
        shared_track_pool=False,
        effect_columns=[2] * n_channels,
        tick_hz=tick_hz,
        speeds=[speed],
        highlight_a=4,
        highlight_b=16,
        channel_names=ch_names,
        supports_transposes=False,
        restart_order=0,
        max_track_idx=A2M_MAX_PATTERNS - 1,
    )

    song.title = str(sd["title"])
    song.author = str(sd["author"])
    song.system = "DOS OPL2/OPL3 (YM3812/YMF262)"
    song.tracker = "AdLib Tracker II"
    song._source_version = ffver
    song._tempo = tempo
    song._speed = speed
    song._common_flag = common_flag
    song._macro_speedup = macro_speedup
    song._flag_4op = flag_4op
    song.lock_flags = list(lock_flags)
    song.pattern_names = dict(pattern_names)
    song.ins_4op_flags = ins_4op_flags
    song.reserved_data = reserved_data
    song._bpm_rows_per_beat = bpm_rpb
    song._bpm_tempo_finetune = bpm_ft
    song.instruments = list(instruments)
    song.arpeggio_tables = dict(arpeggio_tables)
    song.vibrato_tables = dict(vibrato_tables)
    song.wavetables = []
    song.samples = []
    song.order_jumps = order_jumps
    song.fixed_note_cells = {k: set(v) for k, v in fixed_notes.items()}
    song.subsongs = [sub]
    song.current_subsong = 0
    song.load_warnings = []


def serialize_a2m(song: A2MSong) -> bytes:
    """Serialize ``song`` into canonical AdLib Tracker II v14 (LZH-compressed) bytes with valid CRC32."""
    if not isinstance(song.subsongs, list) or len(song.subsongs) != 1:
        raise FormatError("A2M requires exactly 1 subsong.")
    sub = song.subsongs[0]
    if not isinstance(sub, Subsong):
        raise FormatError(f"Expected Subsong at subsongs[0], got {type(sub).__name__}.")
    if not isinstance(sub.orders, OrderMatrix):
        raise FormatError(f"A2M requires an OrderMatrix, got {type(sub.orders).__name__}.")
    try:
        n_channels = validate_int(sub.n_channels, min_value=1, max_value=A2M_MAX_CHANNELS, name="n_channels")
        patt_len = validate_int(sub.n_rows, min_value=1, max_value=A2M_MAX_ROWS, name="n_rows")
        tempo = validate_int(song.tempo, min_value=1, max_value=255, name="tempo")
        speed = validate_int(song.speed, min_value=1, max_value=255, name="speed")
        common_flag = validate_int(song.common_flag, min_value=0, max_value=255, name="common_flag")
        macro_speedup = validate_int(song.macro_speedup, min_value=1, max_value=65535, name="macro_speedup")
        flag_4op = validate_int(song.flag_4op, min_value=0, max_value=255, name="flag_4op")
        bpm_rpb = validate_int(song.bpm_rows_per_beat, min_value=0, max_value=255, name="bpm_rows_per_beat")
        bpm_ft = validate_int(song.bpm_tempo_finetune, min_value=-32768, max_value=32767, name="bpm_tempo_finetune")
    except (TypeError, ValueError, AttributeError) as exc:
        raise FormatError(str(exc)) from exc

    if sub.orders.n_channels != n_channels:
        raise FormatError(f"A2M requires a {n_channels}-channel OrderMatrix.")
    if not isinstance(sub.tracks, list) or len(sub.tracks) != n_channels:
        raise FormatError(f"A2M requires {n_channels} channel track banks.")
    if not isinstance(song.instruments, list) or len(song.instruments) > A2M_MAX_INSTRUMENTS:
        raise FormatError(f"A2M supports 0..{A2M_MAX_INSTRUMENTS} instruments.")
    if not isinstance(song.lock_flags, list) or len(song.lock_flags) != A2M_MAX_CHANNELS:
        raise FormatError(f"A2M lock_flags must be a list of {A2M_MAX_CHANNELS} ints.")
    if not isinstance(song.arpeggio_tables, dict):
        raise FormatError("Expected dict for song.arpeggio_tables.")
    if not isinstance(song.vibrato_tables, dict):
        raise FormatError("Expected dict for song.vibrato_tables.")
    if not isinstance(song.pattern_names, dict):
        raise FormatError("Expected dict for song.pattern_names.")
    if not isinstance(song.order_jumps, dict):
        raise FormatError("Expected dict for song.order_jumps.")
    if not isinstance(song.fixed_note_cells, dict):
        raise FormatError("Expected dict for song.fixed_note_cells.")
    if not isinstance(song.ins_4op_flags, bytes) or len(song.ins_4op_flags) != _INS_4OP_FLAGS_SIZE:
        raise FormatError(f"A2M ins_4op_flags must be {_INS_4OP_FLAGS_SIZE} bytes.")
    if not isinstance(song.reserved_data, bytes) or len(song.reserved_data) != _RESERVED_DATA_SIZE:
        raise FormatError(f"A2M reserved_data must be {_RESERVED_DATA_SIZE} bytes.")

    # Build v14 uncompressed song-data block (1,138,338 bytes)
    sd = bytearray(_NEW_SONGDATA_V14_SIZE)
    _write_pascal_str(sd, 0, song.title, 42, label="song.title")
    _write_pascal_str(sd, 43, song.author, 42, label="song.author")

    for i, ins in enumerate(song.instruments):
        if not isinstance(ins, A2MInstrument):
            raise FormatError(f"Expected A2MInstrument at instruments[{i}], got {type(ins).__name__}.")
        _write_pascal_str(sd, 86 + i * 43, ins.name, 42, label=f"instruments[{i}].name")
        if not isinstance(ins.fm_data, A2MFMOPLData):
            raise FormatError(f"Expected A2MFMOPLData on instruments[{i}].fm_data.")
        try:
            fm_bytes = bytes(
                (
                    validate_int(ins.fm_data.am_vib_eg_mod, min_value=0, max_value=255, name="am_vib_eg_mod"),
                    validate_int(ins.fm_data.am_vib_eg_car, min_value=0, max_value=255, name="am_vib_eg_car"),
                    validate_int(ins.fm_data.ksl_vol_mod, min_value=0, max_value=255, name="ksl_vol_mod"),
                    validate_int(ins.fm_data.ksl_vol_car, min_value=0, max_value=255, name="ksl_vol_car"),
                    validate_int(ins.fm_data.attck_dec_mod, min_value=0, max_value=255, name="attck_dec_mod"),
                    validate_int(ins.fm_data.attck_dec_car, min_value=0, max_value=255, name="attck_dec_car"),
                    validate_int(ins.fm_data.sustn_rel_mod, min_value=0, max_value=255, name="sustn_rel_mod"),
                    validate_int(ins.fm_data.sustn_rel_car, min_value=0, max_value=255, name="sustn_rel_car"),
                    validate_int(ins.fm_data.waveform_mod, min_value=0, max_value=255, name="waveform_mod"),
                    validate_int(ins.fm_data.waveform_car, min_value=0, max_value=255, name="waveform_car"),
                    validate_int(ins.fm_data.feedback_fm, min_value=0, max_value=255, name="feedback_fm"),
                )
            )
            pan = validate_int(ins.panning, min_value=0, max_value=255, name="panning")
            ftune = validate_int(ins.fine_tune, min_value=-128, max_value=127, name="fine_tune")
            pvoice = validate_int(ins.perc_voice, min_value=0, max_value=255, name="perc_voice")
        except (TypeError, ValueError) as exc:
            raise FormatError(f"Invalid instruments[{i}] field: {exc}") from exc

        ioff = 11051 + i * 14
        sd[ioff : ioff + 11] = fm_bytes
        struct.pack_into("<BbB", sd, ioff + 11, pan, ftune, pvoice)

        if ins.fmreg_table is not None:
            if not isinstance(ins.fmreg_table, A2MFMRegTable):
                raise FormatError(f"Expected A2MFMRegTable on instruments[{i}].fmreg_table.")
            ft = ins.fmreg_table
            try:
                mlen = validate_int(ft.length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="fmreg.length")
                mlbeg = validate_int(ft.loop_begin, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="fmreg.loop_begin")
                mllen = validate_int(
                    ft.loop_length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="fmreg.loop_length"
                )
                mkoff = validate_int(ft.keyoff_pos, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="fmreg.keyoff_pos")
                marp = validate_int(
                    ft.arpeggio_table, min_value=0, max_value=A2M_MAX_MACRO_TABLES, name="fmreg.arpeggio_table"
                )
                mvib = validate_int(
                    ft.vibrato_table, min_value=0, max_value=A2M_MAX_MACRO_TABLES, name="fmreg.vibrato_table"
                )
            except (TypeError, ValueError) as exc:
                raise FormatError(f"Invalid instruments[{i}].fmreg_table header: {exc}") from exc
            if not isinstance(ft.entries, list) or len(ft.entries) > A2M_MAX_MACRO_STEPS:
                raise FormatError(f"instruments[{i}].fmreg_table.entries must be a list of <= 255 entries.")
            moff = 14621 + i * _FMREG_TABLE_SIZE
            sd[moff : moff + 6] = bytes((mlen, mlbeg, mllen, mkoff, marp, mvib))
            for s_i, entry in enumerate(ft.entries):
                if not isinstance(entry, A2MFMRegEntry) or not isinstance(entry.fm_data, A2MFMOPLData):
                    raise FormatError(f"Invalid A2MFMRegEntry at instruments[{i}].fmreg_table.entries[{s_i}].")
                try:
                    e_fm = bytes(
                        (
                            validate_int(entry.fm_data.am_vib_eg_mod, min_value=0, max_value=255, name="am_vib_eg_mod"),
                            validate_int(entry.fm_data.am_vib_eg_car, min_value=0, max_value=255, name="am_vib_eg_car"),
                            validate_int(entry.fm_data.ksl_vol_mod, min_value=0, max_value=255, name="ksl_vol_mod"),
                            validate_int(entry.fm_data.ksl_vol_car, min_value=0, max_value=255, name="ksl_vol_car"),
                            validate_int(entry.fm_data.attck_dec_mod, min_value=0, max_value=255, name="attck_dec_mod"),
                            validate_int(entry.fm_data.attck_dec_car, min_value=0, max_value=255, name="attck_dec_car"),
                            validate_int(entry.fm_data.sustn_rel_mod, min_value=0, max_value=255, name="sustn_rel_mod"),
                            validate_int(entry.fm_data.sustn_rel_car, min_value=0, max_value=255, name="sustn_rel_car"),
                            validate_int(entry.fm_data.waveform_mod, min_value=0, max_value=255, name="waveform_mod"),
                            validate_int(entry.fm_data.waveform_car, min_value=0, max_value=255, name="waveform_car"),
                            validate_int(entry.fm_data.feedback_fm, min_value=0, max_value=255, name="feedback_fm"),
                        )
                    )
                    efs = validate_int(entry.freq_slide, min_value=-32768, max_value=32767, name="freq_slide")
                    epan = validate_int(entry.panning, min_value=0, max_value=255, name="panning")
                    edur = validate_int(entry.duration, min_value=0, max_value=255, name="duration")
                except (TypeError, ValueError) as exc:
                    raise FormatError(f"Invalid instruments[{i}].fmreg_table.entries[{s_i}]: {exc}") from exc
                eoff = moff + 6 + s_i * 15
                sd[eoff : eoff + 11] = e_fm
                struct.pack_into("<hBB", sd, eoff + 11, efs, epan, edur)

        if not isinstance(ins.disabled_fmreg_cols, list) or len(ins.disabled_fmreg_cols) != A2M_DIS_FMREG_COLS:
            raise FormatError(f"instruments[{i}].disabled_fmreg_cols must have {A2M_DIS_FMREG_COLS} booleans.")
        doff = 1130042 + i * A2M_DIS_FMREG_COLS
        for c_i, flag_b in enumerate(ins.disabled_fmreg_cols):
            try:
                sd[doff + c_i] = 1 if validate_bool(flag_b, name="disabled_fmreg_cols") else 0
            except TypeError as exc:
                raise FormatError(str(exc)) from exc

    # Shared arpeggio tables (1..255)
    for k, atab in song.arpeggio_tables.items():
        try:
            idx = validate_int(k, min_value=1, max_value=A2M_MAX_MACRO_TABLES, name="arpeggio_table index")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if not isinstance(atab, A2MArpeggioTable):
            raise FormatError(f"Expected A2MArpeggioTable at arpeggio_tables[{idx}].")
        try:
            al = validate_int(atab.length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="arpeggio.length")
            aspd = validate_int(atab.speed, min_value=0, max_value=255, name="arpeggio.speed")
            albeg = validate_int(atab.loop_begin, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="arpeggio.loop_begin")
            allen = validate_int(
                atab.loop_length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="arpeggio.loop_length"
            )
            akoff = validate_int(atab.keyoff_pos, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="arpeggio.keyoff_pos")
            if not isinstance(atab.data, list) or len(atab.data) > A2M_MAX_MACRO_STEPS:
                raise ValueError("arpeggio.data must be a list of <= 255 ints.")
            adata = bytes(validate_int(v, min_value=0, max_value=255, name="arpeggio.data") for v in atab.data)
        except (TypeError, ValueError) as exc:
            raise FormatError(f"Invalid arpeggio_tables[{idx}]: {exc}") from exc
        aoff = 991526 + (idx - 1) * _ARPVIB_TABLE_SIZE
        sd[aoff : aoff + 5] = bytes((al, aspd, albeg, allen, akoff))
        if adata:
            sd[aoff + 5 : aoff + 5 + len(adata)] = adata

    # Shared vibrato tables (1..255)
    for k, vtab in song.vibrato_tables.items():
        try:
            idx = validate_int(k, min_value=1, max_value=A2M_MAX_MACRO_TABLES, name="vibrato_table index")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if not isinstance(vtab, A2MVibratoTable):
            raise FormatError(f"Expected A2MVibratoTable at vibrato_tables[{idx}].")
        try:
            vl = validate_int(vtab.length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="vibrato.length")
            vspd = validate_int(vtab.speed, min_value=0, max_value=255, name="vibrato.speed")
            vdel = validate_int(vtab.delay, min_value=0, max_value=255, name="vibrato.delay")
            vlbeg = validate_int(vtab.loop_begin, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="vibrato.loop_begin")
            vllen = validate_int(
                vtab.loop_length, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="vibrato.loop_length"
            )
            vkoff = validate_int(vtab.keyoff_pos, min_value=0, max_value=A2M_MAX_MACRO_STEPS, name="vibrato.keyoff_pos")
            if not isinstance(vtab.data, list) or len(vtab.data) > A2M_MAX_MACRO_STEPS:
                raise ValueError("vibrato.data must be a list of <= 255 ints.")
            vdata = [validate_int(v, min_value=-128, max_value=127, name="vibrato.data") for v in vtab.data]
        except (TypeError, ValueError) as exc:
            raise FormatError(f"Invalid vibrato_tables[{idx}]: {exc}") from exc
        voff = 991526 + (idx - 1) * _ARPVIB_TABLE_SIZE + 260
        sd[voff : voff + 6] = bytes((vl, vspd, vdel, vlbeg, vllen, vkoff))
        if vdata:
            struct.pack_into(f"<{len(vdata)}b", sd, voff + 6, *vdata)

    # Order list (1..128 entries, padded with 0x80)
    try:
        n_orders = validate_int(sub.n_orders, min_value=1, max_value=A2M_MAX_ORDERS, name="n_orders")
    except (TypeError, ValueError, AttributeError) as exc:
        raise FormatError(f"Invalid A2M order matrix: {exc}") from exc
    validated_jumps: dict[int, int] = {}
    for k, target in song.order_jumps.items():
        try:
            o_idx = validate_int(k, min_value=0, max_value=n_orders - 1, name="order_jump_pos")
            t_idx = validate_int(target, min_value=0, max_value=A2M_MAX_ORDERS - 1, name="order_jump_target")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        validated_jumps[o_idx] = t_idx

    sd[1124381 : 1124381 + A2M_MAX_ORDERS] = bytes([0x80] * A2M_MAX_ORDERS)
    max_used_pat = 0
    for o in range(n_orders):
        if o in validated_jumps:
            sd[1124381 + o] = 0x80 | validated_jumps[o]
        else:
            try:
                p0 = validate_int(
                    sub.orders.get(o, 0), min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="order pattern"
                )
            except (TypeError, ValueError, IndexError) as exc:
                raise FormatError(f"Invalid A2M order {o} entry: {exc}") from exc
            for ch in range(1, n_channels):
                try:
                    pc = validate_int(
                        sub.orders.get(o, ch), min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="order pattern"
                    )
                except (TypeError, ValueError, IndexError) as exc:
                    raise FormatError(f"Invalid A2M order {o} ch {ch} entry: {exc}") from exc
                if pc != p0:
                    raise FormatError(
                        f"A2M uses whole-pattern orders, but order {o} has ch 0 -> pattern {p0} and ch {ch} -> pattern {pc}."
                    )
            sd[1124381 + o] = p0
            if p0 > max_used_pat:
                max_used_pat = p0

    sd[1124509] = tempo
    sd[1124510] = speed
    sd[1124511] = common_flag
    struct.pack_into("<H", sd, 1124512, patt_len)
    sd[1124514] = n_channels
    struct.pack_into("<H", sd, 1124515, macro_speedup)
    sd[1124517] = flag_4op
    for ch_i, lf in enumerate(song.lock_flags):
        try:
            sd[1124518 + ch_i] = validate_int(lf, min_value=0, max_value=255, name=f"lock_flags[{ch_i}]")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc

    for p_k, pname in song.pattern_names.items():
        try:
            p_i = validate_int(p_k, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="pattern_name index")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        _write_pascal_str(sd, 1124538 + p_i * 43, pname, 42, label=f"pattern_names[{p_i}]")

    sd[1137182 : 1137182 + _INS_4OP_FLAGS_SIZE] = song.ins_4op_flags
    sd[1137311 : 1137311 + _RESERVED_DATA_SIZE] = song.reserved_data
    sd[1138335] = bpm_rpb
    struct.pack_into("<h", sd, 1138336, bpm_ft)

    # Validate fixed_note_cells upfront
    validated_fixed: dict[int, set[tuple[int, int]]] = {}
    for fk, fset in song.fixed_note_cells.items():
        try:
            fp = validate_int(fk, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="fixed_note pattern_idx")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if not isinstance(fset, set):
            raise FormatError(f"Expected set for fixed_note_cells[{fp}].")
        vcoords: set[tuple[int, int]] = set()
        for coord in fset:
            if not isinstance(coord, tuple) or len(coord) != 2:
                raise FormatError(f"Invalid fixed_note coordinate {coord!r} in pattern {fp}.")
            try:
                r_i = validate_int(coord[0], min_value=0, max_value=patt_len - 1, name="fixed_note row")
                c_i = validate_int(coord[1], min_value=0, max_value=n_channels - 1, name="fixed_note channel")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            vcoords.add((r_i, c_i))
        if vcoords:
            validated_fixed[fp] = vcoords

    # Collect pattern cells across all channels
    pat_cells: dict[int, dict[tuple[int, int], Cell]] = {}
    for ch in range(n_channels):
        bank = sub.tracks[ch]
        if not isinstance(bank, dict):
            raise FormatError(f"Expected dict for subsong.tracks[{ch}].")
        for pat_k, tr in bank.items():
            try:
                p_idx = validate_int(pat_k, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="pattern_idx")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            if not isinstance(tr, Track):
                raise FormatError(f"Expected Track at ch {ch} pattern {p_idx}, got {type(tr).__name__}.")
            try:
                tr_rows = validate_int(tr.n_rows, min_value=0, max_value=patt_len, name="track.n_rows")
                nonempty = list(tr.iter_nonempty())
            except (TypeError, ValueError, AttributeError, AssertionError) as exc:
                raise FormatError(f"Corrupted Track at ch {ch} pattern {p_idx}: {exc}") from exc
            for raw_r_idx, cell in nonempty:
                if tr_rows == 0:
                    raise FormatError(f"Track at ch {ch} pattern {p_idx} has 0 rows but contains cells.")
                try:
                    r_idx = validate_int(raw_r_idx, min_value=0, max_value=tr_rows - 1, name="row")
                except (TypeError, ValueError) as exc:
                    raise FormatError(f"Invalid row index {raw_r_idx!r} at pat {p_idx} ch {ch}: {exc}") from exc
                if not isinstance(cell, Cell):
                    raise FormatError(f"Expected Cell at pat {p_idx} ch {ch} row {r_idx}.")
                if cell.volume is not None:
                    raise FormatError(
                        f"A2M does not have a cell volume column (use Cxx/9xx/Ixx effects) at pat {p_idx} ch {ch} row {r_idx}."
                    )
                pat_cells.setdefault(p_idx, {})[(r_idx, ch)] = cell
                if p_idx > max_used_pat:
                    max_used_pat = p_idx

    # Validate that every fixed_note_cells coordinate points to a real pitch note
    for fp, fcoords in validated_fixed.items():
        cells_in_pat = pat_cells.get(fp)
        for r_i, c_i in fcoords:
            target_cell = None if cells_in_pat is None else cells_in_pat.get((r_i, c_i))
            if target_cell is None or not isinstance(target_cell.note, str) or not target_cell.note or target_cell.note == "off":
                raise FormatError(
                    f"A2M fixed_note_cells entry (pat={fp}, row={r_i}, ch={c_i}) does not reference a pitch note."
                )

    npatt = max_used_pat + 1
    n_pat_blocks = (npatt - 1) // 8 + 1

    compressed_blocks: list[bytes] = [compress_lzh(bytes(sd))]
    for blk_i in range(n_pat_blocks):
        pbuf = bytearray(_V9_14_PAT_BLOCK_SIZE)
        for p_off in range(8):
            pat_idx = blk_i * 8 + p_off
            if pat_idx >= npatt:
                break
            cells_map = pat_cells.get(pat_idx)
            if not cells_map:
                continue
            fixed_set = validated_fixed.get(pat_idx, set())
            pat_base = p_off * 20 * 256 * 6
            for (r_idx, ch), cell in cells_map.items():
                if not isinstance(cell.effects, (tuple, list)):
                    raise FormatError(f"Expected tuple/list for cell.effects at pat {pat_idx} row {r_idx} ch {ch}.")
                if len(cell.effects) > 2:
                    raise FormatError(f"A2M supports at most 2 effect columns per cell at pat {pat_idx} row {r_idx} ch {ch}.")
                note_b = _encode_a2m_note(cell.note, fixed=(r_idx, ch) in fixed_set)
                if cell.instrument is None:
                    ins_b = 0
                else:
                    try:
                        ins_b = (
                            validate_int(
                                cell.instrument,
                                min_value=0,
                                max_value=A2M_MAX_INSTRUMENTS - 1,
                                name="cell.instrument",
                            )
                            + 1
                        )
                    except (TypeError, ValueError) as exc:
                        raise FormatError(str(exc)) from exc
                d0 = v0 = d1 = v1 = 0
                for col_i, fx in enumerate(cell.effects):
                    if fx is None:
                        continue
                    try:
                        di, vi = validate_a2m_effect(fx)
                    except (TypeError, ValueError) as exc:
                        raise FormatError(str(exc)) from exc
                    if col_i == 0:
                        d0, v0 = di, vi
                    else:
                        d1, v1 = di, vi
                off = pat_base + ch * 256 * 6 + r_idx * 6
                pbuf[off] = note_b
                pbuf[off + 1] = ins_b
                pbuf[off + 2] = d0
                pbuf[off + 3] = v0
                pbuf[off + 4] = d1
                pbuf[off + 5] = v1
        compressed_blocks.append(compress_lzh(bytes(pbuf)))

    header_lens = [0] * 17
    for idx, blk in enumerate(compressed_blocks):
        header_lens[idx] = len(blk)
    crc = compute_a2m_crc32(compressed_blocks, header_lens)

    w = BinaryWriter()
    w.write_bytes(A2M_MAGIC)
    w.write_u32le(crc)
    w.write_u8(A2M_CANONICAL_VERSION)
    w.write_u8(npatt)
    for blen in header_lens:
        w.write_u32le(blen)
    for blk in compressed_blocks:
        w.write_bytes(blk)
    return w.to_bytes()
