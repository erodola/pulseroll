"""Corpus scan benchmark for pulseroll.

Measures median load time, playback duration computation, and used-instrument
scanning across a directory of chip-tracker modules (mirroring nodmod's scan
benchmark).

Usage::

    python benchmarks/scan.py /path/to/corpus [--limit 200] [--profile fur]
"""

from __future__ import annotations

import argparse
import cProfile
import pstats
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

import pulseroll
from pulseroll import load_song, probe_file

SUPPORTED_EXTS = frozenset({".fur", ".ftm", ".0cc", ".dnm", ".ahx", ".hvl", ".dmf", ".vt2", ".sng", ".btm", ".rad", ".a2m"})


def _scan_one(path: Path) -> tuple[str, float, float, float]:
    t0 = time.perf_counter()
    song = load_song(path)
    t1 = time.perf_counter()
    song.get_duration()
    t2 = time.perf_counter()
    song.get_used_instruments(scope="order")
    t3 = time.perf_counter()
    return song.FORMAT_NAME, (t1 - t0) * 1000.0, (t2 - t1) * 1000.0, (t3 - t2) * 1000.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark pulseroll scanning over a directory of tracker modules.")
    parser.add_argument("folder", nargs="?", type=Path, help="Folder containing tracker modules")
    parser.add_argument("--limit", type=int, default=0, help="Maximum files to scan (0 = all)")
    parser.add_argument("--profile", type=str, default="", help="Profile one format name (e.g. 'fur')")
    parser.add_argument("--version", action="version", version=f"pulseroll {pulseroll.__version__}")
    args = parser.parse_args(argv)

    if args.folder is None:
        parser.print_usage(sys.stderr)
        return 2

    all_files = sorted(
        p for p in args.folder.expanduser().rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
    )
    if args.profile:
        files: list[Path] = []
        for p in all_files:
            if probe_file(p).detected_format == args.profile:
                files.append(p)
                if args.limit > 0 and len(files) >= args.limit:
                    break
    elif args.limit > 0:
        files = all_files[: args.limit]
    else:
        files = all_files

    if args.profile:
        prof = cProfile.Profile()
        prof.enable()
        for p in files:
            try:
                _scan_one(p)
            except Exception:
                pass
        prof.disable()
        pstats.Stats(prof).sort_stats("cumulative").print_stats(25)
        return 0

    by_fmt: dict[str, list[tuple[float, float, float]]] = defaultdict(list)
    errors = 0
    for p in files:
        try:
            fmt, load_ms, dur_ms, used_ms = _scan_one(p)
            by_fmt[fmt].append((load_ms, dur_ms, used_ms))
        except Exception:
            errors += 1

    print(f"{'format':<10} {'files':>6} {'load ms':>9} {'dur ms':>9} {'used ms':>9} {'files/min':>11}")
    for fmt, samples in sorted(by_fmt.items()):
        med_load = statistics.median(s[0] for s in samples)
        med_dur = statistics.median(s[1] for s in samples)
        med_used = statistics.median(s[2] for s in samples)
        total_ms = statistics.median(s[0] + s[1] + s[2] for s in samples)
        fpm = 60_000.0 / total_ms if total_ms > 0 else 0.0
        print(f"{fmt:<10} {len(samples):>6} {med_load:>9.2f} {med_dur:>9.2f} {med_used:>9.2f} {fpm:>11,.0f}")
    if errors:
        print(f"Skipped {errors} unsupported/unreadable files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
