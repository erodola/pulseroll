"""hUGETracker / hUGEDriver effect definitions, decoding, and timing-event extraction."""

from __future__ import annotations

import functools

from ...effects import Effect, EffectInfo
from ...timing import EventKind, TimingEvent

__all__ = [
    "UGE_EFFECT_NAMES",
    "UGE_GLOBAL_EFFECTS",
    "decode_uge_effect",
    "extract_uge_timing_events",
]

UGE_EFFECT_NAMES: dict[str, str] = {
    "0": "arpeggio",
    "1": "portamento_up",
    "2": "portamento_down",
    "3": "tone_portamento",
    "4": "vibrato",
    "5": "set_master_volume",
    "6": "call_routine",
    "7": "note_delay",
    "8": "set_panning",
    "9": "set_duty_or_wave",
    "A": "volume_slide",
    "B": "position_jump",
    "C": "set_volume",
    "D": "pattern_break",
    "E": "note_cut",
    "F": "set_speed",
}

UGE_GLOBAL_EFFECTS: frozenset[str] = frozenset({"B", "D", "F"})


@functools.lru_cache(maxsize=1024)
def decode_uge_effect(fx: Effect) -> EffectInfo:
    """Decode one hUGETracker effect (``0xy``..``Fxy``) into an :class:`~pulseroll.effects.EffectInfo`."""
    code = fx.code.upper()
    param = fx.param
    name = UGE_EFFECT_NAMES.get(code)
    value: int | None = param
    if code in ("B", "D") and param is not None and param >= 1:
        # hUGEDriver uses 1-based position/row indices on the wire (B01 -> order 0, D01 -> row 0)
        value = param - 1
    return EffectInfo(
        raw=fx.raw(),
        code=code,
        param=param,
        x=fx.x,
        y=fx.y,
        name=name,
        value=value,
    )


def extract_uge_timing_events(effects: list[Effect]) -> list[TimingEvent]:
    """Translate hUGETracker row effects into canonical :class:`~pulseroll.timing.TimingEvent` objects."""
    events: list[TimingEvent] = []
    for fx in effects:
        code = fx.code.upper()
        val = 0 if fx.param is None else fx.param
        if code == "F":
            if val >= 1:
                events.append(TimingEvent(EventKind.SET_SPEED, arg=val))
        elif code == "B":
            if val == 0:
                # In hUGEDriver, B00 sets row_break=1 and next_order=0 -> break to row 0 of next order
                events.append(TimingEvent(EventKind.BREAK_ROW, arg=0))
            else:
                events.append(TimingEvent(EventKind.JUMP_ORDER, arg=val - 1))
        elif code == "D":
            if val >= 1:
                events.append(TimingEvent(EventKind.BREAK_ROW, arg=val - 1))
    return events
