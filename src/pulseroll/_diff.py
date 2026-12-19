"""Recursive structural diff engine for Song.diff()."""

from __future__ import annotations

import array
import math
import struct
from typing import TYPE_CHECKING, Any

from ._validation import validate_bool, validate_optional_int
from .pcm import SampleBuffer, Wavetable
from .types import Cell, Track, _norm_cell_effects
from .views import SongDifference

if TYPE_CHECKING:
    from .song import Song

__all__: list[str] = []

_SONG_DIFF_SKIP: frozenset[str] = frozenset({
    "subsongs",
    "current_subsong",
    "instruments",
    "wavetables",
    "samples",
    "load_warnings",
})

_SUBSONG_DIFF_SKIP: frozenset[str] = frozenset({
    "orders",
    "tracks",
    "shared_track_pool",
})


def _same_f32(a: float, b: float) -> bool:
    """Return True if two finite floats encode to the exact same IEEE 754 float32."""
    if not (math.isfinite(a) and math.isfinite(b)):
        return False
    try:
        return struct.pack("<f", a) == struct.pack("<f", b)
    except OverflowError:
        return False


class _DiffLimitReached(Exception):
    pass


class _MissingSentinel:
    __slots__ = ()

    def __repr__(self) -> str:
        return "<missing>"


_MISSING: Any = _MissingSentinel()


_CLASS_FIELD_CACHE: dict[type[object], tuple[tuple[str, ...], tuple[str, ...]]] = {}


def _class_slot_and_prop_names(cls: type[object]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    cached = _CLASS_FIELD_CACHE.get(cls)
    if cached is not None:
        return cached
    slot_names: list[str] = []
    seen_slots: set[str] = set()
    prop_names: list[str] = []
    seen_props: set[str] = set()
    for base in cls.__mro__:
        slots = getattr(base, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for name in slots:
            if not name.startswith("_") and name not in seen_slots:
                seen_slots.add(name)
                slot_names.append(name)
        for prop_name in getattr(base, "_DIFF_PROPERTIES", ()):
            if prop_name not in seen_props:
                seen_props.add(prop_name)
                prop_names.append(prop_name)
    result = (tuple(slot_names), tuple(prop_names))
    if len(_CLASS_FIELD_CACHE) < 256:
        _CLASS_FIELD_CACHE[cls] = result
    return result


def _public_fields(obj: Any, skip: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Extract public non-underscore attributes from both __dict__ and __slots__ objects."""
    fields: dict[str, Any] = {}
    obj_dict = getattr(obj, "__dict__", None)
    if obj_dict is not None:
        for name, val in obj_dict.items():
            if not name.startswith("_") and name not in skip:
                fields[name] = val
    slot_names, prop_names = _class_slot_and_prop_names(type(obj))
    for name in slot_names:
        if name not in skip and name not in fields and hasattr(obj, name):
            fields[name] = getattr(obj, name)
    for prop_name in prop_names:
        if prop_name not in skip and prop_name not in fields and hasattr(obj, prop_name):
            fields[prop_name] = getattr(obj, prop_name)
    return fields


class _DiffCollector:
    __slots__ = ("items", "limit", "buffers")

    def __init__(self, limit: int | None, buffers: bool) -> None:
        self.items: list[SongDifference] = []
        self.limit = limit
        self.buffers = buffers

    def add(self, section: str, index: tuple[int, ...], field: str, a: Any, b: Any) -> None:
        self.items.append(SongDifference(section, index, field, a, b))
        if self.limit is not None and len(self.items) >= self.limit:
            raise _DiffLimitReached

    def compare_fields(
        self,
        section: str,
        index: tuple[int, ...],
        a: dict[str, Any],
        b: dict[str, Any],
        *,
        prefix: str = "",
        float32_fields: frozenset[str] = frozenset(),
    ) -> None:
        for name in list(a) + [k for k in b if k not in a]:
            label = f"{prefix}.{name}" if prefix else name
            va = a.get(name, _MISSING)
            vb = b.get(name, _MISSING)
            if (
                name in float32_fields
                and isinstance(va, (int, float))
                and not isinstance(va, bool)
                and isinstance(vb, (int, float))
                and not isinstance(vb, bool)
                and _same_f32(float(va), float(vb))
            ):
                continue
            self.compare_value(section, index, label, va, vb)

    def _compare_buffer(self, section: str, index: tuple[int, ...], field: str, a: Any, b: Any) -> None:
        if len(a) != len(b):
            self.add(section, index, f"{field}.length", len(a), len(b))
        elif a != b:
            for idx, (x, y) in enumerate(zip(a, b)):
                if x != y:
                    self.add(section, index, f"{field}[{idx}]", x, y)
                    return

    def compare_value(self, section: str, index: tuple[int, ...], field: str, a: Any, b: Any) -> None:
        if a is b:
            return
        if a is _MISSING or b is _MISSING:
            self.add(section, index, field, a, b)
            return
        if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
            return
        if isinstance(a, SampleBuffer) and isinstance(b, SampleBuffer):
            prefix = "" if field == section else field
            sb_skip: frozenset[str] = getattr(a, "_DIFF_SKIP", frozenset())
            fa = _public_fields(a, sb_skip)
            fb = _public_fields(b, sb_skip)
            # Include property-backed width/declared_length if defined on subclasses
            if hasattr(a, "declared_length"):
                fa["declared_length"] = a.declared_length
            if hasattr(b, "declared_length"):
                fb["declared_length"] = b.declared_length
            self.compare_fields(section, index, fa, fb, prefix=prefix)
            if self.buffers:
                pa, pb = a._pending, b._pending
                if pa is not None and pb is not None and pa[1] is pb[1]:
                    if pa[0] != pb[0]:
                        self._compare_buffer(section, index, f"{field}.raw", pa[0], pb[0])
                else:
                    self._compare_buffer(section, index, f"{field}.data", a._decoded_view(), b._decoded_view())
            return
        if isinstance(a, Wavetable) and isinstance(b, Wavetable):
            prefix = "" if field == section else field
            wt_skip: frozenset[str] = getattr(a, "_DIFF_SKIP", frozenset())
            fa = _public_fields(a, wt_skip)
            fb = _public_fields(b, wt_skip)
            fa["width"] = a.width
            fb["width"] = b.width
            self.compare_fields(section, index, fa, fb, prefix=prefix)
            if self.buffers:
                wa, wb = a._pending, b._pending
                if wa is not None and wb is not None and wa[1] is wb[1] and wa[0] == wb[0]:
                    return
                self._compare_buffer(section, index, f"{field}.data", a._decoded_view(), b._decoded_view())
            return
        if isinstance(a, (array.array, bytes, bytearray, memoryview)) and isinstance(b, type(a)):
            is_audio_buf = field in ("data", "waveform", "pcm") or field.endswith((".data", ".waveform", ".pcm"))
            if self.buffers or not is_audio_buf:
                self._compare_buffer(section, index, field, a, b)
            return
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            if type(a) is not type(b) or len(a) != len(b):
                self.add(section, index, field, a, b)
                return
            if self.buffers and a == b:
                return
            for idx, (x, y) in enumerate(zip(a, b)):
                self.compare_value(section, index, f"{field}[{idx}]", x, y)
            return
        if isinstance(a, dict) and isinstance(b, dict):
            if self.buffers and a == b:
                return
            for key in list(a) + [k for k in b if k not in a]:
                self.compare_value(section, index, f"{field}[{key!r}]", a.get(key, _MISSING), b.get(key, _MISSING))
            return
        if type(a) is type(b) and hasattr(a, "subsongs") and hasattr(a, "FORMAT_NAME"):
            from .song import Song

            if isinstance(a, Song) and isinstance(b, Song):
                remaining = None if self.limit is None else max(1, self.limit - len(self.items))
                for nested in diff_songs(a, b, buffers=self.buffers, max_differences=remaining):
                    self.add(f"{field}.{nested.section}", nested.index, nested.field, nested.a, nested.b)
                return
        if type(a) is type(b) and not isinstance(a, (int, float, str, bool, type(None), type)):
            obj_skip: frozenset[str] = getattr(a, "_DIFF_SKIP", frozenset())
            obj_f32: frozenset[str] = getattr(a, "_FLOAT32_DIFF_FIELDS", frozenset())
            fa = _public_fields(a, obj_skip)
            fb = _public_fields(b, obj_skip)
            if fa or fb:
                self.compare_fields(section, index, fa, fb, prefix=field, float32_fields=obj_f32)
                return
        if a != b:
            self.add(section, index, field, a, b)

    def compare_tracks(self, track_index: tuple[int, ...], ta: Track, tb: Track) -> None:
        if ta is tb:
            return
        if (
            ta._cells is None
            and tb._cells is None
            and ta._n_rows == tb._n_rows
            and ta.name == tb.name
            and ta._sparse == tb._sparse
        ):
            return
        if ta.n_rows != tb.n_rows:
            self.add("track", track_index, "n_rows", ta.n_rows, tb.n_rows)
        if ta.name != tb.name:
            self.add("track", track_index, "name", ta.name, tb.name)
        rows_a = dict(ta.iter_nonempty())
        rows_b = dict(tb.iter_nonempty())
        for r in sorted(set(rows_a) | set(rows_b)):
            ca = rows_a.get(r)
            cb = rows_b.get(r)
            if ca == cb:
                continue
            cell_a = ca if ca is not None else Cell()
            cell_b = cb if cb is not None else Cell()
            cell_idx = track_index + (r,)
            if cell_a.note != cell_b.note:
                self.add("cell", cell_idx, "note", cell_a.note, cell_b.note)
            if cell_a.instrument != cell_b.instrument:
                self.add("cell", cell_idx, "instrument", cell_a.instrument, cell_b.instrument)
            if cell_a.volume != cell_b.volume:
                self.add("cell", cell_idx, "volume", cell_a.volume, cell_b.volume)
            eff_a = _norm_cell_effects(cell_a.effects)
            eff_b = _norm_cell_effects(cell_b.effects)
            if eff_a != eff_b:
                self.add("cell", cell_idx, "effects", eff_a, eff_b)

    def compare_item_list(self, section: str, list_a: list[Any], list_b: list[Any]) -> None:
        for idx in range(max(len(list_a), len(list_b))):
            if idx >= len(list_a) or idx >= len(list_b):
                self.add(section, (idx,), "present", idx < len(list_a), idx < len(list_b))
            else:
                ia, ib = list_a[idx], list_b[idx]
                if ia is ib:
                    continue
                if isinstance(ia, (SampleBuffer, Wavetable)) and type(ia) is type(ib):
                    self.compare_value(section, (idx,), section, ia, ib)
                elif type(ia) is type(ib):
                    item_skip: frozenset[str] = getattr(ia, "_DIFF_SKIP", frozenset())
                    item_f32: frozenset[str] = getattr(ia, "_FLOAT32_DIFF_FIELDS", frozenset())
                    fa = _public_fields(ia, item_skip)
                    fb = _public_fields(ib, item_skip)
                    if fa or fb:
                        self.compare_fields(section, (idx,), fa, fb, float32_fields=item_f32)
                    elif ia != ib:
                        self.add(section, (idx,), "value", ia, ib)
                elif ia != ib:
                    self.add(section, (idx,), "value", ia, ib)


def diff_songs(
    a: Song,
    b: Song,
    *,
    buffers: bool = True,
    max_differences: int | None = None,
) -> list[SongDifference]:
    """Compare two songs of the same format and return all structural differences."""
    if type(a) is not type(b):
        raise TypeError(f"Cannot diff songs of different formats: {type(a).__name__} vs {type(b).__name__}.")
    buffers_flag = validate_bool(buffers, name="buffers")
    limit = validate_optional_int(max_differences, min_value=1, name="max_differences")
    found = _DiffCollector(limit, buffers_flag)
    try:
        skip_song = _SONG_DIFF_SKIP | getattr(a, "_DIFF_SKIP", frozenset())
        f32_song: frozenset[str] = getattr(a, "_FLOAT32_DIFF_FIELDS", frozenset())
        found.compare_fields(
            "song",
            (),
            _public_fields(a, skip_song),
            _public_fields(b, skip_song),
            float32_fields=f32_song,
        )

        seen_shared_pairs: set[tuple[int, int]] = set()
        sub_skip = _SUBSONG_DIFF_SKIP | getattr(a, "_SUBSONG_DIFF_SKIP", frozenset())
        sub_f32_song: frozenset[str] = getattr(a, "_SUBSONG_FLOAT32_DIFF_FIELDS", frozenset())
        for s_idx in range(max(len(a.subsongs), len(b.subsongs))):
            if s_idx >= len(a.subsongs) or s_idx >= len(b.subsongs):
                found.add("subsong", (s_idx,), "present", s_idx < len(a.subsongs), s_idx < len(b.subsongs))
                continue
            sa, sb = a.subsongs[s_idx], b.subsongs[s_idx]
            f32_sub = sub_f32_song | getattr(sa, "_FLOAT32_DIFF_FIELDS", frozenset())
            found.compare_fields(
                "subsong",
                (s_idx,),
                _public_fields(sa, sub_skip),
                _public_fields(sb, sub_skip),
                float32_fields=f32_sub,
            )
            # Order matrices
            oa, ob = sa.orders, sb.orders
            if oa is not ob:
                if oa._n_channels != ob._n_channels:
                    found.add("subsong", (s_idx,), "n_channels", oa._n_channels, ob._n_channels)
                elif len(oa._rows) != len(ob._rows):
                    found.add("subsong", (s_idx,), "n_orders", len(oa._rows), len(ob._rows))
                elif oa._rows != ob._rows or oa._transposes != ob._transposes:
                    n_ch = oa._n_channels
                    rows_a = oa._rows
                    rows_b = ob._rows
                    tr_a = oa._transposes
                    tr_b = ob._transposes
                    for o in range(len(rows_a)):
                        ra = rows_a[o]
                        rb = rows_b[o]
                        tra = None if tr_a is None else tr_a[o]
                        trb = None if tr_b is None else tr_b[o]
                        for ch in range(n_ch):
                            va, vb = ra[ch], rb[ch]
                            if va != vb:
                                found.add("order", (s_idx, o, ch), "track_idx", va, vb)
                            ta_tr = 0 if tra is None else tra[ch]
                            tb_tr = 0 if trb is None else trb[ch]
                            if ta_tr != tb_tr:
                                found.add("order", (s_idx, o, ch), "transpose", ta_tr, tb_tr)

            # Tracks (avoiding duplicate visits for shared pools)
            if sa.shared_track_pool and sb.shared_track_pool:
                pool_pair = (id(sa.tracks[0]), id(sb.tracks[0]))
                if pool_pair not in seen_shared_pairs:
                    seen_shared_pairs.add(pool_pair)
                    pa, pb = sa.tracks[0], sb.tracks[0]
                    for tid in sorted(set(pa) | set(pb)):
                        if tid not in pa or tid not in pb:
                            tr = pb[tid] if tid in pb else pa[tid]
                            expected_rows = sb.n_rows if tid in pb else sa.n_rows
                            if tr.is_empty() and not tr.name and tr.n_rows == expected_rows:
                                continue
                            found.add("track", (tid,), "present", tid in pa, tid in pb)
                        else:
                            found.compare_tracks((tid,), pa[tid], pb[tid])
            else:
                for ch in range(min(len(sa.tracks), len(sb.tracks))):
                    ba, bb = sa.tracks[ch], sb.tracks[ch]
                    for tid in sorted(set(ba) | set(bb)):
                        if tid not in ba or tid not in bb:
                            tr = bb[tid] if tid in bb else ba[tid]
                            expected_rows = sb.n_rows if tid in bb else sa.n_rows
                            if tr.is_empty() and not tr.name and tr.n_rows == expected_rows:
                                continue
                            found.add("track", (s_idx, ch, tid), "present", tid in ba, tid in bb)
                        else:
                            found.compare_tracks((s_idx, ch, tid), ba[tid], bb[tid])

        found.compare_item_list("instrument", a.instruments, b.instruments)
        found.compare_item_list("wavetable", a.wavetables, b.wavetables)
        found.compare_item_list("sample", a.samples, b.samples)
    except _DiffLimitReached:
        pass
    return found.items
