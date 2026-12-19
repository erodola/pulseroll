"""Lightweight zero-dependency read-only inspection CLI for pulseroll."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .analysis import DiscoveredSubsong, LoopInfo, UnreachableOrderSpan
    from .song import Song

__all__ = ["build_parser", "main"]


class _LazyVersionAction(argparse.Action):
    """Print pulseroll version on demand without importing format codecs for --help."""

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


_JSON_CTRL_ESCAPE_RE = re.compile(r"[\x7f-\x9f]")


def _dump_json(obj: Any) -> str:
    raw = json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False)
    return _JSON_CTRL_ESCAPE_RE.sub(lambda m: f"\\u{ord(m.group(0)):04x}", raw)


def _format_duration(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds < 0.0:
        return "0:00.00"
    total_ms = round(seconds * 1000.0)
    mins, rem_ms = divmod(total_ms, 60_000)
    secs = rem_ms / 1000.0
    return f"{mins}:{secs:05.2f}"


def _is_regular_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _expand_probe_targets(
    paths: Sequence[str], *, recursive: bool
) -> tuple[list[tuple[Path, bool]], list[str]]:
    """Expand CLI paths into ``(file_path, from_directory)`` pairs.

    Explicitly passed non-directory paths that exist (including regular files,
    character devices such as ``/dev/null``, and FIFOs/process substitutions)
    are probed directly; directory scans skip hidden files, broken symlinks,
    and non-regular files (such as stray FIFOs or sockets).
    """
    files: list[tuple[Path, bool]] = []
    missing: list[str] = []
    for raw in paths:
        p = Path(raw)
        try:
            exists = p.exists()
        except OSError:
            exists = False
        if not exists:
            missing.append(raw)
            continue
        if p.is_dir():
            if recursive:
                for root, dirnames, filenames in os.walk(p):
                    dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                    root_path = Path(root)
                    for fname in sorted(filenames):
                        if fname.startswith("."):
                            continue
                        candidate = root_path / fname
                        if _is_regular_file(candidate):
                            files.append((candidate, True))
            else:
                for entry in sorted(p.iterdir(), key=lambda x: x.name):
                    if not entry.name.startswith(".") and _is_regular_file(entry):
                        files.append((entry, True))
        else:
            files.append((p, False))
    return files, missing


def _cmd_probe(args: argparse.Namespace) -> int:
    from .probe import probe_file

    files, missing = _expand_probe_targets(args.paths, recursive=args.recursive)
    if missing:
        from ._validation import sanitize_terminal_text

        for raw in missing:
            print(f"pulseroll: error: path not found: {sanitize_terminal_text(raw)}", file=sys.stderr)
        return 2

    records: list[dict[str, Any]] = []
    any_unmatched = False
    for path, from_dir in files:
        try:
            res = probe_file(path)
        except OSError as exc:
            if not from_dir:
                raise
            any_unmatched = True
            records.append(
                {
                    "path": str(path),
                    "detected_format": None,
                    "supported": False,
                    "loader": None,
                    "warnings": [],
                    "errors": [str(exc)],
                    "metadata": {},
                }
            )
            continue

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
        from ._validation import sanitize_terminal_text

        rows: list[tuple[str, str, str, str]] = []
        for rec in records:
            fmt = sanitize_terminal_text(str(rec["detected_format"] or "-"))
            status = "ok" if (rec["supported"] and not rec["errors"]) else ("error" if rec["errors"] else "unsupported")
            meta = rec["metadata"]
            details_parts: list[str] = []
            if isinstance(meta, dict):
                if meta.get("title"):
                    details_parts.append(sanitize_terminal_text(str(meta["title"])))
                if meta.get("system"):
                    details_parts.append(sanitize_terminal_text(str(meta["system"])))
                elif meta.get("chips"):
                    chips_val = meta["chips"]
                    if isinstance(chips_val, list):
                        details_parts.append(",".join(sanitize_terminal_text(str(c)) for c in chips_val))
            if rec["errors"]:
                details_parts.append(
                    f"errors: {'; '.join(sanitize_terminal_text(str(e)) for e in rec['errors'])}"
                )
            elif rec["warnings"]:
                details_parts.append(f"warnings: {len(rec['warnings'])}")
            rows.append((sanitize_terminal_text(str(rec["path"])), fmt, status, " | ".join(details_parts)))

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
    selected_sub: int | None = None
    if args.subsong is not None:
        selected_sub, _ = song._resolve_subsong(args.subsong)
        song.select_subsong(selected_sub)
    view = song.view()
    chips = song._song_chips()
    has_aux = song._auxiliary_song() is not None

    is_lsdj_sav = song.FORMAT_NAME == "lsdj" and getattr(song, "container_format", None) == "sav"
    bank_info = song.bank_info() if is_lsdj_sav else None  # type: ignore[attr-defined]
    slot_by_sub: dict[int, Any] = {}
    if bank_info is not None:
        for proj_slot_idx, proj_slot in enumerate(bank_info.projects):
            slot_by_sub[proj_slot_idx + 1] = proj_slot

    subsongs_to_emit = (
        [sv for sv in view.subsongs if sv.index == selected_sub]
        if selected_sub is not None
        else list(view.subsongs)
    )
    subsongs_data: list[dict[str, Any]] = []
    for sv in subsongs_to_emit:
        entry: dict[str, Any] = {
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
        if is_lsdj_sav:
            if sv.index == 0:
                entry["role"] = "working_ram"
            elif sv.index in slot_by_sub:
                ps = slot_by_sub[sv.index]
                entry["role"] = "archived_project"
                entry["slot"] = ps.slot
                entry["project_version"] = ps.version
                entry["format_version"] = ps.format_version
                entry["block_count"] = ps.block_count
        subsongs_data.append(entry)

    if selected_sub is not None:
        n_used_inst = len(song.get_used_instruments(scope="order", order="sorted", subsong=selected_sub))
    elif is_lsdj_sav:
        # Each LSDJ .sav project owns an independent 64-slot instrument bank; match `instruments` (subsong 0).
        n_used_inst = len(song.get_used_instruments(scope="order", order="sorted", subsong=song.current_subsong))
    else:
        n_used_inst = view.n_used_instruments
    display_title = (
        song.subsongs[selected_sub].name
        if (is_lsdj_sav and selected_sub is not None)
        else view.title
    )
    payload: dict[str, Any] = {
        "path": str(args.path),
        "format": view.format,
        "title": display_title,
        "author": view.author,
        "system": view.system,
        "tracker": view.tracker,
        "chips": chips,
        "n_subsongs": view.n_subsongs,
        "n_channels": view.n_channels,
        "has_second_chip": has_aux,
        "n_instruments": view.n_instruments,
        "n_used_instruments": n_used_inst,
        "n_wavetables": view.n_wavetables,
        "n_samples": view.n_samples,
        "load_warnings": list(song.load_warnings),
        "subsongs": subsongs_data,
    }
    if bank_info is not None:
        payload["bank"] = {
            "total_blocks": bank_info.total_blocks,
            "used_blocks": bank_info.used_blocks,
            "free_blocks": bank_info.free_blocks,
            "active_project": bank_info.active_project,
            "project_count": bank_info.project_count,
            "free_slots": bank_info.free_slots,
            "projects": [
                {
                    "slot": p.slot,
                    "name": p.name,
                    "version": p.version,
                    "block_count": p.block_count,
                    "format_version": p.format_version,
                }
                for p in bank_info.projects
            ],
        }

    if args.json:
        print(_dump_json(payload))
        return 0

    from ._validation import sanitize_terminal_text

    safe_title = sanitize_terminal_text(display_title)
    safe_author = sanitize_terminal_text(view.author)
    safe_system = sanitize_terminal_text(view.system)
    safe_tracker = sanitize_terminal_text(view.tracker)
    safe_chips = [sanitize_terminal_text(c) for c in chips]

    print(f"Format:      {sanitize_terminal_text(view.format)}")
    if display_title:
        print(f"Title:       {safe_title}")
    if view.author:
        print(f"Author:      {safe_author}")
    if view.system:
        print(f"System:      {safe_system}")
    if view.tracker:
        print(f"Tracker:     {safe_tracker}")
    if safe_chips:
        print(f"Chips:       {', '.join(safe_chips)}")
    print(f"Channels:    {view.n_channels}" + (" (+second chip)" if has_aux else ""))
    print(f"Subsongs:    {view.n_subsongs}")
    if bank_info is not None:
        act_str = (
            f", active slot {bank_info.active_project:02d}"
            if bank_info.active_project is not None
            else ""
        )
        print(
            f"SRAM Bank:   {bank_info.used_blocks}/{bank_info.total_blocks} blocks "
            f"({bank_info.free_blocks} free), {bank_info.project_count}/32 slots{act_str}"
        )
    print(f"Instruments: {view.n_instruments} ({n_used_inst} used)")
    print(f"Wavetables:  {view.n_wavetables}")
    print(f"Samples:     {view.n_samples}")
    for sv in subsongs_to_emit:
        safe_sv_name = sanitize_terminal_text(sv.name)
        if is_lsdj_sav and sv.index == 0:
            label = f" (working RAM: {safe_sv_name})" if safe_sv_name else " (working RAM)"
        elif is_lsdj_sav and sv.index in slot_by_sub:
            ps = slot_by_sub[sv.index]
            name_part = f", {safe_sv_name}" if safe_sv_name else ""
            label = f" (slot {ps.slot:02d}{name_part}, v{ps.version}, fmt v{ps.format_version}, {ps.block_count} blk)"
        else:
            label = f" ({safe_sv_name})" if safe_sv_name else ""
        print(
            f"  Subsong {sv.index}{label}: {sv.n_orders} orders, {sv.n_rows} rows, "
            f"{sv.n_channels} ch, {sv.tick_hz:g} Hz, speeds={list(sv.speeds)}"
        )
    if song.load_warnings:
        print(f"Warnings ({len(song.load_warnings)}):")
        for w in song.load_warnings:
            print(f"  - {sanitize_terminal_text(w)}")
    return 0


def _cmd_timing(args: argparse.Namespace) -> int:
    from .analysis import (
        _build_shared_matrix_peer_map,
        _unreachable_spans_from_reachable,
        discover_subsongs,
        find_unreachable_orders,
        get_loop_info,
    )
    from .loader import load_song

    song = load_song(args.path)
    if args.subsong is not None:
        sub_idx, _ = song._resolve_subsong(args.subsong)
        indices = [sub_idx]
    else:
        indices = list(range(song.n_subsongs))

    # Compute timing once per subsong and reachability/discovery once per distinct OrderMatrix (O(M)).
    loop_infos: dict[int, LoopInfo] = {}
    discovered_by_oid: dict[int, list[DiscoveredSubsong]] = {}
    if args.discover:
        discovered_all = discover_subsongs(song, subsong=args.subsong, max_steps=args.max_steps)
        for d in discovered_all:
            oid = id(song.subsongs[d.subsong].orders)
            discovered_by_oid.setdefault(oid, []).append(d)
            if d.is_declared:
                loop_infos[d.subsong] = d.loop_info

    for idx in indices:
        if idx not in loop_infos:
            loop_infos[idx] = get_loop_info(song, subsong=idx, max_steps=args.max_steps)

    peer_map = _build_shared_matrix_peer_map(song)
    content_cache: dict[tuple[int, int], tuple[bool, bool]] = {}
    unreachable_by_oid: dict[int, list[UnreachableOrderSpan]] = {}
    for idx in indices:
        oid = id(song.subsongs[idx].orders)
        if oid in unreachable_by_oid:
            continue
        peers = peer_map[oid]
        if all(p in loop_infos for p in peers):
            reachable: set[int] = set()
            jump_slots: set[int] = set()
            for p in peers:
                reachable.update(loop_infos[p].visited_orders)
                jump_slots.update(song._order_jump_slots(p))
            unreachable_by_oid[oid] = _unreachable_spans_from_reachable(
                song, peers[0], reachable, jump_slots, content_cache
            )
        else:
            unreachable_by_oid[oid] = find_unreachable_orders(song, subsong=idx, max_steps=args.max_steps)

    subsongs_out: list[dict[str, Any]] = []
    for idx in indices:
        sub = song.subsongs[idx]
        oid = id(sub.orders)
        info = loop_infos[idx]
        unreachable = unreachable_by_oid[oid]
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
            discovered = [
                d
                for d in discovered_by_oid.get(oid, [])
                if d.subsong == idx or not d.is_declared
            ]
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

    from ._validation import sanitize_terminal_text

    for entry in subsongs_out:
        safe_name = sanitize_terminal_text(str(entry["name"])) if entry["name"] else ""
        label = f" ({safe_name})" if safe_name else ""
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
        song.select_subsong(sub_idx)
        used_set.update(song.get_used_instruments(scope=scope, order="sorted", subsong=sub_idx))
    elif song.FORMAT_NAME == "lsdj" and getattr(song, "container_format", None) == "sav":
        # Each LSDJ .sav project owns an independent 64-slot instrument bank; report working RAM (subsong 0).
        used_set.update(song.get_used_instruments(scope=scope, order="sorted", subsong=song.current_subsong))
    else:
        for idx in range(song.n_subsongs):
            used_set.update(song.get_used_instruments(scope=scope, order="sorted", subsong=idx))

    inst_items = list(enumerate(song.instruments))
    if song.FORMAT_NAME == "sf2":
        while inst_items:
            last_idx, last_inst = inst_items[-1]
            last_slot = song._instrument_slot(last_idx, last_inst)
            is_empty_fn = getattr(last_inst, "is_empty", None)
            if callable(is_empty_fn) and is_empty_fn() and last_slot not in used_set:
                inst_items.pop()
            else:
                break

    inst_entries: list[dict[str, Any]] = []
    for idx, inst in inst_items:
        slot = song._instrument_slot(idx, inst)
        inst_name = str(getattr(inst, "name", "") or "")
        inst_type = type(inst).__name__
        inst_kind = getattr(
            inst,
            "inst_type",
            getattr(inst, "instrument_type", getattr(inst, "mode", getattr(inst, "type", None))),
        )
        entry: dict[str, Any] = {
            "index": slot,
            "name": inst_name,
            "type": inst_type,
            "used": slot in used_set,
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
        smp_slot = song._sample_slot(idx, smp)
        if isinstance(smp, SampleBuffer):
            raw_len = (
                len(smp._pending[0])
                if smp._pending is not None
                else (len(smp._data) * smp._data.itemsize if smp._data is not None else 0)
            )
            smp_entries.append(
                {
                    "index": smp_slot,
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
                    "index": smp_slot,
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


def _parse_cli_rows(spec: str) -> slice | tuple[int, ...]:
    """Parse ``--rows`` as a slice (``0:16``, ``:8``, ``0:16:2``) or comma list (``0,4,8``)."""
    text = spec.strip()
    if not text:
        raise ValueError("--rows specification must not be empty.")
    if ":" in text:
        parts = text.split(":")
        if len(parts) not in (2, 3):
            raise ValueError(f"Invalid --rows slice {spec!r}; expected start:stop[:step].")
        parsed: list[int | None] = []
        for p in parts:
            ps = p.strip()
            if not ps:
                parsed.append(None)
            else:
                try:
                    parsed.append(int(ps))
                except ValueError as exc:
                    raise ValueError(f"Invalid --rows integer {ps!r} in {spec!r}.") from exc
        if len(parsed) == 2:
            return slice(parsed[0], parsed[1])
        return slice(parsed[0], parsed[1], parsed[2])
    items: list[int] = []
    for part in text.split(","):
        ps = part.strip()
        if not ps:
            raise ValueError(f"Invalid --rows list {spec!r}.")
        try:
            items.append(int(ps))
        except ValueError as exc:
            raise ValueError(f"Invalid --rows integer {ps!r} in {spec!r}.") from exc
    return tuple(items)


def _render_song_tracks(song: Song, args: argparse.Namespace) -> str:
    sub_idx, _sub = song._resolve_subsong(args.subsong)
    include_headers = not args.no_headers
    if args.all_tracks and (args.order is not None or args.channel is not None):
        raise ValueError("--all-tracks cannot be combined with --order or --channel.")
    rows_arg = _parse_cli_rows(args.rows) if args.rows is not None else None
    return song.to_ascii(
        order_only=not args.all_tracks,
        include_headers=include_headers,
        subsong=sub_idx,
        orders=args.order,
        rows=rows_arg,
        channels=args.channel,
    )


def _cmd_tracks(args: argparse.Namespace) -> int:
    from .loader import load_song

    song = load_song(args.path)
    aux = song._auxiliary_song()

    if args.second_chip:
        if aux is None:
            raise ValueError("This module does not have a second chip.")
        sys.stdout.write(_render_song_tracks(aux, args))
        return 0

    text = _render_song_tracks(song, args)
    if aux is not None and args.order is None and args.channel is None:
        sep = "\n--- Second Chip ---\n" if not args.no_headers else "\n"
        text = text + sep + _render_song_tracks(aux, args)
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


def _cmd_lint(args: argparse.Namespace) -> int:
    from .lint import lint_song, list_lint_targets
    from .loader import load_song

    if args.list_targets:
        targets_info = list_lint_targets()
        if args.json:
            print(
                _dump_json(
                    [
                        {
                            "name": t.name,
                            "description": t.description,
                            "applicable_formats": list(t.applicable_formats),
                        }
                        for t in targets_info
                    ]
                )
            )
        else:
            w = max(len(t.name) for t in targets_info)
            for t in targets_info:
                fmts = ",".join(t.applicable_formats) if t.applicable_formats else "all"
                print(f"{t.name:<{w}}  [{fmts}]  {t.description}")
        return 0

    if not args.path:
        print("pulseroll: error: path is required unless --list-targets is specified", file=sys.stderr)
        return 2

    song = load_song(args.path)
    targets = args.target if args.target else ["general"]
    report = lint_song(
        song,
        target=targets,
        subsong=args.subsong,
        include_general=args.include_general,
        max_diagnostics=args.max_diagnostics,
    )
    passed = report.ok and not (args.strict and report.has_warnings)
    if args.json:
        lint_payload = report.to_dict()
        lint_payload["path"] = str(args.path)
        lint_payload["strict"] = bool(args.strict)
        lint_payload["passed"] = passed
        print(_dump_json(lint_payload))
    else:
        print(report.format_text())

    return 0 if passed else 1


def _cmd_html(args: argparse.Namespace) -> int:
    from .html_report import export_html_report, song_to_html
    from .loader import load_song

    song = load_song(args.path)
    lint_targets: list[str] | None = args.lint if args.lint else None
    if args.output:
        export_html_report(
            song,
            args.output,
            subsong=args.subsong,
            title=args.title,
            max_loops=args.max_loops,
            max_seconds=args.max_seconds,
            max_steps=args.max_steps,
            max_notes=args.max_notes,
            max_total_notes=args.max_total_notes,
            max_pattern_cells=args.max_pattern_cells,
            max_html_bytes=args.max_html_bytes,
            include_piano_roll=not args.no_piano_roll,
            include_patterns=not args.no_patterns,
            include_instruments=not args.no_instruments,
            include_lint=lint_targets,
            theme=args.theme,
        )
    else:
        html_doc = song_to_html(
            song,
            subsong=args.subsong,
            title=args.title,
            max_loops=args.max_loops,
            max_seconds=args.max_seconds,
            max_steps=args.max_steps,
            max_notes=args.max_notes,
            max_total_notes=args.max_total_notes,
            max_pattern_cells=args.max_pattern_cells,
            max_html_bytes=args.max_html_bytes,
            include_piano_roll=not args.no_piano_roll,
            include_patterns=not args.no_patterns,
            include_instruments=not args.no_instruments,
            include_lint=lint_targets,
            theme=args.theme,
        )
        sys.stdout.write(html_doc)
    return 0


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
    p_info.add_argument("--subsong", type=int, default=None, help="0-based subsong index to focus on.")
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
    p_inst.add_argument(
        "--subsong",
        type=int,
        default=None,
        help="0-based subsong index (default: all; working RAM subsong 0 on LSDJ .sav).",
    )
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
    p_tracks.add_argument(
        "--rows",
        type=str,
        default=None,
        help="Filter rows by slice (e.g. '0:16', '8:24:2') or comma-separated indices (e.g. '0,4,8,12').",
    )
    p_tracks.add_argument("--all-tracks", action="store_true", help="Dump all unique tracks instead of order sequence.")
    p_tracks.add_argument("--no-headers", action="store_true", help="Omit song/subsong summary header lines.")
    p_tracks.add_argument(
        "--second-chip",
        action="store_true",
        help="Render only the auxiliary second chip on dual-chip modules (e.g. VT2 TurboSound).",
    )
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

    # lint
    p_lint = subparsers.add_parser(
        "lint",
        help="Check a module against hardware or sound-driver constraints (exit 0 clean, 1 failed, 2 error).",
    )
    p_lint.add_argument("path", nargs="?", default=None, help="Module file path.")
    p_lint.add_argument(
        "--target",
        action="append",
        default=None,
        help="Lint profile name (repeatable or comma-separated; default: general).",
    )
    p_lint.add_argument("--subsong", type=int, default=None, help="0-based subsong index (default: all).")
    p_lint.add_argument(
        "--include-general",
        action="store_true",
        help="Also run universal structural hygiene checks alongside driver targets.",
    )
    p_lint.add_argument("--strict", action="store_true", help="Return exit code 1 on warnings as well as errors.")
    p_lint.add_argument(
        "--max-diagnostics",
        type=int,
        default=None,
        help="Cap the number of reported diagnostics.",
    )
    p_lint.add_argument("--list-targets", action="store_true", help="List available lint targets and exit.")
    p_lint.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_lint.set_defaults(_handler=_cmd_lint)

    # html
    p_html = subparsers.add_parser(
        "html",
        help="Export a self-contained offline interactive HTML song report.",
    )
    p_html.add_argument("path", help="Module file path.")
    p_html.add_argument("-o", "--output", default=None, help="Output HTML file path (defaults to stdout).")
    p_html.add_argument("--subsong", type=int, default=None, help="0-based subsong index (default: all).")
    p_html.add_argument("--title", default=None, help="Override HTML report title.")
    p_html.add_argument("--max-loops", type=int, default=1, help="Loop count rendered in piano roll (default: 1).")
    p_html.add_argument("--max-seconds", type=float, default=None, help="Maximum piano-roll timeline duration in seconds.")
    p_html.add_argument("--max-steps", type=int, default=250_000, help="Maximum simulated rows safety bound.")
    p_html.add_argument("--max-notes", type=int, default=8000, help="Maximum SVG piano-roll note rectangles per subsong (default: 8000).")
    p_html.add_argument("--max-total-notes", type=int, default=32_000, help="Aggregate note-event budget across subsongs (default: 32000).")
    p_html.add_argument("--max-pattern-cells", type=int, default=50_000, help="Aggregate unique pattern-cell budget across subsongs (default: 50000).")
    p_html.add_argument("--max-html-bytes", type=int, default=16 * 1024 * 1024, help="Maximum UTF-8 size of generated HTML in bytes (default: 16 MiB).")
    p_html.add_argument(
        "--theme",
        choices=("dark", "light", "auto"),
        default="dark",
        help="Initial report color theme (default: dark).",
    )
    p_html.add_argument(
        "--lint",
        action="append",
        default=None,
        help="Embed a lint summary panel for the given target (repeatable or comma-separated).",
    )
    p_html.add_argument("--no-piano-roll", action="store_true", help="Omit the SVG piano roll section.")
    p_html.add_argument("--no-patterns", action="store_true", help="Omit the pattern & order inspector section.")
    p_html.add_argument("--no-instruments", action="store_true", help="Omit the instruments, wavetables & samples section.")
    p_html.set_defaults(_handler=_cmd_html)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for ``python -m pulseroll`` and the ``pulseroll`` console script."""
    parser = build_parser()
    from .errors import PulserollError

    try:
        try:
            args = parser.parse_args(argv)
        except SystemExit as exc:
            sys.stdout.flush()
            code = exc.code
            return code if isinstance(code, int) else (1 if code else 0)

        handler = args._handler
        rc = int(handler(args))
        sys.stdout.flush()
        return rc
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(devnull, sys.stdout.fileno())
            finally:
                os.close(devnull)
        except (OSError, ValueError, AttributeError):
            pass
        return 0
    except (PulserollError, OSError, ValueError, TypeError, RuntimeError) as exc:
        from ._validation import sanitize_terminal_text

        print(f"pulseroll: error: {sanitize_terminal_text(str(exc))}", file=sys.stderr)
        return 2
