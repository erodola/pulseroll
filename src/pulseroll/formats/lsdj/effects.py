"""Little Sound DJ (LSDJ) effect command tables, version-aware encoding, and decoding."""

from __future__ import annotations

import functools

from ...effects import Effect, EffectInfo
from ...errors import FormatError

__all__ = [
    "LSDJ_COMMANDS_PRE_V8",
    "LSDJ_COMMANDS_V8",
    "LSDJ_EFFECT_NAMES",
    "LSDJ_GLOBAL_EFFECTS",
    "decode_lsdj_command_byte",
    "decode_lsdj_effect",
    "encode_lsdj_command_code",
]

# Pre-format-v8 (LSDJ < 7.1.0) on-disk command enum (0 = none, 1..22 = commands).
LSDJ_COMMANDS_PRE_V8: tuple[str, ...] = (
    "",
    "A",
    "C",
    "D",
    "E",
    "F",
    "G",
    "H",
    "K",
    "L",
    "M",
    "O",
    "P",
    "R",
    "S",
    "T",
    "V",
    "W",
    "Z",
    "N",
    "X",
    "Q",
    "Y",
)

# Format-v8+ (LSDJ >= 7.1.0) on-disk command enum: B inserted at slot 1, shifting A..Y up by 1.
LSDJ_COMMANDS_V8: tuple[str, ...] = (
    "",
    "B",
    "A",
    "C",
    "D",
    "E",
    "F",
    "G",
    "H",
    "K",
    "L",
    "M",
    "O",
    "P",
    "R",
    "S",
    "T",
    "V",
    "W",
    "Z",
    "N",
    "X",
    "Q",
    "Y",
)

_PRE_V8_TO_BYTE: dict[str, int] = {code: idx for idx, code in enumerate(LSDJ_COMMANDS_PRE_V8)}
_V8_TO_BYTE: dict[str, int] = {code: idx for idx, code in enumerate(LSDJ_COMMANDS_V8)}

LSDJ_EFFECT_NAMES: dict[str, str] = {
    "A": "Run Table",
    "B": "MayBe (Probability / Conditional Hop)",
    "C": "Chord / Arpeggio",
    "D": "Note Delay",
    "E": "Envelope / Wave Volume",
    "F": "Wave Frame / Finetune / Kit Offset",
    "G": "Select Groove",
    "H": "Hop (Phrase Break / Loop)",
    "K": "Kill Note",
    "L": "Legato / Pitch Slide",
    "M": "Master Volume",
    "O": "Panning (Output Routing)",
    "P": "Pitch Bend",
    "R": "Retrigger",
    "S": "Sweep / Noise Shape",
    "T": "Set Tempo (BPM)",
    "V": "Vibrato",
    "W": "Wave / Softsynth Parameter",
    "Z": "Randomize Previous Command",
    "N": "Arduinoboy MIDI Note",
    "X": "Arduinoboy MIDI CC",
    "Q": "Arduinoboy MIDI Pitch Bend",
    "Y": "Arduinoboy MIDI Program Change",
}

LSDJ_GLOBAL_EFFECTS: frozenset[str] = frozenset({"T", "M"})


def decode_lsdj_command_byte(raw: int, format_version: int) -> str:
    """Decode an on-disk LSDJ command byte into its command code (or ``''`` / ``'#XX'``)."""
    if raw == 0:
        return ""
    table = LSDJ_COMMANDS_V8 if format_version >= 8 else LSDJ_COMMANDS_PRE_V8
    if 0 < raw < len(table):
        return table[raw]
    if 0 < raw <= 0xFF:
        return f"#{raw:02X}"
    return ""


def encode_lsdj_command_code(code: str, format_version: int) -> int:
    """Encode an LSDJ command letter (or ``''`` / ``'#XX'``) into its format-version-appropriate byte."""
    up = code.upper()
    if up == "":
        return 0
    if up.startswith("#") and len(up) == 3:
        try:
            raw_id = int(up[1:], 16)
        except ValueError as exc:
            raise FormatError(f"Invalid raw LSDJ effect command {code!r}.") from exc
        if not (1 <= raw_id <= 0xFF):
            raise FormatError(f"Raw LSDJ effect command byte must be in 0x01..0xFF, got {code!r}.")
        return raw_id
    if format_version >= 8:
        val = _V8_TO_BYTE.get(up)
        if val is None:
            raise FormatError(f"Unsupported LSDJ effect command {code!r}.")
        return val
    if up == "B":
        raise FormatError(
            f"LSDJ command 'B' (MayBe) requires format_version >= 8 (song has format_version={format_version})."
        )
    val = _PRE_V8_TO_BYTE.get(up)
    if val is None:
        raise FormatError(f"Unsupported LSDJ effect command {code!r}.")
    return val


@functools.lru_cache(maxsize=2048)
def decode_lsdj_effect(effect: Effect) -> EffectInfo:
    """Decode an LSDJ :class:`~pulseroll.effects.Effect` into structured :class:`EffectInfo`."""
    code = effect.code.upper()
    param = 0 if effect.param is None else effect.param
    x = (param >> 4) & 0x0F
    y = param & 0x0F
    name = LSDJ_EFFECT_NAMES.get(code, f"Unknown ({code})")
    val = param

    if code == "A":
        name = "Stop Table" if param >= 0x20 else "Run Table"
    elif code == "G":
        val = param & 0x1F
    elif code == "H":
        if param == 0xFF:
            name = "Stop Playback"
            val = 0xFF
        else:
            name = "Hop Next Phrase" if x == 0 else "Hop Loop Phrase"
            val = y
    elif code == "P":
        val = param - 256 if param >= 0x80 else param
    elif code == "T":
        val = param + 256 if param < 40 else param

    return EffectInfo(
        code=code,
        param=param,
        raw=effect.raw(),
        name=name,
        x=x,
        y=y,
        value=val,
    )
