"""Regression tests for v1.3.2 (#158-#166)."""

from __future__ import annotations

import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from pulseroll import (
    A2MSong,
    BambooTrackerSong,
    DMFSong,
    Effect,
    FTMInstrument,
    FTMSong,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceSample,
    FurnaceSong,
    FurnaceWavetable,
    VT2Song,
    as_pcm,
    get_loop_info,
    load_song,
    load_song_from_bytes,
    probe_bytes,
)
from pulseroll.errors import FormatError
from pulseroll.formats.dmf.instruments import DMFInstrument, DMFMacro
from pulseroll.formats.famitracker.effects import (
    FTM_EFFECT_ID_TO_CODE,
    effect_code_to_id,
    effect_id_to_code,
)
from pulseroll.formats.furnace.blocks import STABLE_FUR_VERSION
from pulseroll.formats.furnace.instruments import FMFeature, FMOperator, SampleMapFeature
from pulseroll.formats.vt2.codec import DEFAULT_VT2_INT_FREQ

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# #158: Furnace (.fur) stable v232 INFO serialization + INF2 auto-upgrade
# ---------------------------------------------------------------------------


def test_158_furnace_default_writes_stable_v232_info_and_auto_upgrades_inf2() -> None:
    song = FurnaceSong(
        title="Stable Demo",
        author="Composer",
        chips=[FurnaceChip(0x83, 6, flags="clockSel=0\n"), FurnaceChip(0x03, 4)],
        n_rows=16,
        tick_hz=60.0,
        speeds=(6, 5),
        compressed=False,
    )
    song.comment = "Multi-chip stable INFO"
    song.grooves = [[5, 3], [4, 4, 6]]
    song.instruments = [
        FurnaceInstrument(
            name="FM1",
            type=1,
            fm=FMFeature(alg=3, fb=4, operators=[FMOperator(tl=12, ar=31)] * 4),
        )
    ]
    song.wavetables = [FurnaceWavetable(data=[0, 5, 10, 15], max_val=15)]
    song.samples = [FurnaceSample(name="Snare", depth=16, c4_rate=16000, data=as_pcm([0, 4000, -4000], 2))]
    song.set_cell(0, 0, 0, note="C-4", instrument=0, volume=127, effects=[Effect("09", 0)])
    song.add_subsong("Boss")
    song.current_subsong = 1
    song.subsong.virtual_tempo_num = 120
    song.subsong.virtual_tempo_den = 150
    song.set_cell(0, 0, 6, note="G-4", instrument=0, volume=15)
    song.current_subsong = 0

    raw = song.to_bytes()
    assert raw[:16] == b"-Furnace module-"
    version = struct.unpack_from("<H", raw, 16)[0]
    info_ptr = struct.unpack_from("<I", raw, 20)[0]
    assert version == STABLE_FUR_VERSION == 232
    assert raw[info_ptr : info_ptr + 4] == b"INFO"
    assert b"SONG" in raw
    assert b"ADIR" in raw
    assert b"INF2" not in raw

    pr = probe_bytes(raw)
    assert pr.supported and pr.metadata["info_block"] == "INFO" and pr.metadata["format_version"] == 232

    reloaded = load_song_from_bytes(raw)
    assert isinstance(reloaded, FurnaceSong)
    assert reloaded.format_version == 232
    assert reloaded.n_subsongs == 2
    assert reloaded.subsongs[0].channel_enabled == [True] * 10
    assert reloaded.grooves == [[5, 3], [4, 4, 6]]
    assert reloaded.subsongs[1].name == "Boss"
    assert song.diff(reloaded) == []
    assert raw == reloaded.to_bytes()

    # Compound legacy channel counts (SegaPCM 5ch -> 0xA9, YM2610 13ch -> 0x09) stay in INFO
    s_arc = FurnaceSong(chips=[FurnaceChip(0x82, 8), FurnaceChip(0x9B, 5)], n_rows=8, compressed=False)
    b_arc = s_arc.to_bytes()
    assert struct.unpack_from("<H", b_arc, 16)[0] == 232
    assert b_arc[32:36] == b"INFO"
    r_arc = FurnaceSong.from_bytes(b_arc)
    assert [(c.chip_id, c.channels) for c in r_arc.chips] == [(0x82, 8), (0x9B, 5)]

    # INF2-only features automatically upgrade to INF2 (v245/v246/v248)
    s_freq = FurnaceSong(n_rows=4, compressed=False)
    s_freq.set_note(0, 0, 0, "FREQ:44000")
    b_freq = s_freq.to_bytes()
    assert struct.unpack_from("<H", b_freq, 16)[0] == 248 and b_freq[32:36] == b"INF2"

    s_spd = FurnaceSong(n_rows=4, speeds=(300,), compressed=False)
    b_spd = s_spd.to_bytes()
    assert struct.unpack_from("<H", b_spd, 16)[0] == 245 and b_spd[32:36] == b"INF2"

    s_sm180 = FurnaceSong(n_rows=4, compressed=False)
    s_sm180.instruments = [
        FurnaceInstrument(name="BigMap", sample_map=SampleMapFeature(flags=1, sample_map=[(i, 0) for i in range(180)]))
    ]
    b_sm180 = s_sm180.to_bytes()
    assert struct.unpack_from("<H", b_sm180, 16)[0] == 246 and b_sm180[32:36] == b"INF2"

    # Explicit format_version=232 rejects INF2-only features with FormatError
    with pytest.raises(FormatError):
        s_freq.to_bytes(format_version=232)

    # Explicit format_version=245 forces INF2 even on a simple song
    b_explicit_inf2 = FurnaceSong(n_rows=4, compressed=False).to_bytes(format_version=245)
    assert struct.unpack_from("<H", b_explicit_inf2, 16)[0] == 245 and b_explicit_inf2[32:36] == b"INF2"


# ---------------------------------------------------------------------------
# #159: FamiTracker / Dn-FamiTracker effect IDs 33..44 + chip-aware round-trip
# ---------------------------------------------------------------------------


def test_159_ftm_effect_ids_33_to_44_and_groove_roundtrip() -> None:
    # Exact canonical wire IDs from Dn-FamiTracker Effect.h / Furnace ftm.cpp
    assert FTM_EFFECT_ID_TO_CODE[33] == "L"
    assert FTM_EFFECT_ID_TO_CODE[34] == "O"
    assert FTM_EFFECT_ID_TO_CODE[35] == "T"
    assert FTM_EFFECT_ID_TO_CODE[36] == "Z"
    assert FTM_EFFECT_ID_TO_CODE[37] == "E"
    assert FTM_EFFECT_ID_TO_CODE[38] == "Z"
    assert FTM_EFFECT_ID_TO_CODE[39] == "W"
    assert FTM_EFFECT_ID_TO_CODE[40] == "H"
    assert FTM_EFFECT_ID_TO_CODE[41] == "I"
    assert FTM_EFFECT_ID_TO_CODE[42] == "="
    assert FTM_EFFECT_ID_TO_CODE[43] == "K"
    assert FTM_EFFECT_ID_TO_CODE[44] == "N"

    assert effect_code_to_id("L", channel_id=0) == 33
    assert effect_code_to_id("O", channel_id=0) == 34
    assert effect_code_to_id("T", channel_id=0) == 35
    assert effect_code_to_id("Z", channel_id=11) == 36  # N163
    assert effect_code_to_id("E", channel_id=19) == 37  # FDS volume
    assert effect_code_to_id("Z", channel_id=19) == 38  # FDS auto-FM
    assert effect_code_to_id("W", channel_id=26) == 39  # S5B noise freq
    assert effect_code_to_id("H", channel_id=20) == 40  # VRC7 port
    assert effect_code_to_id("I", channel_id=20) == 41  # VRC7 write

    # Chip-aware decode avoids silent letter collision: ID 36 on non-N163 channel decodes as #24 and round-trips to 36
    assert effect_id_to_code(36, channel_id=11) == "Z"
    assert effect_id_to_code(36, channel_id=0) == "#24"
    assert effect_code_to_id("#24", channel_id=0) == 36
    assert effect_id_to_code(37, channel_id=19) == "E"
    assert effect_id_to_code(37, channel_id=0) == "#25"
    assert effect_code_to_id("#25", channel_id=0) == 37

    # Groove (O00) timing and wire round-trip: speed 6 vs groove [12, 12] -> 2x duration preserved!
    s = FTMSong(variant="dn", n_rows=8, speed=6, tempo=150)
    s.grooves = {0: [12, 12]}
    s.set_cell(0, 0, 0, note="C-4", effects=[Effect("O", 0x00)])
    s.set_cell(0, 1, 0, effects=[Effect("L", 0x02)])
    s.set_cell(0, 2, 0, effects=[Effect("T", 0x34)])
    dur_orig = s.get_duration()
    assert dur_orig == pytest.approx(8 * 12 / 60.0)

    rt = load_song_from_bytes(s.to_bytes())
    assert isinstance(rt, FTMSong)
    assert rt.get_cell(0, 0, 0).effects == (Effect("O", 0x00),)
    assert rt.get_cell(0, 1, 0).effects == (Effect("L", 0x02),)
    assert rt.get_cell(0, 2, 0).effects == (Effect("T", 0x34),)
    assert rt.get_duration() == pytest.approx(dur_orig)
    assert s.diff(rt) == []


# ---------------------------------------------------------------------------
# #160: FamiTracker / Dn-FamiTracker NES Noise notes preserve upper octave bits
# ---------------------------------------------------------------------------


def test_160_ftm_nes_noise_notes_preserve_upper_octave_bits() -> None:
    s = FTMSong(variant="dn", n_rows=16, speed=6, tempo=150)
    # Channel 3 is NES Noise (channel_id == 3):
    # Linear 0..15 -> 0-#..F-#; linear 16..95 -> 0-#1..F-#5 (exact (note_val, octave_val) preserved!)
    test_notes = ["0-#", "7-#", "F-#", "0-#1", "6-#1", "0-#2", "F-#5"]
    for r, n in enumerate(test_notes):
        s.set_note(0, r, 3, n)

    # Bank-0 alias normalizes cleanly and pitched notes remain rejected on Noise
    s.set_note(0, 8, 3, "5-#0")
    assert s.get_cell(0, 8, 3).note == "5-#"
    with pytest.raises(ValueError):
        s.set_note(0, 9, 3, "C-4")

    raw = s.to_bytes()
    rt = load_song_from_bytes(raw)
    assert isinstance(rt, FTMSong)
    for r, n in enumerate(test_notes):
        assert rt.get_cell(0, r, 3).note == n, f"row {r}: expected {n!r}, got {rt.get_cell(0, r, 3).note!r}"
    assert rt.get_cell(0, 8, 3).note == "5-#"
    assert s.diff(rt) == []
    assert raw == rt.to_bytes()


# ---------------------------------------------------------------------------
# #161: FTM empty DPCM SAMPLES omission, dpcm_keymap smp==0, 0.5.0b variant round-trip
# ---------------------------------------------------------------------------


def test_161_ftm_dpcm_block_omission_keymap_and_050b_roundtrip() -> None:
    # 1. Empty DPCM samples omits DPCM SAMPLES block
    s = FTMSong(n_rows=8)
    s.set_note(0, 0, 0, "C-4")
    raw = s.to_bytes()
    assert b"DPCM SAMPLES" not in raw

    # 2. dpcm_keymap entries with smp == 0 and non-default pitch or delta are preserved
    ins = FTMInstrument(index=0, name="Drums")
    ins.dpcm_keymap[36] = (0, 5, -1)
    ins.dpcm_keymap[37] = (0, 0, 42)
    ins.dpcm_keymap[38] = (1, 15, 0)
    s.instruments = [ins]
    rt = load_song_from_bytes(s.to_bytes())
    assert isinstance(rt, FTMSong)
    assert rt.instruments[0].dpcm_keymap[36] == (0, 5, -1)
    assert rt.instruments[0].dpcm_keymap[37] == (0, 0, 42)
    assert rt.instruments[0].dpcm_keymap[38] == (1, 15, 0)
    assert s.diff(rt) == []

    # 3. 0.5.0b fixture round-trip preserves variant="ftm" and PARAMS v8 (no PARAMS_EXTRA / 0cc mutation)
    s_beta = load_song(FIXTURES_DIR / "ftm_050b_pat6.ftm")
    assert isinstance(s_beta, FTMSong)
    b_beta = s_beta.to_bytes()
    assert b"PARAMS_EXTRA" not in b_beta
    r_beta = load_song_from_bytes(b_beta)
    assert isinstance(r_beta, FTMSong)
    assert r_beta.variant == "ftm" and r_beta.tracker == "FamiTracker"
    assert s_beta.diff(r_beta) == []
    assert b_beta == r_beta.to_bytes()


# ---------------------------------------------------------------------------
# #162: Furnace FFxx halt plays full row duration
# ---------------------------------------------------------------------------


def test_162_furnace_ffxx_halt_full_row_duration() -> None:
    s = FurnaceSong(n_rows=16, tick_hz=60.0, speeds=(6,))
    s.set_effect(0, 3, 0, "FF00")
    rows = list(s.iter_playback_rows())
    assert len(rows) == 4
    assert [r.ticks for r in rows] == [6, 6, 6, 6]
    assert s.get_duration() == pytest.approx(24 / 60.0)
    li = get_loop_info(s)
    assert li.loops is False and li.termination_reason == "halt"
    assert li.total_seconds == pytest.approx(24 / 60.0)


# ---------------------------------------------------------------------------
# #163: Timing steady-state canonicalization (no phantom intros or loop doubling)
# ---------------------------------------------------------------------------


def test_163_timing_steady_state_canonicalization_and_parity_preservation() -> None:
    # 1. Furnace constant speed tuple (6,) -> paired 0906+0F06 (6, 6) must NOT create a phantom intro!
    fur = FurnaceSong(n_rows=4, tick_hz=60.0, speeds=(6,))
    fur.subsong.effect_columns[0] = 2
    fur.set_effect(0, 0, 0, "0906", column=0)
    fur.set_effect(0, 0, 0, "0F06", column=1)
    li = get_loop_info(fur)
    assert li.loops is True
    assert li.intro_seconds == pytest.approx(0.0)
    assert li.loop_seconds == pytest.approx(24 / 60.0)
    assert li.total_seconds == pytest.approx(fur.get_duration())

    # 2. Odd-length (6, 6) loop must NOT spuriously double loop length when speed slots are constant
    fur_odd = FurnaceSong(n_rows=5, tick_hz=60.0, speeds=(6, 6))
    li_odd = get_loop_info(fur_odd)
    assert li_odd.loops is True
    assert li_odd.intro_seconds == pytest.approx(0.0)
    assert li_odd.loop_seconds == pytest.approx(30 / 60.0)
    assert li_odd.visited_rows == 5

    # 3. DMF odd-length (6, 6) loop with paired 0905+0F05 must NOT double loop length
    dmf_odd = DMFSong(n_rows=5, tick_time_1=6, tick_time_2=6)
    dmf_odd.subsong.effect_columns[0] = 2
    dmf_odd.set_effect(0, 0, 0, "0905", column=0)
    dmf_odd.set_effect(0, 0, 0, "0F05", column=1)
    li_dmf = get_loop_info(dmf_odd)
    assert li_dmf.loops is True
    assert li_dmf.intro_seconds == pytest.approx(0.0)
    assert li_dmf.visited_rows == 5
    assert li_dmf.loop_seconds == pytest.approx(25 / 60.0)

    # 4. Asymmetric odd-length (5, 7) swing STILL preserves true 2x phase period!
    fur_swing = FurnaceSong(n_rows=5, tick_hz=60.0, speeds=(5, 7))
    li_sw = get_loop_info(fur_swing)
    assert li_sw.loops is True
    assert li_sw.visited_rows == 10
    assert li_sw.loop_seconds == pytest.approx((5 + 7) * 5 / 60.0)

    # 5. Unpaired 0F04 mutating slot 1 in an odd-length (6, 6) loop STILL preserves true 2x phase period!
    fur_asym = FurnaceSong(n_rows=3, tick_hz=60.0, speeds=(6, 6))
    fur_asym.set_effect(0, 0, 0, "0F04")
    li_asym = get_loop_info(fur_asym)
    assert li_asym.loops is True
    assert li_asym.visited_rows == 6


# ---------------------------------------------------------------------------
# #164: A2M trailing 0x80 order-table wrap loops cleanly
# ---------------------------------------------------------------------------


def test_164_a2m_trailing_0x80_order_wrap_loops_and_rolls_out() -> None:
    s = A2MSong(n_channels=9, n_rows=8, tempo=50, speed=6)
    s.set_note(0, 0, 0, "C-4", instrument=0)
    s.append_order_pattern(1)
    s.set_note(1, 0, 0, "G-4", instrument=0)

    rt = load_song_from_bytes(s.to_bytes(), filename="wrap.a2m")
    assert isinstance(rt, A2MSong)
    li = get_loop_info(rt)
    assert li.loops is True
    assert li.termination_reason == "order_wrap"
    assert li.loop_target == (0, 0)
    assert li.intro_seconds == pytest.approx(0.0)
    assert li.loop_seconds == pytest.approx(16 * 6 / 50.0)

    evs2 = list(rt.iter_note_events(max_loops=2))
    assert len(evs2) == 4
    assert [e.loop_iteration for e in evs2] == [0, 0, 1, 1]
    assert max(e.end_seconds for e in evs2) == pytest.approx(2 * li.loop_seconds)


# ---------------------------------------------------------------------------
# #165: BambooTracker, VT2, and DefleMask upstream replayer parity fixes
# ---------------------------------------------------------------------------


def test_165_btm_vt2_dmf_replayer_parity_fixes() -> None:
    # 1. BTM 0F 00 sets speed=1 and disables groove
    btm_f0 = BambooTrackerSong(n_rows=4)
    btm_f0.grooves = [[6, 4]]
    btm_f0.set_effect(0, 0, 0, "0O00")
    btm_f0.set_effect(0, 2, 0, "0F00")
    assert [r.ticks for r in btm_f0.iter_playback_rows()] == [6, 4, 1, 1]

    # 2. BTM out-of-range 0Bxx is ignored
    btm_oob_b = BambooTrackerSong(n_rows=4)
    btm_oob_b.set_effect(0, 1, 0, "0B05")  # only 1 order (0) exists
    assert len(list(btm_oob_b.iter_playback_rows())) == 4

    # 3. BTM out-of-range 0Dxx is ignored
    btm_oob_d = BambooTrackerSong(n_rows=4)
    btm_oob_d.orders.append_order([1] * btm_oob_d.n_channels)
    btm_oob_d.set_effect(0, 1, 0, "0D10")  # row 16 >= n_rows 4 -> ignored!
    rows_d = list(btm_oob_d.iter_playback_rows())
    assert len(rows_d) == 8

    # 4. BTM same-row 0B / 0C / 0D sequential override (later channel wins!)
    btm_seq = BambooTrackerSong(n_rows=4)
    btm_seq.orders.append_order([1] * btm_seq.n_channels)
    btm_seq.set_effect(0, 1, 0, "0C00")  # halt on ch 0
    btm_seq.set_effect(0, 1, 1, "0D00")  # overridden by pattern break on ch 1!
    rows_seq = list(btm_seq.iter_playback_rows())
    assert [(r.order_idx, r.row) for r in rows_seq] == [(0, 0), (0, 1), (1, 0), (1, 1), (1, 2), (1, 3)]

    # 5. VT2 omitted IntFreq= defaults to 48_828 mHz (48.828 Hz)
    assert DEFAULT_VT2_INT_FREQ == 48_828
    vt_raw = (
        "[Module]\nVortexTrackerII=1\nSpeed=3\nPlayOrder=0\n\n"
        "[Pattern0]\n....|..|C-4 1... ....|--- .... ....|--- .... ....\n"
    ).encode("ascii")
    vt = load_song_from_bytes(vt_raw, filename="no_intfreq.vt2")
    assert isinstance(vt, VT2Song)
    assert vt.int_freq == 48_828
    assert vt.subsong.tick_hz == pytest.approx(48.828)

    # 6. DMF legacy v17 GB software volume macro preserved across load -> save -> reload
    s17 = load_song(FIXTURES_DIR / "dmf_v17_gb_legacy.dmf")
    assert isinstance(s17, DMFSong)
    assert s17.instruments[0].vol_macro.values == [15, 10, 5, 0]
    b17 = s17.to_bytes()
    assert zlib.decompress(b17)[16] == 17  # emitted as v17 so Furnace/DefleMask plays GB vol_macro
    r17 = load_song_from_bytes(b17)
    assert isinstance(r17, DMFSong)
    assert r17.instruments[0].vol_macro.values == [15, 10, 5, 0]
    assert s17.diff(r17) == []
    assert b17 == r17.to_bytes()

    # Programmatic GB song with vol_macro also round-trips as v17
    gb_dmf = DMFSong(system_id=0x04, n_rows=8)
    gb_dmf.instruments = [DMFInstrument(name="SoftEnv", mode=0, vol_macro=DMFMacro(values=[15, 12, 8, 4, 0]))]
    gb_dmf.set_note(0, 0, 0, "C-4", instrument=0)
    gb_rt = DMFSong.from_bytes(gb_dmf.to_bytes())
    assert gb_rt.instruments[0].vol_macro.values == [15, 12, 8, 4, 0]


# ---------------------------------------------------------------------------
# #166: Thread-safety race in probe / instruments builtin registry startup
# ---------------------------------------------------------------------------


def test_166_concurrent_startup_load_song_and_probe_thread_safe() -> None:
    script = f"""
import concurrent.futures
from pathlib import Path
import pulseroll

fixtures = sorted(p for p in Path({str(FIXTURES_DIR)!r}).iterdir() if p.is_file())[:12]

def worker(idx: int) -> None:
    p = fixtures[idx % len(fixtures)]
    pr = pulseroll.probe_file(p)
    assert pr.supported, f"probe failed for {{p.name}}: {{pr}}"
    s = pulseroll.load_song(p)
    assert s.n_channels >= 1

with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
    futs = [ex.submit(worker, i) for i in range(48)]
    for f in futs:
        f.result()
"""
    # Run in 3 fresh Python subprocesses so module-level lazy registration is exercised every time
    for _ in range(3):
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, f"Concurrent startup failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
