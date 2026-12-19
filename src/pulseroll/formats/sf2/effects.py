"""SID Factory II (.sf2) sequence effect command decoding and Driver 11 command constants."""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING

from ...effects import Effect, EffectInfo

if TYPE_CHECKING:
    from .instruments import SF2Table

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
def _decode_sf2_effect_simple(fx: Effect) -> EffectInfo:
    code = fx.code.upper()
    name = SF2_EFFECT_NAMES.get(code)
    return EffectInfo(
        raw=fx.raw(),
        code=code,
        param=fx.param,
        x=fx.x,
        y=fx.y,
        name=name,
        value=fx.param,
    )


def decode_sf2_effect(
    fx: Effect,
    *,
    commands_table: SF2Table | None = None,
    driver_version: tuple[int, int, int] = (11, 5, 0),
) -> EffectInfo:
    """Decode one SID Factory II sequence effect (``Cxx`` command call or ``L00`` tie note).

    When ``commands_table`` is provided, Driver 11 command opcodes (``slide``,
    ``vibrato``, ``portamento``, ``arpeggio``, ``tempo_program``, etc.) and any
    row description from the driver's ``Commands`` table are resolved into
    :attr:`EffectInfo.name`.
    """
    if commands_table is None:
        return _decode_sf2_effect_simple(fx)
    code = fx.code.upper()
    if code != "C" or fx.param is None or not (0 <= fx.param < len(commands_table.rows)):
        return _decode_sf2_effect_simple(fx)
    row = commands_table.rows[fx.param]
    desc = commands_table.get_text(fx.param).strip()
    major, minor = driver_version[0], driver_version[1]
    base_name = SF2_EFFECT_NAMES["C"]
    if major == 11 and len(row) >= 3:
        opcode = row[0] & 0x0F
        if opcode in (0x0D, 0x0E) and minor < 2:
            base_name = SF2_EFFECT_NAMES["C"]
        else:
            base_name = SF2_DRIVER11_CMD_NAMES.get(opcode, SF2_EFFECT_NAMES["C"])
    full_name = f"{base_name}: {desc}" if desc else base_name
    return EffectInfo(
        raw=fx.raw(),
        code=code,
        param=fx.param,
        x=fx.x,
        y=fx.y,
        name=full_name,
        value=fx.param,
    )
