"""Little Sound DJ (LSDJ) binary parser, two-stage prober, and lossless serializer (``.lsdsng`` & ``.sav``)."""

from __future__ import annotations

import copy as _copy
from dataclasses import dataclass, field

from ..._binary import DEFAULT_MAX_DECOMPRESSED_BYTES
from ..._validation import parse_note, semitone_to_note, validate_format_int
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Track
from .compression import (
    LSDJ_BLOCK_SIZE,
    LSDJ_DEFAULT_WAVE,
    LSDJ_LSDSNG_HEADER_SIZE,
    LSDJ_LSDSNG_NAME_LENGTH,
    LSDJ_MAX_LSDSNG_BLOCKS,
    LSDJ_SAV_BLOCK_COUNT,
    LSDJ_SAV_BLOCKS_OFFSET,
    LSDJ_SAV_MAX_PROJECTS,
    LSDJ_SAV_SIZE,
    LSDJ_SONG_SIZE,
    compress_song_blocks,
    decompress_lsdsng_blocks,
    decompress_sav_project,
)
from .effects import decode_lsdj_command_byte, encode_lsdj_command_code
from .instruments import (
    LSDJ_CHAIN_COUNT,
    LSDJ_CHAIN_LENGTH,
    LSDJ_GROOVE_COUNT,
    LSDJ_GROOVE_LENGTH,
    LSDJ_INSTRUMENT_COUNT,
    LSDJ_INSTRUMENT_NAME_LENGTH,
    LSDJ_PHRASE_COUNT,
    LSDJ_PHRASE_LENGTH,
    LSDJ_SONG_ROW_COUNT,
    LSDJ_SYNTH_COUNT,
    LSDJ_TABLE_COUNT,
    LSDJ_TABLE_LENGTH,
    LSDJ_WAVE_COUNT,
    LSDJChain,
    LSDJChainStep,
    LSDJInstrument,
    LSDJSynth,
    LSDJTable,
    LSDJTableStep,
    LSDJWave,
)

__all__ = [
    "DEFAULT_LSDJ_FORMAT_VERSION",
    "DEFAULT_LSDJ_TEMPO",
    "LSDJ_MAX_NOTE_BYTE",
    "LSDJ_MIN_SEMITONE",
    "LSDJ_MAX_SEMITONE",
    "LSDJProjectData",
    "build_lsdj_order_matrix",
    "is_damaged_lsdj",
    "is_valid_lsdj",
    "is_valid_lsdsng",
    "is_valid_sav",
    "lsdj_bpm_to_tick_hz",
    "make_empty_song_bytes",
    "parse_lsdsng_bytes",
    "parse_project_memory",
    "parse_sav_bytes",
    "probe_lsdj",
    "serialize_lsdsng_bytes",
    "serialize_project_memory",
    "serialize_sav_bytes",
]

DEFAULT_LSDJ_FORMAT_VERSION: int = 0x16  # LSDJ 9.2L+
DEFAULT_LSDJ_TEMPO: int = 128

# Note byte mapping: 0x00 = empty, 0x01 = C-3 (semitone 36), ..., 0xFF (kit/noise/speech notes).
LSDJ_MIN_SEMITONE: int = 36
LSDJ_MAX_NOTE_BYTE: int = 0xFF
LSDJ_MAX_SEMITONE: int = LSDJ_MIN_SEMITONE + LSDJ_MAX_NOTE_BYTE - 1

# Uncompressed 32 KiB song memory offsets (stable across format versions 0..22+)
_PHRASE_NOTES_OFF = 0x0000
_BOOKMARKS_OFF = 0x0FF0
_GROOVES_OFF = 0x1090
_SONG_CHAINS_OFF = 0x1290
_TABLE_ENVELOPES_OFF = 0x1690
_RB1_OFF = 0x1E78
_INSTRUMENT_NAMES_OFF = 0x1E7A
_TABLE_ALLOC_OFF = 0x2020
_INSTRUMENT_ALLOC_OFF = 0x2040
_CHAIN_PHRASES_OFF = 0x2080
_CHAIN_TRANSPOSES_OFF = 0x2880
_INSTRUMENT_PARAMS_OFF = 0x3080
_TABLE_TRANSPOSES_OFF = 0x3480
_TABLE_CMD1_OFF = 0x3680
_TABLE_VAL1_OFF = 0x3880
_TABLE_CMD2_OFF = 0x3A80
_TABLE_VAL2_OFF = 0x3C80
_RB2_OFF = 0x3E80
_PHRASE_ALLOC_OFF = 0x3E82
_CHAIN_ALLOC_OFF = 0x3EA2
_SYNTH_PARAMS_OFF = 0x3EB2
_TEMPO_OFF = 0x3FB4
_TRANSPOSITION_OFF = 0x3FB5
_SYNTH_OVERWRITES_OFF = 0x3FC4
_PHRASE_COMMANDS_OFF = 0x4000
_PHRASE_VALUES_OFF = 0x4FF0
_WAVES_OFF = 0x6000
_PHRASE_INSTRUMENTS_OFF = 0x7000
_RB3_OFF = 0x7FF0
_FORMAT_VERSION_OFF = 0x7FFF

# .sav filesystem header offsets (relative to start of 128 KiB .sav file)
_SAV_NAMES_OFF = 0x8000
_SAV_VERSIONS_OFF = 0x8100
_SAV_RESERVED_OFF = 0x8120
_SAV_RESERVED_LEN = 30
_SAV_MAGIC_OFF = 0x813E
_SAV_ACTIVE_PROJECT_OFF = 0x8140
_SAV_BLOCK_ALLOC_OFF = 0x8141
_SAV_NO_ACTIVE_PROJECT = 0xFF
_SAV_FREE_BLOCK = 0xFF

_DEFAULT_INSTRUMENT_RECORD = b"\x00\xa8\x00\x00\xff\x00\x00\x03\x00\x00\xd0\x00\x00\x00\xf3\x00"
_SPEECH_NOTE_PREFIXES = ("C ", "C#", "D ", "D#", "E ", "F ", "F#", "G ", "G#", "A ", "A#", "B ")


def lsdj_bpm_to_tick_hz(bpm: int) -> float:
    """Convert an LSDJ BPM (40..295) to ticks per second (4 steps/beat × 6 ticks/step = 24 ticks/beat)."""
    return bpm * 0.4


def _decode_tempo_byte(raw: int) -> int:
    return raw + 256 if raw < 40 else raw


def _encode_tempo_byte(bpm: int) -> int:
    b = validate_format_int(bpm, min_value=40, max_value=295, name="tempo")
    return b - 256 if b > 255 else b


def _rb_marker_count(song_bytes: bytes) -> int:
    if len(song_bytes) < LSDJ_SONG_SIZE:
        return 0
    return (
        int(song_bytes[_RB1_OFF : _RB1_OFF + 2] == b"rb")
        + int(song_bytes[_RB2_OFF : _RB2_OFF + 2] == b"rb")
        + int(song_bytes[_RB3_OFF : _RB3_OFF + 2] == b"rb")
    )


def _has_rb_marker(song_bytes: bytes) -> bool:
    return _rb_marker_count(song_bytes) > 0


def _is_valid_project_name_bytes(raw: bytes) -> bool:
    if len(raw) != LSDJ_LSDSNG_NAME_LENGTH:
        return False
    seen_nul = False
    for b in raw:
        if b == 0:
            seen_nul = True
        elif seen_nul:
            # Allow trailing padding only if printable ASCII or NUL (some tools leave stale bytes after NUL)
            if not (0x20 <= b <= 0x7E):
                return False
        elif not (0x20 <= b <= 0x7E):
            return False
    return True


def _validate_lsdj_name_str(name: object, *, field_name: str = "name", for_save: bool = False) -> None:
    if not isinstance(name, str):
        raise TypeError(f"Expected str for {field_name}, got {type(name).__name__}.")
    for ch in name:
        code = ord(ch)
        if code < 0x20 or code > 0x7E:
            msg = f"LSDJ {field_name} {name!r} contains non-printable/control character {ch!r}; use printable ASCII (0x20..0x7E)."
            if for_save:
                raise FormatError(msg)
            raise ValueError(msg)


def _decode_name_bytes(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").rstrip(" ")


def _encode_name_bytes(name: str, max_len: int, raw_hint: bytes | None = None) -> bytes:
    if raw_hint is not None and len(raw_hint) == max_len and _decode_name_bytes(raw_hint) == name:
        return raw_hint
    _validate_lsdj_name_str(name, for_save=True)
    encoded = name.encode("ascii")[:max_len]
    return encoded.ljust(max_len, b"\x00")


def _signed_i8(b: int) -> int:
    return b - 256 if b >= 0x80 else b


def make_empty_song_bytes(format_version: int = DEFAULT_LSDJ_FORMAT_VERSION) -> bytes:
    """Build a canonical initialized 32 KiB (``0x8000``-byte) empty LSDJ song buffer."""
    ver = validate_format_int(format_version, min_value=0, max_value=255, name="format_version")
    buf = bytearray(LSDJ_SONG_SIZE)
    buf[_BOOKMARKS_OFF : _BOOKMARKS_OFF + 64] = b"\xff" * 64
    for i in range(_GROOVES_OFF, _GROOVES_OFF + LSDJ_GROOVE_COUNT * LSDJ_GROOVE_LENGTH, LSDJ_GROOVE_LENGTH):
        buf[i] = 6
        buf[i + 1] = 6
    buf[_SONG_CHAINS_OFF : _SONG_CHAINS_OFF + LSDJ_SONG_ROW_COUNT * 4] = b"\xff" * (LSDJ_SONG_ROW_COUNT * 4)
    # Default 42 × 4-byte speech word names (C 2 .. F 5)
    for w_idx in range(42):
        oct_num = 2 + (w_idx // 12)
        label = f"{_SPEECH_NOTE_PREFIXES[w_idx % 12]}{oct_num} ".encode("ascii")
        buf[0x1DD0 + w_idx * 4 : 0x1DD0 + (w_idx + 1) * 4] = label
    buf[_RB1_OFF : _RB1_OFF + 2] = b"rb"
    buf[_CHAIN_PHRASES_OFF : _CHAIN_PHRASES_OFF + LSDJ_CHAIN_COUNT * LSDJ_CHAIN_LENGTH] = b"\xff" * (
        LSDJ_CHAIN_COUNT * LSDJ_CHAIN_LENGTH
    )
    for i in range(_INSTRUMENT_PARAMS_OFF, _INSTRUMENT_PARAMS_OFF + LSDJ_INSTRUMENT_COUNT * 16, 16):
        buf[i : i + 16] = _DEFAULT_INSTRUMENT_RECORD
    buf[_RB2_OFF : _RB2_OFF + 2] = b"rb"
    for i in range(_SYNTH_PARAMS_OFF, _SYNTH_PARAMS_OFF + LSDJ_SYNTH_COUNT * 16, 16):
        buf[i + 5] = 0x10
        buf[i + 6] = 0xFF
        buf[i + 9] = 0x10
        buf[i + 10] = 0xFF
    buf[_TEMPO_OFF] = DEFAULT_LSDJ_TEMPO
    buf[0x3FBA:0x3FBC] = b"\x07\x02"
    buf[0x3FC0:0x3FC4] = b"\x00\x20\x00\x01"
    buf[0x3FC6:0x3FCA] = b"\xff\xff\xff\xff"
    for i in range(_WAVES_OFF, _WAVES_OFF + LSDJ_WAVE_COUNT * 16, 16):
        buf[i : i + 16] = LSDJ_DEFAULT_WAVE
    buf[_PHRASE_INSTRUMENTS_OFF : _PHRASE_INSTRUMENTS_OFF + LSDJ_PHRASE_COUNT * LSDJ_PHRASE_LENGTH] = b"\xff" * (
        LSDJ_PHRASE_COUNT * LSDJ_PHRASE_LENGTH
    )
    buf[_RB3_OFF : _RB3_OFF + 2] = b"rb"
    buf[_FORMAT_VERSION_OFF] = ver
    return bytes(buf)


@dataclass
class LSDJProjectData:
    """Complete parsed state of one 32 KiB LSDJ song (working memory, ``.lsdsng``, or ``.sav`` slot)."""

    name: str = ""
    project_version: int = 0
    slot: int | None = None
    format_version: int = DEFAULT_LSDJ_FORMAT_VERSION
    tempo: int = DEFAULT_LSDJ_TEMPO
    transposition: int = 0
    song_chains: list[list[int | None]] = field(
        default_factory=lambda: [[None, None, None, None] for _ in range(LSDJ_SONG_ROW_COUNT)]
    )
    chains: list[LSDJChain] = field(default_factory=lambda: [LSDJChain() for _ in range(LSDJ_CHAIN_COUNT)])
    phrases: dict[int, Track] = field(default_factory=dict)
    phrase_allocated: list[bool] = field(default_factory=lambda: [False] * LSDJ_PHRASE_COUNT)
    instruments: list[LSDJInstrument] = field(
        default_factory=lambda: [LSDJInstrument() for _ in range(LSDJ_INSTRUMENT_COUNT)]
    )
    synths: list[LSDJSynth] = field(default_factory=lambda: [LSDJSynth() for _ in range(LSDJ_SYNTH_COUNT)])
    wavetables: list[LSDJWave] = field(default_factory=lambda: [LSDJWave() for _ in range(LSDJ_WAVE_COUNT)])
    tables: list[LSDJTable] = field(default_factory=lambda: [LSDJTable() for _ in range(LSDJ_TABLE_COUNT)])
    grooves: list[list[int]] = field(
        default_factory=lambda: [[6, 6] + [0] * (LSDJ_GROOVE_LENGTH - 2) for _ in range(LSDJ_GROOVE_COUNT)]
    )
    blocks: tuple[int, ...] = ()
    _raw_memory: bytes = field(default_factory=make_empty_song_bytes, repr=False)
    _raw_name: bytes | None = field(default=None, repr=False)
    _raw_instrument_names: list[bytes] = field(default_factory=list, repr=False)

    def copy(self) -> LSDJProjectData:
        """Return an independent deep copy of this project."""
        return LSDJProjectData(
            name=self.name,
            project_version=self.project_version,
            slot=self.slot,
            format_version=self.format_version,
            tempo=self.tempo,
            transposition=self.transposition,
            song_chains=[row[:] for row in self.song_chains],
            chains=[c.copy() for c in self.chains],
            phrases={k: v.copy() for k, v in self.phrases.items()},
            phrase_allocated=self.phrase_allocated[:],
            instruments=[i.copy() for i in self.instruments],
            synths=[s.copy() for s in self.synths],
            wavetables=[_copy.deepcopy(w) for w in self.wavetables],
            tables=[t.copy() for t in self.tables],
            grooves=[g[:] for g in self.grooves],
            blocks=self.blocks,
            _raw_memory=self._raw_memory,
            _raw_name=self._raw_name,
            _raw_instrument_names=self._raw_instrument_names[:],
        )


def parse_project_memory(
    raw: bytes,
    *,
    name: str = "",
    project_version: int = 0,
    slot: int | None = None,
    blocks: tuple[int, ...] = (),
    raw_name: bytes | None = None,
) -> LSDJProjectData:
    """Parse an uncompressed 32 KiB (``0x8000``-byte) LSDJ song memory image."""
    if len(raw) != LSDJ_SONG_SIZE:
        raise TruncatedDataError(
            f"LSDJ song memory must be exactly {LSDJ_SONG_SIZE} bytes, got {len(raw)}."
        )
    if not _has_rb_marker(raw):
        raise FormatError("LSDJ song memory failed 'rb' initialization marker check.")

    fmt_ver = raw[_FORMAT_VERSION_OFF]
    tempo = _decode_tempo_byte(raw[_TEMPO_OFF])
    transposition = raw[_TRANSPOSITION_OFF]

    # Grooves (32 x 16)
    grooves: list[list[int]] = []
    for g in range(LSDJ_GROOVE_COUNT):
        base = _GROOVES_OFF + g * LSDJ_GROOVE_LENGTH
        grooves.append(list(raw[base : base + LSDJ_GROOVE_LENGTH]))

    # Song chain assignments (256 x 4)
    song_chains: list[list[int | None]] = []
    for r in range(LSDJ_SONG_ROW_COUNT):
        base = _SONG_CHAINS_OFF + r * 4
        row_chs: list[int | None] = []
        for ch in range(4):
            val = raw[base + ch]
            if val == 0xFF:
                row_chs.append(None)
            elif val < LSDJ_CHAIN_COUNT:
                row_chs.append(val)
            else:
                raise FormatError(f"LSDJ song row {r} channel {ch} references invalid chain 0x{val:02X}.")
        song_chains.append(row_chs)

    # Chains (128 x 16)
    chains: list[LSDJChain] = []
    referenced_phrases: set[int] = set()
    for c_idx in range(LSDJ_CHAIN_COUNT):
        alloc = bool(raw[_CHAIN_ALLOC_OFF + (c_idx >> 3)] & (1 << (c_idx & 7)))
        p_base = _CHAIN_PHRASES_OFF + c_idx * LSDJ_CHAIN_LENGTH
        t_base = _CHAIN_TRANSPOSES_OFF + c_idx * LSDJ_CHAIN_LENGTH
        c_steps: list[LSDJChainStep] = []
        for s in range(LSDJ_CHAIN_LENGTH):
            ph = raw[p_base + s]
            tr = _signed_i8(raw[t_base + s])
            if ph == 0xFF:
                c_steps.append(LSDJChainStep(phrase=None, transpose=tr))
            else:
                referenced_phrases.add(ph)
                c_steps.append(LSDJChainStep(phrase=ph, transpose=tr))
        chains.append(LSDJChain(steps=c_steps, allocated=alloc))

    # Phrases (255 x 16) — sparse Track pool
    phrase_allocated: list[bool] = [
        bool(raw[_PHRASE_ALLOC_OFF + (p_idx >> 3)] & (1 << (p_idx & 7)))
        for p_idx in range(LSDJ_PHRASE_COUNT)
    ]
    phrases: dict[int, Track] = {}
    for p_idx in range(LSDJ_PHRASE_COUNT):
        base = p_idx * LSDJ_PHRASE_LENGTH
        cells: dict[int, Cell] = {}
        for step in range(LSDJ_PHRASE_LENGTH):
            idx = base + step
            note_b = raw[_PHRASE_NOTES_OFF + idx]
            inst_b = raw[_PHRASE_INSTRUMENTS_OFF + idx]
            cmd_b = raw[_PHRASE_COMMANDS_OFF + idx]
            val_b = raw[_PHRASE_VALUES_OFF + idx]

            note_str = ""
            if note_b != 0:
                if note_b > LSDJ_MAX_NOTE_BYTE:
                    raise FormatError(
                        f"LSDJ phrase {p_idx:02X} step {step:X} has out-of-range note byte 0x{note_b:02X}."
                    )
                note_str = semitone_to_note(LSDJ_MIN_SEMITONE + note_b - 1)

            inst_val: int | None = None
            if inst_b != 0xFF:
                if inst_b >= LSDJ_INSTRUMENT_COUNT:
                    raise FormatError(
                        f"LSDJ phrase {p_idx:02X} step {step:X} references invalid instrument 0x{inst_b:02X}."
                    )
                inst_val = inst_b

            cmd_code = decode_lsdj_command_byte(cmd_b, fmt_ver) if cmd_b != 0 else ""
            fxs: tuple[Effect | None, ...] = (Effect(cmd_code, val_b),) if cmd_code else ()

            if note_str or inst_val is not None or fxs:
                cells[step] = Cell(note=note_str, instrument=inst_val, effects=fxs)

        if cells or phrase_allocated[p_idx] or p_idx in referenced_phrases:
            phrases[p_idx] = Track._from_cells(LSDJ_PHRASE_LENGTH, cells)

    # Instruments (64)
    instruments: list[LSDJInstrument] = []
    raw_inst_names: list[bytes] = []
    for i_idx in range(LSDJ_INSTRUMENT_COUNT):
        n_off = _INSTRUMENT_NAMES_OFF + i_idx * LSDJ_INSTRUMENT_NAME_LENGTH
        n_raw = raw[n_off : n_off + LSDJ_INSTRUMENT_NAME_LENGTH]
        raw_inst_names.append(n_raw)
        i_name = _decode_name_bytes(n_raw)
        i_alloc = raw[_INSTRUMENT_ALLOC_OFF + i_idx] != 0
        p_off = _INSTRUMENT_PARAMS_OFF + i_idx * 16
        instruments.append(
            LSDJInstrument.from_raw_bytes(
                raw[p_off : p_off + 16],
                name=i_name,
                allocated=i_alloc,
                format_version=fmt_ver,
            )
        )

    # Softsynths (16)
    synths: list[LSDJSynth] = []
    for s_idx in range(LSDJ_SYNTH_COUNT):
        overwritten = bool(raw[_SYNTH_OVERWRITES_OFF + (s_idx >> 3)] & (1 << (s_idx & 7)))
        s_off = _SYNTH_PARAMS_OFF + s_idx * 16
        synths.append(
            LSDJSynth.from_raw_bytes(
                raw[s_off : s_off + 16],
                wave_overwritten=overwritten,
                format_version=fmt_ver,
            )
        )

    # Custom 4-bit wavetables (256, lazily decoded)
    wavetables: list[LSDJWave] = [
        LSDJWave(pending_raw=raw[_WAVES_OFF + w_idx * 16 : _WAVES_OFF + (w_idx + 1) * 16])
        for w_idx in range(LSDJ_WAVE_COUNT)
    ]

    # Tables (32 x 16)
    tables: list[LSDJTable] = []
    for t_idx in range(LSDJ_TABLE_COUNT):
        t_alloc = raw[_TABLE_ALLOC_OFF + t_idx] != 0
        base = t_idx * LSDJ_TABLE_LENGTH
        t_steps: list[LSDJTableStep] = []
        for s in range(LSDJ_TABLE_LENGTH):
            idx = base + s
            t_steps.append(
                LSDJTableStep(
                    envelope=raw[_TABLE_ENVELOPES_OFF + idx],
                    transpose=raw[_TABLE_TRANSPOSES_OFF + idx],
                    cmd1=decode_lsdj_command_byte(raw[_TABLE_CMD1_OFF + idx], fmt_ver),
                    val1=raw[_TABLE_VAL1_OFF + idx],
                    cmd2=decode_lsdj_command_byte(raw[_TABLE_CMD2_OFF + idx], fmt_ver),
                    val2=raw[_TABLE_VAL2_OFF + idx],
                )
            )
        tables.append(LSDJTable(steps=t_steps, allocated=t_alloc))

    return LSDJProjectData(
        name=name,
        project_version=project_version,
        slot=slot,
        format_version=fmt_ver,
        tempo=tempo,
        transposition=transposition,
        song_chains=song_chains,
        chains=chains,
        phrases=phrases,
        phrase_allocated=phrase_allocated,
        instruments=instruments,
        synths=synths,
        wavetables=wavetables,
        tables=tables,
        grooves=grooves,
        blocks=blocks,
        _raw_memory=raw,
        _raw_name=raw_name,
        _raw_instrument_names=raw_inst_names,
    )


def serialize_project_memory(proj: LSDJProjectData) -> bytes:
    """Serialize an :class:`LSDJProjectData` back into its 32 KiB (``0x8000``-byte) memory image."""
    base_raw = proj._raw_memory if len(proj._raw_memory) == LSDJ_SONG_SIZE else make_empty_song_bytes(proj.format_version)
    buf = bytearray(base_raw)

    fmt_ver = validate_format_int(proj.format_version, min_value=0, max_value=255, name="format_version")
    buf[_FORMAT_VERSION_OFF] = fmt_ver
    buf[_TEMPO_OFF] = _encode_tempo_byte(proj.tempo)
    buf[_TRANSPOSITION_OFF] = validate_format_int(proj.transposition, min_value=0, max_value=255, name="transposition")

    # Ensure RB integrity markers are valid
    if not _has_rb_marker(bytes(buf)):
        buf[_RB1_OFF : _RB1_OFF + 2] = b"rb"
        buf[_RB2_OFF : _RB2_OFF + 2] = b"rb"
        buf[_RB3_OFF : _RB3_OFF + 2] = b"rb"

    # Grooves (32 x 16)
    if len(proj.grooves) != LSDJ_GROOVE_COUNT:
        raise FormatError(f"LSDJ project must have {LSDJ_GROOVE_COUNT} grooves, got {len(proj.grooves)}.")
    for g_idx, groove in enumerate(proj.grooves):
        if len(groove) != LSDJ_GROOVE_LENGTH:
            raise FormatError(f"LSDJ groove {g_idx} must have {LSDJ_GROOVE_LENGTH} steps, got {len(groove)}.")
        g_off = _GROOVES_OFF + g_idx * LSDJ_GROOVE_LENGTH
        for s_idx, tick_val in enumerate(groove):
            buf[g_off + s_idx] = validate_format_int(tick_val, min_value=0, max_value=255, name=f"grooves[{g_idx}][{s_idx}]")

    # Song chain assignments (256 x 4)
    if len(proj.song_chains) != LSDJ_SONG_ROW_COUNT:
        raise FormatError(f"LSDJ song_chains must have {LSDJ_SONG_ROW_COUNT} rows, got {len(proj.song_chains)}.")
    used_chains: set[int] = set()
    for r_idx, row in enumerate(proj.song_chains):
        if len(row) != 4:
            raise FormatError(f"LSDJ song_chains[{r_idx}] must have 4 channels, got {len(row)}.")
        base = _SONG_CHAINS_OFF + r_idx * 4
        for ch, c_id in enumerate(row):
            if c_id is None:
                buf[base + ch] = 0xFF
            else:
                cv = validate_format_int(c_id, min_value=0, max_value=LSDJ_CHAIN_COUNT - 1, name=f"song_chains[{r_idx}][{ch}]")
                buf[base + ch] = cv
                used_chains.add(cv)

    # Chains (128 x 16) + allocation bitmask
    if len(proj.chains) != LSDJ_CHAIN_COUNT:
        raise FormatError(f"LSDJ project must have {LSDJ_CHAIN_COUNT} chains, got {len(proj.chains)}.")
    chain_alloc = bytearray(16)
    used_phrases: set[int] = set()
    for c_idx, chain in enumerate(proj.chains):
        if len(chain.steps) != LSDJ_CHAIN_LENGTH:
            raise FormatError(f"LSDJ chain {c_idx} must have {LSDJ_CHAIN_LENGTH} steps, got {len(chain.steps)}.")
        p_base = _CHAIN_PHRASES_OFF + c_idx * LSDJ_CHAIN_LENGTH
        t_base = _CHAIN_TRANSPOSES_OFF + c_idx * LSDJ_CHAIN_LENGTH
        has_phrase = False
        for s_idx, st in enumerate(chain.steps):
            if st.phrase is None:
                buf[p_base + s_idx] = 0xFF
            else:
                pv = validate_format_int(st.phrase, min_value=0, max_value=LSDJ_PHRASE_COUNT - 1, name="phrase")
                buf[p_base + s_idx] = pv
                has_phrase = True
                used_phrases.add(pv)
            tr = validate_format_int(st.transpose, min_value=-128, max_value=127, name="transpose")
            buf[t_base + s_idx] = tr & 0xFF
        if chain.allocated or has_phrase or c_idx in used_chains:
            chain_alloc[c_idx >> 3] |= 1 << (c_idx & 7)
    buf[_CHAIN_ALLOC_OFF : _CHAIN_ALLOC_OFF + 16] = chain_alloc

    # Phrases (255 x 16) + allocation bitmask
    phrase_alloc = bytearray(32)
    for p_idx in range(LSDJ_PHRASE_COUNT):
        tr_obj = proj.phrases.get(p_idx)
        base = p_idx * LSDJ_PHRASE_LENGTH
        has_data = False
        if tr_obj is not None:
            if tr_obj.n_rows != LSDJ_PHRASE_LENGTH:
                raise FormatError(
                    f"LSDJ phrase {p_idx:02X} must have {LSDJ_PHRASE_LENGTH} rows, got {tr_obj.n_rows}."
                )
            for step in range(LSDJ_PHRASE_LENGTH):
                idx = base + step
                cell = tr_obj._peek_fast(step)
                if cell is None or cell.is_empty():
                    buf[_PHRASE_NOTES_OFF + idx] = 0
                    buf[_PHRASE_INSTRUMENTS_OFF + idx] = 0xFF
                    if buf[_PHRASE_COMMANDS_OFF + idx] != 0:
                        buf[_PHRASE_COMMANDS_OFF + idx] = 0
                        buf[_PHRASE_VALUES_OFF + idx] = 0
                    continue
                has_data = True
                if cell.note:
                    parsed = parse_note(cell.note)
                    if parsed is None:
                        raise FormatError(f"Unsupported LSDJ note {cell.note!r} in phrase {p_idx:02X} step {step:X}.")
                    semi = parsed[1] * 12 + parsed[0]
                    if not (LSDJ_MIN_SEMITONE <= semi <= LSDJ_MAX_SEMITONE):
                        raise FormatError(
                            f"LSDJ note {cell.note!r} out of range C-3..D-24 in phrase {p_idx:02X} step {step:X}."
                        )
                    buf[_PHRASE_NOTES_OFF + idx] = semi - LSDJ_MIN_SEMITONE + 1
                else:
                    buf[_PHRASE_NOTES_OFF + idx] = 0

                if cell.instrument is not None:
                    buf[_PHRASE_INSTRUMENTS_OFF + idx] = validate_format_int(
                        cell.instrument, min_value=0, max_value=LSDJ_INSTRUMENT_COUNT - 1, name="instrument"
                    )
                else:
                    buf[_PHRASE_INSTRUMENTS_OFF + idx] = 0xFF

                if cell.volume is not None:
                    raise FormatError("LSDJ phrases do not have a separate volume column; use Exy/Mxx effects.")

                fx = cell.get_effect(0)
                if len(cell.effects) > 1:
                    raise FormatError("LSDJ phrases support at most 1 effect column per step.")
                if fx is not None:
                    cmd_b = encode_lsdj_command_code(fx.code, fmt_ver)
                    val_b = validate_format_int(0 if fx.param is None else fx.param, min_value=0, max_value=255, name="effect.param")
                    buf[_PHRASE_COMMANDS_OFF + idx] = cmd_b
                    buf[_PHRASE_VALUES_OFF + idx] = val_b
                else:
                    if buf[_PHRASE_COMMANDS_OFF + idx] != 0:
                        buf[_PHRASE_COMMANDS_OFF + idx] = 0
                        buf[_PHRASE_VALUES_OFF + idx] = 0
        else:
            # Clear phrase if it was explicitly removed from proj.phrases
            for step in range(LSDJ_PHRASE_LENGTH):
                idx = base + step
                buf[_PHRASE_NOTES_OFF + idx] = 0
                buf[_PHRASE_INSTRUMENTS_OFF + idx] = 0xFF
                if buf[_PHRASE_COMMANDS_OFF + idx] != 0:
                    buf[_PHRASE_COMMANDS_OFF + idx] = 0
                    buf[_PHRASE_VALUES_OFF + idx] = 0

        was_alloc = p_idx < len(proj.phrase_allocated) and proj.phrase_allocated[p_idx]
        if was_alloc or has_data or p_idx in used_phrases:
            phrase_alloc[p_idx >> 3] |= 1 << (p_idx & 7)
    # Preserve phrase 0xFF sentinel bit (0x3EA1 bit 7) used in v2/v3 songs
    phrase_alloc[31] |= buf[_PHRASE_ALLOC_OFF + 31] & 0x80
    buf[_PHRASE_ALLOC_OFF : _PHRASE_ALLOC_OFF + 32] = phrase_alloc

    # Instruments (64)
    if len(proj.instruments) != LSDJ_INSTRUMENT_COUNT:
        raise FormatError(
            f"LSDJ project must have {LSDJ_INSTRUMENT_COUNT} instruments, got {len(proj.instruments)}."
        )
    for i_idx, inst in enumerate(proj.instruments):
        hint = proj._raw_instrument_names[i_idx] if i_idx < len(proj._raw_instrument_names) else None
        n_off = _INSTRUMENT_NAMES_OFF + i_idx * LSDJ_INSTRUMENT_NAME_LENGTH
        buf[n_off : n_off + LSDJ_INSTRUMENT_NAME_LENGTH] = _encode_name_bytes(
            inst.name, LSDJ_INSTRUMENT_NAME_LENGTH, raw_hint=hint
        )
        buf[_INSTRUMENT_ALLOC_OFF + i_idx] = 1 if inst.allocated else 0
        p_off = _INSTRUMENT_PARAMS_OFF + i_idx * 16
        buf[p_off : p_off + 16] = inst.to_raw_bytes(fmt_ver)

    # Softsynths (16)
    if len(proj.synths) != LSDJ_SYNTH_COUNT:
        raise FormatError(f"LSDJ project must have {LSDJ_SYNTH_COUNT} synths, got {len(proj.synths)}.")
    synth_ov = bytearray(2)
    for s_idx, synth in enumerate(proj.synths):
        s_off = _SYNTH_PARAMS_OFF + s_idx * 16
        buf[s_off : s_off + 16] = synth.to_raw_bytes(fmt_ver)
        if synth.wave_overwritten:
            synth_ov[s_idx >> 3] |= 1 << (s_idx & 7)
    buf[_SYNTH_OVERWRITES_OFF : _SYNTH_OVERWRITES_OFF + 2] = synth_ov

    # Wavetables (256)
    if len(proj.wavetables) != LSDJ_WAVE_COUNT:
        raise FormatError(f"LSDJ project must have {LSDJ_WAVE_COUNT} wavetables, got {len(proj.wavetables)}.")
    for w_idx, wave in enumerate(proj.wavetables):
        w_off = _WAVES_OFF + w_idx * 16
        buf[w_off : w_off + 16] = wave.to_raw_bytes()

    # Tables (32 x 16)
    if len(proj.tables) != LSDJ_TABLE_COUNT:
        raise FormatError(f"LSDJ project must have {LSDJ_TABLE_COUNT} tables, got {len(proj.tables)}.")
    for t_idx, table in enumerate(proj.tables):
        if len(table.steps) != LSDJ_TABLE_LENGTH:
            raise FormatError(f"LSDJ table {t_idx} must have {LSDJ_TABLE_LENGTH} steps, got {len(table.steps)}.")
        buf[_TABLE_ALLOC_OFF + t_idx] = 1 if table.allocated else 0
        base = t_idx * LSDJ_TABLE_LENGTH
        for s_idx, t_step in enumerate(table.steps):
            idx = base + s_idx
            buf[_TABLE_ENVELOPES_OFF + idx] = validate_format_int(
                t_step.envelope, min_value=0, max_value=255, name="envelope"
            )
            buf[_TABLE_TRANSPOSES_OFF + idx] = validate_format_int(
                t_step.transpose, min_value=0, max_value=255, name="transpose"
            )
            buf[_TABLE_CMD1_OFF + idx] = encode_lsdj_command_code(t_step.cmd1, fmt_ver)
            buf[_TABLE_VAL1_OFF + idx] = validate_format_int(t_step.val1, min_value=0, max_value=255, name="val1")
            buf[_TABLE_CMD2_OFF + idx] = encode_lsdj_command_code(t_step.cmd2, fmt_ver)
            buf[_TABLE_VAL2_OFF + idx] = validate_format_int(t_step.val2, min_value=0, max_value=255, name="val2")

    return bytes(buf)


def build_lsdj_order_matrix(
    proj: LSDJProjectData,
) -> tuple[OrderMatrix, list[list[tuple[int, int, int, int]]]]:
    """Flatten a project's Song -> Chain -> Phrase hierarchy into an :class:`OrderMatrix`.

    Returns ``(order_matrix, channel_steps)`` where ``channel_steps[ch]`` is a list of
    ``(phrase_idx, transpose, chain_idx, chain_step_idx)`` for channel ``ch`` starting from
    the first contiguous chain block on that channel (typically song row 0).
    """
    channel_steps: list[list[tuple[int, int, int, int]]] = [[], [], [], []]

    # Determine starting song row: row 0 normally; if row 0 is completely empty on all 4 channels,
    # start from the first non-empty song row if one exists so live-set banks remain inspectable.
    start_row = 0
    if all(proj.song_chains[0][ch] is None for ch in range(4)):
        for r in range(1, LSDJ_SONG_ROW_COUNT):
            if any(proj.song_chains[r][ch] is not None for ch in range(4)):
                start_row = r
                break

    for ch in range(4):
        steps = channel_steps[ch]
        for r in range(start_row, LSDJ_SONG_ROW_COUNT):
            c_id = proj.song_chains[r][ch]
            if c_id is None:
                break
            chain = proj.chains[c_id]
            for s_idx, c_step in enumerate(chain.steps):
                if c_step.phrase is None:
                    break
                steps.append((c_step.phrase, c_step.transpose, c_id, s_idx))

    n_orders = max((len(s) for s in channel_steps), default=0)
    if n_orders == 0:
        # Empty project: present 1 synthetic silent order referencing phrase 0 so OrderMatrix is non-empty.
        if 0 not in proj.phrases:
            proj.phrases[0] = Track(LSDJ_PHRASE_LENGTH)
        return OrderMatrix(4, [[0, 0, 0, 0]]), channel_steps

    rows: list[list[int]] = []
    transposes: list[list[int]] = []
    for o_idx in range(n_orders):
        o_row: list[int] = []
        o_tr: list[int] = []
        for ch in range(4):
            c_steps = channel_steps[ch]
            if not c_steps:
                if 0 not in proj.phrases:
                    proj.phrases[0] = Track(LSDJ_PHRASE_LENGTH)
                o_row.append(0)
                o_tr.append(0)
            else:
                ph, tr, _, _ = c_steps[o_idx % len(c_steps)]
                if ph not in proj.phrases:
                    proj.phrases[ph] = Track(LSDJ_PHRASE_LENGTH)
                o_row.append(ph)
                o_tr.append(tr)
        rows.append(o_row)
        transposes.append(o_tr)

    return OrderMatrix(4, rows, transposes=transposes), channel_steps


def parse_lsdsng_bytes(
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> LSDJProjectData:
    """Parse a single compressed ``.lsdsng`` project file."""
    if len(data) < LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE:
        raise TruncatedDataError(
            f"LSDJ .lsdsng file too short ({len(data)} bytes; minimum {LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE})."
        )
    if LSDJ_SONG_SIZE > max_decompressed_bytes:
        raise FormatError(
            f"LSDJ decompressed payload ({LSDJ_SONG_SIZE} bytes) exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
        )
    raw_name = data[:LSDJ_LSDSNG_NAME_LENGTH]
    if not _is_valid_project_name_bytes(raw_name):
        raise FormatError("Invalid ASCII project name in LSDJ .lsdsng header.")
    name = _decode_name_bytes(raw_name)
    proj_ver = data[LSDJ_LSDSNG_NAME_LENGTH]
    blocks_payload = data[LSDJ_LSDSNG_HEADER_SIZE:]
    song_mem = decompress_lsdsng_blocks(blocks_payload)
    n_blocks = len(blocks_payload) // LSDJ_BLOCK_SIZE
    return parse_project_memory(
        song_mem,
        name=name,
        project_version=proj_ver,
        slot=None,
        blocks=tuple(range(1, n_blocks + 1)),
        raw_name=raw_name,
    )


def serialize_lsdsng_bytes(proj: LSDJProjectData) -> bytes:
    """Serialize an :class:`LSDJProjectData` into a standalone ``.lsdsng`` file."""
    song_mem = serialize_project_memory(proj)
    blocks = compress_song_blocks(song_mem, start_block=1, max_blocks=LSDJ_MAX_LSDSNG_BLOCKS)
    raw_name = _encode_name_bytes(proj.name, LSDJ_LSDSNG_NAME_LENGTH, raw_hint=proj._raw_name)
    proj_ver = validate_format_int(proj.project_version, min_value=0, max_value=255, name="project_version")
    return raw_name + bytes((proj_ver,)) + b"".join(blocks)


def parse_sav_bytes(
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[LSDJProjectData, list[LSDJProjectData], int | None, bytes]:
    """Parse a 128 KiB LSDJ ``.sav`` Game Boy SRAM flashcart bank.

    Returns ``(working_project, archived_projects, active_project_slot, reserved_30_bytes)``.
    """
    if len(data) != LSDJ_SAV_SIZE:
        raise TruncatedDataError(
            f"LSDJ .sav file must be exactly {LSDJ_SAV_SIZE} bytes (128 KiB), got {len(data)}."
        )
    if data[_SAV_MAGIC_OFF : _SAV_MAGIC_OFF + 2] != b"jk":
        raise FormatError("Missing 'jk' SRAM initialization magic at offset 0x813E in LSDJ .sav file.")

    working_raw = data[:LSDJ_SONG_SIZE]
    active_raw = data[_SAV_ACTIVE_PROJECT_OFF]
    active_slot: int | None = None if active_raw == _SAV_NO_ACTIVE_PROJECT else active_raw
    if active_slot is not None and not (0 <= active_slot < LSDJ_SAV_MAX_PROJECTS):
        raise FormatError(f"Invalid active project slot 0x{active_raw:02X} in LSDJ .sav header.")

    reserved_30 = data[_SAV_RESERVED_OFF : _SAV_RESERVED_OFF + _SAV_RESERVED_LEN]
    bat = data[_SAV_BLOCK_ALLOC_OFF : _SAV_BLOCK_ALLOC_OFF + LSDJ_SAV_BLOCK_COUNT]

    # Validate block allocation table owners
    occupied_slots: set[int] = set()
    for b_idx, owner in enumerate(bat):
        if owner == _SAV_FREE_BLOCK:
            continue
        if owner >= LSDJ_SAV_MAX_PROJECTS:
            raise FormatError(
                f"LSDJ .sav block allocation table entry {b_idx + 1} has invalid project owner 0x{owner:02X}."
            )
        occupied_slots.add(owner)

    # Parse occupied archived project slots in ascending slot order (0..31)
    if len(occupied_slots) * LSDJ_SONG_SIZE > max_decompressed_bytes:
        raise FormatError(
            f"LSDJ .sav archived decompressed payload ({len(occupied_slots) * LSDJ_SONG_SIZE} bytes) "
            f"exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
        )
    archived: list[LSDJProjectData] = []
    slot_names: dict[int, str] = {}
    slot_versions: dict[int, int] = {}
    for slot in sorted(occupied_slots):
        n_off = _SAV_NAMES_OFF + slot * LSDJ_LSDSNG_NAME_LENGTH
        n_raw = data[n_off : n_off + LSDJ_LSDSNG_NAME_LENGTH]
        p_name = _decode_name_bytes(n_raw)
        p_ver = data[_SAV_VERSIONS_OFF + slot]
        song_mem, used_blocks = decompress_sav_project(data, slot, bat)
        proj = parse_project_memory(
            song_mem,
            name=p_name,
            project_version=p_ver,
            slot=slot,
            blocks=used_blocks,
            raw_name=n_raw,
        )
        archived.append(proj)
        slot_names[slot] = p_name
        slot_versions[slot] = p_ver

    # Working memory song (0x0000..0x7FFF)
    work_name = slot_names.get(active_slot, "") if active_slot is not None else ""
    work_ver = slot_versions.get(active_slot, 0) if active_slot is not None else 0
    working = parse_project_memory(
        working_raw,
        name=work_name,
        project_version=work_ver,
        slot=None,
        blocks=(),
    )

    return working, archived, active_slot, reserved_30


def serialize_sav_bytes(
    working: LSDJProjectData,
    archived: list[LSDJProjectData],
    *,
    active_project: int | None = None,
    reserved_30: bytes = b"\x00" * _SAV_RESERVED_LEN,
) -> bytes:
    """Serialize working memory + up to 32 archived projects into a 128 KiB ``.sav`` bank."""
    if len(archived) > LSDJ_SAV_MAX_PROJECTS:
        raise FormatError(
            f"LSDJ .sav supports at most {LSDJ_SAV_MAX_PROJECTS} archived projects, got {len(archived)}."
        )
    if active_project is not None:
        validate_format_int(active_project, min_value=0, max_value=LSDJ_SAV_MAX_PROJECTS - 1, name="active_project")

    out = bytearray(LSDJ_SAV_SIZE)

    # 1. Working memory song (0x0000..0x7FFF)
    out[:LSDJ_SONG_SIZE] = serialize_project_memory(working)

    # 2. Filesystem header (0x8000..0x81FF)
    res = reserved_30[:_SAV_RESERVED_LEN].ljust(_SAV_RESERVED_LEN, b"\x00")
    out[_SAV_RESERVED_OFF : _SAV_RESERVED_OFF + _SAV_RESERVED_LEN] = res
    out[_SAV_MAGIC_OFF : _SAV_MAGIC_OFF + 2] = b"jk"
    out[_SAV_ACTIVE_PROJECT_OFF] = _SAV_NO_ACTIVE_PROJECT if active_project is None else active_project
    out[_SAV_BLOCK_ALLOC_OFF : _SAV_BLOCK_ALLOC_OFF + LSDJ_SAV_BLOCK_COUNT] = bytes(
        (_SAV_FREE_BLOCK,) * LSDJ_SAV_BLOCK_COUNT
    )

    # Assign unique slots (0..31)
    by_slot: dict[int, LSDJProjectData] = {}
    next_auto_slot = 0
    for proj in archived:
        slot = proj.slot
        if slot is None:
            while next_auto_slot in by_slot:
                next_auto_slot += 1
            slot = next_auto_slot
        validate_format_int(slot, min_value=0, max_value=LSDJ_SAV_MAX_PROJECTS - 1, name="slot")
        if slot in by_slot:
            raise FormatError(f"Duplicate LSDJ .sav project slot {slot}.")
        by_slot[slot] = proj

    # 3. Compress archived projects sequentially into the 191 SRAM data blocks
    cur_block = 1  # 1-based block ID (1..191)
    for slot in sorted(by_slot):
        proj = by_slot[slot]
        n_off = _SAV_NAMES_OFF + slot * LSDJ_LSDSNG_NAME_LENGTH
        out[n_off : n_off + LSDJ_LSDSNG_NAME_LENGTH] = _encode_name_bytes(
            proj.name, LSDJ_LSDSNG_NAME_LENGTH, raw_hint=proj._raw_name
        )
        out[_SAV_VERSIONS_OFF + slot] = validate_format_int(
            proj.project_version, min_value=0, max_value=255, name="project_version"
        )
        remaining = LSDJ_SAV_BLOCK_COUNT - (cur_block - 1)
        if remaining <= 0:
            raise FormatError("LSDJ .sav SRAM bank full (exceeds 191 compressed blocks).")
        song_mem = serialize_project_memory(proj)
        blocks = compress_song_blocks(song_mem, start_block=cur_block, max_blocks=remaining)
        for blk in blocks:
            b_off = LSDJ_SAV_BLOCKS_OFFSET + (cur_block - 1) * LSDJ_BLOCK_SIZE
            out[b_off : b_off + LSDJ_BLOCK_SIZE] = blk
            out[_SAV_BLOCK_ALLOC_OFF + (cur_block - 1)] = slot
            cur_block += 1

    return bytes(out)


def _validate_sav_header_and_bat(data: bytes) -> tuple[int | None, set[int], bytes]:
    """Validate 128 KiB ``.sav`` header magic, active project index, and BAT owner values."""
    active_raw = data[_SAV_ACTIVE_PROJECT_OFF]
    active_slot: int | None = None if active_raw == _SAV_NO_ACTIVE_PROJECT else active_raw
    if active_slot is not None and not (0 <= active_slot < LSDJ_SAV_MAX_PROJECTS):
        raise FormatError(f"Invalid active project slot 0x{active_raw:02X} in LSDJ .sav header.")
    bat = data[_SAV_BLOCK_ALLOC_OFF : _SAV_BLOCK_ALLOC_OFF + LSDJ_SAV_BLOCK_COUNT]
    occupied: set[int] = set()
    for b_idx, owner in enumerate(bat):
        if owner == _SAV_FREE_BLOCK:
            continue
        if owner >= LSDJ_SAV_MAX_PROJECTS:
            raise FormatError(
                f"LSDJ .sav block allocation table entry {b_idx + 1} has invalid project owner 0x{owner:02X}."
            )
        occupied.add(owner)
    return active_slot, occupied, bat


def is_valid_sav(data: bytes) -> bool:
    """Return ``True`` if ``data`` is a structurally valid 128 KiB LSDJ ``.sav`` bank."""
    if len(data) != LSDJ_SAV_SIZE:
        return False
    if data[_SAV_MAGIC_OFF : _SAV_MAGIC_OFF + 2] != b"jk" or not _has_rb_marker(data[:LSDJ_SONG_SIZE]):
        return False
    active_raw = data[_SAV_ACTIVE_PROJECT_OFF]
    if active_raw != _SAV_NO_ACTIVE_PROJECT and active_raw >= LSDJ_SAV_MAX_PROJECTS:
        return False
    bat = data[_SAV_BLOCK_ALLOC_OFF : _SAV_BLOCK_ALLOC_OFF + LSDJ_SAV_BLOCK_COUNT]
    return all(owner == _SAV_FREE_BLOCK or owner < LSDJ_SAV_MAX_PROJECTS for owner in bat)


def is_valid_lsdsng(data: bytes) -> bool:
    """Return ``True`` if ``data`` is a valid compressed LSDJ ``.lsdsng`` project."""
    size = len(data)
    if size < LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE:
        return False
    if size > LSDJ_LSDSNG_HEADER_SIZE + LSDJ_MAX_LSDSNG_BLOCKS * LSDJ_BLOCK_SIZE:
        return False
    if (size - LSDJ_LSDSNG_HEADER_SIZE) % LSDJ_BLOCK_SIZE != 0:
        return False
    if not _is_valid_project_name_bytes(data[:LSDJ_LSDSNG_NAME_LENGTH]):
        return False
    try:
        song_mem = decompress_lsdsng_blocks(data[LSDJ_LSDSNG_HEADER_SIZE:])
    except (FormatError, TruncatedDataError):
        return False
    return _has_rb_marker(song_mem)


def is_valid_lsdj(data: bytes) -> bool:
    """Return ``True`` if ``data`` is a valid LSDJ ``.sav`` or ``.lsdsng`` file."""
    return is_valid_sav(data) or is_valid_lsdsng(data)


def is_damaged_lsdj(data: bytes) -> bool:
    """Return ``True`` if ``data`` matches a valid LSDJ file or exhibits a strong damaged ``.sav`` signature."""
    if is_valid_lsdsng(data):
        return True
    if (
        len(data) >= _SAV_MAGIC_OFF + 2
        and data[_SAV_MAGIC_OFF : _SAV_MAGIC_OFF + 2] == b"jk"
        and _has_rb_marker(data[:LSDJ_SONG_SIZE])
    ):
        return True
    if len(data) == LSDJ_SAV_SIZE and _rb_marker_count(data[:LSDJ_SONG_SIZE]) >= 2:
        return True
    return False


def _probe_sav_lightweight(
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[int | None, int, int, str]:
    """Lightweight header/BAT/block-chain probe for 128 KiB ``.sav`` files (avoids full 32-song parse)."""
    active_slot, occupied_slots, bat = _validate_sav_header_and_bat(data)
    if len(occupied_slots) * LSDJ_SONG_SIZE > max_decompressed_bytes:
        raise FormatError(
            f"LSDJ .sav archived decompressed payload ({len(occupied_slots) * LSDJ_SONG_SIZE} bytes) "
            f"exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
        )
    used_blocks = 0
    for slot in sorted(occupied_slots):
        # Verify block chain acyclicity, bounds, ownership, and uncompressed size without parsing song structs.
        song_mem, chain = decompress_sav_project(data, slot, bat)
        if not _has_rb_marker(song_mem):
            raise FormatError(f"LSDJ .sav project slot {slot} failed 'rb' initialization marker check.")
        used_blocks += len(chain)
    work_name = ""
    if active_slot is not None and active_slot in occupied_slots:
        n_off = _SAV_NAMES_OFF + active_slot * LSDJ_LSDSNG_NAME_LENGTH
        work_name = _decode_name_bytes(data[n_off : n_off + LSDJ_LSDSNG_NAME_LENGTH])
    return active_slot, len(occupied_slots), used_blocks, work_name


def probe_lsdj(
    path: str,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> ProbeResult:
    """Lightweight format probe for LSDJ ``.lsdsng`` and ``.sav`` files."""
    lower = path.lower()
    is_sav_candidate = (
        len(data) == LSDJ_SAV_SIZE
        or (len(data) >= _SAV_MAGIC_OFF + 2 and data[_SAV_MAGIC_OFF : _SAV_MAGIC_OFF + 2] == b"jk")
        or lower.endswith(".sav")
    )

    if is_sav_candidate and not is_valid_lsdsng(data):
        if len(data) != LSDJ_SAV_SIZE:
            return ProbeResult(
                path=path,
                detected_format="lsdj",
                supported=False,
                loader="LSDJSong",
                warnings=(),
                errors=(f"LSDJ .sav file must be exactly {LSDJ_SAV_SIZE} bytes (128 KiB), got {len(data)}.",),
                metadata={"container": "sav"},
            )
        if data[_SAV_MAGIC_OFF : _SAV_MAGIC_OFF + 2] != b"jk":
            return ProbeResult(
                path=path,
                detected_format="lsdj",
                supported=False,
                loader="LSDJSong",
                warnings=(),
                errors=("Missing 'jk' SRAM initialization magic at offset 0x813E.",),
                metadata={"container": "sav"},
            )
        if not _has_rb_marker(data[:LSDJ_SONG_SIZE]):
            return ProbeResult(
                path=path,
                detected_format="lsdj",
                supported=False,
                loader="LSDJSong",
                warnings=(),
                errors=("LSDJ working memory failed 'rb' initialization marker check.",),
                metadata={"container": "sav"},
            )
        try:
            active_slot, project_count, used_blocks, work_name = _probe_sav_lightweight(
                data, max_decompressed_bytes=max_decompressed_bytes
            )
        except (FormatError, TruncatedDataError) as exc:
            return ProbeResult(
                path=path,
                detected_format="lsdj",
                supported=False,
                loader="LSDJSong",
                warnings=(),
                errors=(str(exc),),
                metadata={"container": "sav"},
            )
        return ProbeResult(
            path=path,
            detected_format="lsdj",
            supported=True,
            loader="LSDJSong",
            warnings=(),
            errors=(),
            metadata={
                "container": "sav",
                "title": work_name,
                "system": "Game Boy DMG",
                "channels": 4,
                "format_version": data[_FORMAT_VERSION_OFF],
                "tempo": _decode_tempo_byte(data[_TEMPO_OFF]),
                "active_project": active_slot,
                "project_count": project_count,
                "subsongs": 1 + project_count,
                "used_blocks": used_blocks,
                "free_blocks": LSDJ_SAV_BLOCK_COUNT - used_blocks,
                "total_blocks": LSDJ_SAV_BLOCK_COUNT,
            },
        )

    # .lsdsng candidate: lightweight decompress + metadata-only inspect (no full song parse)
    try:
        if len(data) < LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE:
            raise TruncatedDataError(
                f"LSDJ .lsdsng file too short ({len(data)} bytes; minimum {LSDJ_LSDSNG_HEADER_SIZE + LSDJ_BLOCK_SIZE})."
            )
        raw_name = data[:LSDJ_LSDSNG_NAME_LENGTH]
        if not _is_valid_project_name_bytes(raw_name):
            raise FormatError("Invalid ASCII project name in LSDJ .lsdsng header.")
        name = _decode_name_bytes(raw_name)
        proj_ver = data[LSDJ_LSDSNG_NAME_LENGTH]
        if LSDJ_SONG_SIZE > max_decompressed_bytes:
            raise FormatError(
                f"LSDJ decompressed payload ({LSDJ_SONG_SIZE} bytes) exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
            )
        blocks_payload = data[LSDJ_LSDSNG_HEADER_SIZE:]
        song_mem = decompress_lsdsng_blocks(blocks_payload)
        if not _has_rb_marker(song_mem):
            raise FormatError("LSDJ song memory failed 'rb' initialization marker check.")
    except (FormatError, TruncatedDataError) as exc:
        return ProbeResult(
            path=path,
            detected_format="lsdj",
            supported=False,
            loader="LSDJSong",
            warnings=(),
            errors=(str(exc),),
            metadata={"container": "lsdsng"},
        )

    n_blocks = len(blocks_payload) // LSDJ_BLOCK_SIZE
    return ProbeResult(
        path=path,
        detected_format="lsdj",
        supported=True,
        loader="LSDJSong",
        warnings=(),
        errors=(),
        metadata={
            "container": "lsdsng",
            "title": name,
            "system": "Game Boy DMG",
            "channels": 4,
            "project_name": name,
            "project_version": proj_ver,
            "format_version": song_mem[_FORMAT_VERSION_OFF],
            "tempo": _decode_tempo_byte(song_mem[_TEMPO_OFF]),
            "block_count": n_blocks,
            "subsongs": 1,
        },
    )
