"""Golden binary and text fixture tests across all 10 supported tracker formats.

The compact test vectors under ``tests/fixtures/`` cover all 14 formats
(Furnace, FamiTracker / 0CC / Dn-FamiTracker, AHX, HivelyTracker, DefleMask,
Vortex Tracker II, GoatTracker 2, BambooTracker, Reality AdLib Tracker, and
AdLib Tracker II). All fixtures are minimal, copyright-free synthetic vectors
constructed from the wire-level format specifications: 19 exercise legacy or
non-canonical wire layouts that ``pulseroll`` never emits (verifying migration
and legacy decoding), while the remaining 14 exercise canonical current-version
wire layouts. Real-world external tracker exports are tested separately via
``tests/test_local_corpus.py`` when ``PULSEROLL_CORPUS_DIR`` is set.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import pytest

from pulseroll import (
    A2MSong,
    AHXSong,
    BambooTrackerSong,
    DMFSong,
    Effect,
    FTMSong,
    FurnaceSong,
    GoatTrackerSong,
    HVLSong,
    LSDJSong,
    RADSong,
    VT2Song,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"
HVL2WAV_BIN = os.environ.get("HVL2WAV") or os.environ.get("HVL2WAV_BIN") or shutil.which("hvl2wav") or ""


def _fixture(name: str) -> Path:
    path = FIXTURES_DIR / name
    assert path.is_file(), f"Missing golden fixture: {path}"
    return path


# ---------------------------------------------------------------------------
# Furnace golden fixtures
# ---------------------------------------------------------------------------


def test_golden_furnace_v55_legacy_patr_smpl_flags() -> None:
    path = _fixture("furnace_v55_legacy_patr.fur")
    pr = probe_file(path)
    assert pr.supported and pr.detected_format == "fur"
    assert pr.metadata["format_version"] == 55

    song = load_song(path)
    assert isinstance(song, FurnaceSong)
    assert song.title == "Legacy v55"
    # Legacy < 95 PATR 8-byte header decoded without 2-byte shift
    c0 = song.get_cell(0, 0, 0)
    assert c0.note == "C-4"
    assert c0.instrument == 0
    assert c0.volume == 15
    assert c0.effects == (Effect("04", 0x81),)
    assert song.get_cell(0, 1, 0).note == "off"
    tr0 = song.get_track_at(0, 0)
    assert tr0 is not None and tr0.name == "Pat55"

    # Legacy < 58 SMPL with depth=0 normalized to 16-bit PCM
    assert len(song.samples) == 1
    assert song.samples[0].depth == 16
    assert list(song.samples[0].data) == [0, 8000, -8000, 1000]

    # Legacy < 119 32-bit chip flags preserved in chip.flags
    assert "legacyFlags=7" in song.chips[0].flags

    # Legacy INFO compat flags mapped into CFLG
    assert song.compat_flags_raw is not None and song.compat_flags_raw.payload is not None
    cflg = song.compat_flags_raw.payload.decode("utf-8")
    assert "limitSlides=true" in cflg
    assert "linearPitch=1" in cflg

    # Round-trip save -> reload -> diff clean & byte-stable
    b1 = song.to_bytes()
    reloaded = load_song_from_bytes(b1)
    assert song.diff(reloaded) == []
    assert b1 == reloaded.to_bytes()


def test_golden_furnace_v119_info_and_legacy_inst_rename() -> None:
    path = _fixture("furnace_v119_info_inst.fur")
    song = load_song(path)
    assert isinstance(song, FurnaceSong)
    assert song.chips[0].flags == "clockSel=1\n"
    assert len(song.instruments) == 1
    assert song.instruments[0].name == "LegacyFM"
    assert song.instruments[0].legacy_raw is not None
    assert song.get_cell(0, 0, 0).note == "C-4"

    # Renaming a legacy < 127 INST preserves its trailing synth bytes verbatim!
    song.instruments[0].name = "RenamedFM"
    saved = song.to_bytes()
    reloaded = load_song_from_bytes(saved)
    assert isinstance(reloaded, FurnaceSong)
    assert reloaded.instruments[0].name == "RenamedFM"
    assert reloaded.instruments[0].legacy_raw is not None
    assert reloaded.instruments[0].legacy_raw.payload is not None
    assert reloaded.instruments[0].legacy_raw.payload.endswith(b"\x11\x22\x33\x44\x55\x66\x77\x88")

    # Compat flags from v119 preserved in CFLG
    assert reloaded.compat_flags_raw is not None and reloaded.compat_flags_raw.payload is not None
    cflg = reloaded.compat_flags_raw.payload.decode("utf-8")
    assert "continuousVibrato=true" in cflg
    assert "brokenSpeedSel=true" in cflg


def test_golden_furnace_v157_adir_null_slot_preservation() -> None:
    path = _fixture("furnace_v157_ins2_adir.fur")
    song = load_song(path)
    assert isinstance(song, FurnaceSong)
    assert len(song.asset_dirs_raw) == 3
    assert song.asset_dirs_raw[0] is None
    assert song.asset_dirs_raw[1] is not None and song.asset_dirs_raw[1].tag == b"ADIR"
    assert song.asset_dirs_raw[2] is None

    # Default INFO fills null and truncated (<4-byte) ADIR slots with valid 4-byte empty ADIR blocks for Furnace 0.6.8.3
    reloaded = load_song_from_bytes(song.to_bytes())
    assert isinstance(reloaded, FurnaceSong)
    assert len(reloaded.asset_dirs_raw) == 3
    assert reloaded.asset_dirs_raw[0] is not None and reloaded.asset_dirs_raw[0].payload == b"\x00\x00\x00\x00"
    assert reloaded.asset_dirs_raw[1] is not None and reloaded.asset_dirs_raw[1].payload == b"\x00\x00\x00\x00"
    assert reloaded.asset_dirs_raw[2] is not None and reloaded.asset_dirs_raw[2].payload == b"\x00\x00\x00\x00"

    # Explicit INF2 (v245) preserves sparse None null slots verbatim
    reloaded_inf2 = load_song_from_bytes(song.to_bytes(format_version=245))
    assert isinstance(reloaded_inf2, FurnaceSong)
    assert len(reloaded_inf2.asset_dirs_raw) == 3
    assert reloaded_inf2.asset_dirs_raw[0] is None
    assert reloaded_inf2.asset_dirs_raw[1] is not None
    assert reloaded_inf2.asset_dirs_raw[2] is None


def test_golden_furnace_v245_inf2_and_v254_modern() -> None:
    p245 = _fixture("furnace_v245_inf2.fur")
    pr = probe_file(p245)
    assert pr.supported and pr.metadata["compressed"] is True and pr.metadata["info_block"] == "INF2"
    s245 = load_song(p245)
    assert isinstance(s245, FurnaceSong)
    assert s245.get_cell(0, 0, 2).note == "E-4"
    assert s245.get_cell(0, 0, 2).effects == (Effect("09", 0x00),)
    assert s245.grooves == [[5, 3]]
    assert [r.ticks for r in s245.iter_playback_rows()] == [5, 3, 5, 3]
    assert s245.diff(load_song_from_bytes(s245.to_bytes())) == []

    p254 = _fixture("furnace_v254_modern.fur")
    s254 = load_song(p254)
    assert isinstance(s254, FurnaceSong)
    assert s254.get_cell(0, 0, 0).note == "FREQ:44000"
    ins = s254.instruments[0]
    assert ins.sample_map is not None and len(ins.sample_map.sample_map) == 180
    assert ins.nes_dpcm is not None and len(ins.nes_dpcm.dpcm_map) == 180
    b254 = s254.to_bytes()
    r254 = load_song_from_bytes(b254)
    assert s254.diff(r254) == []
    assert b254 == r254.to_bytes()


# ---------------------------------------------------------------------------
# FamiTracker / 0CC / Dn-FamiTracker golden fixtures
# ---------------------------------------------------------------------------


def test_golden_ftm_classic_legacy_beta_0cc_and_dn() -> None:
    # 1. Classic 0.4.6 (0x0440)
    s_cls = load_song(_fixture("ftm_0440_classic.ftm"))
    assert isinstance(s_cls, FTMSong)
    assert s_cls.variant == "ftm"
    assert s_cls.get_cell(0, 0, 0).note == "C-4"
    # C00 on row 2 halts before row 2's ticks -> 2 rows * 6 ticks @ 60 Hz = 0.2s
    rows = list(s_cls.iter_playback_rows())
    assert [r.ticks for r in rows] == [6, 6, 0]
    assert s_cls.get_duration() == pytest.approx(12 / 60.0)
    assert s_cls.diff(load_song_from_bytes(s_cls.to_bytes())) == []

    # 2. Legacy 0x0210 (PARAMS v2 vib=0, FRAMES v1, SEQUENCES v2, INST_FDS v2, PATTERNS v2 legacy portamento-off ID 7)
    s_leg = load_song(_fixture("ftm_legacy_v1_v2.ftm"))
    assert isinstance(s_leg, FTMSong)
    assert s_leg.vibrato_style == 0
    assert s_leg.sequences[0].data == [15, 15, 8]
    assert s_leg.instruments[0].name == "OldFDS"
    assert len(s_leg.instruments[0].fds_sequences) == 3
    assert s_leg.instruments[0].fds_sequences[0].data == [31, 16]
    assert s_leg.get_cell(0, 0, 0).effects == (Effect("3", 0x00),)  # legacy portamento-off (ID 7) migrated to 300
    assert s_leg.diff(load_song_from_bytes(s_leg.to_bytes())) == []

    # 3. 0.5.0 beta (0x0450, PARAMS v8, HEADER v4 highlights, PATTERNS v6 1-byte row & compact FX)
    s_beta = load_song(_fixture("ftm_050b_pat6.ftm"))
    assert isinstance(s_beta, FTMSong)
    assert s_beta.variant == "ftm" and s_beta.tracker == "FamiTracker"
    assert s_beta.global_semitone == 2 and s_beta.global_cent == -10
    assert s_beta.subsong.highlight_a == 3 and s_beta.subsong.highlight_b == 12
    c_beta = s_beta.get_cell(0, 3, 0)
    assert c_beta.note == "C-4" and c_beta.volume == 12
    assert c_beta.effects == (None, Effect("4", 0x42))
    b_beta = s_beta.to_bytes()
    r_beta = load_song_from_bytes(b_beta)
    assert isinstance(r_beta, FTMSong)
    # 0.5.0 beta round-trip preserves variant="ftm" and global tuning via PARAMS v8 (s_beta.diff(r_beta) == [])
    assert r_beta.variant == "ftm" and r_beta.tracker == "FamiTracker"
    assert s_beta.diff(r_beta) == []
    assert r_beta.global_semitone == 2 and r_beta.global_cent == -10
    assert r_beta.get_cell(0, 3, 0) == c_beta
    assert r_beta.diff(load_song_from_bytes(r_beta.to_bytes())) == []
    assert b_beta == r_beta.to_bytes()

    # 4. 0CC with echo notes ^0..^3 + grooves + S5B
    p_0cc = _fixture("zerocc_echo_s5b.0cc")
    assert probe_file(p_0cc).metadata["variant"] == "0cc"
    s_0cc = load_song(p_0cc)
    assert isinstance(s_0cc, FTMSong)
    assert s_0cc.variant == "0cc"
    assert [s_0cc.get_cell(0, r, 0).note for r in range(4)] == ["echo", "^1", "^2", "^3"]
    b_0cc = s_0cc.to_bytes()
    assert b_0cc.startswith(b"FamiTracker Module")
    r_0cc = load_song_from_bytes(b_0cc, filename="zerocc_echo_s5b.0cc")
    assert [r_0cc.get_cell(0, r, 0).note for r in range(4)] == ["echo", "^1", "^2", "^3"]
    assert s_0cc.diff(r_0cc) == []

    # 5. Real Dn-FamiTracker 0.5.0+ 21-byte magic ("Dn-FamiTracker Module")
    p_dn21 = _fixture("dn_050_21byte_magic.dnm")
    pr_dn21 = probe_file(p_dn21)
    assert pr_dn21.supported and pr_dn21.metadata["variant"] == "dn"
    s_dn21 = load_song(p_dn21)
    assert isinstance(s_dn21, FTMSong)
    assert s_dn21.variant == "dn" and s_dn21.tracker == "Dn-FamiTracker"
    assert s_dn21.global_semitone == -1 and s_dn21.global_cent == 25
    b_dn21 = s_dn21.to_bytes()
    assert b_dn21.startswith(b"FamiTracker Module")
    assert probe_bytes(b_dn21).metadata["variant"] == "dn"
    r_dn21 = load_song_from_bytes(b_dn21)
    assert isinstance(r_dn21, FTMSong)
    assert r_dn21.variant == "dn" and r_dn21.tracker == "Dn-FamiTracker"
    assert s_dn21.diff(r_dn21) == []
    assert b_dn21 == r_dn21.to_bytes()

    # 6. Real Dn-FamiTracker 0.4.x 18-byte magic ("FamiTracker Module") + PARAMS_EMU
    p_dn18 = _fixture("dn_0440_standard_magic.dnm")
    pr_dn18 = probe_file(p_dn18)
    assert pr_dn18.supported and pr_dn18.metadata["variant"] == "dn"
    s_dn18 = load_song(p_dn18)
    assert isinstance(s_dn18, FTMSong)
    assert s_dn18.variant == "dn" and s_dn18.tracker == "Dn-FamiTracker"
    assert s_dn18.diff(load_song_from_bytes(s_dn18.to_bytes())) == []


# ---------------------------------------------------------------------------
# AHX / HivelyTracker golden fixtures
# ---------------------------------------------------------------------------


def test_golden_ahx_v0_and_nonempty_track0_and_hvl_variants() -> None:
    # 1. THX\x00: speed_multiplier forced to 1 despite b6 bits 5-6, PList fx=4 high nibble masked
    p_v0 = _fixture("ahx_v0_thx0.ahx")
    pr_v0 = probe_file(p_v0)
    assert pr_v0.supported and pr_v0.metadata["version"] == 0 and pr_v0.metadata["speed_multiplier"] == 1
    s_v0 = load_song(p_v0)
    assert isinstance(s_v0, AHXSong)
    assert s_v0.speed_multiplier == 1 and s_v0.subsong.tick_hz == 50.0
    assert s_v0.instruments[0].plist[0].fx0_param == 0x0B  # masked from 0xAB
    # Setting speed_multiplier=2 upgrades THX\x00 -> THX\x01 on save
    s_v0.speed_multiplier = 2
    b_up = s_v0.to_bytes()
    assert b_up[:4] == b"THX\x01"
    assert load_song_from_bytes(b_up).subsong.tick_hz == 100.0

    # 2. THX\x01 with non-empty Track 0 (b6 & 0x80 == 0): editable, transposable, clearable!
    p_t0 = _fixture("ahx_v1_nonempty_track0.ahx")
    s_t0 = load_song(p_t0)
    assert isinstance(s_t0, AHXSong)
    assert s_t0.get_cell(0, 0, 0).note == "C-3"
    assert s_t0.get_cell(0, 2, 0).note == "E-3"
    s_t0.set_note(0, 0, 0, "D-3", instrument=0)
    assert s_t0.get_cell(0, 0, 0).note == "D-3"
    s_t0.transpose(+2)
    assert s_t0.get_cell(0, 0, 0).note == "E-3"
    assert s_t0.get_cell(0, 2, 0).note == "F#3"
    saved_t0 = s_t0.to_bytes()
    assert (saved_t0[6] & 0x80) == 0  # Track 0 still saved!
    assert s_t0.diff(load_song_from_bytes(saved_t0)) == []
    s_t0.clear_channel_notes(0)
    assert s_t0.get_cell(0, 0, 0).note == ""
    assert s_t0.get_cell(0, 2, 0).note == ""

    # 3. HVL\x00 basic
    s_h0 = load_song(_fixture("hvl_v0_basic.hvl"))
    assert isinstance(s_h0, HVLSong)
    assert s_h0.format_version == 0
    assert s_h0.get_cell(0, 0, 0).effects == (Effect("C", 0x40), Effect("7", 0x80))
    assert s_h0.diff(load_song_from_bytes(s_h0.to_bytes())) == []

    # 4. HVL\x01 6-channel multi-subsong with non-empty Track 0
    s_hm = load_song(_fixture("hvl_v1_multisubsong.hvl"))
    assert isinstance(s_hm, HVLSong)
    assert s_hm.n_channels == 6 and s_hm.n_subsongs == 2
    assert s_hm.get_used_instruments(scope="order", subsong=0) == [0, 1]
    assert s_hm.get_used_instruments(scope="order", subsong=1) == [0, 1]
    assert s_hm.diff(load_song_from_bytes(s_hm.to_bytes())) == []


@pytest.mark.oracle
@pytest.mark.skipif(not (HVL2WAV_BIN and Path(HVL2WAV_BIN).is_file()), reason="hvl2wav not installed")
@pytest.mark.parametrize(
    "name",
    [
        "ahx_v0_thx0.ahx",
        "ahx_v1_nonempty_track0.ahx",
        "hvl_v0_basic.hvl",
        "hvl_v1_multisubsong.hvl",
    ],
)
def test_golden_ahx_hvl_verified_in_hvl2wav(name: str) -> None:
    path = _fixture(name)
    song = load_song(path)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        saved = tmp_dir / f"saved_{name}"
        saved.write_bytes(song.to_bytes())
        for sub_idx in range(song.n_subsongs):
            w_orig = tmp_dir / f"orig_{sub_idx}.wav"
            w_saved = tmp_dir / f"saved_{sub_idx}.wav"
            r1 = subprocess.run([HVL2WAV_BIN, "-f8000", f"-s{sub_idx}", f"-o{w_orig}", str(path)], capture_output=True)
            r2 = subprocess.run([HVL2WAV_BIN, "-f8000", f"-s{sub_idx}", f"-o{w_saved}", str(saved)], capture_output=True)
            assert r1.returncode == 0 and w_orig.is_file()
            assert r2.returncode == 0 and w_saved.is_file()
            with wave.open(str(w_orig), "rb") as wf1, wave.open(str(w_saved), "rb") as wf2:
                d1 = wf1.getnframes() / wf1.getframerate()
                d2 = wf2.getnframes() / wf2.getframerate()
                pcm1 = wf1.readframes(wf1.getnframes())
                pcm2 = wf2.readframes(wf2.getnframes())
            assert len(pcm1) > 0
            assert hashlib.sha256(pcm1).hexdigest() == hashlib.sha256(pcm2).hexdigest()
            assert abs(d1 - d2) <= 0.025
            assert abs(song.get_duration(subsong=sub_idx) - d1) <= 0.025


# ---------------------------------------------------------------------------
# DefleMask (.dmf) golden fixtures
# ---------------------------------------------------------------------------


def test_golden_dmf_v17_v18_v24_and_v27() -> None:
    # 1. v17 Game Boy: legacy vol_macro canonicalized to DMFGBParams, arp_len=2, u8 pat_len=4
    p17 = _fixture("dmf_v17_gb_legacy.dmf")
    pr17 = probe_file(p17)
    assert pr17.supported and pr17.detected_format == "dmf"
    assert pr17.metadata["format_version"] == 17
    assert pr17.metadata["title"] == "GB v17"
    s17 = load_song(p17)
    assert isinstance(s17, DMFSong)
    assert s17.arp_len == 2 and s17.subsong.n_rows == 4
    assert s17.get_cell(0, 0, 0).note == "C-4"
    assert s17.get_cell(0, 0, 0).effects == (Effect("04", 0x24),)
    assert s17.get_cell(0, 2, 0).note == "off"
    assert s17.instruments[0].gb is not None
    assert s17.instruments[0].gb.env_vol == 15
    assert s17.instruments[0].gb.sound_len == 8  # trailing 0 -> 4*2
    assert not s17.wavetables[0].is_decoded
    assert s17.wavetables[0].data == [0, 5, 15, 10]
    b17 = s17.to_bytes()
    r17 = load_song_from_bytes(b17)
    assert s17.diff(r17) == []
    assert b17 == r17.to_bytes()

    # 2. v18 C64 SID 8580: custom Hz 53, vol_is_cutoff=True, exact 0..100 duty/cutoff
    s18 = load_song(_fixture("dmf_v18_c64_legacy.dmf"))
    assert isinstance(s18, DMFSong)
    assert s18.custom_hz_enabled is True and s18.custom_hz == 53
    assert s18.subsong.tick_hz == 53.0
    c64 = s18.instruments[0].c64
    assert c64 is not None and c64.vol_is_cutoff is True and c64.duty == 50 and c64.cutoff == 64
    assert s18.get_cell(0, 0, 0).note == "A-4"
    assert s18.diff(load_song_from_bytes(s18.to_bytes())) == []

    # 3. v24 Genesis: FM + STD, time_base=1 scaling 09 02 (4 ticks) / 0F 04 (8 ticks), 8-bit + 16-bit samples
    s24 = load_song(_fixture("dmf_v24_genesis.dmf"))
    assert isinstance(s24, DMFSong)
    assert s24.time_base == 1
    assert [r.ticks for r in s24.iter_playback_rows()] == [4, 8, 4, 8]
    assert not s24.samples[0].is_decoded and not s24.samples[1].is_decoded
    assert s24.samples[0].depth == 8 and list(s24.samples[0].data) == [0, 127, -128, 0]
    assert s24.samples[1].depth == 16 and list(s24.samples[1].data) == [0, 12000, -12000, 500]
    b24 = s24.to_bytes()
    r24 = load_song_from_bytes(b24)
    assert s24.diff(r24) == []
    assert b24 == r24.to_bytes()

    # 4. v27 Genesis: UTF-8 title, pattern name at (0, 0), sample cut_start/cut_end auto-selects v27
    s27 = load_song(_fixture("dmf_v27_genesis_cuts.dmf"))
    assert isinstance(s27, DMFSong)
    assert s27.title == "Café"
    assert s27.pattern_names == {(0, 0): "Intro"}
    assert s27.samples[0].cut_start == 1 and s27.samples[0].cut_end == 3
    b27 = s27.to_bytes()
    r27 = load_song_from_bytes(b27)
    assert isinstance(r27, DMFSong)
    assert r27.format_version == 27
    assert r27.pattern_names == {(0, 0): "Intro"}
    assert r27.samples[0].cut_start == 1 and r27.samples[0].cut_end == 3
    assert s27.diff(r27) == []
    assert b27 == r27.to_bytes()


# ---------------------------------------------------------------------------
# Vortex Tracker II (.vt2) golden fixtures
# ---------------------------------------------------------------------------


def test_golden_vt2_cyrillic_and_turbosound() -> None:
    # 1. Standard CP1251 Cyrillic .vt2 with Noise=DEC, variable pattern lengths, [Info], Colors
    p_std = _fixture("vt2_standard_cyrillic.vt2")
    pr_std = probe_file(p_std)
    assert pr_std.supported and pr_std.detected_format == "vt2" and pr_std.metadata["title"] == "Привет мир"
    s_std = load_song(p_std)
    assert isinstance(s_std, VT2Song)
    assert s_std.title == "Привет мир" and s_std.author == "Автор"
    assert s_std.show_info is True and s_std.info == "Line 1 of info\nLine 2 of info"
    assert s_std.order_colors == [1, 2]
    assert s_std.extra_metadata == {"CustomTag": "KeepMe"}
    assert s_std.subsong.restart_order == 1
    assert s_std.get_row_envelope(0, 0) == 0x01A0
    assert s_std.get_row_noise(0, 0) == 15  # parsed in decimal (Noise=DEC)
    assert s_std.get_cell_envelope(0, 0, 0) == 0x0E
    assert s_std.get_cell_ornament(0, 0, 0) == 1
    assert s_std.get_cell(0, 0, 0).note == "C-4"
    assert s_std.get_cell(0, 0, 2).note == "off"
    assert s_std.instruments[0].lines[1].noise_or_env_shift == -5
    assert s_std.instruments[0].lines[2].noise_or_env_shift == 15
    # Order 0 (4 rows: row 0 = 4 ticks, rows 1..3 = 2 ticks via B..2) + Order 1 (2 rows * 2 ticks) = 14 ticks @ 48.828 Hz
    rows = list(s_std.iter_playback_rows())
    assert [r.ticks for r in rows] == [4, 2, 2, 2, 2, 2]
    assert s_std.get_duration() == pytest.approx(14 / 48.828)
    b_std = s_std.to_bytes()
    r_std = load_song_from_bytes(b_std)
    assert isinstance(r_std, VT2Song)
    assert len(s_std.ornaments) == 15 and len(s_std.instruments) == 31
    assert len(r_std.ornaments) == 15 and len(r_std.instruments) == 31
    assert s_std.diff(r_std) == []
    assert b_std == r_std.to_bytes()

    # 2. TurboSound dual-chip .vt2 with 48-char envelope-as-note row
    p_ts = _fixture("vt2_turbosound_dual.vt2")
    pr_ts = probe_file(p_ts)
    assert pr_ts.supported and pr_ts.metadata["is_turbosound"] is True
    s_ts = load_song(p_ts)
    assert isinstance(s_ts, VT2Song)
    assert s_ts.is_turbosound and s_ts.second_chip is not None
    assert s_ts.second_chip.title == "Turbo Chip 2"
    assert s_ts.second_chip.get_row_envelope(0, 0) > 0  # decoded from C-2 note
    assert s_ts.second_chip.get_row_noise(0, 0) == 0x0A
    b_ts = s_ts.to_bytes()
    r_ts = load_song_from_bytes(b_ts)
    assert isinstance(r_ts, VT2Song) and r_ts.second_chip is not None
    assert len(r_ts.ornaments) == 15 and len(r_ts.instruments) == 31
    assert len(r_ts.second_chip.ornaments) == 15 and len(r_ts.second_chip.instruments) == 31
    assert s_ts.diff(r_ts) == []
    assert b_ts == r_ts.to_bytes()


# ---------------------------------------------------------------------------
# GoatTracker 2 (.sng) golden fixtures
# ---------------------------------------------------------------------------


def test_golden_goattracker_gts2_and_gts5_mono_stereo() -> None:
    # 1. GTS2 multi-subsong with order repeat/transpose, pulse doubling, firstwave->gatetimer, speed-table conversion
    p_gts2 = _fixture("gt2_gts2_funktempo.sng")
    pr2 = probe_file(p_gts2)
    assert pr2.supported and pr2.detected_format == "goattracker"
    assert pr2.metadata["magic"] == "GTS2" and pr2.metadata["n_subsongs"] == 2
    s2 = load_song(p_gts2)
    assert isinstance(s2, GoatTrackerSong)
    assert s2.source_version == "GTS2" and s2.title == "GTS2 Funk" and s2.copyright == "2026"
    assert s2.n_subsongs == 2 and not s2.is_stereo
    # Instrument upgrades
    assert s2.instruments[0].no_hardrestart is True and s2.instruments[0].first_wave == 0x09
    assert s2.instruments[1].legato is True and s2.instruments[1].first_wave == 0x00
    # Pulse modulation speed doubled (0x04 -> 0x08)
    assert s2.pulse_table[1].right == 0x08
    # Speed table populated from ins1 vibparam, E75 funktempo, 104 porta (434 deduplicated with ins1!)
    assert len(s2.speed_table) == 3
    assert s2.instruments[0].speed_ptr == 1
    assert s2.get_cell(0, 0, 0).effects == (Effect("E", 2),)
    assert s2.get_cell(0, 1, 0).effects == (Effect("1", 3),)
    assert s2.get_cell(0, 2, 0).note == "off"
    assert s2.get_cell(0, 3, 0).note == "keyon"
    assert s2.get_cell(0, 4, 1).effects == (Effect("4", 1),)
    # Native order list repeats & transposes preserved
    ol0 = s2.get_order_list(0, subsong=0)
    assert ol0.steps[0].repeat == 2 and ol0.steps[0].transpose == 2
    assert s2.get_order_list(0, subsong=1).halts is True
    # Subsong 1: 8 rows at F04 = 32 ticks @ 50 Hz = 0.64 s
    assert s2.get_duration(subsong=1) == pytest.approx(32 / 50.0)
    b2 = s2.to_bytes()
    assert b2[:4] == b"GTS5"
    r2 = load_song_from_bytes(b2)
    assert s2.diff(r2) == []
    assert b2 == r2.to_bytes()

    # 2. GTS5 mono with per-channel tuplet tempo F84 (12*4 = 48 ticks == 8*6 = 48 ticks)
    p_mono = _fixture("gt2_gts5_mono.sng")
    s_mono = load_song(p_mono)
    assert isinstance(s_mono, GoatTrackerSong)
    assert s_mono.get_duration() == pytest.approx(48 / 50.0)
    b_mono = s_mono.to_bytes()
    assert b_mono == p_mono.read_bytes()  # exact byte-for-byte GTS5 round-trip!
    assert s_mono.diff(load_song_from_bytes(b_mono)) == []

    # 3. GTS5 6-channel dual-SID stereo
    p_st = _fixture("gt2_gts5_stereo.sng")
    pr_st = probe_file(p_st)
    assert pr_st.supported and pr_st.metadata["is_stereo"] is True and pr_st.metadata["n_channels"] == 6
    s_st = load_song(p_st)
    assert isinstance(s_st, GoatTrackerSong)
    assert s_st.is_stereo and s_st.n_channels == 6
    assert s_st.get_duration() == pytest.approx(24 / 50.0)
    b_st = s_st.to_bytes()
    assert b_st == p_st.read_bytes()
    assert s_st.diff(load_song_from_bytes(b_st)) == []


# ---------------------------------------------------------------------------
# BambooTracker golden fixtures
# ---------------------------------------------------------------------------


def test_golden_bambootracker_v161_and_v102_fixtures() -> None:
    # 1. Canonical v1.6.1 Standard 16-ch with FM/SSG/ADPCM/Drumkit + custom mixer + extra section
    p_std = _fixture("btm_v161_standard.btm")
    pr_std = probe_file(p_std)
    assert pr_std.supported and pr_std.detected_format == "btm"
    assert pr_std.metadata["version"] == "1.6.1"
    s_std = load_song(p_std)
    assert isinstance(s_std, BambooTrackerSong)
    assert s_std.title == "BTM Golden Standard"
    assert len(s_std.instruments) == 4 and len(s_std.samples) == 2
    assert not s_std.samples[0].is_decoded
    assert s_std.get_duration() == pytest.approx(92.0 / 60.0)
    b_std = s_std.to_bytes()
    assert b_std == p_std.read_bytes()
    assert s_std.diff(load_song_from_bytes(b_std, filename=p_std.name)) == []

    # 2. Canonical v1.6.1 PAL multi-subsong (Standard groove + FM3-expanded 19-ch)
    p_fm3 = _fixture("btm_v161_fm3_multisubsong.btm")
    s_fm3 = load_song(p_fm3)
    assert isinstance(s_fm3, BambooTrackerSong)
    assert len(s_fm3.subsongs) == 2
    assert s_fm3.subsongs[0].n_channels == 16 and s_fm3.subsongs[1].n_channels == 19
    assert s_fm3.get_duration(subsong=0) == pytest.approx(32.0 / 50.0)
    assert s_fm3.get_duration(subsong=1) == pytest.approx(40.0 / 50.0)
    b_fm3 = s_fm3.to_bytes()
    assert b_fm3 == p_fm3.read_bytes()
    assert s_fm3.diff(load_song_from_bytes(b_fm3, filename=p_fm3.name)) == []

    # 3. Legacy v1.0.2 migration (15ch -> 16ch ADPCM, SSG noise inversion, upgraded to v1.6.1)
    p_old = _fixture("btm_v102_legacy.btm")
    s_old = load_song(p_old)
    assert isinstance(s_old, BambooTrackerSong)
    assert s_old.source_version == "1.0.2"
    assert s_old.subsongs[0].n_channels == 16
    assert s_old.get_cell(0, 0, 6).effects == (Effect("0W", 0x1E),)
    assert s_old.get_duration() == pytest.approx(2.0)
    b_old = s_old.to_bytes()
    r_old = load_song_from_bytes(b_old, filename=p_old.name)
    assert s_old.diff(r_old) == []
    assert b_old == r_old.to_bytes()


# ---------------------------------------------------------------------------
# Reality AdLib Tracker (.rad) golden fixtures
# ---------------------------------------------------------------------------


def test_golden_rad_v10_and_v21_fixtures() -> None:
    # 1. RAD v1.0 slow-timer (18.2 Hz) with RLE description, 2-op instruments, and jump marker
    p_v1 = _fixture("rad_v10_slow_timer.rad")
    pr_v1 = probe_file(p_v1)
    assert pr_v1.supported and pr_v1.detected_format == "rad" and pr_v1.metadata["version"] == "1.0"
    s_v1 = load_song(p_v1)
    assert isinstance(s_v1, RADSong)
    assert s_v1.source_version == "1.0" and s_v1.slow_timer is True
    assert s_v1.get_duration() == pytest.approx(46.0 / 18.2)
    b_v1 = s_v1.to_bytes()
    assert b_v1[16] == 0x21
    r_v1 = load_song_from_bytes(b_v1, filename=p_v1.name)
    assert s_v1.diff(r_v1) == []
    assert b_v1 == r_v1.to_bytes()

    # 2. RAD v2.1 OPL3 4-op + instrument riff + MIDI + channel riffs + retrigger bit (bit-exact)
    p_v2 = _fixture("rad_v21_opl3_riffs.rad")
    s_v2 = load_song(p_v2)
    assert isinstance(s_v2, RADSong)
    assert len(s_v2.instruments) == 3 and len(s_v2.riffs) == 2
    assert s_v2.is_retrigger(0, 2, 0) is True
    b_v2 = s_v2.to_bytes()
    assert b_v2 == p_v2.read_bytes()
    assert s_v2.diff(load_song_from_bytes(b_v2, filename=p_v2.name)) == []

    # 3. RAD v2.1 custom BPM (200 BPM -> 80 Hz, speed 4, 8 rows = 0.4 s)
    p_bpm = _fixture("rad_v21_custom_bpm.rad")
    s_bpm = load_song(p_bpm)
    assert isinstance(s_bpm, RADSong)
    assert s_bpm.bpm == 200 and s_bpm.get_duration() == pytest.approx(0.4)
    assert s_bpm.to_bytes() == p_bpm.read_bytes()


# ---------------------------------------------------------------------------
# AdLib Tracker II (.a2m) golden fixtures
# ---------------------------------------------------------------------------


def test_golden_a2m_v3_v7_and_v14_fixtures() -> None:
    p_v3 = _fixture("a2m_v3_lzss_legacy.a2m")
    pr_v3 = probe_file(p_v3)
    assert pr_v3.supported and pr_v3.detected_format == "a2m" and pr_v3.metadata["version"] == 3
    s_v3 = load_song(p_v3)
    assert isinstance(s_v3, A2MSong)
    assert s_v3.source_version == 3 and s_v3.n_channels == 9
    assert s_v3.get_duration() == pytest.approx(16.0 / 60.0)
    b_v3 = s_v3.to_bytes()
    r_v3 = load_song_from_bytes(b_v3, filename=p_v3.name)
    assert s_v3.diff(r_v3) == []
    assert b_v3 == r_v3.to_bytes()

    p_v7 = _fixture("a2m_v7_lzss_18ch.a2m")
    s_v7 = load_song(p_v7)
    assert isinstance(s_v7, A2MSong)
    assert s_v7.source_version == 7 and s_v7.n_channels == 18
    assert s_v7.get_duration() == pytest.approx(40.0 / 60.0)
    assert s_v7.diff(load_song_from_bytes(s_v7.to_bytes(), filename=p_v7.name)) == []

    p_v14 = _fixture("a2m_v14_opl3_macros.a2m")
    s_v14 = load_song(p_v14)
    assert isinstance(s_v14, A2MSong)
    assert s_v14.source_version == 14 and s_v14.n_channels == 20 and s_v14.flag_4op == 3
    assert s_v14.get_duration() == pytest.approx(0.42)
    b_v14 = s_v14.to_bytes()
    assert b_v14 == p_v14.read_bytes()
    assert s_v14.diff(load_song_from_bytes(b_v14, filename=p_v14.name)) == []


# ---------------------------------------------------------------------------
# Little Sound DJ (.lsdsng / .sav) golden fixtures
# ---------------------------------------------------------------------------


def test_golden_lsdj_lsdsng_and_sav_fixtures() -> None:
    p_sng = _fixture("lsdj_v22_demo.lsdsng")
    pr_sng = probe_file(p_sng)
    assert pr_sng.supported and pr_sng.detected_format == "lsdj"
    assert pr_sng.metadata["container"] == "lsdsng" and pr_sng.metadata["format_version"] == 22
    s_sng = load_song(p_sng)
    assert isinstance(s_sng, LSDJSong)
    assert s_sng.container_format == "lsdsng" and s_sng.tempo == 120 and s_sng.n_channels == 4
    b_sng = s_sng.to_bytes()
    assert b_sng == p_sng.read_bytes()
    assert s_sng.diff(load_song_from_bytes(b_sng, filename=p_sng.name)) == []

    p_sav = _fixture("lsdj_bank_multi.sav")
    pr_sav = probe_file(p_sav)
    assert pr_sav.supported and pr_sav.detected_format == "lsdj"
    assert pr_sav.metadata["container"] == "sav" and pr_sav.metadata["project_count"] == 2
    s_sav = load_song(p_sav)
    assert isinstance(s_sav, LSDJSong)
    assert s_sav.container_format == "sav" and len(s_sav.subsongs) == 3
    assert s_sav.bank_info().used_blocks + s_sav.bank_info().free_blocks == 191
    b_sav = s_sav.to_bytes()
    assert b_sav == p_sav.read_bytes()
    assert s_sav.diff(load_song_from_bytes(b_sav, filename=p_sav.name)) == []
