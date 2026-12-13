"""Unit tests for pulseroll.pcm (stdlib-only + optional NumPy bridge)."""

from __future__ import annotations

import array

import pytest

from pulseroll import (
    SampleBuffer,
    Wavetable,
    as_pcm,
    decode_dpcm_1bit,
    floats_to_pcm,
    numpy_to_pcm,
    pcm_to_floats,
    pcm_to_numpy,
)


def test_stdlib_pcm_conversions() -> None:
    pcm8 = as_pcm([-128, -64, 0, 64, 127], sample_width=1)
    assert pcm8.typecode == "b"
    floats8 = pcm_to_floats(pcm8)
    assert floats8[0] == pytest.approx(-1.0)
    assert floats8[2] == pytest.approx(0.0)
    assert floats_to_pcm(floats8, sample_width=1) == pcm8

    pcm16 = as_pcm(b"\x00\x00\x00\x40\x00\x80", sample_width=2)
    assert list(pcm16) == [0, 16384, -32768]
    floats16 = pcm_to_floats(pcm16)
    assert floats_to_pcm(floats16, sample_width=2) == pcm16

    with pytest.raises(ValueError):
        as_pcm(b"\x01\x02\x03", sample_width=2)


def test_decode_dpcm_1bit() -> None:
    # 0xFF -> eight +2 steps from 64: 66, 68, ..., 80 -> centered *2: 4, 8, ..., 32
    decoded = decode_dpcm_1bit(b"\xff\x00", initial_level=64)
    assert len(decoded) == 16
    assert list(decoded[:8]) == [4, 8, 12, 16, 20, 24, 28, 32]
    assert list(decoded[8:]) == [28, 24, 20, 16, 12, 8, 4, 0]


def test_lazy_sample_buffer_and_wavetable() -> None:
    calls = 0

    def decode_sample(raw: bytes) -> array.array[int]:
        nonlocal calls
        calls += 1
        return as_pcm(raw, sample_width=1)

    buf = SampleBuffer(name="kick", depth=8, pending=(b"\x00\x10\x7f", decode_sample))
    assert not buf.is_decoded
    assert buf.raw_pending_bytes() == b"\x00\x10\x7f"
    assert calls == 0

    # Comparing two identical lazy buffers with same codec does NOT decode!
    buf2 = SampleBuffer(name="kick", depth=8, pending=(b"\x00\x10\x7f", decode_sample))
    assert buf == buf2
    assert calls == 0

    # Reading .data decodes once
    assert list(buf.data) == [0, 16, 127]
    assert buf.is_decoded
    assert buf.raw_pending_bytes() is None
    assert calls == 1

    wt_calls = 0

    def decode_wt(raw: bytes) -> list[int]:
        nonlocal wt_calls
        wt_calls += 1
        return list(raw)

    wt = Wavetable(width=4, max_val=15, pending=(b"\x00\x05\x0a\x0f", decode_wt))
    assert not wt.is_decoded
    assert wt.data == [0, 5, 10, 15]
    assert wt.is_decoded
    assert wt_calls == 1


def test_optional_numpy_bridge() -> None:
    np = pytest.importorskip("numpy")

    pcm16 = as_pcm([-32768, 0, 16384, 32767], sample_width=2)
    arr_f = pcm_to_numpy(pcm16, normalized=True)
    assert arr_f.dtype == np.float32
    assert arr_f[0] == pytest.approx(-1.0)
    assert arr_f[2] == pytest.approx(0.5)
    assert numpy_to_pcm(arr_f, sample_width=2) == pcm16

    arr_i = pcm_to_numpy(pcm16, normalized=False)
    assert arr_i.dtype == np.int16
    assert numpy_to_pcm(arr_i) == pcm16

    wt = Wavetable(width=3, max_val=10, data=[0, 5, 10])
    wt_np = wt.to_numpy(normalized=True)
    assert wt_np.tolist() == pytest.approx([-1.0, 0.0, 1.0])
