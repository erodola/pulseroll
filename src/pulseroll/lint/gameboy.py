"""Game Boy hardware and driver lint profiles (``hugedriver``, ``lsdj_sram``, ``dmg_hardware``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..formats.dmf.systems import DMF_SYSTEM_GB
from ..formats.furnace.chips import FUR_CHIP_GB
from .helpers import (
    _fur_chip_at_channel,
    _incompatible_diag,
    _is_gb_song,
    _iter_order_cells,
    _iter_order_rows,
    _normalize_gb_effect_code,
    _parse_semitone_safe,
)
from .models import LintDiagnostic, LintLocation

if TYPE_CHECKING:
    from ..song import Song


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
        return ch if int(getattr(song, "system_id", 0)) == DMF_SYSTEM_GB and 0 <= ch <= 3 else None
    if song.FORMAT_NAME == "fur":
        info = _fur_chip_at_channel(song, ch)
        if info is not None and info[0] == FUR_CHIP_GB:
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
        noise_shift_count = 0
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            gb_ch = _gb_local_channel(song, ch)
            if gb_ch is None:
                continue
            if gb_ch == 3:
                if song.FORMAT_NAME == "uge" and noise_shift_count < 16:
                    semi = _parse_semitone_safe(cell.note)
                    if semi is not None:
                        note_code = semi - 36  # C-3 == 0 in hUGETracker
                        if 0 <= note_code <= 3:
                            noise_shift_count += 1
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="DMG002",
                                    target="dmg_hardware",
                                    message=(
                                        f"CH4 noise note {cell.note} maps to NR43 clock shift 14/15 "
                                        "(unclocked silent LFSR on DMG hardware)."
                                    ),
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                                    suggestion="Use E-3 or higher on CH4 noise.",
                                )
                            )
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


