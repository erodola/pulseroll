"""Unit tests for Song.diff() (_diff.py)."""

from __future__ import annotations

import array
from dataclasses import dataclass
from typing import BinaryIO

import pytest

from pulseroll import SampleBuffer, Song, Track, as_pcm


@dataclass(slots=True)
class _SlotInst:
    name: str
    duty: int


class _DiffSong(Song):
    FORMAT_NAME = "diff_test"

    def load(self, source: str | bytes | BinaryIO, *, filename: str = "") -> None:  # type: ignore[override]
        pass

    def to_bytes(self) -> bytes:
        return b""


def test_diff_detects_song_order_cell_instrument_and_lazy_buffer_changes() -> None:
    a = _DiffSong(n_channels=2, n_rows=8, title="Orig")
    a.instruments = [_SlotInst("Lead", 2)]
    dec_calls = 0

    def _dec(raw: bytes) -> array.array[int]:
        nonlocal dec_calls
        dec_calls += 1
        return as_pcm(raw, sample_width=1)

    a.samples = [SampleBuffer(name="snare", depth=8, pending=(b"\x01\x02\x03", _dec))]
    a.set_note(0, 2, 0, "C-4", instrument=0)

    b = a.copy()
    assert a.diff(b) == []
    # Lazy buffers and lazy tracks were not needlessly decoded/materialized!
    assert dec_calls == 0
    tr = a.get_track_at(0, 0)
    assert tr is not None and not tr.is_materialized

    b.title = "Edited"
    b.set_note(0, 2, 0, "D-4")
    b.instruments[0].duty = 3
    b.samples[0] = SampleBuffer(name="snare", depth=8, pending=(b"\x01\x09\x03", _dec))

    diffs = a.diff(b)
    sections = {(d.section, d.field) for d in diffs}
    assert ("song", "title") in sections
    assert ("cell", "note") in sections
    assert ("instrument", "duty") in sections
    assert ("sample", "sample.raw[1]") in sections
    assert dec_calls == 0  # raw pending bytes compared without decoding!

    # buffers=False skips raw sample payload diff
    diffs_no_buf = a.diff(b, buffers=False)
    assert not any(d.section == "sample" for d in diffs_no_buf)

    # max_differences caps output
    assert len(a.diff(b, max_differences=2)) == 2


def test_diff_rejects_mismatched_song_types_and_handles_shared_pools() -> None:
    class _OtherSong(_DiffSong):
        FORMAT_NAME = "other"

    with pytest.raises(TypeError):
        _DiffSong().diff(_OtherSong())

    sa = _DiffSong(n_channels=2, n_rows=8, shared_track_pool=True)
    sa.subsong.tracks[0][1] = Track(8)
    sa.subsong.orders.set(0, 0, 1)
    sa.subsong.orders.set(0, 1, 1)
    sb = sa.copy()
    sb.set_note(0, 0, 0, "E-4")

    # Shared track 1 changed once -> only 1 cell difference (not duplicated across channels)
    diffs = sa.diff(sb)
    assert len(diffs) == 1
    assert diffs[0].section == "cell"
    assert diffs[0].index == (1, 0)
    assert "track 1, row 0" in str(diffs[0])


def test_audit_regressions_diff_sentinels_lazy_and_shared_pools() -> None:
    # Missing dict key vs key=None detected
    a, b = _DiffSong(), _DiffSong()
    a.extra = {"k": None}  # type: ignore[attr-defined]
    b.extra = {}  # type: ignore[attr-defined]
    assert len(a.diff(b)) == 1

    # Diverged shared track pool in song b is NOT skipped
    sa = _DiffSong(n_channels=2, n_rows=4, shared_track_pool=True)
    sa.add_subsong("sub1")
    sb = sa.copy()
    sb.subsongs[1].tracks = [{0: Track(4)} for _ in range(2)]
    sb.set_note(0, 0, 0, "C-4", subsong=1)
    assert len(sa.diff(sb)) >= 1

    # Lazy vs decoded buffer diff does not mutate lazy buffer
    lazy = _DiffSong()
    dec = _DiffSong()
    lazy.samples = [SampleBuffer(name="s", depth=8, pending=(b"\x01\x02", lambda r: as_pcm(r, 1)))]
    dec.samples = [SampleBuffer(name="s", depth=8, data=as_pcm([1, 2], 1))]
    assert lazy.diff(dec) == []
    assert not lazy.samples[0].is_decoded

    # max_differences and buffers validated
    with pytest.raises(ValueError):
        a.diff(b, max_differences=0)
    with pytest.raises(TypeError):
        a.diff(b, buffers=1)  # type: ignore[arg-type]
