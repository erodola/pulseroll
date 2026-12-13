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
    data = _io.read(source)
    name = _probe._detection_name(source, filename)
    label = name or "<stream>"

    detected = _probe._detect_format_from_data(name, data)
    if detected is None:
        raise FormatError(f"Unrecognized chip-tracker module format: {label!r}.")

    spec = _probe._BY_NAME[detected]
    if spec.factory is None:
        result = _probe._probe_data(label, data, name)
        details = "; ".join(result.errors) if result.errors else "format loader is not implemented."
        raise UnsupportedFormatError(f"Unsupported {detected.upper()} module ({label!r}): {details}")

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
