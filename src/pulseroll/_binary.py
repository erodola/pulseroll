"""Bounds-checked binary reader/writer, guarded decompression, OOM caps, and raw-block cache."""

from __future__ import annotations

import functools
import struct
import zlib
from dataclasses import dataclass
from typing import Any

from ._validation import encode_text_once, validate_int
from .errors import FormatError, TruncatedDataError

__all__: list[str] = []

DEFAULT_MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024  # 64 MiB default safety cap
_MAX_ZLIB_PEEK_INPUT_BYTES = 64 * 1024             # bounded input slice for header peeking
_DEFAULT_MAX_PADDED_FRAMES = 0x40000               # cap on zero-padded truncated sample lengths


@functools.lru_cache(maxsize=64)
def _compiled_struct(fmt: str) -> struct.Struct:
    return struct.Struct(fmt)


_U16LE = struct.Struct("<H")
_U16BE = struct.Struct(">H")
_I16LE = struct.Struct("<h")
_I16BE = struct.Struct(">h")
_U32LE = struct.Struct("<I")
_U32BE = struct.Struct(">I")
_I32LE = struct.Struct("<i")
_I32BE = struct.Struct(">i")
_U64LE = struct.Struct("<Q")
_F32LE = struct.Struct("<f")
_F64LE = struct.Struct("<d")


class BinaryReader:
    """Zero-copy, bounds-checked cursor over a binary buffer or chunk sub-slice.

    All read methods raise :class:`~pulseroll.errors.TruncatedDataError` on
    out-of-bounds access rather than raw ``struct.error`` or ``IndexError``.
    """

    __slots__ = ("_view", "_base", "_end", "_pos")

    def __init__(
        self,
        data: bytes | bytearray | memoryview,
        *,
        offset: int = 0,
        end: int | None = None,
    ) -> None:
        view = memoryview(data)
        if not view.c_contiguous:
            view = memoryview(view.tobytes())
        if view.format != "B" or view.ndim != 1:
            view = view.cast("B")
        total = len(view)
        start = validate_int(offset, min_value=0, name="offset")
        stop = total if end is None else validate_int(end, min_value=0, name="end")
        if start > total or stop > total or start > stop:
            raise TruncatedDataError(
                f"Invalid reader bounds [{start}:{stop}] for buffer of {total} bytes."
            )
        self._view = view
        self._base = start
        self._end = stop
        self._pos = start

    @property
    def pos(self) -> int:
        """Current cursor offset relative to the start of this reader."""
        return self._pos - self._base

    @property
    def size(self) -> int:
        """Total byte length of this reader's bounded view."""
        return self._end - self._base

    @property
    def remaining(self) -> int:
        """Number of unread bytes remaining."""
        return self._end - self._pos

    @property
    def eof(self) -> bool:
        """Return True if the cursor is at the end of this reader."""
        return self._pos >= self._end

    def tell(self) -> int:
        """Return the current relative byte offset."""
        return self._pos - self._base

    def seek(self, offset: int) -> None:
        """Move the cursor to relative byte ``offset`` within ``0..size``."""
        target = validate_int(offset, name="offset")
        if target < 0 or target > self.size:
            raise TruncatedDataError(
                f"Seek offset {target} is outside valid range 0..{self.size}."
            )
        self._pos = self._base + target

    def skip(self, count: int) -> None:
        """Advance the cursor forward by ``count`` bytes."""
        n = validate_int(count, name="count")
        if n < 0 or self._pos + n > self._end:
            raise TruncatedDataError(
                f"Cannot skip {n} bytes at offset {self.pos} ({self.remaining} bytes remaining)."
            )
        self._pos += n

    def _require(self, count: int, what: str = "data") -> int:
        if count < 0 or self._pos + count > self._end:
            raise TruncatedDataError(
                f"Unexpected EOF reading {what}: needed {count} bytes at offset {self.pos}, "
                f"only {self.remaining} remaining."
            )
        start = self._pos
        self._pos = start + count
        return start

    def read_u8(self) -> int:
        start = self._require(1, "u8")
        return self._view[start]

    def read_i8(self) -> int:
        start = self._require(1, "i8")
        val = self._view[start]
        return val - 256 if val >= 128 else val

    def read_u16le(self) -> int:
        start = self._require(2, "u16le")
        return int(_U16LE.unpack_from(self._view, start)[0])

    def read_u16be(self) -> int:
        start = self._require(2, "u16be")
        return int(_U16BE.unpack_from(self._view, start)[0])

    def read_i16le(self) -> int:
        start = self._require(2, "i16le")
        return int(_I16LE.unpack_from(self._view, start)[0])

    def read_i16be(self) -> int:
        start = self._require(2, "i16be")
        return int(_I16BE.unpack_from(self._view, start)[0])

    def read_u32le(self) -> int:
        start = self._require(4, "u32le")
        return int(_U32LE.unpack_from(self._view, start)[0])

    def read_u32be(self) -> int:
        start = self._require(4, "u32be")
        return int(_U32BE.unpack_from(self._view, start)[0])

    def read_i32le(self) -> int:
        start = self._require(4, "i32le")
        return int(_I32LE.unpack_from(self._view, start)[0])

    def read_i32be(self) -> int:
        start = self._require(4, "i32be")
        return int(_I32BE.unpack_from(self._view, start)[0])

    def read_u64le(self) -> int:
        start = self._require(8, "u64le")
        return int(_U64LE.unpack_from(self._view, start)[0])

    def read_f32le(self) -> float:
        start = self._require(4, "f32le")
        return float(_F32LE.unpack_from(self._view, start)[0])

    def read_f64le(self) -> float:
        start = self._require(8, "f64le")
        return float(_F64LE.unpack_from(self._view, start)[0])

    def read_struct(self, fmt: str) -> tuple[Any, ...]:
        compiled = _compiled_struct(fmt)
        start = self._require(compiled.size, f"struct({fmt!r})")
        return compiled.unpack_from(self._view, start)

    def read_bytes(self, count: int) -> bytes:
        n = validate_int(count, name="count")
        start = self._require(n, f"{n} bytes")
        return bytes(self._view[start : start + n])

    def read_memoryview(self, count: int) -> memoryview:
        n = validate_int(count, name="count")
        start = self._require(n, f"{n} bytes")
        return self._view[start : start + n]

    def peek_bytes(self, count: int) -> bytes:
        n = validate_int(count, name="count")
        if n < 0 or self._pos + n > self._end:
            raise TruncatedDataError(
                f"Cannot peek {n} bytes at offset {self.pos} ({self.remaining} bytes remaining)."
            )
        return bytes(self._view[self._pos : self._pos + n])

    def slice_remaining(self) -> bytes:
        """Read and return all remaining bytes, advancing the cursor to EOF."""
        start = self._pos
        self._pos = self._end
        return bytes(self._view[start : self._end])

    def read_cstr(
        self,
        *,
        max_len: int | None = None,
        encoding: str = "utf-8",
        errors: str = "replace",
    ) -> str:
        """Read a NUL-terminated string within reader bounds and optional ``max_len`` cap."""
        if max_len is not None:
            max_len = validate_int(max_len, min_value=0, name="max_len")
        start = self._pos
        search_end = self._end if max_len is None else min(self._end, start + max_len + 1)
        idx = -1
        for pos in range(start, search_end):
            if self._view[pos] == 0:
                idx = pos
                break
        if idx < 0:
            if max_len is not None and start + max_len + 1 <= self._end:
                raise FormatError(
                    f"NUL-terminated string at offset {self.pos} exceeded max_len={max_len}."
                )
            raise TruncatedDataError(
                f"Unterminated NUL-terminated string at offset {self.pos} (reached EOF)."
            )
        raw = bytes(self._view[start:idx])
        self._pos = idx + 1
        return raw.decode(encoding, errors=errors)

    def read_fixed_str(
        self,
        length: int,
        *,
        encoding: str = "latin-1",
        errors: str = "replace",
        strip_nul: bool = True,
    ) -> str:
        """Read a fixed-width encoded string field, optionally stopping at the first NUL byte."""
        raw = self.read_bytes(length)
        if strip_nul:
            nul = raw.find(b"\x00")
            if nul >= 0:
                raw = raw[:nul]
        return raw.decode(encoding, errors=errors)

    def subreader(self, length: int) -> BinaryReader:
        """Advance by ``length`` bytes and return a zero-copy bounded :class:`BinaryReader`."""
        n = validate_int(length, name="length")
        start = self._require(n, f"sub-block of {n} bytes")
        return BinaryReader(self._view, offset=start, end=start + n)


class BinaryWriter:
    """Structured binary writer backed by a ``bytearray`` with forward-offset patching."""

    __slots__ = ("_buf",)

    def __init__(self) -> None:
        self._buf = bytearray()

    @property
    def pos(self) -> int:
        return len(self._buf)

    def __len__(self) -> int:
        return len(self._buf)

    def tell(self) -> int:
        return len(self._buf)

    def write_u8(self, value: int) -> None:
        self._buf.append(validate_int(value, min_value=0, max_value=0xFF, name="u8"))

    def write_i8(self, value: int) -> None:
        val = validate_int(value, min_value=-128, max_value=127, name="i8")
        self._buf.append(val & 0xFF)

    def write_u16le(self, value: int) -> None:
        self._buf.extend(_U16LE.pack(validate_int(value, min_value=0, max_value=0xFFFF, name="u16le")))

    def write_u16be(self, value: int) -> None:
        self._buf.extend(_U16BE.pack(validate_int(value, min_value=0, max_value=0xFFFF, name="u16be")))

    def write_i16le(self, value: int) -> None:
        self._buf.extend(_I16LE.pack(validate_int(value, min_value=-0x8000, max_value=0x7FFF, name="i16le")))

    def write_i16be(self, value: int) -> None:
        self._buf.extend(_I16BE.pack(validate_int(value, min_value=-0x8000, max_value=0x7FFF, name="i16be")))

    def write_u32le(self, value: int) -> None:
        self._buf.extend(_U32LE.pack(validate_int(value, min_value=0, max_value=0xFFFFFFFF, name="u32le")))

    def write_u32be(self, value: int) -> None:
        self._buf.extend(_U32BE.pack(validate_int(value, min_value=0, max_value=0xFFFFFFFF, name="u32be")))

    def write_i32le(self, value: int) -> None:
        self._buf.extend(_I32LE.pack(validate_int(value, min_value=-0x80000000, max_value=0x7FFFFFFF, name="i32le")))

    def write_i32be(self, value: int) -> None:
        self._buf.extend(_I32BE.pack(validate_int(value, min_value=-0x80000000, max_value=0x7FFFFFFF, name="i32be")))

    def write_u64le(self, value: int) -> None:
        self._buf.extend(_U64LE.pack(validate_int(value, min_value=0, max_value=0xFFFFFFFFFFFFFFFF, name="u64le")))

    def write_f32le(self, value: float) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"Expected float or int for f32le, got {type(value).__name__}.")
        try:
            packed = _F32LE.pack(float(value))
        except OverflowError as exc:
            raise ValueError(f"Float {value!r} out of 32-bit IEEE-754 range.") from exc
        self._buf.extend(packed)

    def write_f64le(self, value: float) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"Expected float or int for f64le, got {type(value).__name__}.")
        try:
            packed = _F64LE.pack(float(value))
        except OverflowError as exc:
            raise ValueError(f"Float {value!r} out of 64-bit IEEE-754 range.") from exc
        self._buf.extend(packed)

    def write_struct(self, fmt: str, *values: Any) -> None:
        self._buf.extend(_compiled_struct(fmt).pack(*values))

    def write_bytes(self, data: bytes | bytearray | memoryview) -> None:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(f"Expected bytes-like object, got {type(data).__name__}.")
        self._buf.extend(data)

    def write_zeros(self, count: int) -> None:
        n = validate_int(count, min_value=0, name="count")
        self._buf.extend(bytes(n))

    def write_cstr(self, text: str, *, encoding: str = "utf-8", what: str = "Text") -> None:
        raw = encode_text_once(text, encoding=encoding, what=what)
        if b"\x00" in raw:
            raise ValueError(f"{what} must not contain NUL bytes.")
        self._buf.extend(raw)
        self._buf.append(0)

    def write_fixed_str(
        self,
        text: str,
        length: int,
        *,
        pad: int = 0,
        encoding: str = "latin-1",
        what: str = "Name",
    ) -> None:
        n = validate_int(length, min_value=0, name="length")
        self._buf.extend(encode_text_once(text, encoding=encoding, what=what, max_bytes=n, pad=pad))

    def _check_patch(self, offset: int, size: int) -> int:
        pos = validate_int(offset, min_value=0, name="offset")
        if pos + size > len(self._buf):
            raise ValueError(f"Patch range [{pos}:{pos + size}] exceeds buffer size {len(self._buf)}.")
        return pos

    def patch_u16le(self, offset: int, value: int) -> None:
        pos = self._check_patch(offset, 2)
        val = validate_int(value, min_value=0, max_value=0xFFFF, name="u16le")
        _U16LE.pack_into(self._buf, pos, val)

    def patch_u16be(self, offset: int, value: int) -> None:
        pos = self._check_patch(offset, 2)
        val = validate_int(value, min_value=0, max_value=0xFFFF, name="u16be")
        _U16BE.pack_into(self._buf, pos, val)

    def patch_u32le(self, offset: int, value: int) -> None:
        pos = self._check_patch(offset, 4)
        val = validate_int(value, min_value=0, max_value=0xFFFFFFFF, name="u32le")
        _U32LE.pack_into(self._buf, pos, val)

    def patch_u32be(self, offset: int, value: int) -> None:
        pos = self._check_patch(offset, 4)
        val = validate_int(value, min_value=0, max_value=0xFFFFFFFF, name="u32be")
        _U32BE.pack_into(self._buf, pos, val)

    def to_bytes(self) -> bytes:
        return bytes(self._buf)


def safe_zlib_decompress(
    data: bytes | bytearray | memoryview,
    *,
    max_output_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    wbits: int = zlib.MAX_WBITS,
) -> bytes:
    """Decompress a zlib stream with strict output size and truncation bounds.

    Never raises raw ``zlib.error``; raises :class:`~pulseroll.errors.TruncatedDataError`
    on truncated streams and :class:`~pulseroll.errors.FormatError` on corrupt data or
    when the decompressed payload exceeds ``max_output_bytes``.
    """
    limit = validate_int(max_output_bytes, min_value=0, name="max_output_bytes")
    decompressor = zlib.decompressobj(wbits)
    try:
        # Pass limit + 1 because zlib interprets max_length=0 as unlimited.
        out = decompressor.decompress(data, limit + 1)
        if len(out) > limit or decompressor.unconsumed_tail:
            raise FormatError(f"Decompressed zlib payload exceeds maximum allowed size ({limit} bytes).")
        tail = decompressor.flush()
    except zlib.error as exc:
        raise FormatError(f"Invalid zlib stream: {exc}") from exc

    if len(out) + len(tail) > limit:
        raise FormatError(f"Decompressed zlib payload exceeds maximum allowed size ({limit} bytes).")
    if not decompressor.eof:
        raise TruncatedDataError("Truncated zlib stream: unexpected end of compressed data.")
    return out + tail


def peek_zlib_prefix(
    data: bytes | bytearray | memoryview,
    max_bytes: int = 64,
    *,
    wbits: int = zlib.MAX_WBITS,
) -> bytes | None:
    """Bounded O(1)-memory prefix peek of a candidate zlib stream for format probing.

    Returns up to ``max_bytes`` of decompressed prefix, or ``None`` if ``data`` does
    not start with a valid zlib stream.
    """
    limit = validate_int(max_bytes, min_value=1, name="max_bytes")
    if not data:
        return None
    view = memoryview(data)
    if not view.c_contiguous:
        view = memoryview(view.tobytes())
    if view.format != "B" or view.ndim != 1:
        view = view.cast("B")
    if wbits == zlib.MAX_WBITS:
        if len(view) < 2:
            return None
        b0 = view[0]
        if (b0 & 0x0F) != 8 or (b0 >> 4) > 7 or (((b0 << 8) | view[1]) % 31) != 0:
            return None
    chunk = view[: min(len(view), _MAX_ZLIB_PEEK_INPUT_BYTES)]
    decompressor = zlib.decompressobj(wbits)
    try:
        out = decompressor.decompress(chunk, limit)
    except zlib.error:
        return None
    return out if out else None


def _byte_memoryview(data: bytes | bytearray | memoryview) -> memoryview:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes, bytearray, or memoryview, got {type(data).__name__}.")
    view = memoryview(data)
    if not view.c_contiguous:
        view = memoryview(view.tobytes())
    if view.format != "B" or view.ndim != 1:
        view = view.cast("B")
    return view


def peek_magic_prefix(
    data: bytes | bytearray | memoryview,
    magic: bytes,
    *,
    max_bytes: int = 64,
) -> tuple[bytes, bool] | None:
    """Return ``(prefix_bytes, compressed)`` if ``data`` starts with ``magic`` raw or zlib-wrapped, else ``None``."""
    limit = validate_int(max_bytes, min_value=1, name="max_bytes")
    raw = _byte_memoryview(data)
    if limit < len(magic):
        return None
    if len(raw) >= len(magic) and bytes(raw[: len(magic)]) == magic:
        return bytes(raw[:limit]), False
    prefix = peek_zlib_prefix(raw, max_bytes=limit)
    if prefix is not None and prefix.startswith(magic):
        return prefix, True
    return None


def decompress_if_zlib(
    data: bytes | bytearray | memoryview,
    *,
    magic: bytes,
    max_output_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[bytes, bool]:
    """Return ``(payload_bytes, was_compressed)`` for a format container that may be raw or zlib-wrapped."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes, bytearray, or memoryview, got {type(data).__name__}.")
    raw = bytes(data)
    if raw.startswith(magic):
        return raw, False
    return safe_zlib_decompress(raw, max_output_bytes=max_output_bytes), True


def check_alloc_bound(
    count: int,
    item_size: int = 1,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    what: str = "buffer",
) -> int:
    """Guard against OOM allocations from untrusted counts or sizes in binary headers."""
    n = validate_int(count, name="count")
    size = validate_int(item_size, min_value=1, name="item_size")
    limit = validate_int(max_bytes, min_value=0, name="max_bytes")
    if n < 0:
        raise FormatError(f"Negative count {n} for {what}.")
    total = n * size
    if total > limit:
        raise FormatError(
            f"Declared {what} size ({n} x {size} = {total} bytes) exceeds safety limit ({limit} bytes)."
        )
    return n


def bounded_buffer_frames(
    frames: int,
    bytes_left: int,
    bytes_per_frame: int,
    *,
    max_padded_frames: int = _DEFAULT_MAX_PADDED_FRAMES,
) -> int:
    """Bound declared sample/wavetable frame counts against remaining file bytes to prevent OOM."""
    n = validate_int(frames, name="frames")
    left = validate_int(bytes_left, name="bytes_left")
    bpf = validate_int(bytes_per_frame, min_value=1, name="bytes_per_frame")
    cap = validate_int(max_padded_frames, min_value=0, name="max_padded_frames")
    if n < 0:
        raise FormatError(f"Negative frame count: {n}.")
    if n <= cap:
        return n
    available_frames = max(left, 0) // bpf
    return min(n, available_frames)


def rle_append(
    out: bytearray,
    unit: bytes | bytearray | memoryview | int,
    repeat: int,
    *,
    max_output_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    what: str = "RLE stream",
) -> None:
    """Append ``repeat`` copies of ``unit`` to ``out`` while enforcing ``max_output_bytes``."""
    count = validate_int(repeat, name="repeat")
    limit = validate_int(max_output_bytes, min_value=0, name="max_output_bytes")
    if count < 0:
        raise FormatError(f"Negative RLE repeat count ({count}) in {what}.")
    if count == 0:
        return
    if isinstance(unit, int):
        byte_val = validate_int(unit, min_value=0, max_value=255, name="unit")
        if len(out) + count > limit:
            raise FormatError(
                f"Expanded {what} exceeds safety limit ({limit} bytes)."
            )
        out.extend(bytes([byte_val]) * count)
        return
    chunk = bytes(unit)
    if not chunk:
        return
    if len(out) + len(chunk) * count > limit:
        raise FormatError(
            f"Expanded {what} exceeds safety limit ({limit} bytes)."
        )
    out.extend(chunk * count)


@dataclass(slots=True)
class RawBlock:
    """Pass-through raw block cache enforcing the exact-length preservation invariant.

    Raw bytes are only retained when the stored payload length exactly matches
    the expected length (never caching truncated or short-read blocks). Any
    mutation to decoded fields must call :meth:`invalidate`.
    """

    tag: bytes
    payload: bytes | None
    exact: bool

    @classmethod
    def capture(
        cls,
        tag: bytes,
        data: bytes | bytearray | memoryview,
        *,
        expected_len: int | None = None,
    ) -> RawBlock:
        """Capture raw bytes only if ``len(data)`` matches ``expected_len`` (when provided)."""
        if not isinstance(tag, bytes):
            raise TypeError(f"Expected bytes for tag, got {type(tag).__name__}.")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(f"Expected bytes-like object for data, got {type(data).__name__}.")
        if expected_len is not None:
            expected = validate_int(expected_len, min_value=0, name="expected_len")
            if len(data) != expected:
                return cls(tag=tag, payload=None, exact=False)
        return cls(tag=tag, payload=bytes(data), exact=True)

    @property
    def can_passthrough(self) -> bool:
        """Return True only when complete, unedited raw bytes are safe to write back verbatim."""
        return self.exact and self.payload is not None

    def invalidate(self) -> None:
        """Drop cached raw bytes after a decoded field has been mutated."""
        self.payload = None
        self.exact = False

    def __copy__(self) -> RawBlock:
        return RawBlock(self.tag, self.payload, self.exact)

    def __deepcopy__(self, memo: dict[int, object]) -> RawBlock:
        clone = RawBlock(self.tag, self.payload, self.exact)
        memo[id(self)] = clone
        return clone
