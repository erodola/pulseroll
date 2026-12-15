"""AHX (.ahx) and HivelyTracker (.hvl) format package."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import (
    is_damaged_ahx,
    is_damaged_hvl,
    is_valid_ahx,
    is_valid_hvl,
    probe_ahx,
    probe_hvl,
)
from .effects import AHX_EFFECT_NAMES, decode_ahx_effect
from .instruments import AHXInstrument, PListEntry
from .song import AHXSong, HVLSong

__all__ = [
    "AHXInstrument",
    "AHXSong",
    "AHX_EFFECT_NAMES",
    "HVLSong",
    "PListEntry",
    "decode_ahx_effect",
]


def register() -> None:
    """Register AHX (.ahx) and HivelyTracker (.hvl) formats with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="ahx",
            loader_name="AHXSong",
            extensions=(".ahx",),
            check_valid=is_valid_ahx,
            check_damaged=is_damaged_ahx,
            probe=probe_ahx,
            factory=AHXSong,
            binary_prefixes=(b"THX",),
        )
    )
    _register_format(
        _FormatSpec(
            name="hvl",
            loader_name="HVLSong",
            extensions=(".hvl",),
            check_valid=is_valid_hvl,
            check_damaged=is_damaged_hvl,
            probe=probe_hvl,
            factory=HVLSong,
            binary_prefixes=(b"HVL",),
        )
    )
