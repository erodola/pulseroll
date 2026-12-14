"""AHX and HivelyTracker effect decoding and timing-event extraction."""

from __future__ import annotations

import functools

from ...effects import Effect, EffectInfo
from ...timing import EventKind, TimingEvent

__all__ = [
    "AHX_EFFECT_NAMES",
    "AHX_GLOBAL_EFFECTS",
    "decode_ahx_effect",
    "extract_ahx_timing_events",
]

AHX_GLOBAL_EFFECTS: frozenset[str] = frozenset({"0", "B", "D", "F"})

AHX_EFFECT_NAMES: dict[str, str] = {
    "0": "position_jump_hi",
    "1": "portamento_up",
    "2": "portamento_down",
    "3": "tone_portamento",
    "4": "override_filter",
    "5": "tone_porta_volume_slide",
    "7": "panning",
    "9": "set_square_offset",
    "A": "volume_slide",
    "B": "position_jump",
    "C": "set_volume",
    "D": "pattern_break",
    "E": "extended",
    "F": "set_speed",
}


def _bcd(val: int) -> int:
    return (val >> 4) * 10 + (val & 0x0F)


@functools.lru_cache(maxsize=2048)
def decode_ahx_effect(fx: Effect) -> EffectInfo:
    """Decode one AHX/HivelyTracker hex effect command into an :class:`EffectInfo`."""
    name = AHX_EFFECT_NAMES.get(fx.code)
    value = fx.param
    if fx.code in ("B", "D") and fx.param is not None:
        value = _bcd(fx.param)
    elif fx.code == "F" and fx.param == 0:
        name = "halt"
    return EffectInfo(
        raw=fx.raw(),
        code=fx.code,
        param=fx.param,
        x=fx.x,
        y=fx.y,
        name=name,
        value=value,
    )


def extract_ahx_timing_events(
    effects: list[Effect],
    *,
    track_length: int,
    current_order: int,
    pos_jump_hi_state: list[int] | None = None,
) -> list[TimingEvent]:
    """Translate AHX/HivelyTracker row effects into canonical :class:`TimingEvent` objects.

    When ``pos_jump_hi_state`` (a 1-element list ``[hi]``) is supplied, ``0xx``
    hundreds-digit values persist across rows within an order until consumed by a
    ``Bxx`` or ``Dxx`` pattern break or natural order advance.
    """
    events: list[TimingEvent] = []
    pos_jump_hi = pos_jump_hi_state[0] if pos_jump_hi_state is not None else 0
    pattern_break_triggered = False
    pos_jump_note: int | None = None

    for fx in effects:
        code = fx.code
        val = 0 if fx.param is None else fx.param
        if code == "0":
            lo = val & 0x0F
            if 1 <= lo <= 9:
                pos_jump_hi = lo
        elif code == "B":
            target = pos_jump_hi * 100 + _bcd(val)
            pattern_break_triggered = True
            # Later Bxx replaces earlier jump target while preserving any earlier Dyy row target.
            events = [e for e in events if e.kind not in (EventKind.JUMP_ORDER, EventKind.BREAK_ROW)]
            if target <= current_order:
                events.append(TimingEvent(EventKind.HALT))
            else:
                events.append(TimingEvent(EventKind.JUMP_ORDER, arg=target))
                if pos_jump_note is not None:
                    events.append(TimingEvent(EventKind.BREAK_ROW, arg=pos_jump_note))
        elif code == "D":
            row_target = _bcd(val)
            if row_target > track_length:
                row_target = 0
            pos_jump_note = row_target
            pattern_break_triggered = True
            # Dxx overwrites any earlier Bxx jump target with (current_order + 1).
            events = [e for e in events if e.kind not in (EventKind.JUMP_ORDER, EventKind.BREAK_ROW)]
            events.append(TimingEvent(EventKind.BREAK_ROW, arg=row_target))
        elif code == "F":
            if val == 0:
                events.append(TimingEvent(EventKind.HALT, arg=1))
            else:
                # A later non-zero Fxx on the same row overrides an earlier F00 halt-before-ticks.
                events = [e for e in events if not (e.kind == EventKind.HALT and e.arg == 1)]
                events.append(TimingEvent(EventKind.SET_SPEED, arg=val, arg2=-1))

    if pos_jump_hi_state is not None:
        pos_jump_hi_state[0] = 0 if pattern_break_triggered else pos_jump_hi
    return events
