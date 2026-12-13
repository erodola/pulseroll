"""Format-native FamiTracker / 0CC / Dn-FamiTracker instruments, macro sequences, and DPCM samples."""

from __future__ import annotations

import array
from dataclasses import dataclass, field

from ...pcm import SampleBuffer, decode_dpcm_1bit

__all__ = [
    "FTMBookmark",
    "FTMDPCMSample",
    "FTMInstrument",
    "FTMSequence",
    "INST_2A03",
    "INST_FDS",
    "INST_N163",
    "INST_S5B",
    "INST_VRC6",
    "INST_VRC7",
]

INST_2A03 = 1
INST_VRC6 = 2
INST_VRC7 = 3
INST_FDS = 4
INST_N163 = 5
INST_S5B = 6


@dataclass(slots=True)
class FTMSequence:
    """One FamiTracker macro sequence (volume, arpeggio, pitch, hi-pitch, or duty/noise)."""

    index: int
    seq_type: int
    chip: str = "2a03"
    loop: int = -1
    release: int = -1
    setting: int = 0
    data: list[int] = field(default_factory=list)


def _decode_ftm_dpcm(raw: bytes) -> array.array[int]:
    return decode_dpcm_1bit(raw, initial_level=64)


class FTMDPCMSample(SampleBuffer):
    """FamiTracker 1-bit DPCM sample with lazy ``_pending`` decoding."""

    __slots__ = ("index",)

    def __init__(
        self,
        *,
        index: int = 0,
        name: str = "",
        raw_payload: bytes | None = None,
        data: array.array[int] | None = None,
    ) -> None:
        self.index: int = index
        if raw_payload is not None:
            super().__init__(
                name=name,
                sample_rate=33144,
                depth=1,
                pending=(raw_payload, _decode_ftm_dpcm),
            )
        else:
            super().__init__(
                name=name,
                sample_rate=33144,
                depth=1,
                data=data,
            )


@dataclass(slots=True)
class FTMInstrument:
    """Honest chip-native FamiTracker instrument (2A03, VRC6, VRC7, FDS, N163, or S5B)."""

    index: int = 0
    name: str = ""
    inst_type: int = INST_2A03
    # 2A03 / VRC6 / N163 / S5B macro sequence bindings: (enabled, seq_idx)
    sequences: list[tuple[bool, int]] = field(default_factory=lambda: [(False, 0)] * 5)
    # 2A03 DPCM keymap: note (0..95) -> (sample_idx_1based, pitch_0_15, delta_i8)
    dpcm_keymap: dict[int, tuple[int, int, int]] = field(default_factory=dict)
    # VRC7 FM patch
    vrc7_patch: int = 0
    vrc7_regs: bytes = b"\x00" * 8
    # FDS wavetable, modulation, and embedded sequences (vol, arp, pitch)
    fds_wave: list[int] = field(default_factory=list)
    fds_mod_table: list[int] = field(default_factory=list)
    fds_mod_rate: int = 0
    fds_mod_depth: int = 0
    fds_mod_delay: int = 0
    fds_sequences: list[FTMSequence] = field(default_factory=list)
    # N163 wavetable memory
    n163_wave_size: int = 0
    n163_wave_pos: int = 0
    n163_waves: list[list[int]] = field(default_factory=list)


@dataclass(slots=True)
class FTMBookmark:
    """0CC/Dn-FamiTracker bookmark entry."""

    track: int = 0
    frame: int = 0
    row: int = 0
    highlight1: int = 4
    highlight2: int = 16
    persist: bool = False
    name: str = ""
