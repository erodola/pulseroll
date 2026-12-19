"""FurnaceSong: format-faithful Furnace (.fur) chip-tracker song handler."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import BinaryIO

from ..._validation import HEX_DIGITS_UPPER, parse_note, semitone_to_note, validate_int, validate_note
from ...effects import Effect
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls
from ...timing import EventKind, LoopRules, TimingEvent, TimingSetup
from ...types import Cell, RawBlock, Subsong
from ...views import CellView
from .blocks import (
    CANONICAL_FUR_VERSION,
    FurnaceSubsong,
    load_furnace_into,
    serialize_furnace,
)
from .chips import (
    CHIP_TABLE,
    FUR_CHIP_5E01,
    FUR_CHIP_FDS,
    FUR_CHIP_GB,
    FUR_CHIP_MMC5,
    FUR_CHIP_NES,
    FUR_CHIP_PCE,
    FUR_CHIP_SN76489,
    FUR_CHIP_T6W28,
    FUR_CHIP_VRC6,
    LEGACY_COMPOUND_CHIPS,
    FurnaceChip,
    chip_name,
    expand_legacy_chip,
)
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
    _FLOAT32_DIFF_FIELDS = frozenset({"tuning", "master_volume"})
    _SUBSONG_DIFF_SKIP = frozenset()
    _SUBSONG_FLOAT32_DIFF_FIELDS = frozenset({"tick_hz"})

    def __init__(
        self,
        *,
        chips: Sequence[FurnaceChip | int] | None = None,
        n_rows: int = 64,
        title: str = "",
        author: str = "",
        system: str = "",
        tick_hz: float = 60.0,
        speeds: Sequence[int] = (6,),
        compressed: bool = True,
    ) -> None:
        chip_list: list[FurnaceChip] = []
        if chips is None:
            chip_list = [FurnaceChip(chip_id=0x06, channels=5)]
        else:
            for item in chips:
                if isinstance(item, FurnaceChip):
                    chip_list.append(item)
                elif isinstance(item, int) and not isinstance(item, bool):
                    if item in CHIP_TABLE:
                        chip_list.append(FurnaceChip(chip_id=item, channels=CHIP_TABLE[item][1]))
                    elif item in LEGACY_COMPOUND_CHIPS:
                        for sub_id, sub_ch in expand_legacy_chip(item):
                            chip_list.append(FurnaceChip(chip_id=sub_id, channels=sub_ch))
                    else:
                        raise ValueError(
                            f"Unknown Furnace chip_id 0x{item:02X}; pass FurnaceChip(chip_id=..., channels=...) explicitly."
                        )
                else:
                    raise TypeError(
                        f"FurnaceSong chips entries must be FurnaceChip or int, got {type(item).__name__}."
                    )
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
                time_base=base.time_base,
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

    def _resolve_channel_chip(self, channel: int) -> tuple[int, int, int] | None:
        """Return ``(chip_id, local_channel, chip_channel_count)`` for ``channel``, or ``None``."""
        offset = 0
        for chip in self.chips:
            if offset <= channel < offset + chip.channels:
                return chip.chip_id, channel - offset, chip.channels
            offset += chip.channels
        return None

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx
        resolved = self._resolve_channel_chip(channel)
        if resolved is not None:
            return chip_name(resolved[0])
        return self.system or None

    def _ascii_channel_headers(self, sub: Subsong, channels: Sequence[int]) -> list[str] | None:
        short_names = sub.channel_short_names if isinstance(sub, FurnaceSubsong) else []
        out: list[str] = []
        for ch in channels:
            if 0 <= ch < len(sub.channel_names) and sub.channel_names[ch].strip():
                out.append(sub.channel_names[ch].strip())
            elif 0 <= ch < len(short_names) and short_names[ch].strip():
                out.append(short_names[ch].strip())
            else:
                resolved = self._resolve_channel_chip(ch)
                if resolved is not None:
                    out.append(f"{chip_name(resolved[0])} {resolved[1] + 1}")
                else:
                    out.append(f"Ch {ch}")
        return out or None

    def _normalize_midi_volume(self, subsong_idx: int, channel: int, volume: int, scale: int) -> int:
        del subsong_idx
        ceiling: int | None = None
        resolved = self._resolve_channel_chip(channel)
        if resolved is not None:
            cid, local_ch, _ch_cnt = resolved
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
        eff_scale = scale if ceiling is None else ceiling
        return super()._normalize_midi_volume(0, channel, volume, eff_scale)

    def _resolve_event_pitch(
        self,
        subsong_idx: int,
        channel: int,
        raw_note: str,
        transpose: int,
        instrument: int | None,
    ) -> tuple[str, int | None]:
        del subsong_idx, instrument
        parsed = parse_note(raw_note)
        if parsed is None:
            return raw_note, None
        semi, octave = parsed
        abs_semi = octave * 12 + semi + transpose
        eff_note = semitone_to_note(abs_semi)
        shift = 0
        resolved = self._resolve_channel_chip(channel)
        if resolved is not None:
            cid, local_ch, _ch_cnt = resolved
            if cid == FUR_CHIP_SN76489 and local_ch < 3:  # SN76489 tone channels only (not Noise or T6W28)
                shift = 24
            elif (
                (cid in (FUR_CHIP_NES, FUR_CHIP_5E01) and local_ch in (0, 1))  # NES / 5E01 Pulse 1 & 2
                or (cid == FUR_CHIP_VRC6 and local_ch in (0, 1, 2))            # VRC6 Pulse 1 & 2, Saw
                or (cid == FUR_CHIP_MMC5 and local_ch in (0, 1))               # MMC5 Pulse 1 & 2
                or cid == FUR_CHIP_FDS                                         # Furnace FDS (+12 st; A-4 = 880 Hz)
                or cid == FUR_CHIP_PCE                                         # PC Engine HuC6280
            ):
                shift = 12
            elif cid == FUR_CHIP_GB and local_ch == 2:  # DMG Wave CH3
                shift = -12
        midi = abs_semi + 12 + shift
        return eff_note, midi if 0 <= midi <= 127 else None

    def _is_percussion_channel(self, subsong_idx: int, channel: int) -> bool:
        del subsong_idx
        resolved = self._resolve_channel_chip(channel)
        if resolved is None:
            return False
        cid, local_ch, ch_cnt = resolved
        if cid in (FUR_CHIP_NES, FUR_CHIP_5E01):  # NES / 5E01 Noise, DPCM
            return local_ch in (3, 4)
        if cid in (FUR_CHIP_SN76489, FUR_CHIP_GB, FUR_CHIP_T6W28):  # SN76489 / GB / T6W28 Noise
            return local_ch == 3
        if cid in (0x8E, 0xB7, 0xC4, 0x9E, 0xDE, 0xC5):  # YM2608 / YM2610B rhythm
            n_fm = 6 if cid in (0x8E, 0x9E) else (9 if cid in (0xB7, 0xDE) else 10)
            return n_fm + 3 <= local_ch < n_fm + 9
        if cid in (0xA5, 0xA6, 0xC2):  # YM2610 ADPCM-A rhythm
            n_fm = 4 if cid == 0xA5 else (7 if cid == 0xA6 else 8)
            return n_fm + 3 <= local_ch < n_fm + 9
        if cid in (0xA2, 0xA3, 0xA4, 0xA7, 0xAF, 0xB3):  # OPL/OPLL Drums
            return local_ch >= ch_cnt - 5
        return False

    def _gm_percussion_key(self, subsong_idx: int, channel: int, pitch: int) -> int:
        del subsong_idx
        resolved = self._resolve_channel_chip(channel)
        if resolved is not None:
            cid, local_ch, ch_cnt = resolved
            if cid in (0x8E, 0xB7, 0xC4, 0x9E, 0xDE, 0xC5):
                n_fm = 6 if cid in (0x8E, 0x9E) else (9 if cid in (0xB7, 0xDE) else 10)
                idx = local_ch - (n_fm + 3)
                if 0 <= idx < 6:
                    return (36, 38, 49, 42, 45, 37)[idx]  # BD, SD, TOP, HH, TOM, RIM
            elif cid in (0xA5, 0xA6, 0xC2):
                n_fm = 4 if cid == 0xA5 else (7 if cid == 0xA6 else 8)
                idx = local_ch - (n_fm + 3)
                if 0 <= idx < 6:
                    return (36, 38, 49, 42, 45, 37)[idx]
            elif cid in (0xA2, 0xA3, 0xA4, 0xA7, 0xAF, 0xB3):
                idx = local_ch - (ch_cnt - 5)
                if 0 <= idx < 5:
                    return (36, 38, 45, 49, 42)[idx]  # BD, SD, TOM, TOP, HH
        return pitch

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

        # Non-groove mode: 1-slot speeds never expand to 2 slots (Furnace v139+).
        if len(sub.speeds) == 1:
            return False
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
            # For 3+ speed slots, even paired 09xx+0Fxx only mutates slot 0, leaving slots 1..N-1 unchanged.
            return True
        return unpaired_or_mismatch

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
        init_speeds = tuple(sub.speeds)
        base_speeds: list[int] = list(init_speeds) if init_speeds else [6]
        speed_count = len(base_speeds)
        in_groove = False

        def _rows_for(order_idx: int) -> int:
            return sub.n_rows

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            nonlocal speed_count, in_groove
            fxs = self._collect_row_effects(sub, order_idx, row, skip_codes=frozenset({".."}))
            if not fxs:
                return []
            if not has_grooves:
                return extract_timing_events(
                    fxs,
                    has_grooves=False,
                    speed_count=len(base_speeds),
                )
            # In Furnace 0.6.8.3 groove mode: 09xx activates grooves[xx] without overwriting
            # sub.speeds; a subsequent 0Fxx exits groove mode and mutates sub.speeds in-place.
            out_events: list[TimingEvent] = []
            for fx in fxs:
                code = fx.code
                val = 0 if fx.param is None else fx.param
                if code == "09":
                    if 0 <= val < len(grooves_tuple) and grooves_tuple[val]:
                        in_groove = True
                        speed_count = len(grooves_tuple[val])
                        out_events.append(TimingEvent(EventKind.SET_GROOVE, arg=val))
                elif code == "0F":
                    if val >= 1:
                        n_base = len(base_speeds)
                        if n_base == 2:
                            base_speeds[1] = val
                        else:
                            base_speeds[0] = val
                        if in_groove:
                            was_len = speed_count
                            in_groove = False
                            speed_count = n_base
                            if was_len == n_base:
                                for slot_i, sp_v in enumerate(base_speeds):
                                    out_events.append(TimingEvent(EventKind.SET_SPEED, arg=sp_v, arg2=slot_i))
                            else:
                                out_events.append(TimingEvent(EventKind.SET_SPEED, arg=base_speeds[0], arg2=-1))
                                for slot_i in range(1, n_base):
                                    out_events.append(
                                        TimingEvent(EventKind.SET_SPEED, arg=base_speeds[slot_i], arg2=slot_i)
                                    )
                        else:
                            slot = 1 if n_base == 2 else (0 if n_base >= 3 else -1)
                            out_events.append(TimingEvent(EventKind.SET_SPEED, arg=val, arg2=slot))
                else:
                    out_events.extend(
                        extract_timing_events(
                            [fx],
                            has_grooves=True,
                            speed_count=speed_count,
                        )
                    )
            return out_events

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
            state_key=(lambda: (tuple(base_speeds), in_groove)) if has_grooves else None,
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
        filename: str | os.PathLike[str] | None = None,
    ) -> None:
        raw = self._read_source_bytes(source, filename=filename)
        load_furnace_into(self, raw, max_decompressed_bytes=self._max_decompressed_bytes)

    def to_bytes(self, *, format_version: int | None = None) -> bytes:
        return serialize_furnace(self, format_version=format_version)
