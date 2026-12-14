"""Vortex Tracker II (.vt2) effect decoding and timing-event extraction."""

from __future__ import annotations

import functools

from ...effects import Effect, EffectInfo
from ...timing import EventKind, TimingEvent

__all__ = [
    "VT2_EFFECT_NAMES",
    "VT2_GLOBAL_EFFECTS",
    "decode_vt2_effect",
    "extract_vt2_timing_events",
]

# In Vortex Tracker II, the 4-character effect column (N D PP) maps to Effect(code="ND", param=PP)
# where N is command nibble (1..F), D is delay nibble (0..F), and PP is parameter byte (00..FF).
VT2_GLOBAL_EFFECTS: frozenset[str] = frozenset(f"B{d:X}" for d in range(16))

VT2_EFFECT_NAMES: dict[str, str] = {
    "1": "tone_slide_down",
    "2": "tone_slide_up",
    "3": "tone_portamento",
    "4": "sample_offset",
    "5": "ornament_offset",
    "6": "vibrato_on_off",
    "9": "envelope_slide_down",
    "A": "envelope_slide_up",
    "B": "set_speed",
}


@functools.lru_cache(maxsize=2048)
def decode_vt2_effect(fx: Effect) -> EffectInfo:
    """Decode one Vortex Tracker II ``ND`` + ``PP`` effect command into an :class:`EffectInfo`."""
    cmd_nibble = fx.code[0] if fx.code else ""
    return EffectInfo(
        raw=fx.raw(),
        code=fx.code,
        param=fx.param,
        x=fx.x,
        y=fx.y,
        name=VT2_EFFECT_NAMES.get(cmd_nibble),
        value=fx.param,
    )


def extract_vt2_timing_events(effects: list[Effect]) -> list[TimingEvent]:
    """Translate Vortex Tracker II row effects into canonical :class:`TimingEvent` objects."""
    events: list[TimingEvent] = []
    for fx in effects:
        if fx.code.startswith("B") and fx.param is not None and fx.param >= 1:
            events.append(TimingEvent(EventKind.SET_SPEED, arg=fx.param, arg2=-1))
    return events
