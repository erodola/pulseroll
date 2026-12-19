"""Abstract base class for structured chip-tracker songs."""

from __future__ import annotations

import copy
import io
import os
from abc import ABC, abstractmethod
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import replace as _dc_replace
from typing import IO, TYPE_CHECKING, Any, BinaryIO, ClassVar, Literal, TextIO, TypeVar

from . import _diff, _io
from ._binary import DEFAULT_MAX_DECOMPRESSED_BYTES, DEFAULT_MAX_INPUT_BYTES
from ._validation import (
    SPECIAL_NOTES,
    note_to_semitone,
    parse_note,
    semitone_to_note,
    validate_bool,
    validate_int,
    validate_note,
    validate_optional_int,
)
from .effects import Effect, EffectInfo, parse_effect_text
from .timeline import (
    LegatoMode,
    NoteEvent,
    _CellNoteControls,
    _iter_song_note_events,
    _resolve_note_pitch,
    _SimulatedStep,
)
from .timing import (
    TimingEvent,
    TimingSetup,
    _EMPTY_OUTCOME,
    _LoopTracker,
    _PlaybackOutcome,
    _simulate_with_outcome,
    _validate_playback_options,
)
from .types import _EMPTY_CELL, Cell, OrderMatrix, Subsong, Track
from .views import CellView, EffectView, PlaybackRowView, RowView, SongDifference, SongView, SubsongView

if TYPE_CHECKING:
    from .lint import LintReport
    from .optimize import CompactReport

__all__ = ["Song", "UNSET"]


class _UnsetType:
    """Sentinel distinguishing omitted arguments from explicit ``None``."""

    def __repr__(self) -> str:
        return "UNSET"


#: Sentinel distinguishing omitted optional arguments from explicit ``None``.
UNSET: Any = _UnsetType()

TSong = TypeVar("TSong", bound="Song")


class Song(ABC):
    """Base class shared by all structured chip-tracker formats.

    Every song contains one or more :class:`~pulseroll.Subsong` entries, each
    backed by a per-channel :class:`~pulseroll.OrderMatrix` and single-channel
    lazy :class:`~pulseroll.Track` patterns. All cell readers and writers use
    one uniform 0-based coordinate order: ``(order_idx, row, channel)``.
    """

    FORMAT_NAME: str = "generic"
    FILE_EXTENSIONS: tuple[str, ...] = ()
    MAX_EFFECT_COLUMNS: int = 8
    EFFECT_CODE_WIDTH: int = 1
    ALLOW_MISSING_EFFECT_PARAM: bool = False
    MIN_SEMITONE: int = 0
    MAX_SEMITONE: int = 119
    ALLOWED_SPECIAL_NOTES: frozenset[str] = SPECIAL_NOTES
    MIN_VOLUME: int | None = 0
    MAX_VOLUME: int | None = 64
    GLOBAL_EFFECT_CODES: frozenset[str] = frozenset()
    MAX_INSTRUMENTS: int = 256
    IMMUTABLE_SHARED_TRACK_ZERO: bool = False
    _HOLD_INSTRUMENT_VALUE: int | None = None
    _MIDI_PITCH_BEND_RESETS_ON_NOTE: ClassVar[bool] = False
    _CELL_CONTROLS_NEED_BARE_NOTES: ClassVar[bool] = False
    _EFFECT_DECODER: ClassVar[staticmethod[[Effect], EffectInfo] | None] = None
    _SUBSONG_DIFF_SKIP: ClassVar[frozenset[str]] = frozenset({"channel_names"})

    def __init__(
        self,
        *,
        n_channels: int = 4,
        n_rows: int = 64,
        title: str = "",
        author: str = "",
        system: str = "",
        tracker: str = "",
        tick_hz: float = 60.0,
        speeds: Sequence[int] = (6,),
        shared_track_pool: bool = False,
        supports_transposes: bool = False,
    ) -> None:
        for field_name, field_val in (
            ("title", title),
            ("author", author),
            ("system", system),
            ("tracker", tracker),
        ):
            if not isinstance(field_val, str):
                raise TypeError(f"Expected str for {field_name}, got {type(field_val).__name__}.")
        self.title: str = title
        self.author: str = author
        self.system: str = system
        self.tracker: str = tracker
        self.subsongs: list[Subsong] = [
            Subsong(
                n_channels,
                n_rows=n_rows,
                tick_hz=tick_hz,
                speeds=speeds,
                shared_track_pool=shared_track_pool,
                supports_transposes=supports_transposes,
            )
        ]
        self._current_subsong: int = 0
        self.instruments: list[Any] = []
        self.wavetables: list[Any] = []
        self.samples: list[Any] = []
        self.load_warnings: list[str] = []
        self._preloaded: tuple[object, bytes] | None = None
        self._max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES
        self._max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES

    # ------------------------------------------------------------------
    # Subsong management and convenience properties
    # ------------------------------------------------------------------

    @property
    def current_subsong(self) -> int:
        """Index (0-based) of the currently active subsong."""
        return self._current_subsong

    @current_subsong.setter
    def current_subsong(self, value: int) -> None:
        max_idx = max(0, len(self.subsongs) - 1)
        self._current_subsong = validate_int(value, min_value=0, max_value=max_idx, name="current_subsong")

    @property
    def n_subsongs(self) -> int:
        return len(self.subsongs)

    @property
    def subsong(self) -> Subsong:
        return self.subsongs[self.current_subsong]

    @property
    def orders(self) -> OrderMatrix:
        return self.subsong.orders

    @property
    def n_channels(self) -> int:
        return self.subsong.n_channels

    @property
    def n_orders(self) -> int:
        return self.subsong.n_orders

    @property
    def n_rows(self) -> int:
        return self.subsong.n_rows

    def _resolve_subsong(self, subsong: int | None) -> tuple[int, Subsong]:
        idx = self.current_subsong if subsong is None else validate_int(
            subsong, min_value=0, max_value=len(self.subsongs) - 1, name="subsong"
        )
        return idx, self.subsongs[idx]

    def select_subsong(self, idx: int) -> Subsong:
        """Make subsong ``idx`` (0-based) the active subsong and return it."""
        target = validate_int(idx, min_value=0, max_value=len(self.subsongs) - 1, name="subsong")
        self.current_subsong = target
        return self.subsongs[target]

    def add_subsong(self, name: str = "") -> int:
        """Append a new subsong matching the current subsong's channel count and return its index."""
        if not isinstance(name, str):
            raise TypeError(f"Expected str for subsong name, got {type(name).__name__}.")
        base = self.subsong
        new_sub = Subsong(
            base.n_channels,
            n_rows=base.n_rows,
            name=name,
            tick_hz=base.tick_hz,
            speeds=list(base.speeds),
            effect_columns=list(base.effect_columns),
            shared_track_pool=base.shared_track_pool,
            supports_transposes=base.orders.has_transposes,
            max_track_idx=base.orders._max_track_idx,
        )
        if base.shared_track_pool:
            new_sub.tracks = [base.tracks[0] for _ in range(base.n_channels)]
        self.subsongs.append(new_sub)
        return len(self.subsongs) - 1

    def remove_subsong(self, idx: int) -> None:
        """Remove subsong ``idx`` (at least one subsong must remain)."""
        if len(self.subsongs) <= 1:
            raise ValueError("Cannot remove the last remaining subsong.")
        target = validate_int(idx, min_value=0, max_value=len(self.subsongs) - 1, name="subsong")
        self.subsongs.pop(target)
        if target < self._current_subsong:
            self._current_subsong -= 1
        if self._current_subsong >= len(self.subsongs):
            self._current_subsong = len(self.subsongs) - 1

    # ------------------------------------------------------------------
    # Format validation hooks
    # ------------------------------------------------------------------

    def _validate_note_value(self, note: object) -> str:
        return validate_note(
            note,
            min_semitone=self.MIN_SEMITONE,
            max_semitone=self.MAX_SEMITONE,
            allowed_special=self.ALLOWED_SPECIAL_NOTES,
            allow_empty=True,
        )

    def _validate_note_for_channel(self, note: object, sub: Subsong, channel: int) -> str:
        """Validate a note value in the context of ``(sub, channel)``."""
        del sub, channel
        return self._validate_note_value(note)

    def _validate_instrument_value(self, instrument: object) -> int | None:
        return validate_optional_int(
            instrument,
            min_value=0,
            max_value=self.MAX_INSTRUMENTS - 1,
            name="instrument",
        )

    def _validate_volume_value(self, volume: object) -> int | None:
        if volume is None:
            return None
        if self.MIN_VOLUME is None or self.MAX_VOLUME is None:
            raise NotImplementedError(f"{self.FORMAT_NAME} does not support a cell volume column.")
        return validate_int(volume, min_value=self.MIN_VOLUME, max_value=self.MAX_VOLUME, name="volume")

    def _coerce_effect(self, effect: object) -> Effect | None:
        if effect is None or effect == "":
            return None
        if isinstance(effect, Effect):
            if len(effect.code) != self.EFFECT_CODE_WIDTH:
                raise ValueError(
                    f"{self.FORMAT_NAME} effect code must have width {self.EFFECT_CODE_WIDTH}, got {effect.code!r}."
                )
            if effect.param is None and not self.ALLOW_MISSING_EFFECT_PARAM:
                raise ValueError(f"{self.FORMAT_NAME} requires an explicit effect parameter (got {effect!r}).")
            return effect
        if isinstance(effect, str):
            return parse_effect_text(
                effect,
                code_width=self.EFFECT_CODE_WIDTH,
                allow_missing_param=self.ALLOW_MISSING_EFFECT_PARAM,
            )
        raise TypeError(f"Expected Effect, str, or None, got {type(effect).__name__}.")

    def _is_global_effect(self, effect: Effect) -> bool:
        return effect.code in self.GLOBAL_EFFECT_CODES

    def _same_global_effect_family(self, existing: Effect, replacement: Effect) -> bool:
        """Return True if ``replacement`` may overwrite global ``existing`` under ``if_occupied='replace'``."""
        return existing.code == replacement.code

    def _effective_n_orders(self, sub: Subsong) -> int:
        return sub.n_orders

    def _channel_order_track(self, sub: Subsong, order_idx: int, channel: int) -> int | None:
        return sub.orders.get(order_idx, channel)

    def _track_n_rows(self, sub: Subsong, channel: int, track_idx: int) -> int:
        track = sub.get_track(channel, track_idx)
        return track.n_rows if track is not None else sub.n_rows

    def _ensure_track(self, sub: Subsong, channel: int, track_idx: int) -> Track:
        track = sub.get_track(channel, track_idx)
        if track is None:
            ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
            idx = validate_int(track_idx, min_value=0, max_value=sub.orders._max_track_idx, name="track_idx")
            track = Track(self._track_n_rows(sub, ch, idx))
            sub.tracks[ch][idx] = track
        return track

    def _validate_coords(
        self,
        sub: Subsong,
        order_idx: int,
        row: int,
        channel: int,
    ) -> tuple[int, int, int, int]:
        n_orders = self._effective_n_orders(sub)
        if n_orders <= 0:
            raise ValueError("Subsong has no order entries.")
        o = validate_int(order_idx, min_value=0, max_value=n_orders - 1, name="order_idx")
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        track_idx = self._channel_order_track(sub, o, ch)
        if track_idx is None:
            raise ValueError(f"Channel {ch} has no order entry at order_idx={o}.")
        max_rows = self._track_n_rows(sub, ch, track_idx)
        r = validate_int(row, min_value=0, max_value=max_rows - 1, name="row")
        return o, r, ch, track_idx

    def _is_immutable_track(self, sub: Subsong, track_idx: int) -> bool:
        return self.IMMUTABLE_SHARED_TRACK_ZERO and sub.shared_track_pool and track_idx == 0

    def _guard_mutable_track(self, sub: Subsong, track_idx: int) -> None:
        if self._is_immutable_track(sub, track_idx):
            raise ValueError(
                f"{self.FORMAT_NAME} track 0 is the immutable empty track; assign a non-zero track index first."
            )

    # ------------------------------------------------------------------
    # Cell & effect reading and editing: uniform (order_idx, row, channel)
    # ------------------------------------------------------------------

    def _format_effect(self, effect: Effect) -> str:
        """Format an :class:`Effect` in format-native text notation (overridden for decimal formats)."""
        return effect.raw()

    def _effect_xy(self, effect: Effect) -> tuple[int | None, int | None]:
        """Split an :class:`Effect` parameter into ``(x, y)`` digits (hex nibbles by default)."""
        return effect.x, effect.y

    def _format_cell_ascii(self, cell: Cell) -> str:
        """Render a :class:`Cell` for :meth:`to_ascii` (default ``repr(cell)``)."""
        return repr(cell)

    def get_track(self, channel: int, track_idx: int, *, subsong: int | None = None) -> Track | None:
        """Return the stored :class:`Track` for ``(channel, track_idx)``, or ``None``."""
        _, sub = self._resolve_subsong(subsong)
        return sub.get_track(channel, track_idx)

    def get_track_at(self, order_idx: int, channel: int, *, subsong: int | None = None) -> Track | None:
        """Return the :class:`Track` referenced by ``orders[order_idx, channel]``."""
        _, sub = self._resolve_subsong(subsong)
        o = validate_int(order_idx, min_value=0, max_value=sub.n_orders - 1, name="order_idx")
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        track_idx = self._channel_order_track(sub, o, ch)
        if track_idx is None:
            return None
        return sub.get_track(ch, track_idx)

    def get_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        subsong: int | None = None,
    ) -> CellView:
        """Return an immutable :class:`CellView` at ``(order_idx, row, channel)`` without materializing empty cells.

        Note: validates ``row`` strictly against the referenced track's length
        (or ``subsong.n_rows`` when unallocated), whereas :meth:`iter_rows` pads
        shorter tracks to the longest track in the order.
        """
        _, sub = self._resolve_subsong(subsong)
        o, r, ch, track_idx = self._validate_coords(sub, order_idx, row, channel)
        track = sub.get_track(ch, track_idx)
        if track is None:
            return CellView(o, r, ch, track_idx, "", None, None, ())
        cell = track.peek_cell(r)
        return CellView(o, r, ch, track_idx, cell.note, cell.instrument, cell.volume, cell.effects)

    def get_cell_raw(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        subsong: int | None = None,
    ) -> Cell:
        """Return the live mutable :class:`Cell` at ``(order_idx, row, channel)``."""
        _, sub = self._resolve_subsong(subsong)
        o, r, ch, track_idx = self._validate_coords(sub, order_idx, row, channel)
        self._guard_mutable_track(sub, track_idx)
        track = self._ensure_track(sub, ch, track_idx)
        return track.get_cell(r)

    def _validate_cell_before_store(self, cell: Cell) -> Cell:
        """Format hook to validate and canonicalize a complete :class:`Cell` before storing."""
        return cell

    def set_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        note: str | Any = UNSET,
        instrument: int | None | Any = UNSET,
        volume: int | None | Any = UNSET,
        effects: Sequence[Effect | str | None] | Any = UNSET,
        subsong: int | None = None,
    ) -> None:
        """Edit one or more fields of the cell at ``(order_idx, row, channel)`` with edit-time validation."""
        _, sub = self._resolve_subsong(subsong)
        _, r, ch, track_idx = self._validate_coords(sub, order_idx, row, channel)
        self._guard_mutable_track(sub, track_idx)

        new_note = UNSET if note is UNSET else self._validate_note_for_channel(note, sub, ch)
        new_inst = UNSET if instrument is UNSET else self._validate_instrument_value(instrument)
        new_vol = UNSET if volume is UNSET else self._validate_volume_value(volume)
        new_effects: tuple[Effect | None, ...] | Any = UNSET
        if effects is not UNSET:
            if isinstance(effects, (str, bytes, bytearray, memoryview)):
                raise TypeError(
                    f"Expected a sequence of Effect/str/None for effects, got {type(effects).__name__}."
                )
            fx_seq = list(effects)
            max_cols = sub.effect_columns[ch]
            if len(fx_seq) > max_cols:
                raise ValueError(
                    f"Channel {ch} has {max_cols} effect column(s); got {len(fx_seq)} effects."
                )
            coerced = [self._coerce_effect(fx) for fx in fx_seq]
            existing_tr = sub.get_track(ch, track_idx)
            if existing_tr is not None and r < existing_tr.n_rows:
                existing_cell = existing_tr.peek_cell(r)
                for col_idx, new_fx in enumerate(coerced):
                    if new_fx is None:
                        continue
                    old_fx = existing_cell.get_effect(col_idx)
                    if (
                        old_fx is not None
                        and self._is_global_effect(old_fx)
                        and not self._same_global_effect_family(old_fx, new_fx)
                    ):
                        raise ValueError(
                            f"Refusing to overwrite global effect {self._format_effect(old_fx)!r} with {self._format_effect(new_fx)!r}; "
                            "clear it explicitly or use set_effect(..., if_occupied='free_column'/'free_channel')."
                        )
            end = len(coerced)
            while end > 0 and coerced[end - 1] is None:
                end -= 1
            new_effects = tuple(coerced[:end])

        track = self._ensure_track(sub, ch, track_idx)
        cell = track.peek_cell(r).copy()
        if new_note is not UNSET:
            cell.note = new_note
        if new_inst is not UNSET:
            cell.instrument = new_inst
        if new_vol is not UNSET:
            cell.volume = new_vol
        if new_effects is not UNSET:
            cell.effects = new_effects
        cell = self._validate_cell_before_store(cell)
        track.set_cell(r, cell)

    def set_note(
        self,
        order_idx: int,
        row: int,
        channel: int,
        note: str = "",
        *,
        instrument: int | None | Any = UNSET,
        volume: int | None | Any = UNSET,
        effect: Effect | str | None | Any = UNSET,
        column: int = 0,
        effect_column: int | None = None,
        if_occupied: Literal["replace", "overwrite", "free_column", "free_channel", "raise", "error"] = "replace",
        subsong: int | None = None,
    ) -> None:
        """Write a note (and optionally instrument, volume, and one effect column) at ``(order_idx, row, channel)``."""
        _policy_map: dict[str, Literal["replace", "free_column", "free_channel", "raise"]] = {
            "replace": "replace",
            "overwrite": "replace",
            "free_column": "free_column",
            "free_channel": "free_channel",
            "raise": "raise",
            "error": "raise",
        }
        if if_occupied not in _policy_map:
            raise ValueError(
                f"Invalid if_occupied policy {if_occupied!r}; expected 'replace'/'overwrite', "
                "'free_column', 'free_channel', or 'raise'/'error'."
            )
        policy = _policy_map[if_occupied]
        if effect_column is not None and column != 0:
            raise ValueError("Pass either 'column' or 'effect_column', not both.")
        eff_col = column if effect_column is None else effect_column

        if effect is not UNSET:
            # Pre-validate effect/column/collision-policy/cell rules before committing note/instrument/volume.
            _, sub = self._resolve_subsong(subsong)
            o, r, ch, track_idx = self._validate_coords(sub, order_idx, row, channel)
            self._guard_mutable_track(sub, track_idx)
            col = validate_int(eff_col, min_value=0, max_value=sub.effect_columns[ch] - 1, name="effect_column")
            coerced = self._coerce_effect(effect)
            tr = sub.get_track(ch, track_idx)
            preview = (
                tr.peek_cell(r).copy()
                if (tr is not None and r < tr.n_rows)
                else Cell()
            )
            target_ch, target_col = ch, col
            if coerced is not None:
                existing = preview.get_effect(col)
                if existing is not None:
                    if policy == "raise":
                        raise ValueError(
                            f"Effect slot (order={o}, row={r}, channel={ch}, column={col}) is already occupied by {self._format_effect(existing)!r}."
                        )
                    if policy == "replace":
                        if (
                            self._is_global_effect(existing)
                            and not self._same_global_effect_family(existing, coerced)
                        ):
                            raise ValueError(
                                f"Refusing to overwrite global effect {self._format_effect(existing)!r} with {self._format_effect(coerced)!r}; "
                                "clear it explicitly or use if_occupied='free_column'/'free_channel'."
                            )
                    elif policy == "free_column":
                        found_col: int | None = None
                        for cand_col in range(sub.effect_columns[ch]):
                            if preview.get_effect(cand_col) is None:
                                found_col = cand_col
                                break
                        if found_col is None:
                            raise ValueError(f"No free effect column at (order={o}, row={r}, channel={ch}).")
                        target_col = found_col
                    elif policy == "free_channel":
                        found_pair: tuple[int, int] | None = None
                        for offset in range(sub.n_channels):
                            cand_ch = (ch + offset) % sub.n_channels
                            t_idx = self._channel_order_track(sub, o, cand_ch)
                            if t_idx is None or self._is_immutable_track(sub, t_idx):
                                continue
                            cand_rows = self._track_n_rows(sub, cand_ch, t_idx)
                            if r >= cand_rows:
                                continue
                            cand_tr = sub.get_track(cand_ch, t_idx)
                            cand_cell = (
                                cand_tr.peek_cell(r)
                                if (cand_tr is not None and r < cand_tr.n_rows)
                                else Cell()
                            )
                            for cand_col in range(sub.effect_columns[cand_ch]):
                                if cand_cell.get_effect(cand_col) is None:
                                    found_pair = (cand_ch, cand_col)
                                    break
                            if found_pair is not None:
                                break
                        if found_pair is None:
                            raise ValueError(f"No free effect slot across any channel at (order={o}, row={r}).")
                        target_ch, target_col = found_pair
            preview.note = self._validate_note_for_channel(note, sub, ch)
            if instrument is not UNSET:
                preview.instrument = self._validate_instrument_value(instrument)
            if volume is not UNSET:
                preview.volume = self._validate_volume_value(volume)
            if target_ch == ch:
                preview.set_effect(target_col, coerced)
            else:
                alt_tid = self._channel_order_track(sub, o, target_ch)
                alt_tr = sub.get_track(target_ch, alt_tid) if alt_tid is not None else None
                alt_preview = (
                    alt_tr.peek_cell(r).copy()
                    if (alt_tr is not None and r < alt_tr.n_rows)
                    else Cell()
                )
                alt_preview.set_effect(target_col, coerced)
                self._validate_cell_before_store(alt_preview)
            self._validate_cell_before_store(preview)
        self.set_cell(
            order_idx,
            row,
            channel,
            note=note,
            instrument=instrument,
            volume=volume,
            subsong=subsong,
        )
        if effect is not UNSET:
            self.set_effect(order_idx, row, channel, effect, column=eff_col, if_occupied=policy, subsong=subsong)

    def set_volume(
        self,
        order_idx: int,
        row: int,
        channel: int,
        volume: int | None,
        *,
        subsong: int | None = None,
    ) -> None:
        """Set or clear the volume column at ``(order_idx, row, channel)``."""
        self.set_cell(order_idx, row, channel, volume=volume, subsong=subsong)

    def set_effect(
        self,
        order_idx: int,
        row: int,
        channel: int,
        effect: Effect | str | None,
        *,
        column: int = 0,
        if_occupied: Literal["replace", "free_column", "free_channel", "raise"] = "replace",
        subsong: int | None = None,
    ) -> tuple[int, int]:
        """Write or clear an effect at ``(order_idx, row, channel)`` and return ``(written_channel, written_column)``."""
        if if_occupied not in ("replace", "free_column", "free_channel", "raise"):
            raise ValueError(
                f"Invalid if_occupied policy {if_occupied!r}; expected 'replace', 'free_column', 'free_channel', or 'raise'."
            )
        _, sub = self._resolve_subsong(subsong)
        o, r, ch, track_idx = self._validate_coords(sub, order_idx, row, channel)
        max_cols = sub.effect_columns[ch]
        col = validate_int(column, min_value=0, max_value=max_cols - 1, name="column")
        coerced = self._coerce_effect(effect)

        if coerced is None:
            self._guard_mutable_track(sub, track_idx)
            track = sub.get_track(ch, track_idx)
            if track is not None:
                cell = track.peek_cell(r).copy()
                cell.set_effect(col, None)
                track.set_cell(r, cell)
            return ch, col

        def _existing_at(target_ch: int, target_col: int) -> Effect | None:
            t_idx = self._channel_order_track(sub, o, target_ch)
            if t_idx is None:
                return None
            tr = sub.get_track(target_ch, t_idx)
            if tr is None or r >= tr.n_rows:
                return None
            return tr.peek_cell(r).get_effect(target_col)

        existing = _existing_at(ch, col)
        target_ch, target_col = ch, col
        immutable_requested = self._is_immutable_track(sub, track_idx)

        if existing is not None or (if_occupied == "free_channel" and immutable_requested):
            if if_occupied == "raise" and existing is not None:
                raise ValueError(
                    f"Effect slot (order={o}, row={r}, channel={ch}, column={col}) is already occupied by {self._format_effect(existing)!r}."
                )
            if if_occupied == "replace" and existing is not None:
                if self._is_global_effect(existing) and not self._same_global_effect_family(existing, coerced):
                    raise ValueError(
                        f"Refusing to overwrite global effect {self._format_effect(existing)!r} with {self._format_effect(coerced)!r}; "
                        "clear it explicitly or use if_occupied='free_column'/'free_channel'."
                    )
            elif if_occupied == "free_column":
                found_col: int | None = None
                for cand_col in range(sub.effect_columns[ch]):
                    if _existing_at(ch, cand_col) is None:
                        found_col = cand_col
                        break
                if found_col is None:
                    raise ValueError(f"No free effect column at (order={o}, row={r}, channel={ch}).")
                target_col = found_col
            elif if_occupied == "free_channel":
                found_pair: tuple[int, int] | None = None
                # Search starting from the requested channel, wrapping around
                for offset in range(sub.n_channels):
                    cand_ch = (ch + offset) % sub.n_channels
                    t_idx = self._channel_order_track(sub, o, cand_ch)
                    if t_idx is None or self._is_immutable_track(sub, t_idx):
                        continue
                    cand_rows = self._track_n_rows(sub, cand_ch, t_idx)
                    if r >= cand_rows:
                        continue
                    for cand_col in range(sub.effect_columns[cand_ch]):
                        if _existing_at(cand_ch, cand_col) is None:
                            found_pair = (cand_ch, cand_col)
                            break
                    if found_pair is not None:
                        break
                if found_pair is None:
                    raise ValueError(f"No free effect slot across any channel at (order={o}, row={r}).")
                target_ch, target_col = found_pair

        target_track_idx = self._channel_order_track(sub, o, target_ch)
        assert target_track_idx is not None
        self._guard_mutable_track(sub, target_track_idx)
        target_track = self._ensure_track(sub, target_ch, target_track_idx)
        cell = target_track.peek_cell(r).copy()
        cell.set_effect(target_col, coerced)
        cell = self._validate_cell_before_store(cell)
        target_track.set_cell(r, cell)
        return target_ch, target_col

    def clear_effect(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        column: int | None = None,
        subsong: int | None = None,
    ) -> None:
        """Clear one effect column (or all effect columns when ``column=None``) at ``(order_idx, row, channel)``."""
        _, sub = self._resolve_subsong(subsong)
        _, r, ch, track_idx = self._validate_coords(sub, order_idx, row, channel)
        self._guard_mutable_track(sub, track_idx)
        track = sub.get_track(ch, track_idx)
        if track is None:
            return
        cell = track.peek_cell(r).copy()
        if column is None:
            cell.effects = ()
        else:
            col = validate_int(column, min_value=0, max_value=sub.effect_columns[ch] - 1, name="column")
            cell.set_effect(col, None)
        track.set_cell(r, cell)

    def clear_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        preserve_global_effects: bool = False,
        subsong: int | None = None,
    ) -> None:
        """Clear the cell at ``(order_idx, row, channel)``, optionally keeping global timing/flow effects."""
        preserve_flag = validate_bool(preserve_global_effects, name="preserve_global_effects")
        _, sub = self._resolve_subsong(subsong)
        _, r, ch, track_idx = self._validate_coords(sub, order_idx, row, channel)
        self._guard_mutable_track(sub, track_idx)
        track = sub.get_track(ch, track_idx)
        if track is None:
            return
        if not preserve_flag:
            track.set_cell(r, Cell())
            return
        old = track.peek_cell(r)
        kept = [fx if (fx is not None and self._is_global_effect(fx)) else None for fx in old.effects]
        track.set_cell(r, Cell("", None, None, kept))

    def clear_channel_notes(
        self,
        channel: int,
        *,
        preserve_global_effects: bool = True,
        subsong: int | None = None,
    ) -> None:
        """Clear all notes/instruments/volumes in ``channel`` across its order-referenced tracks."""
        preserve_flag = validate_bool(preserve_global_effects, name="preserve_global_effects")
        sub_idx, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        eff_orders = self._effective_n_orders(sub)
        refs_by_tid: dict[int, list[tuple[int, int]]] = {}
        for o in range(eff_orders):
            track_idx = self._channel_order_track(sub, o, ch)
            if track_idx is None:
                continue
            refs_by_tid.setdefault(track_idx, []).append((o, ch))

        shared_elsewhere: set[int] = set()
        if sub.shared_track_pool and sub.tracks:
            pool_id = id(sub.tracks[0])
            for s_i, s_obj in enumerate(self.subsongs):
                if not s_obj.shared_track_pool or not s_obj.tracks or id(s_obj.tracks[0]) != pool_id:
                    continue
                s_eff = self._effective_n_orders(s_obj)
                for o in range(s_eff):
                    for other_ch in range(s_obj.n_channels):
                        if s_i == sub_idx and other_ch == ch:
                            continue
                        t_other = self._channel_order_track(s_obj, o, other_ch)
                        if t_other is not None:
                            shared_elsewhere.add(t_other)

        for track_idx, target_refs in refs_by_tid.items():
            if self._is_immutable_track(sub, track_idx):
                continue
            track = sub.get_track(ch, track_idx)
            if track is None:
                continue
            if track_idx in shared_elsewhere:
                cloned = self._clone_shared_track(sub_idx, track_idx, target_refs)
                if cloned is not None:
                    track = cloned
            for r, cell in list(track.iter_nonempty()):
                if preserve_flag:
                    kept = [fx if (fx is not None and self._is_global_effect(fx)) else None for fx in cell.effects]
                    track.set_cell(r, Cell("", None, None, kept))
                else:
                    track.set_cell(r, Cell())

    def set_channel_enabled(
        self,
        channel: int,
        enabled: bool,
        *,
        subsong: int | None = None,
    ) -> None:
        """Mute or unmute ``channel`` in the specified subsong."""
        _, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        sub.channel_enabled[ch] = validate_bool(enabled, name="enabled")

    # ------------------------------------------------------------------
    # Bulk editing & cleanup
    # ------------------------------------------------------------------

    def _default_transpose_channels(self, subsong_idx: int) -> set[int]:
        """Return default melodic channel indices transposed when ``channels=None``.

        Skips percussion, noise, DPCM, and rhythm channels identified by
        :meth:`_is_percussion_channel` so default transposes never corrupt
        drum keymaps or LFSR noise indices. Pass explicit ``channels=[...]``
        to target any channel intentionally.
        """
        return {
            ch
            for ch in range(self.subsongs[subsong_idx].n_channels)
            if not self._is_percussion_channel(subsong_idx, ch)
        }

    def _is_transposable_cell(
        self,
        subsong_idx: int,
        channel: int,
        cell: Cell | CellView,
        running_inst: int | None,
    ) -> bool:
        """Return ``True`` when ``cell`` should be shifted by default ``transpose()``."""
        del subsong_idx, channel, cell, running_inst
        return True

    def _clone_shared_track(
        self,
        subsong_idx: int,
        old_tid: int,
        target_refs: Sequence[tuple[int, int]],
    ) -> Track | None:
        """Clone a shared-pool track for ``target_refs`` (``(order_idx, channel)``) before mutation.

        Returns the newly allocated :class:`Track`, or ``None`` if cloning is
        unsupported or the shared pool is full.
        """
        sub = self.subsongs[subsong_idx]
        if not sub.shared_track_pool or not sub.tracks:
            return None
        pool = sub.tracks[0]
        src = pool.get(old_tid)
        if src is None:
            return None
        max_tid = sub.orders._max_track_idx
        new_tid: int | None = None
        for cand in range(0, max_tid + 1):
            if cand not in pool and not self._is_immutable_track(sub, cand):
                new_tid = cand
                break
        if new_tid is None:
            return None
        cloned = src.copy()
        pool[new_tid] = cloned
        for o, ch in target_refs:
            sub.orders.set(o, ch, new_tid)
        return cloned

    def transpose(
        self,
        semitones: int,
        *,
        channels: Iterable[int] | None = None,
        instruments: Iterable[int] | None = None,
        orders: Iterable[int] | None = None,
        subsong: int | None = None,
        clamp: bool = False,
    ) -> None:
        """Transpose pitch notes by ``semitones`` without double-transposing shared tracks.

        When ``channels=None``, non-melodic percussion/noise/DPCM/rhythm channels
        (per :meth:`_is_percussion_channel`) are skipped automatically. On
        shared-track-pool formats where a melodic channel shares a track object
        with a skipped channel, the shared track is cloned on write before
        mutating so skipped channels remain untouched.
        """
        delta = validate_int(semitones, name="semitones")
        clamp_flag = validate_bool(clamp, name="clamp")
        sub_idx, sub = self._resolve_subsong(subsong)
        ch_set = (
            self._default_transpose_channels(sub_idx)
            if channels is None
            else {validate_int(c, min_value=0, max_value=sub.n_channels - 1, name="channel") for c in channels}
        )
        ins_set = (
            None
            if instruments is None
            else {validate_int(i, min_value=0, name="instrument") for i in instruments}
        )
        eff_orders = self._effective_n_orders(sub)
        if orders is None:
            order_set: Sequence[int] = range(eff_orders)
        else:
            order_list = list(orders)
            if eff_orders <= 0:
                if order_list:
                    raise ValueError("Subsong has no order entries.")
                order_set = []
            else:
                order_set = [validate_int(o, min_value=0, max_value=eff_orders - 1, name="order_idx") for o in order_list]
        if delta == 0:
            return

        # Deduplicate Track objects by identity so repeated orders / shared pools transpose once.
        tracks_to_edit: list[tuple[int, int, Track, int | None]] = []
        seen_ids: set[int] = set()
        target_refs_by_id: dict[int, list[tuple[int, int]]] = {}
        ch_running_inst: dict[int, int | None] = {}
        for o in order_set:
            for ch in ch_set:
                t_idx = self._channel_order_track(sub, o, ch)
                if t_idx is None or self._is_immutable_track(sub, t_idx):
                    continue
                track = sub.get_track(ch, t_idx)
                if track is None:
                    continue
                tid_key = id(track)
                target_refs_by_id.setdefault(tid_key, []).append((o, ch))
                init_inst = ch_running_inst.get(ch)
                if tid_key not in seen_ids:
                    seen_ids.add(tid_key)
                    tracks_to_edit.append((ch, t_idx, track, init_inst))
                cur_inst = init_inst
                for _, cell in track.iter_nonempty():
                    if cell.instrument is not None:
                        cur_inst = cell.instrument
                ch_running_inst[ch] = cur_inst

        # Two-pass validate then mutate so failures leave the song unchanged.
        planned_by_track: dict[int, tuple[int, Track, list[tuple[int, str]]]] = {}
        for ch, t_idx, track, init_inst in tracks_to_edit:
            cur_inst = init_inst
            edits: list[tuple[int, str]] = []
            for r, cell in track.iter_nonempty():
                if cell.instrument is not None:
                    cur_inst = cell.instrument
                if not cell.note or parse_note(cell.note) is None:
                    continue
                if ins_set is not None:
                    if cell.instrument not in ins_set:
                        continue
                elif not self._is_transposable_cell(sub_idx, ch, cell, cur_inst):
                    continue
                shifted = note_to_semitone(cell.note) + delta
                if shifted < self.MIN_SEMITONE or shifted > self.MAX_SEMITONE:
                    if not clamp_flag:
                        lo = semitone_to_note(self.MIN_SEMITONE)
                        hi = semitone_to_note(self.MAX_SEMITONE)
                        raise ValueError(
                            f"Transposing {cell.note!r} by {delta:+d} leaves allowed range {lo}..{hi}."
                        )
                    shifted = max(self.MIN_SEMITONE, min(self.MAX_SEMITONE, shifted))
                edits.append((r, semitone_to_note(shifted)))
            if edits:
                planned_by_track[id(track)] = (t_idx, track, edits)

        if not planned_by_track:
            return

        skipped_track_ids: set[int] = set()
        if sub.shared_track_pool:
            order_set_lookup = set(order_set)
            for o in range(eff_orders):
                for ch in range(sub.n_channels):
                    if ch in ch_set and o in order_set_lookup:
                        continue
                    t_idx = self._channel_order_track(sub, o, ch)
                    if t_idx is None:
                        continue
                    tr = sub.get_track(ch, t_idx)
                    if tr is not None:
                        skipped_track_ids.add(id(tr))

        for tid_key, (t_idx, track, edits) in planned_by_track.items():
            dst_track = track
            if sub.shared_track_pool and tid_key in skipped_track_ids:
                cloned = self._clone_shared_track(sub_idx, t_idx, target_refs_by_id[tid_key])
                if cloned is not None:
                    dst_track = cloned
            for r, new_note in edits:
                updated = dst_track.peek_cell(r).copy()
                updated.note = new_note
                dst_track.set_cell(r, updated)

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
        """Copy one track from ``other`` into this song, validating all cells against this format."""
        if not isinstance(other, Song):
            raise TypeError(f"Expected Song for other, got {type(other).__name__}.")
        _, src_sub = other._resolve_subsong(src_subsong)
        _, dst_sub = self._resolve_subsong(dst_subsong)
        src_track = src_sub.get_track(src_channel, src_track_idx)
        if src_track is None:
            raise KeyError(f"Source track (channel={src_channel}, track={src_track_idx}) does not exist.")
        dst_ch = validate_int(dst_channel, min_value=0, max_value=dst_sub.n_channels - 1, name="dst_channel")
        dst_idx = validate_int(
            dst_track_idx,
            min_value=0,
            max_value=dst_sub.orders._max_track_idx,
            name="dst_track_idx",
        )
        self._guard_mutable_track(dst_sub, dst_idx)
        if src_track.n_rows > dst_sub.n_rows:
            raise ValueError(
                f"Source track has {src_track.n_rows} rows, which exceeds destination subsong row length {dst_sub.n_rows}."
            )

        copied: dict[int, Cell] = {}
        max_cols = dst_sub.effect_columns[dst_ch]
        for r, cell in src_track.iter_nonempty():
            note = self._validate_note_for_channel(cell.note, dst_sub, dst_ch)
            inst = self._validate_instrument_value(cell.instrument)
            vol = None if (self.MIN_VOLUME is None or cell.volume is None) else self._validate_volume_value(cell.volume)
            fx_list = [self._coerce_effect(fx) for fx in cell.effects[:max_cols]]
            copied[r] = Cell(note, inst, vol, fx_list)
        dst_sub.set_track(dst_ch, dst_idx, Track._from_cells(src_track.n_rows, copied, name=src_track.name))

    def remove_unused_tracks(self, *, subsong: int | None = None) -> dict[tuple[int | None, int], int]:
        """Remove unreferenced tracks and compact track indices; return old->new index mapping."""
        _, sub = self._resolve_subsong(subsong)
        mapping: dict[tuple[int | None, int], int] = {}

        if sub.shared_track_pool:
            # Shared pools may span multiple subsongs (e.g. HivelyTracker).
            pool = sub.tracks[0]
            used: set[int] = set()
            if self._is_immutable_track(sub, 0):
                used.add(0)
            for s in self.subsongs:
                if s.tracks[0] is pool:
                    for row in s.orders:
                        used.update(row)
            ordered = sorted(used)
            remap = {old: new for new, old in enumerate(ordered)}
            new_pool: dict[int, Track] = {}
            for old, new in remap.items():
                if old in pool:
                    new_pool[new] = pool[old]
                mapping[(None, old)] = new
            pool.clear()
            pool.update(new_pool)
            seen_orders: set[int] = set()
            for s in self.subsongs:
                if s.tracks[0] is pool and id(s.orders) not in seen_orders:
                    seen_orders.add(id(s.orders))
                    for o in range(s.n_orders):
                        for ch in range(s.n_channels):
                            s.orders.set(o, ch, remap[s.orders.get(o, ch)])
            return mapping

        for ch in range(sub.n_channels):
            bank = sub.tracks[ch]
            used_ch = sorted(set(sub.orders.channel_order(ch)))
            remap_ch = {old: new for new, old in enumerate(used_ch)}
            new_bank: dict[int, Track] = {}
            for old, new in remap_ch.items():
                if old in bank:
                    new_bank[new] = bank[old]
                mapping[(ch, old)] = new
            sub.tracks[ch] = new_bank
            for o in range(sub.n_orders):
                sub.orders.set(o, ch, remap_ch[sub.orders.get(o, ch)])
        return mapping

    def _remap_track_instruments(self, remap_fn: Callable[[int], int | None]) -> None:
        """Apply ``remap_fn`` to every non-``None`` instrument index across all unique tracks."""
        seen_tracks: set[int] = set()
        for sub in self.subsongs:
            for _, _, track in sub.iter_unique_tracks():
                if id(track) in seen_tracks:
                    continue
                seen_tracks.add(id(track))
                for r, cell in list(track.iter_nonempty()):
                    if cell.instrument is not None:
                        new_ins = remap_fn(cell.instrument)
                        if new_ins != cell.instrument:
                            updated = cell.copy()
                            updated.instrument = new_ins
                            track.set_cell(r, updated)

    def _compact_whole_pattern_tracks(
        self,
        sub: Subsong,
        *,
        skip_orders: Container[int] = frozenset(),
    ) -> tuple[dict[int, int], dict[tuple[int | None, int], int]]:
        """Compact whole-pattern track banks referenced by ``sub.orders`` (skipping jump orders)."""
        used_pats: set[int] = set()
        for o in range(sub.n_orders):
            if o in skip_orders:
                continue
            for ch in range(sub.n_channels):
                used_pats.add(sub.orders.get(o, ch))
        pat_remap = {old: new for new, old in enumerate(sorted(used_pats))}
        mapping: dict[tuple[int | None, int], int] = {}
        for ch in range(sub.n_channels):
            old_bank = sub.tracks[ch]
            new_bank: dict[int, Track] = {}
            for old_p, new_p in pat_remap.items():
                if old_p in old_bank:
                    new_bank[new_p] = old_bank[old_p]
                mapping[(ch, old_p)] = new_p
            sub.tracks[ch] = new_bank
        for o in range(sub.n_orders):
            if o in skip_orders:
                for ch in range(sub.n_channels):
                    sub.orders.set(o, ch, 0)
            else:
                for ch in range(sub.n_channels):
                    sub.orders.set(o, ch, pat_remap[sub.orders.get(o, ch)])
        return pat_remap, mapping

    def remove_unused_instruments(self) -> dict[int, int]:
        """Remove instruments unreferenced across all subsongs, renumbering cells accordingly."""
        used: set[int] = set()
        for idx in range(len(self.subsongs)):
            used.update(self.get_used_instruments(scope="order", order="sorted", subsong=idx))
        old_count = len(self.instruments)
        kept_indices = [i for i in range(old_count) if i in used]
        remap = {old: new for new, old in enumerate(kept_indices)}
        self.instruments = [self.instruments[i] for i in kept_indices]
        self._remap_track_instruments(lambda ins: remap.get(ins) if ins < old_count else ins)
        return remap

    def compact(
        self,
        *,
        deduplicate_tracks: bool = True,
        deduplicate_instruments: bool = False,
        prune_unreachable_orders: bool = True,
        prune_unused_tracks: bool = True,
        prune_unused_instruments: bool = True,
        prune_unused_assets: bool = True,
        strip_redundant_cells: bool = False,
        max_steps: int = 250_000,
    ) -> CompactReport:
        """Compact and optimize this song in place while preserving playback equivalence.

        Delegates to :func:`pulseroll.optimize.compact_song` and returns a
        :class:`~pulseroll.optimize.CompactReport` summarizing byte savings and
        every structural optimization performed.

        Set ``deduplicate_instruments=True`` to merge exact-content duplicate
        instrument definitions before pruning unused slots.

        Set ``strip_redundant_cells=True`` to also clear redundant same-volume
        cells on continuation rows (rows with no note trigger, no instrument
        change, and no active volume-modifying or row-delay effects). Note that
        repeated instrument numbers on new note triggers are preserved because
        re-triggering a note resets/reloads the instrument envelope.
        """
        from .optimize import compact_song

        return compact_song(
            self,
            deduplicate_tracks=deduplicate_tracks,
            deduplicate_instruments=deduplicate_instruments,
            prune_unreachable_orders=prune_unreachable_orders,
            prune_unused_tracks=prune_unused_tracks,
            prune_unused_instruments=prune_unused_instruments,
            prune_unused_assets=prune_unused_assets,
            strip_redundant_cells=strip_redundant_cells,
            max_steps=max_steps,
        )

    def split_stems(
        self: TSong,
        *,
        groups: Mapping[str, Sequence[int]] | Sequence[Sequence[int]] | None = None,
        by: Literal["channel", "chip"] = "channel",
        subsong: int | None = None,
        relocate_global_effects: bool = True,
        prune_unused: bool = False,
    ) -> dict[str, TSong]:
        """Split this song into sync-safe independent playable stem songs.

        Delegates to :func:`pulseroll.stems.split_stems` without mutating ``self``.
        """
        from .stems import split_stems as _split_stems

        return _split_stems(
            self,
            groups=groups,
            by=by,
            subsong=subsong,
            relocate_global_effects=relocate_global_effects,
            prune_unused=prune_unused,
        )

    # ------------------------------------------------------------------
    # Inspection, iteration, views, ASCII dump
    # ------------------------------------------------------------------

    def decode_effect(self, effect: Effect | str) -> EffectInfo:
        """Decode an effect command into an :class:`EffectInfo`."""
        fx = self._coerce_effect(effect)
        if fx is None:
            raise ValueError("Cannot decode an empty effect.")
        decoder = type(self)._EFFECT_DECODER
        if decoder is not None:
            return decoder(fx)
        return EffectInfo(
            raw=fx.raw(),
            code=fx.code,
            param=fx.param,
            x=fx.x,
            y=fx.y,
        )

    def get_used_instruments(
        self,
        *,
        scope: Literal["order", "reachable", "all"] = "order",
        order: Literal["sorted", "first_use"] = "sorted",
        subsong: int | None = None,
    ) -> list[int]:
        """Return 0-based instrument indices referenced in ``scope``."""
        if scope not in ("order", "reachable", "all"):
            raise ValueError(f"Invalid scope {scope!r}; expected 'order', 'reachable', or 'all'.")
        if order not in ("sorted", "first_use"):
            raise ValueError(f"Invalid order {order!r}; expected 'sorted' or 'first_use'.")

        _, sub = self._resolve_subsong(subsong)
        seen: list[int] = []
        seen_set: set[int] = set()

        def _record(inst: int | None) -> None:
            if inst is not None and inst not in seen_set:
                seen_set.add(inst)
                seen.append(inst)

        if scope == "all":
            for _, _, track in sub.iter_unique_tracks():
                for _, cell in track.iter_nonempty():
                    _record(cell.instrument)
        elif scope == "order":
            for o in range(sub.start_order, self._effective_n_orders(sub)):
                if order == "first_use":
                    order_hits: list[tuple[int, int, int]] = []
                    for ch in range(sub.n_channels):
                        t_idx = self._channel_order_track(sub, o, ch)
                        ord_track = None if t_idx is None else sub.get_track(ch, t_idx)
                        if ord_track is None:
                            continue
                        for r, cell in ord_track.iter_nonempty():
                            if cell.instrument is not None:
                                order_hits.append((r, ch, cell.instrument))
                    order_hits.sort()
                    for _, _, inst in order_hits:
                        _record(inst)
                else:
                    for ch in range(sub.n_channels):
                        t_idx = self._channel_order_track(sub, o, ch)
                        ord_track = None if t_idx is None else sub.get_track(ch, t_idx)
                        if ord_track is None:
                            continue
                        for _, cell in ord_track.iter_nonempty():
                            _record(cell.instrument)
        else:  # reachable
            for row_view in self._iter_reachable_rows_for_used(subsong):
                for cell_view in row_view.cells:
                    _record(cell_view.instrument)

        return sorted(seen) if order == "sorted" else seen

    @staticmethod
    def _collect_row_effects(
        sub: Subsong,
        order_idx: int,
        row: int,
        *,
        skip_codes: AbstractSet[str] = frozenset(),
    ) -> list[Effect]:
        """Collect all non-``None`` effects across channels at ``(order_idx, row)``."""
        fxs: list[Effect] = []
        order_row = sub.orders._rows[order_idx]
        tracks_banks = sub.tracks
        for ch, tid in enumerate(order_row):
            tr = tracks_banks[ch].get(tid)
            if tr is None:
                continue
            cell = tr._peek_fast(row)
            if cell is None or not cell.effects:
                continue
            for fx in cell.effects:
                if fx is not None and (not skip_codes or fx.code not in skip_codes):
                    fxs.append(fx)
        return fxs

    @staticmethod
    def _collect_nonempty_row_cells(
        sub: Subsong,
        order_idx: int,
        row: int,
    ) -> tuple[tuple[int, int, int, Cell], ...]:
        """Return ``(channel, order_idx, row, Cell)`` only for non-empty channels at ``(order_idx, row)``."""
        order_row = sub.orders._rows[order_idx]
        tracks_banks = sub.tracks
        hits: list[tuple[int, int, int, Cell]] = []
        for ch, tid in enumerate(order_row):
            tr = tracks_banks[ch].get(tid)
            if tr is None:
                continue
            cell = tr._peek_fast(row)
            if cell is not None:
                hits.append((ch, order_idx, row, cell))
        return tuple(hits) if hits else ()

    @staticmethod
    def _snapshot_row_cells(sub: Subsong, order_idx: int, row: int) -> tuple[CellView, ...]:
        """Build an immutable tuple of :class:`CellView` snapshots across all channels at ``(order_idx, row)``."""
        order_row = sub.orders._rows[order_idx]
        tracks_banks = sub.tracks
        row_cells: list[CellView] = []
        for ch, tid in enumerate(order_row):
            tr = tracks_banks[ch].get(tid)
            cell = None if tr is None else tr._peek_fast(row)
            if cell is None:
                row_cells.append(CellView(order_idx, row, ch, tid, "", None, None, ()))
            else:
                row_cells.append(
                    CellView(
                        order_idx,
                        row,
                        ch,
                        tid,
                        cell.note,
                        cell.instrument,
                        cell.volume,
                        cell.effects,
                    )
                )
        return tuple(row_cells)

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        """Build a :class:`TimingSetup` for ``subsong_idx`` (override in format subclasses)."""
        sub = self.subsongs[subsong_idx]

        def _rows_for(order_idx: int) -> int:
            tracks = [sub.get_track_at(order_idx, ch) for ch in range(sub.n_channels)]
            return max((tr.n_rows for tr in tracks if tr is not None), default=sub.n_rows)

        def _no_events(order_idx: int, row: int) -> tuple[TimingEvent, ...]:
            return ()

        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=_rows_for,
            row_events=_no_events,
            tick_hz=sub.tick_hz,
            speeds=tuple(sub.speeds),
            start_order=sub.start_order,
            restart_order=sub.restart_order,
        )

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        """Return the sound chip name owning ``channel`` in ``subsong_idx``, or ``None``."""
        del subsong_idx, channel
        return self.system or None

    def _song_chips(self, subsong_indices: Sequence[int] | None = None) -> list[str]:
        """Return unique chip names across ``subsong_indices`` (defaults to all subsongs)."""
        indices = range(len(self.subsongs)) if subsong_indices is None else subsong_indices
        chips: list[str] = []
        seen: set[str] = set()
        for idx in indices:
            sub = self.subsongs[idx]
            for ch in range(sub.n_channels):
                chip = self._channel_chip(idx, ch)
                if chip and chip not in seen:
                    seen.add(chip)
                    chips.append(chip)
        return chips

    def _auxiliary_song(self) -> Song | None:
        """Return an optional auxiliary chip song (e.g. VT2 TurboSound ``second_chip``), or ``None``."""
        return None

    def _instrument_slot(self, list_idx: int, inst: Any) -> int:
        """Return the 0-based cell instrument slot corresponding to ``song.instruments[list_idx]``."""
        del inst
        return list_idx

    def _sample_slot(self, list_idx: int, sample: Any) -> int:
        """Return the 0-based sample slot corresponding to ``song.samples[list_idx]``."""
        del sample
        return list_idx

    @staticmethod
    def _fine_pitch_param_to_bend(param: int) -> int:
        """Convert a centered 8-bit fine-pitch value (``0x80`` = center, +/-1 semitone) to 14-bit MIDI bend."""
        offset = round(((param - 0x80) / 128.0) * 4096.0)
        return max(0, min(16383, 8192 + offset))

    def _extract_midi_pitch_bend(self, ev: NoteEvent) -> int | None:
        """Extract format-specific fine-pitch / detune effect from ``ev`` as 14-bit MIDI pitch bend."""
        del ev
        return None

    def _extract_midi_velocity(
        self,
        ev: NoteEvent,
        subsong_idx: int,
        channel: int,
        default_velocity: int = 100,
    ) -> int:
        """Return Note-On velocity (1..127) for formats without a per-cell volume column."""
        del ev, subsong_idx, channel
        return default_velocity

    def _midi_channel_name(self, subsong_idx: int, channel: int, chip_hint: str | None) -> str:
        """Return the SMF track-name meta-event label for ``channel``."""
        sub = self.subsongs[subsong_idx]
        if 0 <= channel < len(sub.channel_names):
            cname = sub.channel_names[channel].strip()
            if cname:
                return cname
        if channel >= sub.n_channels:
            aux = self._auxiliary_song()
            if aux is not None and aux.subsongs:
                aux_ch = channel - sub.n_channels
                aux_names = aux.subsongs[0].channel_names
                if 0 <= aux_ch < len(aux_names) and aux_names[aux_ch].strip():
                    prefix = f"{chip_hint} " if chip_hint else "Chip2 "
                    return f"{prefix}{aux_names[aux_ch].strip()}"
        chip = chip_hint
        if chip is None and 0 <= channel < sub.n_channels:
            chip = self._channel_chip(subsong_idx, channel)
        if chip:
            return f"{chip} Ch {channel}"
        return f"Ch {channel}"

    def _default_midi_bpm(self, subsong_idx: int) -> float:
        """Return the default SMF conductor tempo in BPM when ``bpm`` is omitted."""
        del subsong_idx
        return 120.0

    def _midi_tempo_map(
        self,
        subsong_idx: int,
        *,
        max_loops: int,
        max_seconds: float | None,
        max_steps: int,
        start_order: int | None,
    ) -> list[tuple[float, float]] | None:
        """Return optional ``[(time_sec, bpm), ...]`` conductor tempo changes when ``bpm`` is omitted."""
        del subsong_idx, max_loops, max_seconds, max_steps, start_order
        return None

    def _resolve_event_pitch(
        self,
        subsong_idx: int,
        channel: int,
        raw_note: str,
        transpose: int,
        instrument: int | None,
    ) -> tuple[str, int | None]:
        """Resolve effective note text and MIDI note (``0..127`` or ``None``) during timeline simulation."""
        del subsong_idx, channel, instrument
        return _resolve_note_pitch(raw_note, transpose)

    def _supports_single_pass_export(self) -> bool:
        """Return ``True`` if :func:`~pulseroll.export.song_to_dict` can collect timing and notes in one pass."""
        return (
            self._auxiliary_song() is None
            and type(self).iter_note_events is Song.iter_note_events
            and type(self)._combine_loop_outcome is Song._combine_loop_outcome
        )

    def _extra_subsong_dict(self, subsong_idx: int, serializer: Any) -> dict[str, Any]:
        """Return optional per-subsong extra entries for :func:`~pulseroll.export.song_to_dict`."""
        del subsong_idx, serializer
        return {}

    def _ascii_channel_headers(self, sub: Subsong, channels: Sequence[int]) -> list[str] | None:
        """Return optional column header labels for :meth:`_render_ascii_orders`."""
        names = sub.channel_names
        if names and any(n.strip() for n in names):
            return [
                names[ch].strip() if 0 <= ch < len(names) and names[ch].strip() else f"Ch {ch}"
                for ch in channels
            ]
        return [f"Ch {ch}" for ch in channels] if channels else None

    def _is_percussion_channel(self, subsong_idx: int, channel: int) -> bool:
        """Return ``True`` if ``channel`` is a noise, rhythm, DPCM, or digidrum channel."""
        del subsong_idx, channel
        return False

    def _gm_percussion_key(self, subsong_idx: int, channel: int, pitch: int) -> int:
        """Map a percussion channel note to a GM Channel 10 drum key when ``gm_percussion=True``."""
        del subsong_idx, channel
        return pitch

    def _midi_stream_source(
        self,
        subsong_idx: int,
        *,
        max_loops: int,
        max_seconds: float | None,
        max_steps: int,
        start_order: int | None,
        legato_mode: LegatoMode,
        include_second_chip: bool,
        end_sec_out: list[float] | None = None,
    ) -> tuple[Iterator[NoteEvent], int, dict[int, str | None]]:
        """Return ``(note_events_iter, total_channels, channel_chips)`` for SMF export."""
        del include_second_chip
        sub = self.subsongs[subsong_idx]
        if type(self).iter_note_events is Song.iter_note_events:
            events = _iter_song_note_events(
                self,
                subsong=subsong_idx,
                max_loops=max_loops,
                max_seconds=max_seconds,
                max_steps=max_steps,
                start_order=start_order,
                legato_mode=legato_mode,
                _end_sec_out=end_sec_out,
            )
        else:
            events = self.iter_note_events(
                subsong=subsong_idx,
                max_loops=max_loops,
                max_seconds=max_seconds,
                max_steps=max_steps,
                start_order=start_order,
                legato_mode=legato_mode,
            )
            if end_sec_out is not None:
                outcome = self._simulate_outcome(
                    subsong_idx,
                    start_order=start_order,
                    max_steps=max_steps,
                    steady_state_loops=True,
                )
                nat = (
                    outcome.intro_seconds + max_loops * outcome.loop_seconds
                    if (outcome.loops and outcome.loop_seconds > 0.0)
                    else outcome.total_seconds
                )
                end_sec_out.append(min(nat, max_seconds) if max_seconds is not None else nat)
        chips = {ch: self._channel_chip(subsong_idx, ch) for ch in range(sub.n_channels)}
        return events, sub.n_channels, chips

    def _normalize_midi_volume(self, subsong_idx: int, channel: int, volume: int, scale: int) -> int:
        """Normalize a format-native cell volume to MIDI 0..127 (override for chip-specific ceilings)."""
        del subsong_idx, channel
        if volume <= 0:
            return 0
        if volume >= scale:
            return 127
        return max(0, min(127, round((volume / scale) * 127.0)))

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        """Extract format-specific note delay, note cut, release, and legato controls from ``cell``."""
        del cell
        return _CellNoteControls()

    def _echo_buffer_includes_cut_release(self) -> bool:
        """Return ``True`` if ``cut``/``release`` entries push onto the 4-slot echo buffer (0CC/Dn-FTM)."""
        return False

    def _order_jump_slots(self, subsong_idx: int) -> frozenset[int]:
        """Return order indices that hold order-list jump markers rather than playable patterns."""
        del subsong_idx
        return frozenset()

    def _combine_loop_outcome(
        self,
        sub_idx: int,
        outcome1: _PlaybackOutcome,
        *,
        start_order: int | None,
        max_steps: int,
    ) -> _PlaybackOutcome:
        """Hook allowing multi-chip formats (e.g. VT2 TurboSound) to reconcile chip loop outcomes."""
        del sub_idx, start_order, max_steps
        return outcome1

    def _extra_subsong_has_notes(
        self,
        sub_idx: int,
        *,
        start_order: int | None = None,
        max_steps: int = 250_000,
    ) -> bool:
        """Return ``True`` if an auxiliary chip (e.g. VT2 TurboSound ``second_chip``) carries notes."""
        del sub_idx, start_order, max_steps
        return False

    def _timing_setup_with_start(self, subsong_idx: int, start_order: int | None) -> TimingSetup:
        """Build :class:`TimingSetup` for ``subsong_idx``, applying an optional ``start_order`` override."""
        setup = self._timing_setup(subsong_idx)
        if start_order is not None:
            setup = _dc_replace(setup, start_order=start_order)
        return setup

    def _simulate_outcome(
        self,
        subsong_idx: int,
        *,
        start_order: int | None = None,
        max_steps: int = 250_000,
        steady_state_loops: bool = True,
    ) -> _PlaybackOutcome:
        """Run pass-1 playback simulation and return its :class:`_PlaybackOutcome` without row view churn."""
        tracker = _LoopTracker(max_loops=1)
        if type(self)._simulate_playback_rows is Song._simulate_playback_rows:
            setup = self._timing_setup_with_start(subsong_idx, start_order)
            for _ in _simulate_with_outcome(
                setup,
                max_loops=1,
                max_steps=max_steps,
                steady_state_loops=steady_state_loops,
                tracker=tracker,
                yield_rows=False,
            ):
                pass
            return tracker.outcome if tracker.outcome is not None else _EMPTY_OUTCOME
        for _ in self._simulate_playback_rows(
            subsong_idx,
            start_order=start_order,
            max_loops=1,
            max_steps=max_steps,
            include_cells=False,
            steady_state_loops=steady_state_loops,
            tracker=tracker,
            yield_steps=False,
        ):
            pass
        return tracker.outcome if tracker.outcome is not None else _EMPTY_OUTCOME

    def _simulate_playback_rows(
        self,
        subsong_idx: int,
        *,
        start_order: int | None = None,
        max_loops: int = 1,
        max_steps: int = 250_000,
        include_cells: bool = False,
        include_raw_cells: bool = False,
        steady_state_loops: bool = False,
        tracker: _LoopTracker | None = None,
        yield_steps: bool = True,
    ) -> Iterator[_SimulatedStep]:
        """Internal unified playback simulation hook supporting custom start order, multi-loop, and outcome tracking."""
        sub = self.subsongs[subsong_idx]
        setup = self._timing_setup_with_start(subsong_idx, start_order)
        for played, loop_iter in _simulate_with_outcome(
            setup,
            max_loops=max_loops,
            max_steps=max_steps,
            steady_state_loops=steady_state_loops,
            tracker=tracker,
            yield_rows=yield_steps,
        ):
            cells = self._snapshot_row_cells(sub, played.order_idx, played.row) if include_cells else ()
            raw_cells = (
                self._collect_nonempty_row_cells(sub, played.order_idx, played.row)
                if include_raw_cells
                else None
            )
            yield _SimulatedStep(
                row_view=PlaybackRowView(
                    visit_idx=played.visit_idx,
                    subsong_idx=subsong_idx,
                    order_idx=played.order_idx,
                    row=played.row,
                    start_sec=played.start_sec,
                    end_sec=played.end_sec,
                    ticks=played.ticks,
                    tick_hz=played.tick_hz,
                    cells=cells,
                ),
                loop_iteration=loop_iter,
                raw_cells=raw_cells,
            )

    def _validate_start_order(self, sub: Subsong, start_order: int | None) -> int | None:
        start_ord = validate_optional_int(start_order, min_value=0, name="start_order")
        if start_ord is not None:
            eff_orders = self._effective_n_orders(sub)
            if eff_orders > 0 and start_ord >= eff_orders:
                raise ValueError(f"start_order {start_ord} out of range 0..{eff_orders - 1}.")
            if eff_orders == 0 and start_ord > 0:
                raise ValueError(f"start_order {start_ord} out of range for empty order list.")
        return start_ord

    def iter_playback_rows(
        self,
        *,
        subsong: int | None = None,
        include_cells: bool = False,
        max_steps: int = 250_000,
        start_order: int | None = None,
    ) -> Iterator[PlaybackRowView]:
        """Yield :class:`~pulseroll.views.PlaybackRowView` snapshots in playback order without materializing empty cells.

        :param subsong: 0-based subsong index (defaults to :attr:`current_subsong`).
        :param include_cells: When ``True``, include immutable per-channel cell snapshots on each row.
        :param max_steps: Maximum visited rows safety bound before raising :exc:`RuntimeError`.
        :param start_order: Optional 0-based order index overriding ``subsong.start_order``.
        """
        idx, sub = self._resolve_subsong(subsong)
        want_cells, steps_limit = _validate_playback_options(include_cells=include_cells, max_steps=max_steps)
        start_ord = self._validate_start_order(sub, start_order)
        for step in self._simulate_playback_rows(
            idx,
            start_order=start_ord,
            max_loops=1,
            max_steps=steps_limit,
            include_cells=want_cells,
        ):
            yield step.row_view

    def iter_note_events(
        self,
        subsong: int | None = None,
        *,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        start_order: int | None = None,
        legato_mode: LegatoMode = "merge",
    ) -> Iterator[NoteEvent]:
        """Simulate full playback and yield :class:`~pulseroll.timeline.NoteEvent` instances in chronological order.

        Reuses the format's exact timing simulator (:meth:`iter_playback_rows` /
        :meth:`get_duration`), incorporating grooves, tempo/speed/tick-rate changes,
        order jumps, pattern breaks, pattern loops, note delays, note cuts, delayed
        releases, echo-buffer notes, channel/order transposes, legato/portamento
        continuations, and key-off events across all 14 formats.

        :param subsong: 0-based subsong index (defaults to :attr:`current_subsong`).
        :param max_loops: Number of steady-state loop iterations to simulate (default ``1``,
            matching :func:`~pulseroll.analysis.get_loop_info`'s ``total_seconds``; ignored
            if the song halts before looping).
        :param max_seconds: Optional playback horizon in seconds; active notes are
            truncated cleanly at ``max_seconds``.
        :param max_steps: Maximum visited rows safety bound before raising :exc:`RuntimeError`.
        :param start_order: Optional 0-based order index overriding ``subsong.start_order``
            (useful for rendering hidden subsongs returned by :func:`~pulseroll.analysis.discover_subsongs`).
        :param legato_mode: ``"merge"`` (default) keeps legato/tone-portamento continuations
            merged into the sounding note; ``"split"`` closes the preceding note with
            ``end_reason="legato"`` and emits each slurred target pitch with ``is_legato=True``.
        """
        return _iter_song_note_events(
            self,
            subsong=subsong,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            start_order=start_order,
            legato_mode=legato_mode,
        )

    def get_duration(
        self,
        *,
        subsong: int | None = None,
        max_steps: int = 250_000,
        start_order: int | None = None,
    ) -> float:
        """Compute first-pass playback duration of ``subsong`` in seconds up to halt or first revisit.

        Uses ``steady_state_loops=False`` (stopping on the first revisited position regardless
        of whether tempo/groove state shifted across the loop boundary). By contrast,
        :func:`~pulseroll.analysis.get_loop_info`, :meth:`iter_note_events`, and
        :meth:`to_midi` use ``steady_state_loops=True`` so songs whose speed/tempo changes
        across a loop boundary converge to their true steady-state cycle.

        :param subsong: 0-based subsong index (defaults to :attr:`current_subsong`).
        :param max_steps: Maximum visited rows safety bound before raising :exc:`RuntimeError`.
        :param start_order: Optional 0-based order index overriding ``subsong.start_order``.
        """
        if type(self).iter_playback_rows is Song.iter_playback_rows:
            idx, sub = self._resolve_subsong(subsong)
            steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
            start_ord = self._validate_start_order(sub, start_order)
            return self._simulate_outcome(
                idx,
                start_order=start_ord,
                max_steps=steps_limit,
                steady_state_loops=False,
            ).total_seconds
        end = 0.0
        for row in self.iter_playback_rows(
            subsong=subsong,
            include_cells=False,
            max_steps=max_steps,
            start_order=start_order,
        ):
            end = row.end_sec
        return end

    def _iter_reachable_rows_for_used(self, subsong: int | None) -> Iterator[RowView]:
        for played in self.iter_playback_rows(subsong=subsong, include_cells=True):
            yield RowView(played.order_idx, played.row, played.cells)

    def _sync_derived_views(self) -> None:
        """Format hook to refresh derived subsong/instrument views before read/export."""

    def subsong_view(self, subsong: int | None = None) -> SubsongView:
        self._sync_derived_views()
        idx, sub = self._resolve_subsong(subsong)
        return SubsongView(
            index=idx,
            name=sub.name,
            n_orders=sub.n_orders,
            n_rows=sub.n_rows,
            n_channels=sub.n_channels,
            tick_hz=sub.tick_hz,
            speeds=tuple(sub.speeds),
            effect_columns=tuple(sub.effect_columns),
            restart_order=sub.restart_order,
        )

    def view(self) -> SongView:
        used_all: set[int] = set()
        sub_views: list[SubsongView] = []
        for idx in range(len(self.subsongs)):
            sub_views.append(self.subsong_view(idx))
            used_all.update(self.get_used_instruments(scope="order", order="sorted", subsong=idx))
        return SongView(
            format=self.FORMAT_NAME,
            title=self.title,
            author=self.author,
            system=self.system,
            tracker=self.tracker,
            n_subsongs=len(self.subsongs),
            n_channels=self.n_channels,
            n_instruments=len(self.instruments),
            n_used_instruments=len(used_all),
            n_wavetables=len(self.wavetables),
            n_samples=len(self.samples),
            subsongs=tuple(sub_views),
        )

    def iter_cells(
        self,
        *,
        order_only: bool = True,
        include_empty: bool = True,
        subsong: int | None = None,
    ) -> Iterator[CellView]:
        """Yield :class:`CellView` snapshots in ``(order_idx, row, channel)`` order."""
        order_only_flag = validate_bool(order_only, name="order_only")
        include_empty_flag = validate_bool(include_empty, name="include_empty")
        _, sub = self._resolve_subsong(subsong)
        n_channels = sub.n_channels
        if order_only_flag:
            tracks_banks = sub.tracks
            for o in range(self._effective_n_orders(sub)):
                row_tids = [self._channel_order_track(sub, o, ch) for ch in range(n_channels)]
                row_tracks = [
                    None if row_tids[ch] is None else tracks_banks[ch].get(row_tids[ch])  # type: ignore[arg-type]
                    for ch in range(n_channels)
                ]
                if not include_empty_flag:
                    by_row: dict[int, list[tuple[int, int, Cell]]] = {}
                    for ch in range(n_channels):
                        tid = row_tids[ch]
                        tr = row_tracks[ch]
                        if tid is None or tr is None:
                            continue
                        dense = tr._cells
                        if dense is not None:
                            for r, cell in enumerate(dense):
                                if not cell.is_empty():
                                    bucket = by_row.get(r)
                                    if bucket is None:
                                        by_row[r] = [(ch, tid, cell)]
                                    else:
                                        bucket.append((ch, tid, cell))
                        else:
                            sparse = tr._sparse
                            assert sparse is not None
                            for r, cell in sparse.items():
                                if not cell.is_empty():
                                    bucket = by_row.get(r)
                                    if bucket is None:
                                        by_row[r] = [(ch, tid, cell)]
                                    else:
                                        bucket.append((ch, tid, cell))
                    for r in sorted(by_row):
                        for ch, tid, cell in by_row[r]:
                            yield CellView(o, r, ch, tid, cell.note, cell.instrument, cell.volume, cell.effects)
                    continue

                n_rows = max((tr.n_rows for tr in row_tracks if tr is not None), default=sub.n_rows)
                ch_info = [
                    (
                        row_tids[ch],
                        0 if tr is None else tr.n_rows,
                        None if tr is None else tr._cells,
                        None if tr is None else tr._sparse,
                    )
                    for ch, tr in enumerate(row_tracks)
                ]
                for r in range(n_rows):
                    for ch in range(n_channels):
                        tid, tr_rows, dense, sparse = ch_info[ch]
                        if tid is None:
                            continue
                        if r >= tr_rows:
                            yield CellView(o, r, ch, tid, "", None, None, ())
                            continue
                        if dense is not None:
                            cell = dense[r]
                        else:
                            assert sparse is not None
                            cell = sparse.get(r, _EMPTY_CELL)
                        yield CellView(o, r, ch, tid, cell.note, cell.instrument, cell.volume, cell.effects)
            return

        for ch_u, tid, tr_u in sub.iter_unique_tracks():
            eff_ch = 0 if ch_u is None else ch_u
            if include_empty_flag:
                dense = tr_u._cells
                if dense is not None:
                    for r, cell in enumerate(dense):
                        yield CellView(-1, r, eff_ch, tid, cell.note, cell.instrument, cell.volume, cell.effects)
                else:
                    sparse = tr_u._sparse
                    assert sparse is not None
                    for r in range(tr_u._n_rows):
                        cell = sparse.get(r, _EMPTY_CELL)
                        yield CellView(-1, r, eff_ch, tid, cell.note, cell.instrument, cell.volume, cell.effects)
            else:
                for r, cell in tr_u.iter_nonempty():
                    yield CellView(-1, r, eff_ch, tid, cell.note, cell.instrument, cell.volume, cell.effects)

    def iter_rows(
        self,
        *,
        order_only: bool = True,
        subsong: int | None = None,
    ) -> Iterator[RowView]:
        """Yield :class:`RowView` snapshots row by row across the subsong's order matrix.

        When tracks referenced in the same order have mixed row counts, shorter
        tracks are padded with empty :class:`CellView` entries up to the longest
        track in that order.
        """
        order_only_flag = validate_bool(order_only, name="order_only")
        if not order_only_flag:
            raise ValueError("iter_rows requires order_only=True because per-channel tracks are independent.")
        _, sub = self._resolve_subsong(subsong)
        n_channels = sub.n_channels
        tracks_banks = sub.tracks
        for o in range(self._effective_n_orders(sub)):
            row_tids = [self._channel_order_track(sub, o, ch) for ch in range(n_channels)]
            if all(tid is None for tid in row_tids):
                continue
            row_tracks = [
                None if row_tids[ch] is None else tracks_banks[ch].get(row_tids[ch])  # type: ignore[arg-type]
                for ch in range(n_channels)
            ]
            n_rows = max((tr.n_rows for tr in row_tracks if tr is not None), default=sub.n_rows)
            ch_info = [
                (
                    row_tids[ch],
                    0 if tr is None else tr.n_rows,
                    None if tr is None else tr._cells,
                    None if tr is None else tr._sparse,
                )
                for ch, tr in enumerate(row_tracks)
            ]
            for r in range(n_rows):
                cells: list[CellView] = []
                for ch in range(n_channels):
                    tid, tr_rows, dense, sparse = ch_info[ch]
                    if tid is None or r >= tr_rows:
                        cells.append(CellView(o, r, ch, -1 if tid is None else tid, "", None, None, ()))
                    else:
                        if dense is not None:
                            cell = dense[r]
                        else:
                            assert sparse is not None
                            cell = sparse.get(r, _EMPTY_CELL)
                        cells.append(
                            CellView(o, r, ch, tid, cell.note, cell.instrument, cell.volume, cell.effects)
                        )
                yield RowView(o, r, tuple(cells))

    def iter_effects(
        self,
        *,
        order_only: bool = True,
        include_empty: bool = False,
        decoded: bool = False,
        subsong: int | None = None,
    ) -> Iterator[EffectView]:
        """Yield :class:`EffectView` snapshots with explicit ``column: int`` indices."""
        order_only_flag = validate_bool(order_only, name="order_only")
        include_empty_flag = validate_bool(include_empty, name="include_empty")
        decoded_flag = validate_bool(decoded, name="decoded")
        _, sub = self._resolve_subsong(subsong)
        eff_cols = sub.effect_columns
        decoded_cache: dict[Effect, EffectInfo] = {}
        raw_cache: dict[Effect, tuple[str, int | None, int | None]] = {}
        decode_fn = self.decode_effect
        fmt_fn = self._format_effect
        xy_fn = self._effect_xy
        for cell_view in self.iter_cells(order_only=order_only_flag, include_empty=include_empty_flag, subsong=subsong):
            effects = cell_view.effects
            n_fx = len(effects)
            n_cols = eff_cols[cell_view.channel] if include_empty_flag else n_fx
            o_idx = cell_view.order_idx
            r_idx = cell_view.row
            ch_idx = cell_view.channel
            for col in range(n_cols):
                fx = effects[col] if col < n_fx else None
                if fx is None:
                    if include_empty_flag:
                        yield EffectView(
                            order_idx=o_idx,
                            row=r_idx,
                            channel=ch_idx,
                            column=col,
                            code="",
                            param=None,
                            raw="",
                        )
                    continue
                if decoded_flag:
                    info = decoded_cache.get(fx)
                    if info is None:
                        info = decode_fn(fx)
                        decoded_cache[fx] = info
                    yield EffectView(
                        order_idx=o_idx,
                        row=r_idx,
                        channel=ch_idx,
                        column=col,
                        code=info.code,
                        param=info.param,
                        raw=info.raw,
                        name=info.name,
                        x=info.x,
                        y=info.y,
                        value=info.value,
                    )
                else:
                    cached_raw = raw_cache.get(fx)
                    if cached_raw is None:
                        fx_x, fx_y = xy_fn(fx)
                        cached_raw = (fmt_fn(fx), fx_x, fx_y)
                        raw_cache[fx] = cached_raw
                    raw_s, fx_x, fx_y = cached_raw
                    yield EffectView(
                        order_idx=o_idx,
                        row=r_idx,
                        channel=ch_idx,
                        column=col,
                        code=fx.code,
                        param=fx.param,
                        raw=raw_s,
                        x=fx_x,
                        y=fx_y,
                    )

    @staticmethod
    def _normalize_ascii_orders(
        orders: int | Sequence[int] | None,
        eff_orders: int,
    ) -> tuple[int, ...] | None:
        if orders is None:
            return None
        if isinstance(orders, bool):
            raise TypeError("orders must be an int or sequence of ints, not bool.")
        if isinstance(orders, int):
            if eff_orders == 0 or orders < 0 or orders >= eff_orders:
                raise ValueError(f"order {orders} out of range (subsong has {eff_orders} orders).")
            return (orders,)
        if isinstance(orders, (str, bytes, bytearray)) or not isinstance(orders, Sequence):
            raise TypeError(f"orders must be an int or sequence of ints, got {type(orders).__name__}.")
        result: list[int] = []
        for item in orders:
            if isinstance(item, bool) or not isinstance(item, int):
                raise TypeError(f"orders entries must be ints, got {type(item).__name__}.")
            if eff_orders == 0 or item < 0 or item >= eff_orders:
                raise ValueError(f"order {item} out of range (subsong has {eff_orders} orders).")
            result.append(item)
        return tuple(result)

    @staticmethod
    def _normalize_ascii_channels(
        channels: int | Sequence[int] | None,
        n_channels: int,
    ) -> tuple[int, ...] | None:
        if channels is None:
            return None
        if isinstance(channels, bool):
            raise TypeError("channels must be an int or sequence of ints, not bool.")
        if isinstance(channels, int):
            if n_channels == 0 or channels < 0 or channels >= n_channels:
                raise ValueError(f"channel {channels} out of range 0..{n_channels - 1}.")
            return (channels,)
        if isinstance(channels, (str, bytes, bytearray)) or not isinstance(channels, Sequence):
            raise TypeError(f"channels must be an int or sequence of ints, got {type(channels).__name__}.")
        result: list[int] = []
        for item in channels:
            if isinstance(item, bool) or not isinstance(item, int):
                raise TypeError(f"channels entries must be ints, got {type(item).__name__}.")
            if n_channels == 0 or item < 0 or item >= n_channels:
                raise ValueError(f"channel {item} out of range 0..{n_channels - 1}.")
            result.append(item)
        if not result:
            raise ValueError("channels must not be empty.")
        return tuple(result)

    @staticmethod
    def _validate_ascii_rows(
        rows: slice | Sequence[int] | None,
    ) -> slice | tuple[int, ...] | None:
        if rows is None:
            return None
        if isinstance(rows, slice):
            for part_name, part in (("start", rows.start), ("stop", rows.stop), ("step", rows.step)):
                if part is not None and (isinstance(part, bool) or not isinstance(part, int)):
                    raise TypeError(
                        f"rows slice {part_name} must be int or None, got {type(part).__name__}."
                    )
            if rows.step == 0:
                raise ValueError("rows slice step cannot be zero.")
            return rows
        if isinstance(rows, (bool, int, str, bytes, bytearray)) or not isinstance(rows, Sequence):
            raise TypeError(f"rows must be a slice or sequence of ints, got {type(rows).__name__}.")
        result: list[int] = []
        for item in rows:
            if isinstance(item, bool) or not isinstance(item, int):
                raise TypeError(f"rows entries must be ints, got {type(item).__name__}.")
            if item < 0:
                raise ValueError(f"row {item} out of range (must be >= 0).")
            result.append(item)
        return tuple(result)

    @staticmethod
    def _select_ascii_rows(
        rows_spec: slice | tuple[int, ...] | None,
        n_rows: int,
    ) -> Sequence[int]:
        if rows_spec is None:
            return range(n_rows)
        if isinstance(rows_spec, slice):
            return range(*rows_spec.indices(n_rows))
        for r in rows_spec:
            if r >= n_rows:
                raise ValueError(f"row {r} out of range 0..{n_rows - 1}.")
        return rows_spec

    @staticmethod
    def _format_ascii_rows_desc(rows_spec: slice | tuple[int, ...]) -> str:
        if isinstance(rows_spec, slice):
            start_s = "" if rows_spec.start is None else str(rows_spec.start)
            stop_s = "" if rows_spec.stop is None else str(rows_spec.stop)
            step_s = "" if rows_spec.step is None else f":{rows_spec.step}"
            return f"{start_s}:{stop_s}{step_s}"
        if not rows_spec:
            return "empty"
        if len(rows_spec) <= 8:
            return ",".join(str(r) for r in rows_spec)
        return f"{len(rows_spec)} selected"

    def _render_ascii_orders(
        self,
        sub_idx: int,
        sub: Subsong,
        *,
        order: int | None = None,
        channel: int | None = None,
        orders: int | Sequence[int] | None = None,
        rows: slice | Sequence[int] | None = None,
        channels: int | Sequence[int] | None = None,
        include_headers: bool = True,
    ) -> str:
        """Render full or order/row/channel-filtered ASCII pattern rows without materializing sparse tracks."""
        eff_orders = self._effective_n_orders(sub)
        eff_orders_arg = orders if orders is not None else order
        eff_channels_arg = channels if channels is not None else channel

        orders_sel = self._normalize_ascii_orders(eff_orders_arg, eff_orders)
        channels_sel = self._normalize_ascii_channels(eff_channels_arg, sub.n_channels)
        rows_spec = self._validate_ascii_rows(rows)

        order_indices: Sequence[int] = range(eff_orders) if orders_sel is None else orders_sel
        ch_indices: Sequence[int] = range(sub.n_channels) if channels_sel is None else channels_sel

        fmt_cell = self._format_cell_ascii
        empty_str = fmt_cell(_EMPTY_CELL)
        empty_len = len(empty_str)
        lines: list[str] = []
        from ._validation import sanitize_terminal_text

        if include_headers:
            safe_title = sanitize_terminal_text(self.title).strip()
            safe_sub_name = sanitize_terminal_text(sub.name).strip()
            title_part = f" - {safe_title}" if safe_title else ""
            sub_part = f" [{sub_idx}: {safe_sub_name}]" if safe_sub_name else f" [subsong {sub_idx}]"
            lines.append(f"{self.FORMAT_NAME.upper()}{title_part}{sub_part}")
            if orders_sel is None and channels_sel is None and rows_spec is None:
                lines.append(
                    f"Channels: {sub.n_channels} | Orders: {sub.n_orders} | Rows: {sub.n_rows} | "
                    f"Tick Hz: {sub.tick_hz:g} | Speeds: {sub.speeds}"
                )
            else:
                if channels_sel is None:
                    ch_desc = f"0..{sub.n_channels - 1}"
                elif len(channels_sel) == 1:
                    ch_desc = f"ch {channels_sel[0]}"
                else:
                    ch_desc = "ch " + ",".join(str(c) for c in channels_sel)
                rows_part = (
                    f" | Rows: {self._format_ascii_rows_desc(rows_spec)}"
                    if rows_spec is not None
                    else ""
                )
                lines.append(
                    f"Channels: {ch_desc} | Orders: {len(order_indices)}/{eff_orders}{rows_part} | "
                    f"Tick Hz: {sub.tick_hz:g} | Speeds: {sub.speeds}"
                )

        n_sel = len(ch_indices)
        raw_ch_headers = self._ascii_channel_headers(sub, ch_indices) if include_headers else None
        ch_headers: list[str] | None = None
        if raw_ch_headers is not None:
            ch_headers = []
            for i, hdr in enumerate(raw_ch_headers):
                # Strip ANSI/VT sequences and C0/DEL/C1 control characters so untrusted names never inject escapes.
                cleaned = " ".join(sanitize_terminal_text(hdr).split())
                ch_headers.append(cleaned if cleaned else f"Ch {ch_indices[i]}")
        tracks_banks = sub.tracks
        for o in order_indices:
            row_tids = [self._channel_order_track(sub, o, ch) for ch in ch_indices]
            tracks_spec = " ".join("--" if tid is None else f"{tid:02X}" for tid in row_tids)
            lines.append(f"=== Order {o:02X} [{tracks_spec}] ===")
            if all(tid is None for tid in row_tids):
                continue
            row_tracks: list[Track | None] = []
            for i in range(n_sel):
                tid = row_tids[i]
                row_tracks.append(None if tid is None else tracks_banks[ch_indices[i]].get(tid))
            n_rows = max((tr.n_rows for tr in row_tracks if tr is not None), default=sub.n_rows)
            row_indices = self._select_ascii_rows(rows_spec, n_rows)
            ch_info = [
                (
                    0 if tr is None else tr.n_rows,
                    None if tr is None else tr._cells,
                    None if tr is None else tr._sparse,
                )
                for tr in row_tracks
            ]
            rendered_rows: list[tuple[int, list[str]]] = []
            col_widths = [empty_len] * n_sel
            if ch_headers is not None:
                for i in range(n_sel):
                    if len(ch_headers[i]) > col_widths[i]:
                        col_widths[i] = len(ch_headers[i])
            for r in row_indices:
                cols: list[str] = []
                for i in range(n_sel):
                    tr_rows, dense, sparse = ch_info[i]
                    if r >= tr_rows:
                        text = empty_str
                    elif dense is not None:
                        cell = dense[r]
                        text = empty_str if cell.is_empty() else fmt_cell(cell)
                    else:
                        assert sparse is not None
                        cell_opt = sparse.get(r)
                        text = empty_str if cell_opt is None else fmt_cell(cell_opt)
                    cols.append(text)
                    tlen = len(text)
                    if tlen > col_widths[i]:
                        col_widths[i] = tlen
                rendered_rows.append((r, cols))
            if ch_headers is not None:
                hdr_padded = [ch_headers[i].ljust(col_widths[i]) for i in range(n_sel)]
                lines.append("   | " + " | ".join(hdr_padded).rstrip())
            for r, cols in rendered_rows:
                padded = [cols[i].ljust(col_widths[i]) for i in range(n_sel)]
                lines.append(f"{r:02X} | " + " | ".join(padded))
        return "\n".join(lines) + "\n"

    def to_ascii(
        self,
        *,
        order_only: bool = True,
        include_headers: bool = True,
        subsong: int | None = None,
        orders: int | Sequence[int] | None = None,
        rows: slice | Sequence[int] | None = None,
        channels: int | Sequence[int] | None = None,
    ) -> str:
        """Render the subsong as a compact human-readable tracker ASCII table.

        Parameters
        ----------
        order_only:
            When ``True`` (default), render patterns in order-matrix sequence.
            When ``False``, dump unique track definitions.
        include_headers:
            Include song/subsong summary and channel-header lines.
        subsong:
            Optional 0-based subsong index (defaults to ``current_subsong``).
        orders:
            Optional order index or sequence/``range`` of 0-based order indices
            (valid when ``order_only=True``).
        rows:
            Optional row ``slice`` (clamped per order/track length) or explicit
            sequence/``range`` of 0-based row indices.
        channels:
            Optional channel index or sequence/``range`` of 0-based channel
            indices to include.
        """
        order_only_flag = validate_bool(order_only, name="order_only")
        include_headers_flag = validate_bool(include_headers, name="include_headers")
        self._sync_derived_views()
        idx, sub = self._resolve_subsong(subsong)
        if order_only_flag:
            return self._render_ascii_orders(
                idx,
                sub,
                orders=orders,
                rows=rows,
                channels=channels,
                include_headers=include_headers_flag,
            )

        if orders is not None:
            raise ValueError("orders cannot be combined with order_only=False.")
        channels_sel = self._normalize_ascii_channels(channels, sub.n_channels)
        rows_spec = self._validate_ascii_rows(rows)
        ch_set = set(channels_sel) if channels_sel is not None else None

        lines: list[str] = []
        fmt_cell = self._format_cell_ascii
        empty_str = fmt_cell(_EMPTY_CELL)
        if include_headers_flag:
            from ._validation import sanitize_terminal_text

            safe_title = sanitize_terminal_text(self.title).strip()
            safe_sub_name = sanitize_terminal_text(sub.name).strip()
            title_part = f" - {safe_title}" if safe_title else ""
            sub_part = f" [{idx}: {safe_sub_name}]" if safe_sub_name else f" [subsong {idx}]"
            lines.append(f"{self.FORMAT_NAME.upper()}{title_part}{sub_part}")
            if channels_sel is None and rows_spec is None:
                lines.append(
                    f"Channels: {sub.n_channels} | Orders: {sub.n_orders} | Rows: {sub.n_rows} | "
                    f"Tick Hz: {sub.tick_hz:g} | Speeds: {sub.speeds}"
                )
            else:
                if channels_sel is None:
                    ch_desc = f"0..{sub.n_channels - 1}"
                elif len(channels_sel) == 1:
                    ch_desc = f"ch {channels_sel[0]}"
                else:
                    ch_desc = "ch " + ",".join(str(c) for c in channels_sel)
                rows_part = (
                    f" | Rows: {self._format_ascii_rows_desc(rows_spec)}"
                    if rows_spec is not None
                    else f" | Rows: {sub.n_rows}"
                )
                lines.append(
                    f"Channels: {ch_desc} | Orders: {sub.n_orders}{rows_part} | "
                    f"Tick Hz: {sub.tick_hz:g} | Speeds: {sub.speeds}"
                )
        pool_tids_for_channels: set[int] | None = None
        if ch_set is not None and sub.shared_track_pool:
            eff_orders = self._effective_n_orders(sub)
            pool_tids_for_channels = {
                tid
                for o in range(eff_orders)
                for ch in ch_set
                if (tid := self._channel_order_track(sub, o, ch)) is not None
            }
        for ch_u, tid, tr_u in sub.iter_unique_tracks():
            if ch_set is not None:
                if ch_u is not None:
                    if ch_u not in ch_set:
                        continue
                elif pool_tids_for_channels is not None and tid not in pool_tids_for_channels:
                    continue
            ch_label = "pool" if ch_u is None else f"ch{ch_u}"
            row_indices = self._select_ascii_rows(rows_spec, tr_u._n_rows)
            lines.append(f"--- Track {ch_label}:{tid:02X} ({tr_u.n_rows} rows) ---")
            dense = tr_u._cells
            if dense is not None:
                for r in row_indices:
                    cell = dense[r]
                    lines.append(f"{r:02X} | {empty_str if cell.is_empty() else fmt_cell(cell)}")
            else:
                sparse = tr_u._sparse
                assert sparse is not None
                for r in row_indices:
                    cell_opt = sparse.get(r)
                    lines.append(f"{r:02X} | {empty_str if cell_opt is None else fmt_cell(cell_opt)}")
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------------
    # Structured export (dict / JSON / Standard MIDI File)
    # ------------------------------------------------------------------

    def to_dict(
        self,
        *,
        subsong: int | None = None,
        include_tracks: bool = True,
        include_empty_cells: bool = False,
        include_buffers: bool = False,
        include_timing: bool = False,
        include_note_events: bool = False,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        legato_mode: LegatoMode = "merge",
    ) -> dict[str, Any]:
        """Serialize this song into a schema-versioned, JSON-compatible dictionary.

        Delegates to :func:`~pulseroll.export.song_to_dict`.
        """
        from .export import song_to_dict

        return song_to_dict(
            self,
            subsong=subsong,
            include_tracks=include_tracks,
            include_empty_cells=include_empty_cells,
            include_buffers=include_buffers,
            include_timing=include_timing,
            include_note_events=include_note_events,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            legato_mode=legato_mode,
        )

    def to_json(
        self,
        *,
        indent: int | str | None = None,
        sort_keys: bool = False,
        subsong: int | None = None,
        include_tracks: bool = True,
        include_empty_cells: bool = False,
        include_buffers: bool = False,
        include_timing: bool = False,
        include_note_events: bool = False,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        legato_mode: LegatoMode = "merge",
    ) -> str:
        """Serialize this song into a deterministic RFC 8259 JSON string.

        Delegates to :func:`~pulseroll.export.song_to_json`.
        """
        from .export import song_to_json

        return song_to_json(
            self,
            indent=indent,
            sort_keys=sort_keys,
            subsong=subsong,
            include_tracks=include_tracks,
            include_empty_cells=include_empty_cells,
            include_buffers=include_buffers,
            include_timing=include_timing,
            include_note_events=include_note_events,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            legato_mode=legato_mode,
        )

    def to_midi(
        self,
        *,
        subsong: int | None = None,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        start_order: int | None = None,
        legato_mode: LegatoMode = "merge",
        ticks_per_beat: int = 480,
        bpm: float | None = None,
        velocity: int = 100,
        include_volume_cc: bool = True,
        include_program_changes: bool = True,
        include_pitch_bend: bool = False,
        include_empty_channels: bool = False,
        gm_percussion: bool = False,
    ) -> bytes:
        """Export this song as a Standard MIDI File (SMF Type 1) byte buffer.

        Delegates to :func:`~pulseroll.midi.song_to_midi`.
        """
        from .midi import song_to_midi

        return song_to_midi(
            self,
            subsong=subsong,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            start_order=start_order,
            legato_mode=legato_mode,
            ticks_per_beat=ticks_per_beat,
            bpm=bpm,
            velocity=velocity,
            include_volume_cc=include_volume_cc,
            include_program_changes=include_program_changes,
            include_pitch_bend=include_pitch_bend,
            include_empty_channels=include_empty_channels,
            gm_percussion=gm_percussion,
        )

    def save_midi(
        self,
        target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        subsong: int | None = None,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        start_order: int | None = None,
        legato_mode: LegatoMode = "merge",
        ticks_per_beat: int = 480,
        bpm: float | None = None,
        velocity: int = 100,
        include_volume_cc: bool = True,
        include_program_changes: bool = True,
        include_pitch_bend: bool = False,
        include_empty_channels: bool = False,
        gm_percussion: bool = False,
    ) -> None:
        """Write this song as a Standard MIDI File (SMF Type 1) to ``target``.

        Delegates to :func:`~pulseroll.midi.save_song_midi`.
        """
        from .midi import save_song_midi

        save_song_midi(
            self,
            target,
            subsong=subsong,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            start_order=start_order,
            legato_mode=legato_mode,
            ticks_per_beat=ticks_per_beat,
            bpm=bpm,
            velocity=velocity,
            include_volume_cc=include_volume_cc,
            include_program_changes=include_program_changes,
            include_pitch_bend=include_pitch_bend,
            include_empty_channels=include_empty_channels,
            gm_percussion=gm_percussion,
        )

    def lint(
        self,
        target: str | Sequence[str] = "general",
        *,
        subsong: int | None = None,
        include_general: bool = False,
        max_diagnostics: int | None = None,
    ) -> LintReport:
        """Lint this song against a hardware or sound-driver constraint profile.

        Delegates to :func:`~pulseroll.lint.lint_song`.
        """
        from .lint import lint_song

        return lint_song(
            self,
            target=target,
            subsong=subsong,
            include_general=include_general,
            max_diagnostics=max_diagnostics,
        )

    def to_html(
        self,
        *,
        subsong: int | None = None,
        title: str | None = None,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        max_notes: int = 8000,
        max_total_notes: int = 32_000,
        max_pattern_cells: int = 50_000,
        max_html_bytes: int = 16 * 1024 * 1024,
        include_piano_roll: bool = True,
        include_patterns: bool = True,
        include_instruments: bool = True,
        include_lint: str | Sequence[str] | None = None,
        theme: Literal["dark", "light", "auto"] = "dark",
    ) -> str:
        """Render a self-contained offline interactive HTML report for this song.

        Delegates to :func:`~pulseroll.html_report.song_to_html`.
        """
        from .html_report import song_to_html

        return song_to_html(
            self,
            subsong=subsong,
            title=title,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            max_notes=max_notes,
            max_total_notes=max_total_notes,
            max_pattern_cells=max_pattern_cells,
            max_html_bytes=max_html_bytes,
            include_piano_roll=include_piano_roll,
            include_patterns=include_patterns,
            include_instruments=include_instruments,
            include_lint=include_lint,
            theme=theme,
        )

    def save_html(
        self,
        target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | TextIO | BinaryIO | IO[Any],
        *,
        subsong: int | None = None,
        title: str | None = None,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        max_notes: int = 8000,
        max_total_notes: int = 32_000,
        max_pattern_cells: int = 50_000,
        max_html_bytes: int = 16 * 1024 * 1024,
        include_piano_roll: bool = True,
        include_patterns: bool = True,
        include_instruments: bool = True,
        include_lint: str | Sequence[str] | None = None,
        theme: Literal["dark", "light", "auto"] = "dark",
    ) -> None:
        """Write a self-contained offline interactive HTML report to ``target``.

        Delegates to :func:`~pulseroll.html_report.export_html_report`.
        """
        from .html_report import export_html_report

        export_html_report(
            self,
            target,
            subsong=subsong,
            title=title,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            max_notes=max_notes,
            max_total_notes=max_total_notes,
            max_pattern_cells=max_pattern_cells,
            max_html_bytes=max_html_bytes,
            include_piano_roll=include_piano_roll,
            include_patterns=include_patterns,
            include_instruments=include_instruments,
            include_lint=include_lint,
            theme=theme,
        )

    # ------------------------------------------------------------------
    # Copy & binary I/O
    # ------------------------------------------------------------------

    def diff(
        self,
        other: Song,
        *,
        buffers: bool = True,
        max_differences: int | None = None,
    ) -> list[SongDifference]:
        """Compare this song against ``other`` and return structural differences."""
        return _diff.diff_songs(self, other, buffers=buffers, max_differences=max_differences)

    def copy(self: TSong) -> TSong:
        """Return a deep copy of this song."""
        return copy.deepcopy(self)

    def _read_source_bytes(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int | None = None,
        max_input_bytes: int | None = None,
    ) -> bytes:
        if self._preloaded is not None and self._preloaded[0] is source:
            return self._preloaded[1]
        from . import _containers, probe as _probe

        limit = _containers.validate_max_decompressed_bytes(
            self._max_decompressed_bytes if max_decompressed_bytes is None else max_decompressed_bytes
        )
        raw_limit = _containers.validate_max_input_bytes(
            self._max_input_bytes if max_input_bytes is None else max_input_bytes
        )
        eff_name = _io.detection_name(source, filename)
        payload, _ = _containers.read_unwrapped_source(
            source,
            filename=eff_name,
            max_decompressed_bytes=limit,
            max_raw_bytes=raw_limit,
            classifier=_probe._is_probable_module_prefix,
            known_extensions=_probe._known_module_extensions(),
        )
        return payload

    @abstractmethod
    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
    ) -> None:
        """Load module data from a path or readable binary stream into this song."""

    @abstractmethod
    def to_bytes(self) -> bytes:
        """Serialize this song into its native binary representation."""

    def save(
        self,
        target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    ) -> None:
        """Write this song to a filesystem path or writable binary stream."""
        _io.write(target, self.to_bytes())

    @classmethod
    def from_file(
        cls: type[TSong],
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
        max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
    ) -> TSong:
        """Instantiate and load a song from a path or readable binary stream."""
        from . import _containers

        limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
        raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
        song = cls()
        song._max_decompressed_bytes = limit
        song._max_input_bytes = raw_limit
        try:
            song.load(source, filename=filename)
        finally:
            song._max_decompressed_bytes = DEFAULT_MAX_DECOMPRESSED_BYTES
            song._max_input_bytes = DEFAULT_MAX_INPUT_BYTES
        return song

    @classmethod
    def from_bytes(
        cls: type[TSong],
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
        max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
    ) -> TSong:
        """Instantiate and load a song from in-memory bytes."""
        from . import _containers

        limit = _containers.validate_max_decompressed_bytes(max_decompressed_bytes)
        raw_limit = _containers.validate_max_input_bytes(max_input_bytes)
        _containers.check_raw_bytes_limit(data, raw_limit, "module")
        song = cls()
        song._max_decompressed_bytes = limit
        song._max_input_bytes = raw_limit
        try:
            song.load(io.BytesIO(_io.as_payload(data)), filename=filename)
        finally:
            song._max_decompressed_bytes = DEFAULT_MAX_DECOMPRESSED_BYTES
            song._max_input_bytes = DEFAULT_MAX_INPUT_BYTES
        return song
