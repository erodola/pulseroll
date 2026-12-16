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


def _might_be_lsdj_head(head: bytes, filename: str = "") -> bool:
    """Fast prefix filter for stream probing of ``.lsdsng`` and ``.sav`` payloads."""
    if filename.lower().endswith((".lsdsng", ".sav")):
        return True
    n = len(head)
    # .lsdsng candidate: 8-byte ASCII/NUL name + version + at least one 512-byte block containing 0xE0
    if n >= LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE:
        name_ok = all(b == 0 or 0x20 <= b <= 0x7E for b in head[:LSDJ_LSDSNG_NAME_LENGTH])
        if name_ok and 0xE0 in head[LSDJ_LSDSNG_HEADER_SIZE : LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE]:
            return True
    # .sav candidate (anonymous stream): first 4080 bytes are phrase notes (0x00..0x9C) with empty (0x00) steps
    if n >= 4096 and (0 in head[:0x0FF0]) and max(head[:0x0FF0]) <= LSDJ_MAX_NOTE_BYTE:
        return True
    return False


def register() -> None:
    """Register the Little Sound DJ (``.lsdsng`` / ``.sav``) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="lsdj",
            loader_name="LSDJSong",
            extensions=(".lsdsng", ".sav"),
            check_valid=is_valid_lsdj,
            check_damaged=is_damaged_lsdj,
            probe=probe_lsdj,
            factory=LSDJSong,
            might_match_head=_might_be_lsdj_head,
        )
    )
