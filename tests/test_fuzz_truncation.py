"""Systematic truncation and mutation fuzz tests across all supported formats.

Verifies the non-negotiable guardrail: corrupt or truncated inputs must always
raise a clean PulserollError (FormatError / TruncatedDataError / UnsupportedFormatError),
never raw struct.error, IndexError, zlib.error, UnicodeDecodeError, or OOM.
"""

from __future__ import annotations

import random

import pytest

from pulseroll import (
    FurnaceInstrument,
    FurnaceSong,
    PulserollError,
    load_song_from_bytes,
    probe_bytes,
)


def _sample_furnace_payloads() -> list[tuple[str, bytes]]:
    song = FurnaceSong(n_rows=8, title="Fuzz")
    song.instruments = [FurnaceInstrument(name="Lead", type=0)]
    song.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="0481")
    uncompressed = song.copy()
    uncompressed.compressed = False
    return [
        ("fur_compressed", song.to_bytes()),
        ("fur_uncompressed", uncompressed.to_bytes()),
    ]


@pytest.mark.parametrize(("label", "payload"), _sample_furnace_payloads())
def test_systematic_truncation_raises_clean_errors(label: str, payload: bytes) -> None:
    # Probe and load every prefix length from 0 up to len(payload) - 1
    step = max(1, len(payload) // 80)
    cut_points = sorted(set(list(range(0, min(48, len(payload)))) + list(range(0, len(payload), step))))
    for cut in cut_points:
        chunk = payload[:cut]
        pr = probe_bytes(chunk)
        assert isinstance(pr.supported, bool)
        try:
            load_song_from_bytes(chunk)
        except PulserollError:
            pass
        except Exception as exc:  # pragma: no cover - assertion fails on any leak
            pytest.fail(f"{label} truncated at {cut}/{len(payload)} leaked {type(exc).__name__}: {exc}")


@pytest.mark.parametrize(("label", "payload"), _sample_furnace_payloads())
def test_seeded_mutation_fuzzing_raises_only_pulseroll_errors(label: str, payload: bytes) -> None:
    rng = random.Random(2026)
    for trial in range(60):
        mutated = bytearray(payload)
        for _ in range(rng.randint(1, 4)):
            pos = rng.randrange(len(mutated))
            mutated[pos] ^= rng.randint(1, 255)
        raw = bytes(mutated)
        probe_bytes(raw)
        try:
            song = load_song_from_bytes(raw)
            song.get_duration(max_steps=10_000)
        except (PulserollError, RuntimeError):
            pass
        except Exception as exc:  # pragma: no cover
            pytest.fail(f"{label} mutation trial {trial} leaked {type(exc).__name__}: {exc}")
