"""Unified path, binary stream, and in-memory bytes I/O helpers.

A source is treated as a readable binary file object when it has a ``read``
method (a target as a writable binary file object when it has ``write``).
Paths (``str``, ``bytes``, ``os.PathLike``) are opened in binary mode.
Explicit ``filename`` hints always take precedence over ``stream.name``.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from typing import BinaryIO, TypeGuard

__all__: list[str] = []


def is_reader(source: object) -> TypeGuard[BinaryIO]:
    """Return True if ``source`` is a readable file object rather than a path."""
    return callable(getattr(source, "read", None))


def is_writer(target: object) -> TypeGuard[BinaryIO]:
    """Return True if ``target`` is a writable file object rather than a path."""
    return callable(getattr(target, "write", None))


def _is_seekable(stream: object) -> bool:
    """Return True if ``stream`` supports seeking (e.g. ZIP members have ``seek`` but are not seekable)."""
    seekable = getattr(stream, "seekable", None)
    if not callable(seekable):
        return False
    try:
        return bool(seekable())
    except (OSError, ValueError):
        return False


def coerce_filename(filename: str | os.PathLike[str] | bytes | None) -> str:
    """Normalize an optional filename hint, treating ``None`` as ``""``."""
    if filename is None or filename == "" or filename == b"":
        return ""
    return os.fsdecode(filename)


def stream_name(stream: object, filename: str | os.PathLike[str] | bytes | None = None) -> str:
    """Return the effective file name for a stream.

    An explicit ``filename`` hint always wins over ``stream.name``. Returns
    ``""`` when neither provides a path-like name (e.g. ``io.BytesIO`` or an
    integer file descriptor).
    """
    hint = coerce_filename(filename)
    if hint:
        return hint
    name = getattr(stream, "name", None)
    if isinstance(name, (str, bytes, os.PathLike)):
        return os.fsdecode(name)
    return ""


def label(source: object, filename: str | os.PathLike[str] | bytes | None = None) -> str:
    """Return a human-readable identifier for ``source`` in diagnostics and error messages."""
    if is_reader(source) or is_writer(source):
        return stream_name(source, filename) or "<stream>"
    if isinstance(source, (str, bytes, os.PathLike)):
        return os.fsdecode(source)
    return repr(source)


def detection_name(source: object, filename: str | os.PathLike[str] | bytes | None) -> str:
    """Return the effective filename hint for format detection across paths and streams."""
    if is_reader(source):
        return stream_name(source, filename)
    if isinstance(source, bytes) and b"\x00" in source:
        _validate_path_source(source)
    hint = coerce_filename(filename)
    if hint:
        return hint
    if isinstance(source, (str, bytes, os.PathLike)):
        return os.fsdecode(source)
    return ""


def _coerce_stream_bytes(data: object, stream: object) -> bytes:
    if isinstance(data, bytes):
        return data
    if isinstance(data, (bytearray, memoryview)):
        return bytes(data)
    raise TypeError(
        f"Expected a binary file object, but {type(stream).__name__}.read() returned "
        f"{type(data).__name__} (open the stream in binary mode, 'rb')."
    )


def _validate_path_source(
    source: object, *, writable: bool = False
) -> str | bytes | os.PathLike[str] | os.PathLike[bytes]:
    if isinstance(source, bytes) and b"\x00" in source:
        if writable:
            raise ValueError("Expected a filesystem path or writable binary stream, not raw bytes containing NUL bytes.")
        raise ValueError(
            "Expected a filesystem path or readable binary stream, not raw binary bytes containing NUL bytes; "
            "use load_song_from_bytes(), load_instrument_from_bytes(), probe_bytes(), "
            "probe_instrument_bytes(), or io.BytesIO()."
        )
    if not isinstance(source, (str, bytes, os.PathLike)):
        mode = "writable" if writable else "readable"
        raise TypeError(f"Expected a path or {mode} binary stream, got {type(source).__name__}.")
    return source


def read(source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> bytes:
    """Read all bytes from a filesystem path or a readable binary stream (from its current position)."""
    if is_reader(source):
        return _coerce_stream_bytes(source.read(), source)
    path = _validate_path_source(source)
    with open(path, "rb") as handle:
        return handle.read()


def _regular_file_size(handle: BinaryIO) -> int:
    """Return byte size for regular files, or ``-1`` for FIFOs, pipes, sockets, and virtual files."""
    try:
        st = os.fstat(handle.fileno())
    except OSError:
        return -1
    return st.st_size if stat.S_ISREG(st.st_mode) else -1


_READ_EXACT_CHUNK = 262_144


def _read_exact(stream: BinaryIO, target: int, *, chunk_hint: int | None = None) -> tuple[bytes, bool]:
    """Read up to ``target`` bytes from ``stream``, looping over bounded chunks until target or EOF.

    Bounding each individual ``read()`` call avoids CPython's ``BufferedReader``
    pre-allocating a multi-megabyte buffer for small files when ``target`` is a
    large safety cap. Returns ``(data, reached_eof)``.
    """
    if target == 0:
        return b"", False
    step = _READ_EXACT_CHUNK if chunk_hint is None else max(4096, min(chunk_hint, _READ_EXACT_CHUNK))
    first_want = target if target <= step else step
    first = _coerce_stream_bytes(stream.read(first_want), stream)
    if len(first) == 0:
        return b"", True
    if len(first) >= target:
        return first, False
    buf = bytearray(first)
    while len(buf) < target:
        rem = target - len(buf)
        want = rem if rem <= _READ_EXACT_CHUNK else _READ_EXACT_CHUNK
        chunk = _coerce_stream_bytes(stream.read(want), stream)
        if not chunk:
            return bytes(buf), True
        buf.extend(chunk)
    return bytes(buf), False


def peek(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    max_bytes: int | None = None,
) -> bytes:
    """Read up to ``max_bytes`` (or all bytes if ``None``) from ``source``, restoring seekable streams."""
    if max_bytes is not None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int):
            raise TypeError(f"Expected int or None for max_bytes, got {type(max_bytes).__name__}.")
        if max_bytes < 0:
            raise ValueError(f"max_bytes must be >= 0, got {max_bytes}.")
    if not is_reader(source):
        if max_bytes is None:
            return read(source)
        path = _validate_path_source(source)
        buf_size = max(2, min(max_bytes, 65536)) if max_bytes > 0 else -1
        with open(path, "rb", buffering=buf_size) as handle:
            st_size = _regular_file_size(handle)
            want = min(st_size, max_bytes) if st_size >= 0 else max_bytes
            data, _ = _read_exact(handle, want)
            return data
    position: int | None = source.tell() if _is_seekable(source) else None
    try:
        if max_bytes is None:
            return _coerce_stream_bytes(source.read(), source)
        data, _ = _read_exact(source, max_bytes)
        return data
    finally:
        if position is not None:
            source.seek(position)


def _peek_progressive_stream(
    stream: BinaryIO,
    *,
    known_size: int,
    allow_extend: bool,
    check_concurrent_growth: bool,
    initial_bytes: int,
    extended_bytes: int,
    should_extend: Callable[[bytes], bool] | None,
    accept_prefix: Callable[[bytes], bool] | None,
    should_read_full: Callable[[bytes], bool] | None,
    max_total_bytes: int | None,
) -> tuple[bytes, bool, bool]:
    """Single-path progressive reader shared across paths, seekable streams, and non-seekable streams."""
    if max_total_bytes is not None and known_size > max_total_bytes:
        head_cap = min(initial_bytes, max_total_bytes)
        head, _ = _read_exact(stream, head_cap) if head_cap > 0 else (b"", False)
        return head, False, True

    if 0 <= known_size <= initial_bytes and check_concurrent_growth:
        if known_size == 0:
            return b"", True, False
        data, _ = _read_exact(stream, known_size)
        return data, True, False

    first_want = initial_bytes if max_total_bytes is None else min(initial_bytes, max_total_bytes + 1)
    head, eof = _read_exact(stream, first_want)
    if max_total_bytes is not None and len(head) > max_total_bytes:
        return head[:max_total_bytes], False, True
    if eof:
        return head, True, False
    if max_total_bytes is not None and known_size > max_total_bytes:
        return head, False, True
    if accept_prefix is not None and accept_prefix(head):
        return head, False, False

    if allow_extend and should_extend is not None and extended_bytes > initial_bytes and should_extend(head):
        extra_want = extended_bytes - len(head)
        if known_size >= 0:
            extra_want = min(extra_want, max(0, known_size - len(head)))
        extra, eof2 = _read_exact(stream, extra_want) if extra_want > 0 else (b"", True)
        head = head + extra
        if eof2 or (known_size >= 0 and len(head) >= known_size):
            return head, True, False
        if accept_prefix is not None and accept_prefix(head):
            return head, False, False

    if should_read_full is not None and not should_read_full(head):
        return head, False, False

    if max_total_bytes is not None:
        rem_limit = max_total_bytes - len(head) + 1
        if rem_limit <= 0:
            return head, False, True
        if known_size >= len(head):
            exact_rem = known_size - len(head)
            tail = b""
            if exact_rem > 0:
                tail, eof_exact = _read_exact(stream, exact_rem)
                if eof_exact or not check_concurrent_growth:
                    return (head + tail) if tail else head, True, False
            if not check_concurrent_growth:
                return (head + tail) if tail else head, True, False
            # Probe EOF with 1 byte so FileIO does not pre-allocate a 256 KiB buffer.
            probe_byte = _coerce_stream_bytes(stream.read(1), stream)
            if not probe_byte:
                return (head + tail) if tail else head, True, False
            # File grew concurrently; read remaining bytes up to max_total_bytes.
            rem_after = max_total_bytes - len(head) - len(tail) - len(probe_byte) + 1
            if rem_after <= 0:
                return head, False, True
            extra_tail, eof_grow = _read_exact(stream, rem_after)
            full = head + tail + probe_byte + extra_tail
            if not eof_grow and len(full) > max_total_bytes:
                return head, False, True
            return full, True, False
        tail, eof3 = _read_exact(stream, rem_limit)
        if not eof3 and len(head) + len(tail) > max_total_bytes:
            return head, False, True
        return (head + tail) if tail else head, True, False

    tail = _coerce_stream_bytes(stream.read(), stream)
    return (head + tail) if tail else head, True, False


def peek_progressive(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    initial_bytes: int = 4096,
    extended_bytes: int = 65536,
    should_extend: Callable[[bytes], bool] | None = None,
    accept_prefix: Callable[[bytes], bool] | None = None,
    should_read_full: Callable[[bytes], bool] | None = None,
    max_total_bytes: int | None = None,
) -> tuple[bytes, bool, bool]:
    """Read ``source`` progressively in one open/seek, stopping early if ``accept_prefix`` matches.

    Returns ``(data, is_complete, exceeded_max)`` where:
    - ``is_complete`` is True if ``data`` contains the entire source payload (EOF reached).
    - ``exceeded_max`` is True if the source exceeds ``max_total_bytes`` (reading stopped early).
    """
    if not is_reader(source):
        path = _validate_path_source(source)
        buf_size = max(2, initial_bytes) if initial_bytes > 0 else -1
        with open(path, "rb", buffering=buf_size) as handle:
            return _peek_progressive_stream(
                handle,
                known_size=_regular_file_size(handle),
                allow_extend=True,
                check_concurrent_growth=True,
                initial_bytes=initial_bytes,
                extended_bytes=extended_bytes,
                should_extend=should_extend,
                accept_prefix=accept_prefix,
                should_read_full=should_read_full,
                max_total_bytes=max_total_bytes,
            )

    if not _is_seekable(source):
        return _peek_progressive_stream(
            source,
            known_size=-1,
            allow_extend=False,
            check_concurrent_growth=False,
            initial_bytes=initial_bytes,
            extended_bytes=extended_bytes,
            should_extend=should_extend,
            accept_prefix=accept_prefix,
            should_read_full=should_read_full,
            max_total_bytes=max_total_bytes,
        )

    position = source.tell()
    try:
        stream_rem = -1
        if max_total_bytes is not None:
            try:
                end_pos = source.seek(0, os.SEEK_END)
                if isinstance(end_pos, int) and end_pos >= position:
                    stream_rem = end_pos - position
            except OSError:
                stream_rem = -1
            finally:
                source.seek(position)
        return _peek_progressive_stream(
            source,
            known_size=stream_rem,
            allow_extend=True,
            check_concurrent_growth=False,
            initial_bytes=initial_bytes,
            extended_bytes=extended_bytes,
            should_extend=should_extend,
            accept_prefix=accept_prefix,
            should_read_full=should_read_full,
            max_total_bytes=max_total_bytes,
        )
    finally:
        source.seek(position)


def write(
    target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    data: bytes | bytearray | memoryview,
) -> None:
    """Write ``data`` completely to a filesystem path or a writable binary stream."""
    payload = as_payload(data)
    if not is_writer(target):
        path = _validate_path_source(target, writable=True)
        with open(path, "wb") as handle:
            handle.write(payload)
        return
    view = memoryview(payload)
    while view:
        written = target.write(view)
        if written is None or written >= len(view):
            break
        if written <= 0:
            raise OSError(f"{type(target).__name__}.write() accepted 0 of {len(view)} remaining bytes.")
        view = view[written:]


def as_payload(data: object) -> bytes:
    """Validate and return an in-memory binary payload as ``bytes``."""
    if isinstance(data, bytes):
        return data
    if isinstance(data, (bytearray, memoryview)):
        return bytes(data)
    raise TypeError(f"Expected bytes, bytearray, or memoryview, got {type(data).__name__}.")
