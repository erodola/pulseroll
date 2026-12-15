"""Lightweight zero-dependency read-only inspection CLI for pulseroll."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .song import Song
    from .types import Subsong

__all__ = ["build_parser", "main"]


class _LazyVersionAction(argparse.Action):
    """Print pulseroll version on demand without importing the package for --help."""

    def __init__(
        self,
        option_strings: Sequence[str],
        dest: str = argparse.SUPPRESS,
        default: Any = argparse.SUPPRESS,
        help: str = "show program's version number and exit",
    ) -> None:
        super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0, help=help)

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        from . import __version__

        print(f"pulseroll {__version__}")
        parser.exit(0)


def _json_safe(val: Any) -> Any:
    """Convert arbitrary diff/probe metadata values into strictly JSON-safe primitives."""
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, (bytes, bytearray, memoryview)):
        return f"<{len(val)} bytes>"
    if isinstance(val, (list, tuple)):
        return [_json_safe(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _json_safe(v) for k, v in val.items()}
    return repr(val)


def _dump_json(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False)


def _format_duration(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds < 0.0:
        return "0:00.00"
    total_ms = round(seconds * 1000.0)
    mins, rem_ms = divmod(total_ms, 60_000)
    secs = rem_ms / 1000.0
    return f"{mins}:{secs:05.2f}"


def _collect_song_chips(song: Song) -> list[str]:
    chips: list[str] = []
    seen: set[str] = set()
    for s_idx, sub in enumerate(song.subsongs):
        for ch in range(sub.n_channels):
            chip = song._channel_chip(s_idx, ch)
            if chip and chip not in seen:
                seen.add(chip)
                chips.append(chip)
    second_chip = getattr(song, "second_chip", None)
    if second_chip is not None and hasattr(second_chip, "_channel_chip") and hasattr(second_chip, "n_channels"):
        for ch in range(second_chip.n_channels):
            chip2 = second_chip._channel_chip(0, ch)
            if chip2 and chip2 not in seen:
                seen.add(chip2)
                chips.append(chip2)
    return chips


def _expand_probe_targets(paths: Sequence[str], *, recursive: bool) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    missing: list[str] = []
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            missing.append(raw)
            continue
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            if recursive:
                for root, dirnames, filenames in os.walk(p):
                    dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                    for fname in sorted(filenames):
                        if not fname.startswith("."):
                            files.append(Path(root) / fname)
            else:
                for entry in sorted(p.iterdir(), key=lambda x: x.name):
                    if entry.is_file() and not entry.name.startswith("."):
                        files.append(entry)
        else:
            missing.append(raw)
    return files, missing


def _cmd_probe(args: argparse.Namespace) -> int:
    from .probe import probe_file

    files, missing = _expand_probe_targets(args.paths, recursive=args.recursive)
    if missing:
        for raw in missing:
            print(f"pulseroll: error: path not found: {raw}", file=sys.stderr)
        return 2

    records: list[dict[str, Any]] = []
    any_unmatched = False
    for path in files:
        res = probe_file(path)
        if not res.supported or res.errors:
            any_unmatched = True
        records.append(
            {
                "path": str(path),
                "detected_format": res.detected_format,
                "supported": res.supported,
                "loader": res.loader,
                "warnings": list(res.warnings),
                "errors": list(res.errors),
                "metadata": _json_safe(res.metadata),
            }
        )

    if args.json:
        print(_dump_json(records))
    else:
        if not records:
            print("No files found.")
            return 0
        rows: list[tuple[str, str, str, str]] = []
        for rec in records:
            fmt = rec["detected_format"] or "-"
            status = "ok" if (rec["supported"] and not rec["errors"]) else ("error" if rec["errors"] else "unsupported")
            meta = rec["metadata"]
            details_parts: list[str] = []
            if isinstance(meta, dict):
                if meta.get("title"):
                    details_parts.append(str(meta["title"]))
                if meta.get("system"):
                    details_parts.append(str(meta["system"]))
                elif meta.get("chips"):
                    chips_val = meta["chips"]
                    if isinstance(chips_val, list):
                        details_parts.append(",".join(str(c) for c in chips_val))
            if rec["errors"]:
                details_parts.append(f"errors: {'; '.join(rec['errors'])}")
            elif rec["warnings"]:
                details_parts.append(f"warnings: {len(rec['warnings'])}")
            rows.append((rec["path"], fmt, status, " | ".join(details_parts)))

        w_path = max(len("PATH"), *(len(r[0]) for r in rows))
        w_fmt = max(len("FORMAT"), *(len(r[1]) for r in rows))
        w_status = max(len("STATUS"), *(len(r[2]) for r in rows))
        print(f"{'PATH':<{w_path}}  {'FORMAT':<{w_fmt}}  {'STATUS':<{w_status}}  DETAILS")
        for p_col, f_col, s_col, d_col in rows:
            print(f"{p_col:<{w_path}}  {f_col:<{w_fmt}}  {s_col:<{w_status}}  {d_col}")

    return 1 if any_unmatched else 0


def _cmd_info(args: argparse.Namespace) -> int:
    from .loader import load_song

    song = load_song(args.path)
    view = song.view()
    chips = _collect_song_chips(song)
    second_chip = getattr(song, "second_chip", None)

    subsongs_data = [
        {
            "index": sv.index,
            "name": sv.name,
            "n_channels": sv.n_channels,
            "n_orders": sv.n_orders,
            "n_rows": sv.n_rows,
            "tick_hz": sv.tick_hz,
            "speeds": list(sv.speeds),
            "effect_columns": list(sv.effect_columns),
            "restart_order": sv.restart_order,
        }
        for sv in view.subsongs
    ]

    payload: dict[str, Any] = {
        "path": str(args.path),
        "format": view.format,
        "title": view.title,
        "author": view.author,
        "system": view.system,
        "tracker": view.tracker,
        "chips": chips,
        "n_subsongs": view.n_subsongs,
        "n_channels": view.n_channels,
        "has_second_chip": second_chip is not None,
        "n_instruments": view.n_instruments,
        "n_used_instruments": view.n_used_instruments,
        "n_wavetables": view.n_wavetables,
        "n_samples": view.n_samples,
        "load_warnings": list(song.load_warnings),
        "subsongs": subsongs_data,
    }

    if args.json:
        print(_dump_json(payload))
        return 0

    print(f"Format:      {view.format}")
    if view.title:
        print(f"Title:       {view.title}")
    if view.author:
        print(f"Author:      {view.author}")
    if view.system:
        print(f"System:      {view.system}")
    if view.tracker:
        print(f"Tracker:     {view.tracker}")
    if chips:
        print(f"Chips:       {', '.join(chips)}")
    print(f"Channels:    {view.n_channels}" + (" (+second chip)" if second_chip is not None else ""))
    print(f"Subsongs:    {view.n_subsongs}")
    print(f"Instruments: {view.n_instruments} ({view.n_used_instruments} used)")
    print(f"Wavetables:  {view.n_wavetables}")
    print(f"Samples:     {view.n_samples}")
    for sv in view.subsongs:
        label = f" ({sv.name})" if sv.name else ""
        print(
            f"  Subsong {sv.index}{label}: {sv.n_orders} orders, {sv.n_rows} rows, "
            f"{sv.n_channels} ch, {sv.tick_hz:g} Hz, speeds={list(sv.speeds)}"
        )
    if song.load_warnings:
        print(f"Warnings ({len(song.load_warnings)}):")
        for w in song.load_warnings:
            print(f"  - {w}")
    return 0


def _cmd_timing(args: argparse.Namespace) -> int:
    from .analysis import discover_subsongs, find_unreachable_orders, get_loop_info
    from .loader import load_song

    song = load_song(args.path)
    if args.subsong is not None:
        sub_idx, _ = song._resolve_subsong(args.subsong)
        indices = [sub_idx]
    else:
        indices = list(range(song.n_subsongs))

    subsongs_out: list[dict[str, Any]] = []
    for idx in indices:
        sub = song.subsongs[idx]
        info = get_loop_info(song, subsong=idx, max_steps=args.max_steps)
        unreachable = find_unreachable_orders(song, subsong=idx, max_steps=args.max_steps)
        entry: dict[str, Any] = {
            "subsong": idx,
            "name": sub.name,
            "tick_hz": sub.tick_hz,
            "speeds": list(sub.speeds),
            "n_orders": sub.n_orders,
            "loops": info.loops,
            "intro_seconds": info.intro_seconds,
            "loop_seconds": info.loop_seconds,
            "total_seconds": info.total_seconds,
            "loop_target": list(info.loop_target) if info.loop_target is not None else None,
            "termination_reason": info.termination_reason,
            "visited_rows": info.visited_rows,
            "visited_orders": list(info.visited_orders),
            "intro_ticks": info.intro_ticks,
            "loop_ticks": info.loop_ticks,
            "total_ticks": info.total_ticks,
            "unreachable_orders": [
                {
                    "start_order": span.start_order,
                    "end_order": span.end_order,
                    "orders": list(span.orders),
                    "has_notes": span.has_notes,
                }
                for span in unreachable
            ],
        }
        if args.discover:
            discovered = discover_subsongs(song, subsong=idx, max_steps=args.max_steps)
            entry["discovered_subsongs"] = [
                {
                    "start_order": d.start_order,
                    "orders": list(d.orders),
                    "is_declared": d.is_declared,
                    "has_notes": d.has_notes,
                    "duration_seconds": d.duration_seconds,
                    "loops": d.loop_info.loops,
                }
                for d in discovered
            ]
        subsongs_out.append(entry)

    if args.json:
        print(_dump_json({"path": str(args.path), "format": song.FORMAT_NAME, "subsongs": subsongs_out}))
        return 0

    for entry in subsongs_out:
        label = f" ({entry['name']})" if entry["name"] else ""
        print(f"Subsong {entry['subsong']}{label}:")
        print(f"  Tick Hz:      {entry['tick_hz']:g} Hz | Speeds: {entry['speeds']}")
        print(
            f"  Duration:     {_format_duration(entry['total_seconds'])} ({entry['total_seconds']:.3f}s) "
            f"[intro={entry['intro_seconds']:.3f}s, loop={entry['loop_seconds']:.3f}s]"
        )
        loop_desc = (
            f"yes -> order {entry['loop_target'][0]} row {entry['loop_target'][1]}"
            if entry["loops"] and entry["loop_target"] is not None
            else "no"
        )
        print(f"  Loops:        {loop_desc} ({entry['termination_reason']})")
        print(f"  Reachable:    {len(entry['visited_orders'])}/{entry['n_orders']} orders ({entry['visited_rows']} rows)")
        if entry["unreachable_orders"]:
            spans = ", ".join(
                f"{s['start_order']}..{s['end_order']}" + (" (notes)" if s["has_notes"] else "")
                for s in entry["unreachable_orders"]
            )
            print(f"  Unreachable:  {spans}")
        if args.discover and "discovered_subsongs" in entry:
            hidden = [d for d in entry["discovered_subsongs"] if not d["is_declared"]]
            print(f"  Discovered:   {len(entry['discovered_subsongs'])} total ({len(hidden)} hidden)")
    return 0


def _cmd_instruments(args: argparse.Namespace) -> int:
    from .loader import load_song
    from .pcm import SampleBuffer, Wavetable

    song = load_song(args.path)
    scope: Literal["order", "reachable", "all"] = args.scope

    used_set: set[int] = set()
    if args.subsong is not None:
        sub_idx, _ = song._resolve_subsong(args.subsong)
        used_set.update(song.get_used_instruments(scope=scope, order="sorted", subsong=sub_idx))
    else:
        for idx in range(song.n_subsongs):
            used_set.update(song.get_used_instruments(scope=scope, order="sorted", subsong=idx))

    inst_entries: list[dict[str, Any]] = []
    for idx, inst in enumerate(song.instruments):
        inst_name = str(getattr(inst, "name", "") or "")
        inst_type = type(inst).__name__
        inst_kind = getattr(inst, "inst_type", getattr(inst, "mode", None))
        entry: dict[str, Any] = {
            "index": idx,
            "name": inst_name,
            "type": inst_type,
            "used": idx in used_set,
        }
        if inst_kind is not None:
            entry["kind"] = _json_safe(inst_kind)
        inst_entries.append(entry)

    wt_entries: list[dict[str, Any]] = []
    for idx, wt in enumerate(song.wavetables):
        if isinstance(wt, Wavetable):
            wt_entries.append(
                {
                    "index": idx,
                    "type": type(wt).__name__,
                    "width": wt.width,
                    "max_val": wt.max_val,
                    "is_decoded": wt.is_decoded,
                }
            )
        else:
            wt_entries.append({"index": idx, "type": type(wt).__name__})

    smp_entries: list[dict[str, Any]] = []
    for idx, smp in enumerate(song.samples):
        if isinstance(smp, SampleBuffer):
            raw_len = (
                len(smp._pending[0])
                if smp._pending is not None
                else (len(smp._data) * smp._data.itemsize if smp._data is not None else 0)
            )
            smp_entries.append(
                {
                    "index": idx,
                    "name": smp.name,
                    "type": type(smp).__name__,
                    "depth": smp.depth,
                    "sample_rate": smp.sample_rate,
                    "raw_byte_length": raw_len,
                    "is_decoded": smp.is_decoded,
                }
            )
        else:
            raw_data = getattr(smp, "data", b"")
            smp_entries.append(
                {
                    "index": idx,
                    "name": str(getattr(smp, "name", "") or ""),
                    "type": type(smp).__name__,
                    "byte_length": len(raw_data) if hasattr(raw_data, "__len__") else None,
                }
            )

    if args.json:
        print(
            _dump_json(
                {
                    "path": str(args.path),
                    "format": song.FORMAT_NAME,
                    "scope": scope,
                    "used_instruments": sorted(used_set),
                    "instruments": inst_entries,
                    "wavetables": wt_entries,
                    "samples": smp_entries,
                }
            )
        )
        return 0

    print(f"Instruments ({len(inst_entries)}, {len(used_set)} used [{scope}]):")
    if not inst_entries:
        print("  (none)")
    else:
        for e in inst_entries:
            flag = "*" if e["used"] else " "
            kind_str = f" [{e['kind']}]" if "kind" in e else ""
            name_str = f" {e['name']!r}" if e["name"] else ""
            print(f"  {flag} {e['index']:02X}  {e['type']}{kind_str}{name_str}")

    if wt_entries:
        print(f"Wavetables ({len(wt_entries)}):")
        for e in wt_entries:
            width = e.get("width", "?")
            max_v = e.get("max_val", "?")
            print(f"    {e['index']:02X}  {e['type']} (width={width}, max={max_v})")

    if smp_entries:
        print(f"Samples ({len(smp_entries)}):")
        for e in smp_entries:
            name_str = f" {e['name']!r}" if e.get("name") else ""
            if "depth" in e:
                print(
                    f"    {e['index']:02X}  {e['type']} "
                    f"({e['depth']}-bit, {e['sample_rate']} Hz, {e['raw_byte_length']} B){name_str}"
                )
            else:
                blen = e.get("byte_length")
                len_str = f" ({blen} B)" if blen is not None else ""
                print(f"    {e['index']:02X}  {e['type']}{len_str}{name_str}")
    return 0


def _render_filtered_tracks(
    song: Song,
    sub_idx: int,
    sub: Subsong,
    *,
    order: int | None,
    channel: int | None,
    include_headers: bool,
) -> str:
    from .types import _EMPTY_CELL

    eff_orders = song._effective_n_orders(sub)
    if order is not None:
        if eff_orders == 0 or order < 0 or order >= eff_orders:
            raise ValueError(f"order {order} out of range (subsong has {eff_orders} orders).")
        order_indices = [order]
    else:
        order_indices = list(range(eff_orders))

    if channel is not None:
        if channel < 0 or channel >= sub.n_channels:
            raise ValueError(f"channel {channel} out of range 0..{sub.n_channels - 1}.")
        channels = [channel]
    else:
        channels = list(range(sub.n_channels))

    fmt_cell = song._format_cell_ascii
    empty_str = fmt_cell(_EMPTY_CELL)
    empty_len = len(empty_str)
    lines: list[str] = []

    if include_headers:
        title_part = f" - {song.title}" if song.title else ""
        sub_part = f" [{sub_idx}: {sub.name}]" if sub.name else f" [subsong {sub_idx}]"
        lines.append(f"{song.FORMAT_NAME.upper()}{title_part}{sub_part}")
        ch_desc = f"ch {channel}" if channel is not None else f"0..{sub.n_channels - 1}"
        lines.append(
            f"Channels: {ch_desc} | Orders: {len(order_indices)}/{eff_orders} | "
            f"Tick Hz: {sub.tick_hz:g} | Speeds: {sub.speeds}"
        )

    tracks_banks = sub.tracks
    for o in order_indices:
        row_tids = [song._channel_order_track(sub, o, ch) for ch in channels]
        tracks_spec = " ".join("--" if tid is None else f"{tid:02X}" for tid in row_tids)
        lines.append(f"=== Order {o:02X} [{tracks_spec}] ===")
        if all(tid is None for tid in row_tids):
            continue
        row_tracks = [
            None if row_tids[i] is None else tracks_banks[channels[i]].get(row_tids[i])  # type: ignore[arg-type]
            for i in range(len(channels))
        ]
        n_rows = max((tr.n_rows for tr in row_tracks if tr is not None), default=sub.n_rows)
        ch_info = [
            (
                0 if tr is None else tr.n_rows,
                None if tr is None else tr._cells,
                None if tr is None else tr._sparse,
            )
            for tr in row_tracks
        ]
        rendered_rows: list[list[str]] = []
        col_widths = [empty_len] * len(channels)
        for r in range(n_rows):
            cols: list[str] = []
            for i in range(len(channels)):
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
                if len(text) > col_widths[i]:
                    col_widths[i] = len(text)
            rendered_rows.append(cols)
        for r, cols in enumerate(rendered_rows):
            padded = [cols[i].ljust(col_widths[i]) for i in range(len(channels))]
            lines.append(f"{r:02X} | " + " | ".join(padded))
    return "\n".join(lines) + "\n"


def _cmd_tracks(args: argparse.Namespace) -> int:
    from .loader import load_song

    song = load_song(args.path)
    sub_idx, sub = song._resolve_subsong(args.subsong)
    include_headers = not args.no_headers
    if args.order is None and args.channel is None:
        text = song.to_ascii(
            order_only=not args.all_tracks,
            include_headers=include_headers,
            subsong=sub_idx,
        )
    else:
        if args.all_tracks:
            raise ValueError("--all-tracks cannot be combined with --order or --channel.")
        text = _render_filtered_tracks(
            song,
            sub_idx,
            sub,
            order=args.order,
            channel=args.channel,
            include_headers=include_headers,
        )
    sys.stdout.write(text)
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    from .loader import load_song

    song_a = load_song(args.a_path)
    song_b = load_song(args.b_path)
    diffs = song_a.diff(
        song_b,
        buffers=not args.no_buffers,
        max_differences=args.max_differences,
    )

    if args.json:
        payload = {
            "a": str(args.a_path),
            "b": str(args.b_path),
            "identical": len(diffs) == 0,
            "count": len(diffs),
            "differences": [
                {
                    "section": d.section,
                    "index": list(d.index),
                    "field": d.field,
                    "a": _json_safe(d.a),
                    "b": _json_safe(d.b),
                }
                for d in diffs
            ],
        }
        print(_dump_json(payload))
    else:
        if not diffs:
            print("No differences.")
        else:
            for d in diffs:
                idx_part = f"[{','.join(str(i) for i in d.index)}]" if d.index else ""
                print(f"{d.section}{idx_part}.{d.field}: {d.a!r} -> {d.b!r}")

    return 1 if diffs else 0


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level :class:`argparse.ArgumentParser` for the ``pulseroll`` CLI."""
    parser = argparse.ArgumentParser(
        prog="pulseroll",
        description="Read-only inspection CLI for structured chip-tracker modules.",
    )
    parser.add_argument("--version", action=_LazyVersionAction)
    subparsers = parser.add_subparsers(dest="command", required=True)

    # probe
    p_probe = subparsers.add_parser(
        "probe",
        help="Fast bounded format/chip/header probe across files or directories.",
    )
    p_probe.add_argument("paths", nargs="+", help="One or more module files or directories.")
    p_probe.add_argument("-r", "--recursive", action="store_true", help="Recursively walk directories.")
    p_probe.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_probe.set_defaults(_handler=_cmd_probe)

    # info
    p_info = subparsers.add_parser(
        "info",
        help="Display full song metadata, chips, subsongs, instruments, and load warnings.",
    )
    p_info.add_argument("path", help="Module file path.")
    p_info.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_info.set_defaults(_handler=_cmd_info)

    # timing
    p_timing = subparsers.add_parser(
        "timing",
        help="Compute exact per-subsong duration, tick rate, loop point, and reachability.",
    )
    p_timing.add_argument("path", help="Module file path.")
    p_timing.add_argument("--subsong", type=int, default=None, help="0-based subsong index (default: all).")
    p_timing.add_argument("--max-steps", type=int, default=250_000, help="Maximum simulated rows safety bound.")
    p_timing.add_argument("--discover", action="store_true", help="Also discover hidden unreachable subsongs.")
    p_timing.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_timing.set_defaults(_handler=_cmd_timing)

    # instruments
    p_inst = subparsers.add_parser(
        "instruments",
        help="List instruments, wavetables, and samples with usage summary.",
    )
    p_inst.add_argument("path", help="Module file path.")
    p_inst.add_argument("--subsong", type=int, default=None, help="0-based subsong index (default: all).")
    p_inst.add_argument(
        "--scope",
        choices=("order", "reachable", "all"),
        default="order",
        help="Scope used to mark instruments as used (default: order).",
    )
    p_inst.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_inst.set_defaults(_handler=_cmd_instruments)

    # tracks
    p_tracks = subparsers.add_parser(
        "tracks",
        help="Render pattern/track rows as readable tracker ASCII.",
    )
    p_tracks.add_argument("path", help="Module file path.")
    p_tracks.add_argument("--subsong", type=int, default=None, help="0-based subsong index (default: current).")
    p_tracks.add_argument("--order", type=int, default=None, help="Filter to a single 0-based order index.")
    p_tracks.add_argument("--channel", type=int, default=None, help="Filter to a single 0-based channel index.")
    p_tracks.add_argument("--all-tracks", action="store_true", help="Dump all unique tracks instead of order sequence.")
    p_tracks.add_argument("--no-headers", action="store_true", help="Omit song/subsong summary header lines.")
    p_tracks.set_defaults(_handler=_cmd_tracks)

    # diff
    p_diff = subparsers.add_parser(
        "diff",
        help="Compare two tracker modules structurally (exit 0 identical, 1 different, 2 error).",
    )
    p_diff.add_argument("a_path", help="First module file path.")
    p_diff.add_argument("b_path", help="Second module file path.")
    p_diff.add_argument("--no-buffers", action="store_true", help="Skip comparing raw PCM/wavetable sample buffers.")
    p_diff.add_argument(
        "--max-differences",
        type=int,
        default=None,
        help="Stop after reporting at most N structural differences.",
    )
    p_diff.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_diff.set_defaults(_handler=_cmd_diff)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for ``python -m pulseroll`` and the ``pulseroll`` console script."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (1 if code else 0)

    from .errors import PulserollError

    handler = args._handler
    try:
        return int(handler(args))
    except BrokenPipeError:
        return 0
    except (PulserollError, OSError, ValueError, TypeError, RuntimeError) as exc:
        print(f"pulseroll: error: {exc}", file=sys.stderr)
        return 2
