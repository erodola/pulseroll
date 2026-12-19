"""Format-native FamiTracker / 0CC / Dn-FamiTracker instruments, macro sequences, and DPCM samples."""

from __future__ import annotations

import array
import os
from dataclasses import dataclass, field
from typing import Any, BinaryIO

from ... import _io
from ..._validation import validate_int
from ...pcm import SampleBuffer, decode_dpcm_1bit, encode_dpcm_1bit, numpy_to_pcm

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
    "SEQ_ARPEGGIO",
    "SEQ_DUTY",
    "SEQ_HIPITCH",
    "SEQ_PITCH",
    "SEQ_VOLUME",
]

#: FamiTracker instrument type code for NES 2A03 / MMC5.
INST_2A03 = 1
#: FamiTracker instrument type code for Konami VRC6.
INST_VRC6 = 2
#: FamiTracker instrument type code for Konami VRC7.
INST_VRC7 = 3
#: FamiTracker instrument type code for Nintendo FDS.
INST_FDS = 4
#: FamiTracker instrument type code for Namco 163 (N163).
INST_N163 = 5
#: FamiTracker instrument type code for Sunsoft 5B (S5B).
INST_S5B = 6

#: FamiTracker macro sequence slot/type index for Volume envelopes.
SEQ_VOLUME = 0
#: FamiTracker macro sequence slot/type index for Arpeggio macros.
SEQ_ARPEGGIO = 1
#: FamiTracker macro sequence slot/type index for Pitch macros.
SEQ_PITCH = 2
#: FamiTracker macro sequence slot/type index for Hi-Pitch macros.
SEQ_HIPITCH = 3
#: FamiTracker macro sequence slot/type index for Duty / Noise-mode / Wave-index macros.
SEQ_DUTY = 4


@dataclass(slots=True)
class FTMSequence:
    """One FamiTracker macro sequence (volume, arpeggio, pitch, hi-pitch, or duty/noise).

    ``seq_type`` uses :data:`SEQ_VOLUME` (``0``), :data:`SEQ_ARPEGGIO` (``1``),
    :data:`SEQ_PITCH` (``2``), :data:`SEQ_HIPITCH` (``3``), or
    :data:`SEQ_DUTY` (``4``).
    """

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
    """FamiTracker 1-bit DPCM sample with lazy ``_pending`` decoding and lossless raw preservation."""

    __slots__ = ("index", "_raw_dpcm")

    def __init__(
        self,
        *,
        index: int = 0,
        name: str = "",
        raw_payload: bytes | None = None,
        data: array.array[int] | None = None,
    ) -> None:
        self.index: int = validate_int(index, min_value=0, max_value=63, name="index")
        self._raw_dpcm: bytes | None = bytes(raw_payload) if raw_payload is not None else None
        if raw_payload is not None and data is not None:
            raise ValueError("Cannot pass both raw_payload and data to FTMDPCMSample.")
        if raw_payload is not None:
            super().__init__(
                name=name,
                sample_rate=33144,
                depth=1,
                pending=(self._raw_dpcm, _decode_ftm_dpcm),  # type: ignore[arg-type]
            )
        else:
            super().__init__(
                name=name,
                sample_rate=33144,
                depth=1,
                data=data,
            )

    @classmethod
    def from_numpy(
        cls,
        arr: Any,
        *,
        name: str = "",
        sample_rate: int = 33144,
        sample_width: int | None = None,
        loop_start: int | None = None,
        loop_end: int | None = None,
        loop_mode: int = 0,
        index: int = 0,
    ) -> FTMDPCMSample:
        """Construct an :class:`FTMDPCMSample` from a 1D NumPy array (requires optional NumPy)."""
        del sample_rate, loop_start, loop_end, loop_mode
        pcm = numpy_to_pcm(arr, sample_width=1 if sample_width is None else sample_width)
        return cls(index=index, name=name, data=pcm)

    def _on_data_mutated(self, value: array.array[int]) -> None:
        self._raw_dpcm = None

    def encoded_dpcm_bytes(self) -> bytes:
        """Return lossless raw 1-bit DPCM bytes if unedited, or delta-encode ``self.data``."""
        if self._raw_dpcm is not None and not self._data_was_mutated():
            return self._raw_dpcm
        return encode_dpcm_1bit(self.data, initial_level=64)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, FTMDPCMSample):
            return NotImplemented
        if self.index != other.index:
            return False
        return super().__eq__(other)


@dataclass(slots=True)
class FTMInstrument:
    """Honest chip-native FamiTracker instrument (2A03, VRC6, VRC7, FDS, N163, or S5B).

    For ``INST_2A03``, ``INST_VRC6``, ``INST_N163``, and ``INST_S5B``,
    :attr:`sequences` is a list of ``(enabled, seq_index)`` pairs indexed by
    :data:`SEQ_VOLUME` (0), :data:`SEQ_ARPEGGIO` (1), :data:`SEQ_PITCH` (2),
    :data:`SEQ_HIPITCH` (3), and :data:`SEQ_DUTY` (4).
    """

    index: int = 0
    name: str = ""
    inst_type: int = INST_2A03
    # 2A03 / VRC6 / N163 / S5B macro sequence bindings: (enabled, seq_idx)
    sequences: list[tuple[bool, int]] = field(default_factory=lambda: [(False, 0)] * 5)
    # 2A03 DPCM keymap: note (0..95) -> (sample_idx_1based, pitch_and_loop, delta_i8)
    # where pitch_and_loop packs pitch (0..15) in bits 0..3 and the DPCM loop flag in bit 7 (0x80).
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
    # Standalone .fti embedded sequence definitions (seq_type 0..4 -> FTMSequence) and DPCM samples
    embedded_sequences: dict[int, FTMSequence] = field(default_factory=dict)
    embedded_samples: list[FTMDPCMSample] = field(default_factory=list)

    def __post_init__(self) -> None:
        if isinstance(self.sequences, (dict, str, bytes, bytearray)) or not isinstance(self.sequences, (list, tuple)):
            raise TypeError(
                "FTMInstrument.sequences must be a list/tuple of (enabled, seq_index) pairs "
                f"(indexed by SEQ_VOLUME..SEQ_DUTY), got {type(self.sequences).__name__}."
            )
        normalized: list[tuple[bool, int]] = []
        for slot, entry in enumerate(self.sequences):
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise TypeError(
                    f"FTMInstrument.sequences[{slot}] must be a (enabled, seq_index) 2-tuple, got {entry!r}."
                )
            en, sidx = entry
            if not isinstance(en, (bool, int)):
                raise TypeError(
                    f"FTMInstrument.sequences[{slot}][0] (enabled) must be bool/int, got {type(en).__name__}."
                )
            normalized.append((bool(en), validate_int(sidx, min_value=0, max_value=255, name=f"sequences[{slot}][1]")))
        self.sequences = normalized

    def to_bytes(self) -> bytes:
        """Serialize this instrument to standalone FamiTracker 2.4 ``.fti`` bytes."""
        from .patch import serialize_fti

        return serialize_fti(self)

    def save(self, target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> None:
        """Write this instrument as a standalone ``.fti`` file to a path or writable stream."""
        _io.write(target, self.to_bytes())

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> FTMInstrument:
        """Parse an :class:`FTMInstrument` from in-memory ``.fti`` bytes (including compressed containers)."""
        from ...instruments import _unwrap_instrument_bytes
        from .patch import parse_fti

        return parse_fti(
            _unwrap_instrument_bytes(
                data,
                filename=filename,
                max_decompressed_bytes=max_decompressed_bytes,
                max_input_bytes=max_input_bytes,
            )
        )

    @classmethod
    def from_file(
        cls,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> FTMInstrument:
        """Load an :class:`FTMInstrument` from a standalone ``.fti`` path or stream (including compressed containers)."""
        from ...instruments import _read_instrument_source_bytes
        from .patch import parse_fti

        raw, _, _ = _read_instrument_source_bytes(
            source,
            filename=filename,
            max_decompressed_bytes=max_decompressed_bytes,
            max_raw_bytes=max_input_bytes,
        )
        return parse_fti(raw)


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
