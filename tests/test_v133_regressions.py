"""Regression tests for v1.3.3 (#169-#173)."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from pulseroll import (
    DMFSong,
    Effect,
    FTMSong,
    FurnaceChip,
    FurnaceSong,
    FurnaceSubsong,
    Track,
    get_loop_info,
    load_song,
    load_song_from_bytes,
)
from pulseroll.errors import FormatError
from pulseroll.formats.dmf.instruments import DMFGBParams, DMFInstrument, DMFMacro
from pulseroll.formats.furnace.blocks import STABLE_FUR_VERSION
from pulseroll.formats.furnace.chips import chip_channel_count
from pulseroll.types import RawBlock

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# #169: Furnace INFO preserves loaded format_version (37..238) when features fit
# ---------------------------------------------------------------------------


def test_169_furnace_preserves_loaded_info_version_and_bumps_on_new_features() -> None:
    # 1. Loaded v55 (0-instrument) and v157 INFO fixtures preserve their exact format_version
    s55 = load_song(FIXTURES_DIR / "furnace_v55_legacy_patr.fur")
    assert isinstance(s55, FurnaceSong)
    b55 = s55.to_bytes()
    r55 = load_song_from_bytes(b55)
    assert isinstance(r55, FurnaceSong)
    assert r55.format_version == 55
    assert s55.diff(r55) == []
    assert b55 == r55.to_bytes()

    s157 = load_song(FIXTURES_DIR / "furnace_v157_ins2_adir.fur")
    assert isinstance(s157, FurnaceSong)
    b157 = s157.to_bytes()
    r157 = load_song_from_bytes(b157)
    assert isinstance(r157, FurnaceSong)
    assert r157.format_version == 157
    assert s157.diff(r157) == []
    assert b157 == r157.to_bytes()

    # 2. Loaded v219 INFO song preserves v219 on untouched save
    s219 = FurnaceSong(n_rows=8, compressed=False)
    s219.set_note(0, 0, 0, "C-4")
    b219_in = s219.to_bytes(format_version=219)
    loaded219 = FurnaceSong.from_bytes(b219_in)
    assert loaded219.format_version == 219
    b219_out = loaded219.to_bytes()
    assert struct.unpack_from("<H", b219_out, 16)[0] == 219
    assert b219_out[32:36] == b"INFO"

    # 3. Loaded v236 INFO song preserves v236; INF2 v245 fixture downgrades to STABLE_FUR_VERSION (232)
    b236 = s219.to_bytes(format_version=236)
    loaded236 = FurnaceSong.from_bytes(b236)
    assert struct.unpack_from("<H", loaded236.to_bytes(), 16)[0] == 236

    s245 = load_song(FIXTURES_DIR / "furnace_v245_inf2.fur")
    assert isinstance(s245, FurnaceSong)
    r245 = load_song_from_bytes(s245.to_bytes())
    assert isinstance(r245, FurnaceSong)
    assert r245.format_version == STABLE_FUR_VERSION == 232

    # 4. Editing a loaded legacy INFO song to add a newer feature automatically bumps to v232 instead of dropping it
    s55_edited = s55.copy()
    s55_edited.grooves = [[5, 3]]
    r55_ed = load_song_from_bytes(s55_edited.to_bytes())
    assert isinstance(r55_ed, FurnaceSong)
    assert r55_ed.format_version == STABLE_FUR_VERSION == 232
    assert r55_ed.grooves == [[5, 3]]


# ---------------------------------------------------------------------------
# #170: FTM preserves empty DPCM SAMPLES presence on round-trip
# ---------------------------------------------------------------------------


def test_170_ftm_preserves_empty_dpcm_samples_block_presence() -> None:
    # ftm_0440_classic.ftm originally had an empty DPCM SAMPLES block -> preserved byte-exact
    p_cls = FIXTURES_DIR / "ftm_0440_classic.ftm"
    orig_cls = p_cls.read_bytes()
    assert b"DPCM SAMPLES" in orig_cls
    s_cls = load_song(p_cls)
    assert isinstance(s_cls, FTMSong)
    saved_cls = s_cls.to_bytes()
    assert b"DPCM SAMPLES" in saved_cls
    assert saved_cls == orig_cls

    # dn_0440_standard_magic.dnm had NO DPCM SAMPLES block -> still omitted
    p_dn = FIXTURES_DIR / "dn_0440_standard_magic.dnm"
    orig_dn = p_dn.read_bytes()
    assert b"DPCM SAMPLES" not in orig_dn
    s_dn = load_song(p_dn)
    assert isinstance(s_dn, FTMSong)
    assert b"DPCM SAMPLES" not in s_dn.to_bytes()

    # Fresh FTMSong() with no samples omits DPCM SAMPLES
    fresh = FTMSong(n_rows=8)
    assert b"DPCM SAMPLES" not in fresh.to_bytes()


# ---------------------------------------------------------------------------
# #171: Timing steady_state_loops=True fursuits phantom intro + 3+ slot speeds
# ---------------------------------------------------------------------------


def test_171_timing_steady_state_fursuits_and_three_slot_speeds() -> None:
    # 1. fursuits pattern: initial speeds=(4,), paired 0904+0F04 at (3, 48), unpaired 09/0F in order 4,
    #    paired 0904+0F04 at (4, 56) before wrapping -> zero phantom intro!
    fs = FurnaceSong(n_rows=64, tick_hz=60.0, speeds=(4,))
    for o in range(1, 5):
        fs.orders.append_order([o] * fs.n_channels)
    fs.subsong.effect_columns[0] = 2
    fs.set_cell(3, 48, 0, effects=[Effect("09", 4), Effect("0F", 4)])
    fs.set_cell(4, 0, 0, effects=[Effect("09", 6)])
    fs.set_cell(4, 2, 0, effects=[Effect("0F", 2)])
    fs.set_cell(4, 56, 0, effects=[Effect("09", 4), Effect("0F", 4)])

    li_fs = get_loop_info(fs)
    assert li_fs.loops is True
    assert li_fs.intro_seconds == pytest.approx(0.0)
    assert li_fs.loop_target == (0, 0)
    assert li_fs.total_seconds == pytest.approx(fs.get_duration())
    assert li_fs.visited_rows == 5 * 64

    # 2. 3+ slot constant speeds: paired 0904+0F04 only updates slots 0 & 1, leaving slot 2 at 6!
    s3 = FurnaceSong(n_rows=2, speeds=(6, 6, 6))
    s3.set_cell(0, 0, 0, effects=[Effect("09", 0x04)])
    s3.set_cell(0, 0, 1, effects=[Effect("0F", 0x04)])
    s3.set_cell(0, 1, 0, effects=[Effect("09", 0x06)])
    s3.set_cell(0, 1, 1, effects=[Effect("0F", 0x06)])
    s3.set_note(0, 0, 2, "C-4")
    s3.set_note(0, 1, 2, "D-4")

    li3 = get_loop_info(s3)
    assert li3.loops is True
    assert li3.visited_rows == 6
    assert li3.total_ticks == 32
    assert li3.loop_target == (0, 0)
    assert [e.duration_ticks for e in s3.iter_note_events(max_loops=1)] == [4, 6, 6, 6, 4, 6]


# ---------------------------------------------------------------------------
# #172: Furnace INFO PATR row padding, multi-subsong < v95, and chip ID guards
# ---------------------------------------------------------------------------


def test_172_furnace_info_patr_padding_multisubsong_and_chip_ids() -> None:
    # 1. _encode_patr pads shorter Track(16) to sub.n_rows=64 cleanly
    s_short = FurnaceSong(n_rows=64, compressed=False)
    s_short.subsongs[0].tracks[0][0] = Track(16)
    s_short.set_cell(0, 0, 0, note="C-4")
    b150 = s_short.to_bytes(format_version=150)
    rt150 = FurnaceSong.from_bytes(b150)
    assert rt150.format_version == 150
    assert rt150.get_cell(0, 0, 0).note == "C-4"
    assert rt150.subsong.n_rows == 64

    # 2. Multi-subsong with explicit format_version < 95 raises FormatError (not ValueError from zip)
    s_multi = FurnaceSong(compressed=False)
    s_multi.subsongs.append(FurnaceSubsong(5, n_rows=16))
    with pytest.raises(FormatError, match="multiple subsongs"):
        s_multi.to_bytes(format_version=80)

    # 3. Compound legacy chip IDs (0x02, 0x08, 0x42, 0x43, 0x46) upgrade to INF2 and reject INFO
    for compound_cid in (0x02, 0x08, 0x42, 0x43, 0x46):
        ch_cnt = chip_channel_count(compound_cid)
        s_cmp = FurnaceSong(chips=[FurnaceChip(compound_cid, ch_cnt)], n_rows=4, compressed=False)
        b_cmp = s_cmp.to_bytes()
        assert b_cmp[32:36] == b"INF2", f"compound chip 0x{compound_cid:02X} must upgrade to INF2"
        with pytest.raises(FormatError):
            s_cmp.to_bytes(format_version=232)

    # 4. All 12 post-0.6.8.3 chip IDs upgrade to INF2 and reject INFO v232
    post_0683 = (0xC9, 0xD0, 0xD2, 0xDA, 0xDB, 0xDC, 0xDD, 0xDF, 0xE1, 0xE4, 0xE7, 0xE9)
    for cid in post_0683:
        ch_cnt = chip_channel_count(cid)
        s_new = FurnaceSong(chips=[FurnaceChip(cid, ch_cnt)], n_rows=4, compressed=False)
        b_new = s_new.to_bytes()
        assert b_new[32:36] == b"INF2", f"post-0.6.8.3 chip 0x{cid:02X} must upgrade to INF2"
        with pytest.raises(FormatError):
            s_new.to_bytes(format_version=232)


# ---------------------------------------------------------------------------
# #173: Prevent silent data loss on out-of-range CFLG, legacy format_version, mixed GB DMF
# ---------------------------------------------------------------------------


def test_173_prevent_silent_data_loss_cflg_legacy_version_and_mixed_gb_dmf() -> None:
    # 1. Out-of-range CFLG integer upgrades to INF2 instead of clamping to 255/0
    for bad_val in ("300", "-1"):
        s_cflg = FurnaceSong(n_rows=4, compressed=False)
        payload = f"pitchSlideSpeed={bad_val}\n".encode("utf-8") + b"\x00"
        s_cflg.compat_flags_raw = RawBlock.capture(b"CFLG", payload, expected_len=len(payload))
        b_out = s_cflg.to_bytes()
        assert b_out[32:36] == b"INF2"
        rt = FurnaceSong.from_bytes(b_out)
        assert rt.compat_flags_raw is not None and rt.compat_flags_raw.payload == payload
        with pytest.raises(FormatError):
            s_cflg.to_bytes(format_version=232)

    # 2. Explicit legacy format_version < 232 rejects unsupported fields with FormatError
    s_g = FurnaceSong(n_rows=4, compressed=False)
    s_g.grooves = [[5, 3]]
    with pytest.raises(FormatError, match="grooves"):
        s_g.to_bytes(format_version=130)

    s_spd3 = FurnaceSong(n_rows=4, speeds=(4, 5, 6), compressed=False)
    with pytest.raises(FormatError, match="speed"):
        s_spd3.to_bytes(format_version=130)

    s_flg = FurnaceSong(chips=[FurnaceChip(0x06, 5, flags="clockSel=1\n")], n_rows=4, compressed=False)
    with pytest.raises(FormatError, match="FLAG"):
        s_flg.to_bytes(format_version=100)

    s_pb = FurnaceSong(n_rows=4, compressed=False)
    s_pb.patchbay = [0x00010002]
    with pytest.raises(FormatError, match="patchbay"):
        s_pb.to_bytes(format_version=130)

    s_sys = FurnaceSong(system="NES", n_rows=4, compressed=False)
    with pytest.raises(FormatError, match="metadata"):
        s_sys.to_bytes(format_version=100)

    s_sub = FurnaceSong(n_rows=4, compressed=False)
    s_sub.subsong.name = "Intro"
    with pytest.raises(FormatError, match="subsong"):
        s_sub.to_bytes(format_version=80)

    s_vt = FurnaceSong(n_rows=4, compressed=False)
    s_vt.subsong.virtual_tempo_num = 120
    with pytest.raises(FormatError, match="virtual_tempo"):
        s_vt.to_bytes(format_version=95)

    s_mv = FurnaceSong(n_rows=4, compressed=False)  # master_volume=1.0 != 2.0
    with pytest.raises(FormatError, match="master_volume"):
        s_mv.to_bytes(format_version=50)

    # 3. DMF Game Boy mixing legacy vol_macro with custom DMFGBParams raises FormatError
    gb = DMFSong(system_id=0x04, n_rows=8)
    gb.instruments = [
        DMFInstrument(name="LegacyVol", mode=0, vol_macro=DMFMacro(values=[15, 10, 5, 0])),
        DMFInstrument(name="ModernEnv", mode=0, gb=DMFGBParams(env_vol=10, env_dir=1, env_len=3, sound_len=20)),
    ]
    with pytest.raises(FormatError, match="mixing legacy v17 vol_macro"):
        gb.to_bytes()
