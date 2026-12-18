"""SID Factory II (.sf2) sequence effect command decoding and Driver 11 command constants."""

from __future__ import annotations

import functools

from ...effects import Effect, EffectInfo

__all__ = [
    "SF2_DRIVER11_CMD_NAMES",
    "SF2_EFFECT_NAMES",
    "decode_sf2_effect",
]

SF2_EFFECT_NAMES: dict[str, str] = {
    "C": "command_table_call",
    "L": "tie_note",
}

SF2_DRIVER11_CMD_NAMES: dict[int, str] = {
    0x00: "slide",
    0x01: "vibrato",
    0x02: "portamento",
    0x03: "arpeggio",
    0x04: "fret_slide",
    0x08: "adsr_note",
    0x09: "adsr_instrument",
    0x0A: "filter_program",
    0x0B: "wave_program",
    0x0C: "pulse_program",
    0x0D: "tempo_program",
    0x0E: "main_volume",
    0x0F: "demo_sync",
}


@functools.lru_cache(maxsize=512)
def decode_sf2_effect(fx: Effect) -> EffectInfo:
    """Decode one SID Factory II sequence effect (``Cxx`` command call or ``L00`` tie note)."""
    code = fx.code.upper()
    name = SF2_EFFECT_NAMES.get(code)
    value = fx.param
    return EffectInfo(
        raw=fx.raw(),
        code=code,
        param=fx.param,
        x=fx.x,
        y=fx.y,
        name=name,
        value=value,
    )
