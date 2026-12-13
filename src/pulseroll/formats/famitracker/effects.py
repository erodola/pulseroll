"""FamiTracker / 0CC / Dn-FamiTracker effect codes, decoding, and timing extraction."""

from __future__ import annotations

from ...effects import Effect, EffectInfo
from ...timing import EventKind, TimingEvent

__all__ = [
    "FTM_EFFECT_CODE_TO_ID",
    "FTM_EFFECT_ID_TO_CODE",
    "FTM_EFFECT_NAMES",
    "FTM_GLOBAL_EFFECTS",
    "decode_ftm_effect",
    "effect_code_to_id",
    "extract_ftm_timing_events",
]

# Binary effect_t ID (1..44) -> 1-character tracker command code.
FTM_EFFECT_ID_TO_CODE: dict[int, str] = {
    1: "F",   # EF_SPEED (speed / tempo)
    2: "B",   # EF_JUMP (jump to frame)
    3: "D",   # EF_SKIP (skip to next frame)
    4: "C",   # EF_HALT (halt)
    5: "E",   # EF_VOLUME (legacy set volume)
    6: "3",   # EF_PORTAMENTO (automatic portamento)
    # 7 (EF_PORTAOFF) is preserved as raw "#07" on modern blocks and migrated to 300 on PATTERNS < v3
    8: "H",   # EF_SWEEPUP (2A03 hardware sweep up)
    9: "I",   # EF_SWEEPDOWN (2A03 hardware sweep down)
    10: "0",  # EF_ARPEGGIO
    11: "4",  # EF_VIBRATO
    12: "7",  # EF_TREMOLO
    13: "P",  # EF_PITCH (fine pitch)
    14: "G",  # EF_DELAY (note delay)
    15: "Z",  # EF_DAC (2A03 DPCM delta counter)
    16: "1",  # EF_PORTA_UP
    17: "2",  # EF_PORTA_DOWN
    18: "V",  # EF_DUTY_CYCLE (duty / noise mode / VRC7 patch)
    19: "Y",  # EF_SAMPLE_OFFSET (DPCM sample offset)
    20: "Q",  # EF_SLIDE_UP
    21: "R",  # EF_SLIDE_DOWN
    22: "A",  # EF_VOLUME_SLIDE
    23: "S",  # EF_NOTE_CUT (delayed note cut)
    24: "X",  # EF_RETRIGGER (DPCM retrigger)
    25: "M",  # EF_DELAYED_VOLUME (0CC/Dn)
    26: "H",  # EF_FDS_MOD_DEPTH
    27: "I",  # EF_FDS_MOD_SPEED_HI
    28: "J",  # EF_FDS_MOD_SPEED_LO
    29: "W",  # EF_DPCM_PITCH
    30: "H",  # EF_SUNSOFT_ENV_TYPE
    31: "I",  # EF_SUNSOFT_ENV_HI
    32: "J",  # EF_SUNSOFT_ENV_LO
    33: "W",  # EF_SUNSOFT_NOISE
    34: "H",  # EF_VRC7_PORT
    35: "I",  # EF_VRC7_WRITE
    36: "L",  # EF_NOTE_RELEASE (0CC/Dn)
    37: "O",  # EF_GROOVE (0CC/Dn)
    38: "T",  # EF_TRANSPOSE (0CC/Dn)
    39: "Z",  # EF_N163_WAVE_BUFFER
    40: "E",  # EF_FDS_VOLUME
    41: "Z",  # EF_FDS_MOD_BIAS
    42: "=",  # EF_PHASE_RESET (Dn)
    43: "K",  # EF_HARMONIC (Dn)
    44: "N",  # EF_TARGET_VOLUME_SLIDE (Dn)
}

# Canonical 1-char effect code -> default (2A03) binary effect_t ID.
FTM_EFFECT_CODE_TO_ID: dict[str, int] = {
    "F": 1,
    "B": 2,
    "D": 3,
    "C": 4,
    "E": 5,
    "3": 6,
    "H": 8,
    "I": 9,
    "0": 10,
    "4": 11,
    "7": 12,
    "P": 13,
    "G": 14,
    "Z": 15,
    "1": 16,
    "2": 17,
    "V": 18,
    "Y": 19,
    "Q": 20,
    "R": 21,
    "A": 22,
    "S": 23,
    "X": 24,
    "M": 25,
    "J": 28,
    "W": 29,
    "L": 36,
    "O": 37,
    "T": 38,
    "=": 42,
    "K": 43,
    "N": 44,
}


def effect_code_to_id(code: str, *, channel_id: int = 0) -> int | None:
    """Resolve a 1-char FTM effect code (or raw ``#XX`` token) to its binary ``effect_t`` ID."""
    if len(code) == 3 and code[0] == "#" and all(c in "0123456789ABCDEF" for c in code[1:]):
        raw_id = int(code[1:], 16)
        return raw_id if 1 <= raw_id <= 255 else None
    if channel_id == 19:  # FDS
        fds_map = {"H": 26, "I": 27, "J": 28, "E": 40, "Z": 41}
        if code in fds_map:
            return fds_map[code]
    elif 26 <= channel_id <= 28:  # S5B
        s5b_map = {"H": 30, "I": 31, "J": 32, "W": 33}
        if code in s5b_map:
            return s5b_map[code]
    elif 20 <= channel_id <= 25:  # VRC7
        vrc7_map = {"H": 34, "I": 35}
        if code in vrc7_map:
            return vrc7_map[code]
    elif 11 <= channel_id <= 18:  # N163
        if code == "Z":
            return 39
    return FTM_EFFECT_CODE_TO_ID.get(code)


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
    "E": "fds_volume_or_legacy_volume",
    "F": "speed_or_tempo",
    "G": "note_delay",
    "H": "hardware_sweep_up",
    "I": "hardware_sweep_down",
    "J": "fds_or_s5b_mod_lo",
    "K": "harmonic",
    "L": "delayed_release",
    "M": "delayed_volume",
    "N": "target_volume_slide",
    "O": "select_groove",
    "P": "fine_pitch",
    "Q": "note_slide_up",
    "R": "note_slide_down",
    "S": "note_cut",
    "T": "transpose",
    "V": "timbre_duty",
    "W": "dpcm_pitch_or_s5b_noise",
    "X": "dpcm_retrigger",
    "Y": "dpcm_offset",
    "Z": "dpcm_delta_or_wave_buffer",
    "=": "phase_reset",
}


_CHANNEL_SPECIFIC_NAMES: dict[str, dict[str, str]] = {
    "fds": {
        "H": "fds_mod_depth",
        "I": "fds_mod_speed_hi",
        "J": "fds_mod_speed_lo",
        "E": "fds_volume",
        "Z": "fds_mod_bias",
    },
    "s5b": {
        "H": "s5b_env_type",
        "I": "s5b_env_hi",
        "J": "s5b_env_lo",
        "W": "s5b_noise",
    },
    "vrc7": {
        "H": "vrc7_port",
        "I": "vrc7_write",
    },
    "n163": {
        "Z": "n163_wave_buffer",
    },
}


def decode_ftm_effect(
    fx: Effect,
    *,
    speed_split_point: int = 32,
    channel_id: int | None = None,
) -> EffectInfo:
    """Decode one FamiTracker 1-char effect command into an :class:`EffectInfo`."""
    name: str | None = None
    if fx.code == "#07":
        name = "porta_off"
    elif channel_id is not None:
        if channel_id == 19:
            name = _CHANNEL_SPECIFIC_NAMES["fds"].get(fx.code)
        elif 26 <= channel_id <= 28:
            name = _CHANNEL_SPECIFIC_NAMES["s5b"].get(fx.code)
        elif 20 <= channel_id <= 25:
            name = _CHANNEL_SPECIFIC_NAMES["vrc7"].get(fx.code)
        elif 11 <= channel_id <= 18:
            name = _CHANNEL_SPECIFIC_NAMES["n163"].get(fx.code)
    if name is None:
        name = FTM_EFFECT_NAMES.get(fx.code)
    if fx.code == "F" and fx.param is not None:
        if fx.param == 0:
            name = "nop"
        else:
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
    base_tempo: float = 150.0,
) -> list[TimingEvent]:
    """Translate FamiTracker row effects into canonical :class:`TimingEvent` objects."""
    del engine_hz, base_tempo
    events: list[TimingEvent] = []
    has_jump = any(fx.code == "B" for fx in effects)
    for fx in effects:
        code = fx.code
        val = 0 if fx.param is None else fx.param
        if code == "F":
            if 1 <= val < speed_split_point:
                events.append(TimingEvent(EventKind.SET_SPEED, arg=val, arg2=-1))
            elif val >= speed_split_point:
                # In FamiTracker (CSoundGen::SetupSpeed), tempo > 0 sets tick_hz = 0.4 * tempo
                # (2.5 * speed / tempo seconds per row) independently of custom engine_speed.
                events.append(TimingEvent(EventKind.SET_TICK_HZ, float_arg=0.4 * val))
        elif code == "O":
            events.append(TimingEvent(EventKind.SET_GROOVE, arg=val))
        elif code == "B":
            events.append(TimingEvent(EventKind.JUMP_ORDER, arg=val))
        elif code == "D":
            # In FamiTracker, same-row Bxx overrides Dyy and jumps to (order=xx, row=0).
            if not has_jump:
                events.append(TimingEvent(EventKind.BREAK_ROW, arg=val))
        elif code == "C":
            # Cxx halts immediately before executing the row's ticks.
            events.append(TimingEvent(EventKind.HALT, arg=1))
    return events
