"""Universal structural hygiene lint profile (``general``)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..analysis import find_unreachable_orders, get_loop_info
from .helpers import _FUR_SAMPLE_INST_TYPES, _NON_TRIGGER, _fur_chips, _iter_order_cells
from .models import LintDiagnostic, LintLocation

if TYPE_CHECKING:
    from ..song import Song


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
    if fmt == "sf2":
        is_emp = getattr(inst, "is_empty", None)
        if callable(is_emp):
            return not bool(is_emp())
        return bool(getattr(inst, "name", "") or any(getattr(inst, "raw_bytes", ())))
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
    elif song.FORMAT_NAME in ("arkos", "sf2"):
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


