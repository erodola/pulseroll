"""Unit tests for pulseroll.errors, pulseroll._binary, and pulseroll._validation."""

from __future__ import annotations

import array
import math
import warnings
import zlib

import pytest

from pulseroll import (
    FormatError,
    PulserollError,
    TruncatedDataError,
    UnsupportedFormatError,
    _binary,
    _validation,
)


def test_error_hierarchy() -> None:
    assert issubclass(FormatError, PulserollError)
    assert issubclass(FormatError, ValueError)
    assert issubclass(TruncatedDataError, FormatError)
    assert issubclass(UnsupportedFormatError, PulserollError)
    assert issubclass(UnsupportedFormatError, NotImplementedError)


def test_binary_writer_and_reader_roundtrip() -> None:
    w = _binary.BinaryWriter()
    w.write_u8(255)
    w.write_i8(-42)
    w.write_u16le(0x1234)
    w.write_u16be(0xABCD)
    w.write_i16le(-12345)
    w.write_i16be(-32768)
    w.write_u32le(0xDEADBEEF)
    w.write_u32be(0xCAFEBABE)
    w.write_i32le(-1_000_000)
    w.write_i32be(1_000_000)
    w.write_u64le(0x0102030405060708)
    w.write_f32le(60.0)
    w.write_f64le(59.94)
    w.write_struct("<BH", 7, 513)
    w.write_bytes(b"FURN")
    w.write_zeros(3)
    w.write_cstr("hello")
    w.write_fixed_str("YM2612", 10, pad=0)
    patch16_at = w.tell()
    w.write_u16le(0)
    patch32le_at = w.tell()
    w.write_u32le(0)
    patch32be_at = w.tell()
    w.write_u32be(0)
    w.patch_u16le(patch16_at, 0x4242)
    w.patch_u32le(patch32le_at, 0x11223344)
    w.patch_u32be(patch32be_at, 0x55667788)

    data = w.to_bytes()
    assert len(w) == len(data)

    r = _binary.BinaryReader(data)
    assert r.size == len(data)
    assert r.pos == 0
    assert r.remaining == len(data)
    assert not r.eof

    assert r.read_u8() == 255
    assert r.read_i8() == -42
    assert r.read_u16le() == 0x1234
    assert r.read_u16be() == 0xABCD
    assert r.read_i16le() == -12345
    assert r.read_i16be() == -32768
    assert r.read_u32le() == 0xDEADBEEF
    assert r.read_u32be() == 0xCAFEBABE
    assert r.read_i32le() == -1_000_000
    assert r.read_i32be() == 1_000_000
    assert r.read_u64le() == 0x0102030405060708
    assert r.read_f32le() == pytest.approx(60.0)
    assert r.read_f64le() == pytest.approx(59.94)
    assert r.read_struct("<BH") == (7, 513)
    assert r.peek_bytes(4) == b"FURN"
    assert r.read_bytes(4) == b"FURN"
    assert r.read_bytes(3) == b"\x00\x00\x00"
    assert r.read_cstr() == "hello"
    assert r.read_fixed_str(10) == "YM2612"
    assert r.read_u16le() == 0x4242
    assert r.read_u32le() == 0x11223344
    assert r.read_u32be() == 0x55667788
    assert r.eof
    assert r.remaining == 0


def test_binary_reader_subreader_and_truncation_guards() -> None:
    payload = b"HEAD" + b"\x01\x02\x03\x04" + b"TAIL"
    r = _binary.BinaryReader(payload)
    assert r.read_bytes(4) == b"HEAD"

    sub = r.subreader(4)
    assert r.tell() == 8
    assert sub.size == 4
    assert sub.tell() == 0
    assert sub.read_u16be() == 0x0102
    assert bytes(sub.read_memoryview(2)) == b"\x03\x04"
    assert sub.eof
    # Subreader cannot escape its slice into parent's "TAIL"
    with pytest.raises(TruncatedDataError):
        sub.read_u8()

    assert r.slice_remaining() == b"TAIL"
    assert r.eof

    # Every typed read on empty reader raises TruncatedDataError (never struct.error/IndexError)
    empty = _binary.BinaryReader(b"")
    for method in (
        empty.read_u8,
        empty.read_i8,
        empty.read_u16le,
        empty.read_u16be,
        empty.read_i16le,
        empty.read_i16be,
        empty.read_u32le,
        empty.read_u32be,
        empty.read_i32le,
        empty.read_i32be,
        empty.read_u64le,
        empty.read_f32le,
        empty.read_f64le,
    ):
        with pytest.raises(TruncatedDataError):
            method()

    with pytest.raises(TruncatedDataError):
        empty.read_struct("<I")
    with pytest.raises(TruncatedDataError):
        empty.read_bytes(1)
    with pytest.raises(TruncatedDataError):
        empty.skip(1)
    with pytest.raises(TruncatedDataError):
        empty.seek(1)
    with pytest.raises(TruncatedDataError):
        empty.seek(-1)
    with pytest.raises(TruncatedDataError):
        _binary.BinaryReader(b"abc", offset=2, end=5)

    # Non-byte memoryview cast works
    arr = array.array("H", [0x1234, 0x5678])
    r_arr = _binary.BinaryReader(memoryview(arr))
    assert r_arr.size == 4


def test_binary_reader_cstr_bounds_and_invalid_utf8() -> None:
    r = _binary.BinaryReader(b"abc\x00def")
    assert r.read_cstr(max_len=3) == "abc"
    with pytest.raises(TruncatedDataError):
        r.read_cstr()

    r2 = _binary.BinaryReader(b"abcdef\x00")
    with pytest.raises(FormatError, match="max_len"):
        r2.read_cstr(max_len=3)

    # Invalid UTF-8 bytes are decoded cleanly with replacement (never UnicodeDecodeError)
    r3 = _binary.BinaryReader(b"\xff\xfe\x00")
    assert r3.read_cstr() == "\ufffd\ufffd"


def test_safe_zlib_decompress_and_bomb_protection() -> None:
    raw = b"-Furnace module-" + b"A" * 1024
    compressed = zlib.compress(raw)

    assert _binary.safe_zlib_decompress(compressed) == raw
    assert _binary.safe_zlib_decompress(compressed, max_output_bytes=len(raw)) == raw

    # Zlib bomb: 1 MiB of zeros compresses to ~1 KiB, rejected cleanly with small cap
    bomb = zlib.compress(b"\x00" * (1024 * 1024))
    assert len(bomb) < 4096
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        _binary.safe_zlib_decompress(bomb, max_output_bytes=4096)

    # Truncated zlib stream -> TruncatedDataError
    with pytest.raises(TruncatedDataError):
        _binary.safe_zlib_decompress(compressed[:-4])

    # Corrupt zlib bytes -> FormatError (never raw zlib.error)
    with pytest.raises(FormatError):
        _binary.safe_zlib_decompress(b"not a zlib stream at all")


def test_peek_zlib_prefix() -> None:
    header = b"-Furnace module-0123456789"
    bomb_with_header = zlib.compress(header + b"\x00" * (1024 * 1024))

    peeked = _binary.peek_zlib_prefix(bomb_with_header, max_bytes=16)
    assert peeked == b"-Furnace module-"

    assert _binary.peek_zlib_prefix(b"not zlib") is None
    assert _binary.peek_zlib_prefix(b"") is None


def test_oom_and_rle_guards() -> None:
    assert _binary.check_alloc_bound(100, 4, max_bytes=400) == 100
    with pytest.raises(FormatError):
        _binary.check_alloc_bound(101, 4, max_bytes=400)
    with pytest.raises(FormatError):
        _binary.check_alloc_bound(-1, 4)

    assert _binary.bounded_buffer_frames(1000, bytes_left=10, bytes_per_frame=2) == 1000
    assert _binary.bounded_buffer_frames(1_000_000, bytes_left=100, bytes_per_frame=2) == 50
    with pytest.raises(FormatError):
        _binary.bounded_buffer_frames(-5, bytes_left=100, bytes_per_frame=1)

    out = bytearray()
    _binary.rle_append(out, 0xAA, 4, max_output_bytes=10)
    _binary.rle_append(out, b"XY", 3, max_output_bytes=10)
    assert bytes(out) == b"\xaa\xaa\xaa\xaaXYXYXY"
    with pytest.raises(FormatError):
        _binary.rle_append(out, 0x00, 1, max_output_bytes=10)
    with pytest.raises(FormatError):
        _binary.rle_append(out, 0x00, -1, max_output_bytes=10)


def test_raw_block_preservation_invariant() -> None:
    exact = _binary.RawBlock.capture(b"INS2", b"\x01\x02\x03\x04", expected_len=4)
    assert exact.can_passthrough
    assert exact.payload == b"\x01\x02\x03\x04"

    exact.invalidate()
    assert not exact.can_passthrough
    assert exact.payload is None

    # Truncated/mismatched length must NEVER be cached
    truncated = _binary.RawBlock.capture(b"INS2", b"\x01\x02", expected_len=4)
    assert not truncated.can_passthrough
    assert truncated.payload is None
    assert truncated.exact is False


def test_validators_reject_bool_and_enforce_bounds() -> None:
    assert _validation.validate_int(5, min_value=0, max_value=10) == 5
    for bad in (True, False, 1.5, "5", None):
        with pytest.raises(TypeError):
            _validation.validate_int(bad, name="channel")
    with pytest.raises(ValueError):
        _validation.validate_int(-1, min_value=0, name="channel")
    with pytest.raises(ValueError):
        _validation.validate_int(11, max_value=10, name="channel")

    assert _validation.validate_optional_int(None) is None
    assert _validation.validate_optional_int(3, min_value=0) == 3
    with pytest.raises(TypeError):
        _validation.validate_optional_int(True)

    assert _validation.validate_float(60, min_value=1.0) == 60.0
    with pytest.raises(TypeError):
        _validation.validate_float(True)
    with pytest.raises(ValueError):
        _validation.validate_float(math.nan)
    with pytest.raises(ValueError):
        _validation.validate_float(math.inf)

    assert _validation.validate_bool(True) is True
    with pytest.raises(TypeError):
        _validation.validate_bool(1)


def test_encode_text_once_warning_policy() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        clean = _validation.encode_text_once("Pulse Lead", max_bytes=12, pad=0)
    assert clean == b"Pulse Lead\x00\x00"
    assert caught == []

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        lossy = _validation.encode_text_once("Chip ♪", encoding="latin-1", what="Title")
    assert lossy == b"Chip ?"
    assert len(caught) == 1
    assert caught[0].filename == __file__


def test_note_parsing_and_validation() -> None:
    assert _validation.parse_note("C-0") == (0, 0)
    assert _validation.parse_note("c#4") == (1, 4)
    assert _validation.parse_note("C--1") == (0, -1)
    assert _validation.parse_note("B--5") == (11, -5)
    assert _validation.parse_note("H-4") is None
    assert _validation.parse_note("C-+1") is None
    assert _validation.parse_note("off") is None

    assert _validation.format_note(0, 4) == "C-4"
    assert _validation.format_note(1, -1) == "C#-1"
    assert _validation.note_to_semitone("C-0") == 0
    assert _validation.note_to_semitone("C-4") == 48
    assert _validation.note_to_semitone("B--1") == -1
    assert _validation.semitone_to_note(-1) == "B--1"
    assert _validation.semitone_to_note(48) == "C-4"

    assert _validation.validate_note("c#4", min_semitone=0, max_semitone=119) == "C#4"
    assert _validation.validate_note("", min_semitone=0, max_semitone=119) == ""
    assert (
        _validation.validate_note(
            "off",
            min_semitone=0,
            max_semitone=119,
            allowed_special=_validation.SPECIAL_NOTES,
        )
        == "off"
    )
    with pytest.raises(ValueError):
        _validation.validate_note("C-10", min_semitone=0, max_semitone=119)
    with pytest.raises(ValueError):
        _validation.validate_note("off", min_semitone=0, max_semitone=119)


def test_audit_regressions_binary_and_validation() -> None:
    import zlib

    # Zlib bomb with max_output_bytes=0 must NOT decompress unlimited data
    bomb = zlib.compress(b"\x00" * 65536)
    with pytest.raises(FormatError, match="maximum allowed size"):
        _binary.safe_zlib_decompress(bomb, max_output_bytes=0)

    # Non-contiguous strided memoryview works cleanly in BinaryReader
    mv = memoryview(b"\x01\x99\x02\x99\x03\x99\x04\x99")[::2]
    r = _binary.BinaryReader(mv)
    assert r.read_u16le() == 0x0201
    assert r.read_u16le() == 0x0403

    # f32le overflow raises ValueError instead of OverflowError
    w = _binary.BinaryWriter()
    with pytest.raises(ValueError, match="IEEE-754"):
        w.write_f32le(1e300)

    # RawBlock.capture rejects non-bytes-like data
    with pytest.raises(TypeError):
        _binary.RawBlock.capture(b"TEST", 5)  # type: ignore[arg-type]

    # encode_text_once does not split multi-byte UTF-8 codepoints
    truncated = _validation.encode_text_once("abé", encoding="utf-8", max_bytes=3)
    assert truncated == b"ab"
    assert truncated.decode("utf-8") == "ab"

    # parse_note rejects Unicode superscript and non-ASCII digits without crashing
    assert _validation.parse_note("C-²") is None
    assert _validation.parse_note("C-٠") is None


def test_v095_shared_helpers_and_save_error_coherence() -> None:
    import zlib

    from pulseroll import AHXSong, DMFSong, FTMSong, FurnaceSong, VT2Song
    from pulseroll.types import Cell

    # 1. BinaryWriter.patch_u16be and write_f64le overflow handling
    w = _binary.BinaryWriter()
    w.write_u16be(0)
    w.write_bytes(b"OK")
    w.patch_u16be(0, 0x1234)
    assert w.to_bytes() == b"\x12\x34OK"
    with pytest.raises(ValueError, match="IEEE-754"):
        w.write_f64le(10**400)

    # 2. peek_magic_prefix and decompress_if_zlib
    raw = b"MAGIC!" + b"payload"
    comp = zlib.compress(raw)
    assert _binary.peek_magic_prefix(raw, b"MAGIC!") == (raw, False)
    assert _binary.peek_magic_prefix(comp, b"MAGIC!") == (raw, True)
    assert _binary.peek_magic_prefix(b"NOPE", b"MAGIC!") is None
    assert _binary.decompress_if_zlib(raw, magic=b"MAGIC!") == (raw, False)
    assert _binary.decompress_if_zlib(comp, magic=b"MAGIC!") == (raw, True)

    # 3. validate_format_* wrappers convert TypeError/ValueError into FormatError
    with pytest.raises(FormatError):
        _validation.validate_format_int(True, min_value=0, max_value=10, name="x")
    with pytest.raises(FormatError):
        _validation.validate_format_bool(1, name="flag")
    with pytest.raises(FormatError):
        _validation.validate_format_float(float("nan"), name="hz")

    # 4. Save-time UTF-8 lone-surrogate & mutated non-int field parity -> FormatError
    dmf = DMFSong()
    dmf.title = "\ud800"
    with pytest.raises(FormatError):
        dmf.to_bytes()

    vt2 = VT2Song()
    vt2.title = "\ud800"
    with pytest.raises(FormatError):
        vt2.to_bytes()

    fur = FurnaceSong()
    fur.subsong.virtual_tempo_num = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        fur.to_bytes()

    ahx = AHXSong()
    ahx.orders.set(0, 0, 1)
    ahx.set_note(0, 0, 0, "C-3")
    bad_ahx_cell = Cell(note="C-3")
    bad_ahx_cell.instrument = "bad"  # type: ignore[assignment]
    ahx.track_pool[1].set_cell(0, bad_ahx_cell)
    with pytest.raises(FormatError):
        ahx.to_bytes()

    ftm = FTMSong()
    ftm.set_note(0, 0, 0, "C-4")
    tr0 = ftm.subsong.get_track(0, 0)
    assert tr0 is not None
    bad_ftm_cell = Cell(note="C-4")
    bad_ftm_cell.volume = "bad"  # type: ignore[assignment]
    tr0.set_cell(0, bad_ftm_cell)
    with pytest.raises(FormatError):
        ftm.to_bytes()
