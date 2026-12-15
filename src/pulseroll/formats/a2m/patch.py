"""Standalone AdLib Tracker II instrument (``.a2i`` v1–v10) probe, parser, and serializer."""

from __future__ import annotations

import struct

from ..._validation import validate_format_int
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...instruments import InstrumentProbeResult
from .compression import (
    compress_lzh,
    decompress_aplib,
    decompress_lzh,
    decompress_lzss,
    decompress_lzw,
    decompress_sixpack,
    decompress_unpacked,
)
from .instruments import A2MFMOPLData, A2MInstrument

__all__ = [
    "A2I_CANONICAL_VERSION",
    "A2I_MAGIC",
    "compute_a2i_crc16",
    "is_damaged_a2i",
    "is_valid_a2i",
    "parse_a2i",
    "probe_a2i",
    "serialize_a2i",
]

A2I_MAGIC: bytes = b"_A2ins_"
A2I_CANONICAL_VERSION: int = 10
_MAX_A2I_DECOMPRESSED = 4096


def _build_crc16_table() -> tuple[int, ...]:
    table: list[int] = []
    for idx in range(256):
        crc = idx
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
        table.append(crc & 0xFFFF)
    return tuple(table)


_CRC16_TABLE: tuple[int, ...] = _build_crc16_table()


def _crc16_update(data: bytes, crc: int = 0xFFFF) -> int:
    for b in data:
        crc = _CRC16_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc & 0xFFFF


def compute_a2i_crc16(b0len: int, compressed: bytes) -> int:
    """Compute the AdLib Tracker II ``.a2i`` header CRC-16/IBM over ``(b0len & 0xFF)`` + ``compressed``.

    Even in v9/v10 where ``b0len`` is stored as a 16-bit little-endian word, the ``.a2i``
    format checksum hashes only its low byte (1 byte) followed by the ``b0len`` payload bytes.
    """
    crc = _crc16_update(bytes((b0len & 0xFF,)), 0xFFFF)
    return _crc16_update(compressed, crc)


def _depack_a2i(ffver: int, raw: bytes) -> bytes:
    if ffver in (1, 5):
        return decompress_sixpack(raw, _MAX_A2I_DECOMPRESSED)
    if ffver in (2, 6):
        return decompress_lzw(raw, _MAX_A2I_DECOMPRESSED)
    if ffver in (3, 7):
        return decompress_lzss(raw, _MAX_A2I_DECOMPRESSED)
    if ffver in (4, 8):
        return decompress_unpacked(raw, _MAX_A2I_DECOMPRESSED)
    if ffver == 9:
        return decompress_aplib(raw, _MAX_A2I_DECOMPRESSED)
    if ffver == 10:
        return decompress_lzh(raw, _MAX_A2I_DECOMPRESSED)
    raise UnsupportedFormatError(f"Unsupported AdLib Tracker II (.a2i) version {ffver}.")


def _unpack_one_instrument(buf: bytes, offset: int, *, modern: bool, clear_panning: bool = False) -> tuple[A2MInstrument, int]:
    rec_size = 14 if modern else 13
    if offset + rec_size + 1 > len(buf):
        raise TruncatedDataError("Truncated decompressed .a2i instrument record.")
    fm = A2MFMOPLData.from_bytes(buf[offset : offset + 11])
    panning = 0 if clear_panning else buf[offset + 11]
    ft_raw = buf[offset + 12]
    fine_tune = ft_raw - 256 if ft_raw >= 128 else ft_raw
    perc_voice = buf[offset + 13] if modern else 0
    pos = offset + rec_size
    name_len = buf[pos]
    pos += 1
    if pos + name_len > len(buf):
        raise TruncatedDataError("Truncated .a2i instrument name string.")
    name = buf[pos : pos + name_len].decode("latin-1")
    pos += name_len
    return (
        A2MInstrument(
            name=name,
            fm_data=fm,
            panning=panning,
            fine_tune=fine_tune,
            perc_voice=perc_voice,
        ),
        pos,
    )


def _pack_one_instrument(inst: A2MInstrument) -> bytes:
    if not isinstance(inst, A2MInstrument):
        raise FormatError(f"Expected A2MInstrument, got {type(inst).__name__}.")
    if not isinstance(inst.name, str):
        raise FormatError(f"Expected str for A2MInstrument.name, got {type(inst.name).__name__}.")
    try:
        name_b = inst.name.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise FormatError(f"A2MInstrument.name contains non-Latin-1 characters: {exc}") from exc
    if b"\x00" in name_b:
        raise FormatError("A2MInstrument.name cannot contain NUL bytes.")
    if len(name_b) > 255:
        raise FormatError(f"A2MInstrument.name length {len(name_b)} exceeds maximum (255 bytes).")
    if not isinstance(inst.fm_data, A2MFMOPLData):
        raise FormatError(f"Expected A2MFMOPLData for fm_data, got {type(inst.fm_data).__name__}.")
    try:
        fm_bytes = inst.fm_data.to_bytes()
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc
    pan = validate_format_int(inst.panning, min_value=0, max_value=255, name="A2MInstrument.panning")
    ft = validate_format_int(inst.fine_tune, min_value=-128, max_value=127, name="A2MInstrument.fine_tune")
    perc = validate_format_int(inst.perc_voice, min_value=0, max_value=255, name="A2MInstrument.perc_voice")
    return fm_bytes + struct.pack("<BbB", pan, ft, perc) + bytes((len(name_b),)) + name_b


def is_damaged_a2i(data: bytes, filename: str = "") -> bool:
    del filename
    return data.startswith(A2I_MAGIC)


def is_valid_a2i(data: bytes, filename: str = "") -> bool:
    del filename
    if len(data) < 11 or not data.startswith(A2I_MAGIC):
        return False
    try:
        parse_a2i(data)
    except (FormatError, UnsupportedFormatError):
        return False
    return True


def parse_a2i(data: bytes) -> A2MInstrument:
    """Parse a standalone AdLib Tracker II ``.a2i`` (v1..v10, 2-op or 4-op) instrument."""
    if len(data) < 11:
        raise TruncatedDataError("Truncated .a2i header (expected at least 11 bytes).")
    if not data.startswith(A2I_MAGIC):
        raise FormatError(f"Invalid .a2i signature {data[:7]!r} (expected b'_A2ins_').")

    crc16, ffver = struct.unpack_from("<HB", data, 7)
    if ffver < 1 or ffver > A2I_CANONICAL_VERSION:
        raise UnsupportedFormatError(f"Unsupported AdLib Tracker II (.a2i) version {ffver} (supported: 1..10).")

    if ffver <= 8:
        hdr_size = 11
        b0len = data[10]
    else:
        if len(data) < 12:
            raise TruncatedDataError("Truncated .a2i v9/v10 header (expected 12 bytes).")
        hdr_size = 12
        b0len = struct.unpack_from("<H", data, 10)[0]

    if hdr_size + b0len > len(data):
        raise TruncatedDataError(
            f"Truncated .a2i compressed payload (need {hdr_size + b0len} bytes, got {len(data)})."
        )
    compressed = data[hdr_size : hdr_size + b0len]
    expected_crc = compute_a2i_crc16(b0len, compressed)
    if expected_crc != crc16:
        raise FormatError(
            f"AdLib Tracker II (.a2i) CRC-16 mismatch: header has 0x{crc16:04X}, computed 0x{expected_crc:04X}."
        )

    payload = _depack_a2i(ffver, compressed)
    modern = ffver >= 9
    inst, end_pos = _unpack_one_instrument(payload, 0, modern=modern, clear_panning=(ffver <= 4))
    if ffver == 10 and end_pos < len(payload):
        second, _ = _unpack_one_instrument(payload, end_pos, modern=True)
        inst.second_voice = second
    return inst


def serialize_a2i(inst: A2MInstrument) -> bytes:
    """Serialize an :class:`A2MInstrument` to canonical v10 LZH-compressed ``.a2i`` bytes."""
    if not isinstance(inst, A2MInstrument):
        raise TypeError(f"Expected A2MInstrument, got {type(inst).__name__}.")
    raw = _pack_one_instrument(inst)
    if inst.second_voice is not None:
        if inst.second_voice is inst:
            raise FormatError("A2MInstrument.second_voice cannot reference itself.")
        raw += _pack_one_instrument(inst.second_voice)
    compressed = compress_lzh(raw)
    if len(compressed) > 0xFFFF:
        raise FormatError(f"Compressed .a2i payload size {len(compressed)} exceeds 65535 bytes.")
    crc16 = compute_a2i_crc16(len(compressed), compressed)
    return A2I_MAGIC + struct.pack("<HBH", crc16, A2I_CANONICAL_VERSION, len(compressed)) + compressed


def probe_a2i(path: str, data: bytes) -> InstrumentProbeResult:
    """Inspect a standalone AdLib Tracker II ``.a2i`` payload without raising on corruption."""
    if not data.startswith(A2I_MAGIC):
        return InstrumentProbeResult(
            path=path,
            detected_format="a2i",
            supported=False,
            loader="A2MInstrument",
            warnings=(),
            errors=("Missing .a2i signature ('_A2ins_').",),
            metadata={},
        )
    try:
        inst = parse_a2i(data)
    except (FormatError, UnsupportedFormatError) as exc:
        return InstrumentProbeResult(
            path=path,
            detected_format="a2i",
            supported=False,
            loader="A2MInstrument",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    ffver = data[9]
    return InstrumentProbeResult(
        path=path,
        detected_format="a2i",
        supported=True,
        loader="A2MInstrument",
        warnings=(),
        errors=(),
        metadata={
            "name": inst.name,
            "version": ffver,
            "is_4op": inst.second_voice is not None,
            "perc_voice": inst.perc_voice,
        },
    )
