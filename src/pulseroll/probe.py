"""Two-stage format detection and lightweight header probing."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, BinaryIO

from . import _io

if TYPE_CHECKING:
    from .song import Song

__all__ = [
    "ProbeResult",
    "detect_format",
    "detect_format_from_bytes",
    "probe_bytes",
    "probe_file",
]


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Structured result returned by :func:`probe_file` and :func:`probe_bytes`."""

    path: str
    detected_format: str | None
    supported: bool
    loader: str | None
    warnings: tuple[str, ...]
    errors: tuple[str, ...]
    metadata: dict[str, object]


@dataclass(frozen=True, slots=True)
class _FormatSpec:
    """Internal registration entry for two-stage format detection and loading."""

    name: str
    loader_name: str
    extensions: tuple[str, ...]
    check_valid: Callable[[bytes], bool]
    check_damaged: Callable[[bytes], bool]
    probe: Callable[[str, bytes], ProbeResult]
    factory: Callable[[], Song] | None = None


_REGISTRY: list[_FormatSpec] = []
_BY_NAME: dict[str, _FormatSpec] = {}
_BUILTINS_LOADED: bool = False


def _register_format(spec: _FormatSpec) -> None:
    if spec.name in _BY_NAME:
        _REGISTRY[:] = [s for s in _REGISTRY if s.name != spec.name]
    _REGISTRY.append(spec)
    _BY_NAME[spec.name] = spec


def _ensure_builtins_registered() -> None:
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True
    from . import formats

    formats.register_all()


def _detection_name(source: object, filename: str) -> str:
    if _io.is_reader(source):
        return _io.stream_name(source, filename)
    if filename:
        return os.fsdecode(filename)
    if isinstance(source, (str, bytes, os.PathLike)):
        return os.fsdecode(source)
    return ""


def _detect_format_from_data(name: str, data: bytes) -> str | None:
    """Two-stage format detection:

    1. Validate full header integrity across all registered formats.
    2. Only if no format validates cleanly, check damaged signatures so probe
       can report why the file is corrupt.
    3. Finally fall back to extension matching.
    """
    _ensure_builtins_registered()

    # Stage 1: valid full-header matches
    for spec in _REGISTRY:
        if spec.check_valid(data):
            return spec.name

    # Stage 2: damaged signature fallback
    for spec in _REGISTRY:
        if spec.check_damaged(data):
            return spec.name

    # Stage 3: filename extension fallback
    lower = name.lower()
    if lower:
        for spec in _REGISTRY:
            if lower.endswith(spec.extensions):
                return spec.name
    return None


def _probe_data(display_path: str, data: bytes, name: str) -> ProbeResult:
    _ensure_builtins_registered()
    detected = _detect_format_from_data(name, data)
    if detected is None:
        return ProbeResult(
            path=display_path,
            detected_format=None,
            supported=False,
            loader=None,
            warnings=(),
            errors=("Unrecognized tracker module format.",),
            metadata={},
        )
    spec = _BY_NAME[detected]
    res = spec.probe(name or display_path, data)
    if res.path != display_path:
        res = replace(res, path=display_path)
    return res


def detect_format(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str = "",
) -> str | None:
    """Detect chip-tracker module format from a path or readable binary stream.

    A seekable stream is restored to its original position. For a stream, an
    explicit ``filename`` hint takes precedence over ``stream.name``.
    """
    data = _io.peek(source)
    return _detect_format_from_data(_detection_name(source, filename), data)


def detect_format_from_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str = "",
) -> str | None:
    """Detect chip-tracker module format from raw in-memory bytes."""
    return _detect_format_from_data(os.fsdecode(filename), _io.as_payload(data))


def probe_file(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str = "",
) -> ProbeResult:
    """Inspect a module file or binary stream without performing a full load."""
    data = _io.peek(source)
    name = _detection_name(source, filename)
    if _io.is_reader(source):
        display = _io.stream_name(source, filename)
    elif isinstance(source, (str, bytes, os.PathLike)):
        display = os.fsdecode(source)
    else:
        display = name
    return _probe_data(display, data, name)


def probe_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str = "",
) -> ProbeResult:
    """Inspect an in-memory module payload without performing a full load."""
    name = os.fsdecode(filename)
    return _probe_data(name, _io.as_payload(data), name)
