"""Stdlib-only transparent compressed-container detection and bounded extraction.

Supports ``.gz`` (:mod:`gzip`), ``.bz2`` (:mod:`bz2`), ``.xz`` / ``.lzma``
(:mod:`lzma`), and single-entry ``.zip`` (:mod:`zipfile`) containers with
magic-byte detection first, strict decompression memory bounds, incremental
streaming for both seekable and non-seekable streams, and stream position
preservation for seekable readers.
"""

from __future__ import annotations

import bz2
import gzip
import importlib
import io
import lzma
import os
import posixpath
import struct
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, replace as _dc_replace
from typing import IO, Any, BinaryIO, Protocol, TypeVar

from . import _io
from ._binary import DEFAULT_MAX_DECOMPRESSED_BYTES
from ._validation import validate_int
from .errors import FormatError, UnsupportedFormatError

__all__: list[str] = []


class _ByteReadable(Protocol):
    def read(self, size: int = ..., /) -> bytes: ...


class _PrependStream(io.RawIOBase):
    """Non-seekable readable stream yielding ``prefix`` bytes followed by ``rest``."""

    def __init__(self, prefix: bytes, rest: BinaryIO) -> None:
        self._prefix = prefix
        self._offset = 0
        self._rest = rest

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def read(self, size: int = -1) -> bytes:
        if size == 0:
            return b""
        if self._offset < len(self._prefix):
            if size < 0:
                head = self._prefix[self._offset :]
                self._offset = len(self._prefix)
                tail = _io._coerce_stream_bytes(self._rest.read(), self._rest)
                return head + tail
            end = min(len(self._prefix), self._offset + size)
            chunk = self._prefix[self._offset : end]
            self._offset = end
            return chunk
        if size < 0:
            return _io._coerce_stream_bytes(self._rest.read(), self._rest)
        return _io._coerce_stream_bytes(self._rest.read(size), self._rest)

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n


_GZIP_MAGIC = b"\x1f\x8b"
_BZIP2_MAGIC = b"BZh"
_XZ_MAGIC = b"\xfd7zXZ\x00"
_ZIP_LOCAL_MAGIC = b"PK\x03\x04"
_ZIP_EMPTY_MAGIC = b"PK\x05\x06"
_ZIP_SPANNED_MAGIC = b"PK\x07\x08"

_CHUNK_SIZE = 65_536
_MAX_ZIP_ENTRIES = 1024
_ZIP_PROBE_PREFIX_BYTES = 4096
_GZIP_FNAME_PEEK_BYTES = 1024

_NON_MODULE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".nfo",
        ".diz",
        ".md",
        ".markdown",
        ".rst",
        ".rtf",
        ".doc",
        ".docx",
        ".pdf",
        ".htm",
        ".html",
        ".url",
        ".lnk",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".svg",
        ".webp",
        ".asc",
        ".ans",
        ".sfv",
        ".md5",
        ".sha1",
        ".sha256",
        ".log",
        ".ini",
        ".cfg",
        ".conf",
        ".json",
        ".xml",
        ".csv",
        ".yml",
        ".yaml",
        ".toml",
        ".cue",
        ".m3u",
        ".m3u8",
        ".pls",
        ".ds_store",
    }
)

_NON_MODULE_BASENAMES: frozenset[str] = frozenset(
    {
        "file_id.diz",
        "readme",
        "license",
        "licence",
        "copying",
        "credits",
        "changelog",
        "history",
        "authors",
        "contributors",
        "thumbs.db",
        "desktop.ini",
        ".ds_store",
    }
)

_CONTAINER_SUFFIXES: dict[str, tuple[str, ...]] = {
    "gzip": (".gz", ".gzip"),
    "bzip2": (".bz2", ".bzip2"),
    "xz": (".xz",),
    "lzma": (".lzma",),
}


@dataclass(frozen=True, slots=True)
class UnwrappedContainer:
    """Extracted payload and derived filename metadata from a compressed container."""

    data: bytes
    inner_filename: str
    container: str
    archive_member: str | None = None


def validate_max_decompressed_bytes(max_decompressed_bytes: int) -> int:
    """Validate the configurable maximum uncompressed byte cap."""
    return validate_int(max_decompressed_bytes, min_value=1, name="max_decompressed_bytes")


def _looks_like_raw_lzma(head: bytes) -> bool:
    """Return True if ``head`` has a structurally plausible LZMA_ALONE header."""
    if len(head) < 13:
        return False
    props = head[0]
    if props >= 225:
        return False
    dict_size = struct.unpack_from("<I", head, 1)[0]
    if dict_size < 4096 or dict_size > (256 * 1024 * 1024):
        return False
    uncomp_size = struct.unpack_from("<Q", head, 5)[0]
    if uncomp_size != 0xFFFFFFFFFFFFFFFF and uncomp_size > (1024 * 1024 * 1024):
        return False
    return True


def detect_container_kind(head: bytes, filename: str = "") -> str | None:
    """Detect compressed container kind by magic bytes first, with ``.lzma`` extension fallback."""
    if head.startswith(_GZIP_MAGIC):
        return "gzip"
    if len(head) >= 4 and head.startswith(_BZIP2_MAGIC) and ord("1") <= head[3] <= ord("9"):
        return "bzip2"
    if head.startswith(_XZ_MAGIC):
        return "xz"
    if head.startswith((_ZIP_LOCAL_MAGIC, _ZIP_EMPTY_MAGIC, _ZIP_SPANNED_MAGIC)):
        return "zip"
    if filename.lower().endswith(".lzma") and _looks_like_raw_lzma(head):
        return "lzma"
    return None


def _strip_container_suffix(filename: str, kind: str) -> str:
    if not filename:
        return ""
    lower = filename.lower()
    for suffix in _CONTAINER_SUFFIXES.get(kind, ()):
        if lower.endswith(suffix):
            return filename[: -len(suffix)]
    return filename


def _peek_gzip_fname(raw: bytes) -> str:
    """Extract optional RFC 1952 original FNAME string from a gzip header."""
    if len(raw) < 10 or not raw.startswith(_GZIP_MAGIC):
        return ""
    flg = raw[3]
    if not (flg & 0x08):
        return ""
    pos = 10
    if flg & 0x04:  # FEXTRA
        if pos + 2 > len(raw):
            return ""
        xlen = struct.unpack_from("<H", raw, pos)[0]
        pos += 2 + xlen
    if pos >= len(raw):
        return ""
    nul = raw.find(b"\x00", pos)
    if nul < 0 or nul == pos:
        return ""
    try:
        return raw[pos:nul].decode("latin-1")
    except UnicodeDecodeError:
        return ""


def _resolve_gzip_inner_name(
    outer_filename: str,
    header_bytes: bytes,
    *,
    known_extensions: tuple[str, ...] = (),
) -> str:
    stripped = _strip_container_suffix(outer_filename, "gzip")
    if stripped and known_extensions and stripped.lower().endswith(known_extensions):
        return stripped
    fname = _peek_gzip_fname(header_bytes)
    if fname:
        if not stripped or (known_extensions and not stripped.lower().endswith(known_extensions)):
            return fname
    return stripped


def _read_bounded_stream(stream: _ByteReadable | IO[bytes], max_bytes: int, label: str) -> bytes:
    """Read up to ``max_bytes`` from a decompressor stream, aborting immediately if exceeded."""
    out = bytearray()
    while True:
        want = min(_CHUNK_SIZE, max_bytes - len(out) + 1)
        chunk = stream.read(want)
        if not chunk:
            return bytes(out)
        out.extend(chunk)
        if len(out) > max_bytes:
            raise FormatError(
                f"{label} exceeds maximum allowed decompressed size ({max_bytes} bytes)."
            )


def _is_ignored_zip_member(info: zipfile.ZipInfo) -> bool:
    if info.is_dir():
        return True
    norm = info.filename.replace("\\", "/")
    if norm.endswith("/"):
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    if any(p.lower() == "__macosx" for p in parts):
        return True
    base = parts[-1]
    base_lower = base.lower()
    if base_lower.startswith("._") or base_lower in _NON_MODULE_BASENAMES:
        return True
    _, ext = posixpath.splitext(base_lower)
    if ext in _NON_MODULE_EXTENSIONS:
        return True
    return False


_ZIP_ZSTANDARD = getattr(zipfile, "ZIP_ZSTANDARD", 93)

_ZSTD_ERROR_TYPES: tuple[type[BaseException], ...]
try:
    _zstd_mod = importlib.import_module("compression.zstd")
    _zstd_err = getattr(_zstd_mod, "ZstdError", None)
    _ZSTD_ERROR_TYPES = (_zstd_err,) if isinstance(_zstd_err, type) and issubclass(_zstd_err, BaseException) else ()
except ImportError:
    _ZSTD_ERROR_TYPES = ()

_ZIP_DECODE_ERRORS: tuple[type[BaseException], ...] = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    RuntimeError,
    OSError,
    UnicodeDecodeError,
    ValueError,
    struct.error,
    *_ZSTD_ERROR_TYPES,
)


def _decoder_dict_limit(max_decompressed_bytes: int) -> int:
    """Bounded dictionary/window memory cap relative to ``max_decompressed_bytes``.

    Allows standard LZMA preset-6 (8 MiB dict) even under tight output caps and
    preset-9 (64 MiB dict) under the default 64 MiB cap while rejecting
    pathological multi-hundred-megabyte / multi-gigabyte dictionary headers.
    """
    return max(16 * 1024 * 1024, min(max_decompressed_bytes, 128 * 1024 * 1024))


def _lzma_memlimit(max_decompressed_bytes: int) -> int:
    return _decoder_dict_limit(max_decompressed_bytes) + 16 * 1024 * 1024


def _decompress_lzma_stream(stream: _ByteReadable | IO[bytes], kind: str, limit: int) -> bytes:
    """Incrementally decompress an ``.xz`` or raw ``.lzma`` stream with bounded C-heap ``memlimit``."""
    fmt = lzma.FORMAT_XZ if kind == "xz" else lzma.FORMAT_ALONE
    memlimit = _lzma_memlimit(limit)
    dict_limit = _decoder_dict_limit(limit)
    label = f"{kind.upper()} container"
    out = bytearray()
    pending = b""
    saw_stream = False
    started_stream = False
    decompressor = lzma.LZMADecompressor(format=fmt, memlimit=memlimit)

    try:
        if kind == "lzma":
            hdr = bytearray()
            while len(hdr) < 13:
                chunk = stream.read(13 - len(hdr))
                if not chunk:
                    break
                hdr.extend(chunk)
            if len(hdr) < 13:
                raise FormatError(f"Corrupt {label}: truncated LZMA header.")
            props = hdr[0]
            if props >= 225:
                raise FormatError(f"Corrupt {label}: invalid LZMA properties byte {props}.")
            dict_size = struct.unpack_from("<I", hdr, 1)[0]
            if dict_size > dict_limit:
                raise FormatError(
                    f"{label} exceeds maximum allowed decoder memory ({dict_size} bytes dictionary > {dict_limit} bytes)."
                )
            uncomp_size = struct.unpack_from("<Q", hdr, 5)[0]
            if uncomp_size != 0xFFFFFFFFFFFFFFFF and uncomp_size > limit:
                raise FormatError(
                    f"{label} exceeds maximum allowed decompressed size ({limit} bytes)."
                )
            pending = bytes(hdr)

        while True:
            if decompressor.eof:
                saw_stream = True
                started_stream = False
                leftover = decompressor.unused_data
                if kind == "lzma":
                    break
                # Concatenate any remaining unused bytes and check for concatenated XZ streams / NUL padding
                if leftover:
                    pending = leftover + pending
                nul_pad = 0
                while True:
                    if not pending:
                        more = stream.read(_CHUNK_SIZE)
                        if not more:
                            if nul_pad % 4 != 0:
                                raise FormatError(f"Corrupt {label}: invalid trailing stream padding.")
                            return bytes(out)
                        pending = more
                    idx = 0
                    plen = len(pending)
                    while idx < plen and pending[idx] == 0:
                        idx += 1
                    nul_pad += idx
                    if idx < plen:
                        if nul_pad % 4 != 0:
                            raise FormatError(f"Corrupt {label}: unaligned stream padding between XZ streams.")
                        pending = pending[idx:]
                        decompressor = lzma.LZMADecompressor(format=fmt, memlimit=memlimit)
                        break
                    pending = b""

            if not decompressor.needs_input:
                chunk_in = b""
            elif pending:
                chunk_in = pending
                pending = b""
            else:
                chunk_in = stream.read(_CHUNK_SIZE)
                if not chunk_in:
                    if decompressor.eof or (saw_stream and not started_stream):
                        break
                    raise FormatError(f"Corrupt {label}: truncated compressed stream.")

            if chunk_in:
                started_stream = True
            want = limit - len(out) + 1
            piece = decompressor.decompress(chunk_in, max_length=want)
            if piece:
                out.extend(piece)
                if len(out) > limit:
                    raise FormatError(
                        f"{label} exceeds maximum allowed decompressed size ({limit} bytes)."
                    )
    except FormatError:
        raise
    except lzma.LZMAError as exc:
        msg = str(exc)
        if "memory" in msg.lower():
            raise FormatError(f"{label} exceeds maximum allowed decoder memory: {msg}") from exc
        raise FormatError(f"Corrupt {label}: {msg}") from exc
    except (EOFError, OSError) as exc:
        raise FormatError(f"Corrupt {label}: {exc}") from exc

    return bytes(out)


def _validate_zip_member_codec(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    max_bytes: int,
    *,
    prefix_only: int | None = None,
) -> None:
    """Pre-check ZIP_LZMA dictionary size and ZIP_ZSTANDARD window size before invoking ``zf.open()``."""
    ctype = info.compress_type
    if ctype not in (zipfile.ZIP_LZMA, _ZIP_ZSTANDARD):
        return
    fp = zf.fp
    if fp is None:
        return
    dict_limit = _decoder_dict_limit(max_bytes)
    orig_pos = fp.tell()
    try:
        if info.header_offset < 0:
            raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: invalid header offset.")
        fp.seek(info.header_offset)
        lfh = fp.read(30)
        if len(lfh) < 30 or lfh[:4] != _ZIP_LOCAL_MAGIC:
            raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: invalid local file header.")
        fname_len, extra_len = struct.unpack_from("<HH", lfh, 26)
        data_offset = info.header_offset + 30 + fname_len + extra_len
        fp.seek(data_offset)

        if ctype == zipfile.ZIP_LZMA:
            hdr = fp.read(9)
            if len(hdr) < 9:
                raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: truncated LZMA header.")
            _ver_major, _ver_minor, props_size = struct.unpack_from("<BBH", hdr, 0)
            if props_size != 5:
                raise FormatError(
                    f"Corrupt ZIP archive member {info.filename!r}: invalid LZMA properties size ({props_size})."
                )
            props_byte = hdr[4]
            if props_byte >= 225:
                raise FormatError(
                    f"Corrupt ZIP archive member {info.filename!r}: invalid LZMA properties byte ({props_byte})."
                )
            dict_size = struct.unpack_from("<I", hdr, 5)[0]
            if dict_size > dict_limit:
                raise FormatError(
                    f"ZIP archive member {info.filename!r} exceeds maximum allowed decoder memory "
                    f"({dict_size} bytes LZMA dictionary > {dict_limit} bytes)."
                )
            return

        # ZIP_ZSTANDARD (method 93, RFC 8878 frame header)
        for _ in range(8):
            hdr = fp.read(18)
            if len(hdr) < 5:
                raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: truncated Zstandard header.")
            magic = struct.unpack_from("<I", hdr, 0)[0]
            if 0x184D2A50 <= magic <= 0x184D2A5F:
                if len(hdr) < 8:
                    raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: truncated Zstandard skippable frame.")
                skip_size = struct.unpack_from("<I", hdr, 4)[0]
                data_offset += 8 + skip_size
                fp.seek(data_offset)
                continue
            if magic != 0xFD2FB528:
                raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: invalid Zstandard frame magic.")
            fhd = hdr[4]
            if fhd & 0x08:
                raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: invalid Zstandard reserved bit.")
            fcs_flag = (fhd >> 6) & 0x03
            single_segment = bool((fhd >> 5) & 0x01)
            dict_id_size = (0, 1, 2, 4)[fhd & 0x03]
            fcs_size = (1 if single_segment else 0, 2, 4, 8)[fcs_flag]
            pos = 5
            if not single_segment:
                if pos >= len(hdr):
                    raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: truncated Zstandard window descriptor.")
                win_desc = hdr[pos]
                pos += 1
                exponent = win_desc >> 3
                mantissa = win_desc & 0x07
                window_base = 1 << (10 + exponent)
                window_size = window_base + (window_base // 8) * mantissa
                if window_size > dict_limit:
                    raise FormatError(
                        f"ZIP archive member {info.filename!r} exceeds maximum allowed decoder memory "
                        f"({window_size} bytes Zstandard window > {dict_limit} bytes)."
                    )
            pos += dict_id_size
            if fcs_size:
                if pos + fcs_size > len(hdr):
                    raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: truncated Zstandard frame content size.")
                if fcs_size == 1:
                    fcs = hdr[pos]
                elif fcs_size == 2:
                    fcs = struct.unpack_from("<H", hdr, pos)[0] + 256
                elif fcs_size == 4:
                    fcs = struct.unpack_from("<I", hdr, pos)[0]
                else:
                    fcs = struct.unpack_from("<Q", hdr, pos)[0]
                if single_segment and fcs > dict_limit:
                    raise FormatError(
                        f"ZIP archive member {info.filename!r} exceeds maximum allowed decoder memory "
                        f"({fcs} bytes Zstandard window > {dict_limit} bytes)."
                    )
                if prefix_only is None and fcs > max_bytes:
                    raise FormatError(
                        f"ZIP archive member {info.filename!r} exceeds maximum allowed decompressed size ({max_bytes} bytes)."
                    )
            return
        raise FormatError(f"Corrupt ZIP archive member {info.filename!r}: too many Zstandard skippable frames.")
    except FormatError:
        raise
    except _ZIP_DECODE_ERRORS as exc:
        raise FormatError(f"Corrupt or unsupported ZIP archive member {info.filename!r}: {exc}") from exc
    finally:
        try:
            fp.seek(orig_pos)
        except OSError:
            pass


def _read_zip_member_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    max_bytes: int,
    *,
    prefix_only: int | None = None,
) -> bytes:
    if info.flag_bits & 0x01:
        raise FormatError(f"ZIP archive member {info.filename!r} is encrypted and cannot be read.")
    if prefix_only is None and info.file_size > max_bytes:
        raise FormatError(
            f"ZIP archive member {info.filename!r} exceeds maximum allowed decompressed size ({max_bytes} bytes)."
        )
    _validate_zip_member_codec(zf, info, max_bytes, prefix_only=prefix_only)
    try:
        with zf.open(info, "r") as member_stream:
            if prefix_only is not None:
                return member_stream.read(prefix_only)
            return _read_bounded_stream(member_stream, max_bytes, f"ZIP archive member {info.filename!r}")
    except FormatError:
        raise
    except _ZIP_DECODE_ERRORS as exc:
        raise FormatError(f"Corrupt or unsupported ZIP archive member {info.filename!r}: {exc}") from exc


def _extract_single_zip_member(
    zf: zipfile.ZipFile,
    max_bytes: int,
    *,
    classifier: Callable[[str, bytes], bool] | None = None,
    known_extensions: tuple[str, ...] = (),
    item_label: str = "module",
) -> UnwrappedContainer:
    infos = zf.infolist()
    if len(infos) > _MAX_ZIP_ENTRIES:
        raise FormatError(f"ZIP archive contains too many entries ({len(infos)} > {_MAX_ZIP_ENTRIES}).")

    candidates = [info for info in infos if not _is_ignored_zip_member(info)]
    if not candidates:
        raise FormatError(f"ZIP archive contains no {item_label} files.")

    selected: zipfile.ZipInfo | None = None
    if len(candidates) == 1:
        selected = candidates[0]
    else:
        matched: list[zipfile.ZipInfo] = []
        for info in candidates:
            base = posixpath.basename(info.filename.replace("\\", "/"))
            if classifier is not None:
                if info.flag_bits & 0x01:
                    continue
                try:
                    prefix = _read_zip_member_bounded(zf, info, max_bytes, prefix_only=_ZIP_PROBE_PREFIX_BYTES)
                except FormatError:
                    continue
                if classifier(base, prefix):
                    matched.append(info)
            elif known_extensions and base.lower().endswith(known_extensions):
                matched.append(info)

        if len(matched) > 1:
            names = ", ".join(repr(m.filename) for m in matched[:5])
            if len(matched) > 5:
                names += f", ... ({len(matched)} total)"
            raise UnsupportedFormatError(
                f"Multi-{item_label} ZIP archive is not supported (found {len(matched)} {item_label}s: {names}); "
                f"extract a single {item_label} first."
            )
        if len(matched) == 1:
            selected = matched[0]
        else:
            names = ", ".join(repr(c.filename) for c in candidates[:5])
            if len(candidates) > 5:
                names += f", ... ({len(candidates)} total)"
            raise UnsupportedFormatError(
                f"Multi-file ZIP archive contains {len(candidates)} candidate files ({names}) "
                f"and could not unambiguously identify a single {item_label}."
            )

    payload = _read_zip_member_bounded(zf, selected, max_bytes)
    inner_name = posixpath.basename(selected.filename.replace("\\", "/"))
    return UnwrappedContainer(
        data=payload,
        inner_filename=inner_name,
        container="zip",
        archive_member=selected.filename,
    )


def unwrap_bytes(
    data: bytes,
    *,
    filename: str = "",
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    classifier: Callable[[str, bytes], bool] | None = None,
    known_extensions: tuple[str, ...] = (),
    item_label: str = "module",
) -> UnwrappedContainer | None:
    """If ``data`` is a supported compressed container, decompress and return it; else ``None``."""
    limit = validate_max_decompressed_bytes(max_decompressed_bytes)
    kind = detect_container_kind(data, filename)
    if kind is None:
        return None

    if kind == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz:
                payload = _read_bounded_stream(gz, limit, "Gzip container")
        except FormatError:
            raise
        except (gzip.BadGzipFile, zlib.error, EOFError, OSError) as exc:
            raise FormatError(f"Corrupt gzip container: {exc}") from exc
        inner = _resolve_gzip_inner_name(filename, data, known_extensions=known_extensions)
        return UnwrappedContainer(data=payload, inner_filename=inner, container="gzip")

    if kind == "bzip2":
        try:
            with bz2.BZ2File(io.BytesIO(data), mode="rb") as bz:
                payload = _read_bounded_stream(bz, limit, "Bzip2 container")
        except FormatError:
            raise
        except (EOFError, OSError) as exc:
            raise FormatError(f"Corrupt bzip2 container: {exc}") from exc
        return UnwrappedContainer(
            data=payload,
            inner_filename=_strip_container_suffix(filename, "bzip2"),
            container="bzip2",
        )

    if kind in ("xz", "lzma"):
        payload = _decompress_lzma_stream(io.BytesIO(data), kind, limit)
        return UnwrappedContainer(
            data=payload,
            inner_filename=_strip_container_suffix(filename, kind),
            container=kind,
        )

    if kind == "zip":
        try:
            with zipfile.ZipFile(io.BytesIO(data), mode="r") as zf:
                return _extract_single_zip_member(
                    zf,
                    limit,
                    classifier=classifier,
                    known_extensions=known_extensions,
                    item_label=item_label,
                )
        except (FormatError, UnsupportedFormatError):
            raise
        except _ZIP_DECODE_ERRORS as exc:
            raise FormatError(f"Corrupt ZIP archive: {exc}") from exc

    return None


def _unwrap_open_stream(
    stream: BinaryIO,
    kind: str,
    eff_name: str,
    limit: int,
    *,
    header_peek: bytes = b"",
    classifier: Callable[[str, bytes], bool] | None = None,
    known_extensions: tuple[str, ...] = (),
    item_label: str = "module",
) -> UnwrappedContainer:
    if kind == "gzip":
        hdr = header_peek
        if not hdr and _io._is_seekable(stream):
            start = stream.tell()
            hdr = _io._coerce_stream_bytes(stream.read(_GZIP_FNAME_PEEK_BYTES), stream)
            stream.seek(start)
        try:
            with gzip.GzipFile(fileobj=stream, mode="rb") as gz:
                payload = _read_bounded_stream(gz, limit, "Gzip container")
        except FormatError:
            raise
        except (gzip.BadGzipFile, zlib.error, EOFError, OSError) as exc:
            raise FormatError(f"Corrupt gzip container: {exc}") from exc
        inner = _resolve_gzip_inner_name(eff_name, hdr, known_extensions=known_extensions)
        return UnwrappedContainer(data=payload, inner_filename=inner, container="gzip")

    if kind == "bzip2":
        try:
            with bz2.BZ2File(stream, mode="rb") as bz:
                payload = _read_bounded_stream(bz, limit, "Bzip2 container")
        except FormatError:
            raise
        except (EOFError, OSError) as exc:
            raise FormatError(f"Corrupt bzip2 container: {exc}") from exc
        return UnwrappedContainer(
            data=payload,
            inner_filename=_strip_container_suffix(eff_name, "bzip2"),
            container="bzip2",
        )

    if kind in ("xz", "lzma"):
        payload = _decompress_lzma_stream(stream, kind, limit)
        return UnwrappedContainer(
            data=payload,
            inner_filename=_strip_container_suffix(eff_name, kind),
            container=kind,
        )

    if kind == "zip":
        if not _io._is_seekable(stream):
            # ZipFile requires seeking the central directory; bound buffered input tightly.
            zip_read_cap = max(limit + 1_048_576, min(DEFAULT_MAX_DECOMPRESSED_BYTES, limit * 4))
            raw_zip, eof = _io._read_exact(stream, zip_read_cap + 1)
            if not eof and len(raw_zip) > zip_read_cap:
                raise FormatError(
                    f"Compressed container (zip) exceeds maximum allowed stream size ({zip_read_cap} bytes)."
                )
            stream = io.BytesIO(raw_zip)
        try:
            with zipfile.ZipFile(stream, mode="r") as zf:
                return _extract_single_zip_member(
                    zf,
                    limit,
                    classifier=classifier,
                    known_extensions=known_extensions,
                    item_label=item_label,
                )
        except (FormatError, UnsupportedFormatError):
            raise
        except _ZIP_DECODE_ERRORS as exc:
            raise FormatError(f"Corrupt ZIP archive: {exc}") from exc

    raise FormatError(f"Unsupported container kind {kind!r}.")


def _unwrap_stream_obj(
    source: BinaryIO,
    *,
    eff_name: str,
    limit: int,
    restore_position: bool,
    classifier: Callable[[str, bytes], bool] | None,
    known_extensions: tuple[str, ...],
    item_label: str,
) -> UnwrappedContainer | None:
    seekable = _io._is_seekable(source)
    pos = source.tell() if seekable else None
    try:
        if seekable:
            head = _io._coerce_stream_bytes(source.read(16), source)
            kind = detect_container_kind(head, eff_name)
            source.seek(pos)  # type: ignore[arg-type]
            if kind is None:
                return None
            return _unwrap_open_stream(
                source,
                kind,
                eff_name,
                limit,
                classifier=classifier,
                known_extensions=known_extensions,
                item_label=item_label,
            )

        # Non-seekable stream (pipes, POSIX FIFOs, /dev/stdin): single-pass prefix peek + incremental streaming
        head, eof = _io._read_exact(source, _GZIP_FNAME_PEEK_BYTES)
        kind = detect_container_kind(head, eff_name)
        if kind is None:
            return None
        if eof:
            return unwrap_bytes(
                head,
                filename=eff_name,
                max_decompressed_bytes=limit,
                classifier=classifier,
                known_extensions=known_extensions,
                item_label=item_label,
            )
        wrapped = io.BufferedReader(_PrependStream(head, source))
        return _unwrap_open_stream(
            wrapped,
            kind,
            eff_name,
            limit,
            header_peek=head,
            classifier=classifier,
            known_extensions=known_extensions,
            item_label=item_label,
        )
    finally:
        if restore_position and pos is not None:
            source.seek(pos)


def unwrap_source(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str = "",
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    restore_position: bool = False,
    classifier: Callable[[str, bytes], bool] | None = None,
    known_extensions: tuple[str, ...] = (),
    item_label: str = "module",
) -> UnwrappedContainer | None:
    """Stream-friendly container unwrapping for paths and seekable/non-seekable binary streams.

    When ``restore_position=True``, seekable streams are guaranteed to be restored
    to their original offset even when an error is raised.
    """
    limit = validate_max_decompressed_bytes(max_decompressed_bytes)

    if not _io.is_reader(source):
        path = _io._validate_path_source(source)
        eff_name = filename or os.fsdecode(path)
        with open(path, "rb") as handle:
            return _unwrap_stream_obj(
                handle,
                eff_name=eff_name,
                limit=limit,
                restore_position=False,
                classifier=classifier,
                known_extensions=known_extensions,
                item_label=item_label,
            )

    eff_name = _io.stream_name(source, filename)
    return _unwrap_stream_obj(
        source,
        eff_name=eff_name,
        limit=limit,
        restore_position=restore_position,
        classifier=classifier,
        known_extensions=known_extensions,
        item_label=item_label,
    )


class _RawSizeExceededError(FormatError):
    """Internal FormatError carrying the already-read prefix on oversized raw streams."""

    def __init__(self, message: str, head: bytes) -> None:
        super().__init__(message)
        self.head = head


def _read_unwrapped_stream_obj(
    source: BinaryIO,
    *,
    eff_name: str,
    limit: int,
    max_raw_bytes: int | None,
    classifier: Callable[[str, bytes], bool] | None,
    known_extensions: tuple[str, ...],
    item_label: str,
    detected_container: list[str] | None,
) -> tuple[bytes, UnwrappedContainer | None]:
    if _io._is_seekable(source):
        pos = source.tell()
        head = _io._coerce_stream_bytes(source.read(16), source)
        kind = detect_container_kind(head, eff_name)
        source.seek(pos)
        if kind is not None:
            if detected_container is not None:
                detected_container.append(kind)
            unwrapped = _unwrap_open_stream(
                source,
                kind,
                eff_name,
                limit,
                classifier=classifier,
                known_extensions=known_extensions,
                item_label=item_label,
            )
            return unwrapped.data, unwrapped
        if max_raw_bytes is not None:
            raw, eof = _io._read_exact(source, max_raw_bytes + 1)
            if not eof and len(raw) > max_raw_bytes:
                raise _RawSizeExceededError(
                    f"{item_label.capitalize()} file exceeds maximum allowed size ({max_raw_bytes} bytes).",
                    head,
                )
            return raw, None
        return _io._coerce_stream_bytes(source.read(), source), None

    # Non-seekable stream (pipes, POSIX FIFOs, /dev/stdin): single-pass prefix peek + incremental streaming
    head, eof = _io._read_exact(source, _GZIP_FNAME_PEEK_BYTES)
    kind = detect_container_kind(head, eff_name)
    if kind is not None:
        if detected_container is not None:
            detected_container.append(kind)
        if eof:
            unwrapped_opt = unwrap_bytes(
                head,
                filename=eff_name,
                max_decompressed_bytes=limit,
                classifier=classifier,
                known_extensions=known_extensions,
                item_label=item_label,
            )
            assert unwrapped_opt is not None
            return unwrapped_opt.data, unwrapped_opt
        wrapped = io.BufferedReader(_PrependStream(head, source))
        unwrapped = _unwrap_open_stream(
            wrapped,
            kind,
            eff_name,
            limit,
            header_peek=head,
            classifier=classifier,
            known_extensions=known_extensions,
            item_label=item_label,
        )
        return unwrapped.data, unwrapped

    if eof:
        return head, None
    if max_raw_bytes is not None:
        rem = max_raw_bytes - len(head) + 1
        if rem <= 0:
            raise _RawSizeExceededError(
                f"{item_label.capitalize()} file exceeds maximum allowed size ({max_raw_bytes} bytes).",
                head,
            )
        tail, tail_eof = _io._read_exact(source, rem)
        full = head + tail
        if not tail_eof and len(full) > max_raw_bytes:
            raise _RawSizeExceededError(
                f"{item_label.capitalize()} file exceeds maximum allowed size ({max_raw_bytes} bytes).",
                head,
            )
        return full, None
    tail = _io._coerce_stream_bytes(source.read(), source)
    return head + tail, None


def read_unwrapped_source(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str = "",
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_raw_bytes: int | None = None,
    classifier: Callable[[str, bytes], bool] | None = None,
    known_extensions: tuple[str, ...] = (),
    item_label: str = "module",
    detected_container: list[str] | None = None,
) -> tuple[bytes, UnwrappedContainer | None]:
    """Read ``source`` once, streaming compressed containers directly within ``max_decompressed_bytes``.

    When ``max_raw_bytes`` is set and ``source`` is NOT a compressed container,
    raises :exc:`FormatError` if the raw uncompressed payload exceeds ``max_raw_bytes``.
    If ``detected_container`` is provided, the detected container kind is appended to it
    before decompression so callers can preserve container metadata on decompression failure.
    Returns ``(payload_bytes, unwrapped_or_none)``.
    """
    limit = validate_max_decompressed_bytes(max_decompressed_bytes)

    if not _io.is_reader(source):
        path = _io._validate_path_source(source)
        eff_name = filename or os.fsdecode(path)
        with open(path, "rb") as handle:
            return _read_unwrapped_stream_obj(
                handle,
                eff_name=eff_name,
                limit=limit,
                max_raw_bytes=max_raw_bytes,
                classifier=classifier,
                known_extensions=known_extensions,
                item_label=item_label,
                detected_container=detected_container,
            )

    eff_name = _io.stream_name(source, filename)
    return _read_unwrapped_stream_obj(
        source,
        eff_name=eff_name,
        limit=limit,
        max_raw_bytes=max_raw_bytes,
        classifier=classifier,
        known_extensions=known_extensions,
        item_label=item_label,
        detected_container=detected_container,
    )


_TProbe = TypeVar("_TProbe", bound=Any)


def attach_container_meta(
    res: _TProbe,
    container: str,
    archive_member: str | None = None,
) -> _TProbe:
    """Return a copy of a ``ProbeResult`` / ``InstrumentProbeResult`` with container metadata attached."""
    meta = dict(res.metadata)
    meta["container"] = container
    if archive_member is not None:
        meta["archive_member"] = archive_member
    return _dc_replace(res, metadata=meta)


@dataclass(frozen=True, slots=True)
class StreamInspection:
    """Unified result of progressive-peek and optional container unwrapping on a binary stream."""

    data: bytes
    name: str
    is_complete: bool
    exceeded: bool
    unwrapped: UnwrappedContainer | None = None
    container_kind: str | None = None
    error: str | None = None


def inspect_stream(
    stream: BinaryIO,
    *,
    name: str,
    limit: int,
    read_cap: int,
    restore_position: bool,
    classifier: Callable[[str, bytes], bool],
    known_extensions: tuple[str, ...],
    item_label: str = "module",
    initial_bytes: int = 4096,
    extended_bytes: int = 65536,
    should_extend: Callable[[bytes], bool] | None = None,
    accept_prefix: Callable[[bytes], bool] | None = None,
    should_read_full: Callable[[bytes], bool] | None = None,
) -> StreamInspection:
    """Read or progressively peek ``stream``, unwrapping compressed containers if detected.

    Shared by module detection/probing (``probe.py``) and standalone instrument
    detection/probing (``instruments.py``) to avoid duplicating stream/container logic.
    """
    if not _io._is_seekable(stream):
        detected_container: list[str] = []
        try:
            payload, unwrapped = read_unwrapped_source(
                stream,
                filename=name,
                max_decompressed_bytes=limit,
                max_raw_bytes=read_cap,
                classifier=classifier,
                known_extensions=known_extensions,
                item_label=item_label,
                detected_container=detected_container,
            )
        except _RawSizeExceededError as exc:
            return StreamInspection(
                data=exc.head,
                name=name,
                is_complete=False,
                exceeded=True,
                container_kind=detected_container[0] if detected_container else None,
            )
        except (FormatError, UnsupportedFormatError) as exc:
            return StreamInspection(
                data=b"",
                name=name,
                is_complete=False,
                exceeded=False,
                container_kind=detected_container[0] if detected_container else None,
                error=str(exc),
            )
        inner_name = (unwrapped.inner_filename or name) if unwrapped is not None else name
        return StreamInspection(
            data=unwrapped.data if unwrapped is not None else payload,
            name=inner_name,
            is_complete=True,
            exceeded=False,
            unwrapped=unwrapped,
            container_kind=unwrapped.container if unwrapped is not None else None,
        )

    def _default_should_read_full(head: bytes) -> bool:
        if detect_container_kind(head, name) is not None:
            return False
        return True if should_read_full is None else should_read_full(head)

    data, is_complete, exceeded = _io.peek_progressive(
        stream,
        initial_bytes=initial_bytes,
        extended_bytes=extended_bytes,
        should_extend=should_extend,
        accept_prefix=accept_prefix,
        should_read_full=_default_should_read_full,
        max_total_bytes=read_cap,
    )
    # If accept_prefix matched early, return immediately without container unwrapping.
    if not is_complete and not exceeded and accept_prefix is not None and detect_container_kind(data, name) is None:
        return StreamInspection(data=data, name=name, is_complete=False, exceeded=False)

    container_kind = detect_container_kind(data, name)
    if container_kind is not None:
        try:
            if is_complete:
                unwrapped = unwrap_bytes(
                    data,
                    filename=name,
                    max_decompressed_bytes=limit,
                    classifier=classifier,
                    known_extensions=known_extensions,
                    item_label=item_label,
                )
            else:
                unwrapped = unwrap_source(
                    stream,
                    filename=name,
                    max_decompressed_bytes=limit,
                    restore_position=restore_position,
                    classifier=classifier,
                    known_extensions=known_extensions,
                    item_label=item_label,
                )
        except (FormatError, UnsupportedFormatError) as exc:
            return StreamInspection(
                data=data,
                name=name,
                is_complete=is_complete,
                exceeded=exceeded,
                container_kind=container_kind,
                error=str(exc),
            )
        if unwrapped is None:
            return StreamInspection(
                data=data,
                name=name,
                is_complete=is_complete,
                exceeded=exceeded,
                container_kind=container_kind,
                error="Failed to extract compressed container.",
            )
        return StreamInspection(
            data=unwrapped.data,
            name=unwrapped.inner_filename or name,
            is_complete=True,
            exceeded=False,
            unwrapped=unwrapped,
            container_kind=unwrapped.container,
        )

    return StreamInspection(data=data, name=name, is_complete=is_complete, exceeded=exceeded)
