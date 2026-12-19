"""Pure-Python hardware and sound-driver constraint linter for pulseroll songs.

Provides pluggable rule profiles for real-world chiptune hardware and homebrew
sound drivers:

- ``general`` — universal structural hygiene (all 14 formats)
- ``famitone2`` — Shiru's FamiTone2 NES driver (``text2data`` parity)
- ``ggsound`` — Gradual Games Sound Engine / NESmaker (``ft_txt_to_asm.py`` parity)
- ``famistudio`` — FamiStudio Sound Engine (NES)
- ``nes_hardware`` — NES 2A03 / DPCM hardware constraints
- ``hugedriver`` — SuperDisk's hUGEDriver / GB Studio (Game Boy)
- ``lsdj_sram`` — Little Sound DJ 128 KiB SRAM / flashcart budgets
- ``dmg_hardware`` — Game Boy DMG hardware limits
- ``ym2612_psg`` — Mega Drive / Genesis YM2612 + SN76489 constraints
- ``gt2_standard`` — GoatTracker 2 C64 playroutine (``gt2reloc`` parity)
- ``sf2_standard`` — SID Factory II C64 driver limits (256B sequences/orderlists, 128 seqs, 32 insts, 64 cmds, tables)
- ``sid_hardware`` — Commodore 64 MOS 6581 / 8580 SID constraints
- ``arkos_psg`` — Arkos Tracker / AY-3-8912 / YM2149F multi-PSG budgets

Custom profiles can be registered at runtime via :func:`register_lint_target`.
"""


from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from .._validation import validate_bool, validate_int
from .gameboy import _check_dmg_hardware, _check_hugedriver, _check_lsdj_sram
from .general import _check_general
from .helpers import list_lint_targets, register_lint_target
from .megadrive import _check_ym2612_psg
from .models import (
    _REGISTRY,
    _SEVERITY_RANK,
    LintCheckFn,
    LintDiagnostic,
    LintLocation,
    LintReport,
    LintSeverity,
    LintTargetInfo,
)
from .nes import _check_famistudio, _check_famitone2, _check_ggsound, _check_nes_hardware
from .psg import _check_arkos_psg
from .sid import (
    _check_gt2_standard,
    _check_sf2_standard,
    _check_sid_hardware,
    _gt2_packed_pattern_bytes as _gt2_packed_pattern_bytes,
)

if TYPE_CHECKING:
    from ..song import Song

__all__ = [
    "LintCheckFn",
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


# ---------------------------------------------------------------------------
# Register built-in profiles
# ---------------------------------------------------------------------------

register_lint_target(
    "general",
    _check_general,
    description="Universal structural hygiene across all 14 formats (unreachable orders, unused assets, speed-0 hazards, OOB instruments).",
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
    "sf2_standard",
    _check_sf2_standard,
    description="SID Factory II C64 driver limits (<=256B packed sequences/orderlists, <=128 sequences, <=32 insts, <=64 commands, table bounds).",
    applicable_formats=("sf2",),
)
register_lint_target(
    "sid_hardware",
    _check_sid_hardware,
    description="Commodore 64 MOS 6581/8580 SID constraints (3-voice single SID, PAL B-7 overflow, combined/noise-lockup waveforms, PAL/NTSC clock).",
    applicable_formats=("goattracker", "sf2", "fur", "dmf"),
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
    from ..song import Song as _SongBase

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
