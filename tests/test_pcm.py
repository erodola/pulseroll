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

    # SampleBuffer.from_numpy & Wavetable.from_numpy
    buf = SampleBuffer.from_numpy(arr_f, name="Lead", sample_rate=16000, sample_width=2)
    assert buf.name == "Lead" and buf.depth == 16 and buf.data == pcm16

    wt2 = Wavetable.from_numpy(wt_np, max_val=10, normalized=True)
    assert wt2.data == [0, 5, 10]

    # uint8 & big-endian int16 support
    u8 = np.array([0, 128, 255], dtype=np.uint8)
    assert list(numpy_to_pcm(u8, sample_width=1)) == [-128, 0, 127]
    be16 = np.array([-1000, 1000], dtype=">i2")
    assert list(numpy_to_pcm(be16, sample_width=2)) == [-1000, 1000]


def test_audit_regressions_pcm_validation_and_dpcm_roundtrip() -> None:
    import math
    from pulseroll import encode_dpcm_1bit

    # floats_to_pcm rejects inf and bool
    with pytest.raises(ValueError):
        floats_to_pcm([math.inf])
    with pytest.raises(TypeError):
        floats_to_pcm([True])  # type: ignore[list-item]

    # Conflicting data + pending rejected
    with pytest.raises(ValueError):
        SampleBuffer(data=as_pcm([0, 1], 1), pending=(b"\x00\x01", lambda r: as_pcm(r, 1)))
    with pytest.raises(ValueError):
        Wavetable(data=[0, 1], pending=(b"\x00\x01", list))

    # Mismatched Wavetable width vs len(data) rejected
    with pytest.raises(ValueError):
        Wavetable(width=32, data=[1, 2, 3])

    # Comparing lazy vs decoded SampleBuffer does NOT mutate lazy state
    lazy = SampleBuffer(depth=8, pending=(b"\x01\x02", lambda r: as_pcm(r, 1)))
    decoded = SampleBuffer(depth=8, data=as_pcm([1, 2], 1))
    assert lazy == decoded
    assert not lazy.is_decoded

    # encode_dpcm_1bit round-trips cleanly
    orig_bits = b"\xaa\x55\xff\x00"
    pcm = decode_dpcm_1bit(orig_bits)
    re_encoded = encode_dpcm_1bit(pcm)
    assert len(re_encoded) == len(orig_bits)
    assert decode_dpcm_1bit(re_encoded) == pcm
