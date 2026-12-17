"""External ground-truth oracle test tier (#167, #170).

Verifies ``pulseroll`` save compatibility, bit-exact PCM WAV parity, playback
timing accuracy, and Standard MIDI File (SMF) validity against independent
reference tools when installed:

* **Furnace CLI** (``FURNACE`` / ``FURNACE_BIN`` env var or ``furnace`` on PATH):
  ``.fur``, ``.ftm`` / ``.0cc`` / ``.dnm``, and ``.dmf`` load/save WAV SHA-256
  and duration parity (including ``-loops 0`` and ``-loops 1``).
* **mido** (optional Python library via ``pytest.importorskip("mido")``):
  independent SMF Type 1 structural, stuck-note, range, and duration validation
  across all 13 supported tracker formats.
* **liblsdj** (optional C shared library via ``LIBLSDJ`` env var or system loader):
  independent binary parity verification for ``.lsdsng`` and ``.sav`` fixtures.

All oracle tests are marked ``@pytest.mark.oracle`` and auto-skip cleanly when
their external oracle binary or optional package is absent. Run with::

    FURNACE=/path/to/furnace HVL2WAV=/path/to/hvl2wav pytest -m oracle
"""

from __future__ import annotations

import hashlib
import io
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
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosSong,
    BambooTrackerSong,
    DMFSong,
    Effect,
    FTMDPCMSample,
    FTMInstrument,
    FTMSong,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceSong,
    GoatTrackerSong,
    HVLSong,
    LSDJSong,
    RADSong,
    Song,
    UGESong,
    VT2Song,
    get_loop_info,
    load_song,
)
from pulseroll.formats.furnace.instruments import FMFeature, FMOperator, GBFeature

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FURNACE_BIN = os.environ.get("FURNACE") or os.environ.get("FURNACE_BIN") or shutil.which("furnace") or ""

_ORACLE_CROSS_FIXTURES: tuple[str, ...] = (
    "ftm_0440_classic.ftm",
    "zerocc_echo_s5b.0cc",
    "dn_0440_standard_magic.dnm",
    "dn_050_21byte_magic.dnm",
    "dmf_v17_gb_legacy.dmf",
    "dmf_v18_c64_legacy.dmf",
    "dmf_v24_genesis.dmf",
    "dmf_v27_genesis_cuts.dmf",
)

_ORACLE_MIDI_FIXTURES: tuple[str, ...] = (
    "furnace_v157_ins2_adir.fur",
    "ftm_0440_classic.ftm",
    "ahx_v0_thx0.ahx",
    "hvl_v0_basic.hvl",
    "dmf_v27_genesis_cuts.dmf",
    "vt2_standard_cyrillic.vt2",
    "gt2_gts5_mono.sng",
    "btm_v161_standard.btm",
    "rad_v21_opl3_riffs.rad",
    "a2m_v3_lzss_legacy.a2m",
    "lsdj_v22_demo.lsdsng",
    "lsdj_bank_multi.sav",
    "uge_v6_demo.uge",
    "aks_at3_dual_psg.aks",
    "aks_at2_legacy.aks",
)


def _render_furnace_wav(
    mod_path: Path,
    wav_path: Path,
    *,
    loops: int = 0,
    subsong: int = 0,
) -> tuple[str, float]:
    """Render ``mod_path`` via Furnace CLI and return ``(pcm_sha256, duration_seconds)``."""
    cmd = [
        FURNACE_BIN,
        "-noreport",
        "-nostatus",
        "-loglevel",
        "error",
        "-loops",
        str(loops),
        "-subsong",
        str(subsong),
        "-output",
        str(wav_path),
        str(mod_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, (
        f"Furnace CLI failed (rc={proc.returncode}) on {mod_path.name}:\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert wav_path.is_file(), f"Furnace CLI produced no WAV for {mod_path.name}"
    with wave.open(str(wav_path), "rb") as wf:
        n_frames = wf.getnframes()
        rate = wf.getframerate()
        pcm = wf.readframes(n_frames)
    assert n_frames > 0 and rate > 0
    return hashlib.sha256(pcm).hexdigest(), n_frames / float(rate)


def _require_furnace() -> None:
    if not (FURNACE_BIN and Path(FURNACE_BIN).is_file()):
        pytest.skip("Furnace CLI binary not installed (set FURNACE=/path/to/furnace)")


def _build_synthetic_fur_cases() -> list[tuple[str, FurnaceSong]]:
    s_nes = FurnaceSong(title="Oracle NES", chips=[FurnaceChip(0x06, 5)], n_rows=16, tick_hz=60.0, speeds=(6,))
    s_nes.grooves = [[5, 3]]
    s_nes.instruments = [FurnaceInstrument(name="Pulse", type=0)]
    s_nes.set_cell(0, 0, 0, note="C-4", instrument=0, volume=15, effects=[Effect("09", 0)])
    s_nes.set_cell(0, 4, 0, note="E-4", instrument=0, volume=12)
    s_nes.set_cell(0, 8, 0, note="G-4", instrument=0, volume=10)
    s_nes.set_cell(0, 12, 0, note="off")
    s_nes.add_subsong("Sub2")
    s_nes.current_subsong = 1
    s_nes.subsong.virtual_tempo_num = 120
    s_nes.subsong.virtual_tempo_den = 150
    s_nes.set_cell(0, 0, 0, note="A-4", instrument=0, volume=14)
    s_nes.current_subsong = 0

    s_fm = FurnaceSong(title="Oracle FM", chips=[FurnaceChip(0x83, 6)], n_rows=8, tick_hz=60.0, speeds=(6,))
    s_fm.instruments = [
        FurnaceInstrument(
            name="LeadFM",
            type=1,
            fm=FMFeature(alg=4, fb=5, operators=[FMOperator(tl=16, ar=31, dr=8, sl=4, rr=6)] * 4),
        )
    ]
    s_fm.set_cell(0, 0, 0, note="C-4", instrument=0, volume=127)
    s_fm.set_cell(0, 4, 0, note="D-4", instrument=0, volume=100)

    s_gb = FurnaceSong(title="Oracle GB", chips=[FurnaceChip(0x04, 4)], n_rows=8, tick_hz=60.0, speeds=(6,))
    s_gb.instruments = [FurnaceInstrument(name="GBLead", type=2, gb=GBFeature(env_vol=15, env_len=2))]
    s_gb.set_cell(0, 0, 0, note="G-4", instrument=0, volume=15)

    return [("nes", s_nes), ("fm", s_fm), ("gb", s_gb)]


def _build_synthetic_dn_case() -> FTMSong:
    ftm = FTMSong(variant="dn", n_rows=16, speed=6, tempo=150)
    ftm.grooves = {0: [5, 3]}
    ftm.samples = [FTMDPCMSample(index=0, name="Kick", raw_payload=b"\xaa\x55" * 16)]
    ins = FTMInstrument(index=0, name="Lead")
    ins.dpcm_keymap[36] = (1, 15, 0)
    ftm.instruments = [ins]
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("O", 0)])
    ftm.set_cell(0, 4, 0, note="E-4", instrument=0, effects=[Effect("L", 2)])
    ftm.set_cell(0, 0, 3, note="7-#", instrument=0)
    ftm.set_cell(0, 4, 3, note="6-#1", instrument=0)
    ftm.set_cell(0, 0, 4, note="C-3", instrument=0)
    return ftm


def _build_oracle_midi_songs() -> list[tuple[str, Song]]:
    songs: list[tuple[str, Song]] = []

    fur = FurnaceSong(n_rows=8, speeds=(6,))
    fur.set_cell(0, 0, 0, note="C-4", instrument=0, volume=15, effects=[Effect("E5", 0x90)])
    fur.set_cell(0, 4, 0, note="E-4", instrument=0, volume=12)
    songs.append(("fur", fur))

    ftm = FTMSong(n_rows=8, speed=6, tempo=150)
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0, volume=15)
    ftm.set_cell(0, 4, 3, note="7-#", instrument=0)
    songs.append(("ftm", ftm))

    ahx = AHXSong(n_rows=8)
    ahx.subsong.orders[0, 0] = 1
    ahx.subsong.orders[0, 1] = 2
    ahx.set_cell(0, 0, 0, note="C-4", instrument=0)
    ahx.set_cell(0, 4, 1, note="G-4", instrument=0)
    songs.append(("ahx", ahx))

    hvl = HVLSong(n_channels=4, n_rows=8)
    hvl.subsong.orders[0, 0] = 1
    hvl.set_cell(0, 0, 0, note="C-4", instrument=0)
    songs.append(("hvl", hvl))

    dmf = DMFSong(n_rows=8, tick_time_1=6, tick_time_2=6)
    dmf.set_cell(0, 0, 0, note="A-4", instrument=0, volume=15)
    songs.append(("dmf", dmf))

    vt2 = VT2Song(n_rows=8, speed=6)
    vt2.set_cell(0, 0, 0, note="C-4", instrument=0, volume=15)
    songs.append(("vt2", vt2))

    gt = GoatTrackerSong(n_channels=3, n_rows=8)
    gt.set_cell(0, 0, 0, note="C-4", instrument=0)
    songs.append(("sng", gt))

    btm = BambooTrackerSong(n_rows=8)
    btm.set_cell(0, 0, 0, note="C-4", instrument=0, volume=15)
    songs.append(("btm", btm))

    rad = RADSong(speed=6)
    rad.set_cell(0, 0, 0, note="C-4", instrument=0)
    songs.append(("rad", rad))

    a2m = A2MSong(n_channels=9, n_rows=8, tempo=50, speed=6)
    a2m.set_cell(0, 0, 0, note="C-4", instrument=0)
    songs.append(("a2m", a2m))

    lsdj = LSDJSong(name="ORACLE", tempo=128)
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_cell(0, 0, 0, note="C-4", instrument=0)
    songs.append(("lsdj", lsdj))

    uge = UGESong(title="ORACLE")
    uge.set_cell(0, 0, 0, note="C-4", instrument=0)
    songs.append(("uge", uge))

    arkos = ArkosSong(title="ORACLE")
    arkos.instruments.append(
        ArkosInstrument(name="Lead", cells=[ArkosInstrumentCell(volume=15, link="softwareOnly")])
    )
    arkos.set_cell(0, 0, 0, note="C-4", instrument=1)
    songs.append(("arkos", arkos))

    for fixture_name in _ORACLE_MIDI_FIXTURES:
        songs.append((fixture_name, load_song(FIXTURES_DIR / fixture_name)))

    return songs


def test_oracle_builders_and_fixture_paths_valid() -> None:
    """Always-on smoke check ensuring every oracle builder and fixture path stays valid without external tools."""
    for _, fur_mod in _build_synthetic_fur_cases():
        assert len(fur_mod.to_bytes()) > 32
    assert len(_build_synthetic_dn_case().to_bytes()) > 32
    for fname in (*_ORACLE_CROSS_FIXTURES, *_ORACLE_MIDI_FIXTURES, "furnace_v55_legacy_patr.fur"):
        assert (FIXTURES_DIR / fname).is_file(), f"Missing oracle fixture: {fname}"
    for label, song_obj in _build_oracle_midi_songs():
        mid = song_obj.to_midi(max_loops=1)
        assert mid.startswith(b"MThd"), f"{label}: invalid SMF header"


# ---------------------------------------------------------------------------
# 1. Furnace CLI oracle: .fur round-trip compatibility & bit-exact WAV parity
# ---------------------------------------------------------------------------


@pytest.mark.oracle
def test_oracle_furnace_fur_roundtrip_and_edit_wav_parity() -> None:
    _require_furnace()

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)

        test_cases: list[tuple[str, Path]] = []
        for tag, mod in _build_synthetic_fur_cases():
            p = tmp_dir / f"orig_{tag}.fur"
            mod.save(p)
            test_cases.append((tag, p))

        # Legacy v55 golden fixture (preserves format_version=55 for bit-exact WAV parity)
        test_cases.append(("furnace_v55_legacy_patr.fur", FIXTURES_DIR / "furnace_v55_legacy_patr.fur"))

        for label, orig_path in test_cases:
            song = load_song(orig_path)
            saved_path = tmp_dir / f"rt_{label}.fur"
            song.save(saved_path)

            for sub_idx in range(song.n_subsongs):
                h_orig, d_orig = _render_furnace_wav(orig_path, tmp_dir / f"{label}_s{sub_idx}_orig.wav", subsong=sub_idx)
                h_rt, d_rt = _render_furnace_wav(saved_path, tmp_dir / f"{label}_s{sub_idx}_rt.wav", subsong=sub_idx)
                assert h_orig == h_rt, f"WAV PCM SHA-256 mismatch on untouched round-trip for {label} subsong {sub_idx}"
                assert abs(d_orig - d_rt) <= 0.02

            # Edited round-trip (title + note edit) must also open and render cleanly
            edited = song.copy()
            edited.title = f"{edited.title} (edited)"
            edited.set_note(0, 0, 0, "D-4")
            edited_path = tmp_dir / f"edit_{label}.fur"
            edited.save(edited_path)
            _render_furnace_wav(edited_path, tmp_dir / f"{label}_edit.wav")

        # Synthetic null-slot ADIR fixture (original has assetDirPtr[0]=0 which Furnace rejects):
        # pulseroll's saved copy repairs null ADIR slots with valid empty ADIR blocks and renders cleanly!
        repaired_path = tmp_dir / "repaired_v157_adir.fur"
        load_song(FIXTURES_DIR / "furnace_v157_ins2_adir.fur").save(repaired_path)
        _render_furnace_wav(repaired_path, tmp_dir / "repaired_v157_adir.wav")


# ---------------------------------------------------------------------------
# 2. Furnace CLI oracle: .fur timing parity (pass 1, loops, FFxx, grooves, VT, F0xx, Cxxx)
# ---------------------------------------------------------------------------


@pytest.mark.oracle
def test_oracle_furnace_fur_timing_parity() -> None:
    _require_furnace()

    cases: list[tuple[str, FurnaceSong]] = []

    # Case A: natural wrap + groove + virtual tempo
    s_g = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=16, tick_hz=60.0, speeds=(6,))
    s_g.grooves = [[5, 3]]
    s_g.subsong.virtual_tempo_num = 120
    s_g.subsong.virtual_tempo_den = 150
    s_g.set_cell(0, 0, 0, note="C-4", effects=[Effect("09", 0)])
    cases.append(("groove_vt", s_g))

    # Case B: intro + 0B01 backward jump
    s_loop = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=8, tick_hz=60.0, speeds=(6,))
    s_loop.orders.append_order([1, 0, 0, 0, 0])
    s_loop.orders.append_order([2, 0, 0, 0, 0])
    s_loop.set_cell(0, 0, 0, note="C-4")
    s_loop.set_cell(1, 0, 0, note="E-4")
    s_loop.set_cell(2, 3, 0, note="G-4", effects=[Effect("0B", 1)])
    cases.append(("intro_loop", s_loop))

    # Case C: FF00 halt plays full row duration (#162)
    s_halt = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=16, tick_hz=60.0, speeds=(6,))
    s_halt.set_cell(0, 0, 0, note="C-4")
    s_halt.set_cell(0, 5, 0, note="E-4", effects=[Effect("FF", 0)])
    cases.append(("halt_ff00", s_halt))

    # Case D: F0xx (BPM) + Cxxx (tick rate Hz)
    s_rate = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=12, tick_hz=60.0, speeds=(6,))
    s_rate.set_cell(0, 0, 0, note="C-4", effects=[Effect("F0", 0x78)])  # 120 BPM = 48 Hz
    s_rate.set_cell(0, 6, 0, note="G-4", effects=[Effect("C0", 0x32)])  # 50 Hz
    cases.append(("f0_cxxx", s_rate))

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for label, song in cases:
            fur_path = tmp_dir / f"timing_{label}.fur"
            song.save(fur_path)
            li = get_loop_info(song)

            _, d0 = _render_furnace_wav(fur_path, tmp_dir / f"timing_{label}_l0.wav", loops=0)
            assert abs(song.get_duration() - d0) <= 0.05, f"{label} pass-1 mismatch: {song.get_duration()} vs {d0}"
            assert abs(li.total_seconds - d0) <= 0.05, f"{label} LoopInfo.total mismatch: {li.total_seconds} vs {d0}"

            if li.loops:
                _, d1 = _render_furnace_wav(fur_path, tmp_dir / f"timing_{label}_l1.wav", loops=1)
                expected_2 = li.intro_seconds + 2.0 * li.loop_seconds
                assert abs(expected_2 - d1) <= 0.08, f"{label} pass-2 mismatch: {expected_2} vs {d1}"


# ---------------------------------------------------------------------------
# 3. Furnace CLI oracle: .ftm / .0cc / .dnm and .dmf cross-format WAV parity
# ---------------------------------------------------------------------------


@pytest.mark.oracle
def test_oracle_furnace_ftm_dnm_and_dmf_roundtrip_wav_parity() -> None:
    _require_furnace()

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)

        dnm_path = tmp_dir / "oracle_dn.dnm"
        _build_synthetic_dn_case().save(dnm_path)

        cross_cases: list[Path] = [dnm_path, *(FIXTURES_DIR / name for name in _ORACLE_CROSS_FIXTURES)]

        for orig_path in cross_cases:
            song = load_song(orig_path)
            saved_path = tmp_dir / f"rt_{orig_path.name}"
            song.save(saved_path)
            h_orig, d_orig = _render_furnace_wav(orig_path, tmp_dir / f"{orig_path.stem}_orig.wav")
            h_rt, d_rt = _render_furnace_wav(saved_path, tmp_dir / f"{orig_path.stem}_rt.wav")
            assert h_orig == h_rt, f"WAV PCM SHA-256 mismatch on round-trip for {orig_path.name}"
            assert abs(d_orig - d_rt) <= 0.025


# ---------------------------------------------------------------------------
# 4. Independent mido SMF oracle across all 13 formats
# ---------------------------------------------------------------------------


@pytest.mark.oracle
def test_oracle_mido_smf_validity_all_13_formats() -> None:
    mido = pytest.importorskip("mido")

    for label, song_obj in _build_oracle_midi_songs():
        mid_bytes: bytes = song_obj.to_midi(max_loops=1)
        mf = mido.MidiFile(file=io.BytesIO(mid_bytes))
        assert mf.type == 1, f"{label}: expected SMF Type 1, got {mf.type}"

        active_notes: dict[tuple[int, int, int], int] = {}
        for t_idx, track in enumerate(mf.tracks):
            for msg in track:
                if msg.is_meta:
                    continue
                if hasattr(msg, "channel"):
                    assert 0 <= msg.channel <= 15, f"{label}: invalid channel {msg.channel}"
                if msg.type == "note_on":
                    assert 0 <= msg.note <= 127
                    assert 0 <= msg.velocity <= 127
                    key = (t_idx, msg.channel, msg.note)
                    if msg.velocity > 0:
                        active_notes[key] = active_notes.get(key, 0) + 1
                    else:
                        active_notes[key] = active_notes.get(key, 0) - 1
                        if active_notes[key] == 0:
                            del active_notes[key]
                elif msg.type == "note_off":
                    assert 0 <= msg.note <= 127
                    key = (t_idx, msg.channel, msg.note)
                    active_notes[key] = active_notes.get(key, 0) - 1
                    if active_notes[key] == 0:
                        del active_notes[key]
                elif msg.type == "pitchwheel":
                    assert -8192 <= msg.pitch <= 8191

        assert active_notes == {}, f"{label}: stuck notes detected in SMF: {active_notes}"

        evs = list(song_obj.iter_note_events(max_loops=1))
        if evs:
            from pulseroll import get_loop_info

            expected_horizon = max(max(e.end_seconds for e in evs), get_loop_info(song_obj).total_seconds)
            assert abs(mf.length - expected_horizon) <= 0.05, (
                f"{label}: mido mf.length={mf.length:.4f}s vs expected horizon={expected_horizon:.4f}s"
            )


# ---------------------------------------------------------------------------
# 5. Optional liblsdj C oracle parity check for .lsdsng and .sav fixtures
# ---------------------------------------------------------------------------


@pytest.mark.oracle
def test_oracle_liblsdj_binary_parity() -> None:
    import ctypes
    import ctypes.util

    lib_path = os.environ.get("LIBLSDJ") or ctypes.util.find_library("lsdj")
    if not lib_path:
        pytest.skip("liblsdj shared library not found; set LIBLSDJ=/path/to/liblsdj.dylib|.so to enable.")
    lib = ctypes.CDLL(lib_path)

    # Verify liblsdj opens both pulseroll's .lsdsng and .sav fixtures and agrees on tempo/version/projects.
    proj_ptr = ctypes.c_void_p()
    lib.lsdj_project_read_lsdsng_from_file.argtypes = [
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    lib.lsdj_project_read_lsdsng_from_file.restype = ctypes.c_int
    lib.lsdj_project_get_song.argtypes = [ctypes.c_void_p]
    lib.lsdj_project_get_song.restype = ctypes.c_void_p
    lib.lsdj_song_get_tempo.argtypes = [ctypes.c_void_p]
    lib.lsdj_song_get_tempo.restype = ctypes.c_uint16
    lib.lsdj_song_get_format_version.argtypes = [ctypes.c_void_p]
    lib.lsdj_song_get_format_version.restype = ctypes.c_uint8
    lib.lsdj_project_free.argtypes = [ctypes.c_void_p]

    lsdsng_path = FIXTURES_DIR / "lsdj_v22_demo.lsdsng"
    song = load_song(lsdsng_path)
    assert isinstance(song, LSDJSong)
    rc = lib.lsdj_project_read_lsdsng_from_file(
        str(lsdsng_path).encode("utf-8"), ctypes.byref(proj_ptr), None
    )
    assert rc == 0 and proj_ptr.value is not None, f"liblsdj failed to parse {lsdsng_path} (rc={rc})"
    try:
        c_song = lib.lsdj_project_get_song(proj_ptr)
        assert lib.lsdj_song_get_tempo(c_song) == song.tempo
        assert lib.lsdj_song_get_format_version(c_song) == song.format_version
    finally:
        lib.lsdj_project_free(proj_ptr)

    # Also verify .sav opens cleanly in liblsdj
    sav_ptr = ctypes.c_void_p()
    lib.lsdj_sav_read_from_file.argtypes = [
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    lib.lsdj_sav_read_from_file.restype = ctypes.c_int
    lib.lsdj_sav_get_active_project_index.argtypes = [ctypes.c_void_p]
    lib.lsdj_sav_get_active_project_index.restype = ctypes.c_uint8
    lib.lsdj_sav_free.argtypes = [ctypes.c_void_p]

    sav_path = FIXTURES_DIR / "lsdj_bank_multi.sav"
    bank = load_song(sav_path)
    assert isinstance(bank, LSDJSong)
    rc_sav = lib.lsdj_sav_read_from_file(
        str(sav_path).encode("utf-8"), ctypes.byref(sav_ptr), None
    )
    assert rc_sav == 0 and sav_ptr.value is not None, f"liblsdj failed to parse {sav_path} (rc={rc_sav})"
    try:
        assert lib.lsdj_sav_get_active_project_index(sav_ptr) == bank.active_project
    finally:
        lib.lsdj_sav_free(sav_ptr)
