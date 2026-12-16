"""Regression tests for v1.4.0 polish items (#157 and #175)."""

from __future__ import annotations

import json
import pickle
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from pulseroll import (
    BambooTrackerSong,
    DMFSong,
    Effect,
    FTMSong,
    FurnaceChip,
    FurnaceSong,
    VT2Song,
    cli,
    load_song,
    load_song_from_bytes,
)
from pulseroll.errors import FormatError

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# #157: v1.3.1 follow-up polish
# ---------------------------------------------------------------------------


def test_157_hvl_cli_timing_discover_no_peer_duplication(capsys: pytest.CaptureFixture[str]) -> None:
    path = FIXTURES_DIR / "hvl_v1_multisubsong.hvl"
    rc = cli.main(["timing", str(path), "--discover", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["subsongs"]) == 2
    assert len(data["subsongs"][0]["discovered_subsongs"]) == 1
    assert len(data["subsongs"][1]["discovered_subsongs"]) == 1

    rc0 = cli.main(["timing", str(path), "--discover", "--subsong", "0", "--json"])
    assert rc0 == 0
    data0 = json.loads(capsys.readouterr().out)
    assert len(data0["subsongs"][0]["discovered_subsongs"]) == 1


def test_157_all_golden_fixtures_pickle_cleanly() -> None:
    fixtures = sorted(p for p in FIXTURES_DIR.iterdir() if p.is_file())
    assert len(fixtures) >= 33
    for p in fixtures:
        s = load_song(p)
        raw = pickle.dumps(s)
        unpickled = pickle.loads(raw)
        assert s.diff(unpickled) == [], f"pickle round-trip diff failed for {p.name}"


def test_157_furnace_lynx_y8950_midi_volume_and_rightmost_pitch_bend() -> None:
    # Atari Lynx (0xA8): volume 0..127 -> 64 maps to ~64 (not 32 or 127)
    lynx = FurnaceSong(chips=[FurnaceChip(0xA8, 4)], n_rows=4)
    assert lynx._normalize_midi_volume(0, 0, 64, 255) == 64
    assert lynx._normalize_midi_volume(0, 0, 127, 255) == 127

    # Y8950 (0xB2, 9 FM + 1 ADPCM) and Y8950 Drums (0xB3, 11 FM/rhythm + 1 ADPCM)
    y89 = FurnaceSong(chips=[FurnaceChip(0xB2, 10)], n_rows=4)
    assert y89._normalize_midi_volume(0, 0, 63, 255) == 127
    assert y89._normalize_midi_volume(0, 9, 128, 255) == 64  # ADPCM 0..255 (not clipped at 63!)
    y89d = FurnaceSong(chips=[FurnaceChip(0xB3, 12)], n_rows=4)
    assert y89d._normalize_midi_volume(0, 10, 63, 255) == 127
    assert y89d._normalize_midi_volume(0, 11, 128, 255) == 64

    # Rightmost fine-pitch effect wins across FTM, Furnace, DMF, BTM
    for song, fx_pair, expected_param in (
        (FTMSong(n_rows=4), [Effect("P", 0x40), Effect("P", 0xA0)], 0xA0),
        (FurnaceSong(n_rows=4), [Effect("E5", 0x40), Effect("E5", 0xA0)], 0xA0),
        (DMFSong(n_rows=4), [Effect("E5", 0x40), Effect("E5", 0xA0)], 0xA0),
        (BambooTrackerSong(n_rows=4), [Effect("0P", 0x40), Effect("0P", 0xA0)], 0xA0),
    ):
        song.subsong.effect_columns[0] = 2
        song.set_cell(0, 0, 0, note="C-4", instrument=0, effects=fx_pair)
        evs = list(song.iter_note_events(max_loops=1))
        assert len(evs) == 1
        assert song._extract_midi_pitch_bend(evs[0]) == song._fine_pitch_param_to_bend(expected_param)


def test_157_cli_help_version_broken_pipe_exits_zero_and_vt2_single_chip_export() -> None:
    for flag in ("--help", "--version"):
        code = (
            f"import sys; from pulseroll import cli\n"
            f"class _BP:\n"
            f"    def write(self, s): raise BrokenPipeError()\n"
            f"    def flush(self): pass\n"
            f"sys.stdout = _BP()\n"
            f"raise SystemExit(cli.main([{flag!r}]))\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, f"{flag} exited {proc.returncode}: {proc.stderr}"

    # Single-chip VT2 export with both timing + note_events succeeds via fast path
    vt = VT2Song(n_rows=4, speed=3)
    vt.set_note(0, 0, 0, "C-4", instrument=0)
    d = vt.to_dict(include_timing=True, include_note_events=True)
    assert d["subsongs"][0]["timing"]["total_ticks"] == 12
    assert len(d["subsongs"][0]["note_events"]) == 1


# ---------------------------------------------------------------------------
# #175: v1.3.3 follow-up polish
# ---------------------------------------------------------------------------


def test_175_dmf_v17_gb_vol_macro_edit_and_v24_conflict() -> None:
    dmf = load_song(FIXTURES_DIR / "dmf_v17_gb_legacy.dmf")
    assert isinstance(dmf, DMFSong)
    dmf.instruments[0].vol_macro.values = [12, 8, 4, 0]
    b = dmf.to_bytes()
    rt = load_song_from_bytes(b)
    assert isinstance(rt, DMFSong)
    assert rt.instruments[0].vol_macro.values == [12, 8, 4, 0]

    # Mixing legacy v17 vol_macro with v24+ features (pattern_names or n_rows=256) raises FormatError
    dmf_pat = dmf.copy()
    dmf_pat.pattern_names[(0, 0)] = "Named"
    with pytest.raises(FormatError, match="v24\\+"):
        dmf_pat.to_bytes()


def test_175_furnace_odd_step_09_0f_parity_and_minimum_version_bump() -> None:
    # 1. Odd-step paired 0905+0F07: v139+ 1-slot stays 1-slot ([6, 7, 7, 7]); 2-slot alternates ([6, 7, 5, 7]).
    s_odd1 = FurnaceSong(n_rows=4, tick_hz=60.0, speeds=(6,))
    s_odd1.subsong.effect_columns[0] = 2
    s_odd1.set_effect(0, 1, 0, "0905", column=0)
    s_odd1.set_effect(0, 1, 0, "0F07", column=1)
    assert [r.ticks for r in s_odd1.iter_playback_rows()] == [6, 7, 7, 7]

    s_odd2 = FurnaceSong(n_rows=4, tick_hz=60.0, speeds=(6, 6))
    s_odd2.subsong.effect_columns[0] = 2
    s_odd2.set_effect(0, 1, 0, "0905", column=0)
    s_odd2.set_effect(0, 1, 0, "0F07", column=1)
    assert [r.ticks for r in s_odd2.iter_playback_rows()] == [6, 7, 5, 7]

    # 2. Editing system metadata on a <119 song with legacyFlags bumps to v103 (keeping legacyFlags intact!)
    s55 = load_song(FIXTURES_DIR / "furnace_v55_legacy_patr.fur")
    assert isinstance(s55, FurnaceSong)
    s55.system = "NES"
    b_sys = s55.to_bytes()
    r_sys = load_song_from_bytes(b_sys)
    assert isinstance(r_sys, FurnaceSong)
    assert r_sys.format_version == 103
    assert "legacyFlags=7" in r_sys.chips[0].flags
    assert r_sys.system == "NES"

    # 3. Pattern name rejected at explicit format_version < 51; extra subsong virtual_tempo rejected at 95
    s_pn = FurnaceSong(n_rows=4, compressed=False)
    s_pn.master_volume = 2.0
    s_pn.subsong.tracks[0][0].name = "NamedPat"
    with pytest.raises(FormatError, match="pattern names"):
        s_pn.to_bytes(format_version=50)

    s_vt2 = FurnaceSong(n_rows=4, compressed=False)
    s_vt2.add_subsong("Sub2")
    s_vt2.subsongs[1].virtual_tempo_num = 120  # type: ignore[attr-defined]
    with pytest.raises(FormatError, match="virtual_tempo"):
        s_vt2.to_bytes(format_version=95)

    # 4. Truncated <4-byte ADIR payload repaired to 4-byte empty ADIR in INFO
    s157 = load_song(FIXTURES_DIR / "furnace_v157_ins2_adir.fur")
    assert isinstance(s157, FurnaceSong)
    b157 = s157.to_bytes()
    r157 = load_song_from_bytes(b157)
    assert isinstance(r157, FurnaceSong)
    assert all(rb is not None and rb.payload is not None and len(rb.payload) >= 4 for rb in r157.asset_dirs_raw)
    assert struct.unpack_from("<I", r157.asset_dirs_raw[1].payload, 0)[0] == 0  # type: ignore[union-attr,arg-type]
