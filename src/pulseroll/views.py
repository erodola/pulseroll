"""Immutable, __slots__-backed read-only view types for inspection and diffing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._validation import validate_int
from .effects import Effect

__all__ = [
    "CellView",
    "EffectView",
    "PlaybackRowView",
    "RowView",
    "SongDifference",
    "SongView",
    "SubsongView",
]


@dataclass(frozen=True, slots=True)
class EffectView:
    """Read-only snapshot of one effect column in ``(order_idx, row, channel)`` context."""

    order_idx: int
    row: int
    channel: int
    column: int
    code: str
    param: int | None
    raw: str
    name: str | None = None
    x: int | None = None
    y: int | None = None
    value: int | None = None


@dataclass(frozen=True, slots=True)
class CellView:
    """Read-only snapshot of one cell at ``(order_idx, row, channel)``."""

    order_idx: int
    row: int
    channel: int
    track_idx: int
    note: str
    instrument: int | None
    volume: int | None
    effects: tuple[Effect | None, ...] = ()

    def get_effect(self, column: int = 0) -> Effect | None:
        """Return the effect in ``column``, or ``None`` if empty."""
        col = validate_int(column, min_value=0, name="column")
        if col < len(self.effects):
            return self.effects[col]
        return None


@dataclass(frozen=True, slots=True)
class RowView:
    """Read-only snapshot of one full row across all channels at ``(order_idx, row)``."""

    order_idx: int
    row: int
    cells: tuple[CellView, ...]


@dataclass(frozen=True, slots=True)
class PlaybackRowView:
    """Read-only snapshot of one playback-visited row with frame/tick timing metadata."""

    visit_idx: int
    subsong_idx: int
    order_idx: int
    row: int
    start_sec: float
    end_sec: float
    ticks: int
    tick_hz: float
    cells: tuple[CellView, ...] = ()


@dataclass(frozen=True, slots=True)
class SubsongView:
    """Read-only summary of one subsong."""

    index: int
    name: str
    n_orders: int
    n_rows: int
    n_channels: int
    tick_hz: float
    speeds: tuple[int, ...]
    effect_columns: tuple[int, ...]
    restart_order: int = 0


@dataclass(frozen=True, slots=True)
class SongView:
    """Read-only summary of a song across all formats."""

    format: str
    title: str
    author: str
    system: str
    tracker: str
    n_subsongs: int
    n_channels: int
    n_instruments: int = 0
    n_used_instruments: int = 0
    n_wavetables: int = 0
    n_samples: int = 0
    subsongs: tuple[SubsongView, ...] = ()


@dataclass(frozen=True, slots=True)
class SongDifference:
    """One structural difference returned by :meth:`~pulseroll.Song.diff`."""

    section: str
    index: tuple[int, ...]
    field: str
    a: Any
    b: Any

    def __str__(self) -> str:
        label_map: dict[str, tuple[str, ...]] = {
            "subsong": ("subsong",),
            "order": ("subsong", "order", "channel"),
            "track": ("subsong", "channel", "track") if len(self.index) == 3 else ("track",),
            "cell": ("subsong", "channel", "track", "row") if len(self.index) == 4 else ("track", "row"),
            "instrument": ("instrument",),
            "wavetable": ("wavetable",),
            "sample": ("sample",),
        }
        names = label_map.get(self.section.rsplit(".", 1)[-1], ())
        where = ", ".join(f"{name} {value}" for name, value in zip(names, self.index))
        place = f"{self.section} ({where})" if where else self.section
        return f"{place} {self.field}: {self.a!r} != {self.b!r}"
