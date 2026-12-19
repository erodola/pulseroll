"""Furnace sound chip registry and channel-layout definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

__all__ = [
    "CHIP_TABLE",
    "FUR_CHIP_5E01",
    "FUR_CHIP_AY8910",
    "FUR_CHIP_AY8930",
    "FUR_CHIP_C64_6581",
    "FUR_CHIP_C64_8580",
    "FUR_CHIP_C64_PCM",
    "FUR_CHIP_FDS",
    "FUR_CHIP_GB",
    "FUR_CHIP_MMC5",
    "FUR_CHIP_N163",
    "FUR_CHIP_NES",
    "FUR_CHIP_PCE",
    "FUR_CHIP_SID2",
    "FUR_CHIP_SID3",
    "FUR_CHIP_SN76489",
    "FUR_CHIP_T6W28",
    "FUR_CHIP_VRC6",
    "FUR_CHIP_VRC7",
    "FUR_CHIP_YM2612",
    "FUR_CHIP_YM2612_CSM",
    "FUR_CHIP_YM2612_DUALPCM",
    "FUR_CHIP_YM2612_DUALPCM_EXT",
    "FUR_CHIP_YM2612_EXT",
    "FUR_CHIP_YM2612_XGM",
    "FUR_CHIP_YM2612_XGM_EXT",
    "FUR_CHIP_ZX_BEEPER",
    "FUR_NES_BASE_CHIP_IDS",
    "FUR_NES_CHIP_IDS",
    "FUR_PSG_CHIP_IDS",
    "FUR_SID_CHIP_IDS",
    "FUR_YM2612_CHIP_IDS",
    "FUR_YM2612_EXT_CHIP_IDS",
    "FurnaceChip",
    "LEGACY_COMPOUND_CHIPS",
    "chip_channel_count",
    "chip_name",
    "expand_legacy_chip",
]

# Canonical Furnace sound-chip IDs (shared across FurnaceSong and pulseroll.lint)
FUR_CHIP_SN76489 = 0x03              # 4 ch: 3 tone + 1 noise
FUR_CHIP_GB = 0x04                   # 4 ch: PU1, PU2, WAV, NOI
FUR_CHIP_PCE = 0x05                  # 6 ch: HuC6280
FUR_CHIP_NES = 0x06                  # 5 ch: PU1, PU2, TRI, NOI, DPCM
FUR_CHIP_C64_8580 = 0x07             # 3 ch
FUR_CHIP_C64_6581 = 0x47             # 3 ch
FUR_CHIP_AY8910 = 0x80               # 3 ch
FUR_CHIP_YM2612 = 0x83               # 6 ch
FUR_CHIP_VRC6 = 0x88                 # 3 ch
FUR_CHIP_FDS = 0x8A                  # 1 ch
FUR_CHIP_MMC5 = 0x8B                 # 3 ch
FUR_CHIP_N163 = 0x8C                 # 1..8 ch
FUR_CHIP_AY8930 = 0x9A               # 3 ch
FUR_CHIP_VRC7 = 0x9D                 # 6 ch
FUR_CHIP_ZX_BEEPER = 0x9F            # 6 ch
FUR_CHIP_YM2612_EXT = 0xA0           # 9 ch (Ch3 ext 4 ops + FM4..6)
FUR_CHIP_YM2612_DUALPCM_EXT = 0xBD   # 11 ch (Extended Ch3 + DualPCM)
FUR_CHIP_YM2612_DUALPCM = 0xBE       # 7 ch (standard + DualPCM)
FUR_CHIP_T6W28 = 0xBF                # 4 ch (Neo Geo Pocket PSG)
FUR_CHIP_YM2612_CSM = 0xC1           # 10 ch
FUR_CHIP_YM2612_XGM = 0xDD           # 9 ch
FUR_CHIP_YM2612_XGM_EXT = 0xDF       # 13 ch
FUR_CHIP_C64_PCM = 0xE2              # 4 ch (3 SID + 1 PCM)
FUR_CHIP_SID2 = 0xF0                 # 3 ch
FUR_CHIP_5E01 = 0xF1                 # 5 ch (NES clone)
FUR_CHIP_SID3 = 0xF5                 # 7 ch

FUR_NES_BASE_CHIP_IDS: frozenset[int] = frozenset({FUR_CHIP_NES, FUR_CHIP_5E01})
FUR_NES_CHIP_IDS: frozenset[int] = frozenset({
    FUR_CHIP_NES,
    FUR_CHIP_5E01,
    FUR_CHIP_VRC6,
    FUR_CHIP_FDS,
    FUR_CHIP_MMC5,
    FUR_CHIP_N163,
    FUR_CHIP_VRC7,
})
FUR_YM2612_CHIP_IDS: frozenset[int] = frozenset({
    FUR_CHIP_YM2612,
    FUR_CHIP_YM2612_EXT,
    FUR_CHIP_YM2612_DUALPCM,
    FUR_CHIP_YM2612_DUALPCM_EXT,
    FUR_CHIP_YM2612_CSM,
    FUR_CHIP_YM2612_XGM,
    FUR_CHIP_YM2612_XGM_EXT,
})
FUR_YM2612_EXT_CHIP_IDS: frozenset[int] = frozenset({
    FUR_CHIP_YM2612_EXT,
    FUR_CHIP_YM2612_DUALPCM_EXT,
    FUR_CHIP_YM2612_CSM,
    FUR_CHIP_YM2612_XGM_EXT,
})
FUR_SID_CHIP_IDS: frozenset[int] = frozenset({
    FUR_CHIP_C64_8580,
    FUR_CHIP_C64_6581,
    FUR_CHIP_C64_PCM,
    FUR_CHIP_SID2,
    FUR_CHIP_SID3,
})
FUR_PSG_CHIP_IDS: frozenset[int] = frozenset({FUR_CHIP_AY8910, FUR_CHIP_AY8930})

# Mapping of Furnace chip ID -> (canonical name, nominal channel count).
CHIP_TABLE: dict[int, tuple[str, int]] = {
    0x01: ("YMU759", 17),
    0x03: ("SN76489", 4),
    0x04: ("Game Boy", 4),
    0x05: ("PC Engine", 6),
    0x06: ("NES", 5),
    0x07: ("C64 (8580)", 3),
    0x47: ("C64 (6581)", 3),
    0x80: ("AY-3-8910", 3),
    0x81: ("Amiga", 4),
    0x82: ("YM2151", 8),
    0x83: ("YM2612", 6),
    0x84: ("TIA", 2),
    0x85: ("VIC-20", 4),
    0x86: ("PET", 1),
    0x87: ("SNES", 8),
    0x88: ("VRC6", 3),
    0x89: ("OPLL", 9),
    0x8A: ("FDS", 1),
    0x8B: ("MMC5", 3),
    0x8C: ("Namco 163", 8),
    0x8D: ("YM2203", 6),
    0x8E: ("YM2608", 16),
    0x8F: ("OPL", 9),
    0x90: ("OPL2", 9),
    0x91: ("OPL3", 18),
    0x92: ("MultiPCM", 28),
    0x93: ("Intel 8253", 1),
    0x94: ("POKEY", 4),
    0x95: ("RF5C68", 8),
    0x96: ("WonderSwan", 4),
    0x97: ("SAA1099", 6),
    0x98: ("OPZ", 8),
    0x99: ("Pokemon Mini", 1),
    0x9A: ("AY8930", 3),
    0x9B: ("SegaPCM", 16),
    0x9C: ("Virtual Boy", 6),
    0x9D: ("VRC7", 6),
    0x9E: ("YM2610B", 16),
    0x9F: ("ZX Spectrum Beeper", 6),
    0xA0: ("YM2612 Extended", 9),
    0xA1: ("Konami SCC", 5),
    0xA2: ("OPL Drums", 11),
    0xA3: ("OPL2 Drums", 11),
    0xA4: ("OPL3 Drums", 20),
    0xA5: ("YM2610", 14),
    0xA6: ("YM2610 Extended", 17),
    0xA7: ("OPLL Drums", 11),
    0xA8: ("Atari Lynx", 4),
    0xAA: ("MSM6295", 4),
    0xAB: ("MSM6258", 1),
    0xAC: ("VERA", 17),
    0xAD: ("Bubble System WSG", 2),
    0xAE: ("OPL4", 42),
    0xAF: ("OPL4 Drums", 44),
    0xB0: ("X1-010", 16),
    0xB1: ("ES5506", 32),
    0xB2: ("Y8950", 10),
    0xB3: ("Y8950 Drums", 12),
    0xB4: ("Konami SCC+", 5),
    0xB5: ("Sound Unit", 8),
    0xB6: ("YM2203 Extended", 9),
    0xB7: ("YM2608 Extended", 19),
    0xB8: ("YMZ280B", 8),
    0xB9: ("Namco WSG", 3),
    0xBA: ("Namco C15", 8),
    0xBB: ("Namco C30", 8),
    0xBC: ("MSM5232", 8),
    0xBD: ("YM2612 DualPCM Extended", 11),
    0xBE: ("YM2612 DualPCM", 7),
    0xBF: ("T6W28", 4),
    0xC0: ("PCM DAC", 1),
    0xC1: ("YM2612 CSM", 10),
    0xC2: ("YM2610 CSM", 18),
    0xC3: ("YM2203 CSM", 10),
    0xC4: ("YM2608 CSM", 20),
    0xC5: ("YM2610B CSM", 20),
    0xC6: ("K007232", 2),
    0xC7: ("GA20", 4),
    0xC8: ("SM8521", 3),
    0xC9: ("M114S", 16),
    0xCA: ("ZX Spectrum QuadTone", 5),
    0xCB: ("Casio PV-1000", 3),
    0xCC: ("K053260", 4),
    0xCD: ("TED", 2),
    0xCE: ("Namco C140", 24),
    0xCF: ("Namco C219", 16),
    0xD0: ("Namco C352", 32),
    0xD1: ("ESFM", 18),
    0xD2: ("ES5503", 32),
    0xD4: ("PowerNoise", 4),
    0xD5: ("Dave", 6),
    0xD6: ("NDS", 16),
    0xD7: ("GBA DMA", 2),
    0xD8: ("GBA MinMod", 16),
    0xD9: ("Bifurcator", 4),
    0xDA: ("SCSP", 32),
    0xDB: ("YMF271", 48),
    0xDC: ("RF5C400", 32),
    0xDD: ("YM2612 XGM", 9),
    0xDE: ("YM2610B Extended", 19),
    0xDF: ("YM2612 XGM Extended", 13),
    0xE0: ("QSound", 19),
    0xE1: ("PS1", 24),
    0xE2: ("C64 (6581) + PCM", 4),
    0xE3: ("Watara Supervision", 4),
    0xE4: ("Namco Pole Position", 8),
    0xE5: ("uPD1771C", 4),
    0xE7: ("Klattsch", 1),
    0xE9: ("SAA1099 + Timers", 8),
    0xF0: ("SID2", 3),
    0xF1: ("5E01", 5),
    0xF5: ("SID3", 7),
    0xFC: ("Pong", 1),
    0xFD: ("Dummy System", 8),
}

# Legacy INFO (<240) compound/compat chip IDs flattened to modern chip IDs + channel counts.
LEGACY_COMPOUND_CHIPS: dict[int, tuple[tuple[int, int], ...]] = {
    0x02: ((0x83, 6), (0x03, 4)),   # Genesis: YM2612 + SN76489
    0x08: ((0x82, 8), (0x9B, 5)),   # Arcade: YM2151 + 5-ch SegaPCM
    0x09: ((0xA5, 13),),            # Neo Geo CD (YM2610 13ch)
    0x42: ((0xA0, 9), (0x03, 4)),   # Genesis Extended
    0x43: ((0x03, 4), (0x89, 9)),   # SMS + OPLL
    0x46: ((0x06, 5), (0x9D, 6)),   # NES + VRC7
    0x49: ((0xA6, 16),),            # Neo Geo CD Extended
    0xA9: ((0x9B, 5),),             # SegaPCM compat (5ch)
}


def chip_name(chip_id: int) -> str:
    """Return the human-readable name for a Furnace chip ID."""
    entry = CHIP_TABLE.get(chip_id)
    if entry is not None:
        return entry[0]
    return f"Chip 0x{chip_id:02X}"


def chip_channel_count(chip_id: int) -> int:
    """Return the nominal channel count for a Furnace chip ID (0 if unknown)."""
    if chip_id in CHIP_TABLE:
        return CHIP_TABLE[chip_id][1]
    if chip_id in LEGACY_COMPOUND_CHIPS:
        return sum(ch for _, ch in LEGACY_COMPOUND_CHIPS[chip_id])
    return 0


def expand_legacy_chip(chip_id: int) -> tuple[tuple[int, int], ...]:
    """Expand a legacy INFO chip ID into one or more ``(modern_chip_id, channels)`` pairs."""
    if chip_id in LEGACY_COMPOUND_CHIPS:
        return LEGACY_COMPOUND_CHIPS[chip_id]
    return ((chip_id, chip_channel_count(chip_id)),)


@dataclass(slots=True)
class FurnaceChip:
    """Configuration for one sound chip instance in a Furnace module."""

    _FLOAT32_DIFF_FIELDS: ClassVar[frozenset[str]] = frozenset({"volume", "panning", "front_rear"})

    chip_id: int
    channels: int
    volume: float = 1.0
    panning: float = 0.0
    front_rear: float = 0.0
    flags: str = ""
