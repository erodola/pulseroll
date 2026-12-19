"""Little Sound DJ (LSDJ) Game Boy ``.lsdsng`` and 128 KiB ``.sav`` format support."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import (
    DEFAULT_LSDJ_FORMAT_VERSION,
    DEFAULT_LSDJ_TEMPO,
    LSDJ_MAX_NOTE_BYTE,
    LSDJ_MAX_SEMITONE,
    LSDJ_MIN_SEMITONE,
    LSDJProjectData,
    is_damaged_lsdj,
    is_valid_lsdj,
    is_valid_lsdsng,
    is_valid_sav,
    lsdj_bpm_to_tick_hz,
    make_empty_song_bytes,
    probe_lsdj,
)
from .compression import (
    LSDJ_BLOCK_SIZE,
    LSDJ_DEFAULT_INSTRUMENT,
    LSDJ_DEFAULT_WAVE,
    LSDJ_LSDSNG_HEADER_SIZE,
    LSDJ_LSDSNG_NAME_LENGTH,
    LSDJ_SAV_BLOCK_COUNT,
    LSDJ_SAV_MAX_PROJECTS,
    LSDJ_SAV_SIZE,
    LSDJ_SONG_SIZE,
    compress_song_blocks,
    decompress_lsdsng_blocks,
    decompress_sav_project,
)
from .effects import (
    LSDJ_COMMANDS_PRE_V8,
    LSDJ_COMMANDS_V8,
    LSDJ_EFFECT_NAMES,
    LSDJ_GLOBAL_EFFECTS,
    decode_lsdj_command_byte,
    decode_lsdj_effect,
    encode_lsdj_command_code,
)
from .instruments import (
    LSDJ_CHAIN_COUNT,
    LSDJ_CHAIN_LENGTH,
    LSDJ_CHANNEL_NAMES,
    LSDJ_GROOVE_COUNT,
    LSDJ_GROOVE_LENGTH,
    LSDJ_INSTRUMENT_COUNT,
    LSDJ_INSTRUMENT_NAME_LENGTH,
    LSDJ_INSTRUMENT_TYPES,
    LSDJ_PHRASE_COUNT,
    LSDJ_PHRASE_LENGTH,
    LSDJ_SONG_ROW_COUNT,
    LSDJ_SYNTH_COUNT,
    LSDJ_TABLE_COUNT,
    LSDJ_TABLE_LENGTH,
    LSDJ_WAVE_COUNT,
    LSDJBankInfo,
    LSDJChain,
    LSDJChainStep,
    LSDJInstrument,
    LSDJProjectSlot,
    LSDJSynth,
    LSDJTable,
    LSDJTableStep,
    LSDJWave,
)
from .song import LSDJSong

__all__ = [
    "DEFAULT_LSDJ_FORMAT_VERSION",
    "DEFAULT_LSDJ_TEMPO",
    "LSDJBankInfo",
    "LSDJChain",
    "LSDJChainStep",
    "LSDJInstrument",
    "LSDJProjectData",
    "LSDJProjectSlot",
    "LSDJSong",
    "LSDJSynth",
    "LSDJTable",
    "LSDJTableStep",
    "LSDJWave",
    "LSDJ_BLOCK_SIZE",
    "LSDJ_CHAIN_COUNT",
    "LSDJ_CHAIN_LENGTH",
    "LSDJ_CHANNEL_NAMES",
    "LSDJ_COMMANDS_PRE_V8",
    "LSDJ_COMMANDS_V8",
    "LSDJ_DEFAULT_INSTRUMENT",
    "LSDJ_DEFAULT_WAVE",
    "LSDJ_EFFECT_NAMES",
    "LSDJ_GLOBAL_EFFECTS",
    "LSDJ_GROOVE_COUNT",
    "LSDJ_GROOVE_LENGTH",
    "LSDJ_INSTRUMENT_COUNT",
    "LSDJ_INSTRUMENT_NAME_LENGTH",
    "LSDJ_INSTRUMENT_TYPES",
    "LSDJ_LSDSNG_HEADER_SIZE",
    "LSDJ_LSDSNG_NAME_LENGTH",
    "LSDJ_MAX_NOTE_BYTE",
    "LSDJ_MAX_SEMITONE",
    "LSDJ_MIN_SEMITONE",
    "LSDJ_PHRASE_COUNT",
    "LSDJ_PHRASE_LENGTH",
    "LSDJ_SAV_BLOCK_COUNT",
    "LSDJ_SAV_MAX_PROJECTS",
    "LSDJ_SAV_SIZE",
    "LSDJ_SONG_ROW_COUNT",
    "LSDJ_SONG_SIZE",
    "LSDJ_SYNTH_COUNT",
    "LSDJ_TABLE_COUNT",
    "LSDJ_TABLE_LENGTH",
    "LSDJ_WAVE_COUNT",
    "compress_song_blocks",
    "decode_lsdj_command_byte",
    "decode_lsdj_effect",
    "decompress_lsdsng_blocks",
    "decompress_sav_project",
    "encode_lsdj_command_code",
    "is_damaged_lsdj",
    "is_valid_lsdj",
    "is_valid_lsdsng",
    "is_valid_sav",
    "lsdj_bpm_to_tick_hz",
    "make_empty_song_bytes",
    "probe_lsdj",
]


_NON_LSDJ_MAGICS: tuple[bytes, ...] = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"%PDF-",
    b"GIF87a",
    b"GIF89a",
    b"\x7fELF",
    b"RIFF",
    b"OggS",
    b"fLaC",
    b"ID3",
    b"SQLite format 3\x00",
    b"PK\x03\x04",
    b"\x1f\x8b",
    b"BZh",
    b"\xfd7zXZ\x00",
    b"<?xml",
    b"<!DOCTYPE",
    b"<html",
    b"<svg",
)


def _is_plain_text_prefix(data: bytes) -> bool:
    """Return True if ``data`` looks like plain ASCII/UTF-8 text (JSON, XML, source, CSV)."""
    if not data or 0 in data or 0xFF in data:
        return False
    text_bytes = sum(1 for b in data if b in (9, 10, 13) or 0x20 <= b <= 0x7E)
    return text_bytes * 100 >= len(data) * 95


def _might_be_lsdj_head(head: bytes, filename: str = "") -> bool:
    """Fast prefix filter for stream probing of ``.lsdsng`` and ``.sav`` payloads."""
    from ...errors import FormatError, TruncatedDataError
    from .compression import _decompress_one_block

    if filename.lower().endswith((".lsdsng", ".sav")):
        return True
    if head.startswith(_NON_LSDJ_MAGICS):
        return False
    n = len(head)
    # .lsdsng candidate: valid 8-byte ASCII/NUL name + self-consistent 512-byte Block 0
    if n >= LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE:
        name_ok = all(b == 0 or 0x20 <= b <= 0x7E for b in head[:LSDJ_LSDSNG_NAME_LENGTH])
        blk0 = head[LSDJ_LSDSNG_HEADER_SIZE : LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE]
        if name_ok and 0xE0 in blk0:
            try:
                _decompress_one_block(blk0, bytearray())
                return True
            except (FormatError, TruncatedDataError):
                pass
    # .sav candidate (anonymous stream):
    # - Reject plain text / JSON / XML / source streams immediately at 4 KiB
    # - 0x0FF0..0x1000 holds 16 PU1 bookmark slots: valid .sav banks contain >= 1 unset 0xFF slot,
    #   all-zero zeroed bookmarks, or 16 distinct row indices paired with NUL empty phrase steps.
    if n >= 4096:
        if _is_plain_text_prefix(head[:4096]):
            return False
        bm = head[0x0FF0:0x1000]
        if (0xFF in bm) or (bm == b"\x00" * 16):
            return True
        if len(set(bm)) == 16 and head[:0x0FF0].count(0) >= 16:
            return True
    return False


def register() -> None:
    """Register the Little Sound DJ (``.lsdsng`` / ``.sav``) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="lsdj",
            loader_name="LSDJSong",
            extensions=(".lsdsng",),
            ambiguous_extensions=(".sav",),
            check_valid=is_valid_lsdj,
            check_damaged=is_damaged_lsdj,
            probe=probe_lsdj,
            probe_bounded=lambda path, data, cap: probe_lsdj(path, data, max_decompressed_bytes=cap),
            factory=LSDJSong,
            might_match_head=_might_be_lsdj_head,
        )
    )
