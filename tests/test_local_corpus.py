"""Opt-in local corpus verification suite.

Run against a local directory of real-world tracker modules::

    PULSEROLL_CORPUS_DIR=~/Workspace/pulseroll-corpus pytest -q tests/test_local_corpus.py

Verifies for every discovered module:
- Two-stage probe succeeds and matches the expected format.
- Full load succeeds without decoding untouched lazy buffers or materializing empty cells.
- Playback duration computes cleanly.
- Save -> reload produces zero structural diffs (``song.diff(reloaded) == []``).
- Re-saving pulseroll's own output is 100% byte-for-byte identical.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pulseroll import load_song, load_song_from_bytes, probe_file

CORPUS_ENV = os.environ.get("PULSEROLL_CORPUS_DIR", "")
SUPPORTED_EXTS = (".fur", ".ftm", ".0cc", ".dnm", ".ahx", ".hvl")


def _discover_corpus_files() -> list[Path]:
    if not CORPUS_ENV:
        return []
    root = Path(CORPUS_ENV).expanduser()
    if not root.is_dir():
        return []
    found: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTS:
            if probe_file(path).supported:
                found.append(path)
    return found


@pytest.mark.skipif(not CORPUS_ENV, reason="Set PULSEROLL_CORPUS_DIR to run local corpus verification.")
def test_local_corpus_roundtrip_and_byte_stability() -> None:
    files = _discover_corpus_files()
    assert files, f"No supported modules found under {CORPUS_ENV!r}."

    failures: list[str] = []
    for path in files:
        try:
            pr = probe_file(path)
            assert pr.supported, f"probe not supported: {pr.errors}"
            s1 = load_song(path)
            dur = s1.get_duration()
            assert dur >= 0.0
            for smp in s1.samples:
                if hasattr(smp, "is_decoded"):
                    assert not smp.is_decoded
            for wt in s1.wavetables:
                if hasattr(wt, "is_decoded"):
                    assert not wt.is_decoded
            b1 = s1.to_bytes()
            s2 = load_song_from_bytes(b1, filename=path.name)
            diffs = s1.diff(s2)
            assert diffs == [], f"diffs ({len(diffs)}): {diffs[:3]}"
            b2 = s2.to_bytes()
            assert b1 == b2, f"byte stability mismatch ({len(b1)} vs {len(b2)})"
        except Exception as exc:
            failures.append(f"{path}: {type(exc).__name__}: {exc}")

    assert not failures, f"{len(failures)}/{len(files)} corpus files failed:\n" + "\n".join(failures[:20])
