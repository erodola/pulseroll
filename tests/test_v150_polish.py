"""Regression tests for v1.4.1 follow-up polish items (#188)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pulseroll import LSDJSong, VT2Song, detect_format_from_bytes
from pulseroll.cli import main as cli_main
from pulseroll.formats.lsdj import _might_be_lsdj_head
from pulseroll.formats.lsdj.instruments import LSDJInstrument

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_lsdj_head_rejects_plain_text_and_sqlite_accepts_zero_bookmark_sav() -> None:
    # Plain ASCII JSON / text / SQLite must NOT pass _might_be_lsdj_head
    assert not _might_be_lsdj_head(b'{"hello": "world", "items": [1, 2, 3]}' + b" " * 4000, "data.bin")
    assert not _might_be_lsdj_head(b"SQLite format 3\x00" + b"\x00" * 4080, "db.bin")
    assert not _might_be_lsdj_head(b"PK\x03\x04" + b"\x00" * 4092, "archive.bin")
    assert detect_format_from_bytes(b'{"hello": "world"}' * 250, filename="data.bin") is None

    # Valid .sav with zeroed bookmarks (0x00*16) and high KIT/NOISE notes must still pass
    sav_bytes = bytearray((FIXTURES_DIR / "lsdj_bank_multi.sav").read_bytes())
    # Zero out bookmarks at actual LSDJ working RAM offset 0x0FF0..0x1000
    sav_bytes[0x0FF0:0x1000] = b"\x00" * 16
    assert _might_be_lsdj_head(bytes(sav_bytes[:4096]), "ram.bin")
    assert detect_format_from_bytes(bytes(sav_bytes), filename="ram.bin") == "lsdj"


def test_lsdj_remove_subsong_0_clears_dangling_active_project() -> None:
    song = LSDJSong.from_file(FIXTURES_DIR / "lsdj_bank_multi.sav")
    assert len(song.subsongs) >= 2
    # Even if active_project points to a surviving archived slot (e.g., slot 1),
    # removing working RAM (subsong 0) must clear _active_project to None so the
    # promoted slot 0 does not get renamed to slot 1 on .sav round-trip.
    surviving_slot = song._projects[-1].slot
    assert surviving_slot is not None
    song._active_project = surviving_slot
    song.remove_subsong(0)
    assert song._active_project is None
    raw = song.to_sav_bytes()
    assert len(raw) == 131_072


def test_lsdj_cli_instruments_multi_project_sav_defaults_to_current_subsong(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sav_path = FIXTURES_DIR / "lsdj_bank_multi.sav"
    rc = cli_main(["instruments", str(sav_path), "--json"])
    assert rc == 0
    out_default = capsys.readouterr().out
    rc_sub0 = cli_main(["instruments", str(sav_path), "--subsong", "0", "--json"])
    assert rc_sub0 == 0
    out_sub0 = capsys.readouterr().out
    # Without --subsong, multi-project .sav must report working RAM (subsong 0) usage, not cross-project union
    assert out_default == out_sub0


def test_lsdj_high_octave_ascii_alignment_and_wave_kick_midi_fold() -> None:
    song = LSDJSong(name="HIGHNOTE", tempo=128)
    song.instruments[0] = LSDJInstrument(name="WAVKICK", instrument_type="wave")
    song.instruments[1] = LSDJInstrument(name="NOIKICK", instrument_type="noise")
    song.set_song_chain(0, 2, 0)
    song.set_chain_step(0, 0, 0)
    song.set_song_chain(0, 3, 1)
    song.set_chain_step(1, 0, 1)
    # High octave note F-11 (abs_semi=137 > 127) on WAV and C-10 on NOI
    song.set_cell(0, 0, 2, note="F-11", instrument=0)
    song.set_cell(0, 0, 3, note="C-10", instrument=1)

    # ASCII cells must stay 3-char aligned without column drift
    ascii_text = song.to_ascii()
    assert "C-A" in ascii_text or "F-B" in ascii_text
    lines = [ln for ln in ascii_text.splitlines() if ln.startswith("00 |")]
    assert len(lines) == 1
    cols = lines[0].split("|")
    assert len(cols) >= 5

    # Wave kick F-11 folds cleanly into valid MIDI 116..127 (instead of clamping everything to 127)
    evs = [e for e in song.iter_note_events() if e.channel == 2]
    assert len(evs) == 1
    assert evs[0].midi_note is not None
    assert 116 <= evs[0].midi_note <= 127
    # F-11 % 12 == 5 (F), folded into 116..127 -> 125 (F-9)
    assert evs[0].midi_note % 12 == 5


def test_vt2_subclass_single_pass_export_guard() -> None:
    class CustomVT2(VT2Song):
        def iter_note_events(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            return super().iter_note_events(*args, **kwargs)

    base = VT2Song()
    sub = CustomVT2()
    assert base._supports_single_pass_export() is True
    assert sub._supports_single_pass_export() is False
