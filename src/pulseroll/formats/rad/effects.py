"""Reality AdLib Tracker (``.rad``) effect command metadata and decimal parameter decoding."""

from __future__ import annotations

import functools

from ..._validation import validate_int
from ...effects import Effect, EffectInfo

__all__ = [
    "RAD_EFFECT_NAMES",
    "RAD_GLOBAL_EFFECTS",
    "decode_rad_effect",
    "rad_effect_code_from_int",
    "rad_effect_int_from_code",
]

RAD_EFFECT_NAMES: dict[str, str] = {
    "1": "Portamento Up",
    "2": "Portamento Down",
    "3": "Tone Portamento",
    "5": "Tone Portamento + Volume Slide",
    "A": "Volume Slide",
    "C": "Set Volume",
    "D": "Pattern Break",
    "F": "Set Speed",
    "I": "Ignore Transpose (Riff)",
    "M": "Operator Multiplier (Riff)",
    "R": "Trigger Riff",
    "T": "Transpose Riff",
    "U": "Feedback Control (Riff)",
    "V": "Operator Volume (Riff)",
}

RAD_GLOBAL_EFFECTS: frozenset[str] = frozenset({"D", "F"})


def rad_effect_code_from_int(cmd: int) -> str:
    """Convert a RAD binary effect number (``1..31``) to its 1-character code (``'1'..'9'``, ``'A'..'V'``)."""
    val = validate_int(cmd, min_value=1, max_value=31, name="cmd")
    if val <= 9:
        return chr(ord("0") + val)
    return chr(val + 55)


def rad_effect_int_from_code(code: str) -> int:
    """Convert a RAD 1-character effect code (``'1'..'9'``, ``'A'..'V'``) to its binary number (``1..31``)."""
    if len(code) != 1:
        raise ValueError(f"RAD effect code must be 1 character, got {code!r}.")
    ch = code.upper()
    if "1" <= ch <= "9":
        return ord(ch) - ord("0")
    if "A" <= ch <= "V":
        return ord(ch) - 55
    raise ValueError(f"Unsupported RAD effect code {code!r} (expected '1'..'9' or 'A'..'V').")


@functools.lru_cache(maxsize=2048)
def decode_rad_effect(effect: Effect) -> EffectInfo:
    """Decode a RAD effect command and decimal parameter (``00..99``)."""
    code = effect.code.upper()
    rad_effect_int_from_code(code)
    param = effect.param
    if param is None:
        raw = code
        x = None
        y = None
    else:
        param = validate_int(param, min_value=0, max_value=99, name="param")
        raw = f"{code}{param:02d}"
        x = param // 10
        y = param % 10
    name = RAD_EFFECT_NAMES.get(code, f"Unknown ({code})")
    return EffectInfo(
        code=code,
        param=param,
        raw=raw,
        name=name,
        x=x,
        y=y,
        value=param,
    )
