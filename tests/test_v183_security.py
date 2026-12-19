"""Security & resource-budget regression tests for v1.8.3 (issues #268 and #269)."""

from __future__ import annotations

import gzip
import io
import json
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest

import pulseroll
from pulseroll import (
    DEFAULT_HTML_MAX_HTML_BYTES,
    DEFAULT_HTML_MAX_PATTERN_CELLS,
    DEFAULT_HTML_MAX_TOTAL_NOTES,
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    DEFAULT_MAX_INPUT_BYTES,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPSGConfig,
    ArkosSong,
    Effect,
    FormatError,
    FTMInstrument,
    FTMSong,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceSong,
    FurnaceWavetable,
    SBIInstrument,
    SF2OrderList,
    SF2OrderStep,
    SF2Song,
    arkos_effect,
    detect_format,
    detect_format_from_bytes,
    detect_instrument_format,
    detect_instrument_format_from_bytes,
    load_instrument,
    load_instrument_from_bytes,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
    probe_instrument,
    probe_instrument_bytes,
    song_to_html,
)
from pulseroll import _containers
from pulseroll.cli import main as cli_main

_JSON_TAG_RE = re.compile(
    r'<script type="application/json" id="pulseroll-report-data">(.*?)</script>',
    re.DOTALL,
)
_SVG_RE = re.compile(r"<svg\b.*?</svg>", re.DOTALL)


class _NonSeekableBytes(io.RawIOBase):
    """Non-seekable stream simulating a POSIX pipe or stdin."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def read(self, size: int = -1) -> bytes:
        if self._pos >= len(self._data):
            return b""
        if size is None or size < 0:
            out = self._data[self._pos :]
            self._pos = len(self._data)
            return out
        out = self._data[self._pos : self._pos + size]
        self._pos += len(out)
        return out


def _make_zip_with_n_entries(n: int, *, payload: bytes = b"x") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for i in range(n):
            zf.writestr(f"e{i:04d}.txt", payload)
    return buf.getvalue()


def _make_forged_eocd_zip(actual_entries: int, declared_entries: int) -> bytes:
    """Build a valid-structure ZIP whose EOCD lies about entries_total."""
    raw = bytearray(_make_zip_with_n_entries(actual_entries))
    eocd = raw.rfind(b"PK\x05\x06")
    assert eocd >= 0
    # Overwrite entries_disk and entries_total with a smaller forged value
    struct.pack_into("<HH", raw, eocd + 8, declared_entries, declared_entries)
    return bytes(raw)


def _make_zip64_archive(
    *,
    declared_entries: int = 1,
    declared_cd_size: int | None = None,
    payload_name: str = "demo.ftm",
    payload: bytes = b"",
) -> bytes:
    """Construct a minimal ZIP64 archive (optionally with crafted ZIP64 EOCD counts/sizes)."""
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    local_hdr = struct.pack(
        "<4sHHHHHIIIHH",
        b"PK\x03\x04",
        45,
        0,
        0,
        0,
        0,
        crc,
        len(payload),
        len(payload),
        len(payload_name),
        0,
    ) + payload_name.encode("ascii") + payload
    cd_offset = len(local_hdr)
    cd_entry = struct.pack(
        "<4sHHHHHHIIIHHHHHII",
        b"PK\x01\x02",
        45,
        45,
        0,
        0,
        0,
        0,
        crc,
        len(payload),
        len(payload),
        len(payload_name),
        0,
        0,
        0,
        0,
        0,
        0,
    ) + payload_name.encode("ascii")
    cd_size = len(cd_entry) if declared_cd_size is None else declared_cd_size
    z64_eocd_offset = cd_offset + len(cd_entry)
    z64_eocd = struct.pack(
        "<4sQHHIIQQQQ",
        b"PK\x06\x06",
        44,
        45,
        45,
        0,
        0,
        declared_entries,
        declared_entries,
        cd_size,
        cd_offset,
    )
    z64_loc = struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_eocd_offset, 1)
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        0xFFFF,
        0xFFFF,
        0xFFFFFFFF,
        0xFFFFFFFF,
        0,
    )
    return local_hdr + cd_entry + z64_eocd + z64_loc + eocd


# ---------------------------------------------------------------------------
# #268.1 — Pre-index ZIP & ZIP64 central-directory metadata bounds
# ---------------------------------------------------------------------------


def test_268_1_zip_metadata_rejected_before_zipfile_indexing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Excessive entry counts, forged EOCD counts, oversized CDs, and ZIP64 bombs reject BEFORE ZipFile."""
    # Build all test archives BEFORE monkeypatching zipfile.ZipFile
    too_many = _make_zip_with_n_entries(8)
    zip_path = tmp_path / "too_many.zip"
    zip_path.write_bytes(too_many)
    forged = _make_forged_eocd_zip(actual_entries=6, declared_entries=1)
    big_cd = _make_zip_with_n_entries(4)
    z64_many = _make_zip64_archive(declared_entries=500, declared_cd_size=64)
    z64_big_cd = _make_zip64_archive(declared_entries=1, declared_cd_size=10_000)

    monkeypatch.setattr(_containers, "_MAX_ZIP_ENTRIES", 5)
    monkeypatch.setattr(_containers, "_MAX_ZIP_CD_BYTES", 512)

    def _forbid_zipfile(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("zipfile.ZipFile must NOT be constructed when pre-index validation fails")

    monkeypatch.setattr(zipfile, "ZipFile", _forbid_zipfile)

    # 1. Declared entry count exceeds limit (bytes, path, seekable stream, non-seekable stream)
    with pytest.raises(FormatError, match="too many entries|metadata size"):
        load_song_from_bytes(too_many, filename="too_many.zip")
    with pytest.raises(FormatError, match="too many entries|metadata size"):
        load_song(zip_path)
    with pytest.raises(FormatError, match="too many entries|metadata size"):
        load_song(io.BytesIO(too_many), filename="too_many.zip")
    with pytest.raises(FormatError, match="too many entries|metadata size"):
        load_song(_NonSeekableBytes(too_many), filename="too_many.zip")  # type: ignore[arg-type]

    # 2. Forged EOCD entries_total=1 hiding 6 actual PK\x01\x02 records (fits inside 512 B CD cap!)
    monkeypatch.setattr(_containers, "_MAX_ZIP_CD_BYTES", 4096)
    with pytest.raises(FormatError, match="too many entries"):
        load_song_from_bytes(forged, filename="forged.zip")

    # 3. Oversized central directory bytes rejected before indexing
    monkeypatch.setattr(_containers, "_MAX_ZIP_ENTRIES", 100)
    monkeypatch.setattr(_containers, "_MAX_ZIP_CD_BYTES", 128)
    with pytest.raises(FormatError, match="central directory exceeds maximum allowed metadata size"):
        load_song_from_bytes(big_cd, filename="big_cd.zip")

    # 4. ZIP64 crafted excessive entry count and oversized CD rejected before indexing
    with pytest.raises(FormatError, match="too many entries"):
        load_song_from_bytes(z64_many, filename="z64_many.zip")

    with pytest.raises(FormatError, match="central directory exceeds maximum allowed metadata size"):
        load_song_from_bytes(z64_big_cd, filename="z64_big.zip")


def test_268_1_benign_zip64_and_standard_zip_load_cleanly(tmp_path: Path) -> None:
    """Valid standard ZIP and ZIP64 archives continue to load cleanly under pre-index validation."""
    ftm = FTMSong(n_rows=8, title="ZipOK")
    ftm_bytes = ftm.to_bytes()

    # Standard ZIP
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("demo.ftm", ftm_bytes)
    loaded = load_song_from_bytes(buf.getvalue(), filename="demo.zip")
    assert loaded.FORMAT_NAME == "ftm"
    assert loaded.title == "ZipOK"

    # Valid ZIP64
    z64_raw = _make_zip64_archive(declared_entries=1, payload_name="demo.ftm", payload=ftm_bytes)
    z64_path = tmp_path / "demo64.zip"
    z64_path.write_bytes(z64_raw)
    loaded64 = load_song(z64_path)
    assert loaded64.FORMAT_NAME == "ftm"
    assert loaded64.title == "ZipOK"


# ---------------------------------------------------------------------------
# #268.2 — Consistent max_input_bytes across all public song & instrument APIs
# ---------------------------------------------------------------------------


def test_268_2_max_input_bytes_boundary_and_semantic_distinction(tmp_path: Path) -> None:
    """Exact-boundary passes, over-limit rejects across paths/streams/bytes; distinct from max_decompressed_bytes."""
    assert DEFAULT_MAX_INPUT_BYTES == 64 * 1024 * 1024
    assert DEFAULT_MAX_DECOMPRESSED_BYTES == 64 * 1024 * 1024

    ftm = FTMSong(n_rows=8, title="CapTest")
    raw = ftm.to_bytes()
    exact = len(raw)
    song_path = tmp_path / "cap.ftm"
    song_path.write_bytes(raw)

    # Exact boundary succeeds across all song APIs
    assert load_song(song_path, max_input_bytes=exact).title == "CapTest"
    assert load_song(io.BytesIO(raw), filename="cap.ftm", max_input_bytes=exact).title == "CapTest"
    assert load_song(_NonSeekableBytes(raw), filename="cap.ftm", max_input_bytes=exact).title == "CapTest"  # type: ignore[arg-type]
    assert load_song_from_bytes(raw, filename="cap.ftm", max_input_bytes=exact).title == "CapTest"
    assert FTMSong.from_file(song_path, max_input_bytes=exact).title == "CapTest"
    assert FTMSong.from_bytes(raw, max_input_bytes=exact).title == "CapTest"
    assert probe_file(song_path, max_input_bytes=exact).supported is True
    assert probe_bytes(raw, max_input_bytes=exact).supported is True
    assert detect_format(song_path, max_input_bytes=exact) == "ftm"
    assert detect_format_from_bytes(raw, max_input_bytes=exact) == "ftm"

    # Over-limit (exact - 1) rejects cleanly across paths, seekable/non-seekable streams, bytes/bytearray/memoryview
    over = exact - 1
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song(song_path, max_input_bytes=over)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song(io.BytesIO(raw), filename="cap.ftm", max_input_bytes=over)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song(_NonSeekableBytes(raw), filename="cap.ftm", max_input_bytes=over)  # type: ignore[arg-type]
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song_from_bytes(bytearray(raw), filename="cap.ftm", max_input_bytes=over)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song_from_bytes(memoryview(raw), filename="cap.ftm", max_input_bytes=over)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        FTMSong.from_file(song_path, max_input_bytes=over)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        FTMSong.from_bytes(raw, max_input_bytes=over)
    assert probe_file(song_path, max_input_bytes=over).supported is False
    assert probe_bytes(raw, max_input_bytes=over).supported is False
    assert detect_format_from_bytes(raw, max_input_bytes=over) is None

    # Instrument APIs: exact boundary passes, over-limit rejects (including tiny cap < 1024 B on non-seekable stream!)
    sbi = SBIInstrument(name="Lead")
    sbi_raw = sbi.to_bytes()
    sbi_exact = len(sbi_raw)
    sbi_path = tmp_path / "lead.sbi"
    sbi_path.write_bytes(sbi_raw)

    assert load_instrument(sbi_path, max_input_bytes=sbi_exact).name == "Lead"
    assert load_instrument_from_bytes(sbi_raw, max_input_bytes=sbi_exact).name == "Lead"
    assert SBIInstrument.from_file(sbi_path, max_input_bytes=sbi_exact).name == "Lead"
    assert SBIInstrument.from_bytes(sbi_raw, max_input_bytes=sbi_exact).name == "Lead"
    assert probe_instrument(sbi_path, max_input_bytes=sbi_exact).supported is True
    assert probe_instrument_bytes(sbi_raw, max_input_bytes=sbi_exact).supported is True
    assert detect_instrument_format(sbi_path, max_input_bytes=sbi_exact) == "sbi"
    assert detect_instrument_format_from_bytes(sbi_raw, max_input_bytes=sbi_exact) == "sbi"

    sbi_over = sbi_exact - 1
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_instrument(sbi_path, max_input_bytes=sbi_over)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_instrument(_NonSeekableBytes(sbi_raw), filename="lead.sbi", max_input_bytes=sbi_over)  # type: ignore[arg-type]
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_instrument_from_bytes(sbi_raw, max_input_bytes=sbi_over)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        SBIInstrument.from_file(sbi_path, max_input_bytes=sbi_over)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        SBIInstrument.from_bytes(sbi_raw, max_input_bytes=sbi_over)
    assert probe_instrument(sbi_path, max_input_bytes=sbi_over).supported is False
    assert probe_instrument_bytes(sbi_raw, max_input_bytes=sbi_over).supported is False
    assert detect_instrument_format(sbi_path, max_input_bytes=sbi_over) is None
    assert detect_instrument_format_from_bytes(sbi_raw, max_input_bytes=sbi_over) is None

    # Semantic distinction: compressed .gz where len(gz) < len(raw)
    ftm_big = FTMSong(n_rows=64, title="Compressible" * 3)
    for r in range(64):
        ftm_big.set_cell(0, r, 0, note="C-4", instrument=0)
    raw_big = ftm_big.to_bytes()
    gz_big = gzip.compress(raw_big)
    assert len(gz_big) < len(raw_big)

    # Passes when raw fits max_input_bytes and uncompressed fits max_decompressed_bytes
    s_ok = load_song_from_bytes(
        gz_big,
        filename="comp.ftm.gz",
        max_input_bytes=len(gz_big),
        max_decompressed_bytes=len(raw_big),
    )
    assert s_ok.FORMAT_NAME == "ftm"

    # Fails max_input_bytes even when max_decompressed_bytes is huge (both bytes & non-seekable stream)
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song_from_bytes(
            gz_big,
            filename="comp.ftm.gz",
            max_input_bytes=len(gz_big) - 1,
            max_decompressed_bytes=1024 * 1024,
        )
    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song(
            _NonSeekableBytes(gz_big),  # type: ignore[arg-type]
            filename="comp.ftm.gz",
            max_input_bytes=len(gz_big) - 1,
            max_decompressed_bytes=1024 * 1024,
        )

    # Fails max_decompressed_bytes even when max_input_bytes is huge
    with pytest.raises(FormatError, match="decompressed size"):
        load_song_from_bytes(
            gz_big,
            filename="comp.ftm.gz",
            max_input_bytes=1024 * 1024,
            max_decompressed_bytes=len(raw_big) - 1,
        )


# ---------------------------------------------------------------------------
# #268 — Host isolation static & isolated-subprocess adversarial audit
# ---------------------------------------------------------------------------


def test_268_host_isolation_no_unsafe_primitives_in_library() -> None:
    """Verify pulseroll source contains zero host-execution, network, or unsafe DOM sinks."""
    src_root = Path(__file__).resolve().parent.parent / "src" / "pulseroll"
    forbidden = re.compile(
        r"\b(?:eval|exec|__import__)\s*\(|"
        r"\b(?:subprocess|urllib|socket|ctypes|cffi)\b|"
        r"\bos\.(?:system|popen)\b|"
        r"\bpickle\.loads\b|"
        r"\.(?:innerHTML|outerHTML)\b|"
        r"\b(?:insertAdjacentHTML|document\.write)\b"
    )
    hits: list[str] = []
    for py_file in sorted(src_root.rglob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), start=1):
            if forbidden.search(line):
                hits.append(f"{py_file.name}:{line_no}: {line.strip()}")
    assert hits == [], f"Unexpected unsafe API reference(s): {hits}"


def test_268_isolated_subprocess_malformed_inputs_zero_host_side_effects() -> None:
    """Run adversarial malformed payloads in an isolated subprocess with network/subprocess/write blocked."""
    script = """
import builtins, os, socket, subprocess, sys
import pulseroll

def _blocked(*_a, **_kw):
    raise RuntimeError("FORBIDDEN_HOST_OPERATION")

socket.socket = _blocked
subprocess.Popen = _blocked
os.system = _blocked

_orig_open = builtins.open
def _ro_open(file, mode="r", *a, **kw):
    if any(ch in mode for ch in ("w", "a", "x", "+")):
        raise RuntimeError(f"FORBIDDEN_WRITE: {file!r} {mode!r}")
    return _orig_open(file, mode, *a, **kw)
builtins.open = _ro_open

samples = [
    ("bad.fur", b"-Furnace module-\\x00" + b"\\xff" * 64),
    ("bad.ftm", b"FamiTracker Module\\x00\\x00\\x04\\x00" + b"\\xff" * 40),
    ("bad.sf2", b"\\x00\\x10\\x37\\x13" + b"\\xff" * 128),
    ("bad.aks", b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><song>&xxe;</song>'),
    ("bad.zip", b"PK\\x03\\x04" + b"\\x00" * 100),
    ("bad.gz", b"\\x1f\\x8b\\x08\\x00" + b"\\xff" * 40),
    ("bad.sng", b"GTS5" + b"\\xff" * 64),
    ("bad.dmf", b"\\x78\\x9c\\xff\\xff"),
    ("bad.uge", b"\\x06\\x00\\x00\\x00" + b"\\xff" * 40),
    ("bad.btm", b"BambooTrackerMod" + b"\\xff" * 40),
    ("bad.rad", b"RAD by REALiTY!!" + b"\\x21" + b"\\xff" * 40),
    ("bad.a2m", b"_A2module_" + b"\\x0e\\x00" + b"\\xff" * 40),
    ("bad.ahx", b"THX\\x01" + b"\\xff" * 40),
    ("bad.vt2", b"[Module]\\nVortexTrackerII=1\\n[Pattern0]\\n" + b"X" * 200),
    ("bad.lsdsng", b"\\xff" * 512),
]

for name, blob in samples:
    pr = pulseroll.probe_bytes(blob, filename=name, max_input_bytes=4096, max_decompressed_bytes=4096)
    assert isinstance(pr.supported, bool)
    try:
        song = pulseroll.load_song_from_bytes(blob, filename=name, max_input_bytes=4096, max_decompressed_bytes=4096)
    except (pulseroll.PulserollError, ValueError):
        continue
    # If a permissive parser accepted anything, exercise the downstream pipeline safely too
    pulseroll.get_loop_info(song, max_steps=1000)
    pulseroll.lint_song(song, "general")
    song.to_json(include_timing=True)
    song.to_html(max_steps=1000, max_notes=100, max_pattern_cells=500, max_html_bytes=512_000)

print("ISOLATED_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Isolated audit failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "ISOLATED_OK" in proc.stdout


# ---------------------------------------------------------------------------
# #269 — HTML report shared-pattern dedup, aggregate budgets & XSS/CSP audit
# ---------------------------------------------------------------------------


def test_269_html_shared_pattern_deduplication_and_transpose_preservation() -> None:
    """Repeated patterns are stored once in sub.tracks while preserving per-order transposes."""
    s = SF2Song(n_rows=16, tempo_ticks=6)
    s.set_note(0, 0, 0, "C-4", instrument=0, effect="C00")
    s.set_note(0, 4, 0, "E-4", instrument=0, effect="C00")
    s.set_note(0, 8, 0, "G-4", instrument=0, effect="C00")
    # Reuse sequence 0 across 64 orders with varying transposes on channel 0
    steps = [SF2OrderStep(sequence=0, transpose=(i % 12)) for i in range(64)]
    s.set_order_list(0, SF2OrderList(steps=steps, loop_step=0))

    doc = song_to_html(s, include_piano_roll=False, include_instruments=False)
    m = _JSON_TAG_RE.search(doc)
    assert m is not None
    payload = json.loads(m.group(1))
    sub = payload["subsongs"][0]

    # Shared track 0 stored ONCE, not repeated 64 times!
    assert len(sub["orders"]) == 64
    assert len(sub["tracks"]) <= 3  # seq 0 (shared) + seq 1, 2
    assert "rows" not in sub["orders"][0]
    assert sub["orders"][5]["transposes"][0] == 5
    assert sub["orders"][11]["transposes"][0] == 11
    # Repeated identical C00 effect stored ONCE in effects catalog
    assert len(sub["effects"]) == 1
    # Compact payload size (well under 32 KiB even for 64 orders!)
    assert len(m.group(1)) < 32_000


def test_269_html_bounded_incremental_notes_and_aggregate_budgets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Note collection stops early at cap; aggregate budgets bound multi-subsong work and output bytes."""
    assert DEFAULT_HTML_MAX_TOTAL_NOTES == 32_000
    assert DEFAULT_HTML_MAX_PATTERN_CELLS == 50_000
    assert DEFAULT_HTML_MAX_HTML_BYTES == 16 * 1024 * 1024

    # 1. Incremental note collection stops early (never materializes all 128 events)
    ftm = FTMSong(n_rows=256, speed=6, title="Incremental")
    ftm.instruments.append(FTMInstrument(index=0, name="Pulse"))
    for r in range(0, 256, 2):
        ftm.set_cell(0, r, 0, note="C-4", instrument=0)

    yielded = 0
    orig_iter = ftm.iter_note_events

    def _counting_iter(*args: Any, **kwargs: Any) -> Any:
        nonlocal yielded
        for ev in orig_iter(*args, **kwargs):
            yielded += 1
            yield ev

    monkeypatch.setattr(ftm, "iter_note_events", _counting_iter)
    doc = song_to_html(ftm, max_notes=15)
    assert yielded <= 16, f"Expected early stop at <=16 yielded events, got {yielded}"
    assert "Showing first 15 of 15+ note events" in doc
    m = _JSON_TAG_RE.search(doc)
    assert m is not None
    sub = json.loads(m.group(1))["subsongs"][0]
    assert sub["piano_roll_rendered"] == 15
    assert sub["piano_roll_truncated"] is True
    assert sub["piano_roll_total"] is None

    # 2. Aggregate max_total_notes across multiple subsongs
    multi = FTMSong(n_rows=32, title="MultiBudget")
    multi.instruments.append(FTMInstrument(index=0, name="Lead"))
    for s_idx in range(4):
        if s_idx > 0:
            multi.add_subsong(name=f"Sub {s_idx}")
        for r in range(0, 32, 2):
            multi.set_cell(0, r, 0, note="C-4", instrument=0, subsong=s_idx)

    doc_multi = multi.to_html(max_notes=20, max_total_notes=25)
    m_multi = _JSON_TAG_RE.search(doc_multi)
    assert m_multi is not None
    subs = json.loads(m_multi.group(1))["subsongs"]
    total_rendered = sum(sp["piano_roll_rendered"] for sp in subs)
    assert total_rendered <= 25
    assert any(sp["piano_roll_truncated"] for sp in subs)

    # 3. Aggregate max_pattern_cells caps extracted pattern cells gracefully with banner
    doc_pat_cap = multi.to_html(max_pattern_cells=10, include_piano_roll=False, include_instruments=False)
    m_pat = _JSON_TAG_RE.search(doc_pat_cap)
    assert m_pat is not None
    subs_pat = json.loads(m_pat.group(1))["subsongs"]
    assert sum(sp["pattern_cells_included"] for sp in subs_pat) <= 10
    assert any(sp["patterns_truncated"] for sp in subs_pat)
    assert 'id="pat-warn"' in doc_pat_cap

    # 4. max_html_bytes raises FormatError cleanly (and CLI returns exit 2)
    with pytest.raises(FormatError, match="max_html_bytes"):
        multi.to_html(max_html_bytes=4096)

    src = tmp_path / "multi.ftm"
    multi.save(src)
    rc = cli_main(["html", str(src), "--max-html-bytes", "4096"])
    assert rc == 2


def test_269_html_disabling_sections_skips_generation_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disabling piano roll, patterns, or instruments must skip their underlying work entirely."""
    song = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=16, title="SkipWork")
    song.instruments.append(FurnaceInstrument(name="Lead"))
    song.wavetables.append(FurnaceWavetable(data=list(range(16)), max_val=15))
    song.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("04", 0x34)])

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("Disabled section must not invoke this helper")

    monkeypatch.setattr(song, "iter_note_events", _boom)
    doc_no_pr = song.to_html(include_piano_roll=False)
    assert 'id="piano-roll-panel"' not in doc_no_pr

    monkeypatch.setattr(song, "decode_effect", _boom)
    doc_no_pat = song.to_html(include_piano_roll=False, include_patterns=False)
    assert 'id="pattern-panel"' not in doc_no_pat

    monkeypatch.setattr(pulseroll.html_report, "song_to_dict", _boom)
    doc_min = song.to_html(include_piano_roll=False, include_patterns=False, include_instruments=False)
    assert 'id="instruments-panel"' not in doc_min


def test_269_html_xss_surrogates_csp_and_zero_network() -> None:
    """Untrusted metadata with markup, quotes, controls, surrogates, and URLs renders strictly as literal text."""
    evil = (
        '</script><script>alert("xss")</script>'
        '<!-- --><svg/onload=alert(1)><img src="https://evil.example/x.png" onerror=alert(2)>'
        " ' \" & \x00\x07\x1b\x7f\x85\x9f\u2028\u2029\ufffe\uffff\ud800"
    )
    aks = ArkosSong(title=evil, author=evil, psgs=[ArkosPSGConfig.atari_st()], n_rows=8)
    aks.instruments.append(ArkosInstrument(name=evil, cells=[ArkosInstrumentCell(volume=15)]))
    aks.subsongs[0].name = evil
    aks.subsongs[0].channel_names = [evil, "CH<2>", 'CH"3"']
    aks.set_cell(0, 0, 0, note="C-4", instrument=1, effects=[arkos_effect("volume", 12)])

    doc = song_to_html(aks, include_lint="general")

    # Must encode cleanly as UTF-8 (no stray surrogates)
    encoded = doc.encode("utf-8")
    assert len(encoded) > 0

    # Strict offline CSP present
    assert 'http-equiv="Content-Security-Policy"' in doc
    assert "default-src 'none'" in doc

    # No unescaped executable tags or event handlers
    assert '<script>alert("xss")</script>' not in doc
    assert "<svg/onload=alert(1)>" not in doc
    assert '<img src="https://evil.example/x.png"' not in doc
    assert "\x00" not in doc and "\x1b" not in doc and "\x7f" not in doc and "\x85" not in doc
    assert "\ufffe" not in doc and "\uffff" not in doc

    # Embedded JSON parses cleanly with zero script-tag breakout
    m = _JSON_TAG_RE.search(doc)
    assert m is not None
    assert "</script>" not in m.group(1)
    assert "<!--" not in m.group(1)
    payload = json.loads(m.group(1))
    assert 'alert("xss")' in payload["title"]

    # Every inline SVG parses strictly as valid XML
    svgs = _SVG_RE.findall(doc)
    assert len(svgs) >= 1
    for svg_xml in svgs:
        ET.fromstring(svg_xml)

    # Embedded JS uses safe DOM operations only (no innerHTML / eval / network APIs)
    js_block = doc.rsplit("<script>", 1)[1].split("</script>", 1)[0]
    for bad_sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "fetch(", "XMLHttpRequest"):
        assert bad_sink not in js_block
