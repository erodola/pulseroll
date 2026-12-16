"""FurnaceSong: format-faithful Furnace (.fur) chip-tracker song handler."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import BinaryIO

from ..._validation import HEX_DIGITS_UPPER, validate_int, validate_note
from ...effects import Effect
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls
from ...timing import LoopRules, TimingEvent, TimingSetup
from ...types import Cell, RawBlock
from ...views import CellView
from .blocks import (
    CANONICAL_FUR_VERSION,
    FurnaceSubsong,
    load_furnace_into,
    serialize_furnace,
)
from .chips import FurnaceChip, chip_name
from .effects import FURNACE_GLOBAL_EFFECTS, decode_furnace_effect, extract_timing_events
from .instruments import FurnaceInstrument, FurnaceSample, FurnaceWavetable

__all__ = ["FurnaceSong", "FurnaceSubsong"]


class FurnaceSong(Song):
    """Furnace ``.fur`` multi-chip tracker module."""

    FORMAT_NAME = "fur"
    FILE_EXTENSIONS = (".fur",)
    MAX_EFFECT_COLUMNS = 8
    EFFECT_CODE_WIDTH = 2
    ALLOW_MISSING_EFFECT_PARAM = True
    MIN_SEMITONE = -60   # C--5
    MAX_SEMITONE = 119   # B-9
    ALLOWED_SPECIAL_NOTES = frozenset({"off", "release", "macro_release"})
    MIN_VOLUME = 0
    MAX_VOLUME = 255
    GLOBAL_EFFECT_CODES = FURNACE_GLOBAL_EFFECTS
    _EFFECT_DECODER = staticmethod(decode_furnace_effect)
    MAX_INSTRUMENTS = 256
    _DIFF_SKIP = frozenset({
        "format_version",
        "compressed",
        "compat_flags_raw",
        "asset_dirs_raw",
        "unknown_elements",
    })

    def __init__(
        self,
        *,
        chips: Sequence[FurnaceChip] | None = None,
        n_rows: int = 64,
        title: str = "",
        author: str = "",
        system: str = "",
        tick_hz: float = 60.0,
        speeds: Sequence[int] = (6,),
        compressed: bool = True,
    ) -> None:
        chip_list = list(chips) if chips is not None else [FurnaceChip(chip_id=0x06, channels=5)]
        n_channels = validate_int(sum(c.channels for c in chip_list), min_value=1, max_value=255, name="n_channels")
        rows = validate_int(n_rows, min_value=1, max_value=256, name="n_rows")
        spd_list = list(speeds)
        if not (1 <= len(spd_list) <= 16):
            raise ValueError(f"Furnace speed pattern length must be 1..16, got {len(spd_list)}.")
        super().__init__(
            n_channels=n_channels,
            n_rows=rows,
            title=title,
            author=author,
            system=system,
            tracker="Furnace",
            tick_hz=tick_hz,
            speeds=spd_list,
        )
        self.subsongs = [
            FurnaceSubsong(
                n_channels,
                n_rows=rows,
                tick_hz=tick_hz,
                speeds=spd_list,
            )
        ]
        self.format_version: int = CANONICAL_FUR_VERSION
        self.compressed: bool = compressed
        self.chips: list[FurnaceChip] = chip_list
        self.category: str = ""
        self.title_jp: str = ""
        self.author_jp: str = ""
        self.system_jp: str = ""
        self.category_jp: str = ""
        self.comment: str = ""
        self.tuning: float = 440.0
        self.auto_system: bool = True
        self.master_volume: float = 1.0
        self.patchbay: list[int] = []
        self.auto_patchbay: bool = True
        self.grooves: list[list[int]] = []
        self.instruments: list[FurnaceInstrument] = []
        self.wavetables: list[FurnaceWavetable] = []
        self.samples: list[FurnaceSample] = []
        self.compat_flags_raw: RawBlock | None = None
        self.asset_dirs_raw: list[RawBlock | None] = []
        self.unknown_elements: list[tuple[int, list[RawBlock]]] = []

    def add_subsong(self, name: str = "") -> int:
        if not isinstance(name, str):
            raise TypeError(f"Expected str for subsong name, got {type(name).__name__}.")
        if len(self.subsongs) >= 256:
            raise ValueError("Furnace supports at most 256 subsongs.")
        base = self.subsong
        if isinstance(base, FurnaceSubsong):
            new_sub = FurnaceSubsong(
                base.n_channels,
                n_rows=base.n_rows,
                name=name,
                tick_hz=base.tick_hz,
                speeds=list(base.speeds),
                effect_columns=list(base.effect_columns),
                highlight_a=base.highlight_a,
                highlight_b=base.highlight_b,
                channel_names=list(base.channel_names),
                channel_enabled=list(base.channel_enabled),
                arp_len=base.arp_len,
                effect_divider=base.effect_divider,
                virtual_tempo_num=base.virtual_tempo_num,
                virtual_tempo_den=base.virtual_tempo_den,
                channel_collapsed=list(base.channel_collapsed),
                channel_short_names=list(base.channel_short_names),
                channel_colors=list(base.channel_colors),
            )
        else:
            new_sub = FurnaceSubsong(
                base.n_channels,
                n_rows=base.n_rows,
                name=name,
                tick_hz=base.tick_hz,
                speeds=list(base.speeds),
                effect_columns=list(base.effect_columns),
            )
        self.subsongs.append(new_sub)
        return len(self.subsongs) - 1

    def _validate_note_value(self, note: object) -> str:
        if isinstance(note, str) and note.startswith("FREQ:"):
            digits = note[5:]
            if digits and digits.isascii() and digits.isdigit():
                raw_val = int(digits)
                if 0 <= raw_val <= 0xFFFFFFFF:
                    return f"FREQ:{raw_val}"
            raise ValueError(f"Invalid raw frequency note {note!r}.")
        return validate_note(
            note,
            min_semitone=self.MIN_SEMITONE,
            max_semitone=self.MAX_SEMITONE,
            allowed_special=self.ALLOWED_SPECIAL_NOTES,
            allow_empty=True,
        )

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        if fx.code == "..":
            if fx.param is None:
                raise ValueError("Furnace effect '....' is empty; pass None to clear.")
            return fx
        if len(fx.code) != 2 or not all(ch in HEX_DIGITS_UPPER for ch in fx.code):
            raise ValueError(f"Furnace effect code must be 2 hex digits or '..', got {fx.code!r}.")
        return fx

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx
        offset = 0
        for chip in self.chips:
            if offset <= channel < offset + chip.channels:
                return chip_name(chip.chip_id)
            offset += chip.channels
        return self.system or None

    def _normalize_midi_volume(self, subsong_idx: int, channel: int, volume: int, scale: int) -> int:
        del subsong_idx
        ceiling: int | None = None
        offset = 0
        for chip in self.chips:
            if offset <= channel < offset + chip.channels:
                cid = chip.chip_id
                local_ch = channel - offset
                if cid in (
                    0x03, 0x04, 0x06, 0x07, 0x47, 0x80, 0x84, 0x85, 0x86,
                    0x88, 0x89, 0x8B, 0x8C, 0x94, 0x96, 0x97, 0x9D, 0xA1,
                    0xA7, 0xB4, 0xBF, 0xE2, 0xE9, 0xF0, 0xF1, 0xF5,
                ):
                    ceiling = 15
                elif cid in (0x05, 0x8A, 0x9A, 0xB9):
                    ceiling = 31
                elif cid == 0x81:
                    ceiling = 64
                elif cid in (0x8F, 0x90, 0x91, 0x9C, 0xA2, 0xA3, 0xA4, 0xAC):
                    ceiling = 63
                elif cid in (0xB2, 0xB3):
                    n_fm = 9 if cid == 0xB2 else 11
                    ceiling = 63 if local_ch < n_fm else 255
                elif cid in (0xAE, 0xAF):
                    n_fm = 18 if cid == 0xAE else 20
                    ceiling = 63 if local_ch < n_fm else 127
                elif cid in (
                    0x01, 0x82, 0x83, 0x87, 0x92, 0x98, 0x9B, 0xA0, 0xA8, 0xB0,
                    0xBD, 0xBE, 0xC1, 0xCC, 0xCE, 0xCF, 0xD0, 0xD1, 0xD6,
                    0xDD, 0xDF, 0xE1,
                ):
                    ceiling = 127
                elif cid in (0x8D, 0xB6, 0xC3):
                    n_fm = 3 if cid == 0x8D else (6 if cid == 0xB6 else 7)
                    ceiling = 127 if local_ch < n_fm else 15
                elif cid in (0x8E, 0xB7, 0xC4, 0x9E, 0xDE, 0xC5):
                    n_fm = 6 if cid in (0x8E, 0x9E) else (9 if cid in (0xB7, 0xDE) else 10)
                    if local_ch < n_fm:
                        ceiling = 127
                    elif local_ch < n_fm + 3:
                        ceiling = 15
                    elif local_ch < n_fm + 9:
                        ceiling = 31
                    else:
                        ceiling = 255
                elif cid in (0xA5, 0xA6, 0xC2):
                    n_fm = 4 if cid == 0xA5 else (7 if cid == 0xA6 else 8)
                    if local_ch < n_fm:
                        ceiling = 127
                    elif local_ch < n_fm + 3:
                        ceiling = 15
                    elif local_ch < n_fm + 9:
                        ceiling = 31
                    else:
                        ceiling = 255
                elif cid in (0x95, 0xB5, 0xB8, 0xC0, 0xD2, 0xDA, 0xDC, 0xE0):
                    ceiling = 255
                break
            offset += chip.channels
        eff_scale = scale if ceiling is None else ceiling
        return super()._normalize_midi_volume(0, channel, volume, eff_scale)

    def _extract_midi_pitch_bend(self, ev: NoteEvent) -> int | None:
        for fx in reversed(ev.effects):
            if fx.code.upper() == "E5" and fx.param is not None and 0 <= fx.param <= 0xFF:
                return self._fine_pitch_param_to_bend(fx.param)
        return None

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        delay: int | None = None
        cut: int | None = None
        release: int | None = None
        tone_porta = False
        legato_set: bool | None = None
        for fx in cell.effects:
            if fx is None or fx.code == "..":
                continue
            code = fx.code.upper()
            val = 0 if fx.param is None else fx.param
            if code == "ED":
                delay = val
            elif code == "EC":
                cut = val
            elif code in ("FC", "E7"):
                release = val
            elif code == "EA":
                legato_set = val != 0
            elif code == "03":
                tone_porta = val > 0
        return _CellNoteControls(
            note_delay=delay,
            note_cut=cut,
            note_release=release,
            tone_portamento=tone_porta,
            legato_set=legato_set,
        )

    def _has_asymmetric_slot_speeds(self, subsong_idx: int, *, has_grooves: bool) -> bool:
        """Return True if single-slot 09xx/0Fxx updates can observe or create asymmetric speed slots."""
        sub = self.subsongs[subsong_idx]
        if len(set(sub.speeds)) > 1:
            return True
        if has_grooves:
            # In groove mode, 09xx selects a groove (resetting phase), while 0Fxx mutates slot 1 if >=2 slots.
            multi_slot = len(sub.speeds) >= 2 or any(len(g) >= 2 for g in self.grooves)
            if not multi_slot:
                return False
            for _ch, _tid, tr in sub.iter_unique_tracks():
                for _r, cell in tr.iter_nonempty():
                    for fx in cell.effects:
                        if fx is not None and fx.code == "0F" and (fx.param or 0) >= 1:
                            return True
            return False

        # Non-groove mode: scan per-(order, row) 09xx/0Fxx pairs across referenced orders.
        any_09 = False
        unpaired_or_mismatch = False
        all_vals: set[int] = set(sub.speeds)
        n_ch = sub.n_channels
        tracks_banks = sub.tracks
        for o in range(sub.n_orders):
            row_speed_fx: dict[int, list[tuple[str, int]]] = {}
            for ch in range(n_ch):
                tid = sub.orders[o, ch]
                track = tracks_banks[ch].get(tid)
                if track is None:
                    continue
                for r, cell in track.iter_nonempty():
                    if not cell.effects:
                        continue
                    for fx in cell.effects:
                        if fx is None or fx.param is None:
                            continue
                        if fx.code == "09" and fx.param >= 1:
                            any_09 = True
                            all_vals.add(fx.param)
                            row_speed_fx.setdefault(r, []).append(("09", fx.param))
                        elif fx.code == "0F" and fx.param >= 1:
                            all_vals.add(fx.param)
                            row_speed_fx.setdefault(r, []).append(("0F", fx.param))
            for items in row_speed_fx.values():
                v09: int | None = None
                v0f: int | None = None
                for code, val in items:
                    if code == "09":
                        v09 = val
                    else:
                        v0f = val
                if v09 is None or v0f is None or v09 != v0f:
                    unpaired_or_mismatch = True
        if len(all_vals) <= 1:
            return False
        if len(sub.speeds) >= 3:
            # For 3+ speed slots, even paired 09xx+0Fxx only mutates slots 0 and 1, leaving slot 2+ asymmetric.
            return True
        if not any_09 and len(sub.speeds) == 1:
            return False
        return unpaired_or_mismatch

    def _can_init_two_slot_from(self, subsong_idx: int, start_order: int) -> bool:
        """Return True when a 1-speed non-groove song merges into 2-slot mode before any diverging unpaired 09/0F."""
        sub = self.subsongs[subsong_idx]
        if len(sub.speeds) != 1 or self.grooves:
            return False
        n_orders = sub.n_orders
        n_rows = sub.n_rows
        if n_orders <= 0 or n_rows <= 0:
            return False
        init_speed = sub.speeds[0]
        order = start_order if 0 <= start_order < n_orders else 0
        restart = sub.restart_order if 0 <= sub.restart_order < n_orders else 0
        row = 0
        visited: set[tuple[int, int]] = set()
        sim_seen_09 = False
        steps = 0
        while steps < 250_000:
            pos = (order, row)
            if pos in visited:
                return True
            visited.add(pos)
            steps += 1
            fxs = self._collect_row_effects(sub, order, row, skip_codes=frozenset({".."}))
            if fxs:
                v09: int | None = None
                v0f: int | None = None
                jump_target: int | None = None
                break_target: int | None = None
                halt = False
                for fx in fxs:
                    code = fx.code
                    val = 0 if fx.param is None else fx.param
                    if code == "09" and val >= 1:
                        v09 = val
                    elif code == "0F" and val >= 1:
                        v0f = val
                    elif code == "0B":
                        jump_target = val
                    elif code == "0D":
                        break_target = val
                    elif code == "FF":
                        halt = True
                if v09 is not None and v0f is not None:
                    # Paired 09xx+0Fyy merges 1-slot and 2-slot states only when landing on an even step index,
                    # because 1-slot does not advance groove_step before expansion while 2-slot advances every row.
                    return ((steps - 1) % 2) == 0
                if v09 is not None:
                    if v09 != init_speed:
                        return False
                    sim_seen_09 = True
                elif v0f is not None:
                    if v0f != init_speed:
                        return False
                    if sim_seen_09:
                        return ((steps - 1) % 2) == 0
                if halt:
                    return True
                if jump_target is not None:
                    order = jump_target if 0 <= jump_target < n_orders else restart
                    row = break_target if (break_target is not None and 0 <= break_target < n_rows) else 0
                    continue
                if break_target is not None:
                    order = order + 1 if order + 1 < n_orders else restart
                    row = break_target if 0 <= break_target < n_rows else 0
                    continue
            row += 1
            if row >= n_rows:
                row = 0
                order = order + 1 if order + 1 < n_orders else restart
        return False

    def _timing_setup_with_start(self, subsong_idx: int, start_order: int | None) -> TimingSetup:
        return self._timing_setup(subsong_idx, start_order_override=start_order)

    def _timing_setup(self, subsong_idx: int, *, start_order_override: int | None = None) -> TimingSetup:
        sub = self.subsongs[subsong_idx]
        vt_num = sub.virtual_tempo_num if isinstance(sub, FurnaceSubsong) else 150
        vt_den = sub.virtual_tempo_den if isinstance(sub, FurnaceSubsong) else 150
        has_grooves = bool(self.grooves)
        grooves_tuple = tuple(tuple(g) for g in self.grooves)
        eff_start = sub.start_order if start_order_override is None else start_order_override
        slot_parity = self._has_asymmetric_slot_speeds(subsong_idx, has_grooves=has_grooves)
        promote_init = (
            slot_parity
            and not has_grooves
            and len(sub.speeds) == 1
            and self._can_init_two_slot_from(subsong_idx, eff_start)
        )
        init_speeds = (sub.speeds[0], sub.speeds[0]) if promote_init else tuple(sub.speeds)
        state = {"speed_count": len(init_speeds), "seen_09": promote_init}

        def _rows_for(order_idx: int) -> int:
            return sub.n_rows

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            fxs = self._collect_row_effects(sub, order_idx, row, skip_codes=frozenset({".."}))
            if not fxs:
                return []
            events = extract_timing_events(
                fxs,
                has_grooves=has_grooves,
                speed_count=int(state["speed_count"]),
                seen_09=bool(state["seen_09"]),
            )
            if not has_grooves:
                has_09_nonzero = any(fx.code == "09" and (fx.param or 0) >= 1 for fx in fxs)
                has_09_any = has_09_nonzero or any(fx.code == "09" for fx in fxs)
                if has_09_nonzero:
                    state["seen_09"] = True
                if (bool(state["seen_09"]) or has_09_any) and any(
                    fx.code == "0F" and (fx.param or 0) >= 1 for fx in fxs
                ):
                    if int(state["speed_count"]) < 2:
                        state["speed_count"] = 2
            else:
                for fx in fxs:
                    if fx.code == "09":
                        val = 0 if fx.param is None else fx.param
                        if 0 <= val < len(grooves_tuple):
                            state["speed_count"] = len(grooves_tuple[val])
            return events

        need_state_key = slot_parity and not promote_init and (not has_grooves) and len(init_speeds) < 2
        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=_rows_for,
            row_events=_row_events,
            tick_hz=sub.tick_hz,
            speeds=init_speeds,
            grooves=grooves_tuple,
            virtual_tempo=(max(1, vt_num), max(1, vt_den)),
            start_order=eff_start,
            restart_order=sub.restart_order,
            loop_rules=LoopRules(reset_loops_on_order_change=True),
            state_key=(
                (lambda: (int(state["speed_count"]) >= 2) or bool(state["seen_09"]))
                if need_state_key
                else None
            ),
            slot_parity_sensitive=slot_parity,
        )

    def export_instrument(self, index: int) -> FurnaceInstrument:
        """Return a standalone deep copy of the instrument at 0-based ``index``."""
        import copy

        if not self.instruments:
            raise IndexError("FurnaceSong has no instruments.")
        idx = validate_int(index, min_value=0, name="index")
        if idx >= len(self.instruments):
            raise IndexError(f"FurnaceSong instrument index {idx} out of range (0..{len(self.instruments) - 1}).")
        return copy.deepcopy(self.instruments[idx])

    def import_instrument(self, inst: FurnaceInstrument, *, index: int | None = None) -> int:
        """Import a :class:`FurnaceInstrument` into this song and return its 0-based slot index.

        When ``index`` is ``None``, appends a new slot (up to ``MAX_INSTRUMENTS``).
        When ``index`` is provided, replaces ``instruments[index]`` (or appends if ``index == len``).
        """
        import copy

        if not isinstance(inst, FurnaceInstrument):
            raise TypeError(f"Expected FurnaceInstrument, got {type(inst).__name__}.")
        cloned = copy.deepcopy(inst)
        if index is None:
            if len(self.instruments) >= self.MAX_INSTRUMENTS:
                raise ValueError(f"FurnaceSong instrument count cannot exceed {self.MAX_INSTRUMENTS}.")
            self.instruments.append(cloned)
            return len(self.instruments) - 1
        idx = validate_int(index, min_value=0, max_value=min(len(self.instruments), self.MAX_INSTRUMENTS - 1), name="index")
        if idx == len(self.instruments):
            self.instruments.append(cloned)
        else:
            self.instruments[idx] = cloned
        return idx

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        raw = self._read_source_bytes(source, filename=filename)
        load_furnace_into(self, raw)

    def to_bytes(self, *, format_version: int | None = None) -> bytes:
        return serialize_furnace(self, format_version=format_version)
