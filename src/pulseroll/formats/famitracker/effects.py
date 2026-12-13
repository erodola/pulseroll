"""FamiTracker / 0CC / Dn-FamiTracker effect codes, decoding, and timing extraction."""

from __future__ import annotations

from ...effects import Effect, EffectInfo
from ...timing import EventKind, TimingEvent

__all__ = [
    "FTM_EFFECT_ID_TO_CODE",
    "FTM_EFFECT_CODE_TO_ID",
    "FTM_EFFECT_NAMES",
    "FTM_GLOBAL_EFFECTS",
    "decode_ftm_effect",
    "extract_ftm_timing_events",
]

# Binary effect ID (1..40) -> 1-character tracker command code.
FTM_EFFECT_ID_TO_CODE: dict[int, str] = {
    1: "F",   # speed / tempo
    2: "B",   # jump to frame
    3: "D",   # skip to next frame
    4: "C",   # halt
    5: "E",   # set volume (legacy)
    6: "3",   # automatic portamento
    7: "1",   # slide up (legacy)
    8: "2",   # slide down (legacy)
    9: "H",   # hardware sweep up
    10: "I",  # hardware sweep down
    11: "0",  # arpeggio
    12: "4",  # vibrato
    13: "7",  # tremolo
    14: "P",  # fine pitch
    15: "G",  # note delay
    16: "Z",  # DPCM delta counter
    17: "1",  # portamento up
    18: "2",  # portamento down
    19: "V",  # duty / noise mode
    20: "Y",  # DPCM sample offset
    21: "Q",  # note slide up
    22: "R",  # note slide down
    23: "A",  # volume slide
    24: "S",  # delayed note cut
    25: "X",  # DPCM retrigger
    26: "D",  # (compat)
    27: "H",  # FDS mod depth
    28: "I",  # FDS mod speed hi
    29: "J",  # FDS mod speed lo
    30: "W",  # DPCM pitch
    31: "H",  # S5B env type
    32: "I",  # S5B env period hi
    33: "J",  # S5B env period lo
    34: "Z",  # N163 wave buffer
    35: "O",  # groove select (0CC/Dn)
    36: "T",  # transpose (0CC/Dn)
    37: "L",  # delayed release (0CC/Dn)
    38: "M",  # delayed channel volume (0CC/Dn)
    39: "=",  # volume (Dn)
}

# Canonical 1-char effect code -> modern FTM binary effect ID.
FTM_EFFECT_CODE_TO_ID: dict[str, int] = {
    "F": 1,
    "B": 2,
    "D": 3,
    "C": 4,
    "E": 5,
    "3": 6,
    "H": 9,
    "I": 10,
    "0": 11,
    "4": 12,
    "7": 13,
    "P": 14,
    "G": 15,
    "Z": 16,
    "1": 17,
    "2": 18,
    "V": 19,
    "Y": 20,
    "Q": 21,
    "R": 22,
    "A": 23,
    "S": 24,
    "X": 25,
    "J": 29,
    "W": 30,
    "O": 35,
    "T": 36,
    "L": 37,
    "M": 38,
    "=": 39,
}

FTM_GLOBAL_EFFECTS: frozenset[str] = frozenset({"B", "C", "D", "F", "O"})

FTM_EFFECT_NAMES: dict[str, str] = {
    "0": "arpeggio",
    "1": "portamento_up",
    "2": "portamento_down",
    "3": "tone_portamento",
    "4": "vibrato",
    "7": "tremolo",
    "A": "volume_slide",
    "B": "jump_to_frame",
    "C": "halt",
    "D": "skip_to_next_frame",
    "E": "set_volume_legacy",
    "F": "speed_or_tempo",
    "G": "note_delay",
    "H": "hardware_sweep_up",
    "I": "hardware_sweep_down",
    "J": "fds_mod_speed_lo",
    "L": "delayed_release",
    "M": "delayed_volume",
    "O": "select_groove",
    "P": "fine_pitch",
    "Q": "note_slide_up",
    "R": "note_slide_down",
    "S": "note_cut",
    "T": "transpose",
    "V": "timbre_duty",
    "W": "dpcm_pitch",
    "X": "dpcm_retrigger",
    "Y": "dpcm_offset",
    "Z": "dpcm_delta_counter",
}


def decode_ftm_effect(fx: Effect, *, speed_split_point: int = 32) -> EffectInfo:
    """Decode one FamiTracker 1-char effect command into an :class:`EffectInfo`."""
    name = FTM_EFFECT_NAMES.get(fx.code)
    if fx.code == "F" and fx.param is not None:
        name = "speed" if fx.param < speed_split_point else "tempo"
    return EffectInfo(
        raw=fx.raw(),
        code=fx.code,
        param=fx.param,
        x=fx.x,
        y=fx.y,
        name=name,
        value=fx.param,
    )


def extract_ftm_timing_events(
    effects: list[Effect],
    *,
    engine_hz: float,
    speed_split_point: int,
) -> list[TimingEvent]:
    """Translate FamiTracker row effects into canonical :class:`TimingEvent` objects."""
    events: list[TimingEvent] = []
    for fx in effects:
        code = fx.code
        val = 0 if fx.param is None else fx.param
        if code == "F":
            if 1 <= val < speed_split_point:
                events.append(TimingEvent(EventKind.SET_SPEED, arg=val, arg2=-1))
            elif val >= speed_split_point:
                # Tempo in FTM scales the engine rate relative to 150 BPM.
                events.append(TimingEvent(EventKind.SET_TICK_HZ, float_arg=engine_hz * val / 150.0))
        elif code == "O":
            events.append(TimingEvent(EventKind.SET_GROOVE, arg=val))
        elif code == "B":
            events.append(TimingEvent(EventKind.JUMP_ORDER, arg=val))
        elif code == "D":
            # In FamiTracker Dxx skips to row 0 of next frame (Dn/0CC may target row xx).
            events.append(TimingEvent(EventKind.BREAK_ROW, arg=val))
        elif code == "C":
            events.append(TimingEvent(EventKind.HALT))
    return events
