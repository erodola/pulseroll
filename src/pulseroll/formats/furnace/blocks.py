"""Furnace (.fur) container, INFO/INF2, SONG/SNG2, PATN/PATR, WAVE, SMP2/SMPL codecs & probing."""

from __future__ import annotations

import bisect
import math
import struct
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..._binary import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    BinaryReader,
    BinaryWriter,
    check_alloc_bound,
    decompress_if_zlib,
    peek_magic_prefix,
)
from ..._validation import (
    HEX_DIGITS_UPPER,
    I32_MAX,
    I32_MIN,
    note_to_semitone,
    parse_note,
    semitone_to_note,
    validate_format_float,
    validate_format_int,
)
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError
from ...pcm import encode_dpcm_1bit
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, RawBlock, Subsong, Track
from .chips import FurnaceChip, chip_channel_count, expand_legacy_chip
from .instruments import (
    FurnaceInstrument,
    FurnaceSample,
    FurnaceWavetable,
    NESFeature,
    SampleMapFeature,
    parse_ins2_block,
    parse_legacy_inst_block,
    serialize_instrument_block,
)

if TYPE_CHECKING:
    from .song import FurnaceSong

__all__ = [
    "FURNACE_MAGIC",
    "FurnaceSubsong",
    "is_damaged_fur",
    "is_valid_fur",
    "probe_fur",
]

FURNACE_MAGIC = b"-Furnace module-"
STABLE_FUR_VERSION = 232  # Official Furnace 0.6.8.3 DIV_ENGINE_VERSION (INFO + SONG + PATN + INS2 + SMP2 + WAVE)
CANONICAL_FUR_VERSION = STABLE_FUR_VERSION
INF2_FUR_VERSION = 245  # Furnace 0.6.9-dev INF2 + SNG2 + GROV + CFLG + CMNT


class FurnaceSubsong(Subsong):
    """Furnace subsong extending :class:`Subsong` with Furnace-native timing and UI metadata."""

    def __init__(
        self,
        n_channels: int,
        *,
        n_rows: int = 64,
        name: str = "",
        comment: str = "",
        orders: OrderMatrix | None = None,
        tracks: list[dict[int, Track]] | None = None,
        effect_columns: list[int] | None = None,
        tick_hz: float = 60.0,
        time_base: int = 0,
        speeds: list[int] | None = None,
        highlight_a: int = 4,
        highlight_b: int = 16,
        channel_names: list[str] | None = None,
        channel_enabled: list[bool] | None = None,
        arp_len: int = 1,
        effect_divider: int = 1,
        virtual_tempo_num: int = 150,
        virtual_tempo_den: int = 150,
        channel_collapsed: list[int] | None = None,
        channel_short_names: list[str] | None = None,
        channel_colors: list[int] | None = None,
    ) -> None:
        super().__init__(
            n_channels,
            n_rows=n_rows,
            name=name,
            comment=comment,
            orders=orders,
            tracks=tracks,
            shared_track_pool=False,
            effect_columns=effect_columns,
            tick_hz=tick_hz,
            speeds=speeds if speeds else [6],
            highlight_a=highlight_a,
            highlight_b=highlight_b,
            channel_names=channel_names,
            channel_enabled=channel_enabled,
            supports_transposes=False,
            max_track_idx=255,
        )
        self.time_base: int = time_base
        self._raw_tick_hz: float | None = None
        self._folded_tick_hz: float | None = None
        self.arp_len: int = arp_len
        self.effect_divider: int = effect_divider
        self.virtual_tempo_num: int = virtual_tempo_num
        self.virtual_tempo_den: int = virtual_tempo_den
        self.channel_collapsed: list[int] = (
            list(channel_collapsed) if channel_collapsed is not None else [0] * n_channels
        )
        self.channel_short_names: list[str] = (
            list(channel_short_names) if channel_short_names is not None else [""] * n_channels
        )
        self.channel_colors: list[int] = (
            list(channel_colors) if channel_colors is not None else [0] * n_channels
        )

    @property
    def raw_tick_hz(self) -> float:
        """Unfolded Furnace header tick rate (before dividing by ``time_base + 1``)."""
        if (
            self._raw_tick_hz is not None
            and self._folded_tick_hz is not None
            and self.tick_hz == self._folded_tick_hz
        ):
            return self._raw_tick_hz
        return self.tick_hz * (self.time_base + 1)


@dataclass(slots=True)
class _ParsedContainer:
    version: int
    compressed: bool
    info_ptr: int
    raw: bytes


_MAX_PROBE_INFO_PTR = 65536
_MAX_FUR_INSTRUMENTS = 4096
_MAX_FUR_WAVETABLES = 4096
_MAX_FUR_SAMPLES = 4096
_MAX_FUR_PATTERNS = 65536
_MAX_FUR_ASSET_DIRS = 64
_MAX_FUR_UNKNOWN_TOTAL = 4096
_BLOCK_BUDGET_OVERHEAD = 64


_ZLIB_STREAM_CHUNK = 65536


def _peek_fur_header(data: bytes) -> tuple[bytes, bool] | None:
    """Return ``(header_prefix_at_least_32_bytes, is_compressed)`` or ``None``."""
    return peek_magic_prefix(data, FURNACE_MAGIC, max_bytes=64)


def _stream_zlib_fur_info_tag(
    data: bytes,
    info_ptr: int,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[bytes | None, str | None]:
    """Stream-inflate compressed Furnace payload in 64 KiB chunks to validate total size and read ``info_ptr``."""
    if info_ptr < 32:
        return None, f"Invalid Furnace info pointer {info_ptr} (< 32)."
    if info_ptr + 8 > max_decompressed_bytes:
        return None, (
            f"Furnace info pointer {info_ptr} exceeds maximum allowed size ({max_decompressed_bytes})."
        )
    decompressor = zlib.decompressobj()
    total = 0
    tag_buf = bytearray()
    tag_start = info_ptr
    tag_end = info_ptr + 4
    try:
        chunk = decompressor.decompress(data, _ZLIB_STREAM_CHUNK)
        while True:
            if chunk:
                c_end = total + len(chunk)
                if c_end > max_decompressed_bytes:
                    return None, (
                        f"Decompressed zlib payload exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
                    )
                if len(tag_buf) < 4 and c_end > tag_start and total < tag_end:
                    lo = max(0, tag_start - total)
                    hi = min(len(chunk), tag_end - total)
                    tag_buf.extend(chunk[lo:hi])
                total = c_end
            if not decompressor.unconsumed_tail:
                break
            chunk = decompressor.decompress(decompressor.unconsumed_tail, _ZLIB_STREAM_CHUNK)
        tail = decompressor.flush()
    except zlib.error as exc:
        return None, f"Invalid zlib stream: {exc}"
    if tail:
        c_end = total + len(tail)
        if c_end > max_decompressed_bytes:
            return None, (
                f"Decompressed zlib payload exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
            )
        if len(tag_buf) < 4 and c_end > tag_start and total < tag_end:
            lo = max(0, tag_start - total)
            hi = min(len(tail), tag_end - total)
            tag_buf.extend(tail[lo:hi])
        total = c_end
    if not decompressor.eof:
        return None, "Truncated zlib stream: unexpected end of compressed data."
    if total < info_ptr + 8 or len(tag_buf) < 4:
        return None, "Truncated Furnace file before INFO/INF2 block."
    return bytes(tag_buf), None


def _peek_fur_info_tag(
    data: bytes,
    hdr: bytes,
    compressed: bool,
    info_ptr: int,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[bytes | None, str | None]:
    """Return ``(block_tag, error_or_None)`` at ``info_ptr``."""
    del hdr
    if info_ptr < 32:
        return None, f"Invalid Furnace info pointer {info_ptr} (< 32)."
    if not compressed:
        if len(data) > max_decompressed_bytes:
            return (
                None,
                f"Furnace module size ({len(data)} bytes) exceeds safety limit ({max_decompressed_bytes} bytes).",
            )
        if info_ptr + 8 > len(data):
            return None, "Truncated Furnace file before INFO/INF2 block."
        return data[info_ptr : info_ptr + 4], None
    return _stream_zlib_fur_info_tag(data, info_ptr, max_decompressed_bytes=max_decompressed_bytes)


def is_valid_fur(data: bytes) -> bool:
    """Stage-1 header validation for compressed or uncompressed Furnace ``.fur`` files."""
    info = _peek_fur_header(data)
    if info is None:
        return False
    hdr, compressed = info
    if len(hdr) < 32:
        return False
    _version, info_ptr = struct.unpack_from("<H2xI", hdr, 16)
    block_tag, err = _peek_fur_info_tag(data, hdr, compressed, info_ptr)
    return err is None and block_tag in (b"INFO", b"INF2")


def is_damaged_fur(data: bytes) -> bool:
    """Stage-2 damaged signature check for truncated/corrupt ``.fur`` files."""
    return peek_magic_prefix(data, FURNACE_MAGIC, max_bytes=32) is not None


def probe_fur(
    path: str,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> ProbeResult:
    """Lightweight probe for a Furnace ``.fur`` module using bounded streaming verification."""
    warnings: list[str] = []
    errors: list[str] = []
    metadata: dict[str, object] = {}

    info = _peek_fur_header(data)
    if info is None:
        errors.append("Missing '-Furnace module-' header signature.")
        return ProbeResult(path, "fur", False, "FurnaceSong", tuple(warnings), tuple(errors), metadata)

    hdr, compressed = info
    metadata["compressed"] = compressed
    if len(hdr) < 32:
        errors.append("Truncated Furnace 32-byte header.")
        return ProbeResult(path, "fur", False, "FurnaceSong", tuple(warnings), tuple(errors), metadata)

    version, info_ptr = struct.unpack_from("<H2xI", hdr, 16)
    metadata["format_version"] = version
    metadata["info_ptr"] = info_ptr

    if info_ptr < 32:
        errors.append(f"Invalid Furnace info pointer {info_ptr} (< 32).")
        return ProbeResult(path, "fur", False, "FurnaceSong", tuple(warnings), tuple(errors), metadata)

    block_tag, err = _peek_fur_info_tag(
        data, hdr, compressed, info_ptr, max_decompressed_bytes=max_decompressed_bytes
    )
    if err is not None or block_tag is None:
        errors.append(err or "Truncated Furnace file before INFO/INF2 block.")
        return ProbeResult(path, "fur", False, "FurnaceSong", tuple(warnings), tuple(errors), metadata)
    if block_tag not in (b"INFO", b"INF2"):
        errors.append(f"Expected INFO or INF2 block at {info_ptr}, found {block_tag!r}.")
        return ProbeResult(path, "fur", False, "FurnaceSong", tuple(warnings), tuple(errors), metadata)
    metadata["info_block"] = block_tag.decode("ascii")

    return ProbeResult(path, "fur", True, "FurnaceSong", tuple(warnings), tuple(errors), metadata)


def _decompress_container(
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> _ParsedContainer:
    raw, compressed = decompress_if_zlib(data, magic=FURNACE_MAGIC, max_output_bytes=max_decompressed_bytes)
    if len(raw) > max_decompressed_bytes:
        raise FormatError(
            f"Furnace module size ({len(raw)} bytes) exceeds safety limit ({max_decompressed_bytes} bytes)."
        )
    r = BinaryReader(raw)
    magic = r.read_bytes(16)
    if magic != FURNACE_MAGIC:
        raise FormatError(f"Invalid Furnace magic: {magic!r}.")
    version = r.read_u16le()
    _reserved1 = r.read_u16le()
    info_ptr = r.read_u32le()
    _reserved2 = r.read_bytes(8)
    if info_ptr < 32 or info_ptr >= len(raw):
        raise FormatError(f"Furnace info pointer {info_ptr} is out of bounds (size={len(raw)}).")
    return _ParsedContainer(version=version, compressed=compressed, info_ptr=info_ptr, raw=raw)


def _sanitize_tick_hz(hz: float) -> float:
    if hz == 0.0:
        return 60.0
    if not math.isfinite(hz) or hz < 0.001:
        raise FormatError(f"Invalid Furnace tick rate {hz!r} (must be finite and >= 0.001 Hz).")
    return hz


def _consume_budget(budget: list[int], n_bytes: int, what: str) -> None:
    cost = n_bytes + _BLOCK_BUDGET_OVERHEAD
    if n_bytes < 0 or cost > budget[0]:
        raise FormatError(f"Cumulative Furnace decoded payload for {what} exceeds memory budget.")
    budget[0] -= cost


def _check_unique_ptrs(ptrs: list[int], what: str) -> None:
    seen: set[int] = set()
    for ptr in ptrs:
        if ptr == 0:
            continue
        if ptr in seen:
            raise FormatError(f"Duplicate Furnace {what} block pointer 0x{ptr:X}.")
        seen.add(ptr)


class _BlockRangeTracker:
    """Reject duplicate or byte-range-overlapping Furnace blocks in O(log N) per block."""

    __slots__ = ("_starts", "_ends")

    def __init__(self) -> None:
        self._starts: list[int] = []
        self._ends: list[int] = []

    def add(self, start: int, end: int, what: str) -> None:
        if end <= start:
            end = start + 1
        idx = bisect.bisect_left(self._starts, start)
        if idx > 0 and self._ends[idx - 1] > start:
            raise FormatError(f"Overlapping Furnace {what} block at offset 0x{start:X}.")
        if idx < len(self._starts) and self._starts[idx] < end:
            raise FormatError(f"Overlapping Furnace {what} block at offset 0x{start:X}.")
        self._starts.insert(idx, start)
        self._ends.insert(idx, end)


def _block_at(
    raw: bytes,
    ptr: int,
    expected_tags: tuple[bytes, ...],
    *,
    version: int,
    block_bounds: list[int] | None = None,
    tracker: _BlockRangeTracker | None = None,
) -> tuple[bytes, BinaryReader]:
    if ptr < 32 or ptr + 8 > len(raw):
        raise TruncatedDataError(f"Block pointer {ptr} out of bounds (size={len(raw)}).")
    tag = raw[ptr : ptr + 4]
    if tag not in expected_tags:
        raise FormatError(f"Expected block {expected_tags!r} at offset {ptr}, got {tag!r}.")
    size = struct.unpack_from("<I", raw, ptr + 4)[0]
    if size == 0 and version < 100:
        end = len(raw)
        if block_bounds:
            pos = bisect.bisect_right(block_bounds, ptr)
            if pos < len(block_bounds):
                end = min(end, block_bounds[pos])
        if end < ptr + 8:
            end = ptr + 8
        if tracker is not None:
            tracker.add(ptr, end, tag.decode("ascii", "replace"))
        return tag, BinaryReader(raw, offset=ptr + 8, end=end)
    if ptr + 8 + size > len(raw):
        raise TruncatedDataError(
            f"Block {tag!r} at offset {ptr} claims {size} bytes, exceeding buffer size {len(raw)}."
        )
    end = ptr + 8 + size
    if tracker is not None:
        tracker.add(ptr, end, tag.decode("ascii", "replace"))
    return tag, BinaryReader(raw, offset=ptr + 8, end=end)


def _read_orders_table(r: BinaryReader, n_channels: int, n_orders: int) -> OrderMatrix:
    """Read Furnace's column-major order table (all orders for ch 0, then ch 1, ...)."""
    check_alloc_bound(n_channels * n_orders, 1, max_bytes=1024 * 1024, what="order matrix")
    rows = [[0] * n_channels for _ in range(n_orders)]
    for ch in range(n_channels):
        for o in range(n_orders):
            rows[o][ch] = r.read_u8()
    return OrderMatrix(n_channels, rows, supports_transposes=False, max_track_idx=255)


def _write_orders_table(w: BinaryWriter, orders: OrderMatrix) -> None:
    for ch in range(orders.n_channels):
        for o in range(orders.n_orders):
            w.write_u8(orders.get(o, ch))


def _check_finite_float(val: float, name: str) -> float:
    res = validate_format_float(val, name=f"Furnace {name}")
    try:
        struct.pack("<f", res)
    except OverflowError as exc:
        raise FormatError(f"Furnace {name} ({res!r}) is out of 32-bit IEEE-754 float range.") from exc
    return res


def _write_fur_cstr(w: BinaryWriter, text: object, what: str = "Text") -> None:
    try:
        w.write_cstr(text, what=what)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc


def _f32(val: float) -> float:
    """Quantize a Python float to IEEE-754 single precision matching Furnace f32 fields."""
    return float(struct.unpack("<f", struct.pack("<f", val))[0])


def _decode_patn(
    r: BinaryReader,
    *,
    version: int,
    n_rows: int,
    budget: list[int] | None = None,
) -> tuple[int, int, int, Track]:
    # Wire format: PATN encodes subsong and channel as 1-byte u8 values across all
    # Furnace versions (including INF2 v240+).
    subsong_idx = r.read_u8()
    channel = r.read_u8()
    pat_idx = r.read_u16le()
    pat_name = r.read_cstr() if version >= 51 else ""

    cells: dict[int, Cell] = {}
    row = 0
    while not r.eof and row < n_rows:
        b = r.read_u8()
        if b == 0xFF:
            break
        if b & 0x80:
            row += (b & 0x7F) + 2
            continue
        if b == 0:
            row += 1
            continue

        fx_mask = (b >> 3) & 0x03
        if b & 0x20:
            fx_mask |= r.read_u8()
        if b & 0x40:
            fx_mask |= r.read_u8() << 8

        note = ""
        if b & 0x01:
            nv = r.read_u8()
            if nv <= 179:
                note = semitone_to_note(nv - 60)
            elif nv == 180:
                note = "off"
            elif nv == 181:
                note = "release"
            elif nv == 182:
                note = "macro_release"
            elif nv == 183 and version >= 248:
                raw_freq = r.read_u32le()
                note = f"FREQ:{raw_freq}"
            else:
                note = ""

        inst: int | None = r.read_u8() if (b & 0x02) else None
        vol: int | None = r.read_u8() if (b & 0x04) else None

        fx_list: list[Effect | None] = []
        if fx_mask:
            for col in range(8):
                has_cmd = bool(fx_mask & (1 << (col * 2)))
                has_val = bool(fx_mask & (1 << (col * 2 + 1)))
                if not has_cmd and not has_val:
                    fx_list.append(None)
                    continue
                cmd_val = r.read_u8() if has_cmd else None
                val_val = r.read_u8() if has_val else None
                code = f"{cmd_val:02X}" if cmd_val is not None else ".."
                fx_list.append(Effect(code, val_val))

        cell = Cell(note, inst, vol, fx_list)
        if not cell.is_empty():
            if budget is not None:
                n_fx = sum(1 for fx in fx_list if fx is not None)
                cost = 256 + 128 * n_fx
                if cost > budget[0]:
                    raise FormatError("Cumulative Furnace decoded payload for PATN cells exceeds memory budget.")
                budget[0] -= cost
            cells[row] = cell
        row += 1

    return subsong_idx, channel, pat_idx, Track._from_cells(n_rows, cells, name=pat_name)


def _decode_patr(
    r: BinaryReader,
    *,
    version: int,
    n_rows: int,
    effect_cols_lookup: list[list[int]],
    budget: list[int] | None = None,
) -> tuple[int, int, int, Track]:
    channel = r.read_u16le()
    pat_idx = r.read_u16le()
    raw_subsong = r.read_u16le()
    subsong_idx = raw_subsong if version >= 95 else 0
    _reserved = r.read_u16le()

    fx_cols = 1
    if 0 <= subsong_idx < len(effect_cols_lookup) and 0 <= channel < len(effect_cols_lookup[subsong_idx]):
        fx_cols = effect_cols_lookup[subsong_idx][channel]

    cells: dict[int, Cell] = {}
    for row in range(n_rows):
        nv = r.read_i16le()
        ov = r.read_i16le()
        iv = r.read_i16le()
        vv = r.read_i16le()

        note = ""
        if nv == 0 and ov == 0:
            note = ""
        elif nv == 100:
            note = "off"
        elif nv == 101:
            note = "release"
        elif nv == 102:
            note = "macro_release"
        elif 1 <= nv <= 12:
            oct_signed = ov - 256 if ov >= 128 else ov
            semitone = (oct_signed * 12) + nv
            if -60 <= semitone <= 119:
                note = semitone_to_note(semitone)

        inst = None if iv < 0 else iv
        vol = None if vv < 0 else vv

        fx_list: list[Effect | None] = []
        for _ in range(fx_cols):
            cmd = r.read_i16le()
            val = r.read_i16le()
            if cmd < 0 and val < 0:
                fx_list.append(None)
            else:
                code = f"{cmd & 0xFF:02X}" if cmd >= 0 else ".."
                param = None if val < 0 else (val & 0xFF)
                fx_list.append(Effect(code, param))

        cell = Cell(note, inst, vol, fx_list)
        if not cell.is_empty():
            if budget is not None:
                n_fx = sum(1 for fx in fx_list if fx is not None)
                cost = 256 + 128 * n_fx
                if cost > budget[0]:
                    raise FormatError("Cumulative Furnace decoded payload for PATR cells exceeds memory budget.")
                budget[0] -= cost
            cells[row] = cell

    pat_name = r.read_cstr() if (version >= 51 and not r.eof) else ""
    return subsong_idx, channel, pat_idx, Track._from_cells(n_rows, cells, name=pat_name)


def _encode_patr(
    subsong_idx: int,
    channel: int,
    pat_idx: int,
    track: Track,
    *,
    n_rows: int,
    effect_cols: int,
    version: int,
) -> bytes:
    if not (0 <= subsong_idx <= 0xFFFF):
        raise FormatError(f"Furnace PATR subsong index {subsong_idx} out of range 0..65535.")
    if not (0 <= channel <= 0xFFFF):
        raise FormatError(f"Furnace PATR channel index {channel} out of range 0..65535.")
    if not (0 <= pat_idx <= 0xFFFF):
        raise FormatError(f"Furnace PATR pattern index {pat_idx} out of range 0..65535.")
    w = BinaryWriter()
    w.write_u16le(channel)
    w.write_u16le(pat_idx)
    w.write_u16le(subsong_idx if version >= 95 else 0)
    w.write_u16le(0)

    cells_map = dict(track.iter_nonempty())
    for row in range(n_rows):
        cell = cells_map.get(row)
        if cell is None:
            w.write_i16le(0)
            w.write_i16le(0)
            w.write_i16le(-1)
            w.write_i16le(-1)
            for _ in range(effect_cols):
                w.write_i16le(-1)
                w.write_i16le(-1)
            continue

        nv = 0
        ov = 0
        if cell.note == "off":
            nv = 100
        elif cell.note == "release":
            nv = 101
        elif cell.note == "macro_release":
            nv = 102
        elif cell.note:
            semi = note_to_semitone(cell.note)
            if not (-60 <= semi <= 119):
                raise FormatError(f"Furnace PATR note {cell.note!r} out of range C--5..B-9.")
            nv = ((semi - 1) % 12) + 1
            ov = (semi - 1) // 12

        w.write_i16le(nv)
        w.write_i16le(ov)
        w.write_i16le(-1 if cell.instrument is None else validate_format_int(
            cell.instrument, min_value=0, max_value=0x7FFF, name="Furnace instrument"
        ))
        w.write_i16le(-1 if cell.volume is None else validate_format_int(
            cell.volume, min_value=0, max_value=0x7FFF, name="Furnace volume"
        ))
        for col in range(effect_cols):
            fx = cell.effects[col] if col < len(cell.effects) else None
            if fx is None:
                w.write_i16le(-1)
                w.write_i16le(-1)
            else:
                if fx.code == "..":
                    w.write_i16le(-1)
                else:
                    if len(fx.code) != 2 or not all(ch in HEX_DIGITS_UPPER for ch in fx.code):
                        raise FormatError(f"Invalid Furnace effect code {fx.code!r}; expected 2 hex digits.")
                    w.write_i16le(int(fx.code, 16))
                w.write_i16le(-1 if fx.param is None else (fx.param & 0xFF))

    if version >= 51:
        _write_fur_cstr(w, track.name, "Pattern name")
    return w.to_bytes()


def _encode_patn(subsong_idx: int, channel: int, pat_idx: int, track: Track) -> bytes:
    if not (0 <= subsong_idx <= 255):
        raise FormatError(f"Furnace PATN subsong index {subsong_idx} out of range 0..255.")
    if not (0 <= channel <= 255):
        raise FormatError(f"Furnace PATN channel index {channel} out of range 0..255.")
    if not (0 <= pat_idx <= 0xFFFF):
        raise FormatError(f"Furnace PATN pattern index {pat_idx} out of range 0..65535.")
    w = BinaryWriter()
    w.write_u8(subsong_idx)
    w.write_u8(channel)
    w.write_u16le(pat_idx)
    _write_fur_cstr(w, track.name, "Pattern name")

    cursor = 0
    for row, cell in track.iter_nonempty():
        gap = row - cursor
        while gap > 0:
            if gap == 1:
                w.write_u8(0)
                gap = 0
            else:
                skip = min(gap, 128)  # 0x80..0xFE skips 2..128 rows (0xFF is end marker)
                w.write_u8(0x80 | (skip - 2))
                gap -= skip

        has_note = cell.note != ""
        has_ins = cell.instrument is not None
        has_vol = cell.volume is not None

        fx_mask = 0
        fx_bytes: list[int] = []
        for col, fx in enumerate(cell.effects[:8]):
            if fx is None:
                continue
            if fx.code != "..":
                if len(fx.code) != 2 or not all(ch in HEX_DIGITS_UPPER for ch in fx.code):
                    raise FormatError(f"Invalid Furnace effect code {fx.code!r}; expected 2 hex digits.")
                fx_mask |= 1 << (col * 2)
                fx_bytes.append(int(fx.code, 16))
            elif fx.param is None:
                continue
            if fx.param is not None:
                fx_mask |= 1 << (col * 2 + 1)
                fx_bytes.append(fx.param & 0xFF)

        head = (
            (0x01 if has_note else 0)
            | (0x02 if has_ins else 0)
            | (0x04 if has_vol else 0)
            | ((fx_mask & 0x03) << 3)
        )
        need_ext0 = bool(fx_mask & 0xFC)
        need_ext1 = bool(fx_mask & 0xFF00)
        if need_ext0:
            head |= 0x20
        if need_ext1:
            head |= 0x40
        w.write_u8(head)
        if need_ext0:
            w.write_u8(fx_mask & 0xFF)
        if need_ext1:
            w.write_u8((fx_mask >> 8) & 0xFF)

        if has_note:
            if cell.note == "off":
                w.write_u8(180)
            elif cell.note == "release":
                w.write_u8(181)
            elif cell.note == "macro_release":
                w.write_u8(182)
            elif cell.note.startswith("FREQ:"):
                digits = cell.note[5:]
                if not (digits and digits.isascii() and digits.isdigit()):
                    raise FormatError(f"Cannot serialize invalid Furnace raw frequency note {cell.note!r}.")
                raw_freq = int(digits)
                if not (0 <= raw_freq <= 0xFFFFFFFF):
                    raise FormatError(f"Furnace raw frequency {raw_freq} out of u32 range 0..4294967295.")
                w.write_u8(183)
                w.write_u32le(raw_freq)
            else:
                parsed = parse_note(cell.note)
                if parsed is None:
                    raise FormatError(f"Cannot serialize invalid Furnace note {cell.note!r}.")
                semi = note_to_semitone(cell.note) + 60
                if not (0 <= semi <= 179):
                    raise FormatError(f"Furnace note {cell.note!r} out of encodable range C--5..B-9.")
                w.write_u8(semi)

        if has_ins:
            w.write_u8(validate_format_int(cell.instrument, min_value=0, max_value=255, name="Furnace cell instrument"))
        if has_vol:
            w.write_u8(validate_format_int(cell.volume, min_value=0, max_value=255, name="Furnace cell volume"))
        for fb in fx_bytes:
            w.write_u8(fb)

        cursor = row + 1

    w.write_u8(0xFF)
    return w.to_bytes()


def _parse_wave(r: BinaryReader) -> FurnaceWavetable:
    name = r.read_cstr()
    width = r.read_u32le()
    reserved = r.read_u32le()
    height = r.read_u32le()
    check_alloc_bound(width, 4, max_bytes=4 * 1024 * 1024, what="WAVE wavetable")
    raw_bytes = r.read_bytes(width * 4)
    return FurnaceWavetable(
        name=name,
        width=width,
        max_val=height,
        reserved=reserved,
        pending_raw=raw_bytes,
    )


def _write_wave(wt: FurnaceWavetable) -> bytes:
    w = BinaryWriter()
    _write_fur_cstr(w, wt.name, "Wavetable name")
    pending = wt.raw_pending_bytes()
    reserved = validate_format_int(wt.reserved, min_value=0, max_value=0xFFFFFFFF, name="FurnaceWavetable.reserved")
    max_val = validate_format_int(wt.max_val, min_value=0, max_value=0xFFFFFFFF, name="FurnaceWavetable.max_val")
    if pending is not None:
        width = validate_format_int(wt.width, min_value=0, max_value=0xFFFFFFFF, name="FurnaceWavetable.width")
        if width * 4 != len(pending):
            raise FormatError(
                f"FurnaceWavetable width ({width}) does not match pending byte length ({len(pending)})."
            )
        w.write_u32le(width)
        w.write_u32le(reserved)
        w.write_u32le(max_val)
        w.write_bytes(pending)
    else:
        vals = wt.data
        w.write_u32le(len(vals))
        w.write_u32le(reserved)
        w.write_u32le(max_val)
        for v in vals:
            w.write_i32le(validate_format_int(v, min_value=I32_MIN, max_value=I32_MAX, name="FurnaceWavetable sample"))
    return w.to_bytes()


def _parse_smp2(r: BinaryReader) -> FurnaceSample:
    name = r.read_cstr()
    length = r.read_u32le()
    compat_rate = r.read_u32le()
    c4_rate = r.read_u32le()
    depth = r.read_u8()
    loop_dir = r.read_u8()
    flags = r.read_u8()
    flags2 = r.read_u8()
    loop_start_raw = r.read_i32le()
    loop_end_raw = r.read_i32le()
    presence = (r.read_u32le(), r.read_u32le(), r.read_u32le(), r.read_u32le())
    raw_payload = r.slice_remaining()
    return FurnaceSample(
        name=name,
        declared_length=length,
        compat_rate=compat_rate,
        c4_rate=c4_rate,
        depth=depth,
        loop_mode=loop_dir,
        flags=flags,
        flags2=flags2,
        loop_start=None if loop_start_raw < 0 else loop_start_raw,
        loop_end=None if loop_end_raw < 0 else loop_end_raw,
        presence=presence,
        raw_payload=raw_payload,
    )


def _parse_smpl(r: BinaryReader, *, version: int) -> FurnaceSample:
    name = r.read_cstr()
    length = r.read_u32le()
    compat_rate = r.read_u32le()
    _vol = r.read_u16le()
    _pitch = r.read_u16le()
    depth = r.read_u8()
    _res = r.read_u8()
    raw_c4 = r.read_u16le()
    raw_loop = r.read_i32le()
    c4_rate = raw_c4 if version >= 32 else compat_rate
    loop_raw = raw_loop if version >= 19 else -1
    if version < 58:
        depth = 16
    if version < 100:
        if depth == 16:
            expected = length * 2
        elif depth == 8:
            expected = length
        elif depth == 1:
            expected = (length + 7) // 8
        else:
            expected = r.remaining
        raw_payload = r.read_bytes(min(r.remaining, expected))
    else:
        raw_payload = r.slice_remaining()
    return FurnaceSample(
        name=name,
        declared_length=length,
        compat_rate=compat_rate,
        c4_rate=c4_rate,
        depth=depth,
        loop_mode=0,
        loop_start=None if loop_raw < 0 else loop_raw,
        loop_end=length if loop_raw >= 0 else None,
        raw_payload=raw_payload,
    )


def _write_smp2(smp: FurnaceSample) -> bytes:
    if len(smp.presence) != 4:
        raise FormatError(f"FurnaceSample.presence must have 4 elements, got {len(smp.presence)}.")
    w = BinaryWriter()
    _write_fur_cstr(w, smp.name, "Sample name")
    pending = smp.raw_pending_bytes()
    if pending is not None:
        raw_bytes = pending
        length = smp.declared_length
    else:
        pcm = smp.data
        length = len(pcm)
        if smp.depth == 16:
            if pcm.typecode != "h":
                raise FormatError(f"16-bit FurnaceSample requires signed 16-bit array('h'), got array({pcm.typecode!r}).")
            arr = _array_to_le_bytes(pcm, 2)
        elif smp.depth == 8:
            if pcm.typecode == "b":
                arr = _array_to_le_bytes(pcm, 1)
            elif pcm.typecode == "B":
                arr = bytes((b - 128) & 0xFF for b in pcm)
            else:
                raise FormatError(f"8-bit FurnaceSample requires 8-bit array('b'/'B'), got array({pcm.typecode!r}).")
        elif smp.depth == 1:
            arr = encode_dpcm_1bit(pcm)
        else:
            arr = (
                smp._raw_payload
                if (smp._raw_payload is not None and not smp._data_was_mutated())
                else pcm.tobytes()
            )
            length = smp.declared_length or len(pcm)
        raw_bytes = arr
    w.write_u32le(validate_format_int(length, min_value=0, max_value=0xFFFFFFFF, name="FurnaceSample.length"))
    w.write_u32le(validate_format_int(smp.compat_rate, min_value=0, max_value=0xFFFFFFFF, name="FurnaceSample.compat_rate"))
    w.write_u32le(validate_format_int(smp.c4_rate, min_value=0, max_value=0xFFFFFFFF, name="FurnaceSample.c4_rate"))
    w.write_u8(validate_format_int(smp.depth, min_value=0, max_value=0xFF, name="FurnaceSample.depth"))
    w.write_u8(validate_format_int(smp.loop_mode, min_value=0, max_value=0xFF, name="FurnaceSample.loop_mode"))
    w.write_u8(validate_format_int(smp.flags, min_value=0, max_value=0xFF, name="FurnaceSample.flags"))
    w.write_u8(validate_format_int(smp.flags2, min_value=0, max_value=0xFF, name="FurnaceSample.flags2"))
    loop_start = -1 if smp.loop_start is None else validate_format_int(
        smp.loop_start, min_value=I32_MIN, max_value=I32_MAX, name="FurnaceSample.loop_start"
    )
    loop_end = -1 if smp.loop_end is None else validate_format_int(
        smp.loop_end, min_value=I32_MIN, max_value=I32_MAX, name="FurnaceSample.loop_end"
    )
    w.write_i32le(loop_start)
    w.write_i32le(loop_end)
    for p in smp.presence:
        w.write_u32le(validate_format_int(p, min_value=0, max_value=0xFFFFFFFF, name="FurnaceSample.presence"))
    w.write_bytes(raw_bytes)
    return w.to_bytes()


def _array_to_le_bytes(pcm: object, width: int) -> bytes:
    import array as _array

    assert isinstance(pcm, _array.array)
    if width == 2 and _array.array("h", [1]).tobytes() != b"\x01\x00":
        swapped = _array.array("h", pcm)
        swapped.byteswap()
        return swapped.tobytes()
    return pcm.tobytes()


def _parse_sng2(r: BinaryReader, n_channels: int) -> FurnaceSubsong:
    tick_hz = r.read_f32le()
    arp_len = r.read_u8()
    fx_div = r.read_u8()
    pat_len = r.read_u16le()
    ord_len = r.read_u16le()
    if pat_len < 1 or pat_len > 256:
        raise FormatError(f"Invalid Furnace pattern length {pat_len}.")
    if ord_len < 1 or ord_len > 256:
        raise FormatError(f"Invalid Furnace order length {ord_len}.")
    hl_a = r.read_u8()
    hl_b = r.read_u8()
    vt_num = r.read_u16le()
    vt_den = r.read_u16le()
    spd_len = r.read_u8()
    if spd_len < 1 or spd_len > 16:
        raise FormatError(f"Invalid Furnace speed pattern length {spd_len}.")
    spd_vals = [r.read_u16le() for _ in range(16)]
    speeds = [max(1, v) for v in spd_vals[:spd_len]]
    name = r.read_cstr()
    comment = r.read_cstr()
    orders = _read_orders_table(r, n_channels, ord_len)
    fx_cols = [max(1, min(8, r.read_u8())) for _ in range(n_channels)]
    show = [r.read_u8() for _ in range(n_channels)]
    collapse = [r.read_u8() for _ in range(n_channels)]
    ch_names = [r.read_cstr() for _ in range(n_channels)]
    ch_short = [r.read_cstr() for _ in range(n_channels)]
    ch_colors = [r.read_u32le() for _ in range(n_channels)] if r.remaining >= n_channels * 4 else [0] * n_channels

    return FurnaceSubsong(
        n_channels,
        n_rows=pat_len,
        name=name,
        comment=comment,
        orders=orders,
        tracks=[{} for _ in range(n_channels)],
        effect_columns=fx_cols,
        tick_hz=_sanitize_tick_hz(tick_hz),
        speeds=speeds,
        highlight_a=hl_a,
        highlight_b=hl_b,
        channel_names=ch_names,
        channel_enabled=[(b & 1) != 0 for b in show],
        arp_len=arp_len,
        effect_divider=max(1, fx_div),
        virtual_tempo_num=max(1, vt_num),
        virtual_tempo_den=max(1, vt_den),
        channel_collapsed=collapse,
        channel_short_names=ch_short,
        channel_colors=ch_colors,
    )


def _parse_old_song(r: BinaryReader, n_channels: int, *, version: int) -> FurnaceSubsong:
    time_base = r.read_u8()
    speed1 = r.read_u8()
    speed2 = r.read_u8()
    arp_len = r.read_u8()
    tick_hz = r.read_f32le()
    pat_len = r.read_u16le()
    ord_len = r.read_u16le()
    if pat_len < 1 or pat_len > 256:
        raise FormatError(f"Invalid Furnace pattern length {pat_len}.")
    if ord_len < 1 or ord_len > 256:
        raise FormatError(f"Invalid Furnace order length {ord_len}.")
    hl_a = r.read_u8()
    hl_b = r.read_u8()
    vt_num = r.read_u16le()
    vt_den = r.read_u16le()
    name = r.read_cstr()
    comment = r.read_cstr()
    orders = _read_orders_table(r, n_channels, ord_len)
    fx_cols = [max(1, min(8, r.read_u8())) for _ in range(n_channels)]
    show = [r.read_u8() for _ in range(n_channels)]
    collapse = [r.read_u8() for _ in range(n_channels)]
    ch_names = [r.read_cstr() for _ in range(n_channels)]
    ch_short = [r.read_cstr() for _ in range(n_channels)]

    speeds = [max(1, speed1), max(1, speed2)]
    if version >= 139 and r.remaining >= 17:
        spd_len = r.read_u8()
        spd_bytes = [r.read_u8() for _ in range(16)]
        if 1 <= spd_len <= 16:
            speeds = [max(1, b) for b in spd_bytes[:spd_len]]

    raw_hz = _sanitize_tick_hz(tick_hz)
    effective_hz = _sanitize_tick_hz(_f32(raw_hz / (time_base + 1)))
    sub = FurnaceSubsong(
        n_channels,
        n_rows=pat_len,
        name=name,
        comment=comment,
        orders=orders,
        tracks=[{} for _ in range(n_channels)],
        effect_columns=fx_cols,
        tick_hz=effective_hz,
        time_base=time_base,
        speeds=speeds,
        highlight_a=hl_a,
        highlight_b=hl_b,
        channel_names=ch_names,
        channel_enabled=[(b & 1) != 0 for b in show],
        arp_len=arp_len,
        effect_divider=1,
        virtual_tempo_num=max(1, vt_num),
        virtual_tempo_den=max(1, vt_den),
        channel_collapsed=collapse,
        channel_short_names=ch_short,
    )
    sub._raw_tick_hz = raw_hz
    sub._folded_tick_hz = effective_hz
    return sub


def _write_sng2(sub: FurnaceSubsong) -> bytes:
    n_rows = validate_format_int(sub.n_rows, min_value=1, max_value=256, name="Furnace pattern length")
    n_orders = validate_format_int(sub.n_orders, min_value=1, max_value=256, name="Furnace order length")
    if not (1 <= len(sub.speeds) <= 16):
        raise FormatError(f"Furnace speed pattern length must be 1..16, got {len(sub.speeds)}.")
    for s_idx, sv in enumerate(sub.speeds):
        if isinstance(sv, bool) or not isinstance(sv, int) or not (1 <= sv <= 65535):
            raise FormatError(f"Furnace speed[{s_idx}] must be an int in 1..65535, got {sv!r}.")
    tick_hz = _check_finite_float(sub.tick_hz, "tick_hz")
    if tick_hz < 0.001:
        raise FormatError(f"Furnace tick_hz must be >= 0.001, got {tick_hz!r}.")
    vt_num = validate_format_int(sub.virtual_tempo_num, min_value=1, max_value=65535, name="Furnace virtual_tempo_num")
    vt_den = validate_format_int(sub.virtual_tempo_den, min_value=1, max_value=65535, name="Furnace virtual_tempo_den")
    if len(sub.effect_columns) != sub.n_channels:
        raise FormatError(
            f"Furnace effect_columns length ({len(sub.effect_columns)}) must match n_channels ({sub.n_channels})."
        )
    if len(sub.channel_enabled) != sub.n_channels:
        raise FormatError(
            f"Furnace channel_enabled length ({len(sub.channel_enabled)}) must match n_channels ({sub.n_channels})."
        )
    fx_cols = [
        validate_format_int(fc, min_value=1, max_value=8, name=f"Furnace effect_columns[{ch_idx}]")
        for ch_idx, fc in enumerate(sub.effect_columns)
    ]
    w = BinaryWriter()
    w.write_f32le(tick_hz)
    w.write_u8(validate_format_int(sub.arp_len, min_value=0, max_value=0xFF, name="Furnace arp_len"))
    w.write_u8(validate_format_int(sub.effect_divider, min_value=0, max_value=0xFF, name="Furnace effect_divider"))
    w.write_u16le(n_rows)
    w.write_u16le(n_orders)
    w.write_u8(validate_format_int(sub.highlight_a, min_value=0, max_value=0xFF, name="Furnace highlight_a"))
    w.write_u8(validate_format_int(sub.highlight_b, min_value=0, max_value=0xFF, name="Furnace highlight_b"))
    w.write_u16le(vt_num)
    w.write_u16le(vt_den)
    w.write_u8(len(sub.speeds))
    for i in range(16):
        w.write_u16le(sub.speeds[i] if i < len(sub.speeds) else 6)
    _write_fur_cstr(w, sub.name, "Subsong name")
    _write_fur_cstr(w, sub.comment, "Subsong comment")
    _write_orders_table(w, sub.orders)
    for col in fx_cols:
        w.write_u8(col)
    for en in sub.channel_enabled:
        w.write_u8(3 if en else 0)
    for c in (sub.channel_collapsed + [0] * sub.n_channels)[: sub.n_channels]:
        w.write_u8(validate_format_int(c, min_value=0, max_value=0xFF, name="Furnace channel_collapsed"))
    for nm in (sub.channel_names + [""] * sub.n_channels)[: sub.n_channels]:
        _write_fur_cstr(w, nm, "Channel name")
    for snm in (sub.channel_short_names + [""] * sub.n_channels)[: sub.n_channels]:
        _write_fur_cstr(w, snm, "Channel short name")
    for col32 in (sub.channel_colors + [0] * sub.n_channels)[: sub.n_channels]:
        w.write_u32le(validate_format_int(col32, min_value=0, max_value=0xFFFFFFFF, name="Furnace channel_colors"))
    return w.to_bytes()


def load_furnace_into(
    song: FurnaceSong,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> None:
    """Parse a compressed or uncompressed Furnace ``.fur`` buffer into ``song``."""
    container = _decompress_container(data, max_decompressed_bytes=max_decompressed_bytes)
    raw = container.raw
    version = container.version
    song.format_version = version
    song.compressed = container.compressed
    song.load_warnings = []

    info_tag, r = _block_at(raw, container.info_ptr, (b"INFO", b"INF2"), version=version)

    if info_tag == b"INF2":
        _load_inf2(song, raw, r, version, max_decompressed_bytes=max_decompressed_bytes)
    else:
        _load_info(song, raw, r, version, max_decompressed_bytes=max_decompressed_bytes)


_COMPAT1_SPEC: tuple[tuple[int, int, str, bool], ...] = (
    (0, 37, "limitSlides", False),
    (1, 37, "linearPitch", True),
    (2, 37, "loopModality", True),
    (3, 43, "properNoiseLayout", False),
    (4, 43, "waveDutyIsVol", False),
    (5, 45, "resetMacroOnPorta", False),
    (6, 45, "legacyVolumeSlides", False),
    (7, 45, "compatibleArpeggio", False),
    (8, 45, "noteOffResetsSlides", False),
    (9, 45, "targetResetsSlides", False),
    (10, 47, "arpNonPorta", False),
    (11, 47, "algMacroBehavior", False),
    (12, 49, "brokenShortcutSlides", False),
    (13, 50, "ignoreDuplicateSlides", False),
    (14, 62, "stopPortaOnNoteOff", False),
    (15, 62, "continuousVibrato", False),
    (16, 64, "brokenDACMode", False),
    (17, 65, "oneTickCut", False),
    (18, 66, "newInsTriggersInPorta", False),
    (19, 69, "arp0Reset", False),
)

_EXT_COMPAT_SPEC: tuple[tuple[int, int, str, bool], ...] = (
    (0, 70, "brokenSpeedSel", False),
    (1, 71, "noSlidesOnFirstTick", False),
    (2, 71, "rowResetsArpPos", False),
    (3, 71, "ignoreJumpAtEnd", False),
    (4, 72, "buggyPortaAfterSlide", False),
    (5, 72, "gbInsAffectsEnvelope", False),
    (6, 78, "sharedExtStat", False),
    (7, 83, "ignoreDACModeOutsideIntendedChannel", False),
    (8, 83, "e1e2AlsoTakePriority", False),
    (9, 84, "newSegaPCM", False),
    (10, 85, "fbPortaPause", False),
    (11, 86, "snDutyReset", False),
    (12, 90, "pitchMacroIsLinear", False),
    (13, 94, "pitchSlideSpeed", True),
    (14, 97, "oldOctaveBoundary", False),
    (15, 98, "noOPN2Vol", False),
    (16, 99, "newVolumeScaling", False),
    (17, 99, "volMacroLinger", False),
    (18, 99, "brokenOutVol", False),
    (19, 100, "e1e2StopOnSameNote", False),
    (20, 101, "brokenPortaArp", False),
    (21, 108, "snNoLowPeriods", False),
    (22, 110, "delayBehavior", True),
    (23, 113, "jumpTreatment", True),
    (25, 117, "disableSampleMacro", False),
    (26, 121, "brokenOutVol2", False),
    (27, 130, "oldArpStrategy", False),
)

_MORE_COMPAT_SPEC: tuple[tuple[int, int, str, bool], ...] = (
    (0, 138, "brokenPortaLegato", False),
    (1, 155, "brokenFMOff", False),
    (2, 168, "preNoteNoEffect", False),
    (3, 183, "oldDPCM", False),
    (4, 184, "resetArpPhaseOnNewNote", False),
    (5, 188, "ceilVolumeScaling", False),
    (6, 191, "oldAlwaysSetVolume", False),
    (7, 200, "oldSampleOffset", False),
)


_DIVSONG_COMPAT_DEFAULTS: dict[str, int] = {
    "limitSlides": 0,
    "linearPitch": 2,
    "loopModality": 2,
    "properNoiseLayout": 1,
    "waveDutyIsVol": 0,
    "resetMacroOnPorta": 0,
    "legacyVolumeSlides": 0,
    "compatibleArpeggio": 0,
    "noteOffResetsSlides": 1,
    "targetResetsSlides": 1,
    "arpNonPorta": 0,
    "algMacroBehavior": 0,
    "brokenShortcutSlides": 0,
    "ignoreDuplicateSlides": 0,
    "stopPortaOnNoteOff": 0,
    "continuousVibrato": 0,
    "brokenDACMode": 0,
    "oneTickCut": 0,
    "newInsTriggersInPorta": 1,
    "arp0Reset": 1,
    "brokenSpeedSel": 0,
    "noSlidesOnFirstTick": 0,
    "rowResetsArpPos": 0,
    "ignoreJumpAtEnd": 0,
    "buggyPortaAfterSlide": 0,
    "gbInsAffectsEnvelope": 1,
    "sharedExtStat": 1,
    "ignoreDACModeOutsideIntendedChannel": 0,
    "e1e2AlsoTakePriority": 0,
    "newSegaPCM": 1,
    "fbPortaPause": 0,
    "snDutyReset": 0,
    "pitchMacroIsLinear": 1,
    "pitchSlideSpeed": 4,
    "oldOctaveBoundary": 0,
    "noOPN2Vol": 0,
    "newVolumeScaling": 1,
    "volMacroLinger": 1,
    "brokenOutVol": 0,
    "e1e2StopOnSameNote": 0,
    "brokenPortaArp": 0,
    "snNoLowPeriods": 0,
    "delayBehavior": 2,
    "jumpTreatment": 0,
    "disableSampleMacro": 0,
    "brokenOutVol2": 0,
    "oldArpStrategy": 0,
    "brokenPortaLegato": 0,
    "brokenFMOff": 0,
    "preNoteNoEffect": 0,
    "oldDPCM": 0,
    "resetArpPhaseOnNewNote": 0,
    "ceilVolumeScaling": 0,
    "oldAlwaysSetVolume": 0,
    "oldSampleOffset": 0,
}

_ALL_LEGACY_COMPAT_KEYS: frozenset[str] = frozenset(_DIVSONG_COMPAT_DEFAULTS)


def _legacy_compat_to_cflg(
    version: int,
    compat1: bytes,
    ext_compat: bytes | None,
    more_compat: bytes | None,
) -> RawBlock:
    """Convert legacy ``INFO`` compatibility flag bytes into a canonical ``CFLG`` key=value block."""
    # Start from Furnace's DivSong() constructor defaults, then apply historical version<X rules,
    # then overlay the bytes explicitly stored in the file for this version.
    int_keys = {
        name for _, _, name, is_int in (*_COMPAT1_SPEC, *_EXT_COMPAT_SPEC, *_MORE_COMPAT_SPEC) if is_int
    }
    vals: dict[str, int] = dict(_DIVSONG_COMPAT_DEFAULTS)

    if version < 37:
        vals["limitSlides"] = 1
        vals["linearPitch"] = 1
        vals["loopModality"] = 0
    if version < 43:
        vals["properNoiseLayout"] = 0
        vals["waveDutyIsVol"] = 0
    if version < 45:
        vals["resetMacroOnPorta"] = 1
        vals["legacyVolumeSlides"] = 1
        vals["compatibleArpeggio"] = 1
        vals["noteOffResetsSlides"] = 1
        vals["targetResetsSlides"] = 1
    if version < 46:
        vals["arpNonPorta"] = 1
        vals["algMacroBehavior"] = 1
    if version < 49:
        vals["brokenShortcutSlides"] = 1
    if version < 50:
        vals["ignoreDuplicateSlides"] = 0
    if version < 62:
        vals["stopPortaOnNoteOff"] = 1
    if version < 64:
        vals["brokenDACMode"] = 0
    if version < 65:
        vals["oneTickCut"] = 0
    if version < 66:
        vals["newInsTriggersInPorta"] = 0
    if version < 69:
        vals["arp0Reset"] = 0
    if version < 71:
        vals["noSlidesOnFirstTick"] = 0
        vals["rowResetsArpPos"] = 0
        vals["ignoreJumpAtEnd"] = 1
    if version < 72:
        vals["buggyPortaAfterSlide"] = 1
        vals["gbInsAffectsEnvelope"] = 0
    if version < 78:
        vals["sharedExtStat"] = 0
    if version < 83:
        vals["ignoreDACModeOutsideIntendedChannel"] = 1
        vals["e1e2AlsoTakePriority"] = 0
    if version < 84:
        vals["newSegaPCM"] = 0
    if version < 85:
        vals["fbPortaPause"] = 1
    if version < 86:
        vals["snDutyReset"] = 1
    if version < 90:
        vals["pitchMacroIsLinear"] = 0
    if version < 97:
        vals["oldOctaveBoundary"] = 1
        vals["noOPN2Vol"] = 1
    if version < 99:
        vals["newVolumeScaling"] = 0
        vals["volMacroLinger"] = 0
        vals["brokenOutVol"] = 1
    if version < 100:
        vals["e1e2StopOnSameNote"] = 0
    if version < 101:
        vals["brokenPortaArp"] = 1
    if version < 108:
        vals["snNoLowPeriods"] = 1
    if version < 110:
        vals["delayBehavior"] = 1
    if version < 113:
        vals["jumpTreatment"] = 1
    if version < 117:
        vals["disableSampleMacro"] = 1
    if version < 121:
        vals["brokenOutVol2"] = 0
    if version < 130:
        vals["oldArpStrategy"] = 1
    if version < 138:
        vals["brokenPortaLegato"] = 1
    if version < 155:
        vals["brokenFMOff"] = 1
    if version < 168:
        vals["preNoteNoEffect"] = 1
    if version < 183:
        vals["oldDPCM"] = 1
    if version < 184:
        vals["resetArpPhaseOnNewNote"] = 0
    if version < 188:
        vals["ceilVolumeScaling"] = 0
    if version < 191:
        vals["oldAlwaysSetVolume"] = 1
    if version < 200:
        vals["oldSampleOffset"] = 1

    if version >= 37 and len(compat1) >= 20:
        for idx, min_ver, name, _is_int in _COMPAT1_SPEC:
            if version >= min_ver:
                vals[name] = compat1[idx]
    if ext_compat is not None and len(ext_compat) >= 28:
        for idx, min_ver, name, _is_int in _EXT_COMPAT_SPEC:
            if version >= min_ver:
                vals[name] = ext_compat[idx]
    if more_compat is not None and len(more_compat) >= 8:
        for idx, min_ver, name, _is_int in _MORE_COMPAT_SPEC:
            if version >= min_ver:
                vals[name] = more_compat[idx]

    lines: list[str] = []
    for k in sorted(vals):
        v = vals[k]
        lines.append(f"{k}={v}\n" if k in int_keys else f"{k}={'true' if v else 'false'}\n")
    payload = "".join(lines).encode("utf-8") + b"\x00"
    return RawBlock.capture(b"CFLG", payload, expected_len=len(payload))


def _cflg_to_legacy_compat(
    cflg: RawBlock | None,
    *,
    auto_system: bool,
) -> tuple[bytes, bytes, bytes, bool]:
    """Convert ``CFLG`` key=value text into ``(compat1[20], ext_compat[28], more_compat[8], has_unknown_keys)``."""
    vals: dict[str, int] = dict(_DIVSONG_COMPAT_DEFAULTS)
    has_unknown = False
    if cflg is not None and cflg.can_passthrough and cflg.payload is not None:
        raw_text = cflg.payload.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        for line in raw_text.splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            k, v_str = line.split("=", 1)
            k = k.strip()
            v_str = v_str.strip()
            if k not in _ALL_LEGACY_COMPAT_KEYS:
                has_unknown = True
                continue
            low = v_str.lower()
            if low == "true":
                vals[k] = 1
            elif low == "false":
                vals[k] = 0
            else:
                try:
                    parsed_int = int(v_str)
                except ValueError:
                    has_unknown = True
                else:
                    if 0 <= parsed_int <= 255:
                        vals[k] = parsed_int
                    else:
                        has_unknown = True

    compat1 = bytearray(20)
    for idx, _min_ver, name, _is_int in _COMPAT1_SPEC:
        compat1[idx] = vals[name] & 0xFF

    ext_compat = bytearray(28)
    for idx, _min_ver, name, _is_int in _EXT_COMPAT_SPEC:
        ext_compat[idx] = vals[name] & 0xFF
    ext_compat[24] = 1 if auto_system else 0

    more_compat = bytearray(8)
    for idx, _min_ver, name, _is_int in _MORE_COMPAT_SPEC:
        more_compat[idx] = vals[name] & 0xFF

    return bytes(compat1), bytes(ext_compat), bytes(more_compat), has_unknown


def _load_inf2(
    song: FurnaceSong,
    raw: bytes,
    r: BinaryReader,
    version: int,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> None:
    song.title = r.read_cstr()
    song.author = r.read_cstr()
    song.system = r.read_cstr()
    song.category = r.read_cstr()
    song.title_jp = r.read_cstr()
    song.author_jp = r.read_cstr()
    song.system_jp = r.read_cstr()
    song.category_jp = r.read_cstr()
    song.tuning = _check_finite_float(r.read_f32le(), "tuning")
    song.auto_system = bool(r.read_u8())

    song.master_volume = _check_finite_float(r.read_f32le(), "master_volume")
    total_channels = r.read_u16le()
    num_chips = r.read_u16le()
    if total_channels < 1 or total_channels > 255:
        raise FormatError(f"Invalid Furnace total channel count {total_channels} (expected 1..255).")
    if num_chips > 128:
        raise FormatError(f"Invalid Furnace chip count {num_chips}.")

    chips: list[FurnaceChip] = []
    for _ in range(num_chips):
        cid = r.read_u16le()
        c_ch = r.read_u16le()
        vol = _check_finite_float(r.read_f32le(), "chip volume")
        pan = _check_finite_float(r.read_f32le(), "chip panning")
        fr = _check_finite_float(r.read_f32le(), "chip front_rear")
        chips.append(FurnaceChip(chip_id=cid, channels=c_ch, volume=vol, panning=pan, front_rear=fr))
    song.chips = chips

    pb_count = r.read_u32le()
    check_alloc_bound(pb_count, 4, max_bytes=4 * 1024 * 1024, what="patchbay")
    song.patchbay = [r.read_u32le() for _ in range(pb_count)]
    song.auto_patchbay = bool(r.read_u8())

    elements: dict[int, list[int]] = {}
    while not r.eof:
        el_type = r.read_u8()
        if el_type == 0:
            break
        el_count = r.read_u32le()
        check_alloc_bound(el_count, 4, max_bytes=4 * 1024 * 1024, what=f"INF2 element {el_type}")
        elements[el_type] = [r.read_u32le() for _ in range(el_count)]

    budget = [max_decompressed_bytes]
    tracker = _BlockRangeTracker()

    # 0x02: FLAG (strictly bounded to chip count and decode budget)
    flag_ptrs = elements.get(0x02, [])
    _check_unique_ptrs(flag_ptrs[: len(song.chips)], "FLAG")
    for idx, ptr in enumerate(flag_ptrs):
        if idx >= len(song.chips):
            break
        if ptr == 0:
            continue
        _, flag_r = _block_at(raw, ptr, (b"FLAG",), version=version, tracker=tracker)
        _consume_budget(budget, flag_r.size, "FLAG")
        text = flag_r.read_cstr() if not flag_r.eof else ""
        song.chips[idx].flags = text

    # 0x01: SNG2
    sng2_ptrs = elements.get(0x01, [])
    if len(sng2_ptrs) > 256:
        raise FormatError(f"Furnace supports at most 256 subsongs, got {len(sng2_ptrs)}.")
    _check_unique_ptrs(sng2_ptrs, "SNG2")
    subsongs: list[FurnaceSubsong] = []
    for ptr in sng2_ptrs:
        _, sr = _block_at(raw, ptr, (b"SNG2",), version=version, tracker=tracker)
        _consume_budget(budget, sr.size, "SNG2")
        sub = _parse_sng2(sr, total_channels)
        _consume_budget(budget, sub.n_channels * sub.n_orders * 16, "SNG2 orders")
        subsongs.append(sub)
    if not subsongs:
        subsongs = [FurnaceSubsong(total_channels)]
    song.subsongs = subsongs  # type: ignore[assignment]
    song.current_subsong = 0

    _load_song_assets_and_patterns(
        song,
        subsongs,
        raw,
        version=version,
        budget=budget,
        tracker=tracker,
        inst_ptrs=elements.get(0x04, []),
        wave_ptrs=elements.get(0x05, []),
        smp_ptrs=elements.get(0x06, []),
        pat_ptrs=elements.get(0x07, []),
    )

    # 0x08: CFLG, 0x09: CMNT, 0x0A: GROV, 0x03: ADI2, plus unknown element types
    song.compat_flags_raw = None
    cflg_ptrs = [p for p in elements.get(0x08, []) if p != 0]
    if cflg_ptrs:
        _, cr = _block_at(raw, cflg_ptrs[0], (b"CFLG",), version=version, tracker=tracker)
        _consume_budget(budget, cr.size, "CFLG")
        payload = cr.slice_remaining()
        song.compat_flags_raw = RawBlock.capture(b"CFLG", payload, expected_len=len(payload))

    song.comment = ""
    cmnt_ptrs = [p for p in elements.get(0x09, []) if p != 0]
    if cmnt_ptrs:
        _, cmr = _block_at(raw, cmnt_ptrs[0], (b"CMNT",), version=version, tracker=tracker)
        _consume_budget(budget, cmr.size, "CMNT")
        song.comment = cmr.read_cstr() if not cmr.eof else ""

    grooves: list[list[int]] = []
    grov_ptrs = elements.get(0x0A, [])
    if len(grov_ptrs) > 256:
        raise FormatError(f"Furnace supports at most 256 grooves, got {len(grov_ptrs)}.")
    _check_unique_ptrs(grov_ptrs, "GROV")
    for ptr in grov_ptrs:
        _, gr = _block_at(raw, ptr, (b"GROV",), version=version, tracker=tracker)
        _consume_budget(budget, gr.size, "GROV")
        g_len = gr.read_u8()
        if not (1 <= g_len <= 16):
            raise FormatError(f"Invalid Furnace groove length {g_len}.")
        g_vals = [gr.read_u16le() for _ in range(16)]
        grooves.append([max(1, v) for v in g_vals[:g_len]])
    song.grooves = grooves

    song.asset_dirs_raw = []
    adi_ptrs = elements.get(0x03, [])
    if len(adi_ptrs) > _MAX_FUR_ASSET_DIRS:
        raise FormatError(f"Furnace supports at most {_MAX_FUR_ASSET_DIRS} asset directory entries, got {len(adi_ptrs)}.")
    _check_unique_ptrs(adi_ptrs, "ADI2/ADIR")
    for ptr in adi_ptrs:
        if ptr == 0:
            _consume_budget(budget, 0, "ADI2/ADIR")
            song.asset_dirs_raw.append(None)
            continue
        tag, ar = _block_at(raw, ptr, (b"ADI2", b"ADIR"), version=version, tracker=tracker)
        _consume_budget(budget, ar.size, "ADI2/ADIR")
        payload = ar.slice_remaining()
        song.asset_dirs_raw.append(RawBlock.capture(tag, payload, expected_len=len(payload)))

    song.unknown_elements = []
    known = {0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A}
    unknown_total = 0
    for el_type, ptrs in elements.items():
        if el_type in known:
            continue
        _check_unique_ptrs(ptrs, f"unknown element {el_type}")
        blocks: list[RawBlock] = []
        for ptr in ptrs:
            if ptr == 0:
                continue
            unknown_total += 1
            if unknown_total > _MAX_FUR_UNKNOWN_TOTAL:
                raise FormatError(
                    f"Furnace unknown element block count exceeds maximum ({_MAX_FUR_UNKNOWN_TOTAL})."
                )
            if ptr < 32 or ptr + 8 > len(raw):
                raise TruncatedDataError(f"Unknown block pointer {ptr} out of bounds.")
            tag = raw[ptr : ptr + 4]
            sz = struct.unpack_from("<I", raw, ptr + 4)[0]
            if ptr + 8 + sz > len(raw):
                raise TruncatedDataError(f"Unknown block {tag!r} at {ptr} truncated.")
            tracker.add(ptr, ptr + 8 + sz, f"unknown element {el_type}")
            _consume_budget(budget, sz, f"unknown element {el_type}")
            blocks.append(RawBlock.capture(tag, raw[ptr + 8 : ptr + 8 + sz], expected_len=sz))
        song.unknown_elements.append((el_type, blocks))


def _load_info(
    song: FurnaceSong,
    raw: bytes,
    r: BinaryReader,
    version: int,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> None:
    time_base = r.read_u8()
    speed1 = r.read_u8()
    speed2 = r.read_u8()
    arp_len = r.read_u8()
    tick_hz = r.read_f32le()
    pat_len = r.read_u16le()
    ord_len = r.read_u16le()
    if pat_len < 1 or pat_len > 256:
        raise FormatError(f"Invalid Furnace pattern length {pat_len}.")
    if ord_len < 1 or ord_len > 256:
        raise FormatError(f"Invalid Furnace order length {ord_len}.")
    hl_a = r.read_u8()
    hl_b = r.read_u8()
    n_inst = r.read_u16le()
    n_wave = r.read_u16le()
    n_smp = r.read_u16le()
    n_pat = r.read_u32le()
    if n_inst > _MAX_FUR_INSTRUMENTS:
        raise FormatError(f"Furnace instrument count {n_inst} exceeds maximum ({_MAX_FUR_INSTRUMENTS}).")
    if n_wave > _MAX_FUR_WAVETABLES:
        raise FormatError(f"Furnace wavetable count {n_wave} exceeds maximum ({_MAX_FUR_WAVETABLES}).")
    if n_smp > _MAX_FUR_SAMPLES:
        raise FormatError(f"Furnace sample count {n_smp} exceeds maximum ({_MAX_FUR_SAMPLES}).")
    if n_pat > _MAX_FUR_PATTERNS:
        raise FormatError(f"Furnace pattern count {n_pat} exceeds maximum ({_MAX_FUR_PATTERNS}).")
    check_alloc_bound(n_pat, 4, max_bytes=8 * 1024 * 1024, what="pattern pointers")

    raw_chip_ids = [r.read_u8() for _ in range(32)]
    raw_chip_vols = [r.read_i8() for _ in range(32)]
    raw_chip_pans = [r.read_i8() for _ in range(32)]
    raw_chip_flag_ptrs = [r.read_u32le() for _ in range(32)]

    # Count active raw chips up to first 0x00
    active_raw: list[int] = []
    for cid in raw_chip_ids:
        if cid == 0:
            break
        active_raw.append(cid)
    if not active_raw:
        raise FormatError("Furnace INFO header lists zero sound chips.")

    budget = [max_decompressed_bytes]
    tracker = _BlockRangeTracker()
    chips: list[FurnaceChip] = []
    raw_chip_to_modern_range: list[tuple[int, int]] = []
    for idx, cid in enumerate(active_raw):
        start_i = len(chips)
        vol = _f32(raw_chip_vols[idx] / 64.0) if version < 135 else 1.0
        pan = _f32(raw_chip_pans[idx] / 127.0) if version < 135 else 0.0
        flag_text = ""
        if version >= 119 and raw_chip_flag_ptrs[idx] >= 32:
            _, fr = _block_at(raw, raw_chip_flag_ptrs[idx], (b"FLAG",), version=version, tracker=tracker)
            _consume_budget(budget, fr.size, "FLAG")
            flag_text = fr.read_cstr() if not fr.eof else ""
        elif version < 119 and raw_chip_flag_ptrs[idx] != 0:
            flag_text = f"legacyFlags={raw_chip_flag_ptrs[idx]}\n"
        for modern_cid, ch_cnt in expand_legacy_chip(cid):
            if ch_cnt <= 0:
                raise FormatError(f"Unknown Furnace chip ID 0x{cid:02X}.")
            chips.append(
                FurnaceChip(
                    chip_id=modern_cid,
                    channels=ch_cnt,
                    volume=vol,
                    panning=pan,
                    front_rear=0.0,
                    flags=flag_text,
                )
            )
        raw_chip_to_modern_range.append((start_i, len(chips)))

    total_channels = sum(c.channels for c in chips)
    if total_channels < 1 or total_channels > 255:
        raise FormatError(f"Invalid Furnace total channel count {total_channels} (expected 1..255).")
    song.chips = chips

    song.title = r.read_cstr()
    song.author = r.read_cstr()
    song.tuning = _check_finite_float(r.read_f32le(), "tuning")
    compat1 = r.read_bytes(20)

    inst_ptrs = [r.read_u32le() for _ in range(n_inst)]
    wave_ptrs = [r.read_u32le() for _ in range(n_wave)]
    smp_ptrs = [r.read_u32le() for _ in range(n_smp)]
    pat_ptrs = [r.read_u32le() for _ in range(n_pat)]

    orders0 = _read_orders_table(r, total_channels, ord_len)
    fx_cols0 = [max(1, min(8, r.read_u8())) for _ in range(total_channels)]
    show0 = [r.read_u8() for _ in range(total_channels)]
    collapse0 = [r.read_u8() for _ in range(total_channels)]
    ch_names0 = [r.read_cstr() for _ in range(total_channels)]
    ch_short0 = [r.read_cstr() for _ in range(total_channels)]
    song.comment = r.read_cstr()

    song.master_volume = _check_finite_float(r.read_f32le(), "master_volume") if version >= 59 else 2.0

    # Extended compat flags (>=70): 28 bytes
    ext_compat: bytes | None = None
    if version >= 70 and r.remaining >= 28:
        ext_compat = r.read_bytes(28)
        song.auto_system = bool(ext_compat[24]) if version >= 115 else True
    else:
        song.auto_system = True

    vt_num, vt_den = 150, 150
    if version >= 95 and r.remaining >= 4:
        vt_num = r.read_u16le()
        vt_den = r.read_u16le()
        if version < 96 or vt_num == 0 or vt_den == 0:
            vt_num, vt_den = 150, 150

    sub0_name = ""
    sub0_comment = ""
    extra_sub_ptrs: list[int] = []
    if version >= 95 and not r.eof:
        sub0_name = r.read_cstr()
        sub0_comment = r.read_cstr()
        n_extra = r.read_u8()
        _res3 = r.read_bytes(3)
        extra_sub_ptrs = [r.read_u32le() for _ in range(n_extra)]

    song.system = ""
    song.category = ""
    song.title_jp = ""
    song.author_jp = ""
    song.system_jp = ""
    song.category_jp = ""
    if version >= 103 and not r.eof:
        song.system = r.read_cstr()
        song.category = r.read_cstr()
        song.title_jp = r.read_cstr()
        song.author_jp = r.read_cstr()
        song.system_jp = r.read_cstr()
        song.category_jp = r.read_cstr()

    song.patchbay = []
    song.auto_patchbay = True
    if version >= 135 and r.remaining >= len(active_raw) * 12:
        for idx, (s_i, e_i) in enumerate(raw_chip_to_modern_range):
            cvol = _check_finite_float(r.read_f32le(), "chip volume")
            cpan = _check_finite_float(r.read_f32le(), "chip panning")
            cfr = _check_finite_float(r.read_f32le(), "chip front_rear")
            for ci in range(s_i, e_i):
                chips[ci].volume = cvol
                chips[ci].panning = cpan
                chips[ci].front_rear = cfr
        if r.remaining >= 4:
            pb_count = r.read_u32le()
            check_alloc_bound(pb_count, 4, max_bytes=4 * 1024 * 1024, what="patchbay")
            song.patchbay = [r.read_u32le() for _ in range(pb_count)]
        if version >= 136 and r.remaining >= 1:
            song.auto_patchbay = bool(r.read_u8())

    more_compat: bytes | None = None
    if version >= 138 and r.remaining >= 8:
        more_compat = r.read_bytes(8)

    speeds0 = [max(1, speed1), max(1, speed2)]
    song.grooves = []
    if version >= 139 and r.remaining >= 17:
        spd_len = r.read_u8()
        spd_bytes = [r.read_u8() for _ in range(16)]
        if 1 <= spd_len <= 16:
            speeds0 = [max(1, b) for b in spd_bytes[:spd_len]]
        if r.remaining >= 1:
            n_grooves = r.read_u8()
            for _ in range(n_grooves):
                g_len = r.read_u8()
                g_bytes = [r.read_u8() for _ in range(16)]
                if not (1 <= g_len <= 16):
                    raise FormatError(f"Invalid Furnace groove length {g_len}.")
                song.grooves.append([max(1, b) for b in g_bytes[:g_len]])

    dir_ptrs: list[int] = []
    song.asset_dirs_raw = []
    if version >= 156 and r.remaining >= 12:
        dir_ptrs = [r.read_u32le(), r.read_u32le(), r.read_u32le()]
        if any(p >= 32 for p in dir_ptrs):
            _check_unique_ptrs([p for p in dir_ptrs if p >= 32], "ADIR/ADI2")
            for dptr in dir_ptrs:
                if dptr >= 32:
                    tag, ar = _block_at(raw, dptr, (b"ADIR", b"ADI2"), version=version, tracker=tracker)
                    _consume_budget(budget, ar.size, "ADIR/ADI2")
                    payload = ar.slice_remaining()
                    song.asset_dirs_raw.append(RawBlock.capture(tag, payload, expected_len=len(payload)))
                else:
                    song.asset_dirs_raw.append(None)

    block_bounds: list[int] | None = None
    if version < 100:
        all_ptrs = [
            p
            for p in (*inst_ptrs, *wave_ptrs, *smp_ptrs, *pat_ptrs, *extra_sub_ptrs, *dir_ptrs)
            if 32 <= p < len(raw)
        ]
        block_bounds = sorted(set(all_ptrs))

    raw_hz0 = _sanitize_tick_hz(tick_hz)
    effective_hz0 = _sanitize_tick_hz(_f32(raw_hz0 / (time_base + 1)))
    sub0 = FurnaceSubsong(
        total_channels,
        n_rows=pat_len,
        name=sub0_name,
        comment=sub0_comment,
        orders=orders0,
        tracks=[{} for _ in range(total_channels)],
        effect_columns=fx_cols0,
        tick_hz=effective_hz0,
        time_base=time_base,
        speeds=speeds0,
        highlight_a=hl_a,
        highlight_b=hl_b,
        channel_names=ch_names0,
        channel_enabled=[(b & 1) != 0 for b in show0],
        arp_len=arp_len,
        effect_divider=1,
        virtual_tempo_num=max(1, vt_num),
        virtual_tempo_den=max(1, vt_den),
        channel_collapsed=collapse0,
        channel_short_names=ch_short0,
    )
    sub0._raw_tick_hz = raw_hz0
    sub0._folded_tick_hz = effective_hz0

    subsongs: list[FurnaceSubsong] = [sub0]
    _check_unique_ptrs(extra_sub_ptrs, "SONG/SNG2")
    for sptr in extra_sub_ptrs:
        stag, sr = _block_at(raw, sptr, (b"SONG", b"SNG2"), version=version, block_bounds=block_bounds, tracker=tracker)
        _consume_budget(budget, sr.size, "SONG/SNG2")
        sub = _parse_sng2(sr, total_channels) if stag == b"SNG2" else _parse_old_song(sr, total_channels, version=version)
        _consume_budget(budget, sub.n_channels * sub.n_orders * 16, "SONG/SNG2 orders")
        subsongs.append(sub)
    song.subsongs = subsongs  # type: ignore[assignment]
    song.current_subsong = 0

    _load_song_assets_and_patterns(
        song,
        subsongs,
        raw,
        version=version,
        budget=budget,
        tracker=tracker,
        inst_ptrs=inst_ptrs,
        wave_ptrs=wave_ptrs,
        smp_ptrs=smp_ptrs,
        pat_ptrs=pat_ptrs,
        block_bounds=block_bounds,
    )

    song.compat_flags_raw = _legacy_compat_to_cflg(version, compat1, ext_compat, more_compat)
    song.unknown_elements = []


_LEGACY_SINGLE_CHIP_OVERRIDES: dict[tuple[int, int], int] = {
    (0xA5, 13): 0x09,  # Neo Geo CD (YM2610 13ch)
    (0xA6, 16): 0x49,  # Neo Geo CD Extended (YM2610 16ch)
    (0x9B, 5): 0xA9,   # SegaPCM compat (5ch)
}

# Exact single-system u8 chip IDs recognized by official stable Furnace 0.6.8.3 (sysDef.cpp).
# Excludes multi-chip compound legacy IDs (0x02, 0x08, 0x42, 0x43, 0x46) and post-0.6.8.3 chips
# (0xC9, 0xD0, 0xD2, 0xDA, 0xDB, 0xDC, 0xDD, 0xDF, 0xE1, 0xE4, 0xE7, 0xE9).
_STABLE_INFO_CHIP_IDS: frozenset[int] = frozenset({
    0x01, 0x03, 0x04, 0x05, 0x06, 0x07, 0x09, 0x47, 0x49,
    0x80, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89, 0x8A, 0x8B, 0x8C, 0x8D, 0x8E, 0x8F,
    0x90, 0x91, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9A, 0x9B, 0x9C, 0x9D, 0x9E, 0x9F,
    0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7, 0xA8, 0xA9, 0xAA, 0xAB, 0xAC, 0xAD, 0xAE, 0xAF,
    0xB0, 0xB1, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6, 0xB7, 0xB8, 0xB9, 0xBA, 0xBB, 0xBC, 0xBD, 0xBE, 0xBF,
    0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE, 0xCF,
    0xD1, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDE,
    0xE0, 0xE2, 0xE3, 0xE5, 0xF0, 0xF1, 0xF5, 0xFC, 0xFD,
})


def _chip_to_legacy_u8(chip: FurnaceChip) -> int | None:
    """Return the stable Furnace 0.6.8.3 INFO u8 chip ID for ``chip``, or None if INF2 is required."""
    override = _LEGACY_SINGLE_CHIP_OVERRIDES.get((chip.chip_id, chip.channels))
    if override is not None:
        return override
    if chip.chip_id in _STABLE_INFO_CHIP_IDS and chip_channel_count(chip.chip_id) == chip.channels:
        return chip.chip_id
    return None


def _info_version_incompatibilities(
    song: FurnaceSong,
    subsongs: list[FurnaceSubsong],
    chips: list[FurnaceChip],
    *,
    target_ver: int,
    master_volume: float,
    compat1: bytes,
    ext_compat: bytes,
    more_compat: bytes,
) -> list[str]:
    """Return human-readable reasons why ``song`` cannot be represented losslessly at INFO ``target_ver``."""
    reasons: list[str] = []
    sub0 = subsongs[0]
    if target_ver < 51 and any(
        tr.name
        for sub in subsongs
        for _, _, tr in sub.iter_unique_tracks()
    ):
        reasons.append("pattern names require format_version >= 51")
    if target_ver < 59 and _f32(master_volume) != _f32(2.0):
        reasons.append(f"master_volume={master_volume} != 2.0 requires format_version >= 59")
    if target_ver < 95:
        if len(subsongs) > 1:
            reasons.append(f"multiple subsongs ({len(subsongs)}) require format_version >= 95")
        if sub0.name or sub0.comment:
            reasons.append("subsong name/comment requires format_version >= 95")
    if target_ver < 96 and any(s.virtual_tempo_num != 150 or s.virtual_tempo_den != 150 for s in subsongs):
        reasons.append("non-default virtual_tempo requires format_version >= 96")
    if target_ver < 103 and any(
        (song.system, song.category, song.title_jp, song.author_jp, song.system_jp, song.category_jp)
    ):
        reasons.append("system/category/JP metadata requires format_version >= 103")
    if target_ver < 115 and not song.auto_system:
        reasons.append("auto_system=False requires format_version >= 115")
    if target_ver < 119 and any(_parse_legacy_flags_u32(c.flags) is None for c in chips):
        reasons.append("text chip flags (FLAG blocks) require format_version >= 119")
    if target_ver < 127 and any(
        ins.legacy_raw is None or not ins.legacy_raw.can_passthrough or ins.legacy_raw.payload is None
        for ins in song.instruments
    ):
        reasons.append("INS2 instruments require format_version >= 127")
    if target_ver < 135:
        if song.patchbay:
            reasons.append("patchbay connections require format_version >= 135")
        if any(_f32(c.front_rear) != 0.0 for c in chips):
            reasons.append("chip front_rear panning requires format_version >= 135")
        for ci, c in enumerate(chips):
            q_vol = _f32(max(-128, min(127, round(c.volume * 64.0))) / 64.0)
            q_pan = _f32(max(-128, min(127, round(c.panning * 127.0))) / 127.0)
            if abs(q_vol - _f32(c.volume)) > 1e-6 or abs(q_pan - _f32(c.panning)) > 1e-6:
                reasons.append(f"chips[{ci}] float volume/panning requires format_version >= 135")
                break
    if target_ver < 136 and not song.auto_patchbay:
        reasons.append("auto_patchbay=False requires format_version >= 136")
    if target_ver < 139:
        if song.grooves:
            reasons.append("grooves require format_version >= 139")
        if any(len(s.speeds) > 2 for s in subsongs):
            reasons.append("speed patterns with > 2 entries require format_version >= 139")
    if target_ver < 156 and any(rb is not None for rb in song.asset_dirs_raw):
        reasons.append("asset directories (ADIR) require format_version >= 156")
    if target_ver < 200 and song.compat_flags_raw is not None:
        # Verify that no explicitly stored compatibility flag would be altered by target_ver's loader rules.
        reloaded_at_target = _legacy_compat_to_cflg(
            target_ver,
            compat1,
            ext_compat if target_ver >= 70 else None,
            more_compat if target_ver >= 138 else None,
        )
        reloaded_at_stable = _legacy_compat_to_cflg(
            STABLE_FUR_VERSION,
            compat1,
            ext_compat,
            more_compat,
        )
        if reloaded_at_target.payload != reloaded_at_stable.payload:
            reasons.append(f"compatibility flags cannot be represented losslessly at format_version={target_ver}")
    return reasons


def _parse_legacy_flags_u32(flags: str) -> int | None:
    """Parse ``legacyFlags=<int>`` text back into a 32-bit integer, or None if not a pure legacy flag."""
    stripped = flags.strip()
    if not stripped:
        return 0
    if stripped.startswith("legacyFlags=") and "\n" not in stripped:
        try:
            val = int(stripped[len("legacyFlags=") :].strip())
        except ValueError:
            return None
        if 0 <= val <= 0xFFFFFFFF:
            return val
    return None


def _write_old_song(sub: FurnaceSubsong, *, version: int) -> bytes:
    """Serialize a Furnace ``SONG`` block (used for subsongs 1..N-1 in ``INFO`` containers)."""
    n_rows = validate_format_int(sub.n_rows, min_value=1, max_value=256, name="Furnace pattern length")
    n_orders = validate_format_int(sub.n_orders, min_value=1, max_value=256, name="Furnace order length")
    if not (1 <= len(sub.speeds) <= 16):
        raise FormatError(f"Furnace speed pattern length must be 1..16, got {len(sub.speeds)}.")
    for s_idx, sv in enumerate(sub.speeds):
        validate_format_int(sv, min_value=1, max_value=255, name=f"Furnace speed[{s_idx}]")
    time_base = validate_format_int(sub.time_base, min_value=0, max_value=0xFF, name="Furnace time_base")
    tick_hz = _check_finite_float(sub.tick_hz, "tick_hz")
    if tick_hz < 0.001:
        raise FormatError(f"Furnace tick_hz must be >= 0.001, got {tick_hz!r}.")
    wire_tick_hz = _check_finite_float(sub.raw_tick_hz, "tick_hz")
    if wire_tick_hz < 0.001:
        raise FormatError(f"Furnace tick_hz must be >= 0.001, got {wire_tick_hz!r}.")
    vt_num = validate_format_int(sub.virtual_tempo_num, min_value=1, max_value=65535, name="Furnace virtual_tempo_num")
    vt_den = validate_format_int(sub.virtual_tempo_den, min_value=1, max_value=65535, name="Furnace virtual_tempo_den")
    if len(sub.effect_columns) != sub.n_channels:
        raise FormatError(
            f"Furnace effect_columns length ({len(sub.effect_columns)}) must match n_channels ({sub.n_channels})."
        )
    if len(sub.channel_enabled) != sub.n_channels:
        raise FormatError(
            f"Furnace channel_enabled length ({len(sub.channel_enabled)}) must match n_channels ({sub.n_channels})."
        )
    fx_cols = [
        validate_format_int(fc, min_value=1, max_value=8, name=f"Furnace effect_columns[{ch_idx}]")
        for ch_idx, fc in enumerate(sub.effect_columns)
    ]

    w = BinaryWriter()
    w.write_u8(time_base)
    w.write_u8(sub.speeds[0])
    w.write_u8(sub.speeds[1] if len(sub.speeds) >= 2 else sub.speeds[0])
    w.write_u8(validate_format_int(sub.arp_len, min_value=0, max_value=0xFF, name="Furnace arp_len"))
    w.write_f32le(wire_tick_hz)
    w.write_u16le(n_rows)
    w.write_u16le(n_orders)
    w.write_u8(validate_format_int(sub.highlight_a, min_value=0, max_value=0xFF, name="Furnace highlight_a"))
    w.write_u8(validate_format_int(sub.highlight_b, min_value=0, max_value=0xFF, name="Furnace highlight_b"))
    w.write_u16le(vt_num)
    w.write_u16le(vt_den)
    _write_fur_cstr(w, sub.name, "Subsong name")
    _write_fur_cstr(w, sub.comment, "Subsong comment")
    _write_orders_table(w, sub.orders)
    for col in fx_cols:
        w.write_u8(col)
    show_on = 3 if version >= 189 else 1
    for en in sub.channel_enabled:
        w.write_u8(show_on if en else 0)
    for c in (sub.channel_collapsed + [0] * sub.n_channels)[: sub.n_channels]:
        w.write_u8(validate_format_int(c, min_value=0, max_value=0xFF, name="Furnace channel_collapsed"))
    for nm in (sub.channel_names + [""] * sub.n_channels)[: sub.n_channels]:
        _write_fur_cstr(w, nm, "Channel name")
    for snm in (sub.channel_short_names + [""] * sub.n_channels)[: sub.n_channels]:
        _write_fur_cstr(w, snm, "Channel short name")
    if version >= 139:
        w.write_u8(len(sub.speeds))
        for i in range(16):
            w.write_u8(sub.speeds[i] if i < len(sub.speeds) else 6)
    return w.to_bytes()


def _serialize_furnace_info(
    song: FurnaceSong,
    subsongs: list[FurnaceSubsong],
    chips: list[FurnaceChip],
    legacy_chip_ids: list[int],
    *,
    out_version: int,
    tuning: float,
    master_volume: float,
    compat1: bytes,
    ext_compat: bytes,
    more_compat: bytes,
) -> bytes:
    """Serialize ``song`` to Furnace ``INFO`` format (compatible with stable Furnace 0.6.8.3)."""
    sub0 = subsongs[0]
    n_rows0 = validate_format_int(sub0.n_rows, min_value=1, max_value=256, name="Furnace pattern length")
    n_orders0 = validate_format_int(sub0.n_orders, min_value=1, max_value=256, name="Furnace order length")
    if not (1 <= len(sub0.speeds) <= 16):
        raise FormatError(f"Furnace speed pattern length must be 1..16, got {len(sub0.speeds)}.")
    for s_idx, sv in enumerate(sub0.speeds):
        validate_format_int(sv, min_value=1, max_value=255, name=f"Furnace speed[{s_idx}]")
    time_base0 = validate_format_int(sub0.time_base, min_value=0, max_value=0xFF, name="Furnace time_base")
    tick_hz0 = _check_finite_float(sub0.tick_hz, "tick_hz")
    if tick_hz0 < 0.001:
        raise FormatError(f"Furnace tick_hz must be >= 0.001, got {tick_hz0!r}.")
    wire_tick_hz0 = _check_finite_float(sub0.raw_tick_hz, "tick_hz")
    if wire_tick_hz0 < 0.001:
        raise FormatError(f"Furnace tick_hz must be >= 0.001, got {wire_tick_hz0!r}.")
    vt_num0 = validate_format_int(sub0.virtual_tempo_num, min_value=1, max_value=65535, name="Furnace virtual_tempo_num")
    vt_den0 = validate_format_int(sub0.virtual_tempo_den, min_value=1, max_value=65535, name="Furnace virtual_tempo_den")
    if len(sub0.effect_columns) != sub0.n_channels:
        raise FormatError(
            f"Furnace effect_columns length ({len(sub0.effect_columns)}) must match n_channels ({sub0.n_channels})."
        )
    if len(sub0.channel_enabled) != sub0.n_channels:
        raise FormatError(
            f"Furnace channel_enabled length ({len(sub0.channel_enabled)}) must match n_channels ({sub0.n_channels})."
        )
    fx_cols0 = [
        validate_format_int(fc, min_value=1, max_value=8, name=f"Furnace effect_columns[{ch_idx}]")
        for ch_idx, fc in enumerate(sub0.effect_columns)
    ]

    if len(song.grooves) > 255:
        raise FormatError(f"Furnace INFO supports at most 255 grooves, got {len(song.grooves)}.")
    for g_idx, g in enumerate(song.grooves):
        if not (1 <= len(g) <= 16):
            raise FormatError(f"Furnace groove[{g_idx}] length must be 1..16, got {len(g)}.")
        for v_idx, gv in enumerate(g):
            validate_format_int(gv, min_value=1, max_value=255, name=f"Furnace groove[{g_idx}][{v_idx}]")

    # Prepare blocks up front
    extra_song_blocks: list[bytes] = [_write_old_song(sub, version=out_version) for sub in subsongs[1:]]
    inst_blocks: list[tuple[bytes, bytes]] = [serialize_instrument_block(ins) for ins in song.instruments]
    wave_blocks: list[bytes] = [_write_wave(wt) for wt in song.wavetables]
    smp_blocks: list[bytes] = [_write_smp2(smp) for smp in song.samples]

    pat_blocks: list[tuple[bytes, bytes]] = []
    use_patn = out_version >= 157
    for s_idx, sub in enumerate(subsongs):
        for ch in range(sub.n_channels):
            fx_c = validate_format_int(
                sub.effect_columns[ch], min_value=1, max_value=8, name=f"Furnace effect_columns[{ch}]"
            )
            for pat_idx in sorted(sub.tracks[ch]):
                tr = sub.tracks[ch][pat_idx]
                if tr.n_rows > sub.n_rows:
                    raise FormatError(
                        f"Furnace track (subsong={s_idx}, channel={ch}, pattern={pat_idx}) has {tr.n_rows} rows, "
                        f"exceeding subsong n_rows={sub.n_rows}."
                    )
                if use_patn:
                    pat_blocks.append((b"PATN", _encode_patn(s_idx, ch, pat_idx, tr)))
                else:
                    pat_blocks.append(
                        (
                            b"PATR",
                            _encode_patr(
                                s_idx,
                                ch,
                                pat_idx,
                                tr,
                                n_rows=sub.n_rows,
                                effect_cols=fx_c,
                                version=out_version,
                            ),
                        )
                    )

    if len(inst_blocks) > 0xFFFF or len(wave_blocks) > 0xFFFF or len(smp_blocks) > 0xFFFF:
        raise FormatError("Furnace INFO asset count exceeds 65535.")

    w = BinaryWriter()
    # 32-byte header
    w.write_bytes(FURNACE_MAGIC)
    w.write_u16le(out_version)
    w.write_u16le(0)
    w.write_u32le(32)
    w.write_zeros(8)

    # INFO block
    w.write_bytes(b"INFO")
    info_size_pos = w.tell()
    w.write_u32le(0)
    info_body_start = w.tell()

    w.write_u8(time_base0)
    w.write_u8(sub0.speeds[0])
    w.write_u8(sub0.speeds[1] if len(sub0.speeds) >= 2 else sub0.speeds[0])
    w.write_u8(validate_format_int(sub0.arp_len, min_value=0, max_value=0xFF, name="Furnace arp_len"))
    w.write_f32le(wire_tick_hz0)
    w.write_u16le(n_rows0)
    w.write_u16le(n_orders0)
    w.write_u8(validate_format_int(sub0.highlight_a, min_value=0, max_value=0xFF, name="Furnace highlight_a"))
    w.write_u8(validate_format_int(sub0.highlight_b, min_value=0, max_value=0xFF, name="Furnace highlight_b"))
    w.write_u16le(len(inst_blocks))
    w.write_u16le(len(wave_blocks))
    w.write_u16le(len(smp_blocks))
    w.write_u32le(len(pat_blocks))

    # 32 chip IDs, legacy vols, legacy pans, flag pointers (or legacy flags for < 119)
    for i in range(32):
        w.write_u8(legacy_chip_ids[i] if i < len(legacy_chip_ids) else 0)
    for i in range(32):
        if i < len(chips):
            w.write_i8(max(-128, min(127, round(chips[i].volume * 64.0))))
        else:
            w.write_i8(64)
    for i in range(32):
        if i < len(chips):
            w.write_i8(max(-128, min(127, round(chips[i].panning * 127.0))))
        else:
            w.write_i8(0)

    flag_ptr_positions: list[tuple[int, str]] = []
    for i in range(32):
        if i < len(chips):
            if out_version >= 119:
                if chips[i].flags:
                    flag_ptr_positions.append((w.tell(), chips[i].flags))
                w.write_u32le(0)
            else:
                legacy_u32 = _parse_legacy_flags_u32(chips[i].flags)
                w.write_u32le(0 if legacy_u32 is None else legacy_u32)
        else:
            w.write_u32le(0)

    _write_fur_cstr(w, song.title, "Title")
    _write_fur_cstr(w, song.author, "Author")
    w.write_f32le(tuning)
    w.write_bytes(compat1)

    inst_ptr_pos: list[int] = []
    for _ in inst_blocks:
        inst_ptr_pos.append(w.tell())
        w.write_u32le(0)
    wave_ptr_pos: list[int] = []
    for _ in wave_blocks:
        wave_ptr_pos.append(w.tell())
        w.write_u32le(0)
    smp_ptr_pos: list[int] = []
    for _ in smp_blocks:
        smp_ptr_pos.append(w.tell())
        w.write_u32le(0)
    pat_ptr_pos: list[int] = []
    for _ in pat_blocks:
        pat_ptr_pos.append(w.tell())
        w.write_u32le(0)

    _write_orders_table(w, sub0.orders)
    for col in fx_cols0:
        w.write_u8(col)
    show_on = 3 if out_version >= 189 else 1
    for en in sub0.channel_enabled:
        w.write_u8(show_on if en else 0)
    for c in (sub0.channel_collapsed + [0] * sub0.n_channels)[: sub0.n_channels]:
        w.write_u8(validate_format_int(c, min_value=0, max_value=0xFF, name="Furnace channel_collapsed"))
    for nm in (sub0.channel_names + [""] * sub0.n_channels)[: sub0.n_channels]:
        _write_fur_cstr(w, nm, "Channel name")
    for snm in (sub0.channel_short_names + [""] * sub0.n_channels)[: sub0.n_channels]:
        _write_fur_cstr(w, snm, "Channel short name")
    _write_fur_cstr(w, song.comment, "Song comment")

    if out_version >= 59:
        w.write_f32le(master_volume)
    if out_version >= 70:
        w.write_bytes(ext_compat)
    extra_sub_ptr_pos: list[int] = []
    if out_version >= 95:
        w.write_u16le(vt_num0)
        w.write_u16le(vt_den0)
        _write_fur_cstr(w, sub0.name, "Subsong name")
        _write_fur_cstr(w, sub0.comment, "Subsong comment")
        w.write_u8(len(extra_song_blocks))
        w.write_zeros(3)
        for _ in extra_song_blocks:
            extra_sub_ptr_pos.append(w.tell())
            w.write_u32le(0)
    if out_version >= 103:
        _write_fur_cstr(w, song.system, "System")
        _write_fur_cstr(w, song.category, "Category")
        _write_fur_cstr(w, song.title_jp, "Title (JP)")
        _write_fur_cstr(w, song.author_jp, "Author (JP)")
        _write_fur_cstr(w, song.system_jp, "System (JP)")
        _write_fur_cstr(w, song.category_jp, "Category (JP)")
    if out_version >= 135:
        for chip in chips:
            w.write_f32le(chip.volume)
            w.write_f32le(chip.panning)
            w.write_f32le(chip.front_rear)
        w.write_u32le(len(song.patchbay))
        for conn in song.patchbay:
            w.write_u32le(validate_format_int(conn, min_value=0, max_value=0xFFFFFFFF, name="Furnace patchbay entry"))
        if out_version >= 136:
            w.write_u8(1 if song.auto_patchbay else 0)
    if out_version >= 138:
        w.write_bytes(more_compat)
    if out_version >= 139:
        w.write_u8(len(sub0.speeds))
        for i in range(16):
            w.write_u8(sub0.speeds[i] if i < len(sub0.speeds) else 6)
        w.write_u8(len(song.grooves))
        for g in song.grooves:
            w.write_u8(len(g))
            for i in range(16):
                w.write_u8(g[i] if i < len(g) else 6)

    adir_ptr_pos: list[int] = []
    if out_version >= 156:
        for _ in range(3):
            adir_ptr_pos.append(w.tell())
            w.write_u32le(0)

    w.patch_u32le(info_size_pos, w.tell() - info_body_start)

    # Emit blocks in Furnace's canonical order and patch offsets
    for pos, payload in zip(extra_sub_ptr_pos, extra_song_blocks, strict=True):
        w.patch_u32le(pos, w.tell())
        w.write_bytes(b"SONG")
        w.write_u32le(len(payload))
        w.write_bytes(payload)

    for pos, flag_text in flag_ptr_positions:
        fw = BinaryWriter()
        _write_fur_cstr(fw, flag_text, "Chip flags")
        f_payload = fw.to_bytes()
        w.patch_u32le(pos, w.tell())
        w.write_bytes(b"FLAG")
        w.write_u32le(len(f_payload))
        w.write_bytes(f_payload)

    if out_version >= 156:
        # Official Furnace 0.6.8.3 unconditionally seeks to assetDirPtr[0..2] and requires valid >=4-byte ADIR blocks.
        for idx, pos in enumerate(adir_ptr_pos):
            rb = song.asset_dirs_raw[idx] if idx < len(song.asset_dirs_raw) else None
            if rb is not None and rb.tag == b"ADIR" and rb.can_passthrough and rb.payload is not None and len(rb.payload) >= 4:
                adir_payload = rb.payload
            else:
                adir_payload = b"\x00\x00\x00\x00"  # empty ADIR (0 directories)
            w.patch_u32le(pos, w.tell())
            w.write_bytes(b"ADIR")
            w.write_u32le(len(adir_payload))
            w.write_bytes(adir_payload)

    for pos, (tag, payload) in zip(inst_ptr_pos, inst_blocks, strict=True):
        w.patch_u32le(pos, w.tell())
        w.write_bytes(tag)
        w.write_u32le(len(payload))
        w.write_bytes(payload)

    for pos, payload in zip(wave_ptr_pos, wave_blocks, strict=True):
        w.patch_u32le(pos, w.tell())
        w.write_bytes(b"WAVE")
        w.write_u32le(len(payload))
        w.write_bytes(payload)

    for pos, payload in zip(smp_ptr_pos, smp_blocks, strict=True):
        w.patch_u32le(pos, w.tell())
        w.write_bytes(b"SMP2")
        w.write_u32le(len(payload))
        w.write_bytes(payload)

    for pos, (tag, payload) in zip(pat_ptr_pos, pat_blocks, strict=True):
        w.patch_u32le(pos, w.tell())
        w.write_bytes(tag)
        w.write_u32le(len(payload))
        w.write_bytes(payload)

    uncompressed = w.to_bytes()
    return zlib.compress(uncompressed) if song.compressed else uncompressed


def _serialize_furnace_inf2(
    song: FurnaceSong,
    subsongs: list[FurnaceSubsong],
    chips: list[FurnaceChip],
    *,
    out_version: int,
    total_channels: int,
    tuning: float,
    master_volume: float,
) -> bytes:
    """Serialize ``song`` to Furnace ``INF2`` format (format_version >= 241)."""
    w = BinaryWriter()
    # 32-byte header
    w.write_bytes(FURNACE_MAGIC)
    w.write_u16le(out_version)
    w.write_u16le(0)
    w.write_u32le(32)  # INF2 starts immediately at byte 32
    w.write_zeros(8)

    # Build ordered element groups: (el_type, list[(tag, payload) | None])
    element_groups: list[tuple[int, list[tuple[bytes, bytes] | None]]] = []

    element_groups.append((0x01, [(b"SNG2", _write_sng2(sub)) for sub in subsongs]))

    flag_blocks: list[tuple[bytes, bytes] | None] = []
    for chip in chips:
        fw = BinaryWriter()
        _write_fur_cstr(fw, chip.flags, "Chip flags")
        flag_blocks.append((b"FLAG", fw.to_bytes()))
    element_groups.append((0x02, flag_blocks))

    adi_blocks: list[tuple[bytes, bytes] | None] = [
        (rb.tag, rb.payload) if (rb is not None and rb.can_passthrough and rb.payload is not None) else None
        for rb in song.asset_dirs_raw
    ]
    if any(item is not None for item in adi_blocks):
        element_groups.append((0x03, adi_blocks))

    if song.instruments:
        element_groups.append((0x04, [serialize_instrument_block(ins) for ins in song.instruments]))

    if song.wavetables:
        element_groups.append((0x05, [(b"WAVE", _write_wave(wt)) for wt in song.wavetables]))

    if song.samples:
        element_groups.append((0x06, [(b"SMP2", _write_smp2(smp)) for smp in song.samples]))

    pat_blocks: list[tuple[bytes, bytes] | None] = []
    for s_idx, sub in enumerate(subsongs):
        for ch in range(sub.n_channels):
            for pat_idx in sorted(sub.tracks[ch]):
                tr = sub.tracks[ch][pat_idx]
                if tr.n_rows > sub.n_rows:
                    raise FormatError(
                        f"Furnace track (subsong={s_idx}, channel={ch}, pattern={pat_idx}) has {tr.n_rows} rows, "
                        f"exceeding subsong n_rows={sub.n_rows}."
                    )
                pat_blocks.append((b"PATN", _encode_patn(s_idx, ch, pat_idx, tr)))
    if pat_blocks:
        element_groups.append((0x07, pat_blocks))

    if song.compat_flags_raw is not None and song.compat_flags_raw.can_passthrough and song.compat_flags_raw.payload is not None:
        element_groups.append((0x08, [(b"CFLG", song.compat_flags_raw.payload)]))

    if song.comment:
        cw = BinaryWriter()
        _write_fur_cstr(cw, song.comment, "Song comment")
        element_groups.append((0x09, [(b"CMNT", cw.to_bytes())]))

    if song.grooves:
        if len(song.grooves) > 256:
            raise FormatError(f"Furnace supports at most 256 grooves, got {len(song.grooves)}.")
        g_blocks: list[tuple[bytes, bytes] | None] = []
        for g_idx, g in enumerate(song.grooves):
            if not (1 <= len(g) <= 16):
                raise FormatError(f"Furnace groove[{g_idx}] length must be 1..16, got {len(g)}.")
            for v_idx, gv in enumerate(g):
                if isinstance(gv, bool) or not isinstance(gv, int) or not (1 <= gv <= 65535):
                    raise FormatError(
                        f"Furnace groove[{g_idx}][{v_idx}] must be an int in 1..65535, got {gv!r}."
                    )
            gw = BinaryWriter()
            gw.write_u8(len(g))
            for i in range(16):
                gw.write_u16le(g[i] if i < len(g) else 6)
            g_blocks.append((b"GROV", gw.to_bytes()))
        element_groups.append((0x0A, g_blocks))

    for el_type, raw_blocks in song.unknown_elements:
        kept: list[tuple[bytes, bytes] | None] = [
            (rb.tag, rb.payload) for rb in raw_blocks if rb.can_passthrough and rb.payload is not None
        ]
        if kept:
            element_groups.append((el_type, kept))

    # Write INF2 header
    w.write_bytes(b"INF2")
    inf2_size_pos = w.tell()
    w.write_u32le(0)
    inf2_body_start = w.tell()

    _write_fur_cstr(w, song.title, "Title")
    _write_fur_cstr(w, song.author, "Author")
    _write_fur_cstr(w, song.system, "System")
    _write_fur_cstr(w, song.category, "Category")
    _write_fur_cstr(w, song.title_jp, "Title (JP)")
    _write_fur_cstr(w, song.author_jp, "Author (JP)")
    _write_fur_cstr(w, song.system_jp, "System (JP)")
    _write_fur_cstr(w, song.category_jp, "Category (JP)")
    w.write_f32le(tuning)
    w.write_u8(1 if song.auto_system else 0)

    w.write_f32le(master_volume)
    w.write_u16le(total_channels)
    w.write_u16le(len(chips))
    for ci, chip in enumerate(chips):
        w.write_u16le(validate_format_int(chip.chip_id, min_value=0, max_value=0xFFFF, name=f"chips[{ci}].chip_id"))
        w.write_u16le(validate_format_int(chip.channels, min_value=0, max_value=0xFFFF, name=f"chips[{ci}].channels"))
        w.write_f32le(chip.volume)
        w.write_f32le(chip.panning)
        w.write_f32le(chip.front_rear)

    w.write_u32le(len(song.patchbay))
    for conn in song.patchbay:
        w.write_u32le(validate_format_int(conn, min_value=0, max_value=0xFFFFFFFF, name="Furnace patchbay entry"))
    w.write_u8(1 if song.auto_patchbay else 0)

    ptr_patch_offsets: list[tuple[int, bytes, bytes]] = []
    for el_type, items in element_groups:
        w.write_u8(validate_format_int(el_type, min_value=0, max_value=0xFF, name="Furnace element type"))
        w.write_u32le(len(items))
        for item in items:
            if item is None:
                w.write_u32le(0)
            else:
                tag, payload = item
                ptr_patch_offsets.append((w.tell(), tag, payload))
                w.write_u32le(0)
    w.write_u8(0)  # end of element list

    w.patch_u32le(inf2_size_pos, w.tell() - inf2_body_start)

    # Emit every element block and patch its pointer in INF2
    for ptr_off, tag, payload in ptr_patch_offsets:
        w.patch_u32le(ptr_off, w.tell())
        w.write_bytes(tag)
        w.write_u32le(len(payload))
        w.write_bytes(payload)

    uncompressed = w.to_bytes()
    return zlib.compress(uncompressed) if song.compressed else uncompressed


def serialize_furnace(song: FurnaceSong, *, format_version: int | None = None) -> bytes:
    """Serialize ``song`` to Furnace ``.fur`` binary format (zlib-compressed when ``song.compressed``).

    Defaults to stable Furnace 0.6.8.3 ``INFO`` (v232) whenever all song data fits losslessly,
    preserving legacy ``< 127`` versions when legacy ``INST`` blocks are present and automatically
    upgrading to ``INF2`` (v245/v246/v248) only when ``INF2``-only features are used or when
    ``format_version >= 241`` is explicitly requested.
    """
    if not (1 <= len(song.subsongs) <= 256):
        raise FormatError(f"Furnace supports 1..256 subsongs, got {len(song.subsongs)}.")

    subsongs: list[FurnaceSubsong] = [
        s if isinstance(s, FurnaceSubsong) else FurnaceSubsong(
            s.n_channels,
            n_rows=s.n_rows,
            name=s.name,
            comment=s.comment,
            orders=s.orders,
            tracks=s.tracks,
            effect_columns=s.effect_columns,
            tick_hz=s.tick_hz,
            speeds=s.speeds,
            highlight_a=s.highlight_a,
            highlight_b=s.highlight_b,
            channel_names=s.channel_names,
            channel_enabled=s.channel_enabled,
        )
        for s in song.subsongs
    ]

    total_channels = subsongs[0].n_channels
    if not (1 <= total_channels <= 255):
        raise FormatError(f"Furnace channel count must be 1..255, got {total_channels}.")
    for sub in subsongs:
        if sub.n_channels != total_channels:
            raise FormatError(f"All Furnace subsongs must have {total_channels} channels, got {sub.n_channels}.")

    tuning = _check_finite_float(song.tuning, "tuning")
    master_volume = _check_finite_float(song.master_volume, "master_volume")
    chips = song.chips if song.chips else [FurnaceChip(chip_id=0x06, channels=total_channels)]
    chip_channels_total = 0
    for ci, chip in enumerate(chips):
        validate_format_int(chip.chip_id, min_value=0, max_value=0xFFFF, name=f"chips[{ci}].chip_id")
        ch_cnt = validate_format_int(chip.channels, min_value=0, max_value=0xFFFF, name=f"chips[{ci}].channels")
        chip_channels_total += ch_cnt
        _check_finite_float(chip.volume, f"chips[{ci}].volume")
        _check_finite_float(chip.panning, f"chips[{ci}].panning")
        _check_finite_float(chip.front_rear, f"chips[{ci}].front_rear")
    if chip_channels_total != total_channels:
        raise FormatError(
            f"Furnace chip channel sum ({chip_channels_total}) does not match subsong channel count ({total_channels})."
        )

    needs_v248 = any(
        cell.note.startswith("FREQ:")
        for sub in subsongs
        for _, _, tr in sub.iter_unique_tracks()
        for _, cell in tr.iter_nonempty()
    )
    needs_v246 = any(
        (
            isinstance(ins.sample_map, SampleMapFeature)
            and isinstance(ins.sample_map.flags, int)
            and not isinstance(ins.sample_map.flags, bool)
            and (ins.sample_map.flags & 1)
            and isinstance(ins.sample_map.sample_map, (list, tuple))
            and len(ins.sample_map.sample_map) > 120
        )
        or (
            isinstance(ins.nes_dpcm, NESFeature)
            and ins.nes_dpcm.use_sample_map
            and isinstance(ins.nes_dpcm.dpcm_map, (list, tuple))
            and len(ins.nes_dpcm.dpcm_map) > 120
        )
        for ins in song.instruments
    )

    compat1, ext_compat, more_compat, has_unknown_cflg = _cflg_to_legacy_compat(
        song.compat_flags_raw,
        auto_system=song.auto_system,
    )

    legacy_chip_ids: list[int] | None = None
    if len(chips) <= 32:
        mapped: list[int] = []
        for chip in chips:
            lid = _chip_to_legacy_u8(chip)
            if lid is None:
                mapped = []
                break
            mapped.append(lid)
        if len(mapped) == len(chips):
            legacy_chip_ids = mapped

    has_unknown_elements = any(
        rb.can_passthrough and rb.payload is not None
        for _, raw_blocks in song.unknown_elements
        for rb in raw_blocks
    )
    has_adi2_or_extra_dirs = (
        len(song.asset_dirs_raw) > 3
        or any(
            rb is not None and rb.tag != b"ADIR" and rb.can_passthrough and rb.payload is not None
            for rb in song.asset_dirs_raw
        )
    )
    has_u16_speeds = any(
        isinstance(sv, int) and not isinstance(sv, bool) and sv > 255
        for sub in subsongs
        for sv in sub.speeds
    )
    has_u16_grooves = len(song.grooves) > 255 or any(
        isinstance(gv, int) and not isinstance(gv, bool) and gv > 255
        for g in song.grooves
        for gv in g
    )
    has_inf2_subsong_fields = any(
        sub.effect_divider != 1 or any(c != 0 for c in sub.channel_colors)
        for sub in subsongs
    )
    too_many_info_assets = (
        len(song.instruments) > 256 or len(song.wavetables) > 256 or len(song.samples) > 256
    )

    needs_inf2 = (
        needs_v248
        or needs_v246
        or legacy_chip_ids is None
        or has_unknown_cflg
        or has_unknown_elements
        or has_adi2_or_extra_dirs
        or has_u16_speeds
        or has_u16_grooves
        or has_inf2_subsong_fields
        or too_many_info_assets
    )

    if format_version is not None:
        req_ver = validate_format_int(format_version, min_value=37, max_value=0xFFFF, name="format_version")
        if req_ver >= 241:
            out_ver = max(req_ver, 248 if needs_v248 else (246 if needs_v246 else req_ver))
            return _serialize_furnace_inf2(
                song,
                subsongs,
                chips,
                out_version=out_ver,
                total_channels=total_channels,
                tuning=tuning,
                master_volume=master_volume,
            )
        if needs_inf2 or legacy_chip_ids is None:
            raise FormatError(
                f"Furnace format_version={req_ver} (INFO) cannot represent INF2-only features in this song "
                "(e.g. FREQ: notes, 180-note sample maps, >32 chips, non-0.6.8.3 or custom chip IDs, "
                "speeds/grooves > 255, effect_divider != 1, channel colors, ADI2, or unknown/out-of-range CFLG/elements)."
            )
        incompat = _info_version_incompatibilities(
            song,
            subsongs,
            chips,
            target_ver=req_ver,
            master_volume=master_volume,
            compat1=compat1,
            ext_compat=ext_compat,
            more_compat=more_compat,
        )
        if incompat:
            raise FormatError(
                f"Furnace format_version={req_ver} cannot represent this song losslessly: {'; '.join(incompat)}."
            )
        return _serialize_furnace_info(
            song,
            subsongs,
            chips,
            legacy_chip_ids,
            out_version=req_ver,
            tuning=tuning,
            master_volume=master_volume,
            compat1=compat1,
            ext_compat=ext_compat,
            more_compat=more_compat,
        )

    if needs_inf2 or legacy_chip_ids is None:
        out_ver = 248 if needs_v248 else (246 if needs_v246 else INF2_FUR_VERSION)
        return _serialize_furnace_inf2(
            song,
            subsongs,
            chips,
            out_version=out_ver,
            total_channels=total_channels,
            tuning=tuning,
            master_volume=master_volume,
        )

    # Preserve loaded INFO format_version (37..238) whenever all current song features fit losslessly,
    # because Furnace 0.6.8.3 gates legacy playback/synthesis behaviors on header.format_version.
    # If an edit adds a newer feature to a legacy song, bump to the minimum compatible milestone version
    # (e.g., <119 + system edit -> v103, keeping legacyFlags=<u32> intact instead of jumping past v119).
    # Fresh songs (default 232) and songs downgraded from INF2 (>= 241) use STABLE_FUR_VERSION (232).
    out_info_ver = STABLE_FUR_VERSION
    if 37 <= song.format_version <= 238:
        candidates = [song.format_version] + [
            v
            for v in (51, 59, 70, 95, 96, 103, 115, 119, 127, 135, 136, 138, 139, 156, STABLE_FUR_VERSION)
            if v > song.format_version
        ]
        for cand in candidates:
            incompat = _info_version_incompatibilities(
                song,
                subsongs,
                chips,
                target_ver=cand,
                master_volume=master_volume,
                compat1=compat1,
                ext_compat=ext_compat,
                more_compat=more_compat,
            )
            if not incompat:
                out_info_ver = cand
                break

    return _serialize_furnace_info(
        song,
        subsongs,
        chips,
        legacy_chip_ids,
        out_version=out_info_ver,
        tuning=tuning,
        master_volume=master_volume,
        compat1=compat1,
        ext_compat=ext_compat,
        more_compat=more_compat,
    )


def _load_song_assets_and_patterns(
    song: FurnaceSong,
    subsongs: list[FurnaceSubsong],
    raw: bytes,
    *,
    version: int,
    budget: list[int],
    tracker: _BlockRangeTracker | None = None,
    inst_ptrs: list[int],
    wave_ptrs: list[int],
    smp_ptrs: list[int],
    pat_ptrs: list[int],
    block_bounds: list[int] | None = None,
) -> None:
    """Shared asset and pattern block loader for ``INF2`` and legacy ``INFO`` containers."""
    if len(inst_ptrs) > _MAX_FUR_INSTRUMENTS:
        raise FormatError(f"Furnace instrument count {len(inst_ptrs)} exceeds maximum ({_MAX_FUR_INSTRUMENTS}).")
    if len(wave_ptrs) > _MAX_FUR_WAVETABLES:
        raise FormatError(f"Furnace wavetable count {len(wave_ptrs)} exceeds maximum ({_MAX_FUR_WAVETABLES}).")
    if len(smp_ptrs) > _MAX_FUR_SAMPLES:
        raise FormatError(f"Furnace sample count {len(smp_ptrs)} exceeds maximum ({_MAX_FUR_SAMPLES}).")
    if len(pat_ptrs) > _MAX_FUR_PATTERNS:
        raise FormatError(f"Furnace pattern count {len(pat_ptrs)} exceeds maximum ({_MAX_FUR_PATTERNS}).")
    _check_unique_ptrs(inst_ptrs, "INS2/INST")
    _check_unique_ptrs(wave_ptrs, "WAVE")
    _check_unique_ptrs(smp_ptrs, "SMP2/SMPL")
    _check_unique_ptrs(pat_ptrs, "PATN/PATR")
    instruments: list[FurnaceInstrument] = []
    for ptr in inst_ptrs:
        tag, ir = _block_at(raw, ptr, (b"INS2", b"INST"), version=version, block_bounds=block_bounds, tracker=tracker)
        _consume_budget(budget, ir.size, "INS2/INST")
        instruments.append(parse_ins2_block(ir, budget=budget) if tag == b"INS2" else parse_legacy_inst_block(ir))
    song.instruments = instruments

    waves: list[FurnaceWavetable] = []
    for ptr in wave_ptrs:
        _, wr = _block_at(raw, ptr, (b"WAVE",), version=version, block_bounds=block_bounds, tracker=tracker)
        _consume_budget(budget, wr.size, "WAVE")
        waves.append(_parse_wave(wr))
    song.wavetables = waves

    samples: list[FurnaceSample] = []
    for ptr in smp_ptrs:
        tag, smr = _block_at(raw, ptr, (b"SMP2", b"SMPL"), version=version, block_bounds=block_bounds, tracker=tracker)
        _consume_budget(budget, smr.size, "SMP2/SMPL")
        smp = _parse_smp2(smr) if tag == b"SMP2" else _parse_smpl(smr, version=version)
        _consume_budget(budget, max(smp.declared_length, len(smp._raw_payload or b"")) + 1024, "SMP2/SMPL decoded")
        samples.append(smp)
    song.samples = samples

    fx_lookup = [s.effect_columns for s in subsongs]
    for ptr in pat_ptrs:
        tag, pr = _block_at(raw, ptr, (b"PATN", b"PATR"), version=version, block_bounds=block_bounds, tracker=tracker)
        _consume_budget(budget, pr.size, "PATN/PATR")
        if tag == b"PATN":
            sub_peek = pr.peek_bytes(1)[0]
            nr = subsongs[sub_peek].n_rows if 0 <= sub_peek < len(subsongs) else subsongs[0].n_rows
            s_idx, ch, pat_idx, track = _decode_patn(pr, version=version, n_rows=nr, budget=budget)
        else:
            hdr6 = pr.peek_bytes(6)
            sub_peek = struct.unpack_from("<H", hdr6, 4)[0] if version >= 95 else 0
            nr = subsongs[sub_peek].n_rows if 0 <= sub_peek < len(subsongs) else subsongs[0].n_rows
            s_idx, ch, pat_idx, track = _decode_patr(
                pr, version=version, n_rows=nr, effect_cols_lookup=fx_lookup, budget=budget
            )
        if 0 <= s_idx < len(subsongs) and 0 <= ch < subsongs[s_idx].n_channels:
            subsongs[s_idx].tracks[ch][pat_idx] = track
