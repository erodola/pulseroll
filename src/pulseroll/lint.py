"""Pure-Python hardware and sound-driver constraint linter for pulseroll songs.

Provides pluggable rule profiles for real-world chiptune hardware and homebrew
sound drivers:

- ``general`` — universal structural hygiene (all 13 formats)
- ``famitone2`` — Shiru's FamiTone2 NES driver
- ``ggsound`` — Gradual Games Sound Engine (NESmaker)
- ``famistudio`` — FamiStudio Sound Engine (NES)
- ``nes_hardware`` — NES 2A03 / DPCM hardware constraints
- ``hugedriver`` — SuperDisk's hUGEDriver / GB Studio (Game Boy)
- ``lsdj_sram`` — Little Sound DJ 128 KiB SRAM / flashcart budgets
- ``dmg_hardware`` — Game Boy DMG hardware limits
- ``ym2612_psg`` — Mega Drive / Genesis YM2612 + SN76489 constraints
- ``gt2_standard`` — GoatTracker 2 C64 playroutine constraints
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
from .types import Cell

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
        Lowercase target identifier (e.g. ``"my_nes_driver"``).
    check:
        Callable accepting ``(song, subsong_indices)`` and returning a list of
        :class:`LintDiagnostic` items.
    description:
        Short human-readable summary shown by :func:`list_lint_targets` and CLI.
    applicable_formats:
        Optional sequence of :attr:`Song.FORMAT_NAME` identifiers the target
        applies to. Leave empty for universal targets.
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Target name must be a non-empty string.")
    if not callable(check):
        raise TypeError("Lint check must be callable.")
    key = name.strip().lower()
    fmts = tuple(str(f).strip().lower() for f in applicable_formats if str(f).strip())
    _REGISTRY[key] = _TargetSpec(
        info=LintTargetInfo(name=key, description=str(description), applicable_formats=fmts),
        check=check,
    )


def list_lint_targets() -> tuple[LintTargetInfo, ...]:
    """Return metadata for all registered lint targets in deterministic order."""
    return tuple(_REGISTRY[k].info for k in sorted(_REGISTRY))


# ---------------------------------------------------------------------------
# Shared cell & format helpers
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


def _song_chip_names_lower(song: Song) -> set[str]:
    names = {c.lower() for c in song._song_chips()}
    if song.system:
        names.add(song.system.lower())
    return names


def _is_nes_song(song: Song) -> bool:
    if song.FORMAT_NAME == "ftm":
        return True
    if song.FORMAT_NAME == "fur":
        chips = _song_chip_names_lower(song)
        return any("nes" in c or "2a03" in c or "vrc6" in c or "vrc7" in c or "fds" in c or "mmc5" in c or "n163" in c for c in chips)
    if song.FORMAT_NAME == "dmf":
        return "nes" in song.system.lower()
    return False


def _is_gb_song(song: Song) -> bool:
    if song.FORMAT_NAME in ("uge", "lsdj"):
        return True
    if song.FORMAT_NAME in ("fur", "dmf"):
        chips = _song_chip_names_lower(song)
        return any("game boy" in c or "gameboy" in c or "dmg" in c or c == "gb" for c in chips)
    return False


def _is_md_song(song: Song) -> bool:
    if song.FORMAT_NAME == "dmf":
        sys_l = song.system.lower()
        return "genesis" in sys_l or "mega drive" in sys_l or "ym2612" in sys_l
    if song.FORMAT_NAME == "fur":
        chips = _song_chip_names_lower(song)
        return any("ym2612" in c or "ym3438" in c or "opn2" in c or "genesis" in c or "mega drive" in c for c in chips)
    return False


def _is_sid_song(song: Song) -> bool:
    if song.FORMAT_NAME == "goattracker":
        return True
    if song.FORMAT_NAME in ("fur", "dmf"):
        chips = _song_chip_names_lower(song)
        return any("sid" in c or "6581" in c or "8580" in c or "c64" in c for c in chips)
    return False


def _is_psg_song(song: Song) -> bool:
    if song.FORMAT_NAME in ("arkos", "vt2"):
        return True
    if song.FORMAT_NAME in ("fur", "dmf"):
        chips = _song_chip_names_lower(song)
        return any("ay-3-8910" in c or "ay8910" in c or "ym2149" in c or "ay-3-8912" in c or "psg" in c for c in chips)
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
    pending = getattr(sample, "_pending", None)
    if pending is not None and len(pending) >= 1 and isinstance(pending[0], (bytes, bytearray)):
        return len(pending[0])
    data = getattr(sample, "_data", None)
    if data is not None:
        return len(data)
    return 0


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


def _is_ftm_noise_or_dpcm_channel(song: Song, sub_idx: int, ch: int) -> bool:
    if song.FORMAT_NAME == "ftm":
        sub = song.subsongs[sub_idx]
        ch_names = getattr(sub, "channel_names", None)
        if ch_names and 0 <= ch < len(ch_names):
            name_l = str(ch_names[ch]).lower()
            return "noise" in name_l or "dpcm" in name_l
        return ch in (3, 4)
    chip = (song._channel_chip(sub_idx, ch) or "").lower()
    return "noise" in chip or "dpcm" in chip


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
        # Slot 0 is the mandatory Empty/RST sentinel.
        return slot != 0
    if fmt == "uge":
        name = getattr(inst, "name", "")
        if name:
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
        if isinstance(name, str) and name.strip():
            return True
        return False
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
    return True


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

        # GEN007: Empty subsong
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

        # GEN006: Speed 0 / zero-tick hazard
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

        # Timing & reachability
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

        # GEN001: Unreachable orders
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

        # GEN003: Unused tracks in banks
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

        # GEN005 & GEN007: Out-of-range instrument references & note presence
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

    # GEN002: Unused instruments (song-wide)
    used_insts: set[int] = set()
    for sub_idx in subsongs:
        used_insts.update(song.get_used_instruments(scope="order", order="sorted", subsong=sub_idx))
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
        used_samples: set[int] = set()
        for inst in song.instruments:
            for attr in ("sample_index", "dpcm_map", "sample_map", "amiga_sample"):
                val = getattr(inst, attr, None)
                if isinstance(val, int) and val >= 0:
                    used_samples.add(val)
                elif isinstance(val, dict):
                    for entry in val.values():
                        if isinstance(entry, int) and entry >= 0:
                            used_samples.add(entry)
                        elif isinstance(entry, tuple) and entry and isinstance(entry[0], int) and entry[0] >= 0:
                            used_samples.add(entry[0])
                        elif hasattr(entry, "sample_index"):
                            si = getattr(entry, "sample_index")
                            if isinstance(si, int) and si >= 0:
                                used_samples.add(si)
                elif isinstance(val, list):
                    for entry in val:
                        if isinstance(entry, tuple) and len(entry) >= 2 and isinstance(entry[1], int) and entry[1] >= 0:
                            used_samples.add(entry[1])
        unused_smp = [
            song._sample_slot(i, smp)
            for i, smp in enumerate(song.samples)
            if song._sample_slot(i, smp) not in used_samples
        ]
        # Only emit when we actually detected sample-map attributes on instruments
        if unused_smp and (used_samples or song.FORMAT_NAME in ("ftm", "fur")):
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


def _ftm_expansion_bits(song: Song) -> int:
    if song.FORMAT_NAME == "ftm":
        return int(getattr(song, "expansion", 0) or 0)
    if song.FORMAT_NAME == "fur":
        chips = _song_chip_names_lower(song)
        non_2a03 = [c for c in chips if not ("nes" in c or "2a03" in c)]
        return len(non_2a03)
    return 0


def _check_nes_dpcm_bank(
    song: Song,
    target: str,
    code_size: str,
    *,
    hard_limit: int = 16384,
    warn_limit: int = 12288,
    max_samples: int = 63,
) -> list[LintDiagnostic]:
    diags: list[LintDiagnostic] = []
    if song.FORMAT_NAME != "ftm":
        return diags
    samples = song.samples
    if len(samples) > max_samples:
        diags.append(
            LintDiagnostic(
                severity="error",
                code=code_size,
                target=target,
                message=f"DPCM sample count ({len(samples)}) exceeds limit of {max_samples}.",
                location=LintLocation(section="samples"),
            )
        )
    total_bytes = 0
    for i, smp in enumerate(samples):
        sz = _dpcm_sample_bytes(smp)
        # DPCM hardware requires 64-byte alignment per sample in $C000-$FFFF
        aligned = ((sz + 63) // 64) * 64 if sz > 0 else 0
        total_bytes += aligned
        if sz > 0 and (sz - 1) % 16 != 0:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code=code_size,
                    target=target,
                    message=f"DPCM sample {song._sample_slot(i, smp)} length ({sz} bytes) is not 16*n + 1.",
                    location=LintLocation(section="samples", sample=song._sample_slot(i, smp)),
                    suggestion="Pad DPCM samples to (16 * n + 1) bytes for exact NES DMC register length.",
                )
            )
    if total_bytes > hard_limit:
        diags.append(
            LintDiagnostic(
                severity="error",
                code=code_size,
                target=target,
                message=(
                    f"Aligned DPCM sample bank ({total_bytes} bytes) exceeds the "
                    f"{hard_limit}-byte ({hard_limit // 1024} KiB) NES $C000-$FFFF window."
                ),
                location=LintLocation(section="samples"),
                suggestion="Shorten or downsample DPCM samples, or use bankswitched DPCM.",
            )
        )
    elif total_bytes > warn_limit:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code=code_size,
                target=target,
                message=f"Aligned DPCM sample bank uses {total_bytes}/{hard_limit} bytes ({total_bytes * 100 // hard_limit}%).",
                location=LintLocation(section="samples"),
            )
        )
    return diags


def _check_nes_hardware(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("nes_hardware", song, "an NES / 2A03 module (.ftm/.0cc/.dnm or Furnace NES)")
    diags: list[LintDiagnostic] = []

    exp = _ftm_expansion_bits(song)
    if exp != 0:
        diags.append(
            LintDiagnostic(
                severity="info",
                code="NES001",
                target="nes_hardware",
                message=f"Module uses expansion audio hardware (expansion mask={exp:#x}); requires expansion-capable cartridge/Famicom.",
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
            if _is_ftm_noise_or_dpcm_channel(song, sub_idx, ch):
                continue
            semi = _parse_semitone_safe(cell.note)
            if semi is not None and (semi < 9 or semi > 95):
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="NES004",
                        target="nes_hardware",
                        message=f"Note {cell.note} is outside stock NES 2A03 11-bit period range (A-0..B-7).",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                    )
                )
    return diags


_FAMITONE2_ALLOWED_EFFECTS = frozenset({"B", "D", "F"})


def _check_famitone2(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("famitone2", song, "an NES 2A03 module (.ftm/.0cc/.dnm or Furnace NES)")
    diags: list[LintDiagnostic] = []

    if _ftm_expansion_bits(song) != 0:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FT2001",
                target="famitone2",
                message="FamiTone2 supports stock 2A03 only; expansion chips are not supported.",
                location=LintLocation(section="header"),
                suggestion="Remove expansion chips or switch to FamiStudio Sound Engine.",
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

    # Check FTM sequence release points / hi-pitch sequences unsupported in FamiTone2
    if song.FORMAT_NAME == "ftm":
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

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if sub.n_rows > 64:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="FT2007",
                    target="famitone2",
                    message=f"Subsong {sub_idx} pattern length ({sub.n_rows} rows) exceeds typical FamiTone2 64-row layout.",
                    location=LintLocation(subsong=sub_idx),
                )
            )
        tempo = getattr(sub, "tempo", None)
        if isinstance(tempo, int) and tempo not in (0, 150, 125):
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="FT2005",
                    target="famitone2",
                    message=f"Subsong {sub_idx} uses tempo={tempo}; FamiTone2 ignores tracker tempo (assumes 150 NTSC / 125 PAL).",
                    location=LintLocation(subsong=sub_idx),
                    suggestion="Encode timing strictly via Fxx speed (1..31) with tempo=150 (NTSC) or 125 (PAL).",
                )
            )

        vol_reported = 0
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            # Volume column unsupported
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
            # Note range C-1..D-6 (semitone 12..74)
            if not _is_ftm_noise_or_dpcm_channel(song, sub_idx, ch):
                semi = _parse_semitone_safe(cell.note)
                if semi is not None and (semi < 12 or semi > 74):
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2004",
                            target="famitone2",
                            message=f"Note {cell.note} is outside FamiTone2 supported range C-1..D-6.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Transpose note into C-1..D-6.",
                        )
                    )
            # Effects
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
                code_u = fx.code.upper()
                param = fx.param or 0
                if code_u not in _FAMITONE2_ALLOWED_EFFECTS:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' is not supported by FamiTone2.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Only Bxx, D00, and F01..F1F are supported by FamiTone2.",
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


_GGSOUND_ALLOWED_EFFECTS = frozenset({"B", "F"})


def _check_ggsound(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("ggsound", song, "an NES 2A03 module (.ftm/.0cc/.dnm or Furnace NES)")
    diags: list[LintDiagnostic] = []

    if _ftm_expansion_bits(song) != 0:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="GGS001",
                target="ggsound",
                message="GGSound supports stock NES 2A03 only; expansion chips are not supported.",
                location=LintLocation(section="header"),
            )
        )

    diags.extend(_check_nes_dpcm_bank(song, "ggsound", "GGS004", max_samples=64))

    if len(song.instruments) > 64:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="GGS005",
                target="ggsound",
                message=f"Instrument count ({len(song.instruments)}) exceeds GGSound's 64-instrument table.",
                location=LintLocation(section="instruments"),
            )
        )

    if song.FORMAT_NAME == "ftm":
        for seq in getattr(song, "sequences", ()):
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
            if not _is_ftm_noise_or_dpcm_channel(song, sub_idx, ch):
                semi = _parse_semitone_safe(cell.note)
                if semi is not None and (semi < 12 or semi > 83):
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="GGS005",
                            target="ggsound",
                            message=f"Note {cell.note} is outside typical GGSound note table (C-1..B-6).",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
            for fx in cell.effects:
                if fx is None:
                    continue
                code_u = fx.code.upper()
                if code_u not in _GGSOUND_ALLOWED_EFFECTS:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="GGS003",
                            target="ggsound",
                            message=f"Effect '{fx.raw()}' is not supported by GGSound (only Bxx and Fxx are supported).",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


_FAMISTUDIO_WARN_EFFECTS = frozenset({"C", "W", "X", "Y"})


def _check_famistudio(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("famistudio", song, "an NES module (.ftm/.0cc/.dnm or Furnace NES)")
    diags: list[LintDiagnostic] = []

    if song.FORMAT_NAME == "ftm":
        exp = int(getattr(song, "expansion", 0) or 0)
        if bin(exp).count("1") > 1:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="FST003",
                    target="famistudio",
                    message=f"Multiple simultaneous NES expansion chips ({exp:#x}) are not supported by FamiStudio Sound Engine.",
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
            warn_limit=16_384,
            max_samples=64,
        )
    )

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if len(sub.speeds) > 1:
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
            for fx in cell.effects:
                if fx is None:
                    continue
                code_u = fx.code.upper()
                if code_u in _FAMISTUDIO_WARN_EFFECTS:
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="FST001",
                            target="famistudio",
                            message=f"Effect '{fx.raw()}' has limited or no support in FamiStudio Sound Engine.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


# ---------------------------------------------------------------------------
# 3. Game Boy Targets (`hugedriver`, `lsdj_sram`, `dmg_hardware`)
# ---------------------------------------------------------------------------


_HUGE_VALID_CODES = frozenset("0123456789ABCDEF")
_HUGE_WAVE_EXACT_VOL_NIBBLES = frozenset({0x0, 0x5, 0xA, 0xF})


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
                    suggestion="Resize patterns to 64 rows (or terminate early with D00/B00).",
                )
            )
        if sub.n_orders > 128:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="HUGE006",
                    target="hugedriver",
                    message=f"Order count ({sub.n_orders}) exceeds 128; large order tables increase ROM footprint.",
                    location=LintLocation(subsong=sub_idx),
                )
            )

        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            for fx in cell.effects:
                if fx is None:
                    continue
                code_u = fx.code.upper()
                param = fx.param or 0
                if song.FORMAT_NAME == "uge" and code_u not in _HUGE_VALID_CODES:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="HUGE002",
                            target="hugedriver",
                            message=f"Unknown hUGEDriver effect '{fx.raw()}'.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
                if code_u == "7" and param == 0:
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
                elif code_u == "C" and ch == 2 and song.FORMAT_NAME == "uge":
                    # Wave channel NR32 quantizes upper nibble (or lower if upper==0) into 4 discrete steps
                    hi = (param >> 4) & 0x0F
                    lo = param & 0x0F
                    eff_vol = hi if hi != 0 else lo
                    if eff_vol not in _HUGE_WAVE_EXACT_VOL_NIBBLES and param != 0:
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="HUGE003",
                                target="hugedriver",
                                message=(
                                    f"Wave channel C{param:02X} is quantized to Game Boy NR32's 4 hardware "
                                    f"steps (0%, 25%, 50%, 100%)."
                                ),
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                suggestion="Use C00 (0%), C04/C40 (25%), C08/C80 (50%), or C0F/CF0 (100%) for exact intent.",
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
            ("noise", getattr(song, "noise_instruments", ())),
        ):
            for idx, inst in enumerate(bank):
                if getattr(inst, "length_enabled", False) and getattr(inst, "length", 0) == 0:
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="HUGE004",
                            target="hugedriver",
                            message=f"UGE {bank_name} instrument {idx} has length_enabled=True with length=0 (instant silence).",
                            location=LintLocation(section="instruments", instrument=idx),
                        )
                    )
                if getattr(inst, "subpattern_enabled", False):
                    subpat = getattr(inst, "subpattern", ())
                    if not any(
                        getattr(sr, "note", None) is not None
                        or getattr(sr, "jump_cmd_val", 0) != 0
                        or getattr(sr, "effect_code", 0) != 0
                        or getattr(sr, "effect_param", 0) != 0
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

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        # Resource utilization checks on active/selected subsong
        chains: Sequence[Any] = getattr(sub, "chains", None) or getattr(song, "chains", None) or ()
        phrases: Sequence[Any] = getattr(sub, "phrases", None) or getattr(song, "phrases", None) or ()
        tables: Sequence[Any] = getattr(sub, "tables", None) or getattr(song, "tables", None) or ()
        used_chains = sum(1 for c in chains if any(s.phrase != 0xFF for s in getattr(c, "steps", ())))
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
            for p in phrases
            if any(
                (isinstance(c, Cell) and not c.is_empty())
                for c in (p.cells if hasattr(p, "cells") else ())
            )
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
                getattr(st, "envelope", 0) or getattr(st, "transpose", 0) or getattr(st, "cmd1", None) or getattr(st, "cmd2", None)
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

        # Unknown future command bytes `#XX`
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


def _check_dmg_hardware(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_gb_song(song):
        return _incompatible_diag("dmg_hardware", song, "a Game Boy DMG module (.uge, .lsdsng/.sav, Furnace GB, or DMF GB)")
    diags: list[LintDiagnostic] = []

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
            if ch == 3:
                continue  # Noise channel uses LFSR polynomial, not 11-bit period
            semi = _parse_semitone_safe(cell.note)
            # DMG hardware 11-bit period floor is C-3 (65.41 Hz, semitone 36)
            if semi is not None and semi < 36 and low_note_count < 16:
                low_note_count += 1
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="DMG001",
                        target="dmg_hardware",
                        message=f"Note {cell.note} is below Game Boy DMG hardware floor C-3 (65.4 Hz, 11-bit period overflow).",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Transpose up to C-3 or higher.",
                    )
                )
    return diags


# ---------------------------------------------------------------------------
# 4. Mega Drive / Genesis (`ym2612_psg`)
# ---------------------------------------------------------------------------


def _check_ym2612_psg(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_md_song(song):
        return _incompatible_diag("ym2612_psg", song, "a Mega Drive / Genesis module (Furnace YM2612 or DMF Genesis)")
    diags: list[LintDiagnostic] = []

    # Check Extended Ch3 system mode
    if "ext" in song.system.lower():
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="MD002",
                target="ym2612_psg",
                message="YM2612 Channel 3 Extended Mode (per-operator frequencies) is enabled; unsupported on some Genesis drivers (e.g. XGM1/Echo).",
                location=LintLocation(section="header"),
            )
        )

    # Check SSG-EG on FM instruments
    for idx, inst in enumerate(song.instruments):
        ops: list[Any] = []
        fm_p = getattr(inst, "fm_params", None)
        if fm_p is not None:
            ops = list(getattr(fm_p, "operators", ()))
        elif hasattr(inst, "fm") and getattr(inst, "fm") is not None:
            ops = list(getattr(getattr(inst, "fm"), "operators", ()))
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

    # Sample / ROM budget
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

    for sub_idx in subsongs:
        dac_active = False
        dac_toggled = False
        csm_warned = False
        psg_low_count = 0
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            chip_l = (song._channel_chip(sub_idx, ch) or "").lower()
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
            # FM6/DAC conflict check (Ch 5 in 0-based YM2612 layout)
            if ch == 5 and dac_toggled and dac_active and cell.note and cell.note not in _NON_TRIGGER:
                if cell.instrument is not None and 0 <= cell.instrument < len(song.instruments):
                    inst_obj = song.instruments[cell.instrument]
                    mode = getattr(inst_obj, "mode", None)
                    inst_type = getattr(inst_obj, "instrument_type", None)
                    if mode == 1 or inst_type == "fm":
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="MD001",
                                target="ym2612_psg",
                                message="FM instrument triggered on Channel 6 while DAC mode (17xx) is enabled.",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch, instrument=cell.instrument),
                                suggestion="Disable DAC mode with 1700 before playing FM notes on Channel 6.",
                            )
                        )
            # SN76489 PSG lowest pitch A-2 (semitone 33) on NTSC
            if ("sn76489" in chip_l or "psg" in chip_l or ch in (6, 7, 8)) and "noise" not in chip_l:
                semi = _parse_semitone_safe(cell.note)
                if semi is not None and semi < 33 and psg_low_count < 16:
                    psg_low_count += 1
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="MD005",
                            target="ym2612_psg",
                            message=f"PSG note {cell.note} is below SN76489 hardware floor A-2 (~110 Hz on NTSC).",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


# ---------------------------------------------------------------------------
# 5. C64 SID Targets (`gt2_standard`, `sid_hardware`)
# ---------------------------------------------------------------------------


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

    tables = (
        ("wave_table", getattr(song, "wave_table", ())),
        ("pulse_table", getattr(song, "pulse_table", ())),
        ("filter_table", getattr(song, "filter_table", ())),
        ("speed_table", getattr(song, "speed_table", ())),
    )
    table_lens: dict[str, int] = {}
    for tname, tbl in tables:
        table_lens[tname] = len(tbl)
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

    for idx, inst in enumerate(song.instruments):
        # Pointer bounds
        for ptr_attr, tbl_name in (
            ("wave_ptr", "wave_table"),
            ("pulse_ptr", "pulse_table"),
            ("filter_ptr", "filter_table"),
            ("speed_ptr", "speed_table"),
        ):
            ptr = int(getattr(inst, ptr_attr, 0) or 0)
            if ptr > 0 and ptr > table_lens[tbl_name]:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="GT2005",
                        target="gt2_standard",
                        message=f"Instrument {idx} {ptr_attr}={ptr} exceeds {tbl_name} length ({table_lens[tbl_name]}).",
                        location=LintLocation(section="instruments", instrument=idx),
                    )
                )
        # Hard-restart / ADSR bug check
        gate_timer = int(getattr(inst, "gate_timer", 2) or 0)
        first_wave = int(getattr(inst, "first_wave", 0) or 0)
        ad = int(getattr(inst, "ad", 0) or 0)
        if (ad or getattr(inst, "sr", 0)) and (gate_timer & 0x3F) == 0 and first_wave == 0:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="GT2003",
                    target="gt2_standard",
                    message=f"Instrument {idx} disables hard-restart (gate_timer=0, first_wave=0), risking SID ADSR delay bug.",
                    location=LintLocation(section="instruments", instrument=idx),
                    suggestion="Use gate_timer >= 2 and first_wave=0x09 for reliable SID hard-restart.",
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

    del subsongs
    return diags


def _check_sid_hardware(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_sid_song(song):
        return _incompatible_diag("sid_hardware", song, "a Commodore 64 SID module (.sng, Furnace SID, or DMF C64)")
    diags: list[LintDiagnostic] = []

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if sub.n_channels > 3:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="SID001",
                    target="sid_hardware",
                    message=f"Subsong {sub_idx} uses {sub.n_channels} channels (> 3 voices); requires dual/multi-SID hardware expansion.",
                    location=LintLocation(subsong=sub_idx),
                )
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
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            semi = _parse_semitone_safe(cell.note)
            if semi is not None and (semi < 0 or semi > 95):
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="SID002",
                        target="sid_hardware",
                        message=f"Note {cell.note} exceeds SID 16-bit frequency table (C-0..B-7).",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                    )
                )

    # Combined waveform check on GoatTracker wave table
    if song.FORMAT_NAME == "goattracker":
        combined_found = False
        for entry in getattr(song, "wave_table", ()):
            wave = int(getattr(entry, "left", 0) or 0)
            if 0x10 <= wave <= 0x8F:
                wf_bits = (wave >> 4) & 0x07  # tri=1, saw=2, pulse=4
                if bin(wf_bits).count("1") >= 2:
                    combined_found = True
                    break
        if combined_found:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="SID003",
                    target="sid_hardware",
                    message="Wave table uses combined SID waveforms (e.g. pulse+saw/tri), whose timbre differs markedly between 6581 and 8580.",
                    location=LintLocation(section="wave_table"),
                )
            )
    return diags


# ---------------------------------------------------------------------------
# 6. Multi-PSG / Arkos (`arkos_psg`)
# ---------------------------------------------------------------------------


def _check_arkos_psg(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_psg_song(song):
        return _incompatible_diag("arkos_psg", song, "an AY-3-8912 / YM2149F PSG module (.aks, .vt2, or Furnace/DMF AY/YM)")
    diags: list[LintDiagnostic] = []

    if song.FORMAT_NAME == "arkos":
        digi_bytes = 0
        for idx, inst in enumerate(song.instruments):
            if getattr(inst, "instrument_type", "") == "digi":
                smp = getattr(inst, "sample", None)
                if smp is not None:
                    digi_bytes += len(getattr(smp, "pcm_u8", b""))
        if digi_bytes > 32 * 1024:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="PSG002",
                    target="arkos_psg",
                    message=f"Total digidrum sample data ({digi_bytes // 1024} KiB) exceeds typical 32 KiB 8-bit RAM budget (CPC/ZX/MSX).",
                    location=LintLocation(section="instruments"),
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
    description="NES 2A03 hardware limits (16 KiB DPCM window, 16*n+1 alignment, period range, NMI timing).",
    applicable_formats=("ftm", "fur", "dmf"),
)
register_lint_target(
    "famitone2",
    _check_famitone2,
    description="Shiru's FamiTone2 NES driver constraints (2A03 only, no volume column, Bxx/D00/F01..F1F, C-1..D-6, 16 KiB DPCM).",
    applicable_formats=("ftm", "fur", "dmf"),
)
register_lint_target(
    "ggsound",
    _check_ggsound,
    description="Gradual Games Sound Engine / NESmaker constraints (2A03 only, no volume column, Bxx/Fxx only, 16 KiB DPCM).",
    applicable_formats=("ftm", "fur", "dmf"),
)
register_lint_target(
    "famistudio",
    _check_famistudio,
    description="FamiStudio Sound Engine constraints (single expansion chip, DPCM bank budget, unsupported DPCM effects).",
    applicable_formats=("ftm", "fur", "dmf"),
)
register_lint_target(
    "hugedriver",
    _check_hugedriver,
    description="SuperDisk hUGEDriver / GB Studio constraints (4 channels, 64 rows, NR32 wave volume quantization, 700/F00 quirks, ROM budgets).",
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
    description="Game Boy DMG hardware limits (C-3 11-bit period floor, 59.73 Hz VBlank timing).",
    applicable_formats=("uge", "lsdj", "fur", "dmf"),
)
register_lint_target(
    "ym2612_psg",
    _check_ym2612_psg,
    description="Mega Drive / Genesis YM2612 + SN76489 constraints (FM6/DAC conflicts, Ch3 ext/CSM, SSG-EG, PCM ROM budget, PSG A-2 floor).",
    applicable_formats=("fur", "dmf"),
)
register_lint_target(
    "gt2_standard",
    _check_gt2_standard,
    description="GoatTracker 2 standard C64 playroutine constraints (table bounds, multi-speed raster CPU, hard-restart ADSR bug, 208 patterns).",
    applicable_formats=("goattracker",),
)
register_lint_target(
    "sid_hardware",
    _check_sid_hardware,
    description="Commodore 64 MOS 6581/8580 SID constraints (3-voice single SID, frequency bounds, combined waveforms, PAL/NTSC clock).",
    applicable_formats=("goattracker", "fur", "dmf"),
)
register_lint_target(
    "arkos_psg",
    _check_arkos_psg,
    description="Arkos Tracker / AY-3-8912 / YM2149F PSG budgets (multi-PSG expansion, digidrum RAM budget, >60 Hz raster replay).",
    applicable_formats=("arkos", "vt2", "fur", "dmf"),
)


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def _normalize_targets(target: str | Sequence[str], *, include_general: bool) -> tuple[str, ...]:
    raw_list: list[str]
    if isinstance(target, str):
        raw_list = [t.strip().lower() for t in target.split(",") if t.strip()]
    elif isinstance(target, Sequence):
        raw_list = [str(t).strip().lower() for t in target if str(t).strip()]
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
