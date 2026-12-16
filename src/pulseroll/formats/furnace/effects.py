"""Furnace effect decoding and timing-event extraction."""

from __future__ import annotations

import functools

from ...effects import Effect, EffectInfo
from ...timing import EventKind, TimingEvent

__all__ = [
    "FURNACE_EFFECT_NAMES",
    "FURNACE_GLOBAL_EFFECTS",
    "decode_furnace_effect",
    "extract_timing_events",
]

FURNACE_GLOBAL_EFFECTS: frozenset[str] = frozenset({
    "09",
    "0B",
    "0D",
    "0F",
    "C0",
    "C1",
    "C2",
    "C3",
    "F0",
    "FD",
    "FE",
    "FF",
})

FURNACE_EFFECT_NAMES: dict[str, str] = {
    "00": "arpeggio",
    "01": "pitch_slide_up",
    "02": "pitch_slide_down",
    "03": "tone_portamento",
    "04": "vibrato",
    "07": "tremolo",
    "08": "panning",
    "09": "set_groove_or_speed1",
    "0A": "volume_slide",
    "0B": "jump_to_order",
    "0C": "retrigger",
    "0D": "break_to_next_order",
    "0F": "set_speed",
    "80": "panning_fine",
    "81": "panning_left",
    "82": "panning_right",
    "88": "panning_rear_left",
    "89": "panning_rear_right",
    "8A": "surround_panning",
    "90": "set_sample_offset_high",
    "91": "set_sample_offset_high",
    "92": "set_sample_offset_high",
    "93": "set_sample_offset_high",
    "94": "set_sample_offset_high",
    "95": "set_sample_offset_high",
    "96": "set_sample_offset_high",
    "97": "set_sample_offset_high",
    "98": "set_sample_offset_high",
    "99": "set_sample_offset_high",
    "9A": "set_sample_offset_high",
    "9B": "set_sample_offset_high",
    "9C": "set_sample_offset_high",
    "9D": "set_sample_offset_high",
    "9E": "set_sample_offset_high",
    "9F": "set_sample_offset_high",
    "C0": "set_tick_rate_hz",
    "C1": "set_tick_rate_hz",
    "C2": "set_tick_rate_hz",
    "C3": "set_tick_rate_hz",
    "E0": "arpeggio_speed",
    "E1": "note_slide_up",
    "E2": "note_slide_down",
    "E3": "vibrato_shape",
    "E4": "vibrato_range",
    "E5": "set_pitch",
    "E6": "quick_legato",
    "E7": "macro_release",
    "EA": "legato",
    "EB": "sample_bank",
    "EC": "note_cut",
    "ED": "note_delay",
    "EE": "sync_signal",
    "EF": "global_fine_pitch",
    "F0": "set_bpm",
    "F1": "single_tick_pitch_up",
    "F2": "single_tick_pitch_down",
    "F3": "fine_volume_slide_up",
    "F4": "fine_volume_slide_down",
    "F5": "disable_macro",
    "F6": "enable_macro",
    "F7": "restart_macro",
    "F8": "single_tick_volume_up",
    "F9": "single_tick_volume_down",
    "FA": "fast_volume_slide",
    "FC": "note_release",
    "FD": "set_virtual_tempo_num",
    "FE": "set_virtual_tempo_den",
    "FF": "stop_song",
}


@functools.lru_cache(maxsize=2048)
def decode_furnace_effect(fx: Effect) -> EffectInfo:
    """Decode one Furnace 2-hex-digit effect command into an :class:`EffectInfo`."""
    name = FURNACE_EFFECT_NAMES.get(fx.code)
    value: int | None = fx.param
    if fx.code in ("C0", "C1", "C2", "C3") and fx.param is not None:
        hi = int(fx.code[1], 16)
        value = (hi << 8) | fx.param
    return EffectInfo(
        raw=fx.raw(),
        code=fx.code,
        param=fx.param,
        x=fx.x,
        y=fx.y,
        name=name,
        value=value,
    )


def extract_timing_events(
    effects: list[Effect],
    *,
    has_grooves: bool,
    speed_count: int,
    seen_09: bool = False,
) -> list[TimingEvent]:
    """Translate Furnace row effects into canonical :class:`TimingEvent` objects."""
    events: list[TimingEvent] = []
    has_both_09_0f = (not has_grooves) and any(fx.code == "09" for fx in effects) and any(fx.code == "0F" for fx in effects)
    two_slot = speed_count == 2 or (speed_count == 1 and (has_both_09_0f or ((not has_grooves) and seen_09)))
    multi_slot = speed_count >= 2 or two_slot
    for fx in effects:
        code = fx.code
        val = 0 if fx.param is None else fx.param
        if code == "09":
            if has_grooves:
                events.append(TimingEvent(EventKind.SET_GROOVE, arg=val))
            elif val >= 1:
                slot = 0 if multi_slot else -1
                events.append(TimingEvent(EventKind.SET_SPEED, arg=val, arg2=slot))
        elif code == "0F":
            if val >= 1:
                if two_slot:
                    slot = 1
                elif speed_count >= 3:
                    slot = 0
                else:
                    slot = -1
                events.append(TimingEvent(EventKind.SET_SPEED, arg=val, arg2=slot))
        elif code == "0B":
            events.append(TimingEvent(EventKind.JUMP_ORDER, arg=val))
        elif code == "0D":
            events.append(TimingEvent(EventKind.BREAK_ROW, arg=val))
        elif code == "FF":
            events.append(TimingEvent(EventKind.HALT, arg=0))
        elif code == "F0":
            if val >= 1:
                events.append(TimingEvent(EventKind.SET_TICK_HZ, float_arg=val / 2.5))
        elif code in ("C0", "C1", "C2", "C3"):
            hz = ((int(code[1], 16) << 8) | val)
            if hz >= 1:
                events.append(TimingEvent(EventKind.SET_TICK_HZ, float_arg=float(hz)))
        elif code == "FD":
            if val >= 1:
                events.append(TimingEvent(EventKind.SET_VIRTUAL_TEMPO, arg=val, arg2=-1))
        elif code == "FE":
            if val >= 1:
                events.append(TimingEvent(EventKind.SET_VIRTUAL_TEMPO, arg=-1, arg2=val))
    return events
