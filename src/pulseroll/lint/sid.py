"""Commodore 64 SID and GoatTracker 2 playroutine lint profiles (``gt2_standard``, ``sid_hardware``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..formats.dmf.systems import DMF_SYSTEM_C64_6581, DMF_SYSTEM_C64_8580
from ..formats.furnace.chips import FUR_CHIP_C64_PCM, FUR_SID_CHIP_IDS
from ..types import Track
from .helpers import (
    _fur_chips,
    _incompatible_diag,
    _is_sid_song,
    _iter_order_cells,
    _parse_semitone_safe,
)
from .models import LintDiagnostic, LintLocation, LintSeverity

if TYPE_CHECKING:
    from ..song import Song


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
    if song.FORMAT_NAME in ("goattracker", "sf2"):
        return set(range(song.subsongs[0].n_channels)) if song.subsongs else set()
    if song.FORMAT_NAME == "dmf":
        return {0, 1, 2} if int(getattr(song, "system_id", 0)) in (DMF_SYSTEM_C64_8580, DMF_SYSTEM_C64_6581) else set()
    if song.FORMAT_NAME == "fur":
        chans: set[int] = set()
        offset = 0
        for chip in _fur_chips(song):
            cid = int(getattr(chip, "chip_id", 0))
            ch_count = int(getattr(chip, "channels", 0) or 0)
            if cid == FUR_CHIP_C64_PCM:
                # Local 0..2 are SID voices; local 3 is PCM
                chans.update(range(offset, offset + min(3, ch_count)))
            elif cid in FUR_SID_CHIP_IDS:
                chans.update(range(offset, offset + ch_count))
            offset += ch_count
        return chans
    return set()


def _check_sid_hardware(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_sid_song(song):
        return _incompatible_diag("sid_hardware", song, "a Commodore 64 SID module (.sng, .sf2, Furnace SID, or DMF C64)")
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
            if song.FORMAT_NAME in ("goattracker", "sf2")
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
    elif song.FORMAT_NAME == "sf2":
        get_tbl = getattr(song, "get_table", None)
        wave_tbl = get_tbl("Wave") if callable(get_tbl) else None
        if wave_tbl is not None:
            for row in getattr(wave_tbl, "rows", ()):
                if not row:
                    continue
                wave = int(row[0])
                if wave == 0x7F:
                    continue
                if 0x10 <= wave <= 0xFF:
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
                location=LintLocation(
                    section="wave_table" if song.FORMAT_NAME in ("goattracker", "sf2") else "instruments"
                ),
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
                location=LintLocation(
                    section="wave_table" if song.FORMAT_NAME in ("goattracker", "sf2") else "instruments"
                ),
            )
        )
    return diags


