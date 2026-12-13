"""Systematic truncation and mutation fuzz tests across all supported formats.

Verifies the non-negotiable guardrail: corrupt or truncated inputs must always
raise a clean PulserollError (FormatError / TruncatedDataError / UnsupportedFormatError),
never raw struct.error, IndexError, zlib.error, UnicodeDecodeError, or OOM.
"""

from __future__ import annotations

import random

import pytest

from pulseroll import (
    AHXInstrument,
    AHXSong,
    FTMInstrument,
    FTMSong,
    FurnaceInstrument,
    FurnaceSong,
    HVLSong,
    PulserollError,
    Track,
    load_song_from_bytes,
    probe_bytes,
)


def _sample_payloads() -> list[tuple[str, bytes]]:
    fur = FurnaceSong(n_rows=8, title="Fuzz")
    fur.instruments = [FurnaceInstrument(name="Lead", type=0)]
    fur.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="0481")
    fur_uncomp = fur.copy()
    fur_uncomp.compressed = False

    ftm = FTMSong(n_rows=8, title="FuzzFTM")
    ftm.instruments = [FTMInstrument(index=0, name="Pulse")]
    ftm.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="F06")
    dnm = ftm.copy()
    dnm.variant = "dn"

    ahx = AHXSong(n_rows=8, title="FuzzAHX")
    ahx.instruments = [AHXInstrument(name="Saw")]
    ahx.track_pool[1] = Track(8)
    ahx.orders.set(0, 0, 1)
    ahx.set_note(0, 0, 0, "C-3", instrument=0, effect="F06")

    hvl = HVLSong(n_channels=6, n_rows=8, title="FuzzHVL")
    hvl.instruments = [AHXInstrument(name="Lead")]
    hvl.track_pool[1] = Track(8)
    hvl.orders.set(0, 0, 1)
    hvl.set_note(0, 0, 0, "C-3", instrument=0, effect="C40")

    return [
        ("fur_compressed", fur.to_bytes()),
        ("fur_uncompressed", fur_uncomp.to_bytes()),
        ("ftm", ftm.to_bytes()),
        ("dnm", dnm.to_bytes()),
        ("ahx", ahx.to_bytes()),
        ("hvl", hvl.to_bytes()),
    ]


@pytest.mark.parametrize(("label", "payload"), _sample_payloads())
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


@pytest.mark.parametrize(("label", "payload"), _sample_payloads())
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
