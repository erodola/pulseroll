"""Unified path, binary stream, and in-memory bytes I/O helpers.

A source is treated as a readable binary file object when it has a ``read``
method (a target as a writable binary file object when it has ``write``).
Paths (``str``, ``bytes``, ``os.PathLike``) are opened in binary mode.
Explicit ``filename`` hints always take precedence over ``stream.name``.
"""

from __future__ import annotations

import os
from typing import BinaryIO, TypeGuard

__all__: list[str] = []

PathOrStream = str | os.PathLike[str] | BinaryIO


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


def stream_name(stream: object, filename: str | os.PathLike[str] | bytes = "") -> str:
    """Return the effective file name for a stream.

    An explicit ``filename`` hint always wins over ``stream.name``. Returns
    ``""`` when neither provides a path-like name (e.g. ``io.BytesIO`` or an
    integer file descriptor).
    """
    if filename:
        return os.fsdecode(filename)
    name = getattr(stream, "name", None)
    if isinstance(name, (str, bytes, os.PathLike)):
        return os.fsdecode(name)
    return ""


def label(source: object, filename: str | os.PathLike[str] | bytes = "") -> str:
    """Return a human-readable identifier for ``source`` in diagnostics and error messages."""
    if is_reader(source) or is_writer(source):
        return stream_name(source, filename) or "<stream>"
    if isinstance(source, (str, bytes, os.PathLike)):
        return os.fsdecode(source)
    return repr(source)


def _coerce_stream_bytes(data: object, stream: object) -> bytes:
    if isinstance(data, bytes):
        return data
    if isinstance(data, (bytearray, memoryview)):
        return bytes(data)
    raise TypeError(
        f"Expected a binary file object, but {type(stream).__name__}.read() returned "
        f"{type(data).__name__} (open the stream in binary mode, 'rb')."
    )


def read(source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> bytes:
    """Read all bytes from a filesystem path or a readable binary stream (from its current position)."""
    if is_reader(source):
        return _coerce_stream_bytes(source.read(), source)
    if not isinstance(source, (str, bytes, os.PathLike)):
        raise TypeError(f"Expected a path or readable binary stream, got {type(source).__name__}.")
    with open(source, "rb") as handle:
        return handle.read()


def peek(source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> bytes:
    """Read all bytes from ``source``, restoring a seekable stream's original position."""
    if not is_reader(source):
        return read(source)
    position: int | None = source.tell() if _is_seekable(source) else None
    try:
        return _coerce_stream_bytes(source.read(), source)
    finally:
        if position is not None:
            source.seek(position)


def write(
    target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    data: bytes | bytearray | memoryview,
) -> None:
    """Write ``data`` completely to a filesystem path or a writable binary stream."""
    payload = as_payload(data)
    if not is_writer(target):
        if not isinstance(target, (str, bytes, os.PathLike)):
            raise TypeError(f"Expected a path or writable binary stream, got {type(target).__name__}.")
        with open(target, "wb") as handle:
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
