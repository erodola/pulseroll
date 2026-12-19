"""Core chip-tracker data structures: Cell, lazy sparse Track, OrderMatrix, and Subsong."""

from __future__ import annotations

import copy as _copy
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import overload

from ._validation import validate_bool, validate_float, validate_int, validate_optional_int
from .effects import Effect, parse_effect_text

__all__ = [
    "Cell",
    "OrderMatrix",
    "RawBlock",
    "Subsong",
    "Track",
]


def _trim_effects(effects: Sequence[Effect | None]) -> tuple[Effect | None, ...]:
    """Normalize an effect sequence to a tuple with trailing ``None`` entries removed."""
    end = len(effects)
    while end > 0 and effects[end - 1] is None:
        end -= 1
    if end == 0:
        return ()
    out: list[Effect | None] = []
    for item in effects[:end]:
        if item is not None and not isinstance(item, Effect):
            raise TypeError(f"Expected Effect or None in effects, got {type(item).__name__}.")
        out.append(item)
    return tuple(out)


def _norm_cell_effects(effects: Sequence[Effect | None]) -> tuple[Effect | None, ...]:
    """Fast-path normalization of cell effects to a trailing-None-trimmed tuple."""
    if type(effects) is tuple and (not effects or effects[-1] is not None):
        return effects
    return _trim_effects(effects)


class Cell:
    """Single pattern cell storing pitch, 0-based instrument index, volume, and 0..8 effects.

    Uses ``__slots__`` to keep memory overhead minimal across large multi-chip modules.
    """

    __slots__ = ("note", "instrument", "volume", "effects")

    def __init__(
        self,
        note: str = "",
        instrument: int | None = None,
        volume: int | None = None,
        effects: Sequence[Effect | None] = (),
    ) -> None:
        if not isinstance(note, str):
            raise TypeError(f"Expected str for note, got {type(note).__name__}.")
        self.note: str = note
        self.instrument: int | None = validate_optional_int(instrument, min_value=0, name="instrument")
        self.volume: int | None = validate_optional_int(volume, min_value=0, name="volume")
        self.effects: tuple[Effect | None, ...] = _trim_effects(effects) if effects else ()

    def is_empty(self) -> bool:
        """Return True if note, instrument, volume, and all effect columns are empty."""
        return self.note == "" and self.instrument is None and self.volume is None and not self.effects

    def get_effect(self, column: int = 0) -> Effect | None:
        """Return the :class:`Effect` in ``column``, or ``None`` if absent."""
        col = validate_int(column, min_value=0, name="column")
        if col < len(self.effects):
            return self.effects[col]
        return None

    def set_effect(self, column: int, effect: Effect | None) -> None:
        """Set or clear the effect at ``column`` (0-based)."""
        col = validate_int(column, min_value=0, name="column")
        if effect is not None and not isinstance(effect, Effect):
            raise TypeError(f"Expected Effect or None, got {type(effect).__name__}.")
        if effect is None:
            if col >= len(self.effects):
                return
            updated = list(self.effects)
            updated[col] = None
            self.effects = _trim_effects(updated)
            return
        updated = list(self.effects)
        if col >= len(updated):
            updated.extend([None] * (col - len(updated) + 1))
        updated[col] = effect
        self.effects = _trim_effects(updated)

    def copy(self) -> Cell:
        """Return a shallow copy of this cell (normalizing ``effects`` to an immutable tuple)."""
        clone = Cell.__new__(Cell)
        clone.note = self.note
        clone.instrument = self.instrument
        clone.volume = self.volume
        clone.effects = _norm_cell_effects(self.effects)
        return clone

    def __copy__(self) -> Cell:
        return self.copy()

    def __deepcopy__(self, memo: dict[int, object]) -> Cell:
        clone = self.copy()
        memo[id(self)] = clone
        return clone

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Cell):
            return NotImplemented
        return (
            self.note == other.note
            and self.instrument == other.instrument
            and self.volume == other.volume
            and (
                self.effects == other.effects
                if type(self.effects) is tuple and type(other.effects) is tuple
                else _norm_cell_effects(self.effects) == _norm_cell_effects(other.effects)
            )
        )

    def __repr__(self) -> str:
        special = {
            "": "---",
            "off": "===",
            "cut": "^^^",
            "release": "~~~",
            "macro_release": "==~",
            "keyon": "+++",
        }
        note_s = special.get(self.note, self.note.ljust(3))
        ins_s = "--" if self.instrument is None else f"{self.instrument:02X}"
        vol_s = "--" if self.volume is None else f"{self.volume:02X}"
        if not self.effects:
            return f"{note_s} {ins_s} {vol_s}"
        fx_s = " ".join("---" if fx is None else fx.raw() for fx in self.effects)
        return f"{note_s} {ins_s} {vol_s} {fx_s}"


_EMPTY_CELL = Cell()


def _coerce_track_effect(item: Effect | str | None) -> Effect | None:
    if item is None:
        return None
    if isinstance(item, Effect):
        return item
    if isinstance(item, str):
        cleaned = item.strip()
        if not cleaned:
            return None
        width = 2 if len(cleaned) >= 4 else 1
        return parse_effect_text(cleaned, code_width=width, allow_missing_param=True)
    raise TypeError(f"Expected Effect, str, or None, got {type(item).__name__}.")


class Track:
    """Single-channel pattern of ``n_rows`` cells with lazy sparse storage.

    Tracks constructed via :meth:`_from_cells` retain only non-empty rows in
    ``_sparse`` until :attr:`cells` is explicitly accessed. Read-only scans
    (timing simulation, instrument usage, diffing, serialization) inspect
    ``_sparse`` directly without allocating empty cells.
    """

    __slots__ = ("_n_rows", "name", "_sparse", "_cells")

    def __init__(self, n_rows: int = 64, *, name: str = "") -> None:
        self._n_rows: int = validate_int(n_rows, min_value=1, name="n_rows")
        if not isinstance(name, str):
            raise TypeError(f"Expected str for track name, got {type(name).__name__}.")
        self.name: str = name
        self._sparse: dict[int, Cell] | None = {}
        self._cells: list[Cell] | None = None

    @property
    def n_rows(self) -> int:
        """Number of rows in this track (tracks live ``len(cells)`` when materialized)."""
        return len(self._cells) if self._cells is not None else self._n_rows

    @n_rows.setter
    def n_rows(self, value: int) -> None:
        self.resize(value)

    @classmethod
    def _from_cells(
        cls,
        n_rows: int,
        cells: Mapping[int, Cell],
        *,
        name: str = "",
    ) -> Track:
        """Create a lazy sparse track from a mapping of ``row -> Cell`` (omitted rows are empty)."""
        rows = validate_int(n_rows, min_value=1, name="n_rows")
        if not isinstance(name, str):
            raise TypeError(f"Expected str for track name, got {type(name).__name__}.")
        sparse: dict[int, Cell] = {}
        for row in sorted(cells):
            r = validate_int(row, min_value=0, max_value=rows - 1, name="row")
            cell = cells[row]
            if not isinstance(cell, Cell):
                raise TypeError(f"Expected Cell at row {r}, got {type(cell).__name__}.")
            if not cell.is_empty():
                sparse[r] = cell
        track = cls.__new__(cls)
        track._n_rows = rows
        track.name = name
        track._sparse = sparse
        track._cells = None
        return track

    @property
    def is_materialized(self) -> bool:
        """Return True if the dense ``list[Cell]`` has been materialized."""
        return self._cells is not None

    @property
    def cells(self) -> list[Cell]:
        """Dense ``list[Cell]`` of length ``n_rows`` (materialized lazily on first access)."""
        if self._cells is None:
            dense = [Cell() for _ in range(self.n_rows)]
            if self._sparse:
                for row, cell in self._sparse.items():
                    if 0 <= row < self.n_rows:
                        dense[row] = cell
            self._cells = dense
            self._sparse = None
        return self._cells

    @cells.setter
    def cells(self, value: list[Cell]) -> None:
        if not isinstance(value, list):
            raise TypeError(f"Expected list[Cell], got {type(value).__name__}.")
        if len(value) < 1:
            raise ValueError("Track must have at least 1 row.")
        for cell in value:
            if not isinstance(cell, Cell):
                raise TypeError(f"Expected Cell in track.cells, got {type(cell).__name__}.")
        self._n_rows = len(value)
        self._cells = value
        self._sparse = None

    def _stored_cells(self) -> Mapping[int, Cell] | None:
        """Return the internal sparse ``{row: Cell}`` map while unmaterialized, else ``None``."""
        return self._sparse

    def _validate_row(self, row: int) -> int:
        n = self.n_rows
        if n <= 0:
            raise ValueError("Track has 0 rows.")
        return validate_int(row, min_value=0, max_value=n - 1, name="row")

    def peek_cell(self, row: int) -> Cell:
        """Return the cell at ``row`` without materializing empty cells (treat result as read-only)."""
        r = self._validate_row(row)
        if self._cells is not None:
            return self._cells[r]
        assert self._sparse is not None
        return self._sparse.get(r, _EMPTY_CELL)

    def _peek_fast(self, row: int) -> Cell | None:
        """Internal zero-validation cell lookup returning ``None`` for empty or out-of-range rows."""
        dense = self._cells
        if dense is not None:
            if 0 <= row < len(dense):
                cell = dense[row]
                if cell.note or cell.instrument is not None or cell.volume is not None or cell.effects:
                    return cell
            return None
        sparse = self._sparse
        return None if sparse is None else sparse.get(row)

    def get_cell(self, row: int) -> Cell:
        """Return the mutable :class:`Cell` at ``row``, allocating only that row if sparse."""
        r = self._validate_row(row)
        if self._cells is not None:
            return self._cells[r]
        assert self._sparse is not None
        cell = self._sparse.get(r)
        if cell is None:
            cell = Cell()
            self._sparse[r] = cell
        return cell

    def set_cell(self, row: int, cell: Cell) -> None:
        """Store ``cell`` at ``row`` without triggering dense materialization."""
        r = self._validate_row(row)
        if not isinstance(cell, Cell):
            raise TypeError(f"Expected Cell, got {type(cell).__name__}.")
        if self._cells is not None:
            self._cells[r] = cell
            return
        assert self._sparse is not None
        if cell.is_empty():
            self._sparse.pop(r, None)
        else:
            self._sparse[r] = cell

    def set_note(
        self,
        row: int,
        note: str = "",
        *,
        instrument: int | None = None,
        volume: int | None = None,
        effect: Effect | str | None = None,
        effects: Sequence[Effect | str | None] | None = None,
    ) -> None:
        """Write a note cell at ``row`` without triggering dense materialization.

        Accepts ``note`` (e.g. ``"C-4"``, ``"off"``, or ``""``), optional
        ``instrument`` and ``volume`` integers, and either a single ``effect``
        or a sequence of ``effects`` (:class:`~pulseroll.effects.Effect` objects
        or compact strings like ``"F04"`` or ``"0481"``).

        Note: Unlike :meth:`Song.set_note` (which uses ``UNSET`` to preserve
        omitted fields on an existing cell), omitted ``instrument``, ``volume``,
        and ``effect``/``effects`` here default to ``None`` and replace the cell
        at ``row``.
        """
        if effect is not None and effects is not None:
            raise ValueError("Specify either effect or effects, not both.")
        from ._validation import validate_track_note

        validated_note = validate_track_note(note)
        coerced_fx: Sequence[Effect | None] = ()
        if effect is not None:
            coerced_fx = (_coerce_track_effect(effect),)
        elif effects is not None:
            if isinstance(effects, (str, bytes, bytearray)):
                raise TypeError(
                    "effects must be a sequence of Effect/str/None, not str/bytes; use effect=... for one."
                )
            coerced_fx = tuple(_coerce_track_effect(fx) for fx in effects)
        self.set_cell(row, Cell(note=validated_note, instrument=instrument, volume=volume, effects=coerced_fx))

    def iter_nonempty(self) -> Iterator[tuple[int, Cell]]:
        """Yield ``(row, cell)`` pairs for all non-empty rows in ascending row order."""
        if self._cells is not None:
            for row, cell in enumerate(self._cells):
                if not cell.is_empty():
                    yield row, cell
            return
        assert self._sparse is not None
        for row in sorted(self._sparse):
            cell = self._sparse[row]
            if not cell.is_empty():
                yield row, cell

    def is_empty(self) -> bool:
        """Return True if every row in this track is empty."""
        return next(self.iter_nonempty(), None) is None

    def clear(self) -> None:
        """Remove all note, instrument, volume, and effect data from this track."""
        self._n_rows = max(1, self.n_rows)
        self._sparse = {}
        self._cells = None

    def resize(self, n_rows: int) -> None:
        """Resize this track to ``n_rows``, truncating or extending with empty rows."""
        new_rows = validate_int(n_rows, min_value=1, name="n_rows")
        cur_rows = self.n_rows
        if new_rows == cur_rows:
            self._n_rows = new_rows
            return
        if self._cells is not None:
            if new_rows < cur_rows:
                del self._cells[new_rows:]
            else:
                self._cells.extend(Cell() for _ in range(new_rows - cur_rows))
        elif self._sparse is not None and new_rows < cur_rows:
            self._sparse = {r: c for r, c in self._sparse.items() if r < new_rows}
        self._n_rows = new_rows

    def copy(self) -> Track:
        """Return a deep copy of this track, preserving lazy sparse representation."""
        clone = Track.__new__(Track)
        clone.name = self.name
        if self._cells is not None:
            clone._n_rows = len(self._cells)
            clone._sparse = {row: cell.copy() for row, cell in enumerate(self._cells) if not cell.is_empty()}
        else:
            assert self._sparse is not None
            clone._n_rows = self._n_rows
            clone._sparse = {row: cell.copy() for row, cell in self._sparse.items() if not cell.is_empty()}
        clone._cells = None
        return clone

    def __copy__(self) -> Track:
        return self.copy()

    def __deepcopy__(self, memo: dict[int, object]) -> Track:
        clone = self.copy()
        memo[id(self)] = clone
        return clone

    def __len__(self) -> int:
        return self.n_rows

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Track):
            return NotImplemented
        if self.n_rows != other.n_rows or self.name != other.name:
            return False
        return list(self.iter_nonempty()) == list(other.iter_nonempty())

    def __getstate__(self) -> tuple[int, str, dict[int, Cell]]:
        return (self.n_rows, self.name, dict(self.iter_nonempty()))

    def __setstate__(self, state: tuple[int, str, dict[int, Cell]]) -> None:
        n_rows, name, sparse = state
        self._n_rows = n_rows
        self.name = name
        self._sparse = sparse
        self._cells = None


class OrderMatrix:
    """Per-channel order matrix mapping ``(order_idx, channel) -> track_idx``.

    Formats with per-entry order transposes (such as AHX and HivelyTracker)
    also store a parallel signed semitone transpose matrix when
    ``supports_transposes=True``.
    """

    __slots__ = ("_n_channels", "_rows", "_transposes", "_max_track_idx")

    def __init__(
        self,
        n_channels: int,
        rows: Sequence[Sequence[int]] | None = None,
        *,
        transposes: Sequence[Sequence[int]] | None = None,
        supports_transposes: bool = False,
        max_track_idx: int = 0xFFFF,
    ) -> None:
        self._n_channels: int = validate_int(n_channels, min_value=1, name="n_channels")
        self._max_track_idx: int = validate_int(max_track_idx, min_value=0, name="max_track_idx")
        self._rows: list[list[int]] = []
        use_transposes = validate_bool(supports_transposes, name="supports_transposes") or transposes is not None
        self._transposes: list[list[int]] | None = [] if use_transposes else None

        if rows is None:
            self.append_order([0] * self._n_channels)
        else:
            if len(rows) == 0:
                raise ValueError("OrderMatrix must contain at least one order.")
            if transposes is not None and len(transposes) != len(rows):
                raise ValueError(
                    f"transposes row count ({len(transposes)}) must match orders row count ({len(rows)})."
                )
            for idx, row in enumerate(rows):
                tr_row = None if transposes is None else transposes[idx]
                self.append_order(row, transposes=tr_row)

    @property
    def n_channels(self) -> int:
        return self._n_channels

    @property
    def n_orders(self) -> int:
        return len(self._rows)

    @property
    def has_transposes(self) -> bool:
        return self._transposes is not None

    def __len__(self) -> int:
        return len(self._rows)

    def __iter__(self) -> Iterator[tuple[int, ...]]:
        for row in self._rows:
            yield tuple(row)

    def _validate_coords(self, order_idx: int, channel: int) -> tuple[int, int]:
        o = validate_int(order_idx, min_value=0, max_value=len(self._rows) - 1, name="order_idx")
        ch = validate_int(channel, min_value=0, max_value=self._n_channels - 1, name="channel")
        return o, ch

    @overload
    def __getitem__(self, key: int) -> tuple[int, ...]: ...

    @overload
    def __getitem__(self, key: tuple[int, int]) -> int: ...

    def __getitem__(self, key: int | tuple[int, int]) -> tuple[int, ...] | int:
        if isinstance(key, tuple):
            if len(key) != 2:
                raise IndexError(f"Expected (order_idx, channel), got tuple of length {len(key)}.")
            return self.get(key[0], key[1])
        o = validate_int(key, min_value=0, max_value=len(self._rows) - 1, name="order_idx")
        return tuple(self._rows[o])

    def __setitem__(self, key: tuple[int, int], track_idx: int) -> None:
        if not isinstance(key, tuple) or len(key) != 2:
            raise IndexError("OrderMatrix assignment requires (order_idx, channel) coordinates.")
        self.set(key[0], key[1], track_idx)

    def get(self, order_idx: int, channel: int) -> int:
        """Return the track index at ``(order_idx, channel)``."""
        o, ch = self._validate_coords(order_idx, channel)
        return self._rows[o][ch]

    def set(self, order_idx: int, channel: int, track_idx: int) -> None:
        """Set the track index at ``(order_idx, channel)``."""
        o, ch = self._validate_coords(order_idx, channel)
        val = validate_int(track_idx, min_value=0, max_value=self._max_track_idx, name="track_idx")
        self._rows[o][ch] = val

    def get_transpose(self, order_idx: int, channel: int) -> int:
        """Return the per-order semitone transpose at ``(order_idx, channel)`` (0 if unsupported)."""
        o, ch = self._validate_coords(order_idx, channel)
        if self._transposes is None:
            return 0
        return self._transposes[o][ch]

    def set_transpose(self, order_idx: int, channel: int, semitones: int) -> None:
        """Set the per-order semitone transpose at ``(order_idx, channel)``."""
        if self._transposes is None:
            raise NotImplementedError("This format does not support per-order transposes.")
        o, ch = self._validate_coords(order_idx, channel)
        semi = validate_int(semitones, min_value=-128, max_value=127, name="semitones")
        self._transposes[o][ch] = semi

    def channel_order(self, channel: int) -> tuple[int, ...]:
        """Return all track indices played by ``channel`` across the order list."""
        ch = validate_int(channel, min_value=0, max_value=self._n_channels - 1, name="channel")
        return tuple(row[ch] for row in self._rows)

    def _validate_order_row(
        self,
        row: Sequence[int],
        transposes: Sequence[int] | None,
    ) -> tuple[list[int], list[int] | None]:
        if len(row) != self._n_channels:
            raise ValueError(f"Expected {self._n_channels} track indices, got {len(row)}.")
        validated = [
            validate_int(v, min_value=0, max_value=self._max_track_idx, name="track_idx")
            for v in row
        ]
        if self._transposes is None:
            if transposes is not None:
                raise NotImplementedError("This format does not support per-order transposes.")
            return validated, None
        if transposes is None:
            return validated, [0] * self._n_channels
        if len(transposes) != self._n_channels:
            raise ValueError(f"Expected {self._n_channels} transpose values, got {len(transposes)}.")
        validated_tr = [
            validate_int(v, min_value=-128, max_value=127, name="semitones")
            for v in transposes
        ]
        return validated, validated_tr

    def append_order(
        self,
        row: Sequence[int],
        *,
        transposes: Sequence[int] | None = None,
    ) -> int:
        """Append an order row and return its new 0-based order index."""
        validated, validated_tr = self._validate_order_row(row, transposes)
        self._rows.append(validated)
        if self._transposes is not None and validated_tr is not None:
            self._transposes.append(validated_tr)
        return len(self._rows) - 1

    def insert_order(
        self,
        order_idx: int,
        row: Sequence[int],
        *,
        transposes: Sequence[int] | None = None,
    ) -> None:
        """Insert an order row at ``order_idx`` (``0..n_orders``)."""
        idx = validate_int(order_idx, min_value=0, max_value=len(self._rows), name="order_idx")
        validated, validated_tr = self._validate_order_row(row, transposes)
        self._rows.insert(idx, validated)
        if self._transposes is not None and validated_tr is not None:
            self._transposes.insert(idx, validated_tr)

    def remove_order(self, order_idx: int) -> None:
        """Remove the order row at ``order_idx``."""
        if len(self._rows) <= 1:
            raise ValueError("Cannot remove the last remaining order row.")
        idx = validate_int(order_idx, min_value=0, max_value=len(self._rows) - 1, name="order_idx")
        self._rows.pop(idx)
        if self._transposes is not None:
            self._transposes.pop(idx)

    def duplicate_order(self, order_idx: int, *, insert_at: int | None = None) -> int:
        """Duplicate order row ``order_idx`` at ``insert_at`` (default: immediately after)."""
        src = validate_int(order_idx, min_value=0, max_value=len(self._rows) - 1, name="order_idx")
        dst = src + 1 if insert_at is None else validate_int(insert_at, min_value=0, max_value=len(self._rows), name="insert_at")
        tr_row = None if self._transposes is None else list(self._transposes[src])
        self.insert_order(dst, list(self._rows[src]), transposes=tr_row)
        return dst

    def copy(self) -> OrderMatrix:
        """Return a deep copy of this order matrix."""
        clone = OrderMatrix.__new__(OrderMatrix)
        clone._n_channels = self._n_channels
        clone._max_track_idx = self._max_track_idx
        clone._rows = [r[:] for r in self._rows]
        clone._transposes = None if self._transposes is None else [r[:] for r in self._transposes]
        return clone

    def __copy__(self) -> OrderMatrix:
        cls = type(self)
        if cls is OrderMatrix:
            return self.copy()
        clone = cls.__new__(cls)
        clone._n_channels = self._n_channels
        clone._max_track_idx = self._max_track_idx
        clone._rows = [r[:] for r in self._rows]
        clone._transposes = None if self._transposes is None else [r[:] for r in self._transposes]
        for base in cls.__mro__:
            if base is OrderMatrix:
                break
            slots = getattr(base, "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot not in ("__dict__", "__weakref__") and hasattr(self, slot):
                    setattr(clone, slot, getattr(self, slot))
        if hasattr(self, "__dict__"):
            clone.__dict__.update(self.__dict__)
        return clone

    def __deepcopy__(self, memo: dict[int, object]) -> OrderMatrix:
        cls = type(self)
        if cls is OrderMatrix:
            clone = self.copy()
            memo[id(self)] = clone
            return clone
        clone = cls.__new__(cls)
        memo[id(self)] = clone
        clone._n_channels = self._n_channels
        clone._max_track_idx = self._max_track_idx
        clone._rows = [r[:] for r in self._rows]
        clone._transposes = None if self._transposes is None else [r[:] for r in self._transposes]
        for base in cls.__mro__:
            if base is OrderMatrix:
                break
            slots = getattr(base, "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot not in ("__dict__", "__weakref__") and hasattr(self, slot):
                    setattr(clone, slot, _copy.deepcopy(getattr(self, slot), memo))
        if hasattr(self, "__dict__"):
            clone.__dict__.update(_copy.deepcopy(self.__dict__, memo))
        return clone

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, OrderMatrix):
            return NotImplemented
        return (
            self._n_channels == other._n_channels
            and self._rows == other._rows
            and self._transposes == other._transposes
        )

    def __repr__(self) -> str:
        return f"OrderMatrix(n_orders={self.n_orders}, n_channels={self._n_channels})"


class Subsong:
    """One subsong within a chip-tracker module.

    Supports both per-channel track banks (Furnace, FamiTracker, DefleMask) and
    shared track pools (AHX, HivelyTracker, GoatTracker) via ``shared_track_pool``.
    """

    def __init__(
        self,
        n_channels: int,
        *,
        n_rows: int = 64,
        name: str = "",
        comment: str = "",
        orders: OrderMatrix | None = None,
        tracks: list[dict[int, Track]] | None = None,
        shared_track_pool: bool = False,
        effect_columns: Sequence[int] | None = None,
        tick_hz: float = 60.0,
        speeds: Sequence[int] = (6,),
        start_order: int = 0,
        restart_order: int = 0,
        highlight_a: int = 4,
        highlight_b: int = 16,
        channel_names: Sequence[str] | None = None,
        channel_enabled: Sequence[bool] | None = None,
        supports_transposes: bool = False,
        max_track_idx: int = 0xFFFF,
    ) -> None:
        ch_count = validate_int(n_channels, min_value=1, name="n_channels")
        if not isinstance(name, str):
            raise TypeError(f"Expected str for subsong name, got {type(name).__name__}.")
        if not isinstance(comment, str):
            raise TypeError(f"Expected str for subsong comment, got {type(comment).__name__}.")
        self.name: str = name
        self.comment: str = comment
        self.n_rows: int = validate_int(n_rows, min_value=1, name="n_rows")
        self.shared_track_pool: bool = validate_bool(shared_track_pool, name="shared_track_pool")

        if orders is None:
            self.orders: OrderMatrix = OrderMatrix(
                ch_count,
                supports_transposes=supports_transposes,
                max_track_idx=max_track_idx,
            )
        else:
            if orders.n_channels != ch_count:
                raise ValueError(f"OrderMatrix has {orders.n_channels} channels, expected {ch_count}.")
            self.orders = orders

        if tracks is None:
            if self.shared_track_pool:
                pool: dict[int, Track] = {0: Track(self.n_rows)}
                self.tracks: list[dict[int, Track]] = [pool for _ in range(ch_count)]
            else:
                self.tracks = [{0: Track(self.n_rows)} for _ in range(ch_count)]
        else:
            if len(tracks) != ch_count:
                raise ValueError(f"Expected {ch_count} channel track dicts, got {len(tracks)}.")
            if self.shared_track_pool and any(t is not tracks[0] for t in tracks[1:]):
                raise ValueError("shared_track_pool=True requires all channels to share the same track dict.")
            self.tracks = tracks

        if effect_columns is None:
            self.effect_columns: list[int] = [1] * ch_count
        else:
            if len(effect_columns) != ch_count:
                raise ValueError(f"Expected {ch_count} effect_columns entries, got {len(effect_columns)}.")
            self.effect_columns = [validate_int(c, min_value=1, max_value=8, name="effect_columns") for c in effect_columns]

        self.tick_hz: float = validate_float(tick_hz, min_value=0.001, name="tick_hz")
        if not speeds:
            raise ValueError("speeds must contain at least one tick count.")
        self.speeds: list[int] = [validate_int(s, min_value=1, max_value=65535, name="speed") for s in speeds]
        self.start_order: int = validate_int(start_order, min_value=0, name="start_order")
        self.restart_order: int = validate_int(restart_order, min_value=0, name="restart_order")
        self.highlight_a: int = validate_int(highlight_a, min_value=0, max_value=255, name="highlight_a")
        self.highlight_b: int = validate_int(highlight_b, min_value=0, max_value=255, name="highlight_b")

        if channel_names is None:
            self.channel_names: list[str] = [""] * ch_count
        else:
            if len(channel_names) != ch_count:
                raise ValueError(f"Expected {ch_count} channel_names, got {len(channel_names)}.")
            for nm in channel_names:
                if not isinstance(nm, str):
                    raise TypeError(f"Expected str in channel_names, got {type(nm).__name__}.")
            self.channel_names = list(channel_names)

        if channel_enabled is None:
            self.channel_enabled: list[bool] = [True] * ch_count
        else:
            if len(channel_enabled) != ch_count:
                raise ValueError(f"Expected {ch_count} channel_enabled flags, got {len(channel_enabled)}.")
            self.channel_enabled = [validate_bool(flag, name="channel_enabled") for flag in channel_enabled]

    @property
    def n_channels(self) -> int:
        return self.orders.n_channels

    @property
    def n_orders(self) -> int:
        return self.orders.n_orders

    def _validate_channel(self, channel: int) -> int:
        return validate_int(channel, min_value=0, max_value=self.n_channels - 1, name="channel")

    def has_track(self, channel: int, track_idx: int) -> bool:
        ch = self._validate_channel(channel)
        idx = validate_int(track_idx, min_value=0, name="track_idx")
        return idx in self.tracks[ch]

    def get_track(self, channel: int, track_idx: int) -> Track | None:
        """Return the stored :class:`Track` for ``(channel, track_idx)``, or ``None``."""
        ch = self._validate_channel(channel)
        idx = validate_int(track_idx, min_value=0, name="track_idx")
        return self.tracks[ch].get(idx)

    def ensure_track(self, channel: int, track_idx: int) -> Track:
        """Return the stored :class:`Track` for ``(channel, track_idx)``, creating an empty one if absent."""
        ch = self._validate_channel(channel)
        idx = validate_int(track_idx, min_value=0, max_value=self.orders._max_track_idx, name="track_idx")
        bank = self.tracks[ch]
        track = bank.get(idx)
        if track is None:
            track = Track(self.n_rows)
            bank[idx] = track
        return track

    def set_track(self, channel: int, track_idx: int, track: Track) -> None:
        ch = self._validate_channel(channel)
        idx = validate_int(track_idx, min_value=0, max_value=self.orders._max_track_idx, name="track_idx")
        if not isinstance(track, Track):
            raise TypeError(f"Expected Track, got {type(track).__name__}.")
        self.tracks[ch][idx] = track

    def get_track_at(self, order_idx: int, channel: int) -> Track | None:
        """Return the :class:`Track` referenced by ``orders[order_idx, channel]``."""
        track_idx = self.orders.get(order_idx, channel)
        return self.tracks[channel].get(track_idx)

    def track_indices(self, channel: int) -> tuple[int, ...]:
        """Return sorted stored track indices for ``channel``."""
        ch = self._validate_channel(channel)
        return tuple(sorted(self.tracks[ch]))

    def iter_unique_tracks(self) -> Iterator[tuple[int | None, int, Track]]:
        """Yield ``(channel_or_None, track_idx, track)`` without duplicating shared-pool tracks."""
        if self.shared_track_pool:
            pool = self.tracks[0]
            for idx in sorted(pool):
                yield None, idx, pool[idx]
            return
        for ch, bank in enumerate(self.tracks):
            for idx in sorted(bank):
                yield ch, idx, bank[idx]

    def copy(self) -> Subsong:
        """Return a deep copy of this subsong, preserving subclass fields and shared track pools."""
        return _copy.deepcopy(self)


@dataclass(slots=True)
class RawBlock:
    """Pass-through raw block cache enforcing the exact-length preservation invariant.

    Raw bytes are only retained when the stored payload length exactly matches
    the expected length (never caching truncated or short-read blocks). Any
    mutation to decoded fields must call :meth:`invalidate`.
    """

    tag: bytes
    payload: bytes | None
    exact: bool

    @classmethod
    def capture(
        cls,
        tag: bytes,
        data: bytes | bytearray | memoryview,
        *,
        expected_len: int | None = None,
    ) -> RawBlock:
        """Capture raw bytes only if ``len(data)`` matches ``expected_len`` (when provided)."""
        if not isinstance(tag, bytes):
            raise TypeError(f"Expected bytes for tag, got {type(tag).__name__}.")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(f"Expected bytes-like object for data, got {type(data).__name__}.")
        if expected_len is not None:
            expected = validate_int(expected_len, min_value=0, name="expected_len")
            if len(data) != expected:
                return cls(tag=tag, payload=None, exact=False)
        return cls(tag=tag, payload=bytes(data), exact=True)

    @property
    def can_passthrough(self) -> bool:
        """Return True only when complete, unedited raw bytes are safe to write back verbatim."""
        return self.exact and self.payload is not None

    def invalidate(self) -> None:
        """Drop cached raw bytes after a decoded field has been mutated."""
        self.payload = None
        self.exact = False

    def __copy__(self) -> RawBlock:
        return RawBlock(self.tag, self.payload, self.exact)

    def __deepcopy__(self, memo: dict[int, object]) -> RawBlock:
        clone = RawBlock(self.tag, self.payload, self.exact)
        memo[id(self)] = clone
        return clone
