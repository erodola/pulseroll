"""Standalone Furnace instrument (``.fui``) probe, parser, and serializer.

Supports both modern featural ``FINS`` (format version >= 127) and legacy
``-Furnace instr.-`` (< 127) standalone ``.fui`` files.
"""

from __future__ import annotations

from ..._binary import BinaryReader, BinaryWriter, decompress_if_zlib, peek_magic_prefix
from ..._validation import validate_format_int, validate_int
from ...errors import FormatError
from ...instruments import InstrumentProbeResult
from .instruments import (
    FurnaceInstrument,
    parse_ins2_block,
    parse_legacy_inst_block,
    serialize_instrument_block,
)

__all__ = [
    "FUI_LEGACY_MAGIC",
    "FUI_MAGIC",
    "is_damaged_fui",
    "is_valid_fui",
    "parse_fui",
    "probe_fui",
    "serialize_fui",
]

FUI_MAGIC: bytes = b"FINS"
FUI_LEGACY_MAGIC: bytes = b"-Furnace instr.-"


def _peek_fui_magic(data: bytes) -> tuple[bytes, bool] | None:
    """Return ``(prefix, is_zlib_compressed)`` if ``data`` starts with FINS or legacy FUI magic (raw or zlib)."""
    res = peek_magic_prefix(data, FUI_MAGIC, max_bytes=32)
    if res is not None:
        return res
    return peek_magic_prefix(data, FUI_LEGACY_MAGIC, max_bytes=32)


def is_damaged_fui(data: bytes, filename: str = "") -> bool:
    del filename
    return _peek_fui_magic(data) is not None


def is_valid_fui(data: bytes, filename: str = "") -> bool:
    del filename
    if _peek_fui_magic(data) is None:
        return False
    try:
        parse_fui(data)
    except FormatError:
        return False
    return True


def parse_fui(
    data: bytes,
    *,
    max_decompressed_bytes: int = 64 * 1024 * 1024,
) -> FurnaceInstrument:
    """Parse a standalone Furnace ``.fui`` payload (modern ``FINS`` or legacy ``-Furnace instr.-``, raw or zlib)."""
    limit = validate_int(max_decompressed_bytes, min_value=1, name="max_decompressed_bytes")
    if data.startswith((FUI_MAGIC, FUI_LEGACY_MAGIC)):
        raw = bytes(data)
    elif (
        len(data) >= 2
        and (data[0] & 0x0F) == 8
        and (data[0] >> 4) <= 7
        and (((data[0] << 8) | data[1]) % 31) == 0
    ):
        raw, _compressed = decompress_if_zlib(data, magic=FUI_MAGIC, max_output_bytes=limit)
    else:
        raise FormatError("Not a valid Furnace .fui file (missing 'FINS' or '-Furnace instr.-' header).")
    if len(raw) > limit:
        raise FormatError(f"Furnace .fui payload size ({len(raw)} bytes) exceeds maximum allowed ({limit} bytes).")

    if raw.startswith(FUI_MAGIC):
        r = BinaryReader(raw)
        r.read_bytes(4)  # "FINS"
        budget = [limit]
        return parse_ins2_block(r, budget=budget)

    if raw.startswith(FUI_LEGACY_MAGIC):
        r = BinaryReader(raw)
        r.read_bytes(16)  # "-Furnace instr.-"
        _hdr_ver = r.read_u16le()
        _reserved1 = r.read_u16le()
        inst_ptr = r.read_u32le()
        wave_count = r.read_u16le()
        sample_count = r.read_u16le()
        _reserved2 = r.read_u32le()
        # Validate pointer table bounds
        ptr_bytes = (wave_count + sample_count) * 4
        if ptr_bytes > r.remaining:
            raise FormatError("Truncated legacy Furnace .fui pointer table.")
        r.skip(ptr_bytes)
        min_ptr = 32 + ptr_bytes
        if inst_ptr < min_ptr or inst_ptr + 8 > len(raw):
            raise FormatError(f"Legacy Furnace .fui instrument pointer {inst_ptr} is out of bounds.")
        r.seek(inst_ptr)
        tag = r.read_bytes(4)
        blk_size = r.read_u32le()
        if tag == b"INST":
            sub = r.subreader(blk_size)
            return parse_legacy_inst_block(sub)
        if tag == b"INS2":
            sub = r.subreader(blk_size)
            budget = [limit]
            return parse_ins2_block(sub, budget=budget)
        raise FormatError(f"Unexpected block tag {tag!r} at legacy Furnace .fui instrument offset {inst_ptr}.")

    raise FormatError("Not a valid Furnace .fui file (missing 'FINS' or '-Furnace instr.-' header).")


def serialize_fui(inst: FurnaceInstrument, *, legacy: bool = False) -> bytes:
    """Serialize a :class:`FurnaceInstrument` to standalone ``.fui`` bytes.

    Modern instruments emit ``FINS``; untouched legacy ``INST`` instruments emit
    ``-Furnace instr.-`` (unless modern features have been added, in which case
    ``FINS`` is emitted; passing ``legacy=True`` requires legacy pass-through data).
    """
    if not isinstance(inst, FurnaceInstrument):
        raise TypeError(f"Expected FurnaceInstrument, got {type(inst).__name__}.")

    tag, payload = serialize_instrument_block(inst)
    if legacy and tag != b"INST":
        raise FormatError("Cannot serialize a modern FurnaceInstrument with legacy=True.")
    if tag == b"INST":
        fmt_ver = validate_format_int(
            inst.format_version, min_value=0, max_value=0xFFFF, name="FurnaceInstrument.format_version"
        )
        w = BinaryWriter()
        w.write_bytes(FUI_LEGACY_MAGIC)
        w.write_u16le(fmt_ver)
        w.write_u16le(0)  # reserved
        w.write_u32le(32)  # inst_ptr right after 32-byte header
        w.write_u16le(0)  # wave_count
        w.write_u16le(0)  # sample_count
        w.write_u32le(0)  # reserved
        w.write_bytes(b"INST")
        w.write_u32le(len(payload))
        w.write_bytes(payload)
        return w.to_bytes()

    if legacy:
        raise FormatError("Cannot serialize a modern FurnaceInstrument with legacy=True.")
    return FUI_MAGIC + payload


def probe_fui(
    path: str,
    data: bytes,
    *,
    max_decompressed_bytes: int = 64 * 1024 * 1024,
) -> InstrumentProbeResult:
    """Inspect a standalone Furnace ``.fui`` payload (raw or zlib) without raising on corruption."""
    peek = _peek_fui_magic(data)
    if peek is None:
        return InstrumentProbeResult(
            path=path,
            detected_format="fui",
            supported=False,
            loader="FurnaceInstrument",
            warnings=(),
            errors=("Missing Furnace .fui signature ('FINS' or '-Furnace instr.-').",),
            metadata={},
        )
    hdr_prefix, compressed = peek
    container_kind = "legacy" if hdr_prefix.startswith(FUI_LEGACY_MAGIC) else "fins"
    try:
        inst = parse_fui(data, max_decompressed_bytes=max_decompressed_bytes)
    except FormatError as exc:
        return InstrumentProbeResult(
            path=path,
            detected_format="fui",
            supported=False,
            loader="FurnaceInstrument",
            warnings=(),
            errors=(str(exc),),
            metadata={"variant": container_kind, "compressed": compressed},
        )
    return InstrumentProbeResult(
        path=path,
        detected_format="fui",
        supported=True,
        loader="FurnaceInstrument",
        warnings=(),
        errors=(),
        metadata={
            "name": inst.name,
            "type": inst.type,
            "format_version": inst.format_version,
            "variant": container_kind,
            "compressed": compressed,
            "has_fm": inst.fm is not None,
            "n_macros": len(inst.macros),
        },
    )
