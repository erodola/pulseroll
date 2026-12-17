"""Comprehensive tests for hUGETracker (``.uge`` v0–v6) support (#118)."""

from __future__ import annotations

import json
import pickle
import struct
from pathlib import Path

import pytest

from pulseroll import (
    Effect,
    FormatError,
    PulserollError,
    UGE_CHANNEL_COUNT,
    UGE_INSTRUMENTS_PER_BANK,
    UGE_PATTERN_ROWS,
    UGE_ROUTINE_COUNT,
    UGE_VBLANK_HZ,
    UGE_WAVE_COUNT,
    UGESong,
    UGEWave,
    detect_format,
    detect_format_from_bytes,
    get_loop_info,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)
from pulseroll.cli import main as cli_main
from pulseroll.formats.uge import decode_uge_effect, is_damaged_uge, is_valid_uge, uge_tick_hz

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _short_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return bytes((len(b),)) + b + bytes(255 - len(b))


def test_uge_fixture_probe_load_roundtrip_and_byte_exact() -> None:
    path = FIXTURES_DIR / "uge_v6_demo.uge"
    raw = path.read_bytes()

    assert detect_format(path) == "uge"
    assert detect_format_from_bytes(raw) == "uge"
    assert is_valid_uge(raw)

    pr = probe_file(path)
    assert pr.supported is True
    assert pr.detected_format == "uge"
    assert pr.loader == "UGESong"
    assert pr.metadata["format_version"] == 6
    assert pr.metadata["title"] == "Pulse Demo"
    assert pr.metadata["timer_enabled"] is True
    assert pr.metadata["timer_divider"] == 192

    song = load_song(path)
    assert isinstance(song, UGESong)
    assert song.title == "Pulse Demo"
    assert song.author == "Test"
    assert song.comment == "v6 fixture"
    assert song.n_channels == UGE_CHANNEL_COUNT
    assert song.ticks_per_row == 6
    assert song.timer_enabled is True
    assert song.timer_divider == 192
    assert song.duty_instruments[0].name == "Lead 50%"
    assert song.duty_instruments[0].subpattern_enabled is True
    assert song.duty_instruments[0].subpattern[1].note == 40
    assert song.duty_instruments[0].subpattern[1].jump == 1
    assert song.wave_instruments[0].name == "Saw Bass"
    assert song.noise_instruments[0].counter_step == 7
    assert song.routines[0] == "; custom routine 0"

    # Bit-for-bit identical v6 save stability
    saved = song.to_bytes()
    assert saved == raw

    reloaded = load_song_from_bytes(saved)
    assert isinstance(reloaded, UGESong)
    assert song.diff(reloaded) == []
    assert reloaded.to_bytes() == saved


def test_uge_timer_and_vblank_timing_and_effects() -> None:
    # VBlank default
    assert uge_tick_hz(False, 0) == pytest.approx(UGE_VBLANK_HZ)
    # Timer formula: 4096 / ((0xFF - divider) + 1)
    assert uge_tick_hz(True, 192) == pytest.approx(4096.0 / ((0xFF - 192) + 1))
    assert uge_tick_hz(True, 0xFF) == pytest.approx(4096.0)

    song = UGESong(title="Timing", ticks_per_row=6, timer_enabled=False)
    # 16 rows then B01 (jump back to order 0 -> 1-based arg 1)
    song.set_note(0, 0, 0, "C-3", instrument=0)
    song.set_effect(0, 0, 0, "C0F")
    song.set_note(0, 4, 0, "E-3", instrument=0)
    song.set_effect(0, 4, 0, "702")  # note delay 2 ticks
    song.set_note(0, 8, 0, "G-3", instrument=0)
    song.set_effect(0, 8, 0, "E03")  # note cut at tick 3
    song.set_note(0, 12, 0, "C-4", instrument=0)
    song.set_effect(0, 12, 0, "304")  # tone portamento
    song.set_effect(0, 15, 0, "B01")  # jump to 0-based order 0

    loop_info = get_loop_info(song)
    assert loop_info.loops is True
    assert loop_info.loop_target == (0, 0)
    expected_dur = (16 * 6) / UGE_VBLANK_HZ
    assert song.get_duration() == pytest.approx(expected_dur, rel=1e-6)

    # Check note events: C-3 = MIDI 36, delayed E-3 starts later, cut G-3 ends early, 304 glides
    evs = list(song.iter_note_events())
    assert evs[0].note == "C-3"
    assert evs[0].midi_note == 36
    assert any(ev.note == "E-3" and ev.start_seconds > (4 * 6) / UGE_VBLANK_HZ for ev in evs)
    cut_evs = [ev for ev in evs if ev.note == "G-3"]
    assert len(cut_evs) == 1
    assert cut_evs[0].end_reason == "note_cut"
    assert cut_evs[0].duration_seconds == pytest.approx(3.0 / UGE_VBLANK_HZ, rel=1e-5)

    # Test B00 (break to next order row 0) and Dxx (1-based row break) + Fxx speed change
    s2 = UGESong(ticks_per_row=6)
    s2.subsongs[0].orders.append_order([1, 1, 1, 1])
    s2.set_effect(0, 3, 0, "F03")  # row 3 runs at speed 3
    s2.set_effect(0, 3, 1, "D05")  # break to row 4 (0-based) of order 1
    s2.set_effect(1, 7, 0, "B00")  # break to row 0 of next order -> wraps to order 0
    # Order 0: rows 0,1,2 at 6 ticks (18) + row 3 at 3 ticks (3) = 21 ticks
    # Order 1: rows 4,5,6,7 at 3 ticks (12) = 12 ticks -> total 33 ticks
    assert s2.get_duration() == pytest.approx(33.0 / UGE_VBLANK_HZ, rel=1e-6)


def test_uge_effect_decoder_and_instruments_and_wavetables() -> None:
    info = decode_uge_effect(Effect("B", 0x02))
    assert info is not None and info.code == "B" and info.param == 0x02

    song = UGESong()
    assert len(song.duty_instruments) == UGE_INSTRUMENTS_PER_BANK
    assert len(song.wave_instruments) == UGE_INSTRUMENTS_PER_BANK
    assert len(song.noise_instruments) == UGE_INSTRUMENTS_PER_BANK
    assert len(song.wavetables) == UGE_WAVE_COUNT
    assert len(song.routines) == UGE_ROUTINE_COUNT

    # Mutate wavetable nibbles and verify round-trip
    song.wavetables[2] = UGEWave([i % 16 for i in range(32)])
    assert len(song.wavetables[2].data) == 32
    reloaded = UGESong.from_bytes(song.to_bytes())
    assert list(reloaded.wavetables[2].data) == [i % 16 for i in range(32)]


def test_uge_copy_pickle_export_midi_ascii_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = FIXTURES_DIR / "uge_v6_demo.uge"
    song = UGESong.from_file(path)

    cloned = song.copy()
    assert song.diff(cloned) == []
    cloned.set_note(0, 1, 0, "D-4", instrument=1)
    assert len(song.diff(cloned)) > 0

    unpickled = pickle.loads(pickle.dumps(song))
    assert song.diff(unpickled) == []

    d = song.to_dict(include_timing=True, include_note_events=True)
    assert d["format"] == "uge"
    assert d["subsongs"][0]["n_channels"] == 4
    j = json.loads(song.to_json(include_timing=True))
    assert j["title"] == "Pulse Demo"

    mid = song.to_midi()
    assert mid.startswith(b"MThd")

    ascii_text = song.to_ascii()
    assert "DU1" in ascii_text or "Duty 1" in ascii_text or "C-4" in ascii_text

    # CLI commands
    for args in (
        ["probe", str(path)],
        ["info", str(path), "--json"],
        ["timing", str(path)],
        ["instruments", str(path)],
        ["tracks", str(path), "--order", "0"],
    ):
        rc = cli_main(args)
        assert rc == 0
        out = capsys.readouterr().out
        assert out.strip() != ""


def test_uge_validation_and_adversarial_inputs() -> None:
    # All-zero buffer MUST NOT be falsely detected as UGE
    zeros = b"\x00" * 4096
    assert not is_valid_uge(zeros)
    assert not is_damaged_uge(zeros)
    assert detect_format_from_bytes(zeros) is None

    # Bad version > 6
    bad = bytearray((FIXTURES_DIR / "uge_v6_demo.uge").read_bytes())
    struct.pack_into("<I", bad, 0, 99)
    with pytest.raises(FormatError):
        UGESong.from_bytes(bytes(bad))

    # Truncated payload raises clean PulserollError (TruncatedDataError / FormatError)
    raw = (FIXTURES_DIR / "uge_v6_demo.uge").read_bytes()
    for cut in (0, 4, 260, 772, 2000, len(raw) - 5):
        with pytest.raises(PulserollError):
            UGESong.from_bytes(raw[:cut])

    pr_trunc = probe_bytes(raw[:1000], filename="broken.uge")
    assert pr_trunc.detected_format == "uge"
    assert pr_trunc.supported is False

    # Edit-time validation parity
    song = UGESong()
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "C-2", instrument=0)  # below C-3
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "C-9", instrument=0)  # above B-8
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "C-4", instrument=15)  # max instrument is 14 (0..14)
    with pytest.raises(ValueError):
        song.set_effect(0, 0, 0, "G00")  # invalid hex digit


def test_uge_legacy_v1_v3_v5_migration_roundtrip() -> None:
    """Construct legacy v1/v3/v5 payloads by editing the v6 fixture layout and verify clean migration."""
    from pulseroll.formats.uge.codec import parse_uge_bytes

    def _pack_inst_legacy(version: int, itype: int, name: str, macro: tuple[int, ...] = (0,) * 6) -> bytes:
        b = bytearray()
        b += struct.pack("<I", itype)
        b += _short_str(name)
        b += struct.pack("<I", 0)  # length
        b += bytes((0, 15))  # length_enabled, initial_volume
        b += struct.pack("<I", 0)  # vol_sweep_dir
        b += bytes((0,))  # vol_sweep_amount
        b += struct.pack("<III", 0, 0, 0)  # freq sweep
        b += bytes((2,))  # duty
        b += struct.pack("<II", 1, 0)  # output_level, waveform
        b += struct.pack("<III", 0, 0, 0)  # legacy_shift, counter_step, legacy_div
        if version >= 4:
            b += struct.pack("<6b", *macro)
        return bytes(b)

    for ver in (0, 1, 2, 3, 4, 5):
        buf = bytearray()
        buf += struct.pack("<I", ver)
        buf += _short_str(f"Old v{ver}")
        buf += _short_str("Retro")
        buf += _short_str("Migrated")
        if ver < 3:
            for slot in range(15):
                buf += _pack_inst_legacy(ver, slot % 3, f"U{slot}")
        else:
            for bank in range(3):
                for slot in range(15):
                    macro = (0, 3, -3, 0, 0, 0) if (ver >= 4 and bank == 2 and slot == 0) else (0,) * 6
                    buf += _pack_inst_legacy(ver, bank, f"B{bank}S{slot}", macro=macro)
        # Wavetables: v0..v2 = 16*33 bytes (historical off-by-one); v3+ = 16*32 nibbles
        if ver < 3:
            buf += bytes([i % 16 for i in range(16 * 33)])
        else:
            buf += bytes([i % 16 for i in range(16 * 32)])
        # ticks_per_row
        buf += struct.pack("<I", 5)
        # 1 pattern
        buf += struct.pack("<I", 1)
        if ver >= 5:
            buf += struct.pack("<I", 0)  # pattern index
        # 64 rows: v0..v5 cell is note(i32), inst(i32), effect_code(i32), effect_param(u8) = 13 bytes
        for r in range(UGE_PATTERN_ROWS):
            if r == 0:
                buf += struct.pack("<iiiB", 12, 1, 0x0C, 0x0F)  # C-4, 1-based inst 1, C0F
            else:
                buf += struct.pack("<iiiB", 90, 0, 0, 0)
        # 4 order lists (len=2: [0, 0])
        for _ in range(4):
            buf += struct.pack("<III", 2, 0, 0)
        # Routines (v2+)
        if ver >= 2:
            for _ in range(16):
                buf += struct.pack("<I", 0)

        parsed = parse_uge_bytes(bytes(buf))
        assert parsed.format_version == ver
        assert parsed.title == f"Old v{ver}"
        if ver >= 4:
            assert parsed.noise_instruments[0].subpattern_enabled is True
        song = UGESong.from_bytes(bytes(buf))
        assert song.get_cell(0, 0, 0).note == "C-4"
        assert song.get_cell(0, 0, 0).instrument == 0
        b1 = song.to_bytes()
        b2 = UGESong.from_bytes(b1).to_bytes()
        assert b1 == b2


# regression #225
def test_uge_transpose_skips_noise_channel_by_default() -> None:
    uge = UGESong(title="NoNoiseTranspose")
    uge.set_cell(0, 0, 0, note="C-4", instrument=0)
    uge.set_cell(0, 0, 2, note="E-4", instrument=0)
    uge.set_cell(0, 0, 3, note="B-8", instrument=0)  # CH4 Noise high note would crash if transposed +2
    uge.transpose(+2)
    assert uge.get_cell(0, 0, 0).note == "D-4"
    assert uge.get_cell(0, 0, 2).note == "F#4"
    assert uge.get_cell(0, 0, 3).note == "B-8"
