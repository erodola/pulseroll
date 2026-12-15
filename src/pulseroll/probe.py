"""Two-stage format detection and lightweight header probing."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, BinaryIO

from . import _containers, _io
from ._binary import DEFAULT_MAX_DECOMPRESSED_BYTES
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


_INITIAL_PEEK_BYTES = 4096
_EXTENDED_PEEK_BYTES = 65536
_MAX_PROBE_READ_BYTES = DEFAULT_MAX_DECOMPRESSED_BYTES
_BUILTIN_FORMAT_NAMES = frozenset({"fur", "ftm", "ahx", "hvl", "dmf", "vt2", "goattracker", "btm", "rad", "a2m"})
_KNOWN_BINARY_PREFIXES = (
    b"-Furnace module-",
    b".DelekDefleMask.",
    b"FamiTracker Module",
    b"Dn-FamiTracker Module",
    b"THX",
    b"HVL",
    b"GTS!",
    b"GTS2",
    b"GTS3",
    b"GTS4",
    b"GTS5",
    b"BambooTrackerMod",
    b"RAD by REALiTY!!",
    b"_A2module_",
)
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
    if isinstance(source, bytes) and b"\x00" in source:
        _io._validate_path_source(source)
    if filename:
        return os.fsdecode(filename)
    if isinstance(source, (str, bytes, os.PathLike)):
        return os.fsdecode(source)
    return ""


def _known_module_extensions() -> tuple[str, ...]:
    _ensure_builtins_registered()
    exts: list[str] = []
    for spec in _REGISTRY:
        exts.extend(spec.extensions)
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


def _attach_container_meta(
    res: ProbeResult,
    container: str,
    archive_member: str | None = None,
) -> ProbeResult:
    meta = dict(res.metadata)
    meta["container"] = container
    if archive_member is not None:
        meta["archive_member"] = archive_member
    return replace(res, metadata=meta)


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

    first_damaged: ProbeResult | None = None
    for spec in _REGISTRY:
        if not spec.check_damaged(data):
            continue
        res = spec.probe(name or display_path, data)
        if res.supported:
            if res.path != display_path:
                res = replace(res, path=display_path)
            if container_kind is not None:
                res = _attach_container_meta(res, container_kind, archive_member)
            return res
        if first_damaged is None:
            first_damaged = res

    if first_damaged is not None:
        if first_damaged.path != display_path:
            first_damaged = replace(first_damaged, path=display_path)
        if container_kind is not None:
            first_damaged = _attach_container_meta(first_damaged, container_kind, archive_member)
        return first_damaged

    lower = name.lower()
    if lower:
        for spec in _REGISTRY:
            if lower.endswith(spec.extensions):
                res = spec.probe(name or display_path, data)
                if res.path != display_path:
                    res = replace(res, path=display_path)
                if container_kind is not None:
                    res = _attach_container_meta(res, container_kind, archive_member)
                return res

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


def _detect_header_bounded_spec(head: bytes) -> _FormatSpec | None:
    """Return a header-bounded spec if ``head`` cleanly validates under Stage 1."""
    _ensure_builtins_registered()
    for spec in _REGISTRY:
        if spec.header_bounded and spec.check_valid(head):
            return spec
    return None


def _might_need_extended_head(head: bytes) -> bool:
    """Return True if ``head`` looks like an uncompressed header-bounded container needing >4 KiB."""
    return head.startswith(b"-Furnace module-") or head.startswith(b".DelekDefleMask.")


def _might_be_known_format(head: bytes, filename: str = "") -> bool:
    """Return True if ``head`` could plausibly belong to any registered format or compressed container."""
    _ensure_builtins_registered()
    if any(spec.name not in _BUILTIN_FORMAT_NAMES for spec in _REGISTRY):
        return True
    if not head:
        return False
    if _containers.detect_container_kind(head, filename) is not None:
        return True
    if head.startswith(_KNOWN_BINARY_PREFIXES):
        return True
    # Valid RFC 1950 zlib header (compressed .fur or .dmf)
    if len(head) >= 2:
        b0 = head[0]
        if (b0 & 0x0F) == 8 and (b0 >> 4) <= 7 and (((b0 << 8) | head[1]) % 31) == 0:
            return True
    # Plain-text VT2 candidate: no NUL bytes and leading '[Module]' (allowing UTF-8 BOM or whitespace,
    # including files with >4 KiB of leading blank lines before '[Module]')
    if b"\x00" not in head:
        stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
        if stripped[:8].lower() == b"[module]":
            return True
        if not stripped and filename.lower().endswith(".vt2"):
            return True
    return False


def _accept_uncompressed_bounded(head: bytes) -> _FormatSpec | None:
    """Return a header-bounded spec only when ``head`` is an uncompressed valid header."""
    if not (head.startswith(b"-Furnace module-") or head.startswith(b".DelekDefleMask.")):
        return None
    return _detect_header_bounded_spec(head)


def _detect_format_stream(
    stream: BinaryIO,
    *,
    name: str,
    limit: int,
    restore_position: bool,
) -> str | None:
    if not _io._is_seekable(stream):
        read_cap = max(_MAX_PROBE_READ_BYTES, limit)
        try:
            payload, unwrapped = _containers.read_unwrapped_source(
                stream,
                filename=name,
                max_decompressed_bytes=limit,
                max_raw_bytes=read_cap,
                classifier=_is_probable_module_prefix,
                known_extensions=_known_module_extensions(),
            )
        except (FormatError, UnsupportedFormatError):
            return None
        inner_name = (unwrapped.inner_filename or name) if unwrapped is not None else name
        return _detect_format_from_data(inner_name, payload, max_decompressed_bytes=limit, _allow_container=False)

    matched_bounded: list[_FormatSpec] = []

    def _accept(prefix: bytes) -> bool:
        spec = _accept_uncompressed_bounded(prefix)
        if spec is not None:
            matched_bounded.append(spec)
            return True
        return False

    data, is_complete, exceeded = _io.peek_progressive(
        stream,
        initial_bytes=_INITIAL_PEEK_BYTES,
        extended_bytes=_EXTENDED_PEEK_BYTES,
        should_extend=_might_need_extended_head,
        accept_prefix=_accept,
        should_read_full=lambda head: (
            _containers.detect_container_kind(head, name) is None and _might_be_known_format(head, name)
        ),
        max_total_bytes=max(_MAX_PROBE_READ_BYTES, limit),
    )
    if matched_bounded:
        return matched_bounded[0].name

    container_kind = _containers.detect_container_kind(data, name)
    if container_kind is not None:
        try:
            if is_complete:
                unwrapped = _containers.unwrap_bytes(
                    data,
                    filename=name,
                    max_decompressed_bytes=limit,
                    classifier=_is_probable_module_prefix,
                    known_extensions=_known_module_extensions(),
                )
            else:
                unwrapped = _containers.unwrap_source(
                    stream,
                    filename=name,
                    max_decompressed_bytes=limit,
                    restore_position=restore_position,
                    classifier=_is_probable_module_prefix,
                    known_extensions=_known_module_extensions(),
                )
        except (FormatError, UnsupportedFormatError):
            return None
        if unwrapped is None:
            return None
        return _detect_format_from_data(
            unwrapped.inner_filename or name,
            unwrapped.data,
            max_decompressed_bytes=limit,
            _allow_container=False,
        )

    if exceeded or not is_complete:
        # Prefix already checked against uncompressed bounded specs; check Stage 2 damaged / Stage 3 extension.
        _ensure_builtins_registered()
        for spec in _REGISTRY:
            if spec.check_damaged(data):
                return spec.name
        lower = name.lower()
        if lower:
            for spec in _REGISTRY:
                if lower.endswith(spec.extensions):
                    return spec.name
        return None
    return _detect_format_from_data(name, data, max_decompressed_bytes=limit, _allow_container=False)


def detect_format(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str = "",
    max_decompressed_bytes: int = 64 * 1024 * 1024,
) -> str | None:
    """Detect chip-tracker module format from a path or readable binary stream.

    Transparently inspects single-module ``.gz``, ``.bz2``, ``.xz``/``.lzma``,
    and ``.zip`` containers within ``max_decompressed_bytes``. A seekable stream
    is restored to its original position. For a stream, an explicit ``filename``
    hint takes precedence over ``stream.name``.
    """
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    name = _detection_name(source, filename)

    if not _io.is_reader(source):
        path = _io._validate_path_source(source)
        with open(path, "rb", buffering=_INITIAL_PEEK_BYTES) as handle:
            return _detect_format_stream(handle, name=name, limit=limit, restore_position=False)
    return _detect_format_stream(source, name=name, limit=limit, restore_position=True)


def detect_format_from_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str = "",
    max_decompressed_bytes: int = 64 * 1024 * 1024,
) -> str | None:
    """Detect chip-tracker module format from raw in-memory bytes (including compressed containers)."""
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    return _detect_format_from_data(os.fsdecode(filename), _io.as_payload(data), max_decompressed_bytes=limit)


def _probe_stream(
    stream: BinaryIO,
    *,
    display: str,
    name: str,
    limit: int,
    restore_position: bool,
) -> ProbeResult:
    read_cap = max(_MAX_PROBE_READ_BYTES, limit)
    if not _io._is_seekable(stream):
        detected_container: list[str] = []
        try:
            payload, unwrapped = _containers.read_unwrapped_source(
                stream,
                filename=name,
                max_decompressed_bytes=limit,
                max_raw_bytes=read_cap,
                classifier=_is_probable_module_prefix,
                known_extensions=_known_module_extensions(),
                detected_container=detected_container,
            )
        except (FormatError, UnsupportedFormatError) as exc:
            meta: dict[str, object] = {"container": detected_container[0]} if detected_container else {}
            return ProbeResult(
                path=display,
                detected_format=None,
                supported=False,
                loader=None,
                warnings=(),
                errors=(str(exc),),
                metadata=meta,
            )
        if unwrapped is not None:
            res = _probe_data(display, unwrapped.data, unwrapped.inner_filename or name, _allow_container=False)
            return _attach_container_meta(res, unwrapped.container, unwrapped.archive_member)
        return _probe_data(display, payload, name, _allow_container=False)

    matched_bounded: list[_FormatSpec] = []

    def _accept(prefix: bytes) -> bool:
        spec = _accept_uncompressed_bounded(prefix)
        if spec is not None:
            matched_bounded.append(spec)
            return True
        return False

    data, is_complete, exceeded = _io.peek_progressive(
        stream,
        initial_bytes=_INITIAL_PEEK_BYTES,
        extended_bytes=_EXTENDED_PEEK_BYTES,
        should_extend=_might_need_extended_head,
        accept_prefix=_accept,
        should_read_full=lambda head: (
            _containers.detect_container_kind(head, name) is None and _might_be_known_format(head, name)
        ),
        max_total_bytes=read_cap,
    )
    if matched_bounded:
        res = matched_bounded[0].probe(name or display, data)
        if res.path != display:
            res = replace(res, path=display)
        return res

    container_kind = _containers.detect_container_kind(data, name)
    if container_kind is not None:
        try:
            if is_complete:
                unwrapped = _containers.unwrap_bytes(
                    data,
                    filename=name,
                    max_decompressed_bytes=limit,
                    classifier=_is_probable_module_prefix,
                    known_extensions=_known_module_extensions(),
                )
            else:
                unwrapped = _containers.unwrap_source(
                    stream,
                    filename=name,
                    max_decompressed_bytes=limit,
                    restore_position=restore_position,
                    classifier=_is_probable_module_prefix,
                    known_extensions=_known_module_extensions(),
                )
        except (FormatError, UnsupportedFormatError) as exc:
            return ProbeResult(
                path=display,
                detected_format=None,
                supported=False,
                loader=None,
                warnings=(),
                errors=(str(exc),),
                metadata={"container": container_kind},
            )
        if unwrapped is None:
            return ProbeResult(
                path=display,
                detected_format=None,
                supported=False,
                loader=None,
                warnings=(),
                errors=("Failed to extract compressed container.",),
                metadata={"container": container_kind},
            )
        res = _probe_data(display, unwrapped.data, unwrapped.inner_filename or name, _allow_container=False)
        return _attach_container_meta(res, unwrapped.container, unwrapped.archive_member)

    if exceeded:
        _ensure_builtins_registered()
        detected: str | None = None
        for spec in _REGISTRY:
            if spec.check_damaged(data):
                detected = spec.name
                break
        if detected is None and name:
            lower = name.lower()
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
    return _probe_data(display, data, name, max_decompressed_bytes=limit, _allow_container=False)


def probe_file(
    source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    filename: str = "",
    max_decompressed_bytes: int = 64 * 1024 * 1024,
) -> ProbeResult:
    """Inspect a module file or binary stream without performing a full load.

    Transparently inspects single-module ``.gz``, ``.bz2``, ``.xz``/``.lzma``,
    and ``.zip`` containers within ``max_decompressed_bytes``, preserving stream
    position on seekable streams.
    """
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    name = _detection_name(source, filename)
    if _io.is_reader(source):
        display = _io.stream_name(source, filename)
        return _probe_stream(source, display=display, name=name, limit=limit, restore_position=True)

    path = _io._validate_path_source(source)
    display = os.fsdecode(path)
    with open(path, "rb", buffering=_INITIAL_PEEK_BYTES) as handle:
        return _probe_stream(handle, display=display, name=name, limit=limit, restore_position=False)


def probe_bytes(
    data: bytes | bytearray | memoryview,
    *,
    filename: str = "",
    max_decompressed_bytes: int = 64 * 1024 * 1024,
) -> ProbeResult:
    """Inspect an in-memory module payload (including compressed containers) without performing a full load."""
    limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
    name = os.fsdecode(filename)
    return _probe_data(name, _io.as_payload(data), name, max_decompressed_bytes=limit)
