"""Two-stage format detection and lightweight header probing."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, BinaryIO

from . import _containers, _io
from ._binary import DEFAULT_MAX_DECOMPRESSED_BYTES, DEFAULT_MAX_INPUT_BYTES
from .errors import FormatError, UnsupportedFormatError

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
    header_bounded: bool = False
    binary_prefixes: tuple[bytes, ...] = ()
    needs_extended_head: bool = False
    might_match_head: Callable[[bytes, str], bool] | None = None
    ambiguous_extensions: tuple[str, ...] = ()
    probe_bounded: Callable[[str, bytes, int], ProbeResult] | None = None


_INITIAL_PEEK_BYTES = 4096
_EXTENDED_PEEK_BYTES = 65536
_MAX_PROBE_READ_BYTES = DEFAULT_MAX_DECOMPRESSED_BYTES
_UNSET_INPUT_LIMIT: Any = object()
_REGISTRY: list[_FormatSpec] = []
_BY_NAME: dict[str, _FormatSpec] = {}
_BUILTINS_LOADED: bool = False
_BUILTINS_LOCK = threading.RLock()


def _is_zlib_header(head: bytes, _filename: str = "") -> bool:
    """Return True if ``head`` starts with a valid RFC 1950 zlib header."""
    if len(head) < 2:
        return False
    b0 = head[0]
    return (b0 & 0x0F) == 8 and (b0 >> 4) <= 7 and (((b0 << 8) | head[1]) % 31) == 0


def _register_format(spec: _FormatSpec) -> None:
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
        from . import formats

        formats.register_all()
        _BUILTINS_LOADED = True


def _known_module_extensions() -> tuple[str, ...]:
    _ensure_builtins_registered()
    exts: list[str] = []
    for spec in _REGISTRY:
        exts.extend(spec.extensions)
        exts.extend(spec.ambiguous_extensions)
    return tuple(exts)


def _is_probable_module_prefix(name: str, data: bytes) -> bool:
    """Return True if ``data`` / ``name`` looks like a registered tracker module (for ZIP disambiguation)."""
    _ensure_builtins_registered()
    for spec in _REGISTRY:
        if spec.check_valid(data) or spec.check_damaged(data):
            return True
    lower = name.lower()
    if lower:
        for spec in _REGISTRY:
            if lower.endswith(spec.extensions):
                return True
    return False


def _detect_format_for_load(name: str, data: bytes) -> str | None:
    """Fast single-parse format detection for :func:`load_song`.

    When every registered format advertises its own head-matching metadata and
    ``data`` matches a unique unambiguous ``binary_prefixes`` signature on a
    supported format, dispatches directly to that format's loader (avoiding a
    duplicate pre-parse pass) while falling back to full two-stage detection
    otherwise.
    """
    _ensure_builtins_registered()
    if all(spec.binary_prefixes or spec.might_match_head is not None for spec in _REGISTRY):
        matched: _FormatSpec | None = None
        for spec in _REGISTRY:
            if spec.binary_prefixes and data.startswith(spec.binary_prefixes):
                if matched is not None:
                    matched = None
                    break
                matched = spec
        if matched is not None and matched.factory is not None:
            return matched.name
    return _detect_format_from_data(name, data, _allow_container=False)


def _detect_format_from_data(
    name: str,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    _allow_container: bool = True,
) -> str | None:
    """Two-stage format detection (unwrapping compressed single-module containers first):

    1. Validate full header integrity across all registered formats.
    2. Only if no format validates cleanly, check damaged signatures so probe
       can report why the file is corrupt.
    3. Finally fall back to extension matching.
    """
    _ensure_builtins_registered()

    kind = _containers.detect_container_kind(data, name) if _allow_container else None
    if kind is not None:
        try:
            unwrapped = _containers.unwrap_bytes(
                data,
                filename=name,
                max_decompressed_bytes=max_decompressed_bytes,
                classifier=_is_probable_module_prefix,
                known_extensions=_known_module_extensions(),
            )
        except (FormatError, UnsupportedFormatError):
            return None
        if unwrapped is not None:
            data = unwrapped.data
            name = unwrapped.inner_filename or name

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


def _probe_data(
    display_path: str,
    data: bytes,
    name: str,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    _allow_container: bool = True,
) -> ProbeResult:
    _ensure_builtins_registered()

    container_kind = _containers.detect_container_kind(data, name) if _allow_container else None
    archive_member: str | None = None
    if container_kind is not None:
        try:
            unwrapped = _containers.unwrap_bytes(
                data,
                filename=name,
                max_decompressed_bytes=max_decompressed_bytes,
                classifier=_is_probable_module_prefix,
                known_extensions=_known_module_extensions(),
            )
        except (FormatError, UnsupportedFormatError) as exc:
            return ProbeResult(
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

    def _finalize(res: ProbeResult) -> ProbeResult:
        if res.path != display_path:
            res = replace(res, path=display_path)
        if container_kind is not None:
            res = _containers.attach_container_meta(res, container_kind, archive_member)
        return res

    def _run_probe(spec: _FormatSpec, target_name: str, payload: bytes) -> ProbeResult:
        if spec.probe_bounded is not None:
            return spec.probe_bounded(target_name, payload, max_decompressed_bytes)
        return spec.probe(target_name, payload)

    first_damaged: ProbeResult | None = None
    for spec in _REGISTRY:
        if not spec.check_damaged(data):
            continue
        res = _run_probe(spec, name or display_path, data)
        if res.supported:
            return _finalize(res)
        if first_damaged is None:
            first_damaged = res

    if first_damaged is not None:
        return _finalize(first_damaged)

    lower = name.lower()
    if lower:
        for spec in _REGISTRY:
            if lower.endswith(spec.extensions):
                return _finalize(_run_probe(spec, name or display_path, data))

    meta: dict[str, object] = {}
    if container_kind is not None:
        meta["container"] = container_kind
        if archive_member is not None:
            meta["archive_member"] = archive_member
    return ProbeResult(
        path=display_path,
        detected_format=None,
        supported=False,
        loader=None,
        warnings=(),
        errors=("Unrecognized tracker module format.",),
        metadata=meta,
    )


def _might_need_extended_head(head: bytes) -> bool:
    """Return True if ``head`` matches an uncompressed format that may require >4 KiB for header validation."""
    _ensure_builtins_registered()
    return any(
        spec.needs_extended_head and spec.binary_prefixes and head.startswith(spec.binary_prefixes)
        for spec in _REGISTRY
    )


def _might_be_known_format(head: bytes, filename: str = "") -> bool:
    """Return True if ``head`` could plausibly belong to any registered format or compressed container."""
    _ensure_builtins_registered()
    if not head:
        return False
    if _containers.detect_container_kind(head, filename) is not None:
        return True
    for spec in _REGISTRY:
        if not spec.binary_prefixes and spec.might_match_head is None:
            return True
        if spec.binary_prefixes and head.startswith(spec.binary_prefixes):
            return True
        if spec.might_match_head is not None and spec.might_match_head(head, filename):
            return True
    return False


def _accept_uncompressed_bounded(head: bytes) -> _FormatSpec | None:
    """Return a header-bounded spec when ``head`` is an uncompressed valid header."""
    _ensure_builtins_registered()
    for spec in _REGISTRY:
        if (
            spec.header_bounded
            and spec.binary_prefixes
            and head.startswith(spec.binary_prefixes)
            and spec.check_valid(head)
        ):
            return spec
    return None


def _detect_format_stream(
    stream: BinaryIO,
    *,
    name: str,
    limit: int,
    raw_limit: int,
    restore_position: bool,
) -> str | None:
    matched_bounded: list[_FormatSpec] = []

    def _accept(prefix: bytes) -> bool:
        spec = _accept_uncompressed_bounded(prefix)
        if spec is not None:
            matched_bounded.append(spec)
            return True
        return False

    insp = _containers.inspect_stream(
        stream,
        name=name,
        limit=limit,
        read_cap=raw_limit,
        restore_position=restore_position,
        classifier=_is_probable_module_prefix,
        known_extensions=_known_module_extensions(),
        item_label="module",
        initial_bytes=_INITIAL_PEEK_BYTES,
        extended_bytes=_EXTENDED_PEEK_BYTES,
        should_extend=_might_need_extended_head,
        accept_prefix=_accept,
        should_read_full=lambda head: _might_be_known_format(head, name),
    )
    if matched_bounded:
        return matched_bounded[0].name
    if insp.error is not None or insp.exceeded:
        return None
    if not insp.is_complete:
        _ensure_builtins_registered()
        for spec in _REGISTRY:
            if spec.check_damaged(insp.data):
                return spec.name
        lower = insp.name.lower()
        if lower:
            for spec in _REGISTRY:
                if lower.endswith(spec.extensions):
                    return spec.name
        return None
    return _detect_format_from_data(insp.name, insp.data, max_decompressed_bytes=limit, _allow_container=False)


def detect_format(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = _UNSET_INPUT_LIMIT,
) -> str | None:
    """Detect chip-tracker module format from a path or readable binary stream.

    Transparently inspects single-module ``.gz``, ``.bz2``, ``.xz``/``.lzma``,
    and ``.zip`` containers within ``max_input_bytes`` (64 MiB default) and
    ``max_decompressed_bytes`` (64 MiB default). A seekable stream is restored
    to its original position. For a stream, an explicit ``filename`` hint takes
    precedence over ``stream.name``.
    """
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = (
        _MAX_PROBE_READ_BYTES
        if max_input_bytes is _UNSET_INPUT_LIMIT
        else _containers.validate_max_input_bytes(max_input_bytes)
    )
    name = _io.detection_name(source, filename)

    if not _io.is_reader(source):
        path = _io._validate_path_source(source)
        with open(path, "rb", buffering=_INITIAL_PEEK_BYTES) as handle:
            return _detect_format_stream(handle, name=name, limit=limit, raw_limit=raw_limit, restore_position=False)
    return _detect_format_stream(source, name=name, limit=limit, raw_limit=raw_limit, restore_position=True)


def detect_format_from_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> str | None:
    """Detect chip-tracker module format from raw in-memory bytes (including compressed containers)."""
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes, bytearray, or memoryview, got {type(data).__name__}.")
    raw_len = data.nbytes if isinstance(data, memoryview) else len(data)
    if raw_len > raw_limit:
        return None
    return _detect_format_from_data(_io.coerce_filename(filename), _io.as_payload(data), max_decompressed_bytes=limit)


def _probe_stream(
    stream: BinaryIO,
    *,
    display: str,
    name: str,
    limit: int,
    raw_limit: int,
    restore_position: bool,
) -> ProbeResult:
    read_cap = raw_limit
    matched_bounded: list[_FormatSpec] = []

    def _accept(prefix: bytes) -> bool:
        spec = _accept_uncompressed_bounded(prefix)
        if spec is not None:
            matched_bounded.append(spec)
            return True
        return False

    insp = _containers.inspect_stream(
        stream,
        name=name,
        limit=limit,
        read_cap=read_cap,
        restore_position=restore_position,
        classifier=_is_probable_module_prefix,
        known_extensions=_known_module_extensions(),
        item_label="module",
        initial_bytes=_INITIAL_PEEK_BYTES,
        extended_bytes=_EXTENDED_PEEK_BYTES,
        should_extend=_might_need_extended_head,
        accept_prefix=_accept,
        should_read_full=lambda head: _might_be_known_format(head, name),
    )
    if matched_bounded:
        res = matched_bounded[0].probe(name or display, insp.data)
        return replace(res, path=display) if res.path != display else res

    if insp.error is not None:
        meta: dict[str, object] = {"container": insp.container_kind} if insp.container_kind else {}
        return ProbeResult(
            path=display,
            detected_format=None,
            supported=False,
            loader=None,
            warnings=(),
            errors=(insp.error,),
            metadata=meta,
        )

    if insp.unwrapped is not None:
        res = _probe_data(display, insp.data, insp.name, max_decompressed_bytes=limit, _allow_container=False)
        return _containers.attach_container_meta(res, insp.unwrapped.container, insp.unwrapped.archive_member)

    if insp.exceeded:
        _ensure_builtins_registered()
        detected: str | None = None
        for spec in _REGISTRY:
            if spec.check_damaged(insp.data):
                detected = spec.name
                break
        if detected is None and insp.name:
            lower = insp.name.lower()
            for spec in _REGISTRY:
                if lower.endswith(spec.extensions):
                    detected = spec.name
                    break
        loader_name = _BY_NAME[detected].loader_name if detected in _BY_NAME else None
        return ProbeResult(
            path=display,
            detected_format=detected,
            supported=False,
            loader=loader_name,
            warnings=(),
            errors=(f"Module file exceeds maximum allowed size ({read_cap} bytes).",),
            metadata={},
        )

    return _probe_data(display, insp.data, insp.name, max_decompressed_bytes=limit, _allow_container=False)


def probe_file(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = _UNSET_INPUT_LIMIT,
) -> ProbeResult:
    """Inspect a module file or binary stream without performing a full load.

    Transparently inspects single-module ``.gz``, ``.bz2``, ``.xz``/``.lzma``,
    and ``.zip`` containers within ``max_input_bytes`` (64 MiB default) and
    ``max_decompressed_bytes`` (64 MiB default), preserving stream position on
    seekable streams.
    """
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = (
        _MAX_PROBE_READ_BYTES
        if max_input_bytes is _UNSET_INPUT_LIMIT
        else _containers.validate_max_input_bytes(max_input_bytes)
    )
    name = _io.detection_name(source, filename)
    if _io.is_reader(source):
        display = _io.stream_name(source, filename)
        return _probe_stream(
            source,
            display=display,
            name=name,
            limit=limit,
            raw_limit=raw_limit,
            restore_position=True,
        )

    path = _io._validate_path_source(source)
    display = os.fsdecode(path)
    with open(path, "rb", buffering=_INITIAL_PEEK_BYTES) as handle:
        return _probe_stream(
            handle,
            display=display,
            name=name,
            limit=limit,
            raw_limit=raw_limit,
            restore_position=False,
        )


def probe_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str | os.PathLike[str] | None = None,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> ProbeResult:
    """Inspect an in-memory module payload (including compressed containers) without performing a full load."""
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
    name = _io.coerce_filename(filename)
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes, bytearray, or memoryview, got {type(data).__name__}.")
    raw_len = data.nbytes if isinstance(data, memoryview) else len(data)
    if raw_len > raw_limit:
        return ProbeResult(
            path=name,
            detected_format=None,
            supported=False,
            loader=None,
            warnings=(),
            errors=(f"Module file exceeds maximum allowed size ({raw_limit} bytes).",),
            metadata={},
        )
    return _probe_data(name, _io.as_payload(data), name, max_decompressed_bytes=limit)
