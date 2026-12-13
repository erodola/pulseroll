"""Public package exports for pulseroll chip-tracker module handlers."""

from __future__ import annotations

from .effects import Effect, EffectInfo, merge_xy, parse_effect_text, split_xy
from .errors import (
    FormatError,
    PulserollError,
    TruncatedDataError,
    UnsupportedFormatError,
)
from .loader import load_song, load_song_from_bytes
from .pcm import (
    SampleBuffer,
    Wavetable,
    as_pcm,
    decode_dpcm_1bit,
    floats_to_pcm,
    numpy_to_pcm,
    pcm_to_floats,
    pcm_to_numpy,
)
from .probe import (
    ProbeResult,
    detect_format,
    detect_format_from_bytes,
    probe_bytes,
    probe_file,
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
    "ProbeResult",
    "PulserollError",
    "RowView",
    "SampleBuffer",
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
    "Wavetable",
    "__version__",
    "as_pcm",
    "decode_dpcm_1bit",
    "detect_format",
    "detect_format_from_bytes",
    "floats_to_pcm",
    "load_song",
    "load_song_from_bytes",
    "merge_xy",
    "numpy_to_pcm",
    "parse_effect_text",
    "pcm_to_floats",
    "pcm_to_numpy",
    "probe_bytes",
    "probe_file",
    "simulate",
    "split_xy",
]

__version__ = "0.1.0.dev0"
