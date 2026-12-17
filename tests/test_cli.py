"""Tests for the zero-dependency read-only inspection CLI (`python -m pulseroll`, #89)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from pulseroll import FTMSong, FurnaceChip, FurnaceSong, VT2Song, __version__
from pulseroll.cli import main

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _write_sample_ftm(path: Path, *, title: str = "CLI Song", note: str = "C-4") -> Path:
    song = FTMSong(n_rows=8, title=title, author="CLI Author")
    song.set_note(0, 0, 0, note, instrument=0, volume=15)
    song.set_note(0, 4, 0, "cut")
    song.save(path)
    return path


def test_cli_version_and_help(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--version"])
    assert rc == 0
    captured = capsys.readouterr()
    assert f"pulseroll {__version__}" in captured.out

    rc_help = main(["--help"])
    assert rc_help == 0
    captured_help = capsys.readouterr()
    for cmd in ("probe", "info", "timing", "instruments", "tracks", "diff"):
        assert cmd in captured_help.out


def test_cli_probe_file_dir_recursive_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sub = tmp_path / "nested"
    sub.mkdir()
    f1 = _write_sample_ftm(tmp_path / "a.ftm", title="Root Song")
    f2 = _write_sample_ftm(sub / "b.ftm", title="Nested Song")
    bad = tmp_path / "unknown.bin"
    bad.write_bytes(b"NOT_A_TRACKER_FILE_12345")

    # Single valid file
    assert main(["probe", str(f1)]) == 0
    out = capsys.readouterr().out
    assert "ftm" in out and "ok" in out

    # JSON output on recursive directory (contains bad file -> exit 1)
    assert main(["probe", "-r", "--json", str(tmp_path)]) == 1
    records = json.loads(capsys.readouterr().out)
    assert len(records) == 3
    by_name = {Path(r["path"]).name: r for r in records}
    assert by_name["a.ftm"]["detected_format"] == "ftm"
    assert by_name["a.ftm"]["supported"] is True
    assert by_name["b.ftm"]["detected_format"] == "ftm"
    assert by_name["unknown.bin"]["supported"] is False

    # Valid recursive subset (nested dir only -> exit 0)
    assert main(["probe", "-r", "--json", str(sub)]) == 0
    nested_recs = json.loads(capsys.readouterr().out)
    assert len(nested_recs) == 1 and Path(nested_recs[0]["path"]) == f2

    # Missing path -> exit 2
    assert main(["probe", str(tmp_path / "missing.ftm")]) == 2
    assert "path not found" in capsys.readouterr().err


def test_cli_info_text_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _write_sample_ftm(tmp_path / "info.ftm", title="Info Demo")

    assert main(["info", str(p)]) == 0
    out = capsys.readouterr().out
    assert "Format:" in out and "ftm" in out
    assert "Info Demo" in out
    assert "CLI Author" in out

    assert main(["info", "--json", str(p)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["format"] == "ftm"
    assert data["title"] == "Info Demo"
    assert data["author"] == "CLI Author"
    assert data["n_subsongs"] == 1
    assert isinstance(data["chips"], list) and len(data["chips"]) >= 1
    assert data["load_warnings"] == []


def test_cli_timing_text_json_and_discover(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    song = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=8, title="Timing Demo")
    song.set_note(0, 0, 0, "C-4", instrument=0)
    p = tmp_path / "timing.fur"
    song.save(p)

    assert main(["timing", str(p)]) == 0
    out = capsys.readouterr().out
    assert "Subsong 0" in out
    assert "Duration:" in out
    assert "Reachable:" in out

    assert main(["timing", "--subsong", "0", "--discover", "--json", str(p)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["format"] == "fur"
    assert len(data["subsongs"]) == 1
    sub0 = data["subsongs"][0]
    assert sub0["total_seconds"] > 0.0
    assert "discovered_subsongs" in sub0
    assert len(sub0["discovered_subsongs"]) >= 1


def test_cli_instruments_text_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _write_sample_ftm(tmp_path / "inst.ftm")

    assert main(["instruments", str(p)]) == 0
    out = capsys.readouterr().out
    assert "Instruments" in out

    assert main(["instruments", "--scope", "reachable", "--json", str(p)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["format"] == "ftm"
    assert data["scope"] == "reachable"
    assert 0 in data["used_instruments"]
    assert isinstance(data["instruments"], list)
    assert isinstance(data["wavetables"], list)
    assert isinstance(data["samples"], list)


def test_cli_tracks_full_and_filtered(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _write_sample_ftm(tmp_path / "tracks.ftm", note="E-4")

    assert main(["tracks", str(p)]) == 0
    full_out = capsys.readouterr().out
    assert "=== Order 00" in full_out
    assert "E-4" in full_out

    assert main(["tracks", "--order", "0", "--channel", "0", "--no-headers", str(p)]) == 0
    filt_out = capsys.readouterr().out
    assert "E-4" in filt_out
    assert "FTM -" not in filt_out

    assert main(["tracks", "--all-tracks", str(p)]) == 0
    all_out = capsys.readouterr().out
    assert "--- Track" in all_out

    # Invalid filters -> exit 2
    assert main(["tracks", "--order", "99", str(p)]) == 2
    assert "error:" in capsys.readouterr().err
    assert main(["tracks", "--channel", "99", str(p)]) == 2
    assert "error:" in capsys.readouterr().err
    assert main(["tracks", "--all-tracks", "--order", "0", str(p)]) == 2
    assert "error:" in capsys.readouterr().err


def test_cli_diff_identical_different_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p1 = _write_sample_ftm(tmp_path / "one.ftm", title="Same", note="C-4")
    p2 = _write_sample_ftm(tmp_path / "two.ftm", title="Same", note="C-4")
    p3 = _write_sample_ftm(tmp_path / "three.ftm", title="Different", note="G-4")

    assert main(["diff", str(p1), str(p2)]) == 0
    assert "No differences." in capsys.readouterr().out

    assert main(["diff", str(p1), str(p3)]) == 1
    out_diff = capsys.readouterr().out
    assert "title" in out_diff

    assert main(["diff", "--json", "--max-differences", "1", str(p1), str(p3)]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["identical"] is False
    assert data["count"] == 1
    assert len(data["differences"]) == 1

    # Missing file -> exit 2
    assert main(["diff", str(p1), str(tmp_path / "nope.ftm")]) == 2
    assert "error:" in capsys.readouterr().err


def test_cli_vt2_turbosound_info(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    c1 = VT2Song(n_rows=4, title="TS Module")
    c1.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    c2 = VT2Song(n_rows=4, title="TS Chip 2")
    c2.set_note(0, 0, 0, "E-4", instrument=0, volume=15)
    c1.second_chip = c2
    p = tmp_path / "ts.vt2"
    c1.save(p)

    assert main(["info", "--json", str(p)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["has_second_chip"] is True
    assert data["chips"] == ["AY-3-8910 #1", "AY-3-8910 #2"]

    # Default tracks renders both chips; --second-chip focuses on Chip 2
    assert main(["tracks", str(p)]) == 0
    both_out = capsys.readouterr().out
    assert "C-4" in both_out and "E-4" in both_out and "Second Chip" in both_out

    assert main(["tracks", "--second-chip", str(p)]) == 0
    c2_out = capsys.readouterr().out
    assert "E-4" in c2_out and "C-4" not in c2_out

    # --second-chip on single-chip song exits 2
    single = _write_sample_ftm(tmp_path / "single.ftm")
    assert main(["tracks", "--second-chip", str(single)]) == 2
    assert "does not have a second chip" in capsys.readouterr().err


def test_v131_cli_sparse_instruments_assets_and_kinds(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from pulseroll import (
        BTMADPCMSample,
        BTMInstrument,
        BambooTrackerSong,
        FTMDPCMSample,
        FTMInstrument,
        FurnaceInstrument,
        FurnaceSample,
        FurnaceWavetable,
        RADInstrument,
        RADSong,
        VT2Sample,
    )

    # 1. FTM sparse 0-based instrument index=5 & DPCM sample index=3
    ftm = FTMSong(n_rows=4)
    ftm.instruments.append(FTMInstrument(index=5, name="Sparse5"))
    ftm.samples.append(FTMDPCMSample(index=3, name="Kick", raw_payload=b"\xAA\x55"))
    ftm.set_note(0, 0, 0, "C-4", instrument=5)
    p_ftm = tmp_path / "sparse.ftm"
    ftm.save(p_ftm)

    assert main(["instruments", "--json", str(p_ftm)]) == 0
    d_ftm = json.loads(capsys.readouterr().out)
    assert d_ftm["used_instruments"] == [5]
    assert d_ftm["instruments"] == [{"index": 5, "name": "Sparse5", "type": "FTMInstrument", "used": True, "kind": 1}]
    assert d_ftm["samples"][0]["index"] == 3

    assert main(["instruments", str(p_ftm)]) == 0
    txt_ftm = capsys.readouterr().out
    assert "* 05" in txt_ftm and "Samples (1):" in txt_ftm

    # 2. BTM sparse 0-based instrument index=4 & ADPCM sample index=2
    btm = BambooTrackerSong(n_rows=4)
    btm.instruments.append(BTMInstrument(index=4, name="FM4", inst_type=0))
    btm.samples.append(BTMADPCMSample(index=2, raw_adpcm=b"\x01\x02\x03"))
    btm.set_note(0, 0, 0, "C-4", instrument=4)
    p_btm = tmp_path / "sparse.btm"
    btm.save(p_btm)
    assert main(["instruments", "--json", str(p_btm)]) == 0
    d_btm = json.loads(capsys.readouterr().out)
    assert d_btm["instruments"][0]["index"] == 4 and d_btm["instruments"][0]["used"] is True
    assert d_btm["samples"][0]["index"] == 2

    # 3. RAD 1-based instrument index=3 -> cell slot 2
    rad = RADSong()
    rad.instruments.append(RADInstrument(index=3, name="Lead3"))
    rad.set_note(0, 0, 0, "C-4", instrument=2)
    p_rad = tmp_path / "sparse.rad"
    rad.save(p_rad)
    assert main(["instruments", "--json", str(p_rad)]) == 0
    d_rad = json.loads(capsys.readouterr().out)
    assert d_rad["used_instruments"] == [2]
    assert d_rad["instruments"][0]["index"] == 2 and d_rad["instruments"][0]["used"] is True

    # 4. VT2 1-based sample index=2 -> cell slot 1
    vt2 = VT2Song(n_rows=4)
    vt2.instruments = [VT2Sample(index=2)]
    vt2.set_note(0, 0, 0, "C-4", instrument=1)
    p_vt2 = tmp_path / "sparse.vt2"
    vt2.save(p_vt2)
    assert main(["instruments", "--json", str(p_vt2)]) == 0
    d_vt2 = json.loads(capsys.readouterr().out)
    assert d_vt2["used_instruments"] == [1]
    assert d_vt2["instruments"][1]["index"] == 1 and d_vt2["instruments"][1]["used"] is True

    # 5. FurnaceInstrument.type + wavetables + samples text & JSON output
    fur = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=4)
    fur.instruments.append(FurnaceInstrument(name="Pulse", type=4))
    fur.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[0, 5, 10, 15]))
    import array

    fur.samples.append(FurnaceSample(name="Snare", depth=8, data=array.array("b", [1, 2, 3, 4])))
    fur.set_note(0, 0, 0, "C-4", instrument=0)
    p_fur = tmp_path / "assets.fur"
    fur.save(p_fur)

    assert main(["instruments", "--json", str(p_fur)]) == 0
    d_fur = json.loads(capsys.readouterr().out)
    assert d_fur["instruments"][0]["kind"] == 4
    assert len(d_fur["wavetables"]) == 1 and len(d_fur["samples"]) == 1

    assert main(["instruments", str(p_fur)]) == 0
    txt_fur = capsys.readouterr().out
    assert "Wavetables (1):" in txt_fur and "Samples (1):" in txt_fur and "[4]" in txt_fur


def test_v131_cli_probe_resilience_empty_dir_and_nonrecursive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import os

    # Empty directory
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["probe", str(empty)]) == 0
    assert "No files found." in capsys.readouterr().out

    # Non-recursive directory with valid file + broken symlink + optional FIFO / unreadable file
    batch = tmp_path / "batch"
    batch.mkdir()
    sub = batch / "sub"
    sub.mkdir()
    _write_sample_ftm(batch / "ok.ftm", title="Good")
    _write_sample_ftm(sub / "sub_ok.ftm", title="SubGood")

    if hasattr(os, "symlink"):
        try:
            os.symlink(batch / "does_not_exist.ftm", sub / "broken.ftm")
        except OSError:
            pass
    if hasattr(os, "mkfifo"):
        try:
            os.mkfifo(sub / "pipe.ftm")
        except OSError:
            pass

    # Non-recursive only sees ok.ftm -> exit 0
    assert main(["probe", "--json", str(batch)]) == 0
    nr = json.loads(capsys.readouterr().out)
    assert [Path(r["path"]).name for r in nr] == ["ok.ftm"]

    # Recursive skips broken symlink & FIFO cleanly -> exit 0 with both valid files
    assert main(["probe", "-r", "--json", str(batch)]) == 0
    rec = json.loads(capsys.readouterr().out)
    assert sorted(Path(r["path"]).name for r in rec) == ["ok.ftm", "sub_ok.ftm"]

    # Unreadable chmod 000 file inside directory records error entry without aborting sibling files
    if os.name != "nt" and os.geteuid() != 0:
        secret = sub / "unreadable.ftm"
        _write_sample_ftm(secret)
        secret.chmod(0)
        try:
            rc = main(["probe", "-r", "--json", str(batch)])
            assert rc == 1
            recs = json.loads(capsys.readouterr().out)
            by_name = {Path(r["path"]).name: r for r in recs}
            assert by_name["ok.ftm"]["supported"] is True
            assert by_name["sub_ok.ftm"]["supported"] is True
            assert by_name["unreadable.ftm"]["supported"] is False
            assert by_name["unreadable.ftm"]["errors"]
        finally:
            secret.chmod(0o644)


def test_v131_cli_timing_om_no_quadratic_blowup_and_text_coverage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from pulseroll import Effect, HVLSong, Song

    hvl = HVLSong(n_channels=4, n_rows=4)
    for _ in range(11):
        hvl.subsong.orders.append_order([0, 0, 0, 0])
    # Each subsong s in 0..5 plays its own 1-order loop via Bxx so orders 6..11 stay unreachable
    for s in range(6):
        tid = s + 1
        hvl.subsong.orders.set(s, 0, tid)
        hvl.set_cell(s, 0, 0, note="C-4", instrument=0, effects=[Effect("B", s)])
        if s > 0:
            hvl.add_subsong(start_order=s)
    # Put a note on unreachable order 8 so hidden subsong discovery finds it
    hvl.subsong.orders.set(8, 0, 7)
    hvl.set_note(8, 0, 0, "G-4", instrument=0)
    p_hvl = tmp_path / "multi.hvl"
    hvl.save(p_hvl)

    sim_calls = 0
    orig_sim = Song._simulate_outcome

    def _count_sim(self, *args, **kwargs):
        nonlocal sim_calls
        sim_calls += 1
        return orig_sim(self, *args, **kwargs)

    Song._simulate_outcome = _count_sim  # type: ignore[method-assign]
    try:
        assert main(["timing", str(p_hvl)]) == 0
        out_txt = capsys.readouterr().out
        assert "Subsong 0" in out_txt and "Unreachable:" in out_txt
        # 6 declared subsongs -> strictly 6 simulations (O(M), NOT 6 + 36 = 42!)
        assert sim_calls <= 6

        sim_calls = 0
        assert main(["timing", "--discover", str(p_hvl)]) == 0
        out_disc = capsys.readouterr().out
        assert "Discovered:" in out_disc
        # 6 declared + <=6 hidden orders, NOT 6 + 36 + 36 = 78!
        assert sim_calls <= 12
    finally:
        Song._simulate_outcome = orig_sim  # type: ignore[method-assign]


def test_v131_cli_broken_pipe_clean_exit_zero(tmp_path: Path) -> None:
    p = _write_sample_ftm(tmp_path / "pipe.ftm", title="Pipe Test")
    proc = subprocess.Popen(
        [sys.executable, "-m", "pulseroll", "tracks", str(p)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None and proc.stderr is not None
    # Read a single byte and close stdout immediately to force SIGPIPE / BrokenPipeError
    _ = proc.stdout.read(1)
    proc.stdout.close()
    stderr_text = proc.stderr.read()
    proc.stderr.close()
    rc = proc.wait(timeout=10)
    assert rc == 0
    assert stderr_text == ""


def test_v131_cli_info_warnings_and_filtered_tracks_edge_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from pulseroll import RADSong

    # Filtered --order-only and jump order on RAD
    rad = RADSong()
    rad.set_note(0, 0, 0, "C-4", instrument=0)
    rad.append_order_jump(0)
    p_rad = tmp_path / "jump.rad"
    rad.save(p_rad)

    assert main(["tracks", "--order", "0", str(p_rad)]) == 0
    out_o0 = capsys.readouterr().out
    assert "C-4" in out_o0 and "=== Order 00" in out_o0

    assert main(["tracks", "--order", "1", str(p_rad)]) == 0
    out_o1 = capsys.readouterr().out
    assert "=== Order 01" in out_o1

    # Info with load_warnings (patched on loaded song to guarantee warning branch coverage)
    from pulseroll import load_song

    ftm_path = _write_sample_ftm(tmp_path / "warn.ftm", title="Warn Song")
    orig_load = load_song

    def _load_with_warning(p, **kw):
        s = orig_load(p, **kw)
        s.load_warnings.append("Synthetic warning for CLI info test")
        return s

    import pulseroll.loader as _loader

    _loader.load_song = _load_with_warning  # type: ignore[assignment]
    try:
        assert main(["info", str(ftm_path)]) == 0
        warn_out = capsys.readouterr().out
        assert "Warnings (1):" in warn_out and "Synthetic warning" in warn_out
    finally:
        _loader.load_song = orig_load  # type: ignore[assignment]

    # Probe text table covering title/system/chips and errors columns
    vt2_p = tmp_path / "table.vt2"
    VT2Song(n_rows=4, title="Table VT2").save(vt2_p)
    fur = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=4, title="Table Fur")
    p_fur = tmp_path / "table.fur"
    fur.save(p_fur)
    bad_fur = tmp_path / "broken.fur"
    bad_fur.write_bytes(b"-Furnace module-\x00\x00")
    assert main(["probe", str(vt2_p), str(p_fur), str(bad_fur)]) == 1
    tbl_out = capsys.readouterr().out
    assert "Table VT2" in tbl_out and "errors:" in tbl_out

    # Timing --subsong 0 on a multi-subsong HVL (single-subsong peer fallback branch)
    hvl_fixture = FIXTURES_DIR / "hvl_v1_multisubsong.hvl"
    if hvl_fixture.is_file():
        assert main(["timing", "--subsong", "0", str(hvl_fixture)]) == 0
        assert "Subsong 0" in capsys.readouterr().out
        assert main(["instruments", "--subsong", "0", str(hvl_fixture)]) == 0
        assert "Instruments" in capsys.readouterr().out


def test_v131_pep562_lazy_exports_and_fast_cli_import() -> None:
    import pulseroll

    # Every symbol in __all__ resolves cleanly via PEP 562 __getattr__
    for name in pulseroll.__all__:
        assert hasattr(pulseroll, name), f"Missing export {name}"
    assert "__version__" in dir(pulseroll)
    with pytest.raises(AttributeError):
        _ = getattr(pulseroll, "NONEXISTENT_SYMBOL_12345")

    # Importing pulseroll.cli must NOT eagerly import format codecs!
    check_code = (
        "import sys, pulseroll.cli\n"
        "assert not any(m.startswith('pulseroll.formats.') for m in sys.modules), "
        "[m for m in sys.modules if m.startswith('pulseroll.formats.')]\n"
    )
    proc = subprocess.run([sys.executable, "-c", check_code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_python_m_pulseroll_subprocess_and_lazy_import() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "pulseroll", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert f"pulseroll {__version__}" in proc.stdout

    # Verify `python -m pulseroll --help` runs cleanly as a subprocess.
    proc_help = subprocess.run(
        [sys.executable, "-m", "pulseroll", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_help.returncode == 0, proc_help.stderr
    assert "probe" in proc_help.stdout and "diff" in proc_help.stdout

    # Run `python -m pulseroll probe --json` against a real fixture if present
    sample_fixture = next((p for p in sorted(FIXTURES_DIR.rglob("*.fur")) if p.is_file()), None)
    if sample_fixture is not None:
        proc_probe = subprocess.run(
            [sys.executable, "-m", "pulseroll", "probe", "--json", str(sample_fixture)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_probe.returncode == 0, proc_probe.stderr
        recs = json.loads(proc_probe.stdout)
        assert len(recs) == 1 and recs[0]["detected_format"] == "fur"


# regression #231
def test_cli_v166_lsdj_sav_info_probe_devnull_and_lint_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from pulseroll import Effect, FTMSong, LSDJInstrument, LSDJSong

    # 1. LSDJ .sav: info vs instruments agree on used instruments (working RAM),
    # and info --subsong reports the selected archived project's title
    sav = LSDJSong(name="WORKRAM", container_format="sav")
    sav.instruments[0] = LSDJInstrument(name="I0")
    sav.set_song_chain(0, 0, 0)
    sav.set_chain_step(0, 0, 0)
    sav.set_cell(0, 0, 0, note="C-5", instrument=0)

    proj1 = LSDJSong(name="ARCHIVED")
    proj1.instruments[5] = LSDJInstrument(name="I5")
    proj1.instruments[6] = LSDJInstrument(name="I6")
    proj1.set_song_chain(0, 0, 0)
    proj1.set_chain_step(0, 0, 0)
    proj1.set_cell(0, 0, 0, note="C-5", instrument=5)
    proj1.set_cell(0, 1, 0, note="D-5", instrument=6)
    sav.import_project(0, proj1, name="ARCHIVED")
    sav_path = tmp_path / "bank.sav"
    sav.save(sav_path)

    assert main(["info", "--json", str(sav_path)]) == 0
    info_all = json.loads(capsys.readouterr().out)
    assert main(["instruments", "--json", str(sav_path)]) == 0
    inst_all = json.loads(capsys.readouterr().out)
    assert info_all["n_used_instruments"] == sum(1 for x in inst_all["instruments"] if x["used"]) == 1

    assert main(["info", "--json", "--subsong", "1", str(sav_path)]) == 0
    info_sub1 = json.loads(capsys.readouterr().out)
    assert info_sub1["title"] == "ARCHIVED"
    assert info_sub1["n_used_instruments"] == 2

    # 2. probe /dev/null returns exit 1 (unrecognized format), NOT exit 2 ("path not found")
    devnull = Path("/dev/null")
    if devnull.exists():
        rc_null = main(["probe", "--json", str(devnull)])
        out_null = capsys.readouterr().out
        assert rc_null == 1
        recs = json.loads(out_null)
        assert len(recs) == 1 and recs[0]["path"] == "/dev/null" and recs[0]["supported"] is False

    # 3. lint --json includes path, strict, and passed (reflecting --strict warnings)
    ftm = FTMSong(n_rows=8)
    ftm.set_cell(0, 0, 0, note="C-4", effects=[Effect("4", 0x42)])
    ftm_path = tmp_path / "warn.ftm"
    ftm.save(ftm_path)
    # Use nes_hardware with low note G#0 -> warning only (ok=True, strict passed=False)
    ftm_warn = FTMSong(n_rows=8)
    ftm_warn.set_cell(0, 0, 0, note="G#0")
    ftm_warn_path = tmp_path / "nes_warn.ftm"
    ftm_warn.save(ftm_warn_path)

    assert main(["lint", "--json", "--target", "nes_hardware", str(ftm_warn_path)]) == 0
    j_norm = json.loads(capsys.readouterr().out)
    assert j_norm["path"] == str(ftm_warn_path)
    assert j_norm["strict"] is False and j_norm["ok"] is True and j_norm["passed"] is True

    assert main(["lint", "--json", "--strict", "--target", "nes_hardware", str(ftm_warn_path)]) == 1
    j_strict = json.loads(capsys.readouterr().out)
    assert j_strict["path"] == str(ftm_warn_path)
    assert j_strict["strict"] is True and j_strict["ok"] is True and j_strict["passed"] is False
