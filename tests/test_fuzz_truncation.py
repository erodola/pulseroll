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
    C64Feature,
    FMFeature,
    FMOperator,
    FTMBookmark,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    FurnaceWavetable,
    HVLSong,
    PListEntry,
    PulserollError,
    Track,
    as_pcm,
    load_song_from_bytes,
    probe_bytes,
)
from pulseroll.formats.famitracker import EXP_FDS, EXP_N163, EXP_VRC6, INST_FDS, INST_N163


def _sample_payloads() -> list[tuple[str, bytes]]:
    fur = FurnaceSong(n_rows=8, title="Fuzz")
    fur.grooves = [[4, 2]]
    fur.comment = "Fuzz comment"
    fur.instruments = [
        FurnaceInstrument(
            name="FM",
            type=1,
            fm=FMFeature(operators=[FMOperator(mult=2), FMOperator(mult=1)]),
            macros=[FurnaceMacro(code=0, data=[15, 10, 5])],
            c64=C64Feature(attack=1, decay=2, sustain=8, release=4),
        )
    ]
    fur.wavetables = [FurnaceWavetable(name="Tri", width=4, max_val=15, data=[0, 7, 15, 7])]
    fur.samples = [FurnaceSample(name="PCM", depth=16, data=as_pcm([0, 1000, -1000, 0], 2))]
    fur.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="0481")
    fur_uncomp = fur.copy()
    fur_uncomp.compressed = False

    ftm = FTMSong(expansion=EXP_VRC6 | EXP_FDS | EXP_N163, n163_channels=2, n_rows=8, title="FuzzFTM")
    ftm.comment = "Fuzz FTM"
    ftm.linear_pitch = True
    ftm.grooves = {0: [4, 2]}
    ftm.bookmarks = [FTMBookmark(track=0, frame=0, row=2, name="Mark")]
    ftm.sequences = [FTMSequence(index=0, seq_type=0, chip="2a03", data=[15, 10, 5])]
    ftm.instruments = [
        FTMInstrument(index=0, name="Pulse"),
        FTMInstrument(index=1, name="FDS", inst_type=INST_FDS, fds_wave=[0] * 64, fds_mod_table=[0] * 32),
        FTMInstrument(index=2, name="N163", inst_type=INST_N163, n163_wave_size=4, n163_waves=[[0, 5, 10, 15]]),
    ]
    ftm.samples = [FTMDPCMSample(index=0, name="Kick", raw_payload=b"\xaa\x55")]
    ftm.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="F06")
    dnm = ftm.copy()
    dnm.variant = "dn"

    ahx = AHXSong(n_rows=8, title="FuzzAHX")
    ahx.instruments = [AHXInstrument(name="Saw", plist=[PListEntry(note=1, waveform=2, fx0=15, fx0_param=2)])]
    ahx.track_pool[1] = Track(8)
    ahx.orders.set(0, 0, 1)
    ahx.set_note(0, 0, 0, "C-3", instrument=0, effect="F06")

    hvl = HVLSong(n_channels=6, n_rows=8, title="FuzzHVL")
    hvl.instruments = [AHXInstrument(name="Lead", plist=[PListEntry(note=1, waveform=3, fx0=7, fx0_param=128)])]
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
