"""DefleMask (.dmf) system definitions, channel layouts, and sample rate tables."""

from __future__ import annotations

import math
from dataclasses import dataclass

__all__ = [
    "DMFSystemInfo",
    "DMF_SAMPLE_PITCHES",
    "DMF_SAMPLE_RATES",
    "DMF_SYSTEMS",
    "DMF_SYSTEM_ARCADE",
    "DMF_SYSTEM_C64_6581",
    "DMF_SYSTEM_C64_8580",
    "DMF_SYSTEM_GB",
    "DMF_SYSTEM_GENESIS",
    "DMF_SYSTEM_GENESIS_EXT",
    "DMF_SYSTEM_MSX2",
    "DMF_SYSTEM_NEOGEO",
    "DMF_SYSTEM_NEOGEO_EXT",
    "DMF_SYSTEM_NES",
    "DMF_SYSTEM_NES_FDS",
    "DMF_SYSTEM_NES_VRC7",
    "DMF_SYSTEM_PCE",
    "DMF_SYSTEM_SMS",
    "DMF_SYSTEM_SMS_OPLL",
    "DMF_SYSTEM_YMU759",
    "dmf_rate_to_hz",
    "dmf_scaled_sample_length",
    "get_dmf_system",
    "hz_to_dmf_rate",
]

#: DefleMask system ID for legacy Yamaha YMU759 (17 channels).
DMF_SYSTEM_YMU759 = 0x01
#: DefleMask system ID for Sega Genesis / Mega Drive (YM2612 + SN76489, 10 channels).
DMF_SYSTEM_GENESIS = 0x02
#: DefleMask system ID for Sega Genesis with FM3 extended mode (13 channels).
DMF_SYSTEM_GENESIS_EXT = 0x42
#: DefleMask system ID for Sega Master System (SN76489, 4 channels).
DMF_SYSTEM_SMS = 0x03
#: DefleMask system ID for Sega Master System + YM2413 OPLL (13 channels).
DMF_SYSTEM_SMS_OPLL = 0x43
#: DefleMask system ID for Nintendo Game Boy (4 channels).
DMF_SYSTEM_GB = 0x04
#: DefleMask system ID for NEC PC Engine / TurboGrafx-16 (6 channels).
DMF_SYSTEM_PCE = 0x05
#: DefleMask system ID for Nintendo NES 2A03 (5 channels).
DMF_SYSTEM_NES = 0x06
#: DefleMask system ID for Nintendo NES + VRC7 (11 channels).
DMF_SYSTEM_NES_VRC7 = 0x46
#: DefleMask system ID for Nintendo NES + FDS (6 channels).
DMF_SYSTEM_NES_FDS = 0x86
#: DefleMask system ID for Commodore 64 SID 8580 (3 channels).
DMF_SYSTEM_C64_8580 = 0x07
#: DefleMask system ID for Commodore 64 SID 6581 (3 channels).
DMF_SYSTEM_C64_6581 = 0x47
#: DefleMask system ID for Arcade (YM2151 + SegaPCM, 13 channels).
DMF_SYSTEM_ARCADE = 0x08
#: DefleMask system ID for SNK Neo Geo (YM2610, 13 channels).
DMF_SYSTEM_NEOGEO = 0x09
#: DefleMask system ID for SNK Neo Geo with FM2 extended mode (16 channels).
DMF_SYSTEM_NEOGEO_EXT = 0x49
#: DefleMask system ID for MSX2 (AY-3-8910 + Konami SCC, 8 channels).
DMF_SYSTEM_MSX2 = 0x0A

#: Standard DefleMask PCM sample playback rates in Hz indexed by ``DMFSample.rate`` (``0..5``).
DMF_SAMPLE_RATES: tuple[int, ...] = (4000, 8000, 11025, 16000, 22050, 32000)
DMF_SAMPLE_PITCHES: tuple[float, ...] = (
    0.1666666666,
    0.2,
    0.25,
    0.333333333,
    0.5,
    1.0,
    2.0,
    3.0,
    4.0,
    5.0,
    6.0,
)


@dataclass(frozen=True, slots=True)
class DMFSystemInfo:
    """Static metadata describing one DefleMask target sound system."""

    system_id: int
    name: str
    n_channels: int
    channel_names: tuple[str, ...]
    supports_fm: bool
    supports_std: bool
    wave_max: int = 31
    min_save_version: int = 24


DMF_SYSTEMS: dict[int, DMFSystemInfo] = {
    DMF_SYSTEM_YMU759: DMFSystemInfo(
        DMF_SYSTEM_YMU759,
        "Yamaha YMU759 (MA-2)",
        17,
        tuple(f"FM {i}" for i in range(1, 17)) + ("PCM",),
        supports_fm=True,
        supports_std=False,
    ),
    DMF_SYSTEM_GENESIS: DMFSystemInfo(
        DMF_SYSTEM_GENESIS,
        "Sega Genesis / Mega Drive",
        10,
        ("FM 1", "FM 2", "FM 3", "FM 4", "FM 5", "FM 6", "PSG 1", "PSG 2", "PSG 3", "Noise"),
        supports_fm=True,
        supports_std=True,
    ),
    DMF_SYSTEM_GENESIS_EXT: DMFSystemInfo(
        DMF_SYSTEM_GENESIS_EXT,
        "Sega Genesis Ext. Ch3",
        13,
        (
            "FM 1", "FM 2", "FM 3 OP1", "FM 3 OP2", "FM 3 OP3", "FM 3 OP4",
            "FM 4", "FM 5", "FM 6", "PSG 1", "PSG 2", "PSG 3", "Noise",
        ),
        supports_fm=True,
        supports_std=True,
    ),
    DMF_SYSTEM_SMS: DMFSystemInfo(
        DMF_SYSTEM_SMS,
        "Sega Master System (SN76489)",
        4,
        ("PSG 1", "PSG 2", "PSG 3", "Noise"),
        supports_fm=False,
        supports_std=True,
    ),
    DMF_SYSTEM_SMS_OPLL: DMFSystemInfo(
        DMF_SYSTEM_SMS_OPLL,
        "Sega Master System + OPLL",
        13,
        ("PSG 1", "PSG 2", "PSG 3", "Noise") + tuple(f"FM {i}" for i in range(1, 10)),
        supports_fm=True,
        supports_std=True,
        min_save_version=25,
    ),
    DMF_SYSTEM_GB: DMFSystemInfo(
        DMF_SYSTEM_GB,
        "Game Boy",
        4,
        ("Pulse 1", "Pulse 2", "Wave", "Noise"),
        supports_fm=False,
        supports_std=True,
        wave_max=15,
    ),
    DMF_SYSTEM_PCE: DMFSystemInfo(
        DMF_SYSTEM_PCE,
        "PC Engine / TurboGrafx-16",
        6,
        tuple(f"Wave {i}" for i in range(1, 7)),
        supports_fm=False,
        supports_std=True,
        wave_max=31,
    ),
    DMF_SYSTEM_NES: DMFSystemInfo(
        DMF_SYSTEM_NES,
        "NES (Ricoh 2A03)",
        5,
        ("Pulse 1", "Pulse 2", "Triangle", "Noise", "PCM"),
        supports_fm=False,
        supports_std=True,
    ),
    DMF_SYSTEM_NES_VRC7: DMFSystemInfo(
        DMF_SYSTEM_NES_VRC7,
        "NES + VRC7",
        11,
        ("Pulse 1", "Pulse 2", "Triangle", "Noise", "PCM") + tuple(f"FM {i}" for i in range(1, 7)),
        supports_fm=True,
        supports_std=True,
        min_save_version=25,
    ),
    DMF_SYSTEM_NES_FDS: DMFSystemInfo(
        DMF_SYSTEM_NES_FDS,
        "NES + FDS",
        6,
        ("Pulse 1", "Pulse 2", "Triangle", "Noise", "PCM", "FDS"),
        supports_fm=False,
        supports_std=True,
        wave_max=63,
        min_save_version=26,
    ),
    DMF_SYSTEM_C64_8580: DMFSystemInfo(
        DMF_SYSTEM_C64_8580,
        "Commodore 64 (SID 8580)",
        3,
        ("SID 1", "SID 2", "SID 3"),
        supports_fm=False,
        supports_std=True,
    ),
    DMF_SYSTEM_C64_6581: DMFSystemInfo(
        DMF_SYSTEM_C64_6581,
        "Commodore 64 (SID 6581)",
        3,
        ("SID 1", "SID 2", "SID 3"),
        supports_fm=False,
        supports_std=True,
    ),
    DMF_SYSTEM_ARCADE: DMFSystemInfo(
        DMF_SYSTEM_ARCADE,
        "Arcade (YM2151 + SegaPCM)",
        13,
        tuple(f"FM {i}" for i in range(1, 9)) + tuple(f"PCM {i}" for i in range(1, 6)),
        supports_fm=True,
        supports_std=False,
    ),
    DMF_SYSTEM_NEOGEO: DMFSystemInfo(
        DMF_SYSTEM_NEOGEO,
        "Neo Geo (YM2610)",
        13,
        ("FM 1", "FM 2", "FM 3", "FM 4", "PSG 1", "PSG 2", "PSG 3")
        + tuple(f"ADPCM {i}" for i in range(1, 7)),
        supports_fm=True,
        supports_std=True,
    ),
    DMF_SYSTEM_NEOGEO_EXT: DMFSystemInfo(
        DMF_SYSTEM_NEOGEO_EXT,
        "Neo Geo Ext. Ch2",
        16,
        (
            "FM 1", "FM 2 OP1", "FM 2 OP2", "FM 2 OP3", "FM 2 OP4",
            "FM 3", "FM 4", "PSG 1", "PSG 2", "PSG 3",
        )
        + tuple(f"ADPCM {i}" for i in range(1, 7)),
        supports_fm=True,
        supports_std=True,
    ),
    DMF_SYSTEM_MSX2: DMFSystemInfo(
        DMF_SYSTEM_MSX2,
        "MSX2 (AY-3-8910 + SCC)",
        8,
        ("PSG 1", "PSG 2", "PSG 3") + tuple(f"SCC {i}" for i in range(1, 6)),
        supports_fm=False,
        supports_std=True,
        wave_max=255,
        min_save_version=25,
    ),
}


def get_dmf_system(system_id: int) -> DMFSystemInfo | None:
    """Return :class:`DMFSystemInfo` for ``system_id``, or ``None`` if unknown."""
    return DMF_SYSTEMS.get(system_id)


def dmf_rate_to_hz(rate_idx: int) -> int:
    """Convert a DefleMask 0..5 sample rate index into Hz (4000..32000)."""
    clamped = max(0, min(len(DMF_SAMPLE_RATES) - 1, rate_idx))
    return DMF_SAMPLE_RATES[clamped]


def hz_to_dmf_rate(hz: int) -> int:
    """Convert a sample rate in Hz into the nearest DefleMask 0..5 rate index."""
    if hz > 26000:
        return 5
    if hz > 18000:
        return 4
    if hz > 14000:
        return 3
    if hz > 9500:
        return 2
    if hz > 6000:
        return 1
    return 0


def dmf_scaled_sample_length(raw_length: int, pitch: int) -> int:
    """Return DefleMask v27 pitch-scaled sample frame count for ``cut_start`` / ``cut_end``."""
    if raw_length <= 0:
        return 0
    clamped_pitch = max(0, min(len(DMF_SAMPLE_PITCHES) - 1, pitch))
    return math.ceil(raw_length / DMF_SAMPLE_PITCHES[clamped_pitch])
