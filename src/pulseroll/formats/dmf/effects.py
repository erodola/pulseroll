"""DefleMask (.dmf) effect decoding and timing-event extraction."""

from __future__ import annotations

import functools

from ...effects import Effect, EffectInfo
from ...timing import EventKind, TimingEvent

__all__ = [
    "DMF_EFFECT_NAMES",
    "DMF_GLOBAL_EFFECTS",
    "decode_dmf_effect",
    "extract_dmf_timing_events",
]

DMF_GLOBAL_EFFECTS: frozenset[str] = frozenset({"09", "0B", "0D", "0F"})

DMF_EFFECT_NAMES: dict[str, str] = {
    "00": "arpeggio",
    "01": "portamento_up",
    "02": "portamento_down",
    "03": "tone_portamento",
    "04": "vibrato",
    "05": "tone_porta_volume_slide",
    "06": "vibrato_volume_slide",
    "07": "tremolo",
    "08": "panning",
    "09": "set_speed1",
    "0A": "volume_slide",
    "0B": "position_jump",
    "0C": "retrigger",
    "0D": "pattern_break",
    "0F": "set_speed2",
    "10": "chip_command_10",
    "11": "chip_command_11",
    "12": "chip_command_12",
    "13": "chip_command_13",
    "14": "chip_command_14",
    "15": "chip_command_15",
    "16": "chip_command_16",
    "17": "dac_enable_or_chip_17",
    "18": "chip_command_18",
    "19": "chip_command_19",
    "1A": "chip_command_1a",
    "1B": "chip_command_1b",
    "1C": "chip_command_1c",
    "1D": "chip_command_1d",
    "1E": "chip_command_1e",
    "1F": "chip_command_1f",
    "20": "chip_command_20",
    "E0": "arpeggio_speed",
    "E1": "note_slide_up",
    "E2": "note_slide_down",
    "E3": "vibrato_mode",
    "E4": "fine_vibrato_depth",
    "E5": "fine_tune",
    "EA": "legato",
    "EB": "sample_bank",
    "EC": "note_cut",
    "ED": "note_delay",
    "EE": "sync_signal",
}


@functools.lru_cache(maxsize=2048)
def decode_dmf_effect(fx: Effect) -> EffectInfo:
    """Decode one DefleMask 2-hex-digit effect command into an :class:`EffectInfo`."""
    return EffectInfo(
        raw=fx.raw(),
        code=fx.code,
        param=fx.param,
        x=fx.x,
        y=fx.y,
        name=DMF_EFFECT_NAMES.get(fx.code),
        value=fx.param,
    )


def extract_dmf_timing_events(
    effects: list[Effect],
    *,
    time_base: int = 0,
) -> list[TimingEvent]:
    """Translate DefleMask row effects into canonical :class:`TimingEvent` objects."""
    scale = max(1, time_base + 1)
    events: list[TimingEvent] = []
    for fx in effects:
        code = fx.code
        val = 0 if fx.param is None else fx.param
        if code == "09":
            if val >= 1:
                events.append(TimingEvent(EventKind.SET_SPEED, arg=min(65535, val * scale), arg2=0))
        elif code == "0F":
            if val >= 1:
                events.append(TimingEvent(EventKind.SET_SPEED, arg=min(65535, val * scale), arg2=1))
        elif code == "0B":
            if fx.param is not None:
                events.append(TimingEvent(EventKind.JUMP_ORDER, arg=val))
        elif code == "0D":
            events.append(TimingEvent(EventKind.BREAK_ROW, arg=val))
    return events
