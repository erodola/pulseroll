"""Tests for transparent compressed-container loading (.gz, .bz2, .xz, .lzma, single-module .zip)."""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import zipfile
from pathlib import Path

import pytest

from pulseroll import (
    A2MSong,
    AHXSong,
    BambooTrackerSong,
    DMFSong,
    FormatError,
    FTMSong,
    FurnaceSong,
    GoatTrackerSong,
    HVLSong,
    RADSong,
    Song,
    UnsupportedFormatError,
    VT2Song,
    detect_format,
    detect_format_from_bytes,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)


def _sample_songs() -> list[tuple[str, str, Song]]:
    """Build one valid minimal module for each of the 10 supported formats."""
    fur = FurnaceSong(n_rows=8, title="FurZip")
    fur.set_note(0, 0, 0, "C-4", instrument=0)

    ftm = FTMSong(n_rows=8, title="FtmZip")
    ftm.set_note(0, 0, 0, "D-4", instrument=0)

    ahx = AHXSong(n_rows=8, title="AhxZip")
    ahx.subsong.orders.set(0, 0, 1)
    ahx.set_note(0, 0, 0, "E-4", instrument=0)

    hvl = HVLSong(n_channels=4, n_rows=8, title="HvlZip")
    hvl.subsong.orders.set(0, 0, 1)
    hvl.set_note(0, 0, 0, "F-4", instrument=0)

    dmf = DMFSong(n_rows=8, title="DmfZip")
    dmf.set_note(0, 0, 0, "G-4", instrument=0)

    vt2 = VT2Song(n_rows=8, title="Vt2Zip")
    vt2.set_note(0, 0, 0, "A-4")

    gt2 = GoatTrackerSong()
    gt2.title = "Gt2Zip"
    gt2.set_note(0, 0, 0, "C-4", instrument=0)

    btm = BambooTrackerSong(n_rows=8, title="BtmZip")
    btm.set_note(0, 0, 0, "C-4", instrument=0)

    rad = RADSong()
    rad.set_note(0, 0, 0, "C-4", instrument=0)

    a2m = A2MSong(n_rows=8, title="A2mZip")
    a2m.set_note(0, 0, 0, "C-4", instrument=0)

    return [
        ("fur", ".fur", fur),
        ("ftm", ".ftm", ftm),
        ("ahx", ".ahx", ahx),
        ("hvl", ".hvl", hvl),
        ("dmf", ".dmf", dmf),
        ("vt2", ".vt2", vt2),
        ("goattracker", ".sng", gt2),
        ("btm", ".btm", btm),
        ("rad", ".rad", rad),
        ("a2m", ".a2m", a2m),
    ]


def _make_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_all_10_formats_in_gz_bz2_xz_lzma_and_zip(tmp_path: Path) -> None:
    for fmt_name, ext, song in _sample_songs():
        raw = song.to_bytes()
        containers = {
            "gzip": (f"mod{ext}.gz", gzip.compress(raw)),
            "bzip2": (f"mod{ext}.bz2", bz2.compress(raw)),
            "xz": (f"mod{ext}.xz", lzma.compress(raw, format=lzma.FORMAT_XZ)),
            "lzma": (f"mod{ext}.lzma", lzma.compress(raw, format=lzma.FORMAT_ALONE)),
            "zip": (
                f"mod_{fmt_name}.zip",
                _make_zip(
                    {
                        "README.txt": b"readme text",
                        "file_id.diz": b"bbs diz",
                        "__MACOSX/._song": b"\x00\x05\x16\x07",
                        f"nested/song{ext}": raw,
                    }
                ),
            ),
        }

        for kind, (fname, blob) in containers.items():
            # Path-based APIs
            p = tmp_path / fname
            p.write_bytes(blob)
            assert detect_format(p) == fmt_name, f"{fmt_name} via {kind} path"
            pr = probe_file(p)
            assert pr.detected_format == fmt_name
            assert pr.supported is True
            assert pr.metadata.get("container") == kind
            if kind == "zip":
                assert pr.metadata.get("archive_member") == f"nested/song{ext}"

            loaded = load_song(p)
            assert type(loaded) is type(song)
            assert loaded.diff(song) == []

            # Bytes APIs (with magic-byte detection even without outer extension except .lzma)
            hint = fname if kind == "lzma" else ""
            assert detect_format_from_bytes(blob, filename=hint) == fmt_name
            pr_b = probe_bytes(blob, filename=hint)
            assert pr_b.supported is True
            assert pr_b.detected_format == fmt_name
            assert pr_b.metadata.get("container") == kind
            loaded_b = load_song_from_bytes(blob, filename=hint)
            assert loaded_b.diff(song) == []

            # Direct Song.from_file / Song.from_bytes transparency (save() writes native format)
            direct = type(song).from_file(p)
            assert direct.diff(song) == []
            out_native = tmp_path / f"resaved_{fmt_name}_{kind}{ext}"
            direct.save(out_native)
            assert out_native.read_bytes() == raw


def test_stream_position_preserved_and_non_seekable_streams() -> None:
    fur = FurnaceSong(n_rows=8, title="StreamTest")
    fur.set_note(0, 0, 0, "C-4", instrument=0)
    raw = fur.to_bytes()
    gz_blob = gzip.compress(raw)
    zip_blob = _make_zip({"notes.nfo": b"hello", "tune.fur": raw})

    for blob in (gz_blob, zip_blob):
        stream = io.BytesIO(b"XXXX" + blob)
        stream.seek(4)
        assert detect_format(stream) == "fur"
        assert stream.tell() == 4

        pr = probe_file(stream, filename="archive.bin")
        assert pr.supported is True
        assert pr.detected_format == "fur"
        assert pr.path == "archive.bin"
        assert stream.tell() == 4

        song = load_song(stream)
        assert isinstance(song, FurnaceSong)
        assert song.title == "StreamTest"

    # Non-seekable stream works cleanly with load_song and detect_format
    class _Pipe(io.RawIOBase):
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)

        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return False

        def read(self, size: int = -1) -> bytes:
            return self._buf.read(size)

    loaded = load_song(_Pipe(gz_blob))  # type: ignore[arg-type]
    assert isinstance(loaded, FurnaceSong)
    assert loaded.title == "StreamTest"


def test_decompression_bomb_protection_and_bounded_memory(tmp_path: Path) -> None:
    # 4 MiB of zeros compresses to ~4 KB, then blows past a 64 KiB cap immediately.
    bomb_payload = b"\x00" * (4 * 1024 * 1024)
    cap = 64 * 1024

    bombs = {
        "gzip": gzip.compress(bomb_payload),
        "bzip2": bz2.compress(bomb_payload),
        "xz": lzma.compress(bomb_payload, format=lzma.FORMAT_XZ),
        "zip": _make_zip({"bomb.fur": bomb_payload}),
    }

    for kind, blob in bombs.items():
        # Seekable stream position must be restored even on bomb failure
        s = io.BytesIO(blob)
        pr = probe_file(s, max_decompressed_bytes=cap)
        assert pr.supported is False
        assert pr.metadata.get("container") == kind
        assert any("exceeds maximum" in e.lower() for e in pr.errors)
        assert s.tell() == 0

        assert detect_format(s, max_decompressed_bytes=cap) is None
        assert s.tell() == 0

        with pytest.raises(FormatError, match="exceeds maximum"):
            load_song_from_bytes(blob, max_decompressed_bytes=cap)

        p = tmp_path / f"bomb.{kind}"
        p.write_bytes(blob)
        with pytest.raises(FormatError, match="exceeds maximum"):
            load_song(p, max_decompressed_bytes=cap)


def test_multi_module_and_invalid_zip_archives() -> None:
    s1 = FurnaceSong(n_rows=8, title="One").to_bytes()
    s2 = FTMSong(n_rows=8, title="Two").to_bytes()

    multi_zip = _make_zip({"a.fur": s1, "b.ftm": s2, "readme.txt": b"hi"})
    pr = probe_bytes(multi_zip)
    assert pr.supported is False
    assert pr.metadata.get("container") == "zip"
    assert any("multi-module" in e.lower() for e in pr.errors)
    assert detect_format_from_bytes(multi_zip) is None
    with pytest.raises(UnsupportedFormatError, match="Multi-module ZIP"):
        load_song_from_bytes(multi_zip)

    # Empty / metadata-only zip
    meta_only_zip = _make_zip({"README.md": b"hi", "FILE_ID.DIZ": b"yo", "cover.png": b"\x89PNG"})
    pr_empty = probe_bytes(meta_only_zip)
    assert pr_empty.supported is False
    with pytest.raises(FormatError, match="no module files"):
        load_song_from_bytes(meta_only_zip)

    # Corrupt containers raise FormatError (never raw zlib/zipfile/lzma errors)
    for bad, fname in (
        (b"\x1f\x8b\x08\x00corrupt_gzip", "bad.gz"),
        (b"BZh9corrupt_bzip2", "bad.bz2"),
        (b"\xfd7zXZ\x00corrupt_xz", "bad.xz"),
        (b"PK\x03\x04corrupt_zip", "bad.zip"),
    ):
        pr_bad = probe_bytes(bad, filename=fname)
        assert pr_bad.supported is False
        assert pr_bad.errors
        with pytest.raises(FormatError):
            load_song_from_bytes(bad, filename=fname)


def test_nested_container_not_recursively_unwrapped() -> None:
    fur = FurnaceSong(n_rows=8, title="Nested").to_bytes()
    double_gz = gzip.compress(gzip.compress(fur))
    assert detect_format_from_bytes(double_gz) is None
    pr = probe_bytes(double_gz)
    assert pr.supported is False
    with pytest.raises(FormatError):
        load_song_from_bytes(double_gz)


def test_persona_container_regressions(tmp_path: Path) -> None:
    import os
    import tracemalloc

    # P1 #1 / P4 #2 / P4 #4: Streaming container unwrap bounds peak memory on huge incompressible gzip
    big_gz = tmp_path / "big_2mib.fur.gz"
    with gzip.open(big_gz, "wb", compresslevel=1) as fh:
        fh.write(os.urandom(2 * 1024 * 1024))
    cap = 65536
    tracemalloc.start()
    try:
        with pytest.raises(FormatError, match="exceeds maximum"):
            load_song(big_gz, max_decompressed_bytes=cap)
        pr_big = probe_file(big_gz, max_decompressed_bytes=cap)
        assert pr_big.supported is False and pr_big.metadata.get("container") == "gzip"
        assert detect_format(big_gz, max_decompressed_bytes=cap) is None
        with pytest.raises(FormatError, match="exceeds maximum"):
            FurnaceSong.from_file(big_gz, max_decompressed_bytes=cap)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024, f"Expected streaming bounded memory (<1 MiB), got {peak:,} bytes"

    # P4 #2: Non-seekable gzip stream streams incrementally without buffering whole stream
    class _StreamingPipe(io.RawIOBase):
        def __init__(self, payload: bytes) -> None:
            self._buf = io.BytesIO(payload)
            self.bytes_read = 0

        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return False

        def read(self, size: int = -1) -> bytes:
            chunk = self._buf.read(size)
            self.bytes_read += len(chunk)
            return chunk

    raw_big = big_gz.read_bytes()
    pipe = _StreamingPipe(raw_big)
    with pytest.raises(FormatError, match="exceeds maximum"):
        load_song(pipe, max_decompressed_bytes=cap)  # type: ignore[arg-type]
    assert pipe.bytes_read < len(raw_big) // 2

    # P1 #2 / P3 #6: Song.from_bytes accepts max_decompressed_bytes
    with pytest.raises(FormatError, match="exceeds maximum"):
        FurnaceSong.from_bytes(raw_big, max_decompressed_bytes=cap)

    # P1 #4: Gzip RFC 1952 FNAME fallback when outer filename lacks a module extension
    buf = io.BytesIO()
    with gzip.GzipFile(filename="broken.vt2", mode="wb", fileobj=buf, mtime=0) as gz:
        gz.write(b"not a valid vt2\n")
    gz_named = buf.getvalue()
    assert detect_format_from_bytes(gz_named, filename="archive.gz") == "vt2"
    assert detect_format_from_bytes(gz_named, filename="archive.bin") == "vt2"

    # P1 #5: VT2 file with >4 KiB leading whitespace probes and loads consistently
    vt2_bytes = VT2Song(n_rows=8, title="PadVT2").to_bytes()
    padded_vt2 = tmp_path / "padded.vt2"
    padded_vt2.write_bytes(b"\n" * 4500 + vt2_bytes)
    assert detect_format(padded_vt2) == "vt2"
    assert probe_file(padded_vt2).supported is True
    assert load_song(padded_vt2).title == "PadVT2"

    # P1 #6: Windows backslash directory entry in ZIP is ignored as directory
    win_zip = _make_zip({"subdir\\": b""})
    pr_win = probe_bytes(win_zip, filename="only_dir.zip")
    assert pr_win.supported is False
    assert any("no module files" in e.lower() for e in pr_win.errors)


def _make_raw_zip(entries: list[tuple[bytes, int, int, bytes]]) -> bytes:
    """Build a raw ZIP archive from ``(filename_bytes, flag_bits, compress_type, compressed_payload)`` tuples."""
    import struct
    import zlib

    local_parts: list[bytes] = []
    cd_parts: list[bytes] = []
    offset = 0
    for fname_b, flags, ctype, comp in entries:
        crc = zlib.crc32(comp) & 0xFFFFFFFF
        uncomp_size = len(comp) if ctype == zipfile.ZIP_STORED else 16
        lfh = struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\x03\x04",
            63,
            flags,
            ctype,
            0,
            0,
            crc,
            len(comp),
            uncomp_size,
            len(fname_b),
            0,
        )
        local_parts.append(lfh + fname_b + comp)
        cd = struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\x01\x02",
            63,
            63,
            flags,
            ctype,
            0,
            0,
            crc,
            len(comp),
            uncomp_size,
            len(fname_b),
            0,
            0,
            0,
            0,
            0,
            offset,
        )
        cd_parts.append(cd + fname_b)
        offset += len(lfh) + len(fname_b) + len(comp)
    cd_blob = b"".join(cd_parts)
    eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, len(entries), len(entries), len(cd_blob), offset, 0)
    return b"".join(local_parts) + cd_blob + eocd


def test_v110_audit_lzma_zstd_dict_bombs_and_zip_exceptions(tmp_path: Path) -> None:
    import struct
    import zlib

    cap = 65536

    # 1a. 56-byte .xz bomb with LZMA2 prop=39 (3 GiB dict) blocked without allocation
    stream_flags = b"\x00\x00"
    xz_hdr = b"\xfd7zXZ\x00" + stream_flags + struct.pack("<I", zlib.crc32(stream_flags) & 0xFFFFFFFF)
    bh_body = bytes([2, 0x00, 0x21, 0x01, 39, 0, 0, 0])
    xz_bomb = xz_hdr + bh_body + struct.pack("<I", zlib.crc32(bh_body) & 0xFFFFFFFF) + b"\x00" * 20
    assert detect_format_from_bytes(xz_bomb, max_decompressed_bytes=cap) is None
    pr_xz = probe_bytes(xz_bomb, max_decompressed_bytes=cap)
    assert pr_xz.supported is False and pr_xz.metadata.get("container") == "xz"
    assert any("exceeds maximum" in e.lower() for e in pr_xz.errors)
    with pytest.raises(FormatError, match="exceeds maximum"):
        load_song_from_bytes(xz_bomb, max_decompressed_bytes=cap)

    # 1b. 25-byte raw .lzma bomb with 256 MiB dictionary
    lzma_bomb = struct.pack("<BIQ", 0x5D, 256 * 1024 * 1024, 16) + b"\x00" * 12
    assert detect_format_from_bytes(lzma_bomb, filename="bomb.lzma", max_decompressed_bytes=cap) is None
    pr_lz = probe_bytes(lzma_bomb, filename="bomb.lzma", max_decompressed_bytes=cap)
    assert pr_lz.supported is False and pr_lz.metadata.get("container") == "lzma"
    with pytest.raises(FormatError, match="exceeds maximum"):
        load_song_from_bytes(lzma_bomb, filename="bomb.lzma", max_decompressed_bytes=cap)

    # 1c. ZIP_LZMA with dict_size=0x7FFFFFFF (2 GiB) — both single-member and multi-member disambiguation
    lzma_zip_payload = struct.pack("<BBHBI", 9, 20, 5, 0x5D, 0x7FFFFFFF) + b"\x00" * 16
    zip_lzma_bomb = _make_raw_zip([(b"bomb.fur", 0, zipfile.ZIP_LZMA, lzma_zip_payload)])
    assert detect_format_from_bytes(zip_lzma_bomb, max_decompressed_bytes=cap) is None
    pr_zl = probe_bytes(zip_lzma_bomb, max_decompressed_bytes=cap)
    assert pr_zl.supported is False and pr_zl.metadata.get("container") == "zip"
    with pytest.raises(FormatError, match="exceeds maximum"):
        load_song_from_bytes(zip_lzma_bomb, max_decompressed_bytes=cap)

    fur_raw = FurnaceSong(n_rows=8, title="SafeMember").to_bytes()
    multi_lzma_zip = _make_raw_zip(
        [
            (b"bomb.bin", 0, zipfile.ZIP_LZMA, lzma_zip_payload),
            (b"safe.fur", 0, zipfile.ZIP_STORED, fur_raw),
        ]
    )
    loaded_safe = load_song_from_bytes(multi_lzma_zip, max_decompressed_bytes=cap)
    assert isinstance(loaded_safe, FurnaceSong) and loaded_safe.title == "SafeMember"

    # 1d. ZIP_ZSTANDARD (method 93) with windowLog=27 (128 MiB window) rejected before decoder allocation
    # Frame magic (FD2FB528), FHD=0x00 (single_segment=0), Window_Descriptor=(17<<3)=0x88 -> 1<<(10+17)=128 MiB
    zstd_bomb_payload = struct.pack("<IBB", 0xFD2FB528, 0x00, 17 << 3) + b"\x00" * 10
    zip_zstd_bomb = _make_raw_zip([(b"bomb.fur", 0, 93, zstd_bomb_payload)])
    assert detect_format_from_bytes(zip_zstd_bomb, max_decompressed_bytes=cap) is None
    pr_zs = probe_bytes(zip_zstd_bomb, max_decompressed_bytes=cap)
    assert pr_zs.supported is False and pr_zs.metadata.get("container") == "zip"
    with pytest.raises(FormatError, match="exceeds maximum"):
        load_song_from_bytes(zip_zstd_bomb, max_decompressed_bytes=cap)

    # 1e. Concatenated multi-stream .xz decompresses cleanly
    mid = len(fur_raw) // 2
    multi_xz = lzma.compress(fur_raw[:mid], format=lzma.FORMAT_XZ) + lzma.compress(fur_raw[mid:], format=lzma.FORMAT_XZ)
    assert load_song_from_bytes(multi_xz).title == "SafeMember"

    # 2. Four malformed ZIP stdlib exceptions normalized cleanly (never leak UnicodeDecodeError/ValueError/LZMAError/ZstdError)
    # 2a. Invalid UTF-8 filename with UTF-8 flag 0x0800 -> UnicodeDecodeError
    bad_utf8_zip = _make_raw_zip([(b"\xff\xfe.fur", 0x0800, zipfile.ZIP_STORED, fur_raw)])
    # 2b. Malformed EOCD causing negative seek -> ValueError
    neg_seek_zip = b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 1, 1, 1000, 0, 0)
    # 2c. Corrupt ZIP_LZMA properties byte >= 225 -> LZMAError
    bad_lzma_props_zip = _make_raw_zip(
        [(b"bad.fur", 0, zipfile.ZIP_LZMA, struct.pack("<BBHBI", 9, 20, 5, 250, 4096) + b"\x00" * 8)]
    )
    # 2d. Corrupt ZIP_ZSTANDARD payload (small valid window, corrupt frame body)
    bad_zstd_zip = _make_raw_zip([(b"bad.fur", 0, 93, struct.pack("<IBB", 0xFD2FB528, 0x00, 0x00) + b"\xff" * 8)])

    for malformed in (bad_utf8_zip, neg_seek_zip, bad_lzma_props_zip, bad_zstd_zip):
        assert detect_format_from_bytes(malformed) is None
        pr_m = probe_bytes(malformed)
        assert pr_m.supported is False and pr_m.metadata.get("container") == "zip"
        with pytest.raises(FormatError):
            load_song_from_bytes(malformed)

    # 4. Non-seekable stream probe_file() preserves container metadata on decompression errors/bombs
    class _Pipe(io.RawIOBase):
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)

        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return False

        def read(self, size: int = -1) -> bytes:
            return self._buf.read(size)

    pr_pipe = probe_file(_Pipe(xz_bomb), max_decompressed_bytes=cap)  # type: ignore[arg-type]
    assert pr_pipe.supported is False
    assert pr_pipe.metadata.get("container") == "xz"


def test_v110_audit_posix_fifo_uncompressed_and_large_compressed(tmp_path: Path) -> None:
    import os
    import sys
    import threading

    from pulseroll import FurnaceInstrument, detect_instrument_format, load_instrument, probe_instrument

    if sys.platform == "win32" or not hasattr(os, "mkfifo"):
        pytest.skip("POSIX FIFOs only")

    # Uncompressed module and instrument through FIFO (must not raise UnsupportedOperation)
    fur = FurnaceSong(n_rows=8, title="FifoRaw")
    fur.compressed = False
    raw_fur = fur.to_bytes()
    fui = FurnaceInstrument(name="FifoInst")
    raw_fui = fui.to_bytes()

    # >4 KiB compressed gzip module and instrument through FIFO (must not double-open / deadlock)
    from pulseroll import FurnaceSample

    big_fur = FurnaceSong(n_rows=8, title="FifoBigGz")
    big_fur.compressed = False
    big_fur.samples = [FurnaceSample(name="Noise", depth=8, raw_payload=os.urandom(6000))]
    big_gz_fur = gzip.compress(big_fur.to_bytes(), compresslevel=1)
    assert len(big_gz_fur) > 4096

    # >4 KiB compressed .fui.gz (large random raw_features block)
    from pulseroll._binary import RawBlock
    from pulseroll.formats.furnace.instruments import RawFeatureBlock

    big_fui = FurnaceInstrument(
        name="FifoBigFui",
        raw_features=[RawFeatureBlock(code=b"ZZ", raw=RawBlock.capture(b"ZZ", os.urandom(6000), expected_len=6000))],
    )
    big_gz_fui = gzip.compress(big_fui.to_bytes(), compresslevel=1)
    assert len(big_gz_fui) > 4096

    def _run_fifo(name: str, payload: bytes, fn) -> object:
        fifo = tmp_path / name
        os.mkfifo(fifo)

        def _writer() -> None:
            try:
                with open(fifo, "wb") as wf:
                    wf.write(payload)
            except BrokenPipeError:
                pass

        t = threading.Thread(target=_writer, daemon=True)
        t.start()
        res = fn(fifo)
        t.join(timeout=3.0)
        assert not t.is_alive(), f"FIFO operation {name} deadlocked!"
        return res

    loaded_raw = _run_fifo("raw.fur", raw_fur, load_song)
    assert isinstance(loaded_raw, FurnaceSong) and loaded_raw.title == "FifoRaw"
    loaded_direct = _run_fifo("direct.fur", raw_fur, FurnaceSong.from_file)
    assert isinstance(loaded_direct, FurnaceSong) and loaded_direct.title == "FifoRaw"
    loaded_fui = _run_fifo("raw.fui", raw_fui, load_instrument)
    assert isinstance(loaded_fui, FurnaceInstrument) and loaded_fui.name == "FifoInst"

    assert _run_fifo("big_det.fur.gz", big_gz_fur, detect_format) == "fur"
    pr_big = _run_fifo("big_pr.fur.gz", big_gz_fur, probe_file)
    assert pr_big.supported is True and pr_big.detected_format == "fur" and pr_big.metadata.get("container") == "gzip"
    ld_big = _run_fifo("big_ld.fur.gz", big_gz_fur, load_song)
    assert isinstance(ld_big, FurnaceSong) and ld_big.title == "FifoBigGz"

    assert _run_fifo("big_det.fui.gz", big_gz_fui, detect_instrument_format) == "fui"
    pr_fui = _run_fifo("big_pr.fui.gz", big_gz_fui, probe_instrument)
    assert pr_fui.supported is True and pr_fui.detected_format == "fui" and pr_fui.metadata.get("container") == "gzip"
    ld_fui = _run_fifo("big_ld.fui.gz", big_gz_fui, load_instrument)
    assert isinstance(ld_fui, FurnaceInstrument) and ld_fui.name == "FifoBigFui"

