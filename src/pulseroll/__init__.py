"""Public package exports for pulseroll chip-tracker module handlers."""

from __future__ import annotations

from .effects import Effect, EffectInfo, merge_xy, parse_effect_text, split_xy
from .errors import (
    FormatError,
    PulserollError,
    TruncatedDataError,
    UnsupportedFormatError,
)
from .song import UNSET, Song
from .timing import EventKind, LoopRules, PlayedRow, TimingEvent, TimingSetup, simulate
from .types import Cell, OrderMatrix, Subsong, Track
from .views import (
    CellView,
    EffectView,
    PlaybackRowView,
    RowView,
    SongDifference,
    SongView,
    SubsongView,
)

__all__ = [
    "Cell",
    "CellView",
    "Effect",
    "EffectInfo",
    "EffectView",
    "EventKind",
    "FormatError",
    "LoopRules",
    "OrderMatrix",
    "PlaybackRowView",
    "PlayedRow",
    "PulserollError",
    "RowView",
    "Song",
    "SongDifference",
    "SongView",
    "Subsong",
    "SubsongView",
    "TimingEvent",
    "TimingSetup",
    "Track",
    "TruncatedDataError",
    "UNSET",
    "UnsupportedFormatError",
    "__version__",
    "merge_xy",
    "parse_effect_text",
    "simulate",
    "split_xy",
]

__version__ = "0.1.0.dev0"
