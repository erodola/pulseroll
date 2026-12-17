"""Full-simulation note-event timeline extraction across all chip-tracker formats."""

from __future__ import annotations

import functools
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from ._validation import (
    ECHO_NOTE_SLOTS,
    KEY_OFF_NOTES,
    NOTE_CUT_NOTES,
    RELEASE_NOTES,
    SUSTAIN_ONLY_NOTES,
    parse_note,
    semitone_to_note,
    validate_float,
    validate_int,
)
from .effects import Effect

if TYPE_CHECKING:
    from .song import Song
    from .timing import _LoopTracker
    from .types import Cell, Subsong
    from .views import CellView, PlaybackRowView

__all__ = [
    "LegatoMode",
    "NoteEndReason",
    "NoteEvent",
]

#: Literal union of legato/portamento handling modes for :meth:`~pulseroll.song.Song.iter_note_events`.
LegatoMode = Literal["merge", "split"]

#: Literal union of reasons why a :class:`NoteEvent` terminated.
NoteEndReason = Literal["next_note", "legato", "key_off", "note_cut", "release", "song_end", "max_seconds"]


@dataclass(frozen=True, slots=True)
class NoteEvent:
    """One note event emitted by full playback simulation (:meth:`~pulseroll.song.Song.iter_note_events`).

    Timestamps and tick coordinates use the format's exact timing simulator
    (:func:`~pulseroll.analysis.get_loop_info` and :meth:`~pulseroll.song.Song.iter_playback_rows`),
    incorporating grooves, tick-rate changes, order jumps, pattern breaks, pattern loops,
    note delays, note cuts, channel/order transposes, and key-off/release events.
    """

    start_seconds: float
    duration_seconds: float
    order_idx: int
    row: int
    channel: int
    note: str
    midi_note: int | None
    instrument: int | None
    volume: int | None
    effects: tuple[Effect, ...] = ()
    chip: str | None = None
    subsong: int = 0
    loop_iteration: int = 0
    end_reason: NoteEndReason = "song_end"
    start_tick: int = 0
    duration_ticks: int = 0
    is_legato: bool = False

    @property
    def end_seconds(self) -> float:
        """Timestamp in seconds when this note ends (``start_seconds + duration_seconds``)."""
        return self.start_seconds + self.duration_seconds


@dataclass(frozen=True, slots=True)
class _CellNoteControls:
    """Internal per-cell timing/articulation modifiers extracted by format hooks."""

    note_delay: int | None = None
    note_cut: int | None = None
    note_release: int | None = None
    tone_portamento: bool = False
    legato_set: bool | None = None  # True=enable legato, False=disable legato, None=unchanged
    hold_instrument: bool = False
    delay_defers_cut_release: bool = True


_EMPTY_CONTROLS = _CellNoteControls()


@dataclass(frozen=True, slots=True)
class _SimulatedStep:
    """Internal playback row emitted by ``Song._simulate_playback_rows``."""

    row_view: PlaybackRowView
    loop_iteration: int
    transposes: tuple[int, ...] | None = None
    raw_cells: tuple[tuple[int, int, int, Cell], ...] | None = None
    step_orders: tuple[int, ...] = ()


class _PendingNoteSlot:
    __slots__ = (
        "channel",
        "chip",
        "effects",
        "event",
        "instrument",
        "is_legato",
        "loop_iteration",
        "midi_note",
        "note",
        "order_idx",
        "row",
        "start_seconds",
        "start_tick",
        "subsong",
        "volume",
    )

    def __init__(
        self,
        *,
        start_seconds: float,
        start_tick: int,
        order_idx: int,
        row: int,
        channel: int,
        note: str,
        midi_note: int | None,
        instrument: int | None,
        volume: int | None,
        effects: tuple[Effect, ...],
        chip: str | None,
        subsong: int,
        loop_iteration: int,
        is_legato: bool = False,
    ) -> None:
        self.start_seconds = start_seconds
        self.start_tick = start_tick
        self.order_idx = order_idx
        self.row = row
        self.channel = channel
        self.note = note
        self.midi_note = midi_note
        self.instrument = instrument
        self.volume = volume
        self.effects = effects
        self.chip = chip
        self.subsong = subsong
        self.loop_iteration = loop_iteration
        self.is_legato = is_legato
        self.event: NoteEvent | None = None

    def finalize(self, end_seconds: float, end_tick: int, reason: NoteEndReason) -> NoteEvent:
        dur_sec = max(0.0, end_seconds - self.start_seconds)
        dur_ticks = max(0, end_tick - self.start_tick)
        ev = NoteEvent(
            start_seconds=self.start_seconds,
            duration_seconds=dur_sec,
            order_idx=self.order_idx,
            row=self.row,
            channel=self.channel,
            note=self.note,
            midi_note=self.midi_note,
            instrument=self.instrument,
            volume=self.volume,
            effects=self.effects,
            chip=self.chip,
            subsong=self.subsong,
            loop_iteration=self.loop_iteration,
            end_reason=reason,
            start_tick=self.start_tick,
            duration_ticks=dur_ticks,
            is_legato=self.is_legato,
        )
        self.event = ev
        return ev


@functools.lru_cache(maxsize=2048)
def _resolve_note_pitch(raw_note: str, transpose_semitones: int) -> tuple[str, int | None]:
    """Apply ``transpose_semitones`` to ``raw_note`` and compute ``(note_text, midi_note)``."""
    parsed = parse_note(raw_note)
    if parsed is None:
        return raw_note, None
    semi, octave = parsed
    abs_semi = octave * 12 + semi + transpose_semitones
    eff_note = semitone_to_note(abs_semi)
    midi = abs_semi + 12
    return eff_note, midi if 0 <= midi <= 127 else None


def _validate_note_event_args(
    song: Song,
    subsong: int | None,
    *,
    max_loops: int,
    max_seconds: float | None,
    max_steps: int,
    start_order: int | None,
    legato_mode: LegatoMode,
) -> tuple[int, Subsong, int, float | None, int, int | None]:
    """Validate common ``iter_note_events`` arguments once and return resolved values."""
    sub_idx, sub = song._resolve_subsong(subsong)
    loops_limit = validate_int(max_loops, min_value=1, name="max_loops")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
    sec_limit: float | None = (
        None if max_seconds is None else validate_float(max_seconds, min_value=0.0, name="max_seconds")
    )
    start_ord = song._validate_start_order(sub, start_order)
    if legato_mode not in ("merge", "split"):
        raise ValueError(f"legato_mode must be 'merge' or 'split', got {legato_mode!r}.")
    return sub_idx, sub, loops_limit, sec_limit, steps_limit, start_ord


_RowAction = tuple[int, int, int, str, object]


def _schedule_row_actions(
    song: Song,
    step: _SimulatedStep,
    n_ch: int,
    row_ticks: int,
    hold_inst_value: int | None,
) -> list[_RowAction]:
    """Build sorted sub-row ``(tick_offset, priority, channel, kind, payload)`` actions for ``step``."""
    actions: list[_RowAction] = []
    if row_ticks <= 0:
        return actions

    raw_cells = step.raw_cells
    extract_ctrl = song._extract_cell_note_controls
    need_bare = type(song)._CELL_CONTROLS_NEED_BARE_NOTES

    if raw_cells is not None:
        if not raw_cells:
            return actions
        items: list[tuple[int, int, int, Cell | CellView]] = raw_cells  # type: ignore[assignment]
    else:
        rv_cells = step.row_view.cells
        if not rv_cells:
            return actions
        items = [(c.channel, c.order_idx, c.row, c) for c in rv_cells]

    for ch, c_order, c_row, cell in items:
        if ch < 0 or ch >= n_ch:
            continue
        if (
            cell.effects
            or (hold_inst_value is not None and cell.instrument == hold_inst_value)
            or (need_bare and bool(cell.note))
        ):
            ctrl = extract_ctrl(cell)
        else:
            ctrl = _EMPTY_CONTROLS

        delay = ctrl.note_delay if ctrl.note_delay is not None else 0
        if delay < 0:
            delay = 0

        if ctrl.delay_defers_cut_release:
            if delay >= row_ticks:
                # Entire row is deferred past row length: note, cut, release, and memory are suppressed.
                continue
            eff_cut = (delay + ctrl.note_cut) if ctrl.note_cut is not None else None
            eff_rel = (delay + ctrl.note_release) if ctrl.note_release is not None else None
        else:
            eff_cut = ctrl.note_cut
            eff_rel = ctrl.note_release

        cut_fires = eff_cut is not None and 0 <= eff_cut < row_ticks
        rel_fires = eff_rel is not None and 0 <= eff_rel < row_ticks

        if delay < row_ticks:
            has_onset_kill = (cut_fires and eff_cut == delay) or (rel_fires and eff_rel == delay)
            if cell.note:
                # Resolve echo-buffer notes inside execution before suppressing onset-killed pitch notes
                # so echoed cut/release entries still re-push onto echo_buf and fire cleanly.
                actions.append((delay, 0, ch, "cell", (c_order, c_row, cell, ctrl, has_onset_kill)))
            elif (
                ctrl.legato_set is not None
                or cell.volume is not None
                or (cell.instrument is not None and not ctrl.hold_instrument)
            ):
                actions.append((delay, 0, ch, "state", (cell, ctrl)))

        if cut_fires and eff_cut is not None:
            actions.append((eff_cut, 1, ch, "cut", None))
        if rel_fires and eff_rel is not None:
            actions.append((eff_rel, 1, ch, "release", None))

    if len(actions) > 1:
        actions.sort(key=lambda item: (item[0], item[1], item[2]))
    return actions


class _TimelineState:
    """Mutable per-channel playback state for streaming :class:`NoteEvent` extraction."""

    __slots__ = (
        "active",
        "all_false_legato",
        "chips",
        "echo_buf",
        "echo_includes_cut_release",
        "entry_legato",
        "last_inst",
        "last_vol",
        "legato_mode",
        "legato_on",
        "n_ch",
        "order_transposes",
        "ordered_queue",
        "prev_loop_iter",
        "resolve_pitch",
        "sub_idx",
        "track_entry_legato",
    )

    def __init__(
        self,
        *,
        sub_idx: int,
        sub: Subsong,
        chips: tuple[str | None, ...],
        echo_includes_cut_release: bool,
        legato_mode: LegatoMode,
        loops_limit: int,
        resolve_pitch: Any,
    ) -> None:
        n_ch = sub.n_channels
        self.sub_idx: int = sub_idx
        self.n_ch: int = n_ch
        self.chips: tuple[str | None, ...] = chips
        self.echo_includes_cut_release: bool = echo_includes_cut_release
        self.legato_mode: LegatoMode = legato_mode
        self.resolve_pitch: Any = resolve_pitch
        self.order_transposes: list[list[int]] | None = sub.orders._transposes
        self.active: list[_PendingNoteSlot | None] = [None] * n_ch
        self.last_inst: list[int | None] = [None] * n_ch
        self.last_vol: list[int | None] = [None] * n_ch
        self.legato_on: list[bool] = [False] * n_ch
        self.all_false_legato: tuple[bool, ...] = (False,) * n_ch
        self.echo_buf: list[list[str | None]] = [[None, None, None, None] for _ in range(n_ch)]
        self.track_entry_legato: bool = loops_limit > 1
        self.entry_legato: dict[tuple[int, int], tuple[bool, ...]] = {}
        self.ordered_queue: deque[_PendingNoteSlot] = deque()
        self.prev_loop_iter: int = 0

    def update_loop_legato(self, pos_key: tuple[int, int], loop_iter: int) -> None:
        if not self.track_entry_legato:
            return
        if loop_iter != self.prev_loop_iter:
            # Prevent end-of-loop sticky legato from leaking across wrap when entry was False,
            # without resurrecting intro-only legato that the loop body explicitly disabled.
            entry_flags = self.entry_legato.get(pos_key, self.all_false_legato)
            self.legato_on = [cur and ent for cur, ent in zip(self.legato_on, entry_flags, strict=True)]
            if self.prev_loop_iter == 0 and self.entry_legato:
                # Only the loop anchor key is ever consulted on subsequent loop wraps.
                self.entry_legato = {pos_key: entry_flags} if any(entry_flags) else {}
            self.prev_loop_iter = loop_iter
        elif loop_iter == 0 and any(self.legato_on) and pos_key not in self.entry_legato:
            self.entry_legato[pos_key] = tuple(self.legato_on)

    def close_channel(self, ch: int, end_sec: float, end_tick: int, reason: NoteEndReason) -> None:
        slot = self.active[ch]
        if slot is not None:
            slot.finalize(end_sec, end_tick, reason)
            self.active[ch] = None

    def close_all(self, end_sec: float, end_tick: int, reason: NoteEndReason) -> None:
        for ch in range(self.n_ch):
            slot = self.active[ch]
            if slot is not None:
                slot.finalize(end_sec, end_tick, reason)
                self.active[ch] = None

    def flush_ready(self) -> Iterator[NoteEvent]:
        q = self.ordered_queue
        while q and q[0].event is not None:
            ev = q.popleft().event
            assert ev is not None
            yield ev

    def process_action(
        self,
        *,
        ch: int,
        kind: str,
        payload: Any,
        ev_sec: float,
        ev_tick: int,
        step_transposes: tuple[int, ...] | None,
        loop_iteration: int,
    ) -> None:
        if kind == "cut":
            self.close_channel(ch, ev_sec, ev_tick, "note_cut")
            return
        if kind == "release":
            self.close_channel(ch, ev_sec, ev_tick, "release")
            return
        if kind == "state":
            state_cell: Cell | CellView
            state_ctrl: _CellNoteControls
            state_cell, state_ctrl = payload
            if state_ctrl.legato_set is not None:
                self.legato_on[ch] = state_ctrl.legato_set
            if state_cell.volume is not None:
                self.last_vol[ch] = state_cell.volume
            if state_cell.instrument is not None and not state_ctrl.hold_instrument:
                self.last_inst[ch] = state_cell.instrument
            return

        c_order: int
        c_row: int
        cell: Cell | CellView
        ctrl: _CellNoteControls
        has_onset_kill: bool
        c_order, c_row, cell, ctrl, has_onset_kill = payload
        if ctrl.legato_set is not None:
            self.legato_on[ch] = ctrl.legato_set
        raw_note: str = cell.note
        if cell.volume is not None:
            self.last_vol[ch] = cell.volume
        if cell.instrument is not None and not ctrl.hold_instrument:
            self.last_inst[ch] = cell.instrument

        # Resolve 4-slot echo-buffer notes (0CC/Dn-FamiTracker echo/^1..^3, BambooTracker ^0..^3)
        # before checking cut/release/onset-kill so echoed cuts/releases execute and re-push cleanly.
        echo_slot = ECHO_NOTE_SLOTS.get(raw_note)
        if echo_slot is not None:
            echoed = self.echo_buf[ch][echo_slot]
            if echoed is None:
                return
            raw_note = echoed

        if raw_note in KEY_OFF_NOTES:
            self.close_channel(ch, ev_sec, ev_tick, "key_off")
            return
        if raw_note in NOTE_CUT_NOTES:
            if self.echo_includes_cut_release:
                buf = self.echo_buf[ch]
                buf[3], buf[2], buf[1], buf[0] = buf[2], buf[1], buf[0], "cut"
            self.close_channel(ch, ev_sec, ev_tick, "note_cut")
            return
        if raw_note in RELEASE_NOTES:
            if self.echo_includes_cut_release:
                buf = self.echo_buf[ch]
                buf[3], buf[2], buf[1], buf[0] = buf[2], buf[1], buf[0], raw_note
            self.close_channel(ch, ev_sec, ev_tick, "release")
            return
        if raw_note in SUSTAIN_ONLY_NOTES:
            return

        # Real pitch/trigger note killed at its own onset (e.g. EC0/S00/L00 on same tick):
        # suppress 0-tick note emission and let the priority-1 cut/release action close any prior note.
        if has_onset_kill:
            return

        # Push triggered pitch note onto the front of the 4-slot per-channel echo buffer
        buf = self.echo_buf[ch]
        buf[3], buf[2], buf[1], buf[0] = buf[2], buf[1], buf[0], raw_note

        # Pitch / trigger note
        is_legato = (self.legato_on[ch] or ctrl.tone_portamento) and (self.active[ch] is not None)
        if is_legato and self.legato_mode == "merge":
            # Seamless legato / tone-portamento continuation without retriggering a new note
            return

        self.close_channel(ch, ev_sec, ev_tick, "legato" if is_legato else "next_note")

        if step_transposes is not None and ch < len(step_transposes):
            tr_semi = step_transposes[ch]
        elif self.order_transposes is not None and 0 <= c_order < len(self.order_transposes):
            tr_semi = self.order_transposes[c_order][ch]
        else:
            tr_semi = 0

        eff_inst = (
            self.last_inst[ch]
            if ctrl.hold_instrument
            else (cell.instrument if cell.instrument is not None else self.last_inst[ch])
        )
        eff_note, midi_note = self.resolve_pitch(self.sub_idx, ch, raw_note, tr_semi, eff_inst)
        eff_vol = cell.volume if cell.volume is not None else self.last_vol[ch]
        fx_src: tuple[Effect | None, ...] = cell.effects
        active_fx: tuple[Effect, ...] = (
            fx_src  # type: ignore[assignment]
            if (not fx_src or None not in fx_src)
            else tuple(fx for fx in fx_src if fx is not None)
        )

        slot = _PendingNoteSlot(
            start_seconds=ev_sec,
            start_tick=ev_tick,
            order_idx=c_order,
            row=c_row,
            channel=ch,
            note=eff_note,
            midi_note=midi_note,
            instrument=eff_inst,
            volume=eff_vol,
            effects=active_fx,
            chip=self.chips[ch],
            subsong=self.sub_idx,
            loop_iteration=loop_iteration,
            is_legato=is_legato,
        )
        self.active[ch] = slot
        self.ordered_queue.append(slot)


def _iter_song_note_events(
    song: Song,
    subsong: int | None = None,
    *,
    max_loops: int = 1,
    max_seconds: float | None = None,
    max_steps: int = 250_000,
    start_order: int | None = None,
    legato_mode: LegatoMode = "merge",
    loop_tracker: _LoopTracker | None = None,
    _end_sec_out: list[float] | None = None,
) -> Iterator[NoteEvent]:
    """Stream :class:`NoteEvent` instances in chronological ``(start_seconds, channel)`` order."""
    sub_idx, sub, loops_limit, sec_limit, steps_limit, start_ord = _validate_note_event_args(
        song,
        subsong,
        max_loops=max_loops,
        max_seconds=max_seconds,
        max_steps=max_steps,
        start_order=start_order,
        legato_mode=legato_mode,
    )
    if sec_limit is not None and sec_limit == 0.0:
        if _end_sec_out is not None:
            _end_sec_out.append(0.0)
        return

    n_ch = sub.n_channels
    if n_ch <= 0:
        if _end_sec_out is not None:
            _end_sec_out.append(0.0)
        return

    state = _TimelineState(
        sub_idx=sub_idx,
        sub=sub,
        chips=tuple(song._channel_chip(sub_idx, ch) for ch in range(n_ch)),
        echo_includes_cut_release=song._echo_buffer_includes_cut_release(),
        legato_mode=legato_mode,
        loops_limit=loops_limit,
        resolve_pitch=song._resolve_event_pitch,
    )
    hold_inst_value = type(song)._HOLD_INSTRUMENT_VALUE
    sec_eps = 1e-12 * sec_limit if sec_limit is not None else 0.0
    running_tick = 0
    last_end_sec = 0.0
    stopped_by_max_sec = False

    for step in song._simulate_playback_rows(
        sub_idx,
        start_order=start_ord,
        max_loops=loops_limit,
        max_steps=steps_limit,
        include_cells=False,
        include_raw_cells=True,
        steady_state_loops=True,
        tracker=loop_tracker,
    ):
        rv = step.row_view
        state.update_loop_legato((rv.order_idx, rv.row), step.loop_iteration)

        row_start = rv.start_sec
        row_end = rv.end_sec
        row_ticks = rv.ticks

        if sec_limit is not None and row_start >= sec_limit - sec_eps:
            state.close_all(sec_limit, running_tick, "max_seconds")
            yield from state.flush_ready()
            stopped_by_max_sec = True
            break

        row_dur = row_end - row_start
        tick_dur = (row_dur / row_ticks) if row_ticks > 0 else 0.0

        actions = _schedule_row_actions(song, step, n_ch, row_ticks, hold_inst_value)
        if actions:
            step_transposes = step.transposes
            loop_iter = step.loop_iteration
            for tick_ofs, _prio, ch, kind, payload in actions:
                ev_sec = row_start + tick_ofs * tick_dur
                ev_tick = running_tick + tick_ofs
                if sec_limit is not None and ev_sec >= sec_limit - sec_eps:
                    continue
                state.process_action(
                    ch=ch,
                    kind=kind,
                    payload=payload,
                    ev_sec=ev_sec,
                    ev_tick=ev_tick,
                    step_transposes=step_transposes,
                    loop_iteration=loop_iter,
                )
            yield from state.flush_ready()

        if sec_limit is not None and row_end >= sec_limit - sec_eps:
            frac_ticks = int(round((sec_limit - row_start) / tick_dur)) if tick_dur > 0.0 else 0
            end_tick = running_tick + max(0, min(row_ticks, frac_ticks))
            state.close_all(sec_limit, end_tick, "max_seconds")
            yield from state.flush_ready()
            stopped_by_max_sec = True
            break

        running_tick += row_ticks
        last_end_sec = row_end

    if not stopped_by_max_sec:
        state.close_all(last_end_sec, running_tick, "song_end")
        yield from state.flush_ready()
        if _end_sec_out is not None:
            _end_sec_out.append(last_end_sec)
    elif _end_sec_out is not None and sec_limit is not None:
        _end_sec_out.append(sec_limit)
