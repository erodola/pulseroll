"""Pure-Python hardware and sound-driver constraint linter for pulseroll songs.

Provides pluggable rule profiles for real-world chiptune hardware and homebrew
sound drivers:

- ``general`` — universal structural hygiene (all 13 formats)
- ``famitone2`` — Shiru's FamiTone2 NES driver (``text2data`` parity)
- ``ggsound`` — Gradual Games Sound Engine / NESmaker (``ft_txt_to_asm.py`` parity)
- ``famistudio`` — FamiStudio Sound Engine (NES)
- ``nes_hardware`` — NES 2A03 / DPCM hardware constraints
- ``hugedriver`` — SuperDisk's hUGEDriver / GB Studio (Game Boy)
- ``lsdj_sram`` — Little Sound DJ 128 KiB SRAM / flashcart budgets
- ``dmg_hardware`` — Game Boy DMG hardware limits
- ``ym2612_psg`` — Mega Drive / Genesis YM2612 + SN76489 constraints
- ``gt2_standard`` — GoatTracker 2 C64 playroutine (``gt2reloc`` parity)
- ``sid_hardware`` — Commodore 64 MOS 6581 / 8580 SID constraints
- ``arkos_psg`` — Arkos Tracker / AY-3-8912 / YM2149F multi-PSG budgets

Custom profiles can be registered at runtime via :func:`register_lint_target`.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from ._validation import NON_TRIGGER_SPECIAL_NOTES, note_to_semitone, validate_bool, validate_int
from .analysis import find_unreachable_orders, get_loop_info
from .types import Cell, Track

if TYPE_CHECKING:
    from .song import Song

__all__ = [
    "LintDiagnostic",
    "LintLocation",
    "LintReport",
    "LintSeverity",
    "LintTargetInfo",
    "check_driver",
    "lint_song",
    "list_lint_targets",
    "register_lint_target",
]

LintSeverity = Literal["error", "warning", "info"]

_SEVERITY_RANK: dict[str, int] = {"error": 0, "warning": 1, "info": 2}
_NON_TRIGGER = frozenset({""}) | NON_TRIGGER_SPECIAL_NOTES

# Furnace chip IDs (verified against pulseroll.formats.furnace.chips.CHIP_TABLE)
_FUR_CHIP_SN76489 = 0x03
_FUR_CHIP_GB = 0x04
_FUR_CHIP_NES = 0x06
_FUR_CHIP_C64_8580 = 0x07
_FUR_CHIP_C64_6581 = 0x47
_FUR_CHIP_AY8910 = 0x80
_FUR_CHIP_YM2612 = 0x83
_FUR_CHIP_VRC6 = 0x88
_FUR_CHIP_FDS = 0x8A
_FUR_CHIP_MMC5 = 0x8B
_FUR_CHIP_N163 = 0x8C
_FUR_CHIP_AY8930 = 0x9A
_FUR_CHIP_VRC7 = 0x9D
_FUR_CHIP_YM2612_EXT = 0xA0
_FUR_CHIP_YM2612_DUALPCM_EXT = 0xBD  # 11 ch
_FUR_CHIP_YM2612_DUALPCM = 0xBE      # 7 ch
_FUR_CHIP_YM2612_CSM = 0xC1          # 10 ch
_FUR_CHIP_YM2612_XGM = 0xDD          # 9 ch
_FUR_CHIP_YM2612_XGM_EXT = 0xDF      # 13 ch
_FUR_CHIP_C64_PCM = 0xE2             # 4 ch (3 SID + 1 PCM)
_FUR_CHIP_SID2 = 0xF0                # 3 ch
_FUR_CHIP_5E01 = 0xF1                # 5 ch (NES clone)
_FUR_CHIP_SID3 = 0xF5                # 7 ch

_FUR_NES_BASE_CHIP_IDS = frozenset({_FUR_CHIP_NES, _FUR_CHIP_5E01})
_FUR_NES_CHIP_IDS = frozenset({
    _FUR_CHIP_NES,
    _FUR_CHIP_5E01,
    _FUR_CHIP_VRC6,
    _FUR_CHIP_FDS,
    _FUR_CHIP_MMC5,
    _FUR_CHIP_N163,
    _FUR_CHIP_VRC7,
})
_FUR_YM2612_CHIP_IDS = frozenset({
    _FUR_CHIP_YM2612,
    _FUR_CHIP_YM2612_EXT,
    _FUR_CHIP_YM2612_DUALPCM,
    _FUR_CHIP_YM2612_DUALPCM_EXT,
    _FUR_CHIP_YM2612_CSM,
    _FUR_CHIP_YM2612_XGM,
    _FUR_CHIP_YM2612_XGM_EXT,
})
_FUR_YM2612_EXT_CHIP_IDS = frozenset({
    _FUR_CHIP_YM2612_EXT,
    _FUR_CHIP_YM2612_DUALPCM_EXT,
    _FUR_CHIP_YM2612_CSM,
    _FUR_CHIP_YM2612_XGM_EXT,
})
_FUR_SID_CHIP_IDS = frozenset({
    _FUR_CHIP_C64_8580,
    _FUR_CHIP_C64_6581,
    _FUR_CHIP_C64_PCM,
    _FUR_CHIP_SID2,
    _FUR_CHIP_SID3,
})
_FUR_PSG_CHIP_IDS = frozenset({_FUR_CHIP_AY8910, _FUR_CHIP_AY8930})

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

# DefleMask system IDs (see pulseroll.formats.dmf.systems)
_DMF_SYS_GENESIS = 0x02
_DMF_SYS_GENESIS_EXT = 0x42
_DMF_SYS_GB = 0x04
_DMF_SYS_NES = 0x06
_DMF_SYS_NES_VRC7 = 0x46
_DMF_SYS_NES_FDS = 0x86
_DMF_SYS_C64_8580 = 0x07
_DMF_SYS_C64_6581 = 0x47
_DMF_SYS_MSX2 = 0x0A


@dataclass(frozen=True, slots=True)
class LintLocation:
    """Structured location pointer for a :class:`LintDiagnostic`."""

    subsong: int | None = None
    order_idx: int | None = None
    row: int | None = None
    channel: int | None = None
    instrument: int | None = None
    sample: int | None = None
    track_id: int | None = None
    section: str | None = None

    def format(self) -> str:
        """Render a compact human-readable location string."""
        parts: list[str] = []
        if self.section:
            parts.append(self.section)
        if self.subsong is not None:
            parts.append(f"sub={self.subsong}")
        if self.order_idx is not None:
            parts.append(f"order={self.order_idx}")
        if self.row is not None:
            parts.append(f"row={self.row}")
        if self.channel is not None:
            parts.append(f"ch={self.channel}")
        if self.track_id is not None:
            parts.append(f"track={self.track_id}")
        if self.instrument is not None:
            parts.append(f"inst={self.instrument}")
        if self.sample is not None:
            parts.append(f"sample={self.sample}")
        return " ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        """Serialize non-None location coordinates to a JSON-friendly dictionary."""
        out: dict[str, Any] = {}
        if self.section is not None:
            out["section"] = self.section
        if self.subsong is not None:
            out["subsong"] = self.subsong
        if self.order_idx is not None:
            out["order_idx"] = self.order_idx
        if self.row is not None:
            out["row"] = self.row
        if self.channel is not None:
            out["channel"] = self.channel
        if self.track_id is not None:
            out["track_id"] = self.track_id
        if self.instrument is not None:
            out["instrument"] = self.instrument
        if self.sample is not None:
            out["sample"] = self.sample
        return out


@dataclass(frozen=True, slots=True)
class LintDiagnostic:
    """One deterministic finding emitted by :func:`lint_song`."""

    severity: LintSeverity
    code: str
    target: str
    message: str
    location: LintLocation | None = None
    suggestion: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert this diagnostic to a JSON-compatible dictionary."""
        return {
            "severity": self.severity,
            "code": self.code,
            "target": self.target,
            "message": self.message,
            "location": self.location.to_dict() if self.location is not None else None,
            "suggestion": self.suggestion,
        }

    def format_line(self) -> str:
        """Render a concise single-line text representation."""
        loc = f" [{self.location.format()}]" if self.location is not None and self.location.format() else ""
        base = f"{self.severity.upper():<7} {self.code} ({self.target}){loc}: {self.message}"
        if self.suggestion:
            return f"{base}\n        suggestion: {self.suggestion}"
        return base


@dataclass(frozen=True, slots=True)
class LintReport:
    """Aggregated lint result returned by :func:`lint_song` and :func:`check_driver`."""

    targets: tuple[str, ...]
    format: str
    diagnostics: tuple[LintDiagnostic, ...]
    truncated: bool = False

    @property
    def target(self) -> str:
        """Primary target name (comma-joined when multiple targets were evaluated)."""
        return ",".join(self.targets)

    @property
    def errors(self) -> tuple[LintDiagnostic, ...]:
        """Diagnostics with ``severity == 'error'``."""
        return tuple(d for d in self.diagnostics if d.severity == "error")

    @property
    def warnings(self) -> tuple[LintDiagnostic, ...]:
        """Diagnostics with ``severity == 'warning'``."""
        return tuple(d for d in self.diagnostics if d.severity == "warning")

    @property
    def infos(self) -> tuple[LintDiagnostic, ...]:
        """Diagnostics with ``severity == 'info'``."""
        return tuple(d for d in self.diagnostics if d.severity == "info")

    @property
    def ok(self) -> bool:
        """``True`` when no ``error`` diagnostics were emitted."""
        return not any(d.severity == "error" for d in self.diagnostics)

    @property
    def has_warnings(self) -> bool:
        """``True`` when at least one ``warning`` diagnostic was emitted."""
        return any(d.severity == "warning" for d in self.diagnostics)

    def to_dict(self) -> dict[str, Any]:
        """Serialize this report to a JSON-compatible dictionary."""
        return {
            "target": self.target,
            "targets": list(self.targets),
            "format": self.format,
            "ok": self.ok,
            "summary": {
                "errors": len(self.errors),
                "warnings": len(self.warnings),
                "info": len(self.infos),
                "total": len(self.diagnostics),
                "truncated": self.truncated,
            },
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        """Serialize this report as UTF-8 JSON text."""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False, allow_nan=False)

    def format_text(self) -> str:
        """Format this report as readable multi-line terminal output."""
        lines: list[str] = []
        if not self.diagnostics:
            lines.append(f"OK ({self.target}): 0 errors, 0 warnings, 0 info.")
            return "\n".join(lines)
        for diag in self.diagnostics:
            lines.append(diag.format_line())
        suffix = " (truncated)" if self.truncated else ""
        status = "OK" if self.ok else "FAILED"
        lines.append(
            f"{status} ({self.target}): {len(self.errors)} error(s), "
            f"{len(self.warnings)} warning(s), {len(self.infos)} info{suffix}."
        )
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.format_text()


@dataclass(frozen=True, slots=True)
class LintTargetInfo:
    """Metadata describing a registered lint target profile."""

    name: str
    description: str
    applicable_formats: tuple[str, ...] = ()


LintCheckFn = Callable[["Song", Sequence[int]], list[LintDiagnostic]]


@dataclass(frozen=True, slots=True)
class _TargetSpec:
    info: LintTargetInfo
    check: LintCheckFn


_REGISTRY: dict[str, _TargetSpec] = {}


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
        return any(int(getattr(c, "chip_id", 0)) in _FUR_NES_CHIP_IDS for c in _fur_chips(song))
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) in (_DMF_SYS_NES, _DMF_SYS_NES_VRC7, _DMF_SYS_NES_FDS)
    return False


def _is_gb_song(song: Song) -> bool:
    if song.FORMAT_NAME in ("uge", "lsdj"):
        return True
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) == _FUR_CHIP_GB for c in _fur_chips(song))
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) == _DMF_SYS_GB
    return False


def _is_md_song(song: Song) -> bool:
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) in (_DMF_SYS_GENESIS, _DMF_SYS_GENESIS_EXT)
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) in _FUR_YM2612_CHIP_IDS for c in _fur_chips(song))
    return False


def _is_sid_song(song: Song) -> bool:
    if song.FORMAT_NAME == "goattracker":
        return True
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) in _FUR_SID_CHIP_IDS for c in _fur_chips(song))
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) in (_DMF_SYS_C64_8580, _DMF_SYS_C64_6581)
    return False


def _is_psg_song(song: Song) -> bool:
    if song.FORMAT_NAME in ("arkos", "vt2"):
        return True
    if song.FORMAT_NAME == "fur":
        return any(int(getattr(c, "chip_id", 0)) in _FUR_PSG_CHIP_IDS for c in _fur_chips(song))
    if song.FORMAT_NAME == "dmf":
        return int(getattr(song, "system_id", 0)) == _DMF_SYS_MSX2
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
        if info is not None and info[0] in _FUR_NES_BASE_CHIP_IDS and 0 <= info[1] <= 4:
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


# ---------------------------------------------------------------------------
# 1. Universal Structural Hygiene (`general`)
# ---------------------------------------------------------------------------


def _is_nonempty_fixed_slot_instrument(song: Song, inst: Any, slot: int) -> bool:
    """Return True if an instrument in a fixed-slot format carries user-authored content."""
    fmt = song.FORMAT_NAME
    if fmt == "arkos":
        return slot != 0
    if fmt == "uge":
        if getattr(inst, "name", ""):
            return True
        if getattr(inst, "subpattern_enabled", False):
            return True
        if getattr(inst, "initial_volume", 0) not in (0, 15):
            return True
        if getattr(inst, "length_enabled", False):
            return True
        return False
    if fmt == "lsdj":
        name = getattr(inst, "name", "")
        return isinstance(name, str) and bool(name.strip())
    if fmt == "goattracker":
        name = getattr(inst, "name", "")
        return bool(
            (isinstance(name, str) and name.strip())
            or getattr(inst, "ad", 0)
            or getattr(inst, "sr", 0)
            or getattr(inst, "wave_ptr", 0)
            or getattr(inst, "pulse_ptr", 0)
            or getattr(inst, "filter_ptr", 0)
        )
    if fmt == "vt2":
        lines: Sequence[Any] = getattr(inst, "lines", ())
        if len(lines) > 1 or getattr(inst, "loop", 0) != 0:
            return True
        if len(lines) == 1:
            ln = lines[0]
            return bool(
                getattr(ln, "tone", False)
                or getattr(ln, "noise", False)
                or getattr(ln, "envelope", False)
                or getattr(ln, "volume", 0)
                or getattr(ln, "tone_shift", 0)
                or getattr(ln, "noise_or_env_shift", 0)
                or getattr(ln, "volume_slide", 0)
            )
        return False
    if fmt == "a2m":
        name = getattr(inst, "name", "")
        if isinstance(name, str) and name.strip():
            return True
        if (
            getattr(inst, "perc_voice", 0)
            or getattr(inst, "panning", 0)
            or getattr(inst, "fine_tune", 0)
            or getattr(inst, "fmreg_table", None) is not None
            or getattr(inst, "second_voice", None) is not None
        ):
            return True
        fm_data = getattr(inst, "fm_data", None)
        if fm_data is not None:
            to_b = getattr(fm_data, "to_bytes", None)
            if callable(to_b):
                try:
                    raw = to_b()
                    if isinstance(raw, (bytes, bytearray)):
                        return any(raw)
                except Exception:
                    pass
        return False
    return True


def _collect_referenced_samples(song: Song) -> tuple[set[int], bool]:
    """Collect 0-based sample slots referenced across instruments for GEN004.

    Returns ``(used_slots, has_opaque_legacy_instruments)``.
    """
    used: set[int] = set()
    has_opaque_legacy = False
    fmt = song.FORMAT_NAME
    for inst in song.instruments:
        # Legacy pre-INS2 Furnace instruments preserve opaque raw bytes
        if fmt == "fur" and getattr(inst, "legacy_raw", None) is not None:
            has_opaque_legacy = True
            continue

        # FTM 2A03 DPCM keymap: note -> (sample_idx_1based, pitch_and_loop, delta)
        dpcm_km = getattr(inst, "dpcm_keymap", None)
        if isinstance(dpcm_km, dict):
            for entry in dpcm_km.values():
                if isinstance(entry, tuple) and len(entry) >= 1 and isinstance(entry[0], int) and entry[0] > 0:
                    used.add(entry[0] - 1)

        # Furnace SampleMapFeature (`inst.sample_map`) & omitted-SM implicit sample 0
        if fmt == "fur":
            sm = getattr(inst, "sample_map", None)
            if sm is not None:
                init_s = getattr(sm, "init_sample", 0xFFFF)
                if isinstance(init_s, int) and 0 <= init_s < 0xFFFF:
                    used.add(init_s)
                smap = getattr(sm, "sample_map", None)
                if isinstance(smap, list):
                    for item in smap:
                        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], int) and 0 <= item[1] < 0xFFFF:
                            used.add(item[1])
                elif isinstance(smap, dict):
                    for item in smap.values():
                        if isinstance(item, int) and 0 <= item < 0xFFFF:
                            used.add(item)
            else:
                # Furnace INS2 elides the SM block when a sample-based instrument uses init_sample == 0
                inst_type = int(getattr(inst, "type", -1))
                if inst_type in _FUR_SAMPLE_INST_TYPES and song.samples:
                    used.add(0)

            # Furnace sample macros (macro code 10)
            macros = getattr(inst, "macros", None)
            if isinstance(macros, list):
                for mac in macros:
                    if getattr(mac, "code", None) == 10:
                        for v in getattr(mac, "data", ()):
                            if isinstance(v, int) and 0 <= v < 0xFFFF:
                                used.add(v)

        # BambooTracker ADPCM (inst_type == 2) & Drumkit (inst_type == 3)
        if fmt == "btm":
            itype = getattr(inst, "inst_type", None)
            if itype == 2:  # BTM_INST_ADPCM
                si = getattr(inst, "adpcm_sample_idx", -1)
                if isinstance(si, int) and si >= 0:
                    used.add(si)
            elif itype == 3:  # BTM_INST_DRUMKIT
                for entry in getattr(inst, "drumkit", ()):
                    si = getattr(entry, "sample_idx", -1)
                    if isinstance(si, int) and si >= 0:
                        used.add(si)

        # Generic fallback attribute
        si_direct = getattr(inst, "sample_index", None)
        if isinstance(si_direct, int) and si_direct >= 0:
            used.add(si_direct)

    # Furnace ZX Beeper (0x9F) triggers samples directly via pattern 17xx effects
    if fmt == "fur":
        zx_chans: set[int] = set()
        offset = 0
        for chip in _fur_chips(song):
            ch_count = int(getattr(chip, "channels", 0) or 0)
            if int(getattr(chip, "chip_id", 0)) == 0x9F:
                zx_chans.update(range(offset, offset + ch_count))
            offset += ch_count
        if zx_chans:
            for s_idx in range(len(song.subsongs)):
                for _o, _r, ch, _tid, cell in _iter_order_cells(song, s_idx):
                    if ch not in zx_chans:
                        continue
                    for fx in cell.effects:
                        if fx is not None and fx.code.upper() == "17" and fx.param is not None:
                            used.add(int(fx.param))

    return used, has_opaque_legacy


def _check_general(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    diags: list[LintDiagnostic] = []

    # GEN008: Load warnings
    for warn in song.load_warnings:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="GEN008",
                target="general",
                message=f"Loader warning: {warn}",
                location=LintLocation(section="loader"),
            )
        )

    valid_inst_slots: set[int] | None = None
    if song.FORMAT_NAME == "uge":
        valid_inst_slots = set(range(15))
    elif song.FORMAT_NAME == "lsdj":
        valid_inst_slots = set(range(64))
    elif song.FORMAT_NAME == "arkos":
        valid_inst_slots = set(range(len(song.instruments)))
    elif song.instruments:
        valid_inst_slots = {song._instrument_slot(i, inst) for i, inst in enumerate(song.instruments)}

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        n_ord = song._effective_n_orders(sub)

        if n_ord == 0:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="GEN007",
                    target="general",
                    message=f"Subsong {sub_idx} has 0 playable orders.",
                    location=LintLocation(subsong=sub_idx),
                )
            )
            continue

        if any(s <= 0 for s in sub.speeds):
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="GEN006",
                    target="general",
                    message=f"Subsong {sub_idx} has a non-positive initial speed ({list(sub.speeds)}).",
                    location=LintLocation(subsong=sub_idx),
                    suggestion="Set all initial subsong speeds to >= 1 tick per row.",
                )
            )
        if not math.isfinite(sub.tick_hz) or sub.tick_hz <= 0.0:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="GEN006",
                    target="general",
                    message=f"Subsong {sub_idx} has invalid tick rate ({sub.tick_hz!r} Hz).",
                    location=LintLocation(subsong=sub_idx),
                )
            )

        loop_info = get_loop_info(song, subsong=sub_idx)
        if loop_info.visited_rows >= 250_000:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="GEN006",
                    target="general",
                    message=(
                        "Playback simulation reached the 250,000-row safety bound without "
                        "reaching a steady-state loop or song end."
                    ),
                    location=LintLocation(subsong=sub_idx),
                    suggestion="Inspect pattern jumps, order loops, or asynchronous channel lengths.",
                )
            )

        unreachable = find_unreachable_orders(song, subsong=sub_idx)
        for span in unreachable:
            note_hint = " (contains note triggers)" if span.has_notes else ""
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="GEN001",
                    target="general",
                    message=(
                        f"Unreachable order span {span.start_order}..{span.end_order} "
                        f"({len(span.orders)} order(s)){note_hint}."
                    ),
                    location=LintLocation(subsong=sub_idx, order_idx=span.start_order),
                    suggestion="Remove dead orders or verify jump/halt commands before this span.",
                )
            )

        unused_tracks = 0
        if sub.shared_track_pool:
            pool = sub.tracks[0]
            referenced: set[int] = set()
            for s in song.subsongs:
                if s.tracks[0] is pool:
                    for o in range(song._effective_n_orders(s)):
                        for ch in range(s.n_channels):
                            tid = song._channel_order_track(s, o, ch)
                            if tid is not None:
                                referenced.add(tid)
            for tid in pool:
                if tid not in referenced and not song._is_immutable_track(sub, tid):
                    unused_tracks += 1
        else:
            for ch in range(sub.n_channels):
                referenced_ch = {
                    tid
                    for o in range(n_ord)
                    if (tid := song._channel_order_track(sub, o, ch)) is not None
                }
                for tid in sub.tracks[ch]:
                    if tid not in referenced_ch:
                        unused_tracks += 1
        if unused_tracks > 0:
            diags.append(
                LintDiagnostic(
                    severity="info",
                    code="GEN003",
                    target="general",
                    message=f"{unused_tracks} unreferenced track(s)/pattern(s) in subsong {sub_idx}.",
                    location=LintLocation(subsong=sub_idx),
                    suggestion="Call song.remove_unused_tracks() to reclaim file/ROM space.",
                )
            )

        has_any_note = False
        reported_oob_insts: set[tuple[int, int]] = set()
        hold_val = getattr(song, "_HOLD_INSTRUMENT_VALUE", None)
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            if cell.note and cell.note not in _NON_TRIGGER:
                has_any_note = True
            if cell.instrument is not None and cell.instrument != hold_val:
                oob = False
                if valid_inst_slots is not None:
                    if cell.instrument not in valid_inst_slots:
                        oob = True
                elif song.FORMAT_NAME not in ("ahx", "hvl", "vt2"):
                    if cell.instrument < 0 or (song.MAX_INSTRUMENTS is not None and cell.instrument >= song.MAX_INSTRUMENTS):
                        oob = True
                if oob and (ch, cell.instrument) not in reported_oob_insts:
                    reported_oob_insts.add((ch, cell.instrument))
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="GEN005",
                            target="general",
                            message=f"Instrument reference {cell.instrument} does not match any defined instrument slot.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch, instrument=cell.instrument),
                            suggestion="Define the referenced instrument slot or remap cells to an existing instrument.",
                        )
                    )
        if not has_any_note:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="GEN007",
                    target="general",
                    message=f"Subsong {sub_idx} contains no playable note triggers.",
                    location=LintLocation(subsong=sub_idx),
                )
            )

    # GEN002: Unused instruments
    if song.FORMAT_NAME == "lsdj":
        projects: Sequence[Any] = getattr(song, "_projects", ()) or ()
        for sub_idx in subsongs:
            if sub_idx >= len(projects):
                continue
            proj = projects[sub_idx]
            used_sub = set(song.get_used_instruments(scope="order", order="sorted", subsong=sub_idx))
            unused_sub = [
                i
                for i, inst in enumerate(getattr(proj, "instruments", ()))
                if i not in used_sub and _is_nonempty_fixed_slot_instrument(song, inst, i)
            ]
            if unused_sub:
                preview = ", ".join(str(s) for s in unused_sub[:8])
                if len(unused_sub) > 8:
                    preview += f", ... (+{len(unused_sub) - 8} more)"
                diags.append(
                    LintDiagnostic(
                        severity="info",
                        code="GEN002",
                        target="general",
                        message=f"{len(unused_sub)} unused instrument(s) in subsong {sub_idx}: [{preview}].",
                        location=LintLocation(subsong=sub_idx, section="instruments", instrument=unused_sub[0]),
                        suggestion="Call song.remove_unused_instruments() to prune unused patches.",
                    )
                )
    else:
        used_insts: set[int] = set()
        for all_sub_idx in range(len(song.subsongs)):
            used_insts.update(song.get_used_instruments(scope="order", order="sorted", subsong=all_sub_idx))
        unused_inst_slots: list[int] = []
        if song.FORMAT_NAME == "uge":
            banks = (
                (0, getattr(song, "duty_instruments", ())),
                (15, getattr(song, "wave_instruments", ())),
                (30, getattr(song, "noise_instruments", ())),
            )
            for offset, bank in banks:
                for idx, inst in enumerate(bank):
                    slot = offset + idx
                    if slot not in used_insts and _is_nonempty_fixed_slot_instrument(song, inst, slot):
                        unused_inst_slots.append(slot)
        else:
            for i, inst in enumerate(song.instruments):
                slot = song._instrument_slot(i, inst)
                if slot not in used_insts and _is_nonempty_fixed_slot_instrument(song, inst, slot):
                    unused_inst_slots.append(slot)
        if unused_inst_slots:
            preview = ", ".join(str(s) for s in unused_inst_slots[:8])
            if len(unused_inst_slots) > 8:
                preview += f", ... (+{len(unused_inst_slots) - 8} more)"
            diags.append(
                LintDiagnostic(
                    severity="info",
                    code="GEN002",
                    target="general",
                    message=f"{len(unused_inst_slots)} unused instrument(s): [{preview}].",
                    location=LintLocation(section="instruments", instrument=unused_inst_slots[0]),
                    suggestion="Call song.remove_unused_instruments() to prune unused patches.",
                )
            )

    # GEN004: Unused samples on sample-bearing formats
    if song.samples:
        used_samples, has_opaque_legacy = _collect_referenced_samples(song)
        if not has_opaque_legacy:
            unused_smp = [
                song._sample_slot(i, smp)
                for i, smp in enumerate(song.samples)
                if song._sample_slot(i, smp) not in used_samples
            ]
            if unused_smp and (used_samples or song.FORMAT_NAME in ("ftm", "fur", "btm")):
                diags.append(
                    LintDiagnostic(
                        severity="info",
                        code="GEN004",
                        target="general",
                        message=f"{len(unused_smp)} sample(s) appear unreferenced by instruments.",
                        location=LintLocation(section="samples", sample=unused_smp[0]),
                        suggestion="Remove unused PCM/DPCM samples to save ROM/RAM.",
                    )
                )

    return diags


# ---------------------------------------------------------------------------
# 2. NES Hardware & Drivers (`nes_hardware`, `famitone2`, `ggsound`, `famistudio`)
# ---------------------------------------------------------------------------


def _nes_expansion_summary(song: Song) -> tuple[int, str]:
    """Return ``(expansion_chip_count, human_detail)`` for an NES module."""
    if song.FORMAT_NAME == "ftm":
        exp = int(getattr(song, "expansion", 0) or 0)
        return bin(exp).count("1"), f"expansion mask={exp:#x}"
    if song.FORMAT_NAME == "fur":
        from .formats.furnace.chips import chip_name

        exp_names = [
            chip_name(int(c.chip_id))
            for c in _fur_chips(song)
            if int(c.chip_id) not in _FUR_NES_BASE_CHIP_IDS
        ]
        return len(exp_names), ", ".join(exp_names)
    if song.FORMAT_NAME == "dmf":
        sid = int(getattr(song, "system_id", 0))
        if sid == _DMF_SYS_NES_VRC7:
            return 1, "VRC7"
        if sid == _DMF_SYS_NES_FDS:
            return 1, "FDS"
    return 0, ""


_NES_DPCM_SINGLE_MAX_BYTES = 4081   # NES $4013 register max: 16 * 255 + 1
_NES_DPCM_MAX_START_OFFSET = 16320  # $FFC0 - $C000 (max $4012 start address)
_NES_DPCM_UNBANKED_MAX = 16369      # $C000..$FFF0 respecting 6502 vectors at $FFFA-$FFFF


def _check_nes_dpcm_bank(
    song: Song,
    target: str,
    code_size: str,
    *,
    hard_limit: int = _NES_DPCM_UNBANKED_MAX,
    warn_limit: int = 12288,
    max_samples: int = 63,
    check_unbanked_start_addr: bool = True,
) -> list[LintDiagnostic]:
    diags: list[LintDiagnostic] = []
    # DefleMask stores 8/16-bit PCM wire bytes (not 1-bit DPCM), so skip DMF sample wire checks
    if song.FORMAT_NAME not in ("ftm", "fur"):
        return diags

    dpcm_items: list[tuple[int, Any]] = []
    for i, smp in enumerate(song.samples):
        if song.FORMAT_NAME == "fur":
            # Strictly require depth == 1 (never coerce depth == 0 into 1)
            raw_depth = getattr(smp, "depth", None)
            if raw_depth != 1:
                continue
        dpcm_items.append((song._sample_slot(i, smp), smp))

    if len(dpcm_items) > max_samples:
        diags.append(
            LintDiagnostic(
                severity="error",
                code=code_size,
                target=target,
                message=f"DPCM sample count ({len(dpcm_items)}) exceeds limit of {max_samples}.",
                location=LintLocation(section="samples"),
            )
        )

    offset = 0
    for idx, (slot, smp) in enumerate(dpcm_items):
        sz = _dpcm_sample_bytes(smp)
        if sz <= 0:
            continue
        # Align start address of each subsequent sample to 64-byte $4012 boundary (no trailing padding after final sample)
        if idx > 0 and offset % 64 != 0:
            offset = ((offset + 63) // 64) * 64
        if check_unbanked_start_addr and offset > _NES_DPCM_MAX_START_OFFSET:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code=code_size,
                    target=target,
                    message=(
                        f"DPCM sample {slot} start offset ({offset} bytes) exceeds NES $4012 "
                        f"maximum start address $FFC0 ({_NES_DPCM_MAX_START_OFFSET} bytes)."
                    ),
                    location=LintLocation(section="samples", sample=slot),
                )
            )
        if sz > _NES_DPCM_SINGLE_MAX_BYTES:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code=code_size,
                    target=target,
                    message=(
                        f"DPCM sample {slot} ({sz} bytes) exceeds NES $4013 hardware single-sample "
                        f"maximum of {_NES_DPCM_SINGLE_MAX_BYTES} bytes (16 * 255 + 1)."
                    ),
                    location=LintLocation(section="samples", sample=slot),
                    suggestion="Trim or split the DPCM sample into <= 4,081-byte chunks.",
                )
            )
        elif (sz - 1) % 16 != 0:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code=code_size,
                    target=target,
                    message=f"DPCM sample {slot} length ({sz} bytes) is not 16*n + 1.",
                    location=LintLocation(section="samples", sample=slot),
                    suggestion="Pad DPCM samples to (16 * n + 1) bytes for exact NES DMC register length.",
                )
            )
        offset += sz

    if offset > hard_limit:
        diags.append(
            LintDiagnostic(
                severity="error",
                code=code_size,
                target=target,
                message=(
                    f"Aligned DPCM sample bank ({offset} bytes) exceeds the "
                    f"{hard_limit}-byte NES unbanked DPCM window ($C000-$FFF0)."
                ),
                location=LintLocation(section="samples"),
                suggestion="Shorten or downsample DPCM samples, or use bankswitched DPCM.",
            )
        )
    elif offset > warn_limit:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code=code_size,
                target=target,
                message=f"Aligned DPCM sample bank uses {offset}/{hard_limit} bytes ({offset * 100 // hard_limit}%).",
                location=LintLocation(section="samples"),
            )
        )
    return diags


def _check_nes_hardware(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("nes_hardware", song, "an NES / 2A03 module (.ftm/.0cc/.dnm, Furnace NES, or DMF NES)")
    diags: list[LintDiagnostic] = []

    exp_count, exp_detail = _nes_expansion_summary(song)
    if exp_count > 0:
        diags.append(
            LintDiagnostic(
                severity="info",
                code="NES001",
                target="nes_hardware",
                message=f"Module uses expansion audio hardware ({exp_detail}); requires expansion-capable cartridge/Famicom.",
                location=LintLocation(section="header"),
            )
        )

    diags.extend(_check_nes_dpcm_bank(song, "nes_hardware", "NES002"))

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if abs(sub.tick_hz - 60.0) > 1.5 and abs(sub.tick_hz - 50.0) > 1.5 and song.FORMAT_NAME == "ftm":
            engine_spd = int(getattr(song, "engine_speed", 0) or 0)
            if engine_spd not in (0, 50, 60):
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="NES003",
                        target="nes_hardware",
                        message=f"Custom engine rate ({engine_spd} Hz) requires custom NES IRQ timing beyond NMI VBlank.",
                        location=LintLocation(subsong=sub_idx),
                    )
                )
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            kind = _nes_2a03_channel_kind(song, sub_idx, ch)
            if kind not in ("pulse", "triangle"):
                continue
            semi = _parse_semitone_safe(cell.note)
            if semi is None:
                continue
            # NTSC 2A03 11-bit period t <= 2047: in tracker octave notation (A-3 = 440 Hz),
            # A-0 (semi=9) has period 2033 (55.0 Hz Pulse / 27.5 Hz Triangle); G#0 (2154) overflows.
            if semi < 9 or semi > 95:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="NES004",
                        target="nes_hardware",
                        message=f"Note {cell.note} on 2A03 {kind} is outside stock 11-bit period range (A-0..B-7).",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                    )
                )
    return diags


_FAMITONE2_ALLOWED_EFFECTS = frozenset({"B", "D", "F"})


def _check_famitone2(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("famitone2", song, "an NES 2A03 module (.ftm/.0cc/.dnm, Furnace NES, or DMF NES)")
    diags: list[LintDiagnostic] = []

    exp_count, exp_detail = _nes_expansion_summary(song)
    if exp_count > 0:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FT2001",
                target="famitone2",
                message=f"FamiTone2 supports stock 2A03 only; expansion audio ({exp_detail}) is not supported.",
                location=LintLocation(section="header"),
                suggestion="Remove expansion chips or switch to FamiStudio Sound Engine.",
            )
        )

    if len(song.subsongs) > 17:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FT2007",
                target="famitone2",
                message=f"Subsong count ({len(song.subsongs)}) exceeds FamiTone2 text2data limit of 17 (MAX_SUB_SONGS = 17).",
                location=LintLocation(section="header"),
            )
        )

    if len(song.instruments) > 64:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FT2006",
                target="famitone2",
                message=f"Instrument count ({len(song.instruments)}) exceeds FamiTone2 limit of 64.",
                location=LintLocation(section="instruments"),
            )
        )

    diags.extend(_check_nes_dpcm_bank(song, "famitone2", "FT2006"))

    if song.FORMAT_NAME == "ftm":
        for inst in song.instruments:
            inst_idx = int(getattr(inst, "index", 0))
            dpcm_km = getattr(inst, "dpcm_keymap", {}) or {}
            seqs = getattr(inst, "sequences", ())
            has_vol_env = bool(seqs and len(seqs) >= 1 and seqs[0][0])
            # text2data.cpp:969-973: melodic/noise instruments must have a volume envelope
            if not has_vol_env and not dpcm_km:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="FT2006",
                        target="famitone2",
                        message=f"Instrument {inst_idx} ({getattr(inst, 'name', '')!r}) has no volume envelope (required by FamiTone2 text2data).",
                        location=LintLocation(section="instruments", instrument=inst_idx),
                        suggestion="Attach a volume sequence (seq_type=0) to every melodic/noise instrument.",
                    )
                )
            # text2data.cpp:1008,1018: KEYDPCM must be in C-1..D-6 (12..74) and on instrument 0
            if dpcm_km:
                if inst_idx > 0:
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="FT2006",
                            target="famitone2",
                            message=f"Instrument {inst_idx} defines DPCM keymap entries; FamiTone2 text2data only reads KEYDPCM from instrument 0.",
                            location=LintLocation(section="instruments", instrument=inst_idx),
                        )
                    )
                for note_idx in sorted(dpcm_km):
                    if note_idx < 12 or note_idx > 74:
                        diags.append(
                            LintDiagnostic(
                                severity="error",
                                code="FT2004",
                                target="famitone2",
                                message=f"KEYDPCM note index {note_idx} on instrument {inst_idx} is outside FamiTone2 range C-1..D-6 (12..74).",
                                location=LintLocation(section="instruments", instrument=inst_idx),
                            )
                        )

        for seq in getattr(song, "sequences", ()):
            if getattr(seq, "release", -1) >= 0:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="FT2006",
                        target="famitone2",
                        message=f"FTM sequence type={seq.seq_type} idx={seq.index} uses a release point, which FamiTone2 ignores.",
                        location=LintLocation(section="sequences"),
                    )
                )
            if getattr(seq, "seq_type", 0) == 3 and getattr(seq, "data", []):
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="FT2006",
                        target="famitone2",
                        message=f"Hi-Pitch sequence idx={seq.index} is not supported by FamiTone2.",
                        location=LintLocation(section="sequences"),
                    )
                )
            if getattr(seq, "seq_type", 0) == 4 and len(set(getattr(seq, "data", ()))) > 1:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="FT2006",
                        target="famitone2",
                        message=f"Duty sequence idx={seq.index} has multiple steps; FamiTone2 only uses step 0.",
                        location=LintLocation(section="sequences"),
                    )
                )

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if sub.n_rows > 256:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="FT2007",
                    target="famitone2",
                    message=f"Subsong {sub_idx} pattern length ({sub.n_rows} rows) exceeds FamiTone2 MAX_ROWS (256).",
                    location=LintLocation(subsong=sub_idx),
                )
            )

        vol_reported = 0
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            if cell.volume is not None and vol_reported < 16:
                vol_reported += 1
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="FT2002",
                        target="famitone2",
                        message=f"Volume column ({cell.volume:X}) is ignored by FamiTone2.",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Express volume changes via instrument volume envelopes instead.",
                    )
                )
            if cell.note == "release":
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="FT2003",
                        target="famitone2",
                        message="Note release ('===') is rejected by FamiTone2 text2data.",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Replace with note cut ('---') or envelope fade.",
                    )
                )
            kind = _nes_2a03_channel_kind(song, sub_idx, ch)
            # text2data.cpp:1251,1273: Pulse, Triangle, AND DPCM notes must lie in C-1..D-6 (12..74)
            if kind in ("pulse", "triangle", "dpcm"):
                semi = _parse_semitone_safe(cell.note)
                if semi is not None and (semi < 12 or semi > 74):
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2004",
                            target="famitone2",
                            message=f"Note {cell.note} on {kind} is outside FamiTone2 supported range C-1..D-6.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Transpose note into C-1..D-6.",
                        )
                    )
            for col_idx, fx in enumerate(cell.effects):
                if fx is None:
                    continue
                if col_idx >= 1:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2005",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' in extra column {col_idx} exceeds FamiTone2's 1-effect-column limit.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
                code_u = _normalize_nes_effect_code(song, fx.code)
                param = fx.param or 0
                if code_u not in _FAMITONE2_ALLOWED_EFFECTS:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' is not supported by FamiTone2.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Only backward/self Bxx, D00, and F01..F1F are supported by FamiTone2.",
                        )
                    )
                elif code_u == "B" and param > o:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Forward jump '{fx.raw()}' (target order {param} > current order {o}) is rejected by FamiTone2 text2data.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Reorder patterns so Bxx only jumps backward or to the current order.",
                        )
                    )
                elif code_u == "D" and param != 0:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' uses non-zero skip target ({param}); FamiTone2 only supports D00.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Replace with D00.",
                        )
                    )
                elif code_u == "F" and (param == 0 or param >= 0x20):
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' sets tempo or speed 0; FamiTone2 only supports speed F01..F1F.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


# Stock gradualgames/ggsound ft_txt_to_asm.py supports ONLY Bxx (Fxx is silently ignored)
_GGSOUND_ALLOWED_EFFECTS = frozenset({"B"})


def _check_ggsound(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("ggsound", song, "an NES 2A03 module (.ftm/.0cc/.dnm, Furnace NES, or DMF NES)")
    diags: list[LintDiagnostic] = []

    exp_count, exp_detail = _nes_expansion_summary(song)
    if exp_count > 0:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="GGS001",
                target="ggsound",
                message=f"GGSound supports stock NES 2A03 only; expansion audio ({exp_detail}) is not supported.",
                location=LintLocation(section="header"),
            )
        )

    diags.extend(_check_nes_dpcm_bank(song, "ggsound", "GGS004", max_samples=64))

    # ggsound.inc / README: up to 127 user instruments (128 slots total)
    if len(song.instruments) > 127:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="GGS005",
                target="ggsound",
                message=f"Instrument count ({len(song.instruments)}) exceeds GGSound's 127-instrument limit.",
                location=LintLocation(section="instruments"),
            )
        )

    if song.FORMAT_NAME == "ftm":
        # Key by (chip, seq_type, index) so expansion sequences (e.g. N163) never overwrite 2A03 macros
        seq_by_key: dict[tuple[str, int, int], Any] = {
            (str(getattr(s, "chip", "2a03") or "2a03").lower(), int(getattr(s, "seq_type", 0)), int(getattr(s, "index", 0))): s
            for s in getattr(song, "sequences", ())
        }
        for inst in song.instruments:
            if int(getattr(inst, "inst_type", 1)) != 1:
                continue
            inst_idx = int(getattr(inst, "index", 0))
            dpcm_km = getattr(inst, "dpcm_keymap", {}) or {}
            seqs = getattr(inst, "sequences", ())
            has_vol_env = bool(seqs and len(seqs) >= 1 and seqs[0][0])
            if not has_vol_env and not dpcm_km:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS006",
                        target="ggsound",
                        message=f"Instrument {inst_idx} ({getattr(inst, 'name', '')!r}) is missing a mandatory volume envelope for GGSound.",
                        location=LintLocation(section="instruments", instrument=inst_idx),
                        suggestion="Attach a volume sequence (seq_type=0) to every melodic/noise instrument.",
                    )
                )
            # ft_txt_to_asm.py:459-467, 573-616 packs all 4 envelopes (vol, pitch, duty, arp) plus a
            # 5-byte header into a single <= 256-byte compact block. Unattached default_arpeggio has
            # values=[] (1 byte: ENV_STOP), whereas default vol/pitch/duty emit [0, ENV_STOP] (2 bytes).
            compact_bytes = 5
            for seq_type in (0, 2, 4, 1):
                if seqs and len(seqs) > seq_type and seqs[seq_type][0]:
                    seq_obj = seq_by_key.get(("2a03", seq_type, int(seqs[seq_type][1])))
                    if seq_obj is not None:
                        s_data = getattr(seq_obj, "data", ())
                        s_loop = int(getattr(seq_obj, "loop", -1))
                        compact_bytes += len(s_data) + (2 if s_loop >= 0 else 1)
                        continue
                compact_bytes += 1 if seq_type == 1 else 2
            if compact_bytes > 256:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS006",
                        target="ggsound",
                        message=(
                            f"Instrument {inst_idx} ({getattr(inst, 'name', '')!r}) compact envelope block "
                            f"is {compact_bytes} bytes (> 256-byte GGSound ft_txt_to_asm.py limit)."
                        ),
                        location=LintLocation(section="instruments", instrument=inst_idx),
                        suggestion="Shorten the instrument's combined vol/pitch/duty/arp envelopes or split into two instruments.",
                    )
                )
        for seq in getattr(song, "sequences", ()):
            seq_data = getattr(seq, "data", ())
            if getattr(seq, "seq_type", 0) == 3 and seq_data:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS006",
                        target="ggsound",
                        message=f"Hi-Pitch sequence idx={seq.index} crashes GGSound ft_txt_to_asm.py (KeyError: 3).",
                        location=LintLocation(section="sequences"),
                        suggestion="Remove Hi-Pitch macros and use standard Pitch macros (seq_type=2).",
                    )
                )
            if len(seq_data) > 256:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS006",
                        target="ggsound",
                        message=f"FTM sequence type={seq.seq_type} idx={seq.index} length ({len(seq_data)}) exceeds GGSound's 256-byte envelope limit.",
                        location=LintLocation(section="sequences"),
                    )
                )
            if getattr(seq, "release", -1) >= 0:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="GGS006",
                        target="ggsound",
                        message=f"FTM sequence type={seq.seq_type} idx={seq.index} uses a release point unsupported by GGSound.",
                        location=LintLocation(section="sequences"),
                    )
                )

    for sub_idx in subsongs:
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            if cell.volume is not None:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS002",
                        target="ggsound",
                        message=f"Volume column ({cell.volume:X}) is not supported by GGSound.",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Use instrument volume envelopes instead.",
                    )
                )
            if cell.note == "release":
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS003",
                        target="ggsound",
                        message="Note release ('===') emits invalid assembler syntax in GGSound ft_txt_to_asm.py.",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Replace with note cut ('---').",
                    )
                )
            kind = _nes_2a03_channel_kind(song, sub_idx, ch)
            if kind in ("pulse", "triangle"):
                semi = _parse_semitone_safe(cell.note)
                if semi is not None and (semi < 0 or semi > 95):
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="GGS005",
                            target="ggsound",
                            message=f"Note {cell.note} is outside GGSound's 96-note table (C-0..B-7).",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
            for fx in cell.effects:
                if fx is None:
                    continue
                code_u = _normalize_nes_effect_code(song, fx.code)
                if code_u not in _GGSOUND_ALLOWED_EFFECTS:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="GGS003",
                            target="ggsound",
                            message=f"Effect '{fx.raw()}' is not supported by GGSound ft_txt_to_asm.py (only Bxx is supported).",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


# Per official FamiStudio docs: Cxx (Halt) IS supported; 7xy (tremolo), W/X/Y DPCM, and 2A03 Pulse H/I sweep are not
_FAMISTUDIO_WARN_EFFECTS = frozenset({"7", "W", "X", "Y"})


def _check_famistudio(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("famistudio", song, "an NES module (.ftm/.0cc/.dnm, Furnace NES, or DMF NES)")
    diags: list[LintDiagnostic] = []

    exp_count, exp_detail = _nes_expansion_summary(song)
    if exp_count > 1:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FST003",
                target="famistudio",
                message=f"Multiple simultaneous NES expansion chips ({exp_detail}) are not supported by FamiStudio Sound Engine.",
                location=LintLocation(section="header"),
                suggestion="Limit the song to at most one expansion chip.",
            )
        )

    diags.extend(
        _check_nes_dpcm_bank(
            song,
            "famistudio",
            "FST002",
            hard_limit=262_144,
            warn_limit=_NES_DPCM_UNBANKED_MAX,
            max_samples=64,
            check_unbanked_start_addr=False,
        )
    )

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if len(set(sub.speeds)) > 1:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="FST004",
                    target="famistudio",
                    message=f"Subsong {sub_idx} uses multi-step groove speeds ({list(sub.speeds)}); verify FamiStudio groove mode.",
                    location=LintLocation(subsong=sub_idx),
                )
            )
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            ch_kind = _nes_2a03_channel_kind(song, sub_idx, ch)
            for fx in cell.effects:
                if fx is None:
                    continue
                code_u = _normalize_nes_effect_code(song, fx.code)
                if code_u in _FAMISTUDIO_WARN_EFFECTS or (ch_kind == "pulse" and code_u in ("H", "I")):
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="FST001",
                            target="famistudio",
                            message=f"Effect '{fx.raw()}' is not supported by FamiStudio Sound Engine.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


# ---------------------------------------------------------------------------
# 3. Game Boy Targets (`hugedriver`, `lsdj_sram`, `dmg_hardware`)
# ---------------------------------------------------------------------------


_HUGE_VALID_CODES = frozenset("0123456789ABCDEF")


def _check_hugedriver(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_gb_song(song) or song.FORMAT_NAME == "lsdj":
        return _incompatible_diag("hugedriver", song, "a Game Boy module (.uge, Furnace GB, or DMF GB)")
    diags: list[LintDiagnostic] = []

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if sub.n_channels != 4:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="HUGE001",
                    target="hugedriver",
                    message=f"hUGEDriver requires exactly 4 Game Boy channels, got {sub.n_channels}.",
                    location=LintLocation(subsong=sub_idx),
                )
            )
        if sub.n_rows != 64:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="HUGE001",
                    target="hugedriver",
                    message=f"hUGEDriver requires 64-row patterns, got {sub.n_rows} rows.",
                    location=LintLocation(subsong=sub_idx),
                    suggestion="Resize patterns to 64 rows (or terminate early with D01/B00).",
                )
            )
        if sub.n_orders >= 128:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="HUGE006",
                    target="hugedriver",
                    message=(
                        f"Order count ({sub.n_orders}) exceeds hUGEDriver's 127-order hardware limit "
                        "(8-bit order_cnt = 2 * n_orders overflows at 128)."
                    ),
                    location=LintLocation(subsong=sub_idx),
                    suggestion="Reduce order list length to <= 127 orders.",
                )
            )

        n_orders = song._effective_n_orders(sub)
        cur_speed = int(sub.speeds[0]) if sub.speeds else int(getattr(song, "ticks_per_row", 6) or 6)

        for o, r, row_cells in _iter_order_rows(song, sub_idx):
            # Update current row speed from any Fxx on this row first
            for _ch, cell in row_cells:
                for fx in cell.effects:
                    if fx is None:
                        continue
                    code_u = _normalize_gb_effect_code(song, fx.code)
                    if code_u == "F":
                        p = fx.param or 0
                        cur_speed = 256 if p == 0 else p

            for ch, cell in row_cells:
                gb_ch = _gb_local_channel(song, ch)
                if gb_ch is None:
                    continue
                is_uge = song.FORMAT_NAME == "uge"
                # CH4 Noise hardware checks (UGE note codes 0..71 = C-3..B-8)
                if gb_ch == 3 and is_uge:
                    semi = _parse_semitone_safe(cell.note)
                    if semi is not None:
                        note_code = semi - 36  # C-3 == 0
                        if 0 <= note_code <= 3:
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="HUGE005",
                                    target="hugedriver",
                                    message=(
                                        f"CH4 noise note {cell.note} maps to NR43 clock shift 14 "
                                        "(unclocked silent LFSR on DMG hardware)."
                                    ),
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                    suggestion="Use E-3 or higher on CH4 noise.",
                                )
                            )
                        elif note_code >= 64:
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="HUGE005",
                                    target="hugedriver",
                                    message=f"CH4 noise note {cell.note} (code {note_code} >= 64) underflows hUGEDriver get_note_poly.",
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                )
                            )

                for fx in cell.effects:
                    if fx is None:
                        continue
                    code_u = _normalize_gb_effect_code(song, fx.code)
                    param = fx.param or 0
                    if code_u not in _HUGE_VALID_CODES:
                        diags.append(
                            LintDiagnostic(
                                severity="error",
                                code="HUGE002",
                                target="hugedriver",
                                message=f"Effect '{fx.raw()}' is not supported by hUGEDriver.",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            )
                        )
                        continue
                    if code_u == "7":
                        if param == 0:
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="HUGE005",
                                    target="hugedriver",
                                    message="Effect 700 (note delay 0) suppresses the note in hUGEDriver.",
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                    suggestion="Remove 700 or use a delay >= 1 tick.",
                                )
                            )
                        elif param >= cur_speed:
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="HUGE005",
                                    target="hugedriver",
                                    message=(
                                        f"Effect {fx.raw()} note delay ({param}) >= current speed "
                                        f"({cur_speed} ticks/row) silently skips the note in hUGEDriver."
                                    ),
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                )
                            )
                    elif code_u == "F" and param == 0:
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="HUGE005",
                                target="hugedriver",
                                message="Effect F00 wraps to 256 ticks/row in hUGEDriver.",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                suggestion="Use F01..FFF for explicit row speed.",
                            )
                        )
                    elif code_u == "D":
                        if is_uge:
                            if param == 0:
                                diags.append(
                                    LintDiagnostic(
                                        severity="warning",
                                        code="HUGE005",
                                        target="hugedriver",
                                        message="Effect D00 is a no-op in hUGEDriver (row_break is 1-based; D01 breaks to row 0).",
                                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                        suggestion="Use D01 (next order row 0) or B00.",
                                    )
                                )
                            elif param > 64:
                                diags.append(
                                    LintDiagnostic(
                                        severity="warning",
                                        code="HUGE005",
                                        target="hugedriver",
                                        message=f"Effect {fx.raw()} breaks to 1-based row {param} (> 64).",
                                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                    )
                                )
                        elif param >= 64:
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="HUGE005",
                                    target="hugedriver",
                                    message=f"Effect {fx.raw()} breaks to 0-based row {param} (>= 64).",
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                )
                            )
                    elif code_u == "B":
                        if is_uge and param > n_orders:
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="HUGE005",
                                    target="hugedriver",
                                    message=f"Effect {fx.raw()} jumps to 1-based order {param}, exceeding order count ({n_orders}).",
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                )
                            )
                        elif not is_uge and param >= n_orders:
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="HUGE005",
                                    target="hugedriver",
                                    message=f"Effect {fx.raw()} jumps to 0-based order {param}, exceeding order count ({n_orders}).",
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                )
                            )
                    elif code_u == "A" and gb_ch == 2 and (is_uge or param != 0):
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="HUGE003",
                                target="hugedriver",
                                message=(
                                    f"Effect {fx.raw()} (volume slide) on CH3 Wave is unsupported in hUGEDriver "
                                    "and corrupts DMG Wave RAM (writes NR34|$80 without disabling NR30)."
                                ),
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                suggestion="Use discrete C00..C0F wave volume commands instead of Axy.",
                            )
                        )
                    elif code_u == "9" and gb_ch == 2 and param >= 16:
                        diags.append(
                            LintDiagnostic(
                                severity="error",
                                code="HUGE002",
                                target="hugedriver",
                                message=f"Effect {fx.raw()} on CH3 Wave indexes wave {param} (>= 16), reading past the 16-entry waves table into ROM.",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                suggestion="Use wave index 900..90F.",
                            )
                        )
                    elif code_u == "C" and gb_ch == 2:
                        hi = (param >> 4) & 0x0F
                        if hi != 0:
                            swapped = ((param & 0x0F) << 4) | hi
                            pct = 100 if swapped >= 0xA0 else (50 if swapped >= 0x50 else (25 if swapped > 0 else 0))
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="HUGE003",
                                    target="hugedriver",
                                    message=(
                                        f"Wave channel C{param:02X} has non-zero high nibble; hUGEDriver swaps "
                                        f"nibbles (low nibble sets NR32 volume), evaluating to 0x{swapped:02X} ({pct}%)."
                                    ),
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                    suggestion="Use C00 (0%), C01..C04 (25%), C05..C09 (50%), or C0A..C0F (100%).",
                                )
                            )

    if song.FORMAT_NAME == "uge":
        pool = getattr(song, "track_pool", {})
        if len(pool) > 128:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="HUGE006",
                    target="hugedriver",
                    message=f"Song defines {len(pool)} unique patterns (> 128), which may pressure a single 16 KiB Game Boy ROM bank.",
                    location=LintLocation(section="tracks"),
                )
            )
        for bank_name, bank in (
            ("duty", getattr(song, "duty_instruments", ())),
            ("wave", getattr(song, "wave_instruments", ())),
            ("noise", getattr(song, "noise_instruments", ())),
        ):
            for idx, inst in enumerate(bank):
                if getattr(inst, "subpattern_enabled", False):
                    subpat = getattr(inst, "subpattern", ())
                    if not any(
                        getattr(sr, "note", None) is not None
                        or getattr(sr, "jump", 0) != 0
                        or getattr(sr, "effect", None) is not None
                        for sr in subpat
                    ):
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="HUGE004",
                                target="hugedriver",
                                message=f"UGE {bank_name} instrument {idx} enables subpattern with all empty rows.",
                                location=LintLocation(section="instruments", instrument=idx),
                                suggestion="Disable subpattern_enabled to save ROM space.",
                            )
                        )
    return diags


def _check_lsdj_sram(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if song.FORMAT_NAME != "lsdj":
        return _incompatible_diag("lsdj_sram", song, "an LSDJ module (.lsdsng or .sav)")
    diags: list[LintDiagnostic] = []

    if getattr(song, "container_format", None) == "sav":
        bank_info_fn = getattr(song, "bank_info", None)
        if callable(bank_info_fn):
            info = bank_info_fn()
            if info.used_blocks > info.total_blocks:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="LSDJ001",
                        target="lsdj_sram",
                        message=f"SRAM bank uses {info.used_blocks}/{info.total_blocks} blocks (exceeds 128 KiB Game Boy SRAM capacity).",
                        location=LintLocation(section="sram"),
                        suggestion="Remove archived projects or compact songs before flashing.",
                    )
                )
            elif info.used_blocks >= 170:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="LSDJ002",
                        target="lsdj_sram",
                        message=f"SRAM bank is {info.used_blocks}/{info.total_blocks} blocks full ({info.free_blocks} free).",
                        location=LintLocation(section="sram"),
                    )
                )
            if len(info.projects) > 32:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="LSDJ001",
                        target="lsdj_sram",
                        message=f"SRAM archive contains {len(info.projects)} projects (maximum 32).",
                        location=LintLocation(section="sram"),
                    )
                )

    projects: Sequence[Any] = getattr(song, "_projects", ()) or ()
    for sub_idx in subsongs:
        proj = projects[sub_idx] if sub_idx < len(projects) else None
        if proj is not None:
            chains: Sequence[Any] = getattr(proj, "chains", ()) or ()
            phrases_map: dict[int, Any] = getattr(proj, "phrases", {}) or {}
            tables: Sequence[Any] = getattr(proj, "tables", ()) or ()

            used_chains = sum(
                1
                for c in chains
                if any(
                    getattr(s, "phrase", None) is not None and getattr(s, "phrase", None) != 0xFF
                    for s in getattr(c, "steps", ())
                )
            )
            if used_chains >= 115:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="LSDJ003",
                        target="lsdj_sram",
                        message=f"High chain usage ({used_chains}/128 chains populated).",
                        location=LintLocation(subsong=sub_idx),
                    )
                )

            used_phrases = sum(
                1
                for tr in phrases_map.values()
                if any(True for _ in tr.iter_nonempty())
            )
            if used_phrases >= 230:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="LSDJ003",
                        target="lsdj_sram",
                        message=f"High phrase usage ({used_phrases}/255 phrases populated).",
                        location=LintLocation(subsong=sub_idx),
                    )
                )

            used_tables = sum(
                1
                for t in tables
                if any(
                    getattr(st, "envelope", 0)
                    or getattr(st, "transpose", 0)
                    or bool(getattr(st, "cmd1", ""))
                    or bool(getattr(st, "cmd2", ""))
                    for st in getattr(t, "steps", ())
                )
            )
            if used_tables >= 28:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="LSDJ003",
                        target="lsdj_sram",
                        message=f"High table usage ({used_tables}/32 tables populated).",
                        location=LintLocation(subsong=sub_idx),
                    )
                )

        unknown_reported = False
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            for fx in cell.effects:
                if fx is not None and fx.code.startswith("#"):
                    if not unknown_reported:
                        unknown_reported = True
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="LSDJ005",
                                target="lsdj_sram",
                                message=f"Unknown/future LSDJ command '{fx.raw()}' encountered.",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            )
                        )
    return diags


def _gb_local_channel(song: Song, ch: int) -> int | None:
    """Return local Game Boy channel index ``0..3`` (Pulse1, Pulse2, Wave, Noise) or ``None`` if non-GB."""
    if song.FORMAT_NAME in ("uge", "lsdj"):
        return ch if 0 <= ch <= 3 else None
    if song.FORMAT_NAME == "dmf":
        return ch if int(getattr(song, "system_id", 0)) == _DMF_SYS_GB and 0 <= ch <= 3 else None
    if song.FORMAT_NAME == "fur":
        info = _fur_chip_at_channel(song, ch)
        if info is not None and info[0] == _FUR_CHIP_GB:
            return info[1]
    return None


def _check_dmg_hardware(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_gb_song(song):
        return _incompatible_diag("dmg_hardware", song, "a Game Boy DMG module (.uge, .lsdsng/.sav, Furnace GB, or DMF GB)")
    diags: list[LintDiagnostic] = []

    if song.FORMAT_NAME in ("uge", "lsdj"):
        pulse_floor, pulse_name = 36, "C-3"
        wave_floor, wave_name = 24, "C-2"
    else:
        pulse_floor, pulse_name = 24, "C-2"
        wave_floor, wave_name = 12, "C-1"

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if song.FORMAT_NAME != "lsdj" and abs(sub.tick_hz - 59.7275) > 2.0 and not getattr(song, "timer_enabled", False):
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="DMG004",
                    target="dmg_hardware",
                    message=f"Subsong {sub_idx} tick rate ({sub.tick_hz:.2f} Hz) deviates from DMG VBlank (59.73 Hz).",
                    location=LintLocation(subsong=sub_idx),
                )
            )
        low_note_count = 0
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            gb_ch = _gb_local_channel(song, ch)
            if gb_ch is None or gb_ch == 3:
                continue
            semi = _parse_semitone_safe(cell.note)
            if semi is None:
                continue
            floor_val = wave_floor if gb_ch == 2 else pulse_floor
            floor_lbl = wave_name if gb_ch == 2 else pulse_name
            hz_lbl = "32.7 Hz" if gb_ch == 2 else "65.4 Hz"
            if semi < floor_val and low_note_count < 16:
                low_note_count += 1
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="DMG001",
                        target="dmg_hardware",
                        message=(
                            f"Note {cell.note} is below Game Boy DMG hardware floor {floor_lbl} "
                            f"({hz_lbl}, 11-bit period overflow)."
                        ),
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion=f"Transpose up to {floor_lbl} or higher.",
                    )
                )
    return diags


# ---------------------------------------------------------------------------
# 4. Mega Drive / Genesis (`ym2612_psg`)
# ---------------------------------------------------------------------------


def _md_channel_roles(song: Song) -> tuple[set[int], set[int], set[int]]:
    """Return ``(ym2612_all_channels, fm6_channels, sn76489_tone_channels)`` for a Mega Drive song."""
    ym_all: set[int] = set()
    fm6: set[int] = set()
    psg_tone: set[int] = set()
    if song.FORMAT_NAME == "dmf":
        sid = int(getattr(song, "system_id", 0))
        if sid == _DMF_SYS_GENESIS:
            ym_all.update(range(6))
            fm6.add(5)
            psg_tone.update((6, 7, 8))
        elif sid == _DMF_SYS_GENESIS_EXT:
            ym_all.update(range(9))
            fm6.add(8)
            psg_tone.update((9, 10, 11))
        return ym_all, fm6, psg_tone

    if song.FORMAT_NAME == "fur":
        offset = 0
        for chip in _fur_chips(song):
            cid = int(getattr(chip, "chip_id", 0))
            ch_count = int(getattr(chip, "channels", 0) or 0)
            if cid in _FUR_YM2612_CHIP_IDS:
                ym_all.update(range(offset, offset + ch_count))
                if cid in (_FUR_CHIP_YM2612, _FUR_CHIP_YM2612_DUALPCM):
                    fm6.add(offset + 5)
                elif cid in (_FUR_CHIP_YM2612_EXT, _FUR_CHIP_YM2612_CSM, _FUR_CHIP_YM2612_DUALPCM_EXT):
                    fm6.add(offset + 8)
                # XGM variants dedicate separate PCM channels instead of sharing FM6
            elif cid == _FUR_CHIP_SN76489:
                psg_tone.update((offset, offset + 1, offset + 2))
            offset += ch_count
    return ym_all, fm6, psg_tone


def _check_ym2612_psg(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_md_song(song):
        return _incompatible_diag("ym2612_psg", song, "a Mega Drive / Genesis module (Furnace YM2612 or DMF Genesis)")
    diags: list[LintDiagnostic] = []

    is_ext_ch3 = (
        (song.FORMAT_NAME == "dmf" and int(getattr(song, "system_id", 0)) == _DMF_SYS_GENESIS_EXT)
        or (
            song.FORMAT_NAME == "fur"
            and any(int(c.chip_id) in _FUR_YM2612_EXT_CHIP_IDS for c in _fur_chips(song))
        )
    )
    if is_ext_ch3:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="MD002",
                target="ym2612_psg",
                message="YM2612 Channel 3 Extended / CSM mode is enabled; unsupported on some Genesis drivers (e.g. XGM1/Echo).",
                location=LintLocation(section="header"),
            )
        )

    for idx, inst in enumerate(song.instruments):
        ops: list[Any] = []
        fm_p = getattr(inst, "fm", None)
        if fm_p is not None:
            ops = list(getattr(fm_p, "operators", ()))
        if any(int(getattr(op, "ssg", 0) or getattr(op, "ssg_eg", 0) or 0) & 0x08 for op in ops):
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="MD003",
                    target="ym2612_psg",
                    message=f"Instrument {idx} uses YM2612 SSG-EG mode, which has hardware revision/emulator quirks and limited driver support.",
                    location=LintLocation(section="instruments", instrument=idx),
                )
            )

    total_pcm = sum(_sample_byte_size(s) for s in song.samples)
    if len(song.samples) > 63:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="MD004",
                target="ym2612_psg",
                message=f"Sample count ({len(song.samples)}) exceeds XGM1's 63-sample limit.",
                location=LintLocation(section="samples"),
            )
        )
    if total_pcm > 4 * 1024 * 1024:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="MD004",
                target="ym2612_psg",
                message=f"Total PCM sample data ({total_pcm // 1024} KiB) exceeds standard 4 MiB Mega Drive cartridge ROM.",
                location=LintLocation(section="samples"),
            )
        )
    elif total_pcm > 256 * 1024:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="MD004",
                target="ym2612_psg",
                message=f"Total PCM sample data ({total_pcm // 1024} KiB) exceeds 256 KiB budget.",
                location=LintLocation(section="samples"),
            )
        )

    ym_all_channels, fm6_channels, psg_tone_channels = _md_channel_roles(song)

    def _inst_is_fm(inst_idx: int) -> bool:
        if not (0 <= inst_idx < len(song.instruments)):
            return False
        inst_obj = song.instruments[inst_idx]
        mode = getattr(inst_obj, "mode", None)
        fm_feat = getattr(inst_obj, "fm", None)
        inst_type = getattr(inst_obj, "type", None)
        return bool(
            mode == 1
            or (song.FORMAT_NAME == "fur" and (inst_type == 1 or (fm_feat is not None and inst_type != 4)))
        )

    for sub_idx in subsongs:
        dac_active = False
        dac_toggled = False
        csm_warned = False
        psg_low_count = 0
        fm6_last_inst: dict[int, int | None] = {}
        for o, r, row_cells in _iter_order_rows(song, sub_idx):
            # Pass 1 on row: apply YM2612 17xx (DAC toggle) and 18xx (Ch3 ext) effects ONLY on YM2612 channels
            for ch, cell in row_cells:
                if ch not in ym_all_channels:
                    continue
                for fx in cell.effects:
                    if fx is None:
                        continue
                    code_u = fx.code.upper()
                    param = fx.param or 0
                    if code_u == "17":
                        dac_active = param != 0
                        dac_toggled = True
                    elif code_u == "18" and param != 0 and not csm_warned:
                        csm_warned = True
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="MD002",
                                target="ym2612_psg",
                                message="Effect 18xx enables YM2612 Extended Ch3 / CSM mode; check target sound driver compatibility.",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            )
                        )
            # Pass 2 on row: check FM6/DAC conflict (including continuation notes) and SN76489 tone floor
            for ch, cell in row_cells:
                if ch in fm6_channels:
                    if cell.instrument is not None:
                        fm6_last_inst[ch] = cell.instrument
                    # DefleMask Genesis has no sample instrument type: once 1701 enables DAC mode,
                    # bare notes (cell.instrument is None) are DAC sample triggers, not FM6 continuations.
                    eff_inst = (
                        cell.instrument
                        if song.FORMAT_NAME == "dmf"
                        else (cell.instrument if cell.instrument is not None else fm6_last_inst.get(ch))
                    )
                    if dac_toggled and dac_active and cell.note and cell.note not in _NON_TRIGGER:
                        if eff_inst is not None and _inst_is_fm(eff_inst):
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="MD001",
                                    target="ym2612_psg",
                                    message="FM instrument triggered on Channel 6 while DAC mode (17xx) is enabled.",
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch, instrument=eff_inst),
                                    suggestion="Disable DAC mode with 1700 before playing FM notes on Channel 6.",
                                )
                            )
                if ch in psg_tone_channels:
                    # Verified against exception.dmf vs exception.vgm: in Furnace and DefleMask (v14+),
                    # SN76489 10-bit divider 1017 (~110 Hz) maps to A-0 (semi=9).
                    semi = _parse_semitone_safe(cell.note)
                    if semi is not None and semi < 9 and psg_low_count < 16:
                        psg_low_count += 1
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="MD005",
                                target="ym2612_psg",
                                message=f"PSG note {cell.note} is below SN76489 hardware floor A-0 (~110 Hz on NTSC).",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            )
                        )
    return diags


# ---------------------------------------------------------------------------
# 5. C64 SID Targets (`gt2_standard`, `sid_hardware`)
# ---------------------------------------------------------------------------


_GT2_ILLEGAL_WAVECMDS = frozenset({0xF0, 0xF8, 0xFE})


def _gt2_packed_pattern_bytes(track: Track, *, no_effects: bool = False) -> int:
    """Estimate GoatTracker 2 packed pattern byte length (``greloc.c:1655-1875`` ``packpattern()``).

    Matches ``greloc.c`` instrument-change suppression, consecutive identical ``(cmd, data)``
    deduplication, and packed-rest RLE (up to 64 rows, never packing row 0).
    Packed patterns must fit within 256 bytes (including the ``0x00`` end marker).
    """
    cur_inst: int | None = None
    last_cmd = 0 if no_effects else -1
    last_data = 0 if no_effects else -1
    n_bytes = 0  # greloc.c:1875 checks destsize > 256 BEFORE appending optional 0x00 endmark
    rest_run = 0

    def _flush_rests() -> None:
        nonlocal n_bytes, rest_run
        while rest_run > 0:
            chunk = min(64, rest_run)
            n_bytes += 1
            rest_run -= chunk

    for r in range(track.n_rows):
        cell = track._peek_fast(r)
        inst = cell.instrument if cell is not None else None
        note = cell.note if cell is not None else ""
        fx = (cell.effects[0] if cell.effects else None) if cell is not None else None
        if fx is not None:
            try:
                cmd = int(fx.code, 16)
            except ValueError:
                cmd = 1
            data = (fx.param or 0) if cmd != 0 else 0
        else:
            cmd = 0
            data = 0

        has_inst = False
        if inst is not None:
            if r == 0 or inst != cur_inst:
                cur_inst = inst
                has_inst = True

        fx_changed = (cmd != last_cmd) or (data != last_data)
        if fx_changed:
            last_cmd = cmd
            last_data = data

        is_rest = note == ""
        if is_rest and not has_inst and not fx_changed and r > 0:
            rest_run += 1
            continue

        _flush_rests()
        if has_inst:
            n_bytes += 1
        if is_rest:
            if fx_changed:
                n_bytes += 2 if cmd != 0 else 1
            else:
                n_bytes += 1  # row-0 unpacked REST
        else:
            if fx_changed:
                n_bytes += 2 if cmd != 0 else 1
            n_bytes += 1  # note/keyoff/keyon byte

    _flush_rests()
    # greloc.c:1875-1881: if destsize > 256 -> overflow; if destsize < 256 -> append 0x00 endmark
    if n_bytes < 256:
        n_bytes += 1
    return n_bytes


def _gt2_table_walks_to_terminator(tbl: Sequence[Any], start_1based: int) -> tuple[bool, bool]:
    """Trace a GoatTracker 2 table program from ``start_1based`` (matching ``gtable.c`` ``exectable()``).

    Follows ``$FF <target>`` jumps (``right != 0``) with cycle detection so indirect jumps into
    unterminated table tails are caught as overflows.

    Returns ``(starts_at_ff_jump, overflows_without_terminator)``.
    """
    n = len(tbl)
    if start_1based <= 0 or start_1based > n:
        return False, True
    idx = start_1based - 1
    first_left = int(getattr(tbl[idx], "left", 0) or 0)
    if first_left == 0xFF:
        return True, False
    visited: set[int] = set()
    while 0 <= idx < n:
        if idx in visited:
            return False, False
        visited.add(idx)
        left = int(getattr(tbl[idx], "left", 0) or 0)
        if left == 0xFF:
            right = int(getattr(tbl[idx], "right", 0) or 0)
            if right == 0:
                return False, False
            idx = right - 1
            continue
        idx += 1
    return False, True


def _check_gt2_standard(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if song.FORMAT_NAME != "goattracker":
        return _incompatible_diag("gt2_standard", song, "a GoatTracker 2 module (.sng)")
    diags: list[LintDiagnostic] = []

    mult = int(getattr(song, "speed_multiplier", 1) or 1)
    if mult > 1:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="GT2002",
                target="gt2_standard",
                message=f"Multi-speed {mult}x playroutine requires {mult} raster IRQs per frame on C64.",
                location=LintLocation(section="header"),
                suggestion="Ensure your C64 game/demo main loop budgets enough raster time for multi-speed playback.",
            )
        )

    # GT2 hard caps: MAX_SONGS = 32, MAX_INSTR = 63, MAX_SONGLEN = 254, MAX_PATTROWS = 128
    if len(song.subsongs) > 32:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="GT2004",
                target="gt2_standard",
                message=f"Subtune count ({len(song.subsongs)}) exceeds GoatTracker 2 MAX_SONGS (32).",
                location=LintLocation(section="header"),
            )
        )
    if len(song.instruments) > 63:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="GT2004",
                target="gt2_standard",
                message=f"Instrument count ({len(song.instruments)}) exceeds GoatTracker 2 MAX_INSTR (63).",
                location=LintLocation(section="instruments"),
            )
        )

    order_lists: Sequence[Sequence[Any]] = getattr(song, "order_lists", ()) or ()
    for s_idx, ch_lists in enumerate(order_lists):
        for ch_idx, ol in enumerate(ch_lists):
            steps = getattr(ol, "steps", ())
            if len(steps) > 254:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GT2004",
                        target="gt2_standard",
                        message=f"Subtune {s_idx} channel {ch_idx} order list length ({len(steps)}) exceeds MAX_SONGLEN (254).",
                        location=LintLocation(subsong=s_idx, channel=ch_idx),
                    )
                )

    wave_tbl: Sequence[Any] = getattr(song, "wave_table", ()) or ()
    pulse_tbl: Sequence[Any] = getattr(song, "pulse_table", ()) or ()
    filter_tbl: Sequence[Any] = getattr(song, "filter_table", ()) or ()
    speed_tbl: Sequence[Any] = getattr(song, "speed_table", ()) or ()
    tables: dict[str, Sequence[Any]] = {
        "wave_table": wave_tbl,
        "pulse_table": pulse_tbl,
        "filter_table": filter_tbl,
        "speed_table": speed_tbl,
    }
    for tname, tbl in tables.items():
        if len(tbl) > 255:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="GT2001",
                    target="gt2_standard",
                    message=f"GoatTracker {tname} has {len(tbl)} entries (maximum 255).",
                    location=LintLocation(section=tname),
                )
            )

    # greloc.c:401-409: illegal wavetable commands $F0 (DONOTHING), $F8 (SETWAVEPTR), $FE (FUNKTEMPO)
    for row_idx, entry in enumerate(wave_tbl):
        left = int(getattr(entry, "left", 0) or 0)
        if left in _GT2_ILLEGAL_WAVECMDS:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="GT2001",
                    target="gt2_standard",
                    message=f"Illegal GoatTracker wavetable command ${left:02X} at wave_table row {row_idx + 1} (rejected by gt2reloc).",
                    location=LintLocation(section="wave_table", row=row_idx),
                )
            )

    # greloc.c:257, 346-375 unconditionally sets instrused[1] = 1 (0-based index 0) and runs
    # exectable() on instruments actually used in patterns. Keep broken pointers on unused
    # instruments > 0 as warnings (e.g. sixpack.sng inst 30).
    used_insts: set[int] = set()
    if song.instruments:
        used_insts.add(0)
    for s_idx in range(len(song.subsongs)):
        used_insts.update(song.get_used_instruments(scope="order", order="sorted", subsong=s_idx))

    for idx, inst in enumerate(song.instruments):
        is_used = idx in used_insts
        ptr_sev: LintSeverity = "error" if is_used else "warning"
        unused_note = "" if is_used else " (unused instrument)"
        for ptr_attr, tbl_name in (
            ("wave_ptr", "wave_table"),
            ("pulse_ptr", "pulse_table"),
            ("filter_ptr", "filter_table"),
            ("speed_ptr", "speed_table"),
        ):
            ptr = int(getattr(inst, ptr_attr, 0) or 0)
            if ptr == 0:
                continue
            tbl = tables[tbl_name]
            if ptr > len(tbl):
                diags.append(
                    LintDiagnostic(
                        severity=ptr_sev,
                        code="GT2005",
                        target="gt2_standard",
                        message=f"Instrument {idx}{unused_note} {ptr_attr}={ptr} exceeds {tbl_name} length ({len(tbl)}); gt2reloc aborts with TABLE EXECUTION OVERFLOWS.",
                        location=LintLocation(section="instruments", instrument=idx),
                    )
                )
            elif tbl_name != "speed_table":
                starts_ff, overflows = _gt2_table_walks_to_terminator(tbl, ptr)
                if starts_ff:
                    diags.append(
                        LintDiagnostic(
                            severity=ptr_sev,
                            code="GT2005",
                            target="gt2_standard",
                            message=f"Instrument {idx}{unused_note} {ptr_attr}={ptr} points directly to a $FF jump row in {tbl_name} (rejected by gt2reloc).",
                            location=LintLocation(section="instruments", instrument=idx),
                        )
                    )
                elif overflows:
                    diags.append(
                        LintDiagnostic(
                            severity=ptr_sev,
                            code="GT2001",
                            target="gt2_standard",
                            message=f"Instrument {idx}{unused_note} {ptr_attr}={ptr} overflows {tbl_name} without a $FF terminator (rejected by gt2reloc).",
                            location=LintLocation(section="instruments", instrument=idx),
                        )
                    )

        gate_timer = int(getattr(inst, "gate_timer", 2) or 0)
        first_wave = int(getattr(inst, "first_wave", 0) or 0)
        ad = int(getattr(inst, "ad", 0) or 0)
        has_env = bool(ad or getattr(inst, "sr", 0))
        no_hr = bool(gate_timer & 0xC0) or ((gate_timer & 0x3F) == 0 and first_wave == 0)
        if has_env and no_hr:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="GT2003",
                    target="gt2_standard",
                    message=(
                        f"Instrument {idx} disables hard-restart (gate_timer=0x{gate_timer:02X}, "
                        f"first_wave=0x{first_wave:02X}), risking the SID ADSR delay bug."
                    ),
                    location=LintLocation(section="instruments", instrument=idx),
                    suggestion="Use gate_timer 0x02 (without $40/$80 flags) and first_wave=0x09 for reliable SID hard-restart.",
                )
            )

    pool = song.subsongs[0].tracks[0] if song.subsongs else {}
    if len(pool) > 208:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="GT2004",
                target="gt2_standard",
                message=f"Pattern count ({len(pool)}) exceeds GoatTracker 2 limit of 208 patterns.",
                location=LintLocation(section="tracks"),
            )
        )
    used_pats: set[int] = set()
    for ch_lists in order_lists:
        for ol in ch_lists:
            for st in getattr(ol, "steps", ()):
                p_id = getattr(st, "pattern", None)
                if isinstance(p_id, int):
                    used_pats.add(p_id)
    if not used_pats:
        for s_idx in range(len(song.subsongs)):
            sub_s = song.subsongs[s_idx]
            for o in range(song._effective_n_orders(sub_s)):
                for ch in range(sub_s.n_channels):
                    tid = song._channel_order_track(sub_s, o, ch)
                    if tid is not None:
                        used_pats.add(tid)

    no_effects = True
    for pid, tr in pool.items():
        if pid not in used_pats:
            continue
        for _r, cell in tr.iter_nonempty():
            if cell.effects and any(fx is not None for fx in cell.effects):
                no_effects = False
                break
        if not no_effects:
            break

    _gt2_fx_table_map = {"8": "wave_table", "9": "pulse_table", "A": "filter_table"}
    for pid, tr in sorted(pool.items()):
        is_used_pat = pid in used_pats
        if tr.n_rows > 128:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="GT2004",
                    target="gt2_standard",
                    message=f"Pattern {pid} has {tr.n_rows} rows (exceeds GoatTracker 2 MAX_PATTROWS = 128).",
                    location=LintLocation(section="tracks", track_id=pid),
                )
            )
        packed_sz = _gt2_packed_pattern_bytes(tr, no_effects=no_effects)
        if packed_sz > 256:
            diags.append(
                LintDiagnostic(
                    severity="error" if is_used_pat else "warning",
                    code="GT2004",
                    target="gt2_standard",
                    message=(
                        f"Pattern {pid}{'' if is_used_pat else ' (unused)'} packs to ~{packed_sz} bytes "
                        "(> 256-byte gt2reloc pattern limit)."
                    ),
                    location=LintLocation(section="tracks", track_id=pid),
                    suggestion="Split this dense pattern across two shorter patterns.",
                )
            )
        # greloc.c:276-277: active pattern 8xx/9xx/Axx (SETWAVEPTR/SETPULSEPTR/SETFILTERPTR) table checks
        if is_used_pat:
            for r, cell in tr.iter_nonempty():
                for fx in cell.effects:
                    if fx is None:
                        continue
                    fx_tbl_name = _gt2_fx_table_map.get(fx.code.upper())
                    if fx_tbl_name is None:
                        continue
                    ptr = int(fx.param or 0)
                    if ptr == 0:
                        continue
                    tbl = tables[fx_tbl_name]
                    if ptr > len(tbl):
                        diags.append(
                            LintDiagnostic(
                                severity="error",
                                code="GT2005",
                                target="gt2_standard",
                                message=(
                                    f"Pattern {pid} row {r} effect {fx.raw()} sets {fx_tbl_name} ptr={ptr} "
                                    f"> length ({len(tbl)}); gt2reloc aborts with TABLE EXECUTION OVERFLOWS."
                                ),
                                location=LintLocation(track_id=pid, row=r),
                            )
                        )
                    else:
                        starts_ff, overflows = _gt2_table_walks_to_terminator(tbl, ptr)
                        if starts_ff:
                            diags.append(
                                LintDiagnostic(
                                    severity="error",
                                    code="GT2005",
                                    target="gt2_standard",
                                    message=(
                                        f"Pattern {pid} row {r} effect {fx.raw()} points directly to a $FF jump row "
                                        f"in {fx_tbl_name} (rejected by gt2reloc)."
                                    ),
                                    location=LintLocation(track_id=pid, row=r),
                                )
                            )
                        elif overflows:
                            diags.append(
                                LintDiagnostic(
                                    severity="error",
                                    code="GT2001",
                                    target="gt2_standard",
                                    message=(
                                        f"Pattern {pid} row {r} effect {fx.raw()} overflows {fx_tbl_name} "
                                        "without a $FF terminator (rejected by gt2reloc)."
                                    ),
                                    location=LintLocation(track_id=pid, row=r),
                                )
                            )

    del subsongs
    return diags


def _sid_channels(song: Song) -> set[int]:
    """Return 0-based channel indices belonging to SID chips (skipping non-SID chips and C64+PCM DAC channel)."""
    if song.FORMAT_NAME == "goattracker":
        return set(range(song.subsongs[0].n_channels)) if song.subsongs else set()
    if song.FORMAT_NAME == "dmf":
        return {0, 1, 2} if int(getattr(song, "system_id", 0)) in (_DMF_SYS_C64_8580, _DMF_SYS_C64_6581) else set()
    if song.FORMAT_NAME == "fur":
        chans: set[int] = set()
        offset = 0
        for chip in _fur_chips(song):
            cid = int(getattr(chip, "chip_id", 0))
            ch_count = int(getattr(chip, "channels", 0) or 0)
            if cid == _FUR_CHIP_C64_PCM:
                # Local 0..2 are SID voices; local 3 is PCM
                chans.update(range(offset, offset + min(3, ch_count)))
            elif cid in _FUR_SID_CHIP_IDS:
                chans.update(range(offset, offset + ch_count))
            offset += ch_count
        return chans
    return set()


def _check_sid_hardware(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_sid_song(song):
        return _incompatible_diag("sid_hardware", song, "a Commodore 64 SID module (.sng, Furnace SID, or DMF C64)")
    diags: list[LintDiagnostic] = []

    sid_chans = _sid_channels(song)
    if len(sid_chans) > 3:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="SID001",
                target="sid_hardware",
                message=f"Module uses {len(sid_chans)} SID voices (> 3); requires dual/multi-SID hardware expansion.",
                location=LintLocation(section="header"),
            )
        )

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        is_pal = (
            bool(getattr(song, "pal", True))
            if song.FORMAT_NAME == "goattracker"
            else (abs(sub.tick_hz - 50.0) <= 1.5)
        )
        if abs(sub.tick_hz - 50.0) > 1.5 and abs(sub.tick_hz - 60.0) > 1.5:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="SID004",
                    target="sid_hardware",
                    message=f"Subsong {sub_idx} tick rate ({sub.tick_hz:.2f} Hz) is neither standard PAL (50 Hz) nor NTSC (60 Hz).",
                    location=LintLocation(subsong=sub_idx),
                )
            )
        # PAL C64 (985,248 Hz): B-7 (3,951.07 Hz) requires $106D0 > $FFFF (16-bit SID register overflow)
        max_sid_semi = 94 if is_pal else 95
        max_lbl = "A#7 (PAL)" if is_pal else "B-7 (NTSC)"
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            if ch not in sid_chans:
                continue
            semi = _parse_semitone_safe(cell.note)
            if semi is not None and (semi < 0 or semi > max_sid_semi):
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="SID002",
                        target="sid_hardware",
                        message=f"Note {cell.note} overflows SID 16-bit frequency register (valid C-0..{max_lbl}).",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                    )
                )

    combined_found = False
    noise_lockup_found = False

    if song.FORMAT_NAME == "goattracker":
        # Per gcommon.h:58-61: $10..$DF are real SID waveforms; $E0..$EF are WAVESILENT; $F0..$FE are WAVECMD
        for entry in getattr(song, "wave_table", ()):
            wave = int(getattr(entry, "left", 0) or 0)
            if 0x10 <= wave <= 0xDF:
                if (wave & 0x80) and (wave & 0x70):
                    noise_lockup_found = True
                elif bin((wave >> 4) & 0x07).count("1") >= 2:
                    combined_found = True
    elif song.FORMAT_NAME == "fur":
        for inst in song.instruments:
            c64 = getattr(inst, "c64", None)
            is_c64_inst = (c64 is not None) or (int(getattr(inst, "type", -1)) == 3)
            if not is_c64_inst:
                continue
            if c64 is not None:
                f1 = int(getattr(c64, "flags1", 0) or 0)
                tri, saw, pulse, noise = bool(f1 & 1), bool(f1 & 2), bool(f1 & 4), bool(f1 & 8)
                if noise and (tri or saw or pulse):
                    noise_lockup_found = True
                elif (tri + saw + pulse) >= 2:
                    combined_found = True
            for mac in getattr(inst, "macros", ()):
                if getattr(mac, "code", None) == 3:  # DIV_MACRO_WAVE on C64 (4 is PITCH)
                    for v in getattr(mac, "data", ()):
                        if isinstance(v, int):
                            tri, saw, pulse, noise = bool(v & 1), bool(v & 2), bool(v & 4), bool(v & 8)
                            if noise and (tri or saw or pulse):
                                noise_lockup_found = True
                            elif (tri + saw + pulse) >= 2:
                                combined_found = True
    elif song.FORMAT_NAME == "dmf":
        for inst in song.instruments:
            c64 = getattr(inst, "c64", None)
            if c64 is not None:
                tri = bool(getattr(c64, "tri_on", False))
                saw = bool(getattr(c64, "saw_on", False))
                pulse = bool(getattr(c64, "pulse_on", False))
                noise = bool(getattr(c64, "noise_on", False))
                if noise and (tri or saw or pulse):
                    noise_lockup_found = True
                elif (tri + saw + pulse) >= 2:
                    combined_found = True

    if noise_lockup_found:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="SID003",
                target="sid_hardware",
                message=(
                    "Instrument/wavetable combines Noise ($80) with Tri/Saw/Pulse, which "
                    "locks up the MOS 6581/8580 SID LFSR until reset via the test bit."
                ),
                location=LintLocation(section="wave_table" if song.FORMAT_NAME == "goattracker" else "instruments"),
                suggestion="Avoid combining Noise with other waveforms, or reset via the SID test bit.",
            )
        )
    if combined_found:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="SID003",
                target="sid_hardware",
                message="Combined SID waveforms (e.g. pulse+saw/tri) differ markedly in timbre and volume between 6581 and 8580.",
                location=LintLocation(section="wave_table" if song.FORMAT_NAME == "goattracker" else "instruments"),
            )
        )
    return diags


# ---------------------------------------------------------------------------
# 6. Multi-PSG / Arkos (`arkos_psg`)
# ---------------------------------------------------------------------------


_ARKOS_HW_ENV_LINKS = frozenset({
    "hardwareOnly",
    "softwareAndHardware",
    "softwareToHardware",
    "hardwareToSoftware",
})


def _check_arkos_psg(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_psg_song(song):
        return _incompatible_diag("arkos_psg", song, "an AY-3-8912 / YM2149F PSG module (.aks, .vt2, or Furnace/DMF AY/YM)")
    diags: list[LintDiagnostic] = []

    if song.FORMAT_NAME == "arkos":
        digi_bytes = 0
        for idx, inst in enumerate(song.instruments):
            if getattr(inst, "instrument_type", "") in ("digi", "sample"):
                smp = getattr(inst, "sample", None)
                if smp is not None:
                    sz = len(getattr(smp, "pcm_u8", b""))
                    digi_bytes += sz
                    # AkgExporter.cpp:544-548 / SampleCodeGenerator.cpp:20: 16-bit end-address cap
                    if sz > 65_535:
                        diags.append(
                            LintDiagnostic(
                                severity="error",
                                code="PSG002",
                                target="arkos_psg",
                                message=(
                                    f"Sample instrument {idx} ({getattr(inst, 'name', '')!r}) size "
                                    f"({sz} bytes) exceeds Arkos 16-bit sample limit of 65,535 bytes."
                                ),
                                location=LintLocation(section="instruments", instrument=idx),
                                suggestion="Trim or downsample the sample to <= 65,535 bytes.",
                            )
                        )
        if digi_bytes > 32 * 1024:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="PSG002",
                    target="arkos_psg",
                    message=f"Total sample/digidrum data ({digi_bytes // 1024} KiB) exceeds typical 32 KiB 8-bit RAM budget (CPC/ZX/MSX).",
                    location=LintLocation(section="instruments"),
                )
            )

        # InlineArpeggioConverter.cpp:94 / AkgExporter.cpp:51: > 255 total (named + inline) arpeggios hard-fails
        named_arps = max(0, len(getattr(song, "arpeggios", ())) - 1)
        inline_arps: set[tuple[str, int]] = set()
        for all_sub_idx in range(len(song.subsongs)):
            for _o, _r, _ch, _tid, cell in _iter_order_cells(song, all_sub_idx):
                for fx in cell.effects:
                    if fx is None:
                        continue
                    letter = fx.code[:1].upper()
                    if letter in ("B", "C"):  # arpeggio3Notes / arpeggio4Notes
                        hi = int(fx.code[1], 16) if len(fx.code) >= 2 else 0
                        lval = (hi << 8) | (fx.param or 0)
                        if lval != 0:
                            inline_arps.add((letter, lval))
        total_arps = named_arps + len(inline_arps)
        if total_arps > 255:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="PSG004",
                    target="arkos_psg",
                    message=(
                        f"Total arpeggios ({total_arps}: {named_arps} named + {len(inline_arps)} unique inline) "
                        "exceed Arkos AKG/AKM exporter limit of 255."
                    ),
                    location=LintLocation(section="arpeggios"),
                    suggestion="Consolidate inline arpeggio effects into shared arpeggio tables.",
                )
            )

    if song.FORMAT_NAME == "vt2" and song._auxiliary_song() is not None:
        diags.append(
            LintDiagnostic(
                severity="info",
                code="PSG001",
                target="arkos_psg",
                message="Dual-chip VT2 TurboSound module uses 2 PSG chips (6 channels); requires TurboSound hardware expansion.",
                location=LintLocation(section="header"),
            )
        )
    elif song.FORMAT_NAME == "fur":
        n_psg_chips = sum(1 for c in _fur_chips(song) if int(c.chip_id) in _FUR_PSG_CHIP_IDS)
        if n_psg_chips > 1:
            diags.append(
                LintDiagnostic(
                    severity="info",
                    code="PSG001",
                    target="arkos_psg",
                    message=f"Module uses {n_psg_chips} AY/YM PSG chips ({n_psg_chips * 3} channels); requires multi-PSG expansion (e.g. TurboSound/PlayCity).",
                    location=LintLocation(section="header"),
                )
            )

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        psgs = getattr(sub, "psgs", None)
        if psgs is not None and len(psgs) > 1:
            diags.append(
                LintDiagnostic(
                    severity="info",
                    code="PSG001",
                    target="arkos_psg",
                    message=f"Subsong {sub_idx} uses {len(psgs)} PSG chips ({sub.n_channels} channels); requires multi-PSG expansion (e.g. PlayCity/TurboSound).",
                    location=LintLocation(subsong=sub_idx),
                )
            )
        if sub.tick_hz > 60.5:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="PSG003",
                    target="arkos_psg",
                    message=f"Subsong {sub_idx} replay frequency ({sub.tick_hz:.1f} Hz) exceeds 50/60 Hz VBlank; requires multi-IRQ raster playback.",
                    location=LintLocation(subsong=sub_idx),
                )
            )

        # Shared AY-3-8910 / YM2149 hardware register conflicts per 3-channel PSG (R6 noise, R11-R13 hw env)
        if song.FORMAT_NAME == "arkos":
            noise_conflicts = 0
            env_conflicts = 0
            for o, r, row_cells in _iter_order_rows(song, sub_idx):
                psg_noise: dict[int, set[int]] = {}
                psg_env: dict[int, set[int]] = {}
                for ch, cell in row_cells:
                    if not cell.note or cell.note in _NON_TRIGGER or cell.instrument is None:
                        continue
                    if not (0 < cell.instrument < len(song.instruments)):
                        continue
                    inst = song.instruments[cell.instrument]
                    if getattr(inst, "instrument_type", "") != "psg":
                        continue
                    cells = getattr(inst, "cells", ())
                    if not cells:
                        continue
                    c0 = cells[0]
                    psg_idx = ch // 3
                    n_val = int(getattr(c0, "noise", 0) or 0)
                    if n_val > 0:
                        psg_noise.setdefault(psg_idx, set()).add(n_val)
                    if getattr(c0, "link", "") in _ARKOS_HW_ENV_LINKS:
                        psg_env.setdefault(psg_idx, set()).add(int(getattr(c0, "hardware_envelope", 8)))
                for psg_idx, vals in psg_noise.items():
                    if len(vals) > 1 and noise_conflicts < 8:
                        noise_conflicts += 1
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="PSG005",
                                target="arkos_psg",
                                message=(
                                    f"PSG {psg_idx} triggers conflicting shared noise periods ({sorted(vals)}) "
                                    "on the same row (AY/YM has one shared R6 noise generator per chip)."
                                ),
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=psg_idx * 3),
                            )
                        )
                for psg_idx, vals in psg_env.items():
                    if len(vals) > 1 and env_conflicts < 8:
                        env_conflicts += 1
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="PSG005",
                                target="arkos_psg",
                                message=(
                                    f"PSG {psg_idx} triggers conflicting shared hardware envelopes ({sorted(vals)}) "
                                    "on the same row (AY/YM has one shared R11-R13 envelope generator per chip)."
                                ),
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=psg_idx * 3),
                            )
                        )
    return diags


# ---------------------------------------------------------------------------
# Register built-in profiles
# ---------------------------------------------------------------------------

register_lint_target(
    "general",
    _check_general,
    description="Universal structural hygiene across all 13 formats (unreachable orders, unused assets, speed-0 hazards, OOB instruments).",
)
register_lint_target(
    "nes_hardware",
    _check_nes_hardware,
    description="NES 2A03 hardware limits (16,369B unbanked DPCM window, $4013 4081B cap, Pulse/Triangle A-0 floor, NMI timing).",
    applicable_formats=("ftm", "fur", "dmf"),
)
register_lint_target(
    "famitone2",
    _check_famitone2,
    description="Shiru's FamiTone2 NES driver (text2data parity: 2A03 only, vol envelopes, no forward Bxx/===, C-1..D-6, <=17 subsongs, <=256 rows).",
    applicable_formats=("ftm", "fur", "dmf"),
)
register_lint_target(
    "ggsound",
    _check_ggsound,
    description="Gradual Games Sound Engine / NESmaker (ft_txt_to_asm parity: 2A03 only, Bxx only, vol envelopes, no Hi-Pitch/===, <=127 insts).",
    applicable_formats=("ftm", "fur", "dmf"),
)
register_lint_target(
    "famistudio",
    _check_famistudio,
    description="FamiStudio Sound Engine constraints (single expansion chip, DPCM bank budget, unsupported 7xy/H/I/W/X/Y effects).",
    applicable_formats=("ftm", "fur", "dmf"),
)
register_lint_target(
    "hugedriver",
    _check_hugedriver,
    description="SuperDisk hUGEDriver / GB Studio constraints (4ch, 64 rows, <=127 orders, NR32 nibble swap, Axy/9xx/7xx/D00/CH4 LFSR quirks).",
    applicable_formats=("uge", "fur", "dmf"),
)
register_lint_target(
    "lsdj_sram",
    _check_lsdj_sram,
    description="Little Sound DJ 128 KiB SRAM / flashcart block, project, phrase, chain, and table budgets.",
    applicable_formats=("lsdj",),
)
register_lint_target(
    "dmg_hardware",
    _check_dmg_hardware,
    description="Game Boy DMG hardware limits (11-bit period floor for Pulse and Wave CH3, 59.73 Hz VBlank timing).",
    applicable_formats=("uge", "lsdj", "fur", "dmf"),
)
register_lint_target(
    "ym2612_psg",
    _check_ym2612_psg,
    description="Mega Drive / Genesis YM2612 + SN76489 constraints (FM6/DAC conflicts, Ch3 ext/CSM, SSG-EG, PCM ROM budget, PSG A-0 floor).",
    applicable_formats=("fur", "dmf"),
)
register_lint_target(
    "gt2_standard",
    _check_gt2_standard,
    description="GoatTracker 2 C64 playroutine (gt2reloc parity: table terminators/cmds/bounds, <=256B packed patterns, <=63 insts, hard-restart).",
    applicable_formats=("goattracker",),
)
register_lint_target(
    "sid_hardware",
    _check_sid_hardware,
    description="Commodore 64 MOS 6581/8580 SID constraints (3-voice single SID, PAL B-7 overflow, combined/noise-lockup waveforms, PAL/NTSC clock).",
    applicable_formats=("goattracker", "fur", "dmf"),
)
register_lint_target(
    "arkos_psg",
    _check_arkos_psg,
    description="Arkos Tracker / AY-3-8912 / YM2149F PSG budgets (65,535B sample cap, <=255 arpeggios, shared R6/env conflicts, multi-PSG).",
    applicable_formats=("arkos", "vt2", "fur", "dmf"),
)


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def _normalize_targets(target: str | Sequence[str], *, include_general: bool) -> tuple[str, ...]:
    raw_list: list[str] = []
    if isinstance(target, (bytes, bytearray)):
        raise TypeError(f"target must be a str or sequence of str, got {type(target).__name__}.")
    if isinstance(target, str):
        raw_list = [t.strip().lower() for t in target.split(",") if t.strip()]
    elif isinstance(target, Sequence):
        for item in target:
            if not isinstance(item, str):
                raise TypeError(f"Expected str items in target sequence, got {type(item).__name__}.")
            for part in item.split(","):
                cleaned = part.strip().lower()
                if cleaned:
                    raw_list.append(cleaned)
    else:
        raise TypeError(f"target must be a str or sequence of str, got {type(target).__name__}.")
    if not raw_list:
        raise ValueError("At least one lint target must be specified.")

    ordered: list[str] = []
    seen: set[str] = set()
    for t in raw_list:
        if t not in _REGISTRY:
            known = ", ".join(sorted(_REGISTRY))
            raise ValueError(f"Unknown lint target {t!r}. Known targets: {known}.")
        if t not in seen:
            seen.add(t)
            ordered.append(t)
    if include_general and "general" not in seen:
        ordered.insert(0, "general")
    return tuple(ordered)


def _diag_sort_key(d: LintDiagnostic) -> tuple[int, str, str, int, int, int, int, str]:
    loc = d.location
    return (
        _SEVERITY_RANK.get(d.severity, 9),
        d.code,
        d.target,
        -1 if loc is None or loc.subsong is None else loc.subsong,
        -1 if loc is None or loc.order_idx is None else loc.order_idx,
        -1 if loc is None or loc.row is None else loc.row,
        -1 if loc is None or loc.channel is None else loc.channel,
        d.message,
    )


def lint_song(
    song: Song,
    target: str | Sequence[str] = "general",
    *,
    subsong: int | None = None,
    include_general: bool = False,
    max_diagnostics: int | None = None,
) -> LintReport:
    """Lint ``song`` against one or more hardware or sound-driver constraint profiles.

    Parameters
    ----------
    song:
        Loaded or programmatically built :class:`~pulseroll.song.Song`.
    target:
        Target profile name (e.g. ``"general"``, ``"famitone2"``, ``"hugedriver"``),
        comma-separated target list, or sequence of target names.
    subsong:
        Optional 0-based subsong index to scope checks to. Defaults to all subsongs.
    include_general:
        When ``True``, automatically prepends the ``"general"`` hygiene profile if
        not already included in ``target``.
    max_diagnostics:
        Optional positive cap on the number of diagnostics returned in the report.
    """
    from .song import Song as _SongBase

    if not isinstance(song, _SongBase):
        raise TypeError(f"Expected a pulseroll Song instance, got {type(song).__name__}.")
    validate_bool(include_general, name="include_general")
    cap = (
        None
        if max_diagnostics is None
        else validate_int(max_diagnostics, min_value=1, name="max_diagnostics")
    )
    targets = _normalize_targets(target, include_general=include_general)
    if subsong is not None:
        sub_idx, _ = song._resolve_subsong(subsong)
        sub_indices: tuple[int, ...] = (sub_idx,)
    else:
        sub_indices = tuple(range(len(song.subsongs)))

    collected: list[LintDiagnostic] = []
    for tname in targets:
        spec = _REGISTRY[tname]
        collected.extend(spec.check(song, sub_indices))

    collected.sort(key=_diag_sort_key)
    truncated = False
    if cap is not None and len(collected) > cap:
        collected = collected[:cap]
        truncated = True

    return LintReport(
        targets=targets,
        format=song.FORMAT_NAME,
        diagnostics=tuple(collected),
        truncated=truncated,
    )


def check_driver(
    song: Song,
    target: str | Sequence[str],
    *,
    subsong: int | None = None,
    include_general: bool = False,
    max_diagnostics: int | None = None,
) -> LintReport:
    """Check ``song`` against a sound-driver or hardware profile.

    Alias for :func:`lint_song` with an explicit required ``target``.
    """
    return lint_song(
        song,
        target=target,
        subsong=subsong,
        include_general=include_general,
        max_diagnostics=max_diagnostics,
    )
