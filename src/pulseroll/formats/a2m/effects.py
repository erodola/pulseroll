"""AdLib Tracker II (``.a2m``) effect command metadata, code mapping, and decoding."""

from __future__ import annotations

import functools

from ..._validation import validate_int
from ...effects import Effect, EffectInfo

__all__ = [
    "A2M_EFFECT_NAMES",
    "A2M_FX_DIGITS",
    "A2M_GLOBAL_EFFECTS",
    "a2m_effect_code_from_int",
    "a2m_effect_int_from_code",
    "decode_a2m_effect",
    "validate_a2m_effect",
]

# Exact 48-character AdLib Tracker II effect digit table (indices 0..47)
A2M_FX_DIGITS: str = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ&%!@=#$~^`><"

_A2M_CODE_TO_INT: dict[str, int] = {ch: idx for idx, ch in enumerate(A2M_FX_DIGITS)}

A2M_EFFECT_NAMES: dict[str, str] = {
    "0": "Arpeggio",
    "1": "Frequency Slide Up",
    "2": "Frequency Slide Down",
    "3": "Tone Portamento",
    "4": "Vibrato",
    "5": "Tone Portamento + Volume Slide",
    "6": "Vibrato + Volume Slide",
    "7": "Fine Frequency Slide Up",
    "8": "Fine Frequency Slide Down",
    "9": "Set Modulator Volume",
    "A": "Volume Slide",
    "B": "Position Jump",
    "C": "Set Instrument Volume",
    "D": "Pattern Break",
    "E": "Set Tempo",
    "F": "Set Speed",
    "G": "Tone Portamento + Fine Volume Slide",
    "H": "Vibrato + Fine Volume Slide",
    "I": "Set Carrier Volume",
    "J": "Set Waveform",
    "K": "Fine Volume Slide",
    "L": "Retrigger Note",
    "M": "Tremolo",
    "N": "Tremor",
    "O": "Arpeggio + Volume Slide",
    "P": "Arpeggio + Fine Volume Slide",
    "Q": "Multi-Retrigger Note",
    "R": "Frequency Slide Up + Volume Slide",
    "S": "Frequency Slide Down + Volume Slide",
    "T": "Fine Frequency Slide Up + Volume Slide",
    "U": "Fine Frequency Slide Down + Volume Slide",
    "V": "Frequency Slide Up + Fine Volume Slide",
    "W": "Frequency Slide Down + Fine Volume Slide",
    "X": "Fine Frequency Slide Up + Fine Volume Slide",
    "Y": "Fine Frequency Slide Down + Fine Volume Slide",
    "Z": "Extended Command",
    "&": "Extended Command 2",
    "%": "Set Global Volume",
    "!": "Swap Arpeggio Table",
    "@": "Swap Vibrato Table",
    "=": "Force Instrument Volume",
    "#": "Extended Command 3",
    "$": "Extra Fine Arpeggio",
    "~": "Extra Fine Vibrato",
    "^": "Extra Fine Tremolo",
    "`": "Set Custom Speed Table",
    ">": "Global Frequency Slide Up",
    "<": "Global Frequency Slide Down",
}

_Z_SUBCOMMANDS: dict[int, str] = {
    0x0: "Set Tremolo Depth",
    0x1: "Set Vibrato Depth",
    0x2: "Set Modulator Attack Rate",
    0x3: "Set Modulator Decay Rate",
    0x4: "Set Modulator Sustain Level",
    0x5: "Set Modulator Release Rate",
    0x6: "Set Carrier Attack Rate",
    0x7: "Set Carrier Decay Rate",
    0x8: "Set Carrier Sustain Level",
    0x9: "Set Carrier Release Rate",
    0xA: "Set Feedback",
    0xB: "Set Panning Position",
    0xC: "Pattern Loop",
    0xD: "Pattern Loop (Recursive)",
    0xE: "Extended Flag Command",
    0xF: "Extended Control Command",
}

_AMP_SUBCOMMANDS: dict[int, str] = {
    0x0: "Pattern Delay (Frames)",
    0x1: "Pattern Delay (Rows)",
    0x2: "Note Delay",
    0x3: "Note Cut",
    0x4: "Fine-Tune Up",
    0x5: "Fine-Tune Down",
    0x6: "Global Volume Slide Up",
    0x7: "Global Volume Slide Down",
    0x8: "Fine Global Volume Slide Up",
    0x9: "Fine Global Volume Slide Down",
    0xA: "Extra Fine Global Volume Slide Up",
    0xB: "Extra Fine Global Volume Slide Down",
    0xC: "Extra Fine Volume Slide Up",
    0xD: "Extra Fine Volume Slide Down",
    0xE: "Extra Fine Frequency Slide Up",
    0xF: "Extra Fine Frequency Slide Down",
}

_HASH_SUBCOMMANDS: dict[int, str] = {
    0x0: "Set Connection (FM/AM)",
    0x1: "Set Modulator Multiplier",
    0x2: "Set Modulator Key Scale Level",
    0x3: "Set Modulator Tremolo",
    0x4: "Set Modulator Vibrato",
    0x5: "Set Modulator KSR",
    0x6: "Set Modulator Sustain",
    0x7: "Set Carrier Multiplier",
    0x8: "Set Carrier Key Scale Level",
    0x9: "Set Carrier Tremolo",
    0xA: "Set Carrier Vibrato",
    0xB: "Set Carrier KSR",
    0xC: "Set Carrier Sustain",
}

A2M_GLOBAL_EFFECTS: frozenset[str] = frozenset({"B", "D", "E", "F"})


def a2m_effect_code_from_int(cmd: int) -> str:
    """Convert an A2M binary effect index (``0..47``) to its 1-character ASCII code."""
    c = validate_int(cmd, min_value=0, max_value=len(A2M_FX_DIGITS) - 1, name="cmd")
    return A2M_FX_DIGITS[c]


def a2m_effect_int_from_code(code: str) -> int:
    """Convert a 1-character A2M effect code to its binary index (``0..47``)."""
    if not isinstance(code, str) or len(code) != 1:
        raise ValueError(f"A2M effect code must be 1 character, got {code!r}.")
    ch = code.upper() if code.isascii() and code.isalpha() else code
    idx = _A2M_CODE_TO_INT.get(ch)
    if idx is None:
        raise ValueError(f"Unsupported A2M effect code {code!r}.")
    return idx


def validate_a2m_effect(effect: Effect) -> tuple[int, int]:
    """Validate an :class:`Effect` against A2M wire constraints, returning ``(def_byte, param_byte)``."""
    if not isinstance(effect, Effect):
        raise TypeError(f"Expected Effect, got {type(effect).__name__}.")
    cmd_i = a2m_effect_int_from_code(effect.code)
    if effect.param is None:
        raise ValueError(f"A2M effect {effect.code!r} requires a parameter (0x00..0xFF).")
    param_i = validate_int(effect.param, min_value=0, max_value=255, name="effect.param")
    if cmd_i == 0 and param_i == 0:
        raise ValueError("A2M arpeggio effect '0' requires a non-zero parameter (0x01..0xFF); '000' denotes no effect.")
    return cmd_i, param_i


@functools.lru_cache(maxsize=2048)
def decode_a2m_effect(effect: Effect) -> EffectInfo:
    """Decode an AdLib Tracker II effect command into an :class:`EffectInfo`."""
    cmd_i, param_i = validate_a2m_effect(effect)
    code = A2M_FX_DIGITS[cmd_i]
    x = (param_i >> 4) & 0x0F
    y = param_i & 0x0F
    if code == "Z":
        name = _Z_SUBCOMMANDS.get(x, "Extended Command")
    elif code == "&":
        name = _AMP_SUBCOMMANDS.get(x, "Extended Command 2")
    elif code == "#":
        name = _HASH_SUBCOMMANDS.get(x, "Extended Command 3")
    else:
        name = A2M_EFFECT_NAMES.get(code, f"Unknown ({code})")
    return EffectInfo(
        code=code,
        param=param_i,
        raw=f"{code}{param_i:02X}",
        name=name,
        x=x,
        y=y,
        value=param_i,
    )
