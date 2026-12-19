"""Automatic format detection and Song loading helpers."""

from __future__ import annotations

import io
import os
from typing import BinaryIO

from . import _containers, _io, probe as _probe
from ._binary import DEFAULT_MAX_DECOMPRESSED_BYTES, DEFAULT_MAX_INPUT_BYTES
from .errors import FormatError, UnsupportedFormatError
from .song import Song

__all__ = ["load_song", "load_song_from_bytes"]


def load_song(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> Song:
    """Detect the module format, instantiate the matching :class:`Song` subclass, and load it.

    Enforces two distinct safety bounds:

    - ``max_input_bytes`` (64 MiB default): caps the raw input bytes read from
      ``source`` (whether uncompressed or compressed) before decompression or
      parsing.
    - ``max_decompressed_bytes`` (64 MiB default): caps the decompressed payload
      produced by transparent ``.gz``, ``.bz2``, ``.xz``/``.lzma``, ``.zip``, or
      internal format decompression.

    Reads paths and binary streams once (no seeking required). For binary streams,
    an explicit ``filename`` hint always wins over ``stream.name``.
    """
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    _probe._ensure_builtins_registered()
    name = _io.detection_name(source, filename)
    label = name or "<stream>"

    data, unwrapped = _containers.read_unwrapped_source(
        source,
        filename=name,
        max_decompressed_bytes=limit,
        max_raw_bytes=raw_limit,
        classifier=_probe._is_probable_module_prefix,
        known_extensions=_probe._known_module_extensions(),
    )
    inner_name = (unwrapped.inner_filename or name) if unwrapped is not None else name

    detected = _probe._detect_format_for_load(inner_name, data)
    if detected is None:
        raise FormatError(f"Unrecognized chip-tracker module format: {label!r}.")

    spec = _probe._BY_NAME[detected]
    if spec.factory is None:
        result = _probe._probe_data(label, data, inner_name, _allow_container=False)
        details = "; ".join(result.errors) if result.errors else "format loader is not implemented."
        raise UnsupportedFormatError(f"Unsupported {detected.upper()} module ({label!r}): {details}")

    song = spec.factory()
    prev_limit = song._max_decompressed_bytes
    prev_raw_limit = song._max_input_bytes
    song._preloaded = (source, data)
    song._max_decompressed_bytes = limit
    song._max_input_bytes = raw_limit
    try:
        song.load(source, filename=inner_name)
    finally:
        song._preloaded = None
        song._max_decompressed_bytes = prev_limit
        song._max_input_bytes = prev_raw_limit
    return song


def load_song_from_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> Song:
    """Load a chip-tracker module (or compressed single-module container) from in-memory bytes."""
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    _containers.check_raw_bytes_limit(data, raw_limit, "module")
    return load_song(
        io.BytesIO(_io.as_payload(data)),
        filename=filename,
        max_decompressed_bytes=max_decompressed_bytes,
        max_input_bytes=raw_limit,
    )
