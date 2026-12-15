"""GoatTracker 2 (``.sng``) Commodore 64 SID song model."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import BinaryIO

from ..._validation import HEX_DIGITS_UPPER, validate_bool, validate_int
from ...effects import Effect
from ...song import Song
from ...timeline import _CellNoteControls, _SimulatedStep
from ...timing import TimingSetup, _check_step_limit, _PlaybackOutcome, _validate_playback_options
from ...types import Cell, Subsong, Track
from ...views import CellView, PlaybackRowView, SongDifference
from .codec import build_subsong_orders, load_goattracker_into, serialize_goattracker
from .effects import decode_goattracker_effect
from .instruments import (
    DEFAULT_GT_NTSC_HZ,
    DEFAULT_GT_PAL_HZ,
    DEFAULT_GT_PATTERN_ROWS,
    DEFAULT_GT_TEMPO,
    MAX_GT_INSTRUMENTS,
    MAX_GT_PATTERN_ROWS,
    MAX_GT_PATTERNS,
    MAX_GT_SONGS,
    GoatInstrument,
    GoatOrderList,
    GoatOrderStep,
    GoatTableEntry,
)

__all__ = ["GoatTrackerSong"]


class GoatTrackerSong(Song):
    """Commodore 64 SID GoatTracker 2 (``.sng``) module (``GTS2``–``GTS5``).

    Supports both standard 3-channel mono SID modules and 6-channel stereo
    dual-SID modules, multi-subsong subtunes (up to 32), native per-channel
    order lists with pattern repeats and sticky transposes, variable-length
    shared-pool patterns (1–128 rows, up to 208 patterns), 63 SID instruments,
    and the four global two-column synthesis tables (wave, pulse, filter, and
    speed). Modules are always serialized in canonical ``GTS5`` format.
    """

    FORMAT_NAME = "goattracker"
    FILE_EXTENSIONS = (".sng",)
    MIN_SEMITONE = 0   # C-0 (0x60)
    MAX_SEMITONE = 92  # G#7 (0xBC)
    ALLOWED_SPECIAL_NOTES = frozenset({"off", "keyon"})
    MAX_INSTRUMENTS = MAX_GT_INSTRUMENTS
    MIN_VOLUME = None
    MAX_VOLUME = None
    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    GLOBAL_EFFECT_CODES = frozenset({"E", "F"})
    _EFFECT_DECODER = staticmethod(decode_goattracker_effect)
    IMMUTABLE_SHARED_TRACK_ZERO = False
    MAX_EFFECT_COLUMNS = 1
    _DIFF_PROPERTIES = ("pal", "speed_multiplier")

    def __init__(
        self,
        *,
        n_channels: int = 3,
        n_rows: int = DEFAULT_GT_PATTERN_ROWS,
        pal: bool = True,
        speed_multiplier: int = 1,
    ) -> None:
        ch_count = validate_int(n_channels, name="n_channels")
        if ch_count not in (3, 6):
            raise ValueError(f"GoatTracker 2 supports 3 (mono) or 6 (stereo) channels, got {ch_count}.")
        rows = validate_int(n_rows, min_value=1, max_value=MAX_GT_PATTERN_ROWS, name="n_rows")
        pal_flag = validate_bool(pal, name="pal")
        mult = validate_int(speed_multiplier, min_value=1, max_value=16, name="speed_multiplier")

        super().__init__()
        self.system = "Commodore 64 Dual SID (6581/8580)" if ch_count == 6 else "Commodore 64 SID (6581/8580)"
        self.tracker = "GoatTracker 2"
        self.copyright: str = ""
        self._source_version: str = "GTS5"
        self._pal: bool = pal_flag
        self._speed_multiplier: int = mult

        self.instruments: list[GoatInstrument] = []
        self.wave_table: list[GoatTableEntry] = []
        self.pulse_table: list[GoatTableEntry] = []
        self.filter_table: list[GoatTableEntry] = []
        self.speed_table: list[GoatTableEntry] = []

        shared_pool: dict[int, Track] = {ch: Track(rows) for ch in range(ch_count)}
        ch_orders = [GoatOrderList(steps=[GoatOrderStep(ch)], loop_step=0) for ch in range(ch_count)]
        self.order_lists: list[list[GoatOrderList]] = [ch_orders]

        matrix, restart = build_subsong_orders(ch_orders, n_channels=ch_count)
        ch_names = [f"SID1 Ch{i + 1}" for i in range(3)]
        if ch_count == 6:
            ch_names.extend(f"SID2 Ch{i + 1}" for i in range(3))

        tick_hz = (DEFAULT_GT_PAL_HZ if pal_flag else DEFAULT_GT_NTSC_HZ) * mult
        self.subsongs = [
            Subsong(
                ch_count,
                n_rows=rows,
                orders=matrix,
                tracks=[shared_pool] * ch_count,
                shared_track_pool=True,
                effect_columns=[1] * ch_count,
                tick_hz=tick_hz,
                speeds=[DEFAULT_GT_TEMPO * mult],
                highlight_a=4,
                highlight_b=16,
                channel_names=ch_names,
                supports_transposes=True,
                restart_order=restart,
                max_track_idx=MAX_GT_PATTERNS - 1,
            )
        ]
        self.current_subsong = 0

    @property
    def source_version(self) -> str:
        """Original GoatTracker magic tag loaded from disk (``'GTS2'``–``'GTS5'``)."""
        return self._source_version

    @property
    def is_stereo(self) -> bool:
        """Return ``True`` for 6-channel dual-SID stereo modules."""
        return bool(self.subsongs) and self.subsongs[0].n_channels == 6

    @property
    def pal(self) -> bool:
        """PAL (``True``, 50 Hz base) vs NTSC (``False``, 60 Hz base) frame timing."""
        return self._pal

    @pal.setter
    def pal(self, value: bool) -> None:
        self._pal = validate_bool(value, name="pal")
        self._sync_subsong_timing()

    @property
    def speed_multiplier(self) -> int:
        """Multi-speed playback call rate multiplier (``1..16``; ``1`` = 1x, ``2`` = 2x)."""
        return self._speed_multiplier

    @speed_multiplier.setter
    def speed_multiplier(self, value: int) -> None:
        self._speed_multiplier = validate_int(value, min_value=1, max_value=16, name="speed_multiplier")
        self._sync_subsong_timing()

    def _sync_subsong_timing(self) -> None:
        base_hz = DEFAULT_GT_PAL_HZ if self._pal else DEFAULT_GT_NTSC_HZ
        tick_hz = base_hz * self._speed_multiplier
        default_speed = self._initial_tempo_register() + 1
        for sub in self.subsongs:
            sub.tick_hz = tick_hz
            sub.speeds = [default_speed]

    def _subsong_index(self, sub: Subsong) -> int:
        for i, candidate in enumerate(self.subsongs):
            if candidate is sub:
                return i
        raise ValueError("Subsong does not belong to this GoatTrackerSong.")

    @property
    def n_orders(self) -> int:
        """Number of order steps in the active subtune (synchronized with :attr:`order_lists`)."""
        return self._effective_n_orders(self.subsong)

    def diff(
        self,
        other: Song,
        *,
        buffers: bool = True,
        max_differences: int | None = None,
    ) -> list[SongDifference]:
        """Compare this song against ``other``, syncing order matrices from :attr:`order_lists` first."""
        for i in range(len(self.subsongs)):
            self.sync_orders_from_order_lists(subsong=i)
        if isinstance(other, GoatTrackerSong):
            for i in range(len(other.subsongs)):
                other.sync_orders_from_order_lists(subsong=i)
        return super().diff(other, buffers=buffers, max_differences=max_differences)

    def _effective_n_orders(self, sub: Subsong) -> int:
        sub_idx = self._subsong_index(sub)
        return max((len(ol.steps) for ol in self.order_lists[sub_idx]), default=0)

    def _channel_order_track(self, sub: Subsong, order_idx: int, channel: int) -> int | None:
        sub_idx = self._subsong_index(sub)
        ol = self.order_lists[sub_idx][channel]
        if 0 <= order_idx < len(ol.steps):
            return ol.steps[order_idx].pattern
        return None

    def _shared_pool(self) -> dict[int, Track]:
        return self.subsongs[0].tracks[0]

    def get_order_list(self, channel: int, *, subsong: int | None = None) -> GoatOrderList:
        """Return the native :class:`GoatOrderList` for ``channel`` in ``subsong``."""
        idx, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        return self.order_lists[idx][ch]

    def set_order_list(
        self,
        channel: int,
        order_list: GoatOrderList,
        *,
        subsong: int | None = None,
    ) -> None:
        """Replace the native :class:`GoatOrderList` for ``channel`` and sync ``subsong.orders``."""
        idx, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        if not isinstance(order_list, GoatOrderList):
            raise TypeError(f"Expected GoatOrderList, got {type(order_list).__name__}.")
        self.order_lists[idx][ch] = order_list.copy()
        self.sync_orders_from_order_lists(subsong=idx)

    def sync_orders_from_order_lists(self, *, subsong: int | None = None) -> None:
        """Rebuild ``subsong.orders``, ``restart_order``, and ``n_rows`` from :attr:`order_lists`."""
        idx, sub = self._resolve_subsong(subsong)
        ch_orders = self.order_lists[idx]
        matrix, restart = build_subsong_orders(ch_orders, n_channels=sub.n_channels)
        sub.orders = matrix
        sub.restart_order = restart
        pool = self._shared_pool()
        first_pat = ch_orders[0].steps[0].pattern if ch_orders[0].steps else 0
        if first_pat in pool:
            sub.n_rows = pool[first_pat].n_rows

    def add_subsong(self, name: str = "") -> int:
        """Append a new GoatTracker 2 subtune (up to 32) sharing the global pattern pool."""
        if not isinstance(name, str):
            raise TypeError(f"Expected str for name, got {type(name).__name__}.")
        if name:
            raise ValueError("GoatTracker 2 (.sng) does not support per-subsong names.")
        if len(self.subsongs) >= MAX_GT_SONGS:
            raise ValueError(f"GoatTracker 2 supports at most {MAX_GT_SONGS} subsongs.")
        base = self.subsongs[0]
        n_ch = base.n_channels
        shared_pool = self._shared_pool()
        used_pats: set[int] = set(shared_pool.keys())
        for sub_ols in self.order_lists:
            for ol in sub_ols:
                for step in ol.steps:
                    used_pats.add(step.pattern)
        # Allocate fresh distinct patterns so the new subtune does not alias subsong 0 or across channels
        fresh_pats: list[int] = []
        for cand in range(MAX_GT_PATTERNS):
            if cand not in used_pats:
                fresh_pats.append(cand)
                shared_pool[cand] = Track(base.n_rows)
                if len(fresh_pats) == n_ch:
                    break
        while len(fresh_pats) < n_ch:
            fresh_pats.append(0)
        ch_orders = [GoatOrderList(steps=[GoatOrderStep(p)], loop_step=0) for p in fresh_pats]
        self.order_lists.append(ch_orders)
        matrix, restart = build_subsong_orders(ch_orders, n_channels=n_ch)
        new_sub = Subsong(
            n_ch,
            n_rows=base.n_rows,
            name=name,
            orders=matrix,
            tracks=[shared_pool] * n_ch,
            shared_track_pool=True,
            effect_columns=[1] * n_ch,
            tick_hz=base.tick_hz,
            speeds=list(base.speeds),
            highlight_a=base.highlight_a,
            highlight_b=base.highlight_b,
            channel_names=list(base.channel_names),
            supports_transposes=True,
            restart_order=restart,
            max_track_idx=MAX_GT_PATTERNS - 1,
        )
        self.subsongs.append(new_sub)
        return len(self.subsongs) - 1

    def remove_subsong(self, idx: int) -> None:
        """Remove subsong ``idx`` and its corresponding :attr:`order_lists` entry."""
        if len(self.subsongs) <= 1:
            raise ValueError("Cannot remove the last remaining subsong.")
        target = validate_int(idx, min_value=0, max_value=len(self.subsongs) - 1, name="idx")
        self.subsongs.pop(target)
        self.order_lists.pop(target)
        if target < self.current_subsong:
            self.current_subsong -= 1
        elif self.current_subsong >= len(self.subsongs):
            self.current_subsong = len(self.subsongs) - 1

    def copy_track_from(
        self,
        other: Song,
        src_channel: int,
        src_track_idx: int,
        dst_channel: int,
        dst_track_idx: int,
        *,
        src_subsong: int | None = None,
        dst_subsong: int | None = None,
    ) -> None:
        """Copy one track into this :class:`GoatTrackerSong` supporting variable pattern lengths (1..128)."""
        if not isinstance(other, Song):
            raise TypeError(f"Expected Song for other, got {type(other).__name__}.")
        _, src_sub = other._resolve_subsong(src_subsong)
        _, dst_sub = self._resolve_subsong(dst_subsong)
        src_ch = validate_int(src_channel, min_value=0, max_value=src_sub.n_channels - 1, name="src_channel")
        src_idx = validate_int(src_track_idx, min_value=0, name="src_track_idx")
        src_track = src_sub.get_track(src_ch, src_idx)
        if src_track is None:
            raise KeyError(f"Source track (channel={src_channel}, track={src_track_idx}) does not exist.")
        dst_ch = validate_int(dst_channel, min_value=0, max_value=dst_sub.n_channels - 1, name="dst_channel")
        dst_idx = validate_int(dst_track_idx, min_value=0, max_value=MAX_GT_PATTERNS - 1, name="dst_track_idx")
        if src_track.n_rows > MAX_GT_PATTERN_ROWS:
            raise ValueError(
                f"Source track has {src_track.n_rows} rows, exceeding GoatTracker 2 maximum {MAX_GT_PATTERN_ROWS}."
            )

        copied: dict[int, Cell] = {}
        for r, cell in src_track.iter_nonempty():
            note = self._validate_note_for_channel(cell.note, dst_sub, dst_ch)
            inst = self._validate_instrument_value(cell.instrument)
            fx_list = [self._coerce_effect(fx) for fx in cell.effects[:1]]
            copied[r] = Cell(note, inst, None, fx_list)
        dst_sub.set_track(dst_ch, dst_idx, Track._from_cells(src_track.n_rows, copied, name=src_track.name))

    def remove_unused_tracks(self, *, subsong: int | None = None) -> dict[tuple[int | None, int], int]:
        """Compact unreferenced shared-pool patterns across all subtunes and remap :attr:`order_lists`."""
        if subsong is not None:
            self._resolve_subsong(subsong)
        used: set[int] = set()
        for sub_ols in self.order_lists:
            for ol in sub_ols:
                for step in ol.steps:
                    used.add(step.pattern)

        ordered = sorted(used)
        remap: dict[int, int] = {old: new for new, old in enumerate(ordered)}
        pool = self._shared_pool()
        new_pool: dict[int, Track] = {}
        for old, new in remap.items():
            if old in pool:
                new_pool[new] = pool[old]
        pool.clear()
        pool.update(new_pool)

        seen_steps: set[int] = set()
        for s_idx, sub_ols in enumerate(self.order_lists):
            for ol in sub_ols:
                for step in ol.steps:
                    sid = id(step)
                    if sid not in seen_steps:
                        seen_steps.add(sid)
                        step.pattern = remap[step.pattern]
            self.sync_orders_from_order_lists(subsong=s_idx)

        return {(None, old): new for old, new in remap.items()}

    def remove_unused_instruments(self) -> dict[int, int]:
        """Remove unreferenced instruments across all subtunes, preserving instrument 63 initial-tempo overrides."""
        used: set[int] = set()
        for s_idx in range(len(self.subsongs)):
            used.update(self.get_used_instruments(scope="order", order="sorted", subsong=s_idx))

        tempo_slot = MAX_GT_INSTRUMENTS - 1
        preserve_tempo_slot = (
            len(self.instruments) == MAX_GT_INSTRUMENTS
            and self.instruments[tempo_slot].ad >= 2
            and self.instruments[tempo_slot].wave_ptr == 0
        )

        if preserve_tempo_slot:
            used_regular = sorted(i for i in used if 0 <= i < tempo_slot)
            remap: dict[int, int] = {old: new for new, old in enumerate(used_regular)}
            if tempo_slot in used:
                remap[tempo_slot] = tempo_slot
            new_instruments = [self.instruments[old] for old in used_regular]
            while len(new_instruments) < tempo_slot:
                new_instruments.append(GoatInstrument())
            new_instruments.append(self.instruments[tempo_slot])
            self.instruments = new_instruments
        else:
            used_valid = sorted(i for i in used if 0 <= i < len(self.instruments))
            remap = {old: new for new, old in enumerate(used_valid)}
            self.instruments = [self.instruments[old] for old in used_valid]

        self._remap_track_instruments(lambda ins: remap.get(ins))
        return remap

    def _is_global_effect(self, effect: Effect) -> bool:
        code = effect.code.upper()
        if code == "E":
            return True
        if code == "F":
            return effect.param is None or effect.param < 0x80
        return False

    def _same_global_effect_family(self, existing: Effect, replacement: Effect) -> bool:
        e_code = existing.code.upper()
        r_code = replacement.code.upper()
        if e_code != r_code:
            return False
        if e_code == "F":
            return self._is_global_effect(replacement)
        return True

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        code = fx.code.upper()
        if len(code) != 1 or code not in HEX_DIGITS_UPPER:
            raise ValueError(f"GoatTracker 2 effect code must be a single hex digit 0..F, got {fx.code!r}.")
        if code == "0" and (fx.param is None or fx.param == 0):
            return None
        return Effect(code, fx.param)

    def _initial_tempo_register(self) -> int:
        # GoatTracker 2 convention: instrument 63 (0-based 62) with ad >= 2 and wave_ptr == 0 sets initial tempo.
        # Decrement only when >= 3 (same encoding as Fxx) so ad == 2 stays 2 (3 ticks) rather than selecting funktempo.
        if (
            len(self.instruments) >= MAX_GT_INSTRUMENTS
            and self.instruments[MAX_GT_INSTRUMENTS - 1].ad >= 2
            and self.instruments[MAX_GT_INSTRUMENTS - 1].wave_ptr == 0
        ):
            nt = self.instruments[MAX_GT_INSTRUMENTS - 1].ad
            if nt >= 3:
                nt -= 1
            return nt
        return DEFAULT_GT_TEMPO * self._speed_multiplier - 1

    def _timing_setup(self, subsong: int) -> TimingSetup:
        # Provided for base-class completeness; GoatTrackerSong overrides iter_playback_rows()
        # with the full per-channel GoatTracker 2 frame/tick sequencer.
        _, sub = self._resolve_subsong(subsong)
        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=lambda o: sub.n_rows,
            row_events=lambda o, r: [],
            tick_hz=sub.tick_hz,
            speeds=(self._initial_tempo_register() + 1,),
            start_order=sub.start_order,
            restart_order=sub.restart_order,
        )

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx, channel
        return "SID"

    def _extract_cell_note_controls(self, cell: CellView) -> _CellNoteControls:
        tone_porta = any(
            fx is not None and fx.code.upper() == "3"
            for fx in cell.effects
        )
        return _CellNoteControls(tone_portamento=tone_porta)

    def _simulate_playback_rows(
        self,
        subsong_idx: int,
        *,
        start_order: int | None = None,
        max_loops: int = 1,
        max_steps: int = 250_000,
        include_cells: bool = False,
        outcome_out: list[_PlaybackOutcome] | None = None,
        steady_state_loops: bool = False,
    ) -> Iterator[_SimulatedStep]:
        sub = self.subsongs[subsong_idx]
        ch_orders = self.order_lists[subsong_idx]
        n_ch = sub.n_channels
        pool = self._shared_pool()
        tick_hz = sub.tick_hz
        init_tempo = self._initial_tempo_register()
        funktable = [9 * self._speed_multiplier - 1, 6 * self._speed_multiplier - 1]

        def _emit_outcome(res: _PlaybackOutcome) -> None:
            if outcome_out is not None and not outcome_out:
                outcome_out.append(res)

        active = [bool(ol.steps) for ol in ch_orders]
        if not any(active):
            _emit_outcome(
                _PlaybackOutcome(
                    loops=False,
                    intro_seconds=0.0,
                    loop_seconds=0.0,
                    total_seconds=0.0,
                    loop_target=None,
                    termination_reason="empty",
                    visited_rows=0,
                    visited_orders=(),
                    intro_ticks=0,
                    loop_ticks=0,
                    total_ticks=0,
                )
            )
            return

        # Per-channel playback state (including sticky GoatTracker order-list transposes)
        raw_start = max(0, sub.start_order if start_order is None else start_order)
        has_exact_start_ch = any(active[c] and raw_start < len(ch_orders[c].steps) for c in range(n_ch))
        step_idx: list[int] = [0] * n_ch
        rep_rem: list[int] = [0] * n_ch
        active_tr: list[int] = [0] * n_ch
        for ch in range(n_ch):
            if not active[ch]:
                continue
            ol = ch_orders[ch]
            n_steps = len(ol.steps)
            if raw_start < n_steps:
                init_s = raw_start
            else:
                # Shorter channel past raw_start: halting channels already finished; under an
                # explicit start_order override where another channel owns raw_start, leave
                # shorter channels inactive so they do not replay step 0 or pollute visited_orders.
                is_looping = 0 <= ol.loop_step < n_steps
                if (not is_looping) or (start_order is not None and has_exact_start_ch):
                    active[ch] = False
                    continue
                loop_len = n_steps - ol.loop_step
                init_s = ol.loop_step + ((raw_start - ol.loop_step) % loop_len)
            step_idx[ch] = init_s
            rep_rem[ch] = ol.steps[init_s].repeat - 1
            tr_val = 0
            for k in range(init_s + 1):
                if ol.steps[k].transpose is not None:
                    tr_val = ol.steps[k].transpose  # type: ignore[assignment]
            active_tr[ch] = tr_val

        if not any(active):
            _emit_outcome(
                _PlaybackOutcome(
                    loops=False,
                    intro_seconds=0.0,
                    loop_seconds=0.0,
                    total_seconds=0.0,
                    loop_target=None,
                    termination_reason="empty",
                    visited_rows=0,
                    visited_orders=(),
                    intro_ticks=0,
                    loop_ticks=0,
                    total_ticks=0,
                )
            )
            return

        row_pos = [0] * n_ch
        tempo = [init_tempo] * n_ch
        tick_rem = [0] * n_ch
        halt_end_tick = [0] * n_ch
        pass1_done_at: list[int | None] = [None if active[c] else 0 for c in range(n_ch)]
        looping_chs = [
            ch for ch in range(n_ch) if active[ch] and 0 <= ch_orders[ch].loop_step < len(ch_orders[ch].steps)
        ]
        primary_ch = next(
            (ch for ch in range(n_ch) if active[ch] and raw_start < len(ch_orders[ch].steps)),
            next(ch for ch in range(n_ch) if active[ch]),
        )
        visited_orders: set[int] = set()
        visited_pass1: dict[tuple[object, ...], int] = {}
        visited_loop: set[tuple[object, ...]] = set()
        loop_anchor: tuple[object, ...] | None = None
        loop_iter = 0
        pass1_recorded = False
        tick = 0
        visit_idx = 0

        while True:
            if not steady_state_loops and all(done is not None for done in pass1_done_at):
                target_end_1 = max(done for done in pass1_done_at if done is not None)
                if tick >= target_end_1:
                    break
            due = [ch for ch in range(n_ch) if active[ch] and tick_rem[ch] == 0]
            if not due:
                break

            _check_step_limit(visit_idx, max_steps)

            # Capture current coordinates, sticky transposes & cells BEFORE advancing
            snap_step = [step_idx[ch] for ch in range(n_ch)]
            snap_row = [row_pos[ch] for ch in range(n_ch)]
            snap_tr = tuple(active_tr)
            snap_pat: list[int] = [
                ch_orders[ch].steps[snap_step[ch]].pattern if (active[ch] and ch_orders[ch].steps) else 0
                for ch in range(n_ch)
            ]

            due_cells: dict[int, Cell] = {}
            for ch in due:
                tr = pool.get(snap_pat[ch])
                cell = tr.peek_cell(snap_row[ch]) if (tr is not None and snap_row[ch] < tr.n_rows) else Cell()
                due_cells[ch] = cell

            # Phase 1: Execute all due channels' Tick-0 timing commands (Exx, Fxx) before cycle check & tick reload
            for ch in due:
                cell = due_cells[ch]
                for fx in cell.effects:
                    if fx is None or fx.param is None:
                        continue
                    code = fx.code.upper()
                    dat = fx.param
                    if code == "E":
                        if 1 <= dat <= len(self.speed_table):
                            entry = self.speed_table[dat - 1]
                            funktable[0] = max(0, entry.left - 1)
                            funktable[1] = max(0, entry.right - 1)
                        for c2 in range(n_ch):
                            tempo[c2] = 0
                    elif code == "F":
                        nt = dat & 0x7F
                        if nt >= 3:
                            nt -= 1
                        if dat >= 0x80:
                            tempo[ch] = nt
                        else:
                            for c2 in range(n_ch):
                                tempo[c2] = nt

            # Exact multi-channel state-machine cycle detection (when steady_state_loops=True).
            if steady_state_loops:
                ch_state = tuple(
                    (True, snap_step[c], snap_row[c], rep_rem[c], snap_tr[c], tempo[c], tick_rem[c])
                    if active[c]
                    else (False, max(0, halt_end_tick[c] - tick))
                    for c in range(n_ch)
                )
                state_key: tuple[object, ...] = (ch_state, funktable[0], funktable[1])
                if loop_iter == 0:
                    if state_key in visited_pass1:
                        intro_t = visited_pass1[state_key]
                        loop_t = max(0, tick - intro_t)
                        ref_loop_ch = (
                            primary_ch
                            if (primary_ch in due and primary_ch in looping_chs)
                            else next((c for c in due if c in looping_chs), due[0])
                        )
                        pass1_recorded = True
                        _emit_outcome(
                            _PlaybackOutcome(
                                loops=True,
                                intro_seconds=intro_t / tick_hz,
                                loop_seconds=loop_t / tick_hz,
                                total_seconds=tick / tick_hz,
                                loop_target=(snap_step[ref_loop_ch], snap_row[ref_loop_ch]),
                                termination_reason="order_wrap",
                                visited_rows=visit_idx,
                                visited_orders=tuple(sorted(visited_orders)),
                                intro_ticks=intro_t,
                                loop_ticks=loop_t,
                                total_ticks=tick,
                            )
                        )
                        if max_loops <= 1:
                            break
                        loop_iter = 1
                        loop_anchor = state_key
                        visited_loop = {state_key}
                    else:
                        visited_pass1[state_key] = tick
                        for ch in due:
                            visited_orders.add(snap_step[ch])
                else:
                    if state_key == loop_anchor or state_key in visited_loop:
                        loop_iter += 1
                        if loop_iter >= max_loops:
                            break
                        visited_loop = {state_key}
                    else:
                        visited_loop.add(state_key)
            else:
                for ch in due:
                    visited_orders.add(snap_step[ch])

            # Phase 2: Reload tick counters and advance row/order/transpose state for all due channels
            for ch in due:
                if tempo[ch] >= 2:
                    r_ticks = tempo[ch] + 1
                else:
                    r_ticks = funktable[tempo[ch]] + 1
                    tempo[ch] ^= 1
                tick_rem[ch] = r_ticks

                tr = pool.get(snap_pat[ch])
                pat_rows = tr.n_rows if tr is not None else sub.n_rows
                row_pos[ch] += 1
                if row_pos[ch] >= pat_rows:
                    row_pos[ch] = 0
                    if rep_rem[ch] > 0:
                        rep_rem[ch] -= 1
                    else:
                        step_idx[ch] += 1
                        ol = ch_orders[ch]
                        if step_idx[ch] >= len(ol.steps):
                            if pass1_done_at[ch] is None:
                                pass1_done_at[ch] = tick + r_ticks
                            if ol.trailing_transpose is not None:
                                active_tr[ch] = ol.trailing_transpose
                            if not (0 <= ol.loop_step < len(ol.steps)):
                                active[ch] = False
                                halt_end_tick[ch] = tick + r_ticks
                            else:
                                step_idx[ch] = ol.loop_step
                                target_step = ol.steps[step_idx[ch]]
                                has_tr = target_step.transpose is not None
                                has_rep = target_step.repeat > 1
                                rep_byte_pos = (
                                    0
                                    if (target_step.repeat_before_transpose and has_tr and has_rep)
                                    else (1 if (has_tr and has_rep) else 0)
                                )
                                tr_byte_pos = (
                                    1
                                    if (target_step.repeat_before_transpose and has_tr and has_rep)
                                    else 0
                                )
                                if has_tr and ol.loop_prefix_skip <= tr_byte_pos:
                                    active_tr[ch] = target_step.transpose  # type: ignore[assignment]
                                if has_rep and ol.loop_prefix_skip > rep_byte_pos:
                                    rep_rem[ch] = 0
                                else:
                                    rep_rem[ch] = target_step.repeat - 1
                        else:
                            nxt_step = ol.steps[step_idx[ch]]
                            rep_rem[ch] = nxt_step.repeat - 1
                            if nxt_step.transpose is not None:
                                active_tr[ch] = nxt_step.transpose

            # Determine next wake delta: active channels wake at tick_rem; if all halted, span remaining final ticks
            active_rems = [tick_rem[ch] for ch in range(n_ch) if active[ch]]
            if active_rems:
                dt = min(active_rems)
            else:
                target_end = max(halt_end_tick)
                dt = target_end - tick
            if not steady_state_loops and all(done is not None for done in pass1_done_at):
                target_end_1 = max(done for done in pass1_done_at if done is not None)
                if tick + dt > target_end_1:
                    dt = target_end_1 - tick
            if dt <= 0:
                break

            start_sec = tick / tick_hz
            end_sec = (tick + dt) / tick_hz

            cells_tuple: tuple[CellView, ...] = ()
            if include_cells:
                cv_list: list[CellView] = []
                for ch in range(n_ch):
                    if ch in due_cells:
                        c = due_cells[ch]
                        cv_list.append(
                            CellView(
                                snap_step[ch],
                                snap_row[ch],
                                ch,
                                snap_pat[ch],
                                c.note,
                                c.instrument,
                                c.volume,
                                c.effects,
                            )
                        )
                    else:
                        cv_list.append(CellView(snap_step[ch], snap_row[ch], ch, snap_pat[ch], "", None, None, ()))
                cells_tuple = tuple(cv_list)

            ref_ch = primary_ch if primary_ch in due_cells else due[0]
            yield _SimulatedStep(
                row_view=PlaybackRowView(
                    visit_idx=visit_idx,
                    subsong_idx=subsong_idx,
                    order_idx=snap_step[ref_ch],
                    row=snap_row[ref_ch],
                    start_sec=start_sec,
                    end_sec=end_sec,
                    ticks=dt,
                    tick_hz=tick_hz,
                    cells=cells_tuple,
                ),
                loop_iteration=loop_iter,
                transposes=snap_tr,
            )
            visit_idx += 1

            tick += dt
            for ch in range(n_ch):
                if active[ch]:
                    tick_rem[ch] -= dt

        if not pass1_recorded:
            final_t = max(tick, max(halt_end_tick, default=0))
            final_sec = final_t / tick_hz
            _emit_outcome(
                _PlaybackOutcome(
                    loops=False,
                    intro_seconds=final_sec,
                    loop_seconds=0.0,
                    total_seconds=final_sec,
                    loop_target=None,
                    termination_reason="empty" if visit_idx == 0 else "order_end",
                    visited_rows=visit_idx,
                    visited_orders=tuple(sorted(visited_orders)),
                    intro_ticks=final_t,
                    loop_ticks=0,
                    total_ticks=final_t,
                )
            )

    def iter_playback_rows(
        self,
        *,
        subsong: int | None = None,
        include_cells: bool = False,
        max_steps: int = 250_000,
        start_order: int | None = None,
    ) -> Iterator[PlaybackRowView]:
        """Simulate GoatTracker 2's per-channel frame/tick sequencer for ``subsong``.

        Faithfully models independent per-channel order lists, pattern repeats
        (``0xD0..0xDF``), variable pattern lengths, global tempo (``F00..F7F``),
        per-channel tempo (``F80..FFF``), and speed-table funktempo (``Exx``)
        using GoatTracker 2's two-phase tick-0 command execution and counter
        reload rules. Pass ``start_order`` to override ``subsong.start_order``.
        """
        idx, sub = self._resolve_subsong(subsong)
        want_cells, limit = _validate_playback_options(include_cells=include_cells, max_steps=max_steps)
        start_ord = self._validate_start_order(sub, start_order)
        for step in self._simulate_playback_rows(
            idx,
            start_order=start_ord,
            max_loops=1,
            max_steps=limit,
            include_cells=want_cells,
        ):
            yield step.row_view

    def export_instrument(self, index: int) -> GoatInstrument:
        """Return a self-contained :class:`GoatInstrument` copy for 0-based slot ``index``.

        Populates ``wave_table``, ``pulse_table``, ``filter_table``, and
        ``speed_table`` with the reachable slices from this song's tables (with
        ``0xFF`` jump targets normalized to 1-based slice indices), ready for
        ``.to_bytes()`` / ``.save()`` as a standalone ``.ins`` file.
        """
        from .patch import extract_table_slice

        if not self.instruments:
            raise IndexError("GoatTrackerSong has no instruments.")
        idx = validate_int(index, min_value=0, name="index")
        if idx >= len(self.instruments):
            raise IndexError(f"GoatTrackerSong instrument index {idx} out of range (0..{len(self.instruments) - 1}).")
        inst = self.instruments[idx].copy()
        inst.wave_table = extract_table_slice(self.wave_table, inst.wave_ptr)
        inst.pulse_table = extract_table_slice(self.pulse_table, inst.pulse_ptr)
        inst.filter_table = extract_table_slice(self.filter_table, inst.filter_ptr)
        inst.speed_table = extract_table_slice(self.speed_table, inst.speed_ptr, is_speed_table=True)
        inst.wave_ptr = 1 if inst.wave_table else 0
        inst.pulse_ptr = 1 if inst.pulse_table else 0
        inst.filter_ptr = 1 if inst.filter_table else 0
        inst.speed_ptr = 1 if inst.speed_table else 0
        return inst

    def import_instrument(self, inst: GoatInstrument, *, index: int | None = None) -> int:
        """Import a :class:`GoatInstrument` (and relocate any embedded table slices) into this song.

        Appends any embedded ``wave_table``, ``pulse_table``, ``filter_table``,
        and ``speed_table`` slices onto this song's global tables atomically,
        relocates ``0xFF`` jump targets, updates the instrument's table pointers,
        and returns its 0-based slot index.
        """
        from .instruments import MAX_GT_TABLE_LEN

        if not isinstance(inst, GoatInstrument):
            raise TypeError(f"Expected GoatInstrument, got {type(inst).__name__}.")
        if index is None:
            if len(self.instruments) >= MAX_GT_INSTRUMENTS:
                raise ValueError(f"GoatTrackerSong instrument count cannot exceed {MAX_GT_INSTRUMENTS}.")
            slot = len(self.instruments)
        else:
            slot = validate_int(
                index,
                min_value=0,
                max_value=min(len(self.instruments), MAX_GT_INSTRUMENTS - 1),
                name="index",
            )

        cloned = inst.copy()

        # Pre-check capacity across all 4 tables before mutating any of them (atomic import)
        specs = (
            ("wave_table", self.wave_table, cloned.wave_table, False),
            ("pulse_table", self.pulse_table, cloned.pulse_table, False),
            ("filter_table", self.filter_table, cloned.filter_table, False),
            ("speed_table", self.speed_table, cloned.speed_table, True),
        )
        for tbl_name, song_tbl, slice_tbl, _is_spd in specs:
            if slice_tbl and len(song_tbl) + len(slice_tbl) > MAX_GT_TABLE_LEN:
                raise ValueError(
                    f"GoatTrackerSong {tbl_name} does not have room for {len(slice_tbl)} rows "
                    f"(currently {len(song_tbl)}/{MAX_GT_TABLE_LEN})."
                )

        def _append_table(
            song_tbl: list[GoatTableEntry],
            slice_tbl: list[GoatTableEntry],
            *,
            is_speed: bool = False,
        ) -> int:
            if not slice_tbl:
                return 0
            start = len(song_tbl)
            n_slice = len(slice_tbl)
            for entry in slice_tbl:
                if not is_speed and entry.left == 0xFF and entry.right != 0:
                    if 1 <= entry.right <= n_slice:
                        song_tbl.append(GoatTableEntry(left=0xFF, right=start + entry.right))
                    else:
                        song_tbl.append(GoatTableEntry(left=0xFF, right=0))
                else:
                    song_tbl.append(entry.copy())
            return start + 1

        if cloned.wave_table:
            cloned.wave_ptr = _append_table(self.wave_table, cloned.wave_table)
        elif cloned.wave_ptr > len(self.wave_table):
            cloned.wave_ptr = 0
        if cloned.pulse_table:
            cloned.pulse_ptr = _append_table(self.pulse_table, cloned.pulse_table)
        elif cloned.pulse_ptr > len(self.pulse_table):
            cloned.pulse_ptr = 0
        if cloned.filter_table:
            cloned.filter_ptr = _append_table(self.filter_table, cloned.filter_table)
        elif cloned.filter_ptr > len(self.filter_table):
            cloned.filter_ptr = 0
        if cloned.speed_table:
            cloned.speed_ptr = _append_table(self.speed_table, cloned.speed_table, is_speed=True)
        elif cloned.speed_ptr > len(self.speed_table):
            cloned.speed_ptr = 0

        cloned.wave_table = []
        cloned.pulse_table = []
        cloned.filter_table = []
        cloned.speed_table = []

        if slot == len(self.instruments):
            self.instruments.append(cloned)
        else:
            self.instruments[slot] = cloned
        return slot

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        data = self._read_source_bytes(source, filename=filename)
        load_goattracker_into(self, data)

    def to_bytes(self) -> bytes:
        return serialize_goattracker(self)
