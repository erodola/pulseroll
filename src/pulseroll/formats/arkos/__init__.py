"""Arkos Tracker 2/3 (``.aks``) multi-PSG module support."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import (
    AKS_AT3_NAMESPACE,
    AKS_CANONICAL_VERSION,
    dump_aks_bytes,
    is_damaged_aks,
    is_valid_aks,
    load_aks_into,
    probe_aks,
)
from .effects import (
    ARKOS_EFFECT_LETTERS,
    ARKOS_EFFECT_NAMES,
    ARKOS_MAX_EFFECT_COLUMNS,
    arkos_effect,
    decode_arkos_effect,
    decode_arkos_effect_info,
    decode_legacy_hex_value,
    effect_digit_count,
)
from .instruments import (
    ARKOS_CHANNEL_LINKS,
    ARKOS_DEFAULT_DIGIDRUM_NOTE,
    ARKOS_DEFAULT_PSG_FREQUENCY_HZ,
    ARKOS_DEFAULT_REPLAY_HZ,
    ARKOS_MIXING_OUTPUTS,
    ARKOS_PSG_TYPES,
    ArkosArpeggio,
    ArkosAutoSpread,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPattern,
    ArkosPitchTable,
    ArkosPosition,
    ArkosPSGConfig,
    ArkosSampleData,
    ArkosSpecialTrack,
    ArkosSubsong,
)
from .song import ArkosSong

__all__ = [
    "AKS_AT3_NAMESPACE",
    "AKS_CANONICAL_VERSION",
    "ARKOS_CHANNEL_LINKS",
    "ARKOS_DEFAULT_DIGIDRUM_NOTE",
    "ARKOS_DEFAULT_PSG_FREQUENCY_HZ",
    "ARKOS_DEFAULT_REPLAY_HZ",
    "ARKOS_EFFECT_LETTERS",
    "ARKOS_EFFECT_NAMES",
    "ARKOS_MAX_EFFECT_COLUMNS",
    "ARKOS_MIXING_OUTPUTS",
    "ARKOS_PSG_TYPES",
    "ArkosArpeggio",
    "ArkosAutoSpread",
    "ArkosInstrument",
    "ArkosInstrumentCell",
    "ArkosPSGConfig",
    "ArkosPattern",
    "ArkosPitchTable",
    "ArkosPosition",
    "ArkosSampleData",
    "ArkosSong",
    "ArkosSpecialTrack",
    "ArkosSubsong",
    "arkos_effect",
    "decode_arkos_effect",
    "decode_arkos_effect_info",
    "decode_legacy_hex_value",
    "dump_aks_bytes",
    "effect_digit_count",
    "is_damaged_aks",
    "is_valid_aks",
    "load_aks_into",
    "probe_aks",
    "register",
]


def _might_be_aks_head(head: bytes, filename: str = "") -> bool:
    """Fast 4 KiB head filter for plain-XML Arkos Tracker files (UTF-8 and UTF-16)."""
    del filename
    if not head:
        return False
    return is_damaged_aks(head)


def register() -> None:
    """Register the Arkos Tracker 2/3 (``.aks``) format with :mod:`pulseroll.probe`."""
    _register_format(
        _FormatSpec(
            name="arkos",
            loader_name="ArkosSong",
            extensions=(".aks",),
            check_valid=is_valid_aks,
            check_damaged=is_damaged_aks,
            probe=probe_aks,
            probe_bounded=lambda path, data, cap: probe_aks(path, data, max_decompressed_bytes=cap),
            factory=ArkosSong,
            might_match_head=_might_be_aks_head,
        )
    )
