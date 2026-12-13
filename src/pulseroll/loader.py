"""Automatic format detection and Song loading helpers."""

from __future__ import annotations

import io
import os
from typing import BinaryIO

from . import _io, probe as _probe
from .errors import FormatError, UnsupportedFormatError
from .song import Song

__all__ = ["load_song", "load_song_from_bytes"]


def load_song(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str = "",
) -> Song:
    """Detect the module format, instantiate the matching :class:`Song` subclass, and load it.

    Reads paths and binary streams once (no seeking required). For binary streams,
    an explicit ``filename`` hint always wins over ``stream.name``.
    """
    _probe._ensure_builtins_registered()
    if _io.is_reader(source):
        data = _io.read(source)
        name = _io.stream_name(source, filename)
        label = name or "<stream>"
    else:
        data = _io.read(source)
        name = os.fsdecode(source) if isinstance(source, (str, bytes, os.PathLike)) else ""
        label = name or "<stream>"

    detected = _probe._detect_format_from_data(name, data)
    if detected is None:
        raise FormatError(f"Unrecognized chip-tracker module format: {label!r}.")

    result = _probe._probe_data(label, data, name)
    if not result.supported:
        details = "; ".join(result.errors) if result.errors else "unsupported module variant."
        raise UnsupportedFormatError(f"Unsupported {detected.upper()} module ({label!r}): {details}")

    spec = _probe._BY_NAME[detected]
    song = spec.factory()
    song._preloaded = (source, data)
    try:
        song.load(source, filename=filename)
    finally:
        song._preloaded = None
    return song


def load_song_from_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str = "",
) -> Song:
    """Load a chip-tracker module from in-memory bytes."""
    return load_song(io.BytesIO(_io.as_payload(data)), filename=filename)
