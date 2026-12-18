"""SID Factory II (.sf2) format support for pulseroll."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import is_damaged_sf2, is_valid_sf2, probe_sf2
from .effects import SF2_DRIVER11_CMD_NAMES, SF2_EFFECT_NAMES, decode_sf2_effect
from .instruments import (
    DEFAULT_SF2_NTSC_HZ,
    DEFAULT_SF2_PAL_HZ,
    DEFAULT_SF2_SEQUENCE_ROWS,
    MAX_SF2_COMMANDS,
    MAX_SF2_INSTRUMENTS,
    MAX_SF2_ORDERLIST_BYTES,
    MAX_SF2_SEQUENCES,
    MAX_SF2_SEQUENCE_EVENTS,
    SF2_AUX_PTR_ADDR,
    SF2_LAYOUT_COLUMN_MAJOR,
    SF2_LAYOUT_ROW_MAJOR,
    SF2_MAGIC,
    SF2_REGION_NTSC,
    SF2_REGION_PAL,
    SF2_SID_6581,
    SF2_SID_8580,
    SF2_TABLE_COMMANDS,
    SF2_TABLE_GENERIC,
    SF2_TABLE_INSTRUMENTS,
    SF2AuxiliaryData,
    SF2DriverCommon,
    SF2DriverDescriptor,
    SF2Instrument,
    SF2MusicData,
    SF2OrderList,
    SF2OrderStep,
    SF2Table,
    SF2TableDefinition,
)
from .song import SF2Song

__all__ = [
    "DEFAULT_SF2_NTSC_HZ",
    "DEFAULT_SF2_PAL_HZ",
    "DEFAULT_SF2_SEQUENCE_ROWS",
    "MAX_SF2_COMMANDS",
    "MAX_SF2_INSTRUMENTS",
    "MAX_SF2_ORDERLIST_BYTES",
    "MAX_SF2_SEQUENCES",
    "MAX_SF2_SEQUENCE_EVENTS",
    "SF2_AUX_PTR_ADDR",
    "SF2_DRIVER11_CMD_NAMES",
    "SF2_EFFECT_NAMES",
    "SF2_LAYOUT_COLUMN_MAJOR",
    "SF2_LAYOUT_ROW_MAJOR",
    "SF2_MAGIC",
    "SF2_REGION_NTSC",
    "SF2_REGION_PAL",
    "SF2_SID_6581",
    "SF2_SID_8580",
    "SF2_TABLE_COMMANDS",
    "SF2_TABLE_GENERIC",
    "SF2_TABLE_INSTRUMENTS",
    "SF2AuxiliaryData",
    "SF2DriverCommon",
    "SF2DriverDescriptor",
    "SF2Instrument",
    "SF2MusicData",
    "SF2OrderList",
    "SF2OrderStep",
    "SF2Song",
    "SF2Table",
    "SF2TableDefinition",
    "decode_sf2_effect",
    "is_damaged_sf2",
    "is_valid_sf2",
    "probe_sf2",
    "register",
]


def _might_be_sf2_head(head: bytes, _filename: str = "") -> bool:
    if len(head) < 4 or head[:4] == b"RIFF":
        return False
    return head[2] == (SF2_MAGIC & 0xFF) and head[3] == ((SF2_MAGIC >> 8) & 0xFF)


def register() -> None:
    """Register the SID Factory II (``.sf2``) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="sf2",
            loader_name="SF2Song",
            extensions=(),
            ambiguous_extensions=(".sf2",),
            check_valid=is_valid_sf2,
            check_damaged=is_damaged_sf2,
            probe=probe_sf2,
            factory=SF2Song,
            might_match_head=_might_be_sf2_head,
        )
    )
