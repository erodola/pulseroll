"""Shared registry, chip/format helpers, and pattern iterators for :mod:`pulseroll.lint`."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from .._validation import NON_TRIGGER_SPECIAL_NOTES, note_to_semitone
from ..formats.dmf.systems import (
    DMF_SYSTEM_C64_6581,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_GENESIS_EXT,
    DMF_SYSTEM_MSX2,
    DMF_SYSTEM_NES,
    DMF_SYSTEM_NES_FDS,
    DMF_SYSTEM_NES_VRC7,
)
from ..formats.furnace.chips import (
    FUR_CHIP_GB,
    FUR_NES_BASE_CHIP_IDS,
    FUR_NES_CHIP_IDS,
    FUR_PSG_CHIP_IDS,
    FUR_SID_CHIP_IDS,
    FUR_YM2612_CHIP_IDS,
)
from ..types import Cell
from .models import _REGISTRY, LintCheckFn, LintDiagnostic, LintTargetInfo, _TargetSpec

if TYPE_CHECKING:
    from ..song import Song

_NON_TRIGGER = frozenset({""}) | NON_TRIGGER_SPECIAL_NOTES

# Furnace INS2 instrument types (DivInstrumentType from Furnace src/engine/instrument.h)
# that are purely sample-based and default to sample 0 when the `SM` block is omitted.
_FUR_SAMPLE_INST_TYPES = frozenset({
    4,   # DIV_INS_AMIGA (Generic PCM / Amiga)
    27,  # DIV_INS_ES5506
    28,  # DIV_INS_MULTIPCM
    29,  # DIV_INS_SNES
    35,  # DIV_INS_MSM6258
    36,  # DIV_INS_MSM6295
    37,  # DIV_INS_ADPCMA
    38,  # DIV_INS_ADPCMB
    39,  # DIV_INS_SEGAPCM
    40,  # DIV_INS_QSOUND
    41,  # DIV_INS_YMZ280B
    42,  # DIV_INS_RF5C68
    45,  # DIV_INS_K007232
    46,  # DIV_INS_GA20
    50,  # DIV_INS_K053260
    53,  # DIV_INS_C140
    54,  # DIV_INS_C219
    59,  # DIV_INS_NDS
    60,  # DIV_INS_GBA_DMA
    61,  # DIV_INS_GBA_MINMOD
})



def register_lint_target(
    name: str,
    check: LintCheckFn,
    *,
    description: str = "",
    applicable_formats: Sequence[str] = (),
) -> None:
    """Register or replace a custom hardware/driver lint profile.

    Parameters
    ----------
    name:
        Lowercase target identifier (must not contain commas, e.g. ``"my_nes_driver"``).
    check:
        Callable accepting ``(song, subsong_indices)`` and returning a list of
        :class:`LintDiagnostic` items.
    description:
        Short human-readable summary shown by :func:`list_lint_targets` and CLI.
    applicable_formats:
        Optional sequence of :attr:`Song.FORMAT_NAME` identifiers (e.g. ``("ftm", "fur")``).
        Leave empty for universal targets. Passing a bare ``str`` raises ``TypeError``.
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Target name must be a non-empty string.")
    if "," in name:
        raise ValueError("Target name must not contain commas.")
    if not callable(check):
        raise TypeError("Lint check must be callable.")
    if isinstance(applicable_formats, (str, bytes, bytearray)):
        raise TypeError(
            "applicable_formats must be a sequence of format name strings (e.g. ('ftm',)), not a bare string/bytes."
        )
    if not isinstance(applicable_formats, Sequence):
        raise TypeError(f"Expected a sequence for applicable_formats, got {type(applicable_formats).__name__}.")
    fmts_list: list[str] = []
    for item in applicable_formats:
        if not isinstance(item, str):
            raise TypeError(f"Expected str items in applicable_formats, got {type(item).__name__}.")
        cleaned = item.strip().lower()
        if cleaned:
            fmts_list.append(cleaned)
    key = name.strip().lower()
    _REGISTRY[key] = _TargetSpec(
        info=LintTargetInfo(name=key, description=str(description), applicable_formats=tuple(fmts_list)),
        check=check,
    )


def list_lint_targets() -> tuple[LintTargetInfo, ...]:
    """Return metadata for all registered lint targets in deterministic order."""
    return tuple(_REGISTRY[k].info for k in sorted(_REGISTRY))


# ---------------------------------------------------------------------------
# Shared cell, chip, & format helpers
# ---------------------------------------------------------------------------


def _iter_order_cells(
    song: Song,
    sub_idx: int,
) -> Iterable[tuple[int, int, int, int, Cell]]:
    """Yield ``(order_idx, row, channel, track_id, cell)`` for every non-empty cell in order."""
    sub = song.subsongs[sub_idx]
    n_ord = song._effective_n_orders(sub)
    for o in range(n_ord):
        for ch in range(sub.n_channels):
            tid = song._channel_order_track(sub, o, ch)
            if tid is None:
                continue
            tr = sub.get_track(ch, tid)
            if tr is None:
                continue
            for r, cell in tr.iter_nonempty():
                yield o, r, ch, tid, cell


def _iter_order_rows(
    song: Song,
    sub_idx: int,
) -> Iterable[tuple[int, int, list[tuple[int, Cell]]]]:
    """Yield ``(order_idx, row, [(ch, cell), ...])`` strictly in chronological row order."""
    sub = song.subsongs[sub_idx]
    n_ord = song._effective_n_orders(sub)
    for o in range(n_ord):
        by_row: dict[int, list[tuple[int, Cell]]] = {}
        for ch in range(sub.n_channels):
            tid = song._channel_order_track(sub, o, ch)
            if tid is None:
                continue
            tr = sub.get_track(ch, tid)
            if tr is None:
                continue
            for r, cell in tr.iter_nonempty():
                by_row.setdefault(r, []).append((ch, cell))
        for r in sorted(by_row):
            yield o, r, by_row[r]


def _fur_chips(song: Song) -> Sequence[Any]:
    return getattr(song, "chips", ()) or ()


def _fur_chip_at_channel(song: Song, channel: int) -> tuple[int, int] | None:
    """Return ``(chip_id, local_channel)`` for ``channel`` on a FurnaceSong, or ``None``."""
    resolver = getattr(song, "_resolve_channel_chip", None)
    if callable(resolver):
        resolved = resolver(channel)
        if resolved is None:
            return None
        return int(resolved[0]), int(resolved[1])
    offset = 0
    for chip in _fur_chips(song):
        ch_count = int(getattr(chip, "channels", 0) or 0)
        if offset <= channel < offset + ch_count:
            return int(getattr(chip, "chip_id", 0)), channel - offset
        offset += ch_count
    return None


def _is_nes_song(song: Song) -> bool:
    if song.FORMAT_NAME == "ftm":
        return True
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) in FUR_NES_CHIP_IDS for c in _fur_chips(song))
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) in (DMF_SYSTEM_NES, DMF_SYSTEM_NES_VRC7, DMF_SYSTEM_NES_FDS)
    return False


def _is_gb_song(song: Song) -> bool:
    if song.FORMAT_NAME in ("uge", "lsdj"):
        return True
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) == FUR_CHIP_GB for c in _fur_chips(song))
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) == DMF_SYSTEM_GB
    return False


def _is_md_song(song: Song) -> bool:
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) in (DMF_SYSTEM_GENESIS, DMF_SYSTEM_GENESIS_EXT)
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) in FUR_YM2612_CHIP_IDS for c in _fur_chips(song))
    return False


def _is_sid_song(song: Song) -> bool:
    if song.FORMAT_NAME in ("goattracker", "sf2"):
        return True
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) in FUR_SID_CHIP_IDS for c in _fur_chips(song))
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) in (DMF_SYSTEM_C64_8580, DMF_SYSTEM_C64_6581)
    return False


def _is_psg_song(song: Song) -> bool:
    if song.FORMAT_NAME in ("arkos", "vt2"):
        return True
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) in FUR_PSG_CHIP_IDS for c in _fur_chips(song))
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) == DMF_SYSTEM_MSX2
    return False


def _dpcm_sample_bytes(sample: Any) -> int:
    raw = getattr(sample, "_raw_dpcm", None)
    if isinstance(raw, (bytes, bytearray)):
        return len(raw)
    enc = getattr(sample, "encoded_dpcm_bytes", None)
    if callable(enc):
        try:
            b = enc()
            if isinstance(b, (bytes, bytearray)):
                return len(b)
        except Exception:
            pass
    return _sample_byte_size(sample)


def _sample_byte_size(sample: Any) -> int:
    raw_b = getattr(sample, "raw_bytes", None)
    if callable(raw_b):
        try:
            b = raw_b()
            if isinstance(b, (bytes, bytearray)):
                return len(b)
        except Exception:
            pass
    for attr in ("_raw_dpcm", "pcm_u8", "raw_data", "raw_payload"):
        v = getattr(sample, attr, None)
        if isinstance(v, (bytes, bytearray)):
            return len(v)
    pending = getattr(sample, "_pending", None)
    if pending is not None and len(pending) >= 1 and isinstance(pending[0], (bytes, bytearray)):
        return len(pending[0])
    try:
        n_frames = len(sample)
        depth = int(getattr(sample, "depth", 8) or 8)
        return max(0, (n_frames * depth + 7) // 8)
    except Exception:
        return 0


def _parse_semitone_safe(note: str) -> int | None:
    if not note or note in _NON_TRIGGER or note.startswith("^"):
        return None
    try:
        return note_to_semitone(note)
    except ValueError:
        return None


def _nes_2a03_channel_kind(song: Song, sub_idx: int, ch: int) -> str | None:
    """Return ``'pulse'``, ``'triangle'``, ``'noise'``, ``'dpcm'``, or ``None`` for stock NES 2A03 channels."""
    if song.FORMAT_NAME == "ftm":
        sub = song.subsongs[sub_idx]
        ch_names = getattr(sub, "channel_names", None)
        if ch_names and 0 <= ch < len(ch_names):
            name_l = str(ch_names[ch]).lower()
            if any(exp in name_l for exp in ("vrc6", "vrc7", "fds", "mmc5", "n163", "s5b")):
                return None
            if "pulse" in name_l:
                return "pulse"
            if "triangle" in name_l:
                return "triangle"
            if "noise" in name_l:
                return "noise"
            if "dpcm" in name_l:
                return "dpcm"
            return None
        return ("pulse", "pulse", "triangle", "noise", "dpcm")[ch] if 0 <= ch <= 4 else None
    if song.FORMAT_NAME == "fur":
        info = _fur_chip_at_channel(song, ch)
        if info is not None and info[0] in FUR_NES_BASE_CHIP_IDS and 0 <= info[1] <= 4:
            return ("pulse", "pulse", "triangle", "noise", "dpcm")[info[1]]
        return None
    if song.FORMAT_NAME == "dmf":
        return ("pulse", "pulse", "triangle", "noise", "dpcm")[ch] if 0 <= ch <= 4 else None
    return None


# Furnace/DMF 2-char effects whose semantics align with 1-char FTM NES effects.
# Explicitly excludes `0C` (Furnace Note Retrigger != FTM `Cxx` Halt; Furnace Halt is `FF`).
_FUR_TO_FTM_EFFECT_MAP: dict[str, str] = {
    "00": "0",
    "01": "1",
    "02": "2",
    "03": "3",
    "04": "4",
    "07": "7",
    "0A": "A",
    "0B": "B",
    "0D": "D",
    "0F": "F",
    "FF": "C",
}


def _normalize_nes_effect_code(song: Song, raw_code: str) -> str:
    """Normalize Furnace/DMF 2-char standard effects to 1-char NES equivalents without mis-mapping ``0C``."""
    code_u = raw_code.upper()
    if song.FORMAT_NAME in ("fur", "dmf"):
        return _FUR_TO_FTM_EFFECT_MAP.get(code_u, code_u)
    return code_u


# Furnace/DMF 2-char effects whose semantics align with 1-char hUGEDriver effects.
# Explicitly excludes `07` (Tremolo != Note Delay), `09` (Groove != Wave index),
# and `0C` (Note Retrigger != NR32 volume). Note that `0B` and `0D` are 0-based
# in Furnace/DMF (vs 1-based in hUGEDriver) and `0A00` is stop-volume-slide.
_FUR_TO_HUGE_EFFECT_MAP: dict[str, str] = {
    "00": "0",
    "01": "1",
    "02": "2",
    "03": "3",
    "04": "4",
    "08": "8",
    "0A": "A",
    "0B": "B",
    "0D": "D",
    "0F": "F",
}


def _normalize_gb_effect_code(song: Song, raw_code: str) -> str:
    """Normalize Furnace/DMF 2-char effects to semantically matching 1-char hUGEDriver equivalents."""
    code_u = raw_code.upper()
    if song.FORMAT_NAME in ("fur", "dmf"):
        return _FUR_TO_HUGE_EFFECT_MAP.get(code_u, code_u)
    return code_u


def _incompatible_diag(target: str, song: Song, expected: str) -> list[LintDiagnostic]:
    return [
        LintDiagnostic(
            severity="error",
            code="DRV000",
            target=target,
            message=(
                f"Target '{target}' expects {expected}, but this song is "
                f"format='{song.FORMAT_NAME}' (system={song.system!r})."
            ),
            suggestion=f"Run with --target general or choose a target matching '{song.FORMAT_NAME}'.",
        )
    ]


