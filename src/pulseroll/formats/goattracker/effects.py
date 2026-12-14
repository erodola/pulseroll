"""GoatTracker 2 (``.sng``) pattern effect command metadata and decoding."""

from __future__ import annotations

import functools

from ...effects import Effect, EffectInfo

__all__ = [
    "GOATTRACKER_EFFECT_NAMES",
    "decode_goattracker_effect",
]

GOATTRACKER_EFFECT_NAMES: dict[str, str] = {
    "0": "No Effect",
    "1": "Portamento Up",
    "2": "Portamento Down",
    "3": "Tone Portamento",
    "4": "Vibrato",
    "5": "Set Attack/Decay",
    "6": "Set Sustain/Release",
    "7": "Set Waveform",
    "8": "Set Wavetable Pointer",
    "9": "Set Pulsetable Pointer",
    "A": "Set Filtertable Pointer",
    "B": "Set Filter Control",
    "C": "Set Filter Cutoff",
    "D": "Set Master Volume / Timing Mark",
    "E": "Funktempo",
    "F": "Set Tempo",
}


@functools.lru_cache(maxsize=2048)
def decode_goattracker_effect(effect: Effect) -> EffectInfo:
    """Decode a GoatTracker 2 pattern effect (single hex digit ``0``–``F`` + byte parameter)."""
    code = effect.code.upper()
    param = 0 if effect.param is None else effect.param
    x = (param >> 4) & 0x0F
    y = param & 0x0F
    name = GOATTRACKER_EFFECT_NAMES.get(code, f"Unknown ({code})")

    if code == "5":
        return EffectInfo(code=code, param=param, raw=effect.raw(), name=name, x=x, y=y, value=param)
    if code == "6":
        return EffectInfo(code=code, param=param, raw=effect.raw(), name=name, x=x, y=y, value=param)
    if code == "D":
        if param < 0x10:
            return EffectInfo(code=code, param=param, raw=effect.raw(), name="Set Master Volume", x=x, y=y, value=param)
        return EffectInfo(code=code, param=param, raw=effect.raw(), name="Timing Mark", x=x, y=y, value=param)
    if code == "F":
        if param >= 0x80:
            val = param & 0x7F
            return EffectInfo(
                code=code,
                param=param,
                raw=effect.raw(),
                name="Set Channel Tempo",
                x=x,
                y=y,
                value=val,
            )
        return EffectInfo(code=code, param=param, raw=effect.raw(), name="Set Global Tempo", x=x, y=y, value=param)
    return EffectInfo(code=code, param=param, raw=effect.raw(), name=name, x=x, y=y, value=param)
