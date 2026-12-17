"""FamiTracker / 0CC-FamiTracker / Dn-FamiTracker (.ftm, .0cc, .dnm) format package."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .blocks import (
    EXP_FDS,
    EXP_MMC5,
    EXP_N163,
    EXP_S5B,
    EXP_VRC6,
    EXP_VRC7,
    FTM_INST_HOLD,
    FTMSubsong,
    canonical_channel_ids,
    channel_name_for_id,
    is_damaged_ftm,
    is_valid_ftm,
    probe_ftm,
)
from .effects import FTM_EFFECT_NAMES, decode_ftm_effect
from .instruments import (
    INST_2A03,
    INST_FDS,
    INST_N163,
    INST_S5B,
    INST_VRC6,
    INST_VRC7,
    SEQ_ARPEGGIO,
    SEQ_DUTY,
    SEQ_HIPITCH,
    SEQ_PITCH,
    SEQ_VOLUME,
    FTMBookmark,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
)
from .song import FTMSong

__all__ = [
    "EXP_FDS",
    "EXP_MMC5",
    "EXP_N163",
    "EXP_S5B",
    "EXP_VRC6",
    "EXP_VRC7",
    "FTMBookmark",
    "FTMDPCMSample",
    "FTMInstrument",
    "FTMSequence",
    "FTMSong",
    "FTMSubsong",
    "FTM_EFFECT_NAMES",
    "FTM_INST_HOLD",
    "INST_2A03",
    "INST_FDS",
    "INST_N163",
    "INST_S5B",
    "INST_VRC6",
    "INST_VRC7",
    "SEQ_ARPEGGIO",
    "SEQ_DUTY",
    "SEQ_HIPITCH",
    "SEQ_PITCH",
    "SEQ_VOLUME",
    "canonical_channel_ids",
    "channel_name_for_id",
    "decode_ftm_effect",
]


def register() -> None:
    """Register the FamiTracker (.ftm/.0cc/.dnm) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="ftm",
            loader_name="FTMSong",
            extensions=(".ftm", ".0cc", ".dnm"),
            check_valid=is_valid_ftm,
            check_damaged=is_damaged_ftm,
            probe=probe_ftm,
            factory=FTMSong,
            binary_prefixes=(b"FamiTracker Module", b"Dn-FamiTracker Module"),
        )
    )
