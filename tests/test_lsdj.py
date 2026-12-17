"""Comprehensive tests for Little Sound DJ (LSDJ) ``.lsdsng`` and 128 KiB ``.sav`` support."""

from __future__ import annotations

import copy
import io
import json
import pickle
from pathlib import Path

import pytest

from pulseroll import (
    FormatError,
    LSDJBankInfo,
    LSDJInstrument,
    LSDJSong,
    LSDJSynth,
    TruncatedDataError,
    detect_format,
    detect_format_from_bytes,
    get_loop_info,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)
from pulseroll.cli import main as cli_main
from pulseroll.effects import Effect
from pulseroll.formats.lsdj import (
    LSDJ_BLOCK_SIZE,
    LSDJ_DEFAULT_INSTRUMENT,
    LSDJ_DEFAULT_WAVE,
    LSDJ_SAV_BLOCK_COUNT,
    LSDJ_SAV_SIZE,
    LSDJ_SONG_SIZE,
    compress_song_blocks,
    decode_lsdj_command_byte,
    decode_lsdj_effect,
    decompress_lsdsng_blocks,
    decompress_sav_project,
    encode_lsdj_command_code,
    make_empty_song_bytes,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"
LSDSNG_FIXTURE = FIXTURES_DIR / "lsdj_v22_demo.lsdsng"
SAV_FIXTURE = FIXTURES_DIR / "lsdj_bank_multi.sav"


def test_lsdj_compression_roundtrip_all_token_types() -> None:
    """Exercise literal 0xC0, literal 0xE0, RLE 0xE0, general RLE, default wave, and default instrument tokens."""
    buf = bytearray(make_empty_song_bytes(0x16))
    # Inject tricky sequences into unused space (with 0x01 separator so literal 0xE0 isn't merged into 0xE0 RLE)
    buf[0x1030:0x1035] = bytes((0xC0, 0xC0, 0xE0, 0x01, 0xE0))
    buf[0x1036:0x103E] = bytes((0xE0,)) * 8  # RLE of 0xE0
    buf[0x1040:0x1050] = LSDJ_DEFAULT_WAVE
    buf[0x1050:0x1060] = LSDJ_DEFAULT_WAVE
    buf[0x1060:0x1070] = LSDJ_DEFAULT_INSTRUMENT
    buf[0x1070:0x1080] = LSDJ_DEFAULT_INSTRUMENT
    buf[0x1080:0x108A] = bytes((0x55,)) * 10
    raw = bytes(buf)

    blocks = compress_song_blocks(raw, start_block=1)
    assert blocks
    assert all(len(b) == LSDJ_BLOCK_SIZE for b in blocks)
    payload = b"".join(blocks)
    # Must contain default-wave (E0 F0) and default-instrument (E0 F1) tokens
    assert b"\xE0\xF0\x02" in payload
    assert b"\xE0\xF1\x02" in payload
    assert b"\xC0\xC0" in payload
    assert b"\xE0\xE0" in payload

    decompressed = decompress_lsdsng_blocks(payload)
    assert decompressed == raw


def test_lsdj_compression_malformed_and_cyclic_guards() -> None:
    """Reject truncated tokens, overflowing RLE, missing EOF, out-of-range jumps, cycles, and cross-slot blocks."""
    with pytest.raises(TruncatedDataError):
        decompress_lsdsng_blocks(b"\x00" * 100)

    with pytest.raises(FormatError):
        decompress_lsdsng_blocks(b"\x00" * 600)  # Not a multiple of 512

    # Block with no jump/EOF marker
    with pytest.raises(FormatError):
        decompress_lsdsng_blocks(b"\x00" * LSDJ_BLOCK_SIZE)

    # Truncated RLE at block end
    bad_rle = b"\x00" * (LSDJ_BLOCK_SIZE - 1) + b"\xC0"
    with pytest.raises(TruncatedDataError):
        decompress_lsdsng_blocks(bad_rle)

    # Overflowing output (> 32768 bytes)
    overflow_blk = (b"\xC0\x00\xFF" * 130) + b"\xE0\xFF"
    overflow_blk = overflow_blk.ljust(LSDJ_BLOCK_SIZE, b"\x00")
    with pytest.raises(FormatError):
        decompress_lsdsng_blocks(overflow_blk)

    # Underflowing output (< 32768 bytes)
    short_blk = b"\x00\xE0\xFF".ljust(LSDJ_BLOCK_SIZE, b"\x00")
    with pytest.raises(FormatError):
        decompress_lsdsng_blocks(short_blk)

    # Cyclic .sav block chain: block 1 jumps to block 2, block 2 jumps back to block 1
    sav = bytearray(LSDJ_SAV_SIZE)
    sav[:LSDJ_SONG_SIZE] = make_empty_song_bytes()
    sav[0x813E:0x8140] = b"jk"
    sav[0x8140] = 0
    sav[0x8141 : 0x8141 + LSDJ_SAV_BLOCK_COUNT] = b"\xFF" * LSDJ_SAV_BLOCK_COUNT
    sav[0x8141 + 0] = 0  # block 1 -> slot 0
    sav[0x8141 + 1] = 0  # block 2 -> slot 0
    sav[0x8200 : 0x8200 + 2] = b"\xE0\x02"  # block 1 -> 2
    sav[0x8400 : 0x8400 + 2] = b"\xE0\x01"  # block 2 -> 1 (cycle!)
    with pytest.raises(FormatError, match="cyclic"):
        decompress_sav_project(bytes(sav), 0, bytes(sav[0x8141 : 0x8141 + LSDJ_SAV_BLOCK_COUNT]))

    # Cross-slot ownership violation: block 1 (slot 0) jumps to block 2 (owned by slot 1)
    sav[0x8141 + 1] = 1
    with pytest.raises(FormatError, match="owned by slot 1"):
        decompress_sav_project(bytes(sav), 0, bytes(sav[0x8141 : 0x8141 + LSDJ_SAV_BLOCK_COUNT]))

    # Invalid 0xE0 special-action opcode (0xC8 in reserved 0xC0..0xFE range)
    sav[0x8200 : 0x8200 + 2] = b"\xE0\xC8"
    with pytest.raises(FormatError, match="Invalid LSDJ special-action opcode"):
        decompress_sav_project(bytes(sav), 0, bytes(sav[0x8141 : 0x8141 + LSDJ_SAV_BLOCK_COUNT]))

    # probe_bytes reports the cycle error cleanly without crashing
    sav[0x8141 + 1] = 0
    sav[0x8200 : 0x8200 + 2] = b"\xE0\x02"
    pr = probe_bytes(bytes(sav))
    assert pr.detected_format == "lsdj"
    assert not pr.supported
    assert any("cyclic" in e for e in pr.errors)


def test_lsdj_lsdsng_fixture_roundtrip_and_anonymous_detection() -> None:
    """Verify .lsdsng detection (with/without filename), probe, lossless round-trip, diff, copy, pickle."""
    raw = LSDSNG_FIXTURE.read_bytes()
    assert detect_format(LSDSNG_FIXTURE) == "lsdj"
    assert detect_format(io.BytesIO(raw)) == "lsdj"
    assert detect_format_from_bytes(raw) == "lsdj"

    pr = probe_file(LSDSNG_FIXTURE)
    assert pr.supported and pr.detected_format == "lsdj"
    assert pr.metadata["container"] == "lsdsng"
    assert pr.metadata["project_name"] == "PRDEMO"
    assert pr.metadata["project_version"] == 3
    assert pr.metadata["format_version"] == 0x16
    assert pr.metadata["tempo"] == 120

    song = load_song(LSDSNG_FIXTURE)
    assert isinstance(song, LSDJSong)
    assert song.container_format == "lsdsng"
    assert song.project_name == "PRDEMO"
    assert song.project_version == 3
    assert song.format_version == 0x16
    assert song.tempo == 120
    assert song.n_channels == 4
    assert song.subsong.channel_names == ["PU1", "PU2", "WAV", "NOI"]

    # Instruments & synthesis structs
    assert song.instruments[0].instrument_type == "pulse"
    assert song.instruments[0].name == "LEAD"
    assert song.instruments[0].pulse_width == 2
    assert song.instruments[0].table == 0
    assert song.instruments[0].attack_level == 0xF
    assert song.instruments[1].instrument_type == "wave"
    assert song.instruments[1].play_mode == "loop"
    assert song.instruments[2].instrument_type == "kit"
    assert song.instruments[2].loop2 == "attack"
    assert song.instruments[3].instrument_type == "noise"
    assert song.instruments[3].noise_stability == "stable"
    assert song.instruments[3].noise_length == 12

    # Custom 4-bit wavetable (lazy decode) and softsynth
    assert song.wavetables[0]._pending is not None
    assert len(song.wavetables[0].data) == 32
    assert song.wavetables[0].data[0] == 8
    assert song.wavetables[0].data[4] == 15
    assert song.synths[0].waveform == "triangle"
    assert song.synths[0].cutoff_start == 0xC0
    assert song.synths[0].resonance_end == 8
    assert song.synths[0].wave_overwritten is True

    # Table 0 with v8+ B command
    assert song.tables[0].allocated is True
    assert song.tables[0].steps[0].cmd1 == "C" and song.tables[0].steps[0].val1 == 0x37
    assert song.tables[0].steps[1].cmd2 == "O" and song.tables[0].steps[1].val2 == 0x02
    assert song.tables[0].steps[2].cmd1 == "B" and song.tables[0].steps[2].val1 == 0x84
    assert song.tables[0].steps[2].transpose == 12

    # Byte-for-byte save stability & zero diff
    b1 = song.to_bytes()
    song2 = load_song_from_bytes(b1)
    assert b1 == song2.to_bytes()
    assert song.diff(song2) == []

    # Copy & pickle
    copied = copy.deepcopy(song)
    assert song.diff(copied) == []
    unpickled = pickle.loads(pickle.dumps(song))
    assert song.diff(unpickled) == []


def test_lsdj_sav_bank_management_and_diagnostics() -> None:
    """Verify 128 KiB .sav multi-project loading, SRAM block diagnostics, extract/import/remove, and round-trip."""
    raw = SAV_FIXTURE.read_bytes()
    assert len(raw) == LSDJ_SAV_SIZE
    assert detect_format(io.BytesIO(raw)) == "lsdj"

    pr = probe_file(SAV_FIXTURE)
    assert pr.supported and pr.detected_format == "lsdj"
    assert pr.metadata["container"] == "sav"
    assert pr.metadata["project_count"] == 2
    assert pr.metadata["subsongs"] == 3
    assert pr.metadata["total_blocks"] == LSDJ_SAV_BLOCK_COUNT
    assert pr.metadata["used_blocks"] + pr.metadata["free_blocks"] == LSDJ_SAV_BLOCK_COUNT

    bank = load_song(SAV_FIXTURE)
    assert isinstance(bank, LSDJSong)
    assert bank.container_format == "sav"
    assert len(bank.subsongs) == 3
    assert bank.active_project == 0

    info = bank.bank_info()
    assert isinstance(info, LSDJBankInfo)
    assert info.total_blocks == LSDJ_SAV_BLOCK_COUNT
    assert info.used_blocks + info.free_blocks == LSDJ_SAV_BLOCK_COUNT
    assert info.project_count == 2
    assert info.free_slots == 30
    assert [p.slot for p in info.projects] == [0, 2]
    assert [p.name for p in info.projects] == ["PRDEMO", "HALTJIG"]

    # Extract slot 2 as standalone .lsdsng
    jig = bank.get_project(2)
    assert jig.container_format == "lsdsng"
    assert jig.project_name == "HALTJIG"
    assert jig.format_version == 7
    assert jig.tempo == 140
    jig_bytes = jig.to_bytes()
    assert load_song_from_bytes(jig_bytes).diff(jig) == []

    # Subsong switching exposes each archived song's independent metadata & timing
    bank.current_subsong = 2
    assert bank.project_name == "HALTJIG"
    assert bank.format_version == 7
    li_jig = get_loop_info(bank, subsong=2)
    assert li_jig.termination_reason == "halt"
    assert not li_jig.loops
    # 12 steps (0..B, H00 on step C) * 6 ticks/step = 72 ticks at 140 * 0.4 = 56 Hz
    assert li_jig.total_ticks == 72
    assert li_jig.total_seconds == pytest.approx(72 / (140 * 0.4))

    # Import a new project into slot 1, save .sav, reload, and verify
    extra = LSDJSong(name="EXTRA", tempo=160, format_version=0x16)
    extra.set_song_chain(0, 0, 0)
    extra.set_chain_step(0, 0, 0)
    extra.set_cell(0, 0, 0, note="D-4", instrument=0)
    sub_idx = bank.import_project(1, extra, version=9)
    assert sub_idx == 2  # inserted in ascending slot order [0, 1, 2]
    assert len(bank.subsongs) == 4

    sav_bytes = bank.to_bytes()
    assert len(sav_bytes) == LSDJ_SAV_SIZE
    reloaded = load_song_from_bytes(sav_bytes)
    assert isinstance(reloaded, LSDJSong)
    assert bank.diff(reloaded) == []
    assert [p.slot for p in reloaded.bank_info().projects] == [0, 1, 2]
    assert reloaded.get_project(1).project_name == "EXTRA"
    assert reloaded.get_project(1).tempo == 160

    # Remove slot 1
    reloaded.remove_project(1)
    assert [p.slot for p in reloaded.bank_info().projects] == [0, 2]
    with pytest.raises(KeyError):
        reloaded.get_project(1)


def test_lsdj_timing_grooves_tempo_hops_and_note_controls() -> None:
    """Verify exact DMG BPM (Txx), 16-step grooves (Gxx), phrase hops (H0y, Hxy, HFF), Dxx, Kxx, Lxx."""
    s = LSDJSong(name="TIMING", tempo=150)  # 150 * 0.4 = 60.0 Hz exact!
    s.grooves[0][:3] = [6, 6, 0]
    s.grooves[1][:3] = [4, 2, 0]  # 6 ticks per 2 steps = faster swing!

    s.set_song_chain(0, 0, 0)
    s.set_chain_step(0, 0, 0, transpose=0)
    s.set_chain_step(0, 1, 1, transpose=7)  # +7 semitones (+fifth)

    # Phrase 0: row 0 C-4 with G01 + D01, row 1 E-4 with K01, row 2 G-4 with H00 (jumps immediately to phrase 1 row 0)
    s.set_cell(0, 0, 0, note="C-4", instrument=0, effects=["G01"])
    s.set_cell(0, 1, 0, note="E-4", instrument=0, effects=["K01"])
    s.set_cell(0, 2, 0, effects=["H00"])

    # Phrase 1: row 0 C-4 (transposed +7 -> G-4!) with T4B (75 BPM = 30 Hz), row 1 with HFF (halt)
    s.set_cell(1, 0, 0, note="C-4", instrument=0, effects=["T4B"])
    s.set_cell(1, 1, 0, effects=["HFF"])

    li = get_loop_info(s)
    assert li.termination_reason == "halt"
    assert not li.loops
    # Phrase 0 row 0 = 4 ticks @ 60 Hz; row 1 = 2 ticks @ 60 Hz; row 2 = H00 (0 ticks)
    # Phrase 1 row 0 = 4 ticks @ 30 Hz; row 1 = HFF (0 ticks)
    assert li.total_ticks == 4 + 2 + 4
    expected_sec = (4 + 2) / 60.0 + 4 / 30.0
    assert li.total_seconds == pytest.approx(expected_sec)

    events = list(s.iter_note_events())
    assert [e.note for e in events] == ["C-4", "E-4", "G-4"]
    assert events[1].end_reason == "note_cut"
    assert events[1].duration_ticks == 1

    # Test Hxy loop inside phrase (H20 on row 2 loops back to row 0 twice -> visits rows 0,1 three times!)
    s2 = LSDJSong(name="LOOPH", tempo=150)
    s2.set_song_chain(0, 0, 0)
    s2.set_chain_step(0, 0, 0)
    s2.set_cell(0, 0, 0, note="C-4", instrument=0)
    s2.set_cell(0, 2, 0, effects=["H20"])
    s2.set_cell(0, 3, 0, effects=["HFF"])
    li2 = get_loop_info(s2)
    assert li2.termination_reason == "halt"
    # 3 iterations of rows 0, 1 + 1 visit to row 2 (after loop count exhausted) = 7 rows * 6 ticks = 42 ticks
    assert li2.total_ticks == 42


def test_lsdj_version_command_shift_and_format_versions() -> None:
    """Verify v8+ command B insertion shift and pre-v8 vs v8+ instrument/synth bit encodings."""
    # Pre-v8 vs v8+ command encoding
    assert decode_lsdj_command_byte(1, 7) == "A"
    assert decode_lsdj_command_byte(2, 7) == "C"
    assert decode_lsdj_command_byte(14, 7) == "S"
    assert encode_lsdj_command_code("A", 7) == 1
    assert encode_lsdj_command_code("S", 7) == 14
    with pytest.raises(FormatError, match="format_version >= 8"):
        encode_lsdj_command_code("B", 7)

    assert decode_lsdj_command_byte(1, 8) == "B"
    assert decode_lsdj_command_byte(2, 8) == "A"
    assert decode_lsdj_command_byte(3, 8) == "C"
    assert decode_lsdj_command_byte(15, 8) == "S"
    assert encode_lsdj_command_code("B", 8) == 1
    assert encode_lsdj_command_code("A", 8) == 2
    assert encode_lsdj_command_code("S", 8) == 15

    # Round-trip Wave instrument & Synth across v3, v6, v7, v9, v10, v16, v22
    for ver in (3, 5, 6, 7, 9, 10, 11, 16, 22):
        s = LSDJSong(name=f"V{ver}", tempo=280, format_version=ver)  # >255 BPM wrap check too!
        s.instruments[1] = LSDJInstrument(
            name="WVT",
            instrument_type="wave",
            allocated=True,
            wave_volume=0xA8,
            synth=3,
            wave=0x30 if ver >= 16 else 0x35,
            play_mode="manual",
            wave_length=12,
            wave_speed=5,
            loop_pos=6,
            vibrato_shape="sawtooth",
            plv_speed="tick",
        )
        s.synths[2] = LSDJSynth(
            waveform="square",
            filter="bandpass",
            resonance_start=9,
            resonance_end=4 if ver >= 5 else 9,
            cutoff_start=0x88,
            cutoff_end=0x22,
            limit_start=11,
            limit_end=5,
        )
        b = s.to_bytes()
        r = load_song_from_bytes(b)
        assert r.tempo == 280
        assert r.format_version == ver
        assert r.instruments[1].play_mode == "manual"
        assert r.instruments[1].wave_length == 12
        assert r.instruments[1].wave_speed == 5
        assert r.instruments[1].loop_pos == 6
        assert r.instruments[1].synth == 3
        assert r.synths[2].resonance_start == 9
        assert r.synths[2].limit_start == 11
        assert r.synths[2].limit_end == 5
        if ver >= 5:
            assert r.synths[2].resonance_end == 4

    # Effect decoder coverage
    assert decode_lsdj_effect(Effect("H", 0xFF)).name == "Stop Playback"
    assert decode_lsdj_effect(Effect("T", 0x10)).value == 272
    assert decode_lsdj_effect(Effect("A", 0x20)).name == "Stop Table"
    assert decode_lsdj_effect(Effect("P", 0xFE)).value == -2


def test_lsdj_standalone_instrument_table_wave_transfer() -> None:
    """Verify standalone export/import of instruments, tables, and 4-bit wavetables between songs."""
    src = load_song(LSDSNG_FIXTURE)
    assert isinstance(src, LSDJSong)
    dst = LSDJSong(name="TARGET", tempo=130)

    inst_patch = src.export_instrument(0)
    tbl_patch = src.export_table(0)
    wave_patch = src.export_wavetable(0)
    raw_wave = src.wavetables[0].to_raw_bytes()
    assert len(raw_wave) == 16

    dst.import_instrument(5, inst_patch)
    dst.import_table(3, tbl_patch)
    dst.import_wavetable(16, wave_patch)
    dst.import_wavetable(17, raw_wave)

    reloaded = load_song_from_bytes(dst.to_bytes())
    assert isinstance(reloaded, LSDJSong)
    assert reloaded.instruments[5].name == "LEAD"
    assert reloaded.instruments[5].pulse_width == 2
    assert reloaded.tables[3].steps[2].cmd1 == "B"
    assert reloaded.tables[3].steps[2].val1 == 0x84
    assert reloaded.wavetables[16].data == src.wavetables[0].data
    assert reloaded.wavetables[17].data == src.wavetables[0].data
    assert reloaded.synths[1].wave_overwritten is True


def test_lsdj_midi_json_and_cli_integration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify MIDI export, JSON export, and all 6 CLI subcommands on .lsdsng and .sav."""
    song = load_song(LSDSNG_FIXTURE)
    midi_bytes = song.to_midi(max_loops=1)
    assert midi_bytes.startswith(b"MThd")
    assert b"MTrk" in midi_bytes

    payload = json.loads(song.to_json(include_timing=True, include_note_events=True))
    assert payload["format"] == "lsdj"
    assert payload["format_metadata"]["container_format"] == "lsdsng"
    assert payload["format_metadata"]["tempo"] == 120
    assert len(payload["subsongs"][0]["note_events"]) > 0

    # CLI subcommands: probe, info, timing, instruments, tracks, diff
    assert cli_main(["probe", str(LSDSNG_FIXTURE), str(SAV_FIXTURE)]) == 0
    out = capsys.readouterr().out
    assert "lsdj" in out and "PRDEMO" in out

    assert cli_main(["info", str(SAV_FIXTURE), "--json"]) == 0
    info_json = json.loads(capsys.readouterr().out)
    assert info_json["format"] == "lsdj"
    assert info_json["n_subsongs"] == 3

    assert cli_main(["instruments", str(LSDSNG_FIXTURE), "--json"]) == 0
    inst_json = json.loads(capsys.readouterr().out)
    assert inst_json["instruments"][0]["name"] == "LEAD"

    assert cli_main(["tracks", str(LSDSNG_FIXTURE), "--order", "0"]) == 0
    tr_out = capsys.readouterr().out
    assert "C-4" in tr_out and "G01" in tr_out

    assert cli_main(["timing", str(SAV_FIXTURE), "--subsong", "2", "--json"]) == 0
    tm_json = json.loads(capsys.readouterr().out)
    assert tm_json["subsongs"][0]["termination_reason"] == "halt"

    copy_path = tmp_path / "copy.lsdsng"
    song.save(copy_path)
    assert cli_main(["diff", str(LSDSNG_FIXTURE), str(copy_path)]) == 0
    capsys.readouterr()


def test_lsdj_edit_via_generic_song_api_and_container_conversion(tmp_path: Path) -> None:
    """Verify editing a blank LSDJSong through generic Song.set_order / set_cell / set_transpose and saving as .sav."""
    s = LSDJSong(name="SCRATCH", tempo=135)
    s.set_order(0, 0, 5)
    s.set_transpose(0, 0, -5)
    s.set_cell(0, 0, 0, note="C-5", instrument=0, effects=["P08"])

    # Convert .lsdsng -> .sav directly via save(..., container_format="sav")
    sav_path = tmp_path / "converted.sav"
    s.save(sav_path, container_format="sav")
    assert sav_path.stat().st_size == LSDJ_SAV_SIZE

    bank = load_song(sav_path)
    assert isinstance(bank, LSDJSong)
    assert bank.container_format == "sav"
    assert bank.bank_info().project_count == 1
    assert bank.get_cell(0, 0, 0).note == "C-5"
    assert bank.subsong.orders.get_transpose(0, 0) == -5
    events = list(bank.iter_note_events(max_loops=1))
    assert events[0].note == "G-4"  # C-5 transposed by -5 semitones!


# regression #225
def test_lsdj_prev11_remove_unused_instruments_zero_diff_and_transpose_skips_noise_kit() -> None:
    # 1. Pre-v11 (format_version=10): remove_unused_instruments() round-trips with zero diffs
    s = LSDJSong(name="PREV11")
    s._projects[0].format_version = 10
    s.set_song_chain(0, 0, 0)
    s.set_chain_step(0, 0, 0)
    s.set_cell(0, 0, 0, note="C-5", instrument=2)
    s.instruments[2] = LSDJInstrument(name="LEAD", instrument_type="pulse")
    remap = s.remove_unused_instruments()
    assert remap == {2: 0}
    rt = LSDJSong.from_bytes(s.to_bytes())
    assert s.diff(rt) == []
    assert all(inst.sustain_level == 0 for inst in rt.instruments)

    # 2. transpose() skips CH4 Noise and KIT cells (both explicit and inherited running KIT inst)
    s2 = LSDJSong(name="TRSKIP")
    s2.instruments[0] = LSDJInstrument(name="PU", instrument_type="pulse")
    s2.instruments[1] = LSDJInstrument(name="DRM", instrument_type="kit")
    s2.instruments[2] = LSDJInstrument(name="NOI", instrument_type="noise")
    for ch in (0, 2, 3):
        s2.set_song_chain(0, ch, ch)
        s2.set_chain_step(ch, 0, ch)
    s2.set_cell(0, 0, 0, note="C-5", instrument=0)  # Pulse -> transposes to D-5
    s2.set_cell(0, 0, 2, note="C-5", instrument=1)  # KIT explicit -> stays C-5
    s2.set_cell(0, 1, 2, note="D-5")                # KIT inherited -> stays D-5
    s2.set_cell(0, 0, 3, note="B-8", instrument=2)  # Noise CH4 -> stays B-8 (no crash!)
    s2.transpose(+2)
    assert s2.get_cell(0, 0, 0).note == "D-5"
    assert s2.get_cell(0, 0, 2).note == "C-5"
    assert s2.get_cell(0, 1, 2).note == "D-5"
    assert s2.get_cell(0, 0, 3).note == "B-8"


# regression #234
def test_lsdj_transpose_shared_phrase_clone_no_corruption_and_explicit_ch3() -> None:
    # Case A: shared phrase with old_tid != chain_step_idx (phrase 5 at step 0 of chains 2 and 3)
    s_a = LSDJSong(name="CASEA")
    s_a.instruments[0] = LSDJInstrument(name="PU", instrument_type="pulse")
    s_a.set_song_chain(0, 0, 2)
    s_a.set_song_chain(0, 3, 3)
    s_a.set_chain_step(2, 0, 5)
    s_a.set_chain_step(3, 0, 5)
    s_a.set_cell(0, 0, 0, note="C-5", instrument=0)
    s_a.transpose(+2)
    assert s_a._projects[0].song_chains[0][0] == 2
    assert s_a._projects[0].song_chains[0][3] == 3
    assert s_a._projects[0].chains[2].steps[0].phrase != 5
    assert s_a._projects[0].chains[3].steps[0].phrase == 5
    assert s_a.get_cell(0, 0, 0).note == "D-5"
    assert s_a.get_cell(0, 0, 3).note == "C-5"
    rt_a = LSDJSong.from_bytes(s_a.to_bytes())
    assert s_a.diff(rt_a) == []

    # Case B: shared phrase with old_tid == chain_step_idx (phrase 0 at step 0 of chains 2 and 4)
    # Previously corrupted song_chains[0][0] by overwriting chain 2 with step_idx 0!
    s_b = LSDJSong(name="CASEB")
    s_b.instruments[0] = LSDJInstrument(name="PU", instrument_type="pulse")
    s_b.set_song_chain(0, 0, 2)
    s_b.set_song_chain(0, 3, 4)
    s_b.set_chain_step(2, 0, 0)
    s_b.set_chain_step(4, 0, 0)
    s_b.set_cell(0, 0, 0, note="C-5", instrument=0)
    s_b.transpose(+2)
    assert s_b._projects[0].song_chains[0][0] == 2
    assert s_b._projects[0].song_chains[0][3] == 4
    assert s_b._projects[0].chains[2].steps[0].phrase != 0
    assert s_b._projects[0].chains[4].steps[0].phrase == 0
    assert s_b.get_cell(0, 0, 0).note == "D-5"
    assert s_b.get_cell(0, 0, 3).note == "C-5"

    # Case C: CH0 and CH3 share the EXACT same chain (chain 2 -> phrase 5)
    s_c = LSDJSong(name="CASEC")
    s_c.instruments[0] = LSDJInstrument(name="PU", instrument_type="pulse")
    s_c.set_song_chain(0, 0, 2)
    s_c.set_song_chain(0, 3, 2)
    s_c.set_chain_step(2, 0, 5)
    s_c.set_cell(0, 0, 0, note="C-5", instrument=0)
    s_c.transpose(+2)
    ch0_chain = s_c._projects[0].song_chains[0][0]
    assert ch0_chain is not None and ch0_chain != 2
    assert s_c._projects[0].song_chains[0][3] == 2
    assert s_c._projects[0].chains[2].steps[0].phrase == 5
    assert s_c.get_cell(0, 0, 0).note == "D-5"
    assert s_c.get_cell(0, 0, 3).note == "C-5"

    # Case D: explicit channels=[3] override transposes CH3 Noise intentionally
    s_d = LSDJSong(name="CASED")
    s_d.instruments[2] = LSDJInstrument(name="NOI", instrument_type="noise")
    s_d.set_song_chain(0, 3, 1)
    s_d.set_chain_step(1, 0, 1)
    s_d.set_cell(0, 0, 3, note="C-5", instrument=2)
    s_d.transpose(+2)  # default channels=None still skips CH3
    assert s_d.get_cell(0, 0, 3).note == "C-5"
    s_d.transpose(+2, channels=[3])  # explicit override transposes CH3!
    assert s_d.get_cell(0, 0, 3).note == "D-5"
    s_d.transpose(-100, channels=[3], clamp=True)
    assert s_d.get_cell(0, 0, 3).note == "C-3"
    s_d.transpose(+300, channels=[3], clamp=True)
    assert s_d.get_cell(0, 0, 3).note == "D-24"
