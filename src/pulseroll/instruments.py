"""Standalone chip instrument and patch detection, probing, and loading.

Supports format-native standalone patch files without forcing a lowest-common-
denominator wrapper:

- ``.fui``: Furnace instrument (:class:`~pulseroll.FurnaceInstrument`)
- ``.fti``: FamiTracker / 0CC / Dn-FamiTracker instrument (:class:`~pulseroll.FTMInstrument`)
- ``.dmp``: DefleMask preset (:class:`~pulseroll.DMFInstrument`)
- ``.bti``: BambooTracker instrument (:class:`~pulseroll.BTMInstrument`)
- ``.ins``: GoatTracker 2 SID instrument (:class:`~pulseroll.GoatInstrument`)
- ``.a2i``: AdLib Tracker II instrument (:class:`~pulseroll.A2MInstrument`)
- ``.sbi``: Sound Blaster OPL2/OPL3 instrument (:class:`~pulseroll.SBIInstrument`)
- ``.ibk``: Sound Blaster 128-patch OPL2 bank (:class:`~pulseroll.IBKBank`)
"""

from __future__ import annotations

import io
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, BinaryIO

from . import _containers, _io
from ._binary import DEFAULT_MAX_DECOMPRESSED_BYTES, DEFAULT_MAX_INPUT_BYTES
from .errors import FormatError, UnsupportedFormatError

__all__ = [
    "InstrumentProbeResult",
    "detect_instrument_format",
    "detect_instrument_format_from_bytes",
    "load_instrument",
    "load_instrument_from_bytes",
    "probe_instrument",
    "probe_instrument_bytes",
]


@dataclass(frozen=True, slots=True)
class InstrumentProbeResult:
    """Structured result returned by :func:`probe_instrument` and :func:`probe_instrument_bytes`."""

    path: str
    detected_format: str | None
    supported: bool
    loader: str | None
    warnings: tuple[str, ...]
    errors: tuple[str, ...]
    metadata: dict[str, object]


@dataclass(frozen=True, slots=True)
class _InstrumentFormatSpec:
    name: str
    loader_name: str
    extensions: tuple[str, ...]
    has_magic: bool
    check_valid: Callable[[bytes, str], bool]
    check_damaged: Callable[[bytes, str], bool]
    probe: Callable[[str, bytes], InstrumentProbeResult]
    load: Callable[[bytes, str], Any]
    probe_bounded: Callable[[str, bytes, int], InstrumentProbeResult] | None = None
    load_bounded: Callable[[bytes, str, int], Any] | None = None


_REGISTRY: list[_InstrumentFormatSpec] = []
_BY_NAME: dict[str, _InstrumentFormatSpec] = {}
_BUILTINS_LOADED: bool = False
_BUILTINS_LOCK = threading.RLock()


def _register_instrument_format(spec: _InstrumentFormatSpec) -> None:
    if spec.name in _BY_NAME:
        _REGISTRY[:] = [s for s in _REGISTRY if s.name != spec.name]
    _REGISTRY.append(spec)
    _BY_NAME[spec.name] = spec


def _ensure_builtins_registered() -> None:
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    with _BUILTINS_LOCK:
        if _BUILTINS_LOADED:
            return
        from .formats import register_instrument_formats

        register_instrument_formats()
        _BUILTINS_LOADED = True


def _known_instrument_extensions() -> tuple[str, ...]:
    _ensure_builtins_registered()
    exts: list[str] = []
    for spec in _REGISTRY:
        exts.extend(spec.extensions)
    return tuple(exts)


def _is_probable_instrument_prefix(name: str, data: bytes) -> bool:
    _ensure_builtins_registered()
    for spec in _REGISTRY:
        if spec.has_magic and (spec.check_damaged(data, name) or spec.check_valid(data, name)):
            return True
    lower = name.lower()
    if lower:
        for spec in _REGISTRY:
            if lower.endswith(spec.extensions):
                return True
    return False


def _read_instrument_source_bytes(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_raw_bytes: int | None = DEFAULT_MAX_INPUT_BYTES,
    detected_container: list[str] | None = None,
) -> tuple[bytes, _containers.UnwrappedContainer | None, str]:
    """Read an instrument path/stream once, streaming compressed containers within ``max_decompressed_bytes``."""
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = None if max_raw_bytes is None else _containers.validate_max_input_bytes(max_raw_bytes)
    _ensure_builtins_registered()
    name = _io.detection_name(source, filename)
    payload, unwrapped = _containers.read_unwrapped_source(
        source,
        filename=name,
        max_decompressed_bytes=limit,
        max_raw_bytes=raw_limit,
        classifier=_is_probable_instrument_prefix,
        known_extensions=_known_instrument_extensions(),
        item_label="instrument",
        detected_container=detected_container,
    )
    inner_name = (unwrapped.inner_filename or name) if unwrapped is not None else name
    return payload, unwrapped, inner_name


def _unwrap_instrument_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> bytes:
    """Unwrap compressed single-instrument bytes (used by per-class ``from_bytes``)."""
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    _containers.check_raw_bytes_limit(data, raw_limit, "instrument")
    _ensure_builtins_registered()
    raw = _io.as_payload(data)
    unwrapped = _containers.unwrap_bytes(
        raw,
        filename=_io.coerce_filename(filename),
        max_decompressed_bytes=limit,
        classifier=_is_probable_instrument_prefix,
        known_extensions=_known_instrument_extensions(),
        item_label="instrument",
    )
    return unwrapped.data if unwrapped is not None else raw


def _detect_from_data(
    name: str,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    _allow_container: bool = True,
) -> str | None:
    _ensure_builtins_registered()

    if _allow_container and _containers.detect_container_kind(data, name) is not None:
        try:
            unwrapped = _containers.unwrap_bytes(
                data,
                filename=name,
                max_decompressed_bytes=max_decompressed_bytes,
                classifier=_is_probable_instrument_prefix,
                known_extensions=_known_instrument_extensions(),
                item_label="instrument",
            )
        except (FormatError, UnsupportedFormatError):
            return None
        if unwrapped is not None:
            data = unwrapped.data
            name = unwrapped.inner_filename or name

    # Stage 1a: valid magic-header formats first (never shadowed by headerless formats like .dmp)
    for spec in _REGISTRY:
        if spec.has_magic and spec.check_valid(data, name):
            return spec.name

    # Stage 1b: valid headerless formats (e.g. .dmp)
    for spec in _REGISTRY:
        if not spec.has_magic and spec.check_valid(data, name):
            return spec.name

    # Stage 2: damaged magic-header formats
    for spec in _REGISTRY:
        if spec.has_magic and spec.check_damaged(data, name):
            return spec.name

    # Stage 3: filename extension fallback
    lower = name.lower()
    if lower:
        for spec in _REGISTRY:
            if lower.endswith(spec.extensions):
                return spec.name
    return None


def _probe_data(
    display_path: str,
    data: bytes,
    name: str,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    _allow_container: bool = True,
) -> InstrumentProbeResult:
    _ensure_builtins_registered()

    container_kind = _containers.detect_container_kind(data, name) if _allow_container else None
    archive_member: str | None = None
    if container_kind is not None:
        try:
            unwrapped = _containers.unwrap_bytes(
                data,
                filename=name,
                max_decompressed_bytes=max_decompressed_bytes,
                classifier=_is_probable_instrument_prefix,
                known_extensions=_known_instrument_extensions(),
                item_label="instrument",
            )
        except (FormatError, UnsupportedFormatError) as exc:
            return InstrumentProbeResult(
                path=display_path,
                detected_format=None,
                supported=False,
                loader=None,
                warnings=(),
                errors=(str(exc),),
                metadata={"container": container_kind},
            )
        if unwrapped is not None:
            data = unwrapped.data
            name = unwrapped.inner_filename or name
            archive_member = unwrapped.archive_member

    def _finalize(res: InstrumentProbeResult) -> InstrumentProbeResult:
        if res.path != display_path:
            res = replace(res, path=display_path)
        if container_kind is not None:
            res = _containers.attach_container_meta(res, container_kind, archive_member)
        return res

    def _run_probe(spec: _InstrumentFormatSpec) -> InstrumentProbeResult:
        if spec.probe_bounded is not None:
            return spec.probe_bounded(name or display_path, data, max_decompressed_bytes)
        return spec.probe(name or display_path, data)

    first_damaged: InstrumentProbeResult | None = None
    for spec in _REGISTRY:
        if not spec.has_magic:
            continue
        if not spec.check_damaged(data, name):
            continue
        res = _run_probe(spec)
        if res.supported:
            return _finalize(res)
        if first_damaged is None:
            first_damaged = res

    if first_damaged is not None:
        return _finalize(first_damaged)

    for spec in _REGISTRY:
        if spec.has_magic:
            continue
        if spec.check_valid(data, name):
            return _finalize(_run_probe(spec))

    lower = name.lower()
    if lower:
        for spec in _REGISTRY:
            if lower.endswith(spec.extensions):
                return _finalize(_run_probe(spec))

    meta: dict[str, object] = {}
    if container_kind is not None:
        meta["container"] = container_kind
        if archive_member is not None:
            meta["archive_member"] = archive_member
    return InstrumentProbeResult(
        path=display_path,
        detected_format=None,
        supported=False,
        loader=None,
        warnings=(),
        errors=("Unrecognized standalone instrument or patch format.",),
        metadata=meta,
    )


def _detect_instrument_stream(
    stream: BinaryIO,
    *,
    name: str,
    limit: int,
    raw_limit: int,
    restore_position: bool,
) -> str | None:
    insp = _containers.inspect_stream(
        stream,
        name=name,
        limit=limit,
        read_cap=raw_limit,
        restore_position=restore_position,
        classifier=_is_probable_instrument_prefix,
        known_extensions=_known_instrument_extensions(),
        item_label="instrument",
    )
    if insp.error is not None or insp.exceeded:
        return None
    return _detect_from_data(insp.name, insp.data, max_decompressed_bytes=limit, _allow_container=False)


def detect_instrument_format(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> str | None:
    """Detect standalone chip instrument/patch format from a path or readable binary stream.

    A seekable stream is restored to its original position. Explicit ``filename``
    hints always take precedence over ``stream.name``.
    """
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    name = _io.detection_name(source, filename)

    if not _io.is_reader(source):
        path = _io._validate_path_source(source)
        with open(path, "rb", buffering=4096) as handle:
            return _detect_instrument_stream(
                handle, name=name, limit=limit, raw_limit=raw_limit, restore_position=False
            )
    return _detect_instrument_stream(source, name=name, limit=limit, raw_limit=raw_limit, restore_position=True)


def detect_instrument_format_from_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> str | None:
    """Detect standalone chip instrument/patch format from raw in-memory bytes."""
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes, bytearray, or memoryview, got {type(data).__name__}.")
    raw_len = data.nbytes if isinstance(data, memoryview) else len(data)
    if raw_len > raw_limit:
        return None
    return _detect_from_data(_io.coerce_filename(filename), _io.as_payload(data), max_decompressed_bytes=limit)


def _probe_instrument_stream(
    stream: BinaryIO,
    *,
    display: str,
    name: str,
    limit: int,
    raw_limit: int,
    restore_position: bool,
) -> InstrumentProbeResult:
    read_cap = raw_limit
    insp = _containers.inspect_stream(
        stream,
        name=name,
        limit=limit,
        read_cap=read_cap,
        restore_position=restore_position,
        classifier=_is_probable_instrument_prefix,
        known_extensions=_known_instrument_extensions(),
        item_label="instrument",
    )
    if insp.error is not None:
        meta: dict[str, object] = {"container": insp.container_kind} if insp.container_kind else {}
        return InstrumentProbeResult(
            path=display,
            detected_format=None,
            supported=False,
            loader=None,
            warnings=(),
            errors=(insp.error,),
            metadata=meta,
        )
    if insp.exceeded:
        return InstrumentProbeResult(
            path=display,
            detected_format=None,
            supported=False,
            loader=None,
            warnings=(),
            errors=(f"Instrument file exceeds maximum allowed size ({read_cap} bytes).",),
            metadata={},
        )
    res = _probe_data(display, insp.data, insp.name, max_decompressed_bytes=limit, _allow_container=False)
    if insp.unwrapped is not None:
        return _containers.attach_container_meta(res, insp.unwrapped.container, insp.unwrapped.archive_member)
    return res


def probe_instrument(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> InstrumentProbeResult:
    """Inspect a standalone instrument or patch file/stream without raising on format errors.

    A seekable stream is restored to its original position.
    """
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    name = _io.detection_name(source, filename)
    if _io.is_reader(source):
        display = _io.stream_name(source, filename)
        return _probe_instrument_stream(
            source, display=display, name=name, limit=limit, raw_limit=raw_limit, restore_position=True
        )

    path = _io._validate_path_source(source)
    display = os.fsdecode(path)
    with open(path, "rb", buffering=4096) as handle:
        return _probe_instrument_stream(
            handle, display=display, name=name, limit=limit, raw_limit=raw_limit, restore_position=False
        )


def probe_instrument_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> InstrumentProbeResult:
    """Inspect an in-memory standalone instrument or patch payload."""
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    name = _io.coerce_filename(filename)
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes, bytearray, or memoryview, got {type(data).__name__}.")
    raw_len = data.nbytes if isinstance(data, memoryview) else len(data)
    if raw_len > raw_limit:
        return InstrumentProbeResult(
            path=name,
            detected_format=None,
            supported=False,
            loader=None,
            warnings=(),
            errors=(f"Instrument file exceeds maximum allowed size ({raw_limit} bytes).",),
            metadata={},
        )
    return _probe_data(name, _io.as_payload(data), name, max_decompressed_bytes=limit)


def load_instrument(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> Any:
    """Auto-detect and load a standalone chip instrument or patch bank.

    Returns the format-native dataclass/object (:class:`~pulseroll.FurnaceInstrument`,
    :class:`~pulseroll.FTMInstrument`, :class:`~pulseroll.DMFInstrument`,
    :class:`~pulseroll.BTMInstrument`, :class:`~pulseroll.GoatInstrument`,
    :class:`~pulseroll.A2MInstrument`, :class:`~pulseroll.SBIInstrument`, or
    :class:`~pulseroll.IBKBank`).
    """
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    _ensure_builtins_registered()
    name = _io.detection_name(source, filename)
    label = name or "<stream>"

    data, _unwrapped, inner_name = _read_instrument_source_bytes(
        source,
        filename=name,
        max_decompressed_bytes=limit,
        max_raw_bytes=raw_limit,
    )

    def _run_load(spec: _InstrumentFormatSpec) -> Any:
        if spec.load_bounded is not None:
            return spec.load_bounded(data, inner_name, limit)
        return spec.load(data, inner_name)

    # Single-parse fast path: magic-header formats are unambiguous once their signature matches
    for spec in _REGISTRY:
        if spec.has_magic and spec.check_damaged(data, inner_name):
            return _run_load(spec)

    detected = _detect_from_data(inner_name, data, max_decompressed_bytes=limit, _allow_container=False)
    if detected is None:
        raise FormatError(f"Unrecognized standalone instrument or patch format: {label!r}.")
    return _run_load(_BY_NAME[detected])


def load_instrument_from_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> Any:
    """Auto-detect and load a standalone chip instrument or patch bank from in-memory bytes."""
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    _containers.check_raw_bytes_limit(data, raw_limit, "instrument")
    return load_instrument(
        io.BytesIO(_io.as_payload(data)),
        filename=filename,
        max_decompressed_bytes=max_decompressed_bytes,
        max_input_bytes=raw_limit,
    )
