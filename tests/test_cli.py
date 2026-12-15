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
