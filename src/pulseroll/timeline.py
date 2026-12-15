"""Full-simulation note-event timeline extraction across all chip-tracker formats."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from ._validation import parse_note, semitone_to_note, validate_float, validate_int
from .effects import Effect

if TYPE_CHECKING:
    from .song import Song
    from .views import PlaybackRowView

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


@dataclass(frozen=True, slots=True)
class _SimulatedStep:
    """Internal playback row emitted by ``Song._simulate_playback_rows``."""

    row_view: PlaybackRowView
    loop_iteration: int
    transposes: tuple[int, ...] | None = None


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


_KEY_OFF_NOTES = frozenset({"off"})
_NOTE_CUT_NOTES = frozenset({"cut"})
_RELEASE_NOTES = frozenset({"release", "macro_release"})
_SUSTAIN_ONLY_NOTES = frozenset({"keyon"})
_NON_TRIGGER_SPECIAL_NOTES = _KEY_OFF_NOTES | _NOTE_CUT_NOTES | _RELEASE_NOTES | _SUSTAIN_ONLY_NOTES
_ECHO_NOTE_SLOTS: dict[str, int] = {"echo": 0, "^0": 0, "^1": 1, "^2": 2, "^3": 3}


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


def _iter_song_note_events(
    song: Song,
    subsong: int | None = None,
    *,
    max_loops: int = 1,
    max_seconds: float | None = None,
    max_steps: int = 250_000,
    start_order: int | None = None,
    legato_mode: LegatoMode = "merge",
) -> Iterator[NoteEvent]:
    """Stream :class:`NoteEvent` instances in chronological ``(start_seconds, channel)`` order."""
    sub_idx, sub = song._resolve_subsong(subsong)
    loops_limit = validate_int(max_loops, min_value=1, name="max_loops")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
    sec_limit: float | None = (
        None if max_seconds is None else validate_float(max_seconds, min_value=0.0, name="max_seconds")
    )
    start_ord = song._validate_start_order(sub, start_order)
    if legato_mode not in ("merge", "split"):
        raise ValueError(f"legato_mode must be 'merge' or 'split', got {legato_mode!r}.")
    if sec_limit is not None and sec_limit == 0.0:
        return

    n_ch = sub.n_channels
    if n_ch <= 0:
        return

    chips: tuple[str | None, ...] = tuple(song._channel_chip(sub_idx, ch) for ch in range(n_ch))
    has_order_transposes = sub.orders.has_transposes
    echo_includes_cut_release = song._echo_buffer_includes_cut_release()

    active: list[_PendingNoteSlot | None] = [None] * n_ch
    last_inst: list[int | None] = [None] * n_ch
    last_vol: list[int | None] = [None] * n_ch
    legato_on: list[bool] = [False] * n_ch
    echo_buf: list[list[str | None]] = [[None, None, None, None] for _ in range(n_ch)]
    entry_legato: dict[tuple[int, int], tuple[bool, ...]] = {}
    ordered_queue: deque[_PendingNoteSlot] = deque()

    def _close_channel(ch: int, end_sec: float, end_tick: int, reason: NoteEndReason) -> None:
        slot = active[ch]
        if slot is not None:
            slot.finalize(end_sec, end_tick, reason)
            active[ch] = None

    def _flush_ready() -> Iterator[NoteEvent]:
        while ordered_queue and ordered_queue[0].event is not None:
            ev = ordered_queue.popleft().event
            assert ev is not None
            yield ev

    sec_eps = 1e-12 * sec_limit if sec_limit is not None else 0.0
    running_tick = 0
    last_end_sec = 0.0
    stopped_by_max_sec = False
    prev_loop_iter = 0

    for step in song._simulate_playback_rows(
        sub_idx,
        start_order=start_ord,
        max_loops=loops_limit,
        max_steps=steps_limit,
        include_cells=True,
        outcome_out=None,
        steady_state_loops=True,
    ):
        rv = step.row_view
        pos_key = (rv.order_idx, rv.row)
        if step.loop_iteration != prev_loop_iter:
            # Prevent end-of-loop sticky legato from leaking across wrap when entry was False,
            # without resurrecting intro-only legato that the loop body explicitly disabled.
            entry_flags = entry_legato.get(pos_key, (False,) * n_ch)
            legato_on = [cur and ent for cur, ent in zip(legato_on, entry_flags, strict=True)]
            prev_loop_iter = step.loop_iteration
        elif step.loop_iteration == 0 and pos_key not in entry_legato:
            entry_legato[pos_key] = tuple(legato_on)

        row_start = rv.start_sec
        row_end = rv.end_sec
        row_ticks = rv.ticks

        if sec_limit is not None and row_start >= sec_limit - sec_eps:
            for ch in range(n_ch):
                _close_channel(ch, sec_limit, running_tick, "max_seconds")
            yield from _flush_ready()
            stopped_by_max_sec = True
            break

        row_dur = row_end - row_start
        tick_dur = (row_dur / row_ticks) if row_ticks > 0 else 0.0

        # Schedule sub-row actions ordered by (tick_offset, priority, channel) so delayed
        # triggers across channels always enter ordered_queue in exact chronological order.
        # Priority: 0 = note/special trigger or state update, 1 = delayed note_cut/release
        actions: list[tuple[int, int, int, str, object]] = []

        for cell in rv.cells:
            ch = cell.channel
            if ch < 0 or ch >= n_ch:
                continue
            ctrl = song._extract_cell_note_controls(cell)

            if row_ticks <= 0:
                continue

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
                is_pitch_or_echo = bool(cell.note) and cell.note not in _NON_TRIGGER_SPECIAL_NOTES
                killed_at_onset = is_pitch_or_echo and (
                    (cut_fires and eff_cut == delay) or (rel_fires and eff_rel == delay)
                )
                if cell.note and not killed_at_onset:
                    actions.append((delay, 0, ch, "cell", (cell, ctrl)))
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

        actions.sort(key=lambda item: (item[0], item[1], item[2]))

        for tick_ofs, _prio, ch, kind, payload in actions:
            ev_sec = row_start + tick_ofs * tick_dur
            ev_tick = running_tick + tick_ofs
            if sec_limit is not None and ev_sec >= sec_limit - sec_eps:
                continue

            if kind == "cut":
                _close_channel(ch, ev_sec, ev_tick, "note_cut")
                continue
            if kind == "release":
                _close_channel(ch, ev_sec, ev_tick, "release")
                continue
            if kind == "state":
                cell, ctrl = payload  # type: ignore[misc]
                if ctrl.legato_set is not None:
                    legato_on[ch] = ctrl.legato_set
                if cell.volume is not None:
                    last_vol[ch] = cell.volume
                if cell.instrument is not None and not ctrl.hold_instrument:
                    last_inst[ch] = cell.instrument
                continue

            cell, ctrl = payload  # type: ignore[misc]
            if ctrl.legato_set is not None:
                legato_on[ch] = ctrl.legato_set
            raw_note: str = cell.note
            if cell.volume is not None:
                last_vol[ch] = cell.volume
            if cell.instrument is not None and not ctrl.hold_instrument:
                last_inst[ch] = cell.instrument

            # Resolve 4-slot echo-buffer notes (0CC/Dn-FamiTracker echo/^1..^3, BambooTracker ^0..^3)
            # before checking cut/release so 0CC/Dn-FTM echoed cuts/releases execute and re-push cleanly.
            echo_slot = _ECHO_NOTE_SLOTS.get(raw_note)
            if echo_slot is not None:
                echoed = echo_buf[ch][echo_slot]
                if echoed is None:
                    continue
                raw_note = echoed

            if raw_note in _KEY_OFF_NOTES:
                _close_channel(ch, ev_sec, ev_tick, "key_off")
                continue
            if raw_note in _NOTE_CUT_NOTES:
                if echo_includes_cut_release:
                    buf = echo_buf[ch]
                    buf[3], buf[2], buf[1], buf[0] = buf[2], buf[1], buf[0], "cut"
                _close_channel(ch, ev_sec, ev_tick, "note_cut")
                continue
            if raw_note in _RELEASE_NOTES:
                if echo_includes_cut_release:
                    buf = echo_buf[ch]
                    buf[3], buf[2], buf[1], buf[0] = buf[2], buf[1], buf[0], raw_note
                _close_channel(ch, ev_sec, ev_tick, "release")
                continue
            if raw_note in _SUSTAIN_ONLY_NOTES:
                continue

            # Push triggered pitch note onto the front of the 4-slot per-channel echo buffer
            buf = echo_buf[ch]
            buf[3], buf[2], buf[1], buf[0] = buf[2], buf[1], buf[0], raw_note

            # Pitch / trigger note
            is_legato = (legato_on[ch] or ctrl.tone_portamento) and (active[ch] is not None)
            if is_legato and legato_mode == "merge":
                # Seamless legato / tone-portamento continuation without retriggering a new note
                continue

            _close_channel(ch, ev_sec, ev_tick, "legato" if is_legato else "next_note")

            if step.transposes is not None and ch < len(step.transposes):
                tr_semi = step.transposes[ch]
            elif has_order_transposes and 0 <= cell.order_idx < sub.orders.n_orders:
                tr_semi = sub.orders.get_transpose(cell.order_idx, ch)
            else:
                tr_semi = 0

            eff_note, midi_note = _resolve_note_pitch(raw_note, tr_semi)
            eff_inst = (
                last_inst[ch]
                if ctrl.hold_instrument
                else (cell.instrument if cell.instrument is not None else last_inst[ch])
            )
            eff_vol = cell.volume if cell.volume is not None else last_vol[ch]
            active_fx = tuple(fx for fx in cell.effects if fx is not None)

            slot = _PendingNoteSlot(
                start_seconds=ev_sec,
                start_tick=ev_tick,
                order_idx=cell.order_idx,
                row=cell.row,
                channel=ch,
                note=eff_note,
                midi_note=midi_note,
                instrument=eff_inst,
                volume=eff_vol,
                effects=active_fx,
                chip=chips[ch],
                subsong=sub_idx,
                loop_iteration=step.loop_iteration,
                is_legato=is_legato,
            )
            active[ch] = slot
            ordered_queue.append(slot)

        yield from _flush_ready()

        if sec_limit is not None and row_end >= sec_limit - sec_eps:
            frac_ticks = int(round((sec_limit - row_start) / tick_dur)) if tick_dur > 0.0 else 0
            end_tick = running_tick + max(0, min(row_ticks, frac_ticks))
            for ch in range(n_ch):
                _close_channel(ch, sec_limit, end_tick, "max_seconds")
            yield from _flush_ready()
            stopped_by_max_sec = True
            break

        running_tick += row_ticks
        last_end_sec = row_end

    if not stopped_by_max_sec:
        for ch in range(n_ch):
            _close_channel(ch, last_end_sec, running_tick, "song_end")
        yield from _flush_ready()
