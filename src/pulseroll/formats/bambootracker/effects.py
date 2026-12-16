"""BambooTracker (``.btm``) effect command metadata, decoding, and timing extraction."""

from __future__ import annotations

import functools
from collections.abc import Sequence

from ..._validation import HEX_DIGITS_UPPER
from ...effects import Effect, EffectInfo
from ...timing import EventKind, TimingEvent

__all__ = [
    "BTM_EFFECT_NAMES",
    "BTM_GLOBAL_EFFECTS",
    "decode_btm_effect",
    "extract_btm_timing_events",
]

BTM_EFFECT_NAMES: dict[str, str] = {
    "00": "Arpeggio",
    "01": "Portamento Up",
    "02": "Portamento Down",
    "03": "Tone Portamento",
    "04": "Vibrato",
    "07": "Tremolo",
    "08": "Pan",
    "0A": "Volume Slide",
    "0B": "Position Jump",
    "0C": "Song End",
    "0D": "Pattern Break",
    "0F": "Speed / Tempo Change",
    "0G": "Note Delay",
    "0H": "SSG Auto Envelope",
    "0I": "SSG Hardware Envelope Period High",
    "0J": "SSG Hardware Envelope Period Low",
    "0K": "Retrigger",
    "0O": "Groove",
    "0P": "Detune",
    "0Q": "Note Slide Up",
    "0R": "Note Slide Down",
    "0S": "Note Release",
    "0T": "Transpose Delay",
    "0V": "SSG Tone/Noise Mix / Rhythm Master Volume",
    "0W": "Noise Pitch",
    "0X": "Register Address Bank 0",
    "0Y": "Register Address Bank 1",
    "0Z": "Register Value Set",
    "A1": "OP1 Attack Rate",
    "A2": "OP2 Attack Rate",
    "A3": "OP3 Attack Rate",
    "A4": "OP4 Attack Rate",
    "B0": "Brightness",
    "D1": "OP1 Decay Rate",
    "D2": "OP2 Decay Rate",
    "D3": "OP3 Decay Rate",
    "D4": "OP4 Decay Rate",
    "EA": "Extended Volume Slide",
    "ES": "Note Cut",
    "FB": "Feedback Control",
    "FP": "Fine Detune",
    "ML": "Multiple Control",
    "RR": "Release Rate Control",
    "T1": "OP1 Total Level",
    "T2": "OP2 Total Level",
    "T3": "OP3 Total Level",
    "T4": "OP4 Total Level",
}

BTM_GLOBAL_EFFECTS: frozenset[str] = frozenset({"0B", "0C", "0D", "0F", "0O"})


@functools.lru_cache(maxsize=2048)
def decode_btm_effect(effect: Effect) -> EffectInfo:
    """Decode a BambooTracker 2-character effect command and optional byte parameter."""
    code = effect.code.upper()
    param = effect.param
    x = None if param is None else ((param >> 4) & 0x0F)
    y = None if param is None else (param & 0x0F)

    if len(code) == 2 and code[0] == "M" and code[1] in HEX_DIGITS_UPPER:
        name = "Volume Delay"
    elif code == "0F" and param is not None:
        name = "Set Speed" if param < 0x20 else "Set Tempo"
    else:
        name = BTM_EFFECT_NAMES.get(code, f"Unknown ({code})")

    return EffectInfo(
        code=code,
        param=param,
        raw=effect.raw(),
        name=name,
        x=x,
        y=y,
        value=param,
    )


def _btm_tempo_tick_hz(tempo: int, speed: int, tick_frequency: int) -> float:
    """Compute effective BambooTracker tempo-mode tick rate honoring the 1-interrupt-tick floor."""
    return min(tempo / 2.5, float(tick_frequency) * speed)


def extract_btm_timing_events(
    effects: Sequence[Effect],
    *,
    tick_frequency: int,
    grooves: Sequence[Sequence[int]],
    state: dict[str, int],
) -> list[TimingEvent]:
    """Translate BambooTracker row effects into canonical :class:`TimingEvent` records."""
    events: list[TimingEvent] = []
    for fx in effects:
        code = fx.code.upper()
        if code == "0C":
            events.append(TimingEvent(EventKind.HALT))
            continue
        if fx.param is None:
            continue
        p = fx.param
        if code == "0B":
            events.append(TimingEvent(EventKind.JUMP_ORDER, arg=p))
        elif code == "0D":
            events.append(TimingEvent(EventKind.BREAK_ROW, arg=p))
        elif code == "0F":
            if 0 <= p <= 0x1F:
                eff_speed = 1 if p == 0 else p
                state["speed"] = eff_speed
                state["in_groove"] = 0
                events.append(TimingEvent(EventKind.SET_SPEED, arg=eff_speed))
                events.append(
                    TimingEvent(
                        EventKind.SET_TICK_HZ,
                        float_arg=_btm_tempo_tick_hz(state["tempo"], eff_speed, tick_frequency),
                    )
                )
            elif p >= 0x20:
                state["tempo"] = p
                if state["in_groove"]:
                    state["in_groove"] = 0
                    events.append(TimingEvent(EventKind.SET_SPEED, arg=state["speed"]))
                events.append(
                    TimingEvent(
                        EventKind.SET_TICK_HZ,
                        float_arg=_btm_tempo_tick_hz(p, state["speed"], tick_frequency),
                    )
                )
        elif code == "0O":
            if 0 <= p < len(grooves) and len(grooves[p]) > 0:
                state["in_groove"] = 1
                events.append(TimingEvent(EventKind.SET_GROOVE, arg=p))
                events.append(TimingEvent(EventKind.SET_TICK_HZ, float_arg=float(tick_frequency)))
    return events
