"""Regression tests for v1.8.4 (#273-#283)."""

from __future__ import annotations

import gzip
import io
import json
import re
import struct
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any

import pytest

import pulseroll
from pulseroll import (
    DEFAULT_MAX_ZIP_CD_BYTES,
    DEFAULT_MAX_ZIP_ENTRIES,
    FUR_CHIP_SN76489,
    FUR_CHIP_YM2612,
    FUR_INST_FM,
    FUR_MACRO_ARP,
    FUR_MACRO_FMS,
    FUR_MACRO_PITCH,
    FUR_MACRO_WS_I8,
    FUR_MACRO_WS_I16,
    FUR_MACRO_WS_I32,
    FUR_MACRO_WS_U8,
    A2MInstrument,
    A2MSong,
    BTMInstrument,
    DMFInstrument,
    DMFSong,
    FormatError,
    FTMInstrument,
    FTMSong,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    FurnaceWavetable,
    GoatInstrument,
    HVLSong,
    IBKBank,
    LSDJSong,
    SBIInstrument,
    SF2Song,
    Track,
    as_pcm,
    concatenate_songs,
    detect_format,
    detect_format_from_bytes,
    lint_song,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
    song_to_html,
)
from pulseroll._containers import _validate_zip_central_directory

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_valid_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _extract_embedded_json(html_doc: str) -> dict[str, Any]:
    m = re.search(
        r'<script type="application/json" id="pulseroll-report-data">(.*?)</script>',
        html_doc,
        re.DOTALL,
    )
    assert m is not None
    raw = m.group(1)
    # Undo script-safe unicode escapes for JSON parsing (json.loads handles \uXXXX natively)
    parsed: dict[str, Any] = json.loads(raw)
    return parsed


# ---------------------------------------------------------------------------
# #273: Security #268 follow-up seal
# ---------------------------------------------------------------------------


def test_273_1_zip_eocd_comment_decoy_rejected() -> None:
    """EOCD validator must inspect ONLY the last PK\\x05\\x06 and never loop to an earlier decoy."""
    inner_fur = FurnaceSong(n_rows=8).to_bytes()
    good_zip = _build_valid_zip_bytes({"song.fur": inner_fur})
    # Append a forged PK\x05\x06 record with trailing junk so comment_len does not match tail
    forged_eocd = b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 1, 1, 46, 0, 0) + b"TRAILING"
    crafted = good_zip + forged_eocd
    with pytest.raises(FormatError, match="Corrupt ZIP"):
        _validate_zip_central_directory(io.BytesIO(crafted))


def test_273_2_zip_cd_start_and_pk0505_decoy_cannot_bypass_entry_limit() -> None:
    """PK\\x05\\x05 inside CD cannot terminate scanning early, and cd_anchor - cd_size is enforced."""
    # Build a synthetic CD containing a PK\x05\x05 header followed by >1024 PK\x01\x02 entries
    # (using a small entry limit to keep the test fast).
    fake_cd_entry = (
        b"PK\x01\x02"
        + struct.pack("<HHHHHHIIIHHHHHII", 20, 20, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0)
        + b"a"
    )
    # Place PK\x05\x05 right after the 1st entry, followed by 9 more entries (10 total > limit 5)
    cd_blob = fake_cd_entry + b"PK\x05\x05" + struct.pack("<H", 0) + fake_cd_entry * 9
    # Put bogus cd_offset=0 (pointing at 0) while cd_anchor - len(cd_blob) points to cd_blob
    prefix = b"\x00" * 16
    cd_start_real = len(prefix)
    eocd = b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 1, 1, len(cd_blob), cd_start_real, 0)
    raw = prefix + cd_blob + eocd

    with pytest.raises(FormatError):
        _validate_zip_central_directory(io.BytesIO(raw), max_entries=5)

    # Now craft a valid CD with 10 entries but an out-of-range bogus cd_offset=0
    cd_valid = fake_cd_entry * 10
    eocd_forged_off = b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 1, 1, len(cd_valid), 0, 0)
    raw2 = prefix + cd_valid + eocd_forged_off
    with pytest.raises(FormatError, match="too many entries"):
        _validate_zip_central_directory(io.BytesIO(raw2), max_entries=5)


def test_273_3_standalone_instrument_from_file_rejects_none_max_input_bytes(tmp_path: Path) -> None:
    """All 8 standalone instrument classes must reject max_input_bytes=None with TypeError."""
    dummy = tmp_path / "dummy.bin"
    dummy.write_bytes(b"0" * 16)
    loaders: list[Any] = [
        FurnaceInstrument,
        FTMInstrument,
        DMFInstrument,
        BTMInstrument,
        GoatInstrument,
        A2MInstrument,
        SBIInstrument,
        IBKBank,
    ]
    for cls in loaders:
        with pytest.raises(TypeError, match="max_input_bytes"):
            cls.from_file(dummy, max_input_bytes=None)
        with pytest.raises(TypeError, match="max_input_bytes"):
            cls.from_bytes(b"0" * 16, max_input_bytes=None)


def test_273_4_format_internal_max_decompressed_bytes_enforced() -> None:
    """Furnace, DMF, A2M, and LSDJ must enforce max_decompressed_bytes in both load and probe."""
    fur_raw = FurnaceSong(n_rows=16, compressed=True).to_bytes()
    with pytest.raises(FormatError):
        load_song_from_bytes(fur_raw, max_decompressed_bytes=64)
    assert probe_bytes(fur_raw, max_decompressed_bytes=64).supported is False

    dmf_raw = DMFSong(n_rows=16, compressed=True).to_bytes()
    with pytest.raises(FormatError):
        load_song_from_bytes(dmf_raw, max_decompressed_bytes=64)
    assert probe_bytes(dmf_raw, max_decompressed_bytes=64).supported is False

    a2m_raw = A2MSong(n_rows=16).to_bytes()
    with pytest.raises(FormatError):
        load_song_from_bytes(a2m_raw, max_decompressed_bytes=64)
    assert probe_bytes(a2m_raw, max_decompressed_bytes=64).supported is False

    lsdj_raw = LSDJSong().to_bytes()
    with pytest.raises(FormatError):
        load_song_from_bytes(lsdj_raw, filename="song.lsdsng", max_decompressed_bytes=64)
    assert probe_bytes(lsdj_raw, filename="song.lsdsng", max_decompressed_bytes=64).supported is False


def test_273_5_seekable_compressed_stream_without_seek_end_bounded() -> None:
    """A seekable compressed stream whose SEEK_END raises OSError must still enforce max_input_bytes."""
    payload = gzip.compress(FurnaceSong(n_rows=16).to_bytes())
    assert len(payload) > 40

    class _NoSeekEndStream(io.BytesIO):
        def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
            if whence == io.SEEK_END:
                raise OSError("SEEK_END unsupported")
            return super().seek(offset, whence)

    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song(_NoSeekEndStream(payload), filename="track.fur.gz", max_input_bytes=32)

    pr = probe_file(_NoSeekEndStream(payload), filename="track.fur.gz", max_input_bytes=32)
    assert pr.supported is False
    assert any("exceeds maximum allowed size" in e for e in pr.errors)

    assert detect_format(_NoSeekEndStream(payload), filename="track.fur.gz", max_input_bytes=32) is None


def test_273_6_polish_limits_multidisk_and_exports(tmp_path: Path) -> None:
    """Verify detect_format/probe_file parity, max_input_bytes=None rejection, multi-disk ZIP, and exports."""
    assert DEFAULT_MAX_ZIP_CD_BYTES == 2 * 1024 * 1024
    assert DEFAULT_MAX_ZIP_ENTRIES == 1024
    assert pulseroll.DEFAULT_MAX_ZIP_CD_BYTES == DEFAULT_MAX_ZIP_CD_BYTES
    assert pulseroll.DEFAULT_MAX_ZIP_ENTRIES == DEFAULT_MAX_ZIP_ENTRIES

    fur_path = tmp_path / "tiny.fur"
    fur_raw = FurnaceSong(n_rows=8).to_bytes()
    fur_path.write_bytes(fur_raw)

    with pytest.raises(TypeError, match="max_input_bytes"):
        detect_format(fur_path, max_input_bytes=None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="max_input_bytes"):
        probe_file(fur_path, max_input_bytes=None)  # type: ignore[arg-type]

    assert detect_format(fur_path, max_input_bytes=16) is None
    assert detect_format_from_bytes(fur_raw, max_input_bytes=16) is None
    assert probe_file(fur_path, max_input_bytes=16).supported is False

    # Multi-disk ZIP with entries_disk != entries_total must be rejected
    good_zip = bytearray(_build_valid_zip_bytes({"song.fur": fur_raw}))
    eocd_pos = good_zip.rfind(b"PK\x05\x06")
    # Patch entries_disk (offset +8) to 0 while entries_total (offset +10) remains 1
    struct.pack_into("<H", good_zip, eocd_pos + 8, 0)
    with pytest.raises(FormatError, match="multi-disk"):
        _validate_zip_central_directory(io.BytesIO(bytes(good_zip)))

    # Non-seekable ZIP stream respects max_input_bytes directly
    zip_bytes = _build_valid_zip_bytes({"song.fur": fur_raw})

    class _NonSeekableZip(io.RawIOBase):
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._pos = 0

        def readable(self) -> bool:
            return True

        def read(self, size: int = -1) -> bytes:
            if self._pos >= len(self._data):
                return b""
            if size is None or size < 0:
                size = len(self._data) - self._pos
            out = self._data[self._pos : self._pos + size]
            self._pos += len(out)
            return out

    with pytest.raises(FormatError, match="exceeds maximum allowed size"):
        load_song(_NonSeekableZip(zip_bytes), filename="song.zip", max_input_bytes=64)


# ---------------------------------------------------------------------------
# #274: Security #269 HTML budget & UI bugs
# ---------------------------------------------------------------------------


def test_274_1_fallback_piano_roll_respects_aggregate_max_total_notes() -> None:
    """Fallback row-activity SVG must decrement budget.remaining_notes across subsongs."""
    song = FurnaceSong(n_rows=16)
    # Place effect-only cells (no notes -> triggers fallback scan in _build_piano_roll_svg)
    for r in range(8):
        song.set_effect(0, r, 0, "0A01")
    for _ in range(3):
        idx = song.add_subsong()
        for r in range(8):
            song.set_effect(0, r, 0, "0A01", subsong=idx)

    html_doc = song_to_html(song, max_total_notes=10, include_patterns=False, include_instruments=False)
    data = _extract_embedded_json(html_doc)
    total_rendered = sum(sp["piano_roll_rendered"] for sp in data["subsongs"])
    assert total_rendered <= 10
    assert any(sp["piano_roll_truncated"] for sp in data["subsongs"])


def test_274_2_pre_budget_ram_amplification_capped() -> None:
    """Huge instrument names, huge titles, and huge wavetables must not amplify RAM past budget."""
    # 1) 200 instruments with 50 KB names under 100 KB max_html_bytes
    song_names = FurnaceSong(n_rows=8)
    big_name = "A" * 50_000
    for _ in range(200):
        song_names.instruments.append(FurnaceInstrument(name=big_name, type=0))

    tracemalloc.start()
    try:
        with pytest.raises(FormatError, match="max_html_bytes"):
            song_to_html(song_names, max_html_bytes=100_000, include_piano_roll=False, include_patterns=False)
        _, peak_names = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak_names < 20 * 1024 * 1024

    # 2) Huge title rejected immediately up front
    tiny_song = FurnaceSong(n_rows=4)
    with pytest.raises(FormatError, match="max_html_bytes"):
        song_to_html(tiny_song, title="X" * 60_000, max_html_bytes=100_000)

    # 3) 64 wavetables x 20,000 samples downsampled to <= 256 sparkline points
    song_wt = FurnaceSong(n_rows=8)
    big_wave = [i % 32 for i in range(20_000)]
    for i in range(16):
        song_wt.wavetables.append(FurnaceWavetable(name=f"W{i}", data=big_wave, max_val=31))

    html_wt = song_to_html(song_wt, include_piano_roll=False, include_patterns=False)
    polylines = re.findall(r'<polyline[^>]*points="([^"]+)"', html_wt)
    assert len(polylines) == 16
    for pts in polylines:
        assert len(pts.split(" ")) <= 256


def test_274_3_multi_subsong_steps_svg_dedup_and_empty_static_table() -> None:
    """6+ subsongs must not starve max_steps; subsong 0 SVG not duplicated; empty table capped."""
    # 1) 6 subsongs with tight max_steps=32 (each subsong visits 16 rows)
    multi = FurnaceSong(n_rows=16)
    multi.set_note(0, 0, 0, "C-4", instrument=0)
    for _ in range(5):
        s_idx = multi.add_subsong()
        multi.set_note(0, 0, 0, "E-4", instrument=0, subsong=s_idx)

    html_multi = song_to_html(multi, max_steps=32)
    data = _extract_embedded_json(html_multi)
    assert len(data["subsongs"]) == 6
    # Subsong 0 SVG must NOT be duplicated in JSON (cloned from initial SSR SVG in JS)
    assert "piano_roll_svg" not in data["subsongs"][0]
    assert "piano_roll_svg" in data["subsongs"][1]
    assert "initialSvg0" in html_multi

    # 2) Empty 32-channel x 4096-row static Order 0 table must not bypass max_pattern_cells / max_html_bytes
    wide = FurnaceSong(chips=[FUR_CHIP_YM2612] * 5, n_rows=256)  # 30 channels
    wide.subsongs[0].n_rows = 4096
    wide.subsongs[0].orders.set(0, 0, 0)
    wide.subsongs[0].tracks[0][0] = Track(4096)

    html_wide = song_to_html(
        wide,
        max_pattern_cells=300,
        max_html_bytes=200_000,
        include_piano_roll=False,
        include_instruments=False,
    )
    assert len(html_wide.encode("utf-8")) <= 200_000
    assert "empty row(s) omitted" in html_wide


def test_274_4_no_phantom_transpose_on_absent_channel() -> None:
    """Absent (tid=None) channels must not display phantom transpose headers."""
    hvl = HVLSong(n_channels=4, n_rows=8)
    hvl.track_pool[1] = Track(8)
    hvl.orders.set(0, 0, 1)
    hvl.orders.set_transpose(0, 0, +12)
    hvl.orders.set_transpose(0, 1, -7)  # channel 1 has track 0 (present in HVL); force None via subclass hook

    class _SparseHVL(HVLSong):
        def _channel_order_track(self, sub: Any, order_idx: int, channel: int) -> int | None:
            if channel == 1:
                return None
            return super()._channel_order_track(sub, order_idx, channel)

    sparse = _SparseHVL(n_channels=4, n_rows=8)
    sparse.track_pool[1] = Track(8)
    sparse.orders.set(0, 0, 1)
    sparse.orders.set_transpose(0, 0, +12)
    sparse.orders.set_transpose(0, 1, -7)

    html_doc = song_to_html(sparse, include_piano_roll=False, include_instruments=False)
    data = _extract_embedded_json(html_doc)
    ord0 = data["subsongs"][0]["orders"][0]
    assert ord0["tracks"][0] == 1
    assert ord0["tracks"][1] is None
    assert ord0["transposes"][0] == 12
    assert ord0["transposes"][1] == 0
    assert "(+12)" in html_doc
    assert "(-7)" not in html_doc


# ---------------------------------------------------------------------------
# #275: SF2 concatenate_songs() unterminated Filter/Pulse table slice
# ---------------------------------------------------------------------------


def test_275_sf2_concat_unterminated_filter_and_pulse_tables() -> None:
    """Unterminated Filter/Pulse programs (ending at [0,0,0] without 0x7F) must not overflow or fall through."""
    a = SF2Song(n_channels=3, n_rows=8)
    b = SF2Song(n_channels=3, n_rows=8)

    flt_a = a.get_table("Filter")
    pls_a = a.get_table("Pulse")
    flt_b = b.get_table("Filter")
    pls_b = b.get_table("Pulse")
    assert flt_a is not None and pls_a is not None and flt_b is not None and pls_b is not None

    # Program A: 2 non-zero rows at 1..2, followed by [0, 0, 0] (no 0x7F jump!)
    flt_a.set_row(1, [0x90, 0x10, 0x01])
    flt_a.set_row(2, [0x01, 0x02, 0x03])
    pls_a.set_row(1, [0x88, 0x00, 0x04])
    a.instruments[0].raw_bytes = [0x09, 0x00, 0x30, 1, 1, 0]
    a.set_note(0, 0, 0, "C-4", instrument=0)

    # Program B: distinct 2 non-zero rows at 1..2, followed by [0, 0, 0] (no 0x7F jump!)
    flt_b.set_row(1, [0xA0, 0x20, 0x02])
    flt_b.set_row(2, [0x04, 0x05, 0x06])
    pls_b.set_row(1, [0x84, 0x00, 0x08])
    b.instruments[0].raw_bytes = [0x09, 0x00, 0x30, 1, 1, 0]
    b.set_note(0, 0, 0, "E-4", instrument=0)

    merged = concatenate_songs([a, b])
    assert isinstance(merged, SF2Song)
    m_flt = merged.get_table("Filter")
    m_pls = merged.get_table("Pulse")
    assert m_flt is not None and m_pls is not None

    # dst's program at 1..2 must be followed by a halting [0,0,0] row at 3 before src's program starts
    assert m_flt.rows[1] == [0x90, 0x10, 0x01]
    assert m_flt.rows[2] == [0x01, 0x02, 0x03]
    assert m_flt.rows[3] == [0, 0, 0]
    b_inst = merged.instruments[1]
    b_flt_ptr = b_inst.filter_ptr
    assert b_flt_ptr >= 4
    assert m_flt.rows[b_flt_ptr] == [0xA0, 0x20, 0x02]
    assert m_flt.rows[b_flt_ptr + 1] == [0x04, 0x05, 0x06]
    assert m_flt.rows[b_flt_ptr + 2] == [0, 0, 0]

    reloaded = SF2Song.from_bytes(merged.to_bytes())
    assert merged.diff(reloaded) == []


# ---------------------------------------------------------------------------
# #276: FurnaceMacro word-size constants & signed auto-promotion
# ---------------------------------------------------------------------------


def test_276_furnace_macro_word_size_constants_and_auto_promotion() -> None:
    """FUR_MACRO_WS_* constants exported; default flags=0 auto-promotes signed/wide values cleanly."""
    assert FUR_MACRO_WS_U8 == 0x00
    assert FUR_MACRO_WS_I8 == 0x40
    assert FUR_MACRO_WS_I16 == 0x80
    assert FUR_MACRO_WS_I32 == 0xC0

    # Auto-promotion at construction for negative i8, wide i16, and i32
    m_i8 = FurnaceMacro(code=FUR_MACRO_ARP, data=[0, -12, 7])
    assert m_i8.flags == FUR_MACRO_WS_I8
    assert m_i8.word_size_code == 1

    m_i16 = FurnaceMacro(code=FUR_MACRO_PITCH, data=[0, -200, 300])
    assert m_i16.flags == FUR_MACRO_WS_I16
    assert m_i16.word_size_code == 2

    m_i32 = FurnaceMacro(code=FUR_MACRO_PITCH, data=[0, 50_000, -40_000])
    assert m_i32.flags == FUR_MACRO_WS_I32
    assert m_i32.word_size_code == 3

    # Unsigned 0..255 preserves flags=0 (byte-exact with loaded macros)
    m_u8 = FurnaceMacro(code=FUR_MACRO_ARP, data=[0, 15, 255])
    assert m_u8.flags == FUR_MACRO_WS_U8

    # Post-construction mutation also auto-promotes on save without wrapping -5 -> 251
    m_mut = FurnaceMacro(code=FUR_MACRO_ARP)
    m_mut.data.extend([0, -5, 12])

    song = FurnaceSong(n_rows=8)
    song.instruments.append(
        FurnaceInstrument(name="SignedMacros", type=0, macros=[m_i8, m_i16, m_i32, m_u8])
    )
    reloaded = FurnaceSong.from_bytes(song.to_bytes())
    assert song.diff(reloaded) == []
    assert reloaded.instruments[0].macros[0].data == [0, -12, 7]
    assert reloaded.instruments[0].macros[1].data == [0, -200, 300]
    assert reloaded.instruments[0].macros[2].data == [0, 50_000, -40_000]
    assert reloaded.instruments[0].macros[3].flags == FUR_MACRO_WS_U8

    song_mut = FurnaceSong(n_rows=8)
    song_mut.instruments.append(FurnaceInstrument(name="Mut", type=0, macros=[m_mut]))
    reloaded_mut = FurnaceSong.from_bytes(song_mut.to_bytes())
    assert reloaded_mut.instruments[0].macros[0].data == [0, -5, 12]
    assert reloaded_mut.instruments[0].macros[0].flags == FUR_MACRO_WS_I8

    # Explicit narrow word size with out-of-range values raises FormatError
    bad_i8 = FurnaceSong(n_rows=8)
    bad_i8.instruments.append(
        FurnaceInstrument(
            name="BadI8",
            type=0,
            macros=[FurnaceMacro(code=FUR_MACRO_PITCH, flags=FUR_MACRO_WS_I8, data=[0, 300])],
        )
    )
    with pytest.raises(FormatError, match="FUR_MACRO_WS_I8"):
        bad_i8.to_bytes()

    bad_i32 = FurnaceSong(n_rows=8)
    bad_i32.instruments.append(
        FurnaceInstrument(
            name="BadI32",
            type=0,
            macros=[FurnaceMacro(code=FUR_MACRO_PITCH, data=[0, 3_000_000_000])],
        )
    )
    with pytest.raises(FormatError, match="signed 32-bit"):
        bad_i32.to_bytes()


# ---------------------------------------------------------------------------
# #277: FurnaceSong.diff(reloaded) float32 tick_hz precision
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("hz", [62.4, 51.2, 52.8, 59.94])
def test_277_furnace_diff_float32_tick_hz_roundtrip(hz: float) -> None:
    """FurnaceSong.diff(reloaded) must report no false-positive diff for float32-stored fields."""
    song = FurnaceSong(n_rows=8, tick_hz=hz)
    song.tuning = 440.2
    song.master_volume = 0.85
    song.chips[0].volume = 0.7
    reloaded = FurnaceSong.from_bytes(song.to_bytes())
    assert song.diff(reloaded) == []
    assert reloaded.diff(song) == []

    # Mutating tick_hz after construction also round-trips cleanly
    song.subsong.tick_hz = 52.8
    reloaded2 = FurnaceSong.from_bytes(song.to_bytes())
    assert song.diff(reloaded2) == []

    # Genuine float32-distinct difference is still detected
    other = FurnaceSong(n_rows=8, tick_hz=hz + 0.1)
    assert any(d.field == "tick_hz" for d in song.diff(other))


# ---------------------------------------------------------------------------
# #278 & #280: GEN005 empty instrument bank & GEN004 FUR_MACRO_FMS
# ---------------------------------------------------------------------------


def test_278_gen005_warns_on_empty_instrument_bank() -> None:
    """Referencing instrument=0 when song.instruments is empty must emit GEN005."""
    fur = FurnaceSong(n_rows=8)
    fur.set_note(0, 0, 0, "C-4", instrument=0)
    rep_fur = lint_song(fur, "general")
    assert any(d.code == "GEN005" for d in rep_fur.warnings)

    ftm = FTMSong(n_rows=8)
    ftm.set_note(0, 0, 0, "C-4", instrument=0)
    rep_ftm = lint_song(ftm, "general")
    assert any(d.code == "GEN005" for d in rep_ftm.warnings)


def test_280_gen004_does_not_treat_fur_macro_fms_as_sample_ref() -> None:
    """FUR_MACRO_FMS (code 10) is FM modulation sensitivity, not a sample-slot reference."""
    fur = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8)
    fur.samples.append(FurnaceSample(name="UnusedKick", c4_rate=22050, data=as_pcm([0, 1000, -1000])))
    fur.instruments.append(
        FurnaceInstrument(
            name="FMLead",
            type=FUR_INST_FM,
            macros=[FurnaceMacro(code=FUR_MACRO_FMS, data=[0, 2, 4])],
        )
    )
    fur.set_note(0, 0, 0, "C-4", instrument=0)
    rep = lint_song(fur, "general")
    assert any(d.code == "GEN004" for d in rep.infos)


# ---------------------------------------------------------------------------
# #279: Song.set_note(..., effect_column=..., if_occupied=...)
# ---------------------------------------------------------------------------


def test_279_set_note_effect_column_and_if_occupied_policies() -> None:
    """Song.set_note() supports effect_column and if_occupied policies atomically."""
    song = FurnaceSong(n_rows=8)
    song.subsong.effect_columns[0] = 2
    song.set_effect(0, 0, 0, "0F06", column=0)

    # free_column preserves existing global effect in col 0 and writes 08FF to col 1
    song.set_note(0, 0, 0, "C-4", instrument=0, effect="08FF", if_occupied="free_column")
    c0 = song.get_cell(0, 0, 0)
    assert c0.note == "C-4"
    assert c0.get_effect(0) is not None and c0.get_effect(0).raw() == "0F06"
    assert c0.get_effect(1) is not None and c0.get_effect(1).raw() == "08FF"

    # error / raise is atomic: note/instrument must NOT be mutated on failure
    with pytest.raises(ValueError, match="already occupied"):
        song.set_note(0, 0, 0, "G-4", instrument=1, effect="0481", if_occupied="error")
    assert song.get_cell(0, 0, 0).note == "C-4"
    assert song.get_cell(0, 0, 0).instrument == 0

    # effect_column writes directly to column 1
    song.set_note(0, 2, 0, "E-4", instrument=0, effect="0481", effect_column=1)
    c2 = song.get_cell(0, 2, 0)
    assert c2.get_effect(0) is None
    assert c2.get_effect(1) is not None and c2.get_effect(1).raw() == "0481"

    # Passing both non-default column and effect_column raises ValueError
    with pytest.raises(ValueError, match="not both"):
        song.set_note(0, 3, 0, "F-4", effect="0481", column=1, effect_column=1)


# ---------------------------------------------------------------------------
# #281: ym2612_psg per-chip volume ceiling & 08xy panning diagnostics
# ---------------------------------------------------------------------------


def test_281_ym2612_psg_volume_and_panning_diagnostics() -> None:
    """ym2612_psg warns on SN76489 vol>15, YM2612 vol>127, intermediate YM2612 08xy, and PSG 08xy."""
    md = FurnaceSong(chips=[FUR_CHIP_YM2612, FUR_CHIP_SN76489], n_rows=8)
    md.instruments.append(FurnaceInstrument(name="FM", type=FUR_INST_FM))

    # Clean hardware-legal notes, volumes, and hard panning
    md.set_note(0, 0, 0, "C-3", instrument=0, volume=127, effect="08F0")
    md.set_note(0, 1, 0, "D-3", instrument=0, volume=64, effect="080F")
    md.set_note(0, 2, 0, "E-3", instrument=0, volume=100, effect="08FF")
    md.set_note(0, 0, 6, "C-3", instrument=0, volume=15)
    clean_rep = lint_song(md, "ym2612_psg")
    assert not any(d.code in ("MD006", "MD007") for d in clean_rep.diagnostics)

    # Now add each hardware violation
    md.set_note(0, 3, 0, "F-3", instrument=0, volume=200)           # YM2612 vol > 127 -> MD006
    md.set_note(0, 4, 6, "D-3", instrument=0, volume=0x40)          # SN76489 vol > 15 -> MD006
    md.set_note(0, 5, 0, "G-3", instrument=0, volume=100, effect="08C4")  # intermediate YM2612 pan -> MD007
    md.set_note(0, 6, 6, "E-3", instrument=0, volume=12, effect="08F0")   # 08xy on mono PSG -> MD007

    bad_rep = lint_song(md, "ym2612_psg")
    md006 = [d for d in bad_rep.warnings if d.code == "MD006"]
    md007 = [d for d in bad_rep.warnings if d.code == "MD007"]
    assert len(md006) == 2
    assert any("YM2612" in d.message for d in md006)
    assert any("SN76489" in d.message for d in md006)
    assert len(md007) == 2
    assert any("intermediate panning" in d.message for d in md007)
    assert any("mono Mega Drive PSG" in d.message for d in md007)
