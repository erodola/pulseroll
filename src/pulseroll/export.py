"""Structured schema-versioned dictionary and JSON export for pulseroll songs."""

from __future__ import annotations

import array
import base64
import enum
import json
import math
from typing import TYPE_CHECKING, Any

from . import _diff
from ._validation import validate_bool, validate_float, validate_int
from .analysis import LoopInfo, _outcome_to_loop_info, get_loop_info
from .effects import Effect
from .pcm import SampleBuffer, Wavetable
from .timeline import LegatoMode, NoteEvent, _iter_song_note_events
from .timing import _EMPTY_OUTCOME, _LoopTracker
from .types import _EMPTY_CELL, Cell, RawBlock, Subsong, Track

if TYPE_CHECKING:
    from .song import Song

__all__ = [
    "DICT_SCHEMA_VERSION",
    "song_to_dict",
    "song_to_json",
]

#: Schema version string stamped onto every dictionary returned by :func:`song_to_dict`.
DICT_SCHEMA_VERSION: str = "1.0"

_SONG_EXPORT_SKIP: frozenset[str] = frozenset({
    "title",
    "author",
    "system",
    "tracker",
    "subsongs",
    "current_subsong",
    "instruments",
    "wavetables",
    "samples",
    "load_warnings",
    "track_pool",
})

_SUBSONG_EXPORT_SKIP: frozenset[str] = frozenset({
    "name",
    "n_channels",
    "n_orders",
    "n_rows",
    "tick_hz",
    "speeds",
    "effect_columns",
    "start_order",
    "restart_order",
    "orders",
    "tracks",
    "shared_track_pool",
})

_AUDIO_BUFFER_FIELDS: frozenset[str] = frozenset({
    "data",
    "waveform",
    "pcm",
    "pcm_u8",
    "raw_data",
    "raw_payload",
    "sample_data",
})


def _finite_float(value: float) -> float | None:
    return value if math.isfinite(value) else None


def _serialize_effect(fx: Effect | None) -> dict[str, Any] | None:
    if fx is None:
        return None
    return {"code": fx.code, "param": fx.param}


def _serialize_cell(row: int, cell: Cell) -> dict[str, Any]:
    return {
        "row": row,
        "note": cell.note,
        "instrument": cell.instrument,
        "volume": cell.volume,
        "effects": [_serialize_effect(fx) for fx in cell.effects],
    }


def _serialize_loop_info(info: LoopInfo) -> dict[str, Any]:
    return {
        "subsong": info.subsong,
        "loops": info.loops,
        "intro_seconds": _finite_float(info.intro_seconds),
        "loop_seconds": _finite_float(info.loop_seconds),
        "total_seconds": _finite_float(info.total_seconds),
        "loop_target": list(info.loop_target) if info.loop_target is not None else None,
        "termination_reason": info.termination_reason,
        "visited_rows": info.visited_rows,
        "visited_orders": list(info.visited_orders),
        "intro_ticks": info.intro_ticks,
        "loop_ticks": info.loop_ticks,
        "total_ticks": info.total_ticks,
    }


def _serialize_note_event(ev: NoteEvent) -> dict[str, Any]:
    return {
        "start_seconds": _finite_float(ev.start_seconds),
        "duration_seconds": _finite_float(ev.duration_seconds),
        "end_seconds": _finite_float(ev.end_seconds),
        "start_tick": ev.start_tick,
        "duration_ticks": ev.duration_ticks,
        "order_idx": ev.order_idx,
        "row": ev.row,
        "channel": ev.channel,
        "chip": ev.chip,
        "subsong": ev.subsong,
        "loop_iteration": ev.loop_iteration,
        "note": ev.note,
        "midi_note": ev.midi_note,
        "instrument": ev.instrument,
        "volume": ev.volume,
        "effects": [_serialize_effect(fx) for fx in ev.effects],
        "end_reason": ev.end_reason,
        "is_legato": ev.is_legato,
    }


def _serialize_track(
    channel: int | None,
    track_id: int,
    track: Track,
    *,
    include_empty_cells: bool,
) -> dict[str, Any]:
    cells: list[dict[str, Any]] = []
    if include_empty_cells:
        dense = track._cells
        if dense is not None:
            for r, cell in enumerate(dense):
                cells.append(_serialize_cell(r, cell))
        else:
            sparse = track._sparse
            assert sparse is not None
            for r in range(track._n_rows):
                cells.append(_serialize_cell(r, sparse.get(r, _EMPTY_CELL)))
    else:
        for r, cell in track.iter_nonempty():
            cells.append(_serialize_cell(r, cell))
    entry: dict[str, Any] = {}
    if channel is not None:
        entry["channel"] = channel
    entry["track_id"] = track_id
    entry["name"] = track.name
    entry["n_rows"] = track.n_rows
    entry["cells"] = cells
    return entry


class _Serializer:
    """Deterministic, lazy-preserving recursive serializer to JSON-compatible primitives."""

    __slots__ = (
        "include_buffers",
        "include_empty_cells",
        "include_note_events",
        "include_timing",
        "include_tracks",
        "legato_mode",
        "max_loops",
        "max_seconds",
        "max_steps",
        "seen",
    )

    def __init__(
        self,
        *,
        include_tracks: bool,
        include_empty_cells: bool,
        include_buffers: bool,
        include_timing: bool,
        include_note_events: bool,
        max_loops: int,
        max_seconds: float | None,
        max_steps: int,
        legato_mode: LegatoMode,
        seen: set[int] | None = None,
    ) -> None:
        self.include_tracks = include_tracks
        self.include_empty_cells = include_empty_cells
        self.include_buffers = include_buffers
        self.include_timing = include_timing
        self.include_note_events = include_note_events
        self.max_loops = max_loops
        self.max_seconds = max_seconds
        self.max_steps = max_steps
        self.legato_mode = legato_mode
        self.seen: set[int] = set() if seen is None else seen

    def serialize_bytes(self, raw: bytes, *, field_name: str = "") -> dict[str, Any]:
        is_audio = field_name in _AUDIO_BUFFER_FIELDS
        if self.include_buffers or (not is_audio and len(raw) <= 64):
            return {
                "encoding": "base64",
                "byte_length": len(raw),
                "data": base64.b64encode(raw).decode("ascii"),
            }
        return {
            "encoding": "omitted",
            "byte_length": len(raw),
        }

    def serialize_sample_buffer(self, obj: SampleBuffer) -> dict[str, Any]:
        """Serialize logical ``SampleBuffer`` metadata deterministically without leaking lazy-cache state."""
        out: dict[str, Any] = {"type": type(obj).__name__}
        fields = _diff._public_fields(obj, skip=frozenset({"data"}))
        for k, v in fields.items():
            out[k] = self.serialize_value(v, field_name=k)
        if hasattr(obj, "declared_length") and "declared_length" not in out:
            out["declared_length"] = obj.declared_length
        if self.include_buffers:
            pcm = obj._decoded_view()
            out["frame_count"] = len(pcm)
            out["pcm_typecode"] = pcm.typecode
            out["pcm"] = list(pcm)
        return out

    def serialize_wavetable(self, obj: Wavetable) -> dict[str, Any]:
        """Serialize logical ``Wavetable`` metadata deterministically without leaking lazy-cache state."""
        out: dict[str, Any] = {
            "type": type(obj).__name__,
            "width": obj.width,
            "max_val": obj.max_val,
        }
        fields = _diff._public_fields(obj, skip=frozenset({"data", "width", "max_val"}))
        for k, v in fields.items():
            out[k] = self.serialize_value(v, field_name=k)
        if self.include_buffers:
            out["data"] = list(obj._decoded_view())
        return out

    def serialize_value(self, val: Any, *, field_name: str = "") -> Any:
        if val is None:
            return None
        if isinstance(val, enum.Enum):
            return self.serialize_value(val.value, field_name=field_name)
        if isinstance(val, bool):
            return bool(val)
        if isinstance(val, int):
            return int(val)
        if isinstance(val, str):
            return str(val)
        if isinstance(val, float):
            return _finite_float(float(val))
        if isinstance(val, Effect):
            return _serialize_effect(val)
        if isinstance(val, Cell):
            return {
                "note": val.note,
                "instrument": val.instrument,
                "volume": val.volume,
                "effects": [_serialize_effect(fx) for fx in val.effects],
            }
        if isinstance(val, RawBlock):
            payload = val.payload
            entry: dict[str, Any] = {
                "type": "RawBlock",
                "tag": val.tag.decode("latin-1"),
                "exact": val.exact,
                "byte_length": None if payload is None else len(payload),
            }
            if payload is None:
                entry["encoding"] = "none"
            elif self.include_buffers:
                entry["encoding"] = "base64"
                entry["data"] = base64.b64encode(payload).decode("ascii")
            else:
                entry["encoding"] = "omitted"
            return entry
        if isinstance(val, (bytes, bytearray, memoryview)):
            return self.serialize_bytes(bytes(val), field_name=field_name)
        if isinstance(val, array.array):
            if self.include_buffers or field_name not in _AUDIO_BUFFER_FIELDS:
                if val.typecode in ("f", "d"):
                    return [_finite_float(float(x)) for x in val]
                return list(val)
            return {
                "encoding": "omitted",
                "typecode": val.typecode,
                "length": len(val),
            }

        obj_id = id(val)
        if obj_id in self.seen:
            return {"type": type(val).__name__, "ref": "cycle"}

        self.seen.add(obj_id)
        try:
            if isinstance(val, SampleBuffer):
                return self.serialize_sample_buffer(val)
            if isinstance(val, Wavetable):
                return self.serialize_wavetable(val)
            if isinstance(val, (list, tuple)):
                return [self.serialize_value(item, field_name=field_name) for item in val]
            if isinstance(val, (set, frozenset)):
                items = [self.serialize_value(item, field_name=field_name) for item in val]
                return sorted(items, key=lambda x: (type(x).__name__, str(x)))
            if isinstance(val, dict):
                out_dict: dict[str, Any] = {}
                keys = list(val.keys())
                if not all(type(k) is str for k in keys):
                    keys.sort(key=lambda k: (type(k).__name__, str(k)))
                for k in keys:
                    if isinstance(k, enum.Enum):
                        sk = str(k.value)
                    else:
                        sk = k if type(k) is str else str(k)
                    out_dict[sk] = self.serialize_value(val[k], field_name=sk)
                return out_dict

            from .song import Song

            if isinstance(val, Song):
                # Auxiliary nested songs (e.g. VT2 TurboSound second_chip) export static structure
                # only; combined timing and note events live once at the parent song level.
                aux_serializer = _Serializer(
                    include_tracks=self.include_tracks,
                    include_empty_cells=self.include_empty_cells,
                    include_buffers=self.include_buffers,
                    include_timing=False,
                    include_note_events=False,
                    max_loops=self.max_loops,
                    max_seconds=self.max_seconds,
                    max_steps=self.max_steps,
                    legato_mode=self.legato_mode,
                    seen=self.seen,
                )
                return aux_serializer.serialize_song(val, subsong=None)

            fields = _diff._public_fields(val)
            if fields:
                obj_out: dict[str, Any] = {"type": type(val).__name__}
                for k, v in fields.items():
                    obj_out[k] = self.serialize_value(v, field_name=k)
                return obj_out
            return repr(val)
        finally:
            self.seen.discard(obj_id)

    def serialize_subsong(self, song: Song, idx: int, sub: Subsong) -> dict[str, Any]:
        channels: list[dict[str, Any]] = [
            {
                "index": ch,
                "chip": song._channel_chip(idx, ch),
                "effect_columns": sub.effect_columns[ch],
            }
            for ch in range(sub.n_channels)
        ]
        orders = [list(sub.orders[o]) for o in range(sub.n_orders)]
        transposes: list[list[int]] | None = None
        if sub.orders.has_transposes:
            transposes = [
                [sub.orders.get_transpose(o, ch) for ch in range(sub.n_channels)]
                for o in range(sub.n_orders)
            ]

        extra_fields = _diff._public_fields(sub, skip=_SUBSONG_EXPORT_SKIP)
        format_metadata = {
            k: self.serialize_value(v, field_name=k) for k, v in extra_fields.items()
        }

        out: dict[str, Any] = {
            "index": idx,
            "name": sub.name,
            "n_channels": sub.n_channels,
            "n_orders": sub.n_orders,
            "n_rows": sub.n_rows,
            "tick_hz": _finite_float(sub.tick_hz),
            "speeds": list(sub.speeds),
            "effect_columns": list(sub.effect_columns),
            "start_order": sub.start_order,
            "restart_order": sub.restart_order,
            "shared_track_pool": sub.shared_track_pool,
            "channels": channels,
            "orders": orders,
            "transposes": transposes,
            "format_metadata": format_metadata,
        }

        if self.include_tracks:
            out["tracks"] = [
                _serialize_track(
                    ch,
                    tid,
                    tr,
                    include_empty_cells=self.include_empty_cells,
                )
                for ch, tid, tr in sub.iter_unique_tracks()
            ]

        extra_sub = song._extra_subsong_dict(idx, self)
        if extra_sub:
            out.update(extra_sub)

        if (
            self.include_timing
            and self.include_note_events
            and self.max_seconds is None
            and song._supports_single_pass_export()
        ):
            # Single-pass simulation capturing both LoopInfo and NoteEvents together.
            tracker = _LoopTracker(max_loops=self.max_loops)
            events_list = [
                _serialize_note_event(ev)
                for ev in _iter_song_note_events(
                    song,
                    subsong=idx,
                    max_loops=self.max_loops,
                    max_seconds=None,
                    max_steps=self.max_steps,
                    legato_mode=self.legato_mode,
                    loop_tracker=tracker,
                )
            ]
            outcome = tracker.outcome if tracker.outcome is not None else _EMPTY_OUTCOME
            outcome = song._combine_loop_outcome(idx, outcome, start_order=None, max_steps=self.max_steps)
            out["timing"] = _serialize_loop_info(_outcome_to_loop_info(idx, outcome))
            out["note_events"] = events_list
        else:
            if self.include_timing:
                info = get_loop_info(song, subsong=idx, max_steps=self.max_steps)
                out["timing"] = _serialize_loop_info(info)

            if self.include_note_events:
                events = song.iter_note_events(
                    subsong=idx,
                    max_loops=self.max_loops,
                    max_seconds=self.max_seconds,
                    max_steps=self.max_steps,
                    legato_mode=self.legato_mode,
                )
                out["note_events"] = [_serialize_note_event(ev) for ev in events]

        return out

    def serialize_item(self, index: int, item: Any) -> dict[str, Any]:
        serialized = self.serialize_value(item)
        if isinstance(serialized, dict):
            return {"index": index, **serialized}
        return {"index": index, "value": serialized}

    def serialize_song(self, song: Song, *, subsong: int | None) -> dict[str, Any]:
        song._sync_derived_views()
        prev_sub = song.current_subsong
        if subsong is None:
            sub_indices = list(range(len(song.subsongs)))
            switched = False
        else:
            sub_idx, _ = song._resolve_subsong(subsong)
            sub_indices = [sub_idx]
            switched = sub_idx != prev_sub
            if switched:
                song.current_subsong = sub_idx

        try:
            chips = song._song_chips(sub_indices)
            extra_song_fields = _diff._public_fields(
                song,
                skip=_SONG_EXPORT_SKIP | getattr(song, "_EXPORT_SKIP", frozenset()),
            )
            format_metadata = {
                k: self.serialize_value(v, field_name=k) for k, v in extra_song_fields.items()
            }

            return {
                "schema_version": DICT_SCHEMA_VERSION,
                "format": song.FORMAT_NAME,
                "title": song.title,
                "author": song.author,
                "system": song.system,
                "tracker": song.tracker,
                "chips": chips,
                "current_subsong": song.current_subsong,
                "n_subsongs": len(song.subsongs),
                "load_warnings": list(song.load_warnings),
                "format_metadata": format_metadata,
                "subsongs": [self.serialize_subsong(song, idx, song.subsongs[idx]) for idx in sub_indices],
                "instruments": [self.serialize_item(i, inst) for i, inst in enumerate(song.instruments)],
                "wavetables": [self.serialize_item(i, wt) for i, wt in enumerate(song.wavetables)],
                "samples": [self.serialize_item(i, smp) for i, smp in enumerate(song.samples)],
            }
        finally:
            if switched:
                song.current_subsong = prev_sub


def song_to_dict(
    song: Song,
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
    """Serialize ``song`` into a stable, schema-versioned, JSON-compatible dictionary.

    Preserves lazy sparse :class:`~pulseroll.types.Track` storage and avoids decoding
    lazy :class:`~pulseroll.pcm.SampleBuffer` / :class:`~pulseroll.pcm.Wavetable`
    payloads unless ``include_buffers=True``.

    :param song: Loaded or constructed :class:`~pulseroll.song.Song`.
    :param subsong: Optional 0-based subsong index to export; ``None`` exports all subsongs.
    :param include_tracks: Include unique pattern/track cell lists (default ``True``).
    :param include_empty_cells: When ``True``, emit empty rows inside tracks as well as non-empty cells.
    :param include_buffers: When ``True``, include decoded PCM/wavetable sample arrays and base64-encoded
        raw binary payloads; when ``False`` (default), emit metadata only.
    :param include_timing: When ``True``, compute and include :class:`~pulseroll.analysis.LoopInfo`
        timing reports per subsong.
    :param include_note_events: When ``True``, simulate and include chronological
        :class:`~pulseroll.timeline.NoteEvent` records per subsong.
    :param max_loops: Loop count passed to :meth:`~pulseroll.song.Song.iter_note_events` when
        ``include_note_events=True``.
    :param max_seconds: Optional playback duration cap passed to ``iter_note_events``.
    :param max_steps: Maximum visited rows safety bound for timing/note simulation.
    :param legato_mode: ``"merge"`` (default) or ``"split"`` for ``iter_note_events``.
    """
    from .song import Song as _Song

    if not isinstance(song, _Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    if subsong is not None:
        song._resolve_subsong(subsong)
    tracks_flag = validate_bool(include_tracks, name="include_tracks")
    empty_flag = validate_bool(include_empty_cells, name="include_empty_cells")
    buffers_flag = validate_bool(include_buffers, name="include_buffers")
    timing_flag = validate_bool(include_timing, name="include_timing")
    events_flag = validate_bool(include_note_events, name="include_note_events")
    loops_limit = validate_int(max_loops, min_value=1, name="max_loops")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
    sec_limit = None if max_seconds is None else validate_float(max_seconds, min_value=0.0, name="max_seconds")
    if legato_mode not in ("merge", "split"):
        raise ValueError(f"legato_mode must be 'merge' or 'split', got {legato_mode!r}.")

    serializer = _Serializer(
        include_tracks=tracks_flag,
        include_empty_cells=empty_flag,
        include_buffers=buffers_flag,
        include_timing=timing_flag,
        include_note_events=events_flag,
        max_loops=loops_limit,
        max_seconds=sec_limit,
        max_steps=steps_limit,
        legato_mode=legato_mode,
    )
    return serializer.serialize_song(song, subsong=subsong)


def song_to_json(
    song: Song,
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
    """Serialize ``song`` to a deterministic JSON string using :func:`song_to_dict`.

    All non-finite floats are normalized to ``null`` and serialized with ``allow_nan=False``
    so output is always strictly RFC 8259 compliant JSON.

    :param song: Loaded or constructed :class:`~pulseroll.song.Song`.
    :param indent: Indentation passed to :func:`json.dumps` (``None`` for compact single-line JSON).
    :param sort_keys: Sort dictionary keys alphabetically when ``True``.
    """
    if indent is not None and (isinstance(indent, bool) or not isinstance(indent, (int, str))):
        raise TypeError(f"Expected int, str, or None for indent, got {type(indent).__name__}.")
    sort_flag = validate_bool(sort_keys, name="sort_keys")
    payload = song_to_dict(
        song,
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
    return json.dumps(payload, indent=indent, sort_keys=sort_flag, ensure_ascii=False, allow_nan=False)
