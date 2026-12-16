"""Regression tests for v1.4.1 (issues #177 through #184)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from pulseroll import (
    DMFSong,
    Effect,
    FormatError,
    FurnaceSong,
    LSDJInstrument,
    LSDJSong,
    LSDJSynth,
    LSDJWave,
    VT2Song,
    detect_format,
    detect_format_from_bytes,
    get_loop_info,
    load_song,
    load_song_from_bytes,
    probe_file,
)
from pulseroll.cli import main as cli_main
from pulseroll.formats.lsdj import (
    LSDJ_BLOCK_SIZE,
    LSDJ_DEFAULT_WAVE,
    LSDJ_SAV_BLOCK_COUNT,
    LSDJ_SAV_SIZE,
    decompress_lsdsng_blocks,
    make_empty_song_bytes,
)
from pulseroll.timeline import NoteEvent

from test_midi import _assert_valid_note_pairing, _parse_smf

FIXTURES_DIR = Path(__file__).parent / "fixtures"
LSDSNG_FIXTURE = FIXTURES_DIR / "lsdj_v22_demo.lsdsng"
SAV_FIXTURE = FIXTURES_DIR / "lsdj_bank_multi.sav"


# ---------------------------------------------------------------------------
# #177: LSDJ MIDI & musical fidelity
# ---------------------------------------------------------------------------


def test_177_lsdj_midi_pitch_transpose_kit_noise_velocity_tempo_and_bend() -> None:
    s = LSDJSong(name="MIDIFID", tempo=150)  # 60 Hz exact
    # Inst 0: pulse, transpose=True, initial_level=12 (~102 vel)
    s.instruments[0] = LSDJInstrument(name="P1", instrument_type="pulse", allocated=True, envelope=0xC0, transpose=True)
    # Inst 1: pulse, transpose=False, initial_level=8 (~68 vel)
    s.instruments[1] = LSDJInstrument(name="NOTR", instrument_type="pulse", allocated=True, envelope=0x80, transpose=False)
    # Inst 2: wave, NR32 0x20 = 100% (127), 0x40 = 50% (64), 0x60 = 25% (32), 0x00 = mute (1)
    s.instruments[2] = LSDJInstrument(name="W100", instrument_type="wave", allocated=True, wave_volume=0x20)
    s.instruments[3] = LSDJInstrument(name="W50", instrument_type="wave", allocated=True, wave_volume=0x40)
    s.instruments[4] = LSDJInstrument(name="W25", instrument_type="wave", allocated=True, wave_volume=0x60)
    s.instruments[5] = LSDJInstrument(name="W0", instrument_type="wave", allocated=True, wave_volume=0x00)
    # Inst 6: kit (must skip chain & global transpose, fold high sample bytes)
    s.instruments[6] = LSDJInstrument(name="KIT", instrument_type="kit", allocated=True, wave_volume=0xA8)
    # Inst 7: noise
    s.instruments[7] = LSDJInstrument(name="NOI", instrument_type="noise", allocated=True, envelope=0xF0)

    # Set signed global transposition = -2 (0xFE)
    s.transposition = 0xFE

    # PU1 (ch 0): chain transpose +2 cancels global -2 -> exact C-3=36, C-5=60, A-5=69; plus P08 then non-slide reset
    s.set_song_chain(0, 0, 0)
    s.set_chain_step(0, 0, 0, transpose=2)
    s.set_cell(0, 0, 0, note="C-3", instrument=0, effects=["P10"])
    s.set_cell(0, 2, 0, note="C-5", instrument=0)
    s.set_cell(0, 4, 0, note="A-5", instrument=0, effects=["T64"])  # 100 BPM mid-song tempo change
    s.set_cell(0, 6, 0, note="C-5", instrument=1)  # transpose=False -> stays C-5 (MIDI 60) even with +2/-2 or +5
    s.set_cell(0, 8, 0, effects=["HFF"])

    # PU2 (ch 1): chain transpose +5, global -2 -> net +3 for inst 0, 0 for inst 1 (transpose=False)
    s.set_song_chain(0, 1, 1)
    s.set_chain_step(1, 0, 1, transpose=5)
    s.set_cell(0, 0, 1, note="C-5", instrument=0)  # +3 -> D#5 (MIDI 63)
    s.set_cell(0, 2, 1, note="C-5", instrument=1)  # transpose=False -> C-5 (MIDI 60)
    s.set_cell(0, 4, 1, effects=["HFF"])

    # WAV (ch 2): test all 4 NR32 wave volumes + high KIT note D-24 (0xFF)
    s.set_song_chain(0, 2, 2)
    s.set_chain_step(2, 0, 2, transpose=7)
    s.set_cell(0, 0, 2, note="C-5", instrument=2)  # 100% -> vel 127
    s.set_cell(0, 1, 2, note="D-5", instrument=3)  # 50% -> vel 64
    s.set_cell(0, 2, 2, note="E-5", instrument=4)  # 25% -> vel 32
    s.set_cell(0, 3, 2, note="F-5", instrument=5)  # 0% -> vel 1
    s.set_cell(0, 4, 2, note="D-24", instrument=6)  # KIT: skips +7/-2 transpose, folds into MIDI 36..83
    s.set_cell(0, 5, 2, effects=["HFF"])

    # NOI (ch 3): high LFSR pitch C-15 folded into 36..83 (never dropped!)
    s.set_song_chain(0, 3, 3)
    s.set_chain_step(3, 0, 3)
    s.set_cell(0, 0, 3, note="C-15", instrument=7)
    s.set_cell(0, 1, 3, effects=["HFF"])

    evs = list(s.iter_note_events(max_loops=1))
    ch0 = [e for e in evs if e.channel == 0]
    assert [(e.note, e.midi_note) for e in ch0] == [("C-3", 36), ("C-5", 60), ("A-5", 69), ("C-5", 60)]

    ch1 = [e for e in evs if e.channel == 1]
    assert [(e.note, e.midi_note) for e in ch1] == [("D#5", 63), ("C-5", 60)]

    ch2 = [e for e in evs if e.channel == 2]
    assert ch2[-1].note == "D-24"  # KIT skipped chain +7 and global -2 transpose
    assert ch2[-1].midi_note is not None and 36 <= ch2[-1].midi_note <= 83

    ch3 = [e for e in evs if e.channel == 3]
    assert len(ch3) == 1
    assert ch3[0].midi_note is not None and 36 <= ch3[0].midi_note <= 83

    # Export MIDI with default bpm=None (uses song.tempo=150 + T64=100 tempo map) and include_pitch_bend=True
    mid = s.to_midi(max_loops=1, include_pitch_bend=True)
    smf = _parse_smf(mid)
    n_notes, _ = _assert_valid_note_pairing(smf)
    assert n_notes == len(evs)  # ZERO dropped KIT/NOISE notes!

    # Track names must be PU1, PU2, WAV, NOI
    assert [t.name for t in smf.tracks[1:]] == ["PU1", "PU2", "WAV", "NOI"]

    # Conductor track has initial 150 BPM (400000 us) and T64 -> 100 BPM (600000 us)
    tempos = [e.data[0] for e in smf.tracks[0].events if e.kind == "tempo" and isinstance(e.data, tuple)]
    assert tempos == [400_000, 600_000]

    # WAV track velocities must reflect exact Game Boy NR32 mapping (127, 64, 32, 1, 127)
    wav_trk = smf.tracks[3]
    wav_vels = [e.data[1] for e in wav_trk.events if e.kind == "note_on" and isinstance(e.data, tuple)]
    assert wav_vels == [127, 64, 32, 1, 127]

    # PU1 track pitch bend: non-center bend on row 0 (P10), then reset to center 8192 = (0, 64) on row 2
    pu1_trk = smf.tracks[1]
    bends = [e.data for e in pu1_trk.events if e.kind == "pitch_bend"]
    assert len(bends) == 2
    assert bends[0] != (0, 64)
    assert bends[1] == (0, 64)

    # Explicit bpm=... overrides tempo map with a single fixed tempo
    mid_fixed = s.to_midi(max_loops=1, bpm=120.0)
    smf_fixed = _parse_smf(mid_fixed)
    tempos_fixed = [e.data[0] for e in smf_fixed.tracks[0].events if e.kind == "tempo" and isinstance(e.data, tuple)]
    assert tempos_fixed == [500_000]


# ---------------------------------------------------------------------------
# #178: LSDJ binary parity vs liblsdj
# ---------------------------------------------------------------------------


def test_178_lsdj_binary_parity_vs_liblsdj() -> None:
    # 1. Panning bits: 1=left, 2=right; "drum" PLV speed; KIT vibrato & kit_length2
    inst_l = LSDJInstrument(name="LEFT", instrument_type="pulse", allocated=True, panning="left", plv_speed="drum")
    raw_l = inst_l.to_raw_bytes(0x16)
    assert (raw_l[7] & 0x03) == 1
    assert (raw_l[5] & 0x90) == 0x90
    dec_l = LSDJInstrument.from_raw_bytes(raw_l, format_version=0x16, name="LEFT", allocated=True)
    assert dec_l.panning == "left"
    assert dec_l.plv_speed == "drum"

    inst_r = LSDJInstrument(name="RIGHT", instrument_type="pulse", allocated=True, panning="right")
    assert (inst_r.to_raw_bytes(0x16)[7] & 0x03) == 2

    kit = LSDJInstrument(
        name="DRUM",
        instrument_type="kit",
        allocated=True,
        vibrato_shape="square",
        vibrato_direction="up",
        plv_speed="step",
        kit_length1=0x14,
        kit_length2=0x2B,
    )
    raw_k = kit.to_raw_bytes(0x16)
    assert raw_k[11] == 0x2B
    dec_k = LSDJInstrument.from_raw_bytes(raw_k, format_version=0x16, name="DRUM", allocated=True)
    assert dec_k.vibrato_shape == "square"
    assert dec_k.vibrato_direction == "up"
    assert dec_k.plv_speed == "step"
    assert dec_k.kit_length1 == 0x14
    assert dec_k.kit_length2 == 0x2B

    # 2. v16+ wave/synth clobber fixed: explicit wave=0x35 survives without being clobbered by synth<<4
    w_inst = LSDJInstrument(name="W16", instrument_type="wave", allocated=True, synth=3, wave=0x35)
    raw_w = w_inst.to_raw_bytes(0x16)
    assert raw_w[3] == 0x35
    dec_w = LSDJInstrument.from_raw_bytes(raw_w, format_version=0x16, name="W16", allocated=True)
    assert dec_w.wave == 0x35
    assert dec_w.synth == 3

    # 3. Synth "fold" distortion + < v5 upper nibble preservation
    syn = LSDJSynth(waveform="saw", distortion="fold", resonance_start=5, resonance_end=9)
    raw_syn = syn.to_raw_bytes(0x16)
    dec_syn = LSDJSynth.from_raw_bytes(raw_syn, format_version=0x16)
    assert dec_syn.distortion == "fold"

    raw_v4 = bytearray(16)
    raw_v4[2] = 0xA5  # upper nibble 0xA preserved on < v5!
    syn_v4 = LSDJSynth.from_raw_bytes(bytes(raw_v4), format_version=4)
    assert syn_v4.to_raw_bytes(4)[2] == 0xA5

    # 4. v11-v12 3-bit ADSR speeds vs v13+ 4-bit ADSR speeds
    raw_v12 = bytearray(16)
    raw_v12[0] = 0
    raw_v12[1] = 0xA7  # initial_level=10, attack_speed=7 (3 bits)
    raw_v12[9] = 0x56  # attack_level=5, decay_speed=6 (3 bits)
    raw_v12[10] = 0x35  # sustain_level=3, release_speed=5 (3 bits)
    i12 = LSDJInstrument.from_raw_bytes(bytes(raw_v12), format_version=12)
    assert i12.attack_speed == 7
    assert i12.decay_speed == 6
    assert i12.release_speed == 5
    with pytest.raises(ValueError):
        i12.attack_speed = 8  # > 7 on v12!

    # 5. < v6 wave_speed > 16 raises FormatError
    w_v5 = LSDJInstrument(name="OLDW", instrument_type="wave", allocated=True, wave_speed=20)
    with pytest.raises(FormatError):
        w_v5.to_raw_bytes(5)

    # 6. bool rejected at LSDJWave construction and in _encode_lsdj_wave_4bit
    with pytest.raises(TypeError):
        LSDJWave(data=[True] * 32)  # type: ignore[list-item]
    from pulseroll.formats.lsdj.instruments import _encode_lsdj_wave_4bit

    with pytest.raises(FormatError):
        _encode_lsdj_wave_4bit([True] * 32)  # type: ignore[list-item]

    # 7. 0x3EA1 bit 7 phrase sentinel preserved + unknown future command byte >= 24 preserved via #XX
    raw_mem = bytearray(make_empty_song_bytes(0x16))
    raw_mem[0x3EA1] |= 0x80  # bit 7 sentinel
    raw_mem[0x4000] = 0x18  # future unknown command byte 24 on phrase 0 row 0
    raw_mem[0x4FF0] = 0x42
    raw_mem[0x3E82] |= 0x01  # phrase 0 allocated
    from pulseroll.formats.lsdj.codec import parse_project_memory, serialize_project_memory

    proj = parse_project_memory(bytes(raw_mem), name="FUTURE")
    assert proj.phrases[0].peek_cell(0).effects == (Effect("#18", 0x42),)
    rt_mem = serialize_project_memory(proj)
    assert (rt_mem[0x3EA1] & 0x80) == 0x80
    assert rt_mem[0x4000] == 0x18
    assert rt_mem[0x4FF0] == 0x42


# ---------------------------------------------------------------------------
# #179: make_empty_song_bytes() & fresh LSDJSong()
# ---------------------------------------------------------------------------


def test_179_empty_song_bytes_and_fresh_lsdj_editing() -> None:
    empty = make_empty_song_bytes(0x16)
    # 64-byte bookmarks at 0x0FF0..0x1030
    assert empty[0x0FF0:0x1030] == b"\xff" * 64
    # 42 x 4-byte speech word names at 0x1DD0..0x1E78
    assert empty[0x1DD0:0x1DD8] == b"C 2 C#2 "
    assert empty[0x1E74:0x1E78] == b"F 5 "
    # Canonical default wave across all 256 wave slots
    assert empty[0x6000:0x6010] == LSDJ_DEFAULT_WAVE
    assert empty[0x6FF0:0x7000] == LSDJ_DEFAULT_WAVE

    # Fresh LSDJSong compresses to 2 blocks (1,033 bytes)
    fresh = LSDJSong(name="EMPTY")
    raw = fresh.to_bytes()
    assert len(raw) == 9 + 2 * LSDJ_BLOCK_SIZE
    assert fresh.bank_info().used_blocks == 2
    assert fresh.instruments[0].panning == "both"
    assert fresh.instruments[0].envelope == 0xA8

    # Fresh get_cell(0, 0, 0) works without crashing or mutating
    c0 = fresh.get_cell(0, 0, 0)
    assert c0.note == "" and c0.instrument is None
    assert fresh.to_bytes() == raw

    # Fresh set_cell(0, 0, 0) and set_cell(0, 0, 1) auto-wire chains/phrases and survive save/reload
    fresh.set_cell(0, 0, 0, note="C-4", instrument=0)
    fresh.set_cell(0, 0, 1, note="E-4", instrument=0)
    rt = load_song_from_bytes(fresh.to_bytes())
    assert isinstance(rt, LSDJSong)
    assert rt.get_cell(0, 0, 0).note == "C-4"
    assert rt.get_cell(0, 0, 1).note == "E-4"
    assert get_loop_info(rt).total_ticks == 96


# ---------------------------------------------------------------------------
# #180: Asynchronous channel LCM blowup guard
# ---------------------------------------------------------------------------


def test_180_lsdj_asynchronous_channel_lcm_guard_and_small_polyrhythm() -> None:
    # 1. Slightly mismatched long channels (82 vs 83 phrases -> LCM = 6806 phrases = 653,376 ticks!)
    #    must stop cleanly at pass-1 length (83 * 96 = 7968 ticks) instead of blowing up to hours.
    s = LSDJSong(name="ASYNC", tempo=150)  # 60 Hz
    s.set_song_chain(0, 0, 0)
    s.set_chain_step(0, 0, 0)
    s.set_cell(0, 0, 0, note="C-4", instrument=0)
    # Chain 0 has 1 phrase (0); fill 82 rows on ch 0 and 83 rows on ch 1
    for r in range(82):
        s.song_chains[r][0] = 0
    for r in range(83):
        s.song_chains[r][1] = 0
    s.sync_orders()

    li = get_loop_info(s)
    assert li.loops is True
    assert li.termination_reason == "order_wrap"
    assert li.total_ticks == 83 * 96
    assert li.total_seconds == pytest.approx((83 * 96) / 60.0)

    evs1 = list(s.iter_note_events(max_loops=1))
    evs2 = list(s.iter_note_events(max_loops=2))
    # Ch 0 wraps once at 82*96 and plays 1 extra phrase in pass 1 (83 notes), Ch 1 plays 83 notes -> 166 total
    assert len(evs1) == 83 + 83
    assert len(evs2) == 2 * (83 + 83)

    # 2. Small intentional polyrhythm (2 vs 3 phrases -> LCM = 6 phrases = 576 ticks) still finds exact LCM!
    poly = LSDJSong(name="POLY", tempo=150)
    poly.set_song_chain(0, 0, 0)
    poly.set_chain_step(0, 0, 0)
    poly.set_cell(0, 0, 0, note="C-4", instrument=0)
    for r in range(2):
        poly.song_chains[r][0] = 0
    for r in range(3):
        poly.song_chains[r][1] = 0
    poly.sync_orders()
    li_poly = get_loop_info(poly)
    assert li_poly.loops is True
    assert li_poly.total_ticks == 6 * 96


# ---------------------------------------------------------------------------
# #181: Detection, 4 KiB stream bound, non-LSDJ .sav, control chars, opcodes
# ---------------------------------------------------------------------------


def test_181_lsdj_detection_stream_bound_non_lsdj_sav_and_hardening() -> None:
    # 1. Large PNG-like binary stream does not read > 8 KiB during detect_format()
    class _CountingStream(io.BytesIO):
        def __init__(self, data: bytes) -> None:
            super().__init__(data)
            self.total_read = 0

        def read(self, size: int | None = -1) -> bytes:
            chunk = super().read(-1 if size is None else size)
            self.total_read += len(chunk)
            return chunk

    png_2mb = b"\x89PNG\r\n\x1a\n" + (b"\x42" * (2 * 1024 * 1024))
    stream = _CountingStream(png_2mb)
    assert detect_format(stream) is None
    assert stream.total_read <= 8192

    # 2. Non-LSDJ .sav (Pokemon/Zelda 32 KiB & 128 KiB) returns None from detect_format()
    #    and raises clear .sav FormatError (not .lsdsng 512-byte error) on LSDJSong.from_bytes()
    poke32 = bytes(range(256)) * 128
    assert detect_format_from_bytes(poke32, filename="pokemon_red.sav") is None
    with pytest.raises(FormatError, match="\\.sav|Truncated|size"):
        LSDJSong.from_bytes(poke32, filename="pokemon_red.sav")

    poke128 = bytes(range(256)) * 512
    assert detect_format_from_bytes(poke128, filename="zelda.sav") is None
    with pytest.raises(FormatError, match="\\.sav"):
        LSDJSong.from_bytes(poke128, filename="zelda.sav")

    # 3. Full non-zero valid .sav still detects without filename
    sav_buf = bytearray(SAV_FIXTURE.read_bytes())
    sav_buf[0x0000:0x0FEF] = b"\x24" * 0x0FEF  # 100% non-zero notes in working RAM
    assert detect_format_from_bytes(bytes(sav_buf)) == "lsdj"

    # 4. Control characters rejected in project names
    with pytest.raises(ValueError, match="printable ASCII"):
        LSDJSong(name="BAD\nNAME")
    s_ok = LSDJSong(name="OK")
    with pytest.raises(ValueError, match="printable ASCII"):
        s_ok.project_name = "BAD\x00"
    with pytest.raises(ValueError, match="printable ASCII"):
        s_ok.add_subsong("TAB\tBAD")

    # 5. Invalid 0xE0 opcodes and trailing garbage blocks after EOF rejected
    for bad_op in (0x00, 0xC1, 0xFE):
        blk = bytes((0xE0, bad_op)).ljust(LSDJ_BLOCK_SIZE, b"\x00")
        with pytest.raises(FormatError, match="Invalid LSDJ special-action opcode"):
            decompress_lsdsng_blocks(blk)

    valid_blocks = LSDSNG_FIXTURE.read_bytes()[9:]
    with pytest.raises(FormatError, match="trailing block"):
        decompress_lsdsng_blocks(valid_blocks + (b"\x00" * LSDJ_BLOCK_SIZE))

    # 6. Lightweight probe_file on .sav works cleanly
    pr = probe_file(SAV_FIXTURE)
    assert pr.supported and pr.detected_format == "lsdj"
    assert pr.metadata["container"] == "sav"
    assert pr.metadata["project_count"] == 2


# ---------------------------------------------------------------------------
# #182: LSDJ mutators, save() inference, _coerce_effect, bank_info, Kenobit API
# ---------------------------------------------------------------------------


def test_182_lsdj_mutators_save_inference_bank_info_and_kenobit_ergonomics(tmp_path: Path) -> None:
    # 1. remove_unused_tracks compacts phrases + chains + survives round-trip
    s = LSDJSong(name="COMPACT", tempo=128)
    s.set_song_chain(0, 0, 5)
    s.set_chain_step(5, 0, 10)
    s.set_cell(0, 0, 0, note="C-4", instrument=7)
    # Create unused chain 2 -> phrase 20
    s.set_chain_step(2, 0, 20)
    remap_tr = s.remove_unused_tracks()
    assert remap_tr == {(None, 10): 0}
    assert s.chains[5].steps[0].phrase == 0
    assert s.chains[2].allocated is False
    rt_tr = load_song_from_bytes(s.to_bytes())
    assert rt_tr.get_cell(0, 0, 0).note == "C-4"

    # 2. remove_unused_instruments keeps 64 slots, remaps phrase cells, survives round-trip
    s.instruments[7] = LSDJInstrument(name="USED", instrument_type="pulse", allocated=True)
    remap_ins = s.remove_unused_instruments()
    assert remap_ins == {7: 0}
    assert len(s.instruments) == 64
    assert s.instruments[0].name == "USED"
    assert s.get_cell(0, 0, 0).instrument == 0
    rt_ins = load_song_from_bytes(s.to_bytes())
    assert rt_ins.instruments[0].name == "USED"
    assert rt_ins.get_cell(0, 0, 0).instrument == 0

    # 3. add_subsong / remove_subsong (including removing subsong 0) keep structures in lockstep
    idx1 = s.add_subsong("SUB1")
    assert idx1 == 1
    assert s.container_format == "sav"
    assert len(s.subsongs) == 2
    s.set_cell(0, 0, 0, note="D-4", subsong=1)
    s.remove_subsong(0)
    assert len(s.subsongs) == 1
    assert s.get_cell(0, 0, 0).note == "D-4"
    assert len(s.to_sav_bytes()) == LSDJ_SAV_SIZE

    # 4. save() extension inference (.sav vs .lsdsng)
    single = LSDJSong(name="INF")
    sav_p = tmp_path / "inferred.sav"
    single.save(sav_p)
    assert sav_p.stat().st_size == LSDJ_SAV_SIZE
    loaded_sav = load_song(sav_p)
    assert isinstance(loaded_sav, LSDJSong) and loaded_sav.container_format == "sav"

    lsdsng_p = tmp_path / "inferred.lsdsng"
    loaded_sav.save(lsdsng_p)
    loaded_single = load_song(lsdsng_p)
    assert isinstance(loaded_single, LSDJSong) and loaded_single.container_format == "lsdsng"

    # 5. _coerce_effect validates against target subsong's format_version
    bank = load_song(SAV_FIXTURE)
    assert isinstance(bank, LSDJSong)
    bank.current_subsong = 0  # v22
    assert bank._projects[2].format_version == 7
    with pytest.raises(ValueError, match="format_version >= 8"):
        bank.set_effect(0, 0, 0, "B01", subsong=2)

    # 6. bank_info() does not crash when total blocks exceed 191 / 240
    over = LSDJSong(name="OVER", container_format="sav")
    # Build a dense project (~10 blocks) and import into 25 slots -> 250 blocks (> 191 and > 240)
    dense = LSDJSong(name="DENSE")
    for w_i in range(256):
        dense.wavetables[w_i] = LSDJWave(data=[(w_i + j * 3) & 0x0F for j in range(32)])
    for slot in range(25):
        over.import_project(slot, dense, name=f"D{slot:02d}")
    binfo = over.bank_info()
    assert binfo.used_blocks > 240
    assert binfo.free_blocks == LSDJ_SAV_BLOCK_COUNT - binfo.used_blocks < 0

    # 7. set_order respects start_row > 0 + instruments/wavetables setter validation
    s_row = LSDJSong(name="ROW5")
    s_row.set_song_chain(5, 0, 0)
    s_row.set_chain_step(0, 0, 0)
    s_row.set_order(0, 1, 2)
    assert s_row.song_chains[5][1] is not None
    assert s_row.song_chains[0][1] is None
    with pytest.raises(ValueError, match="64"):
        s_row.instruments = []
    with pytest.raises(ValueError, match="256"):
        s_row.wavetables = []

    # 8. Kenobit ergonomics: load_project_to_working_memory & set_working_song
    kb = load_song(SAV_FIXTURE)
    assert isinstance(kb, LSDJSong)
    kb.load_project_to_working_memory(2)
    assert kb.active_project == 2
    assert kb.subsongs[0].name == "HALTJIG"
    assert kb.title == "HALTJIG"

    new_work = LSDJSong(name="LIVEWORK", tempo=144)
    new_work.set_cell(0, 0, 0, note="G-4", instrument=0)
    kb.set_working_song(new_work, active_project=0)
    assert kb.active_project == 0
    assert kb.subsongs[0].name == "LIVEWORK"
    assert kb.get_cell(0, 0, 0, subsong=0).note == "G-4"
    rt_kb = load_song_from_bytes(kb.to_bytes())
    assert isinstance(rt_kb, LSDJSong)
    assert rt_kb.active_project == 0
    assert rt_kb.tempo == 144
    assert rt_kb.get_cell(0, 0, 0, subsong=0).note == "G-4"


# ---------------------------------------------------------------------------
# #183: CLI & to_dict() multi-project .sav & Kenobit CLI polish
# ---------------------------------------------------------------------------


def test_183_cli_and_to_dict_multi_project_sav_and_lsdj_polish(capsys: pytest.CaptureFixture[str]) -> None:
    bank = load_song(SAV_FIXTURE)
    assert isinstance(bank, LSDJSong)

    # 1. pulseroll instruments --subsong 1 shows subsong 1's instruments ("LEAD") with kind="pulse"/"wave"/"kit"/"noise"
    assert cli_main(["instruments", str(SAV_FIXTURE), "--subsong", "1", "--json"]) == 0
    inst1 = json.loads(capsys.readouterr().out)
    assert inst1["instruments"][0]["name"] == "LEAD"
    assert inst1["instruments"][0]["kind"] == "pulse"
    assert inst1["instruments"][1]["kind"] == "wave"
    assert inst1["instruments"][2]["kind"] == "kit"
    assert inst1["instruments"][3]["kind"] == "noise"

    # Subsong 2 ("HALTJIG") has its own instruments (not subsong 0's or subsong 1's)
    assert cli_main(["instruments", str(SAV_FIXTURE), "--subsong", "2", "--json"]) == 0
    inst2 = json.loads(capsys.readouterr().out)
    assert inst2["instruments"][0]["name"] != "LEAD"

    # 2. to_dict(subsong=1/2) returns target subsong's instruments & metadata without mutating current_subsong
    assert bank.current_subsong == 0
    d1 = bank.to_dict(subsong=1, include_tracks=False)
    assert bank.current_subsong == 0
    assert d1["instruments"][0]["name"] == "LEAD"
    assert d1["subsongs"][0]["name"] == "PRDEMO"
    assert d1["format_metadata"]["tempo"] == 120
    assert d1["format_metadata"]["format_version"] == 22

    d2 = bank.to_dict(subsong=2, include_tracks=False)
    assert bank.current_subsong == 0
    assert d2["format_metadata"]["tempo"] == 140
    assert d2["format_metadata"]["format_version"] == 7

    # Full .sav to_dict() includes per-project assets under every subsong
    d_all = bank.to_dict(include_tracks=False)
    assert d_all["subsongs"][0]["project_slot"] is None
    assert d_all["subsongs"][1]["project_slot"] == 0
    assert d_all["subsongs"][1]["instruments"][0]["name"] == "LEAD"
    assert d_all["subsongs"][2]["project_slot"] == 2
    assert d_all["subsongs"][2]["tempo"] == 140

    # 3. pulseroll info shows (working RAM), SRAM bank usage, slots/versions, and supports --subsong
    assert cli_main(["info", str(SAV_FIXTURE)]) == 0
    info_txt = capsys.readouterr().out
    assert "working RAM" in info_txt
    assert "SRAM Bank:" in info_txt
    assert "slot 00" in info_txt and "slot 02" in info_txt

    assert cli_main(["info", str(SAV_FIXTURE), "--subsong", "2", "--json"]) == 0
    info_s2 = json.loads(capsys.readouterr().out)
    assert len(info_s2["subsongs"]) == 1
    assert info_s2["subsongs"][0]["index"] == 2
    assert info_s2["subsongs"][0]["slot"] == 2
    assert "bank" in info_s2

    # 4. pulseroll tracks shows PU1 | PU2 | WAV | NOI headers and omits dead -- volume column
    assert cli_main(["tracks", str(LSDSNG_FIXTURE), "--order", "0"]) == 0
    tr_txt = capsys.readouterr().out
    assert "PU1" in tr_txt and "PU2" in tr_txt and "WAV" in tr_txt and "NOI" in tr_txt
    assert "... -- --" not in tr_txt
    assert "... -- ..." in tr_txt


# ---------------------------------------------------------------------------
# #184: Non-LSDJ polish (DMF aliasing, Furnace v139+ 1-slot, export guard)
# ---------------------------------------------------------------------------


def test_184_dmf_gb_aliasing_furnace_speeds_and_export_single_pass_guard() -> None:
    # 1. DMF v17 GB _legacy_gb_snapshot is decoupled from inst.gb
    dmf = load_song(FIXTURES_DIR / "dmf_v17_gb_legacy.dmf")
    assert isinstance(dmf, DMFSong)
    gb = dmf.instruments[0].gb
    assert gb is not None
    assert gb is not dmf.instruments[0]._legacy_gb_snapshot
    gb.env_vol = 7
    with pytest.raises(FormatError, match="v17|v18|Game Boy"):
        dmf.to_bytes()

    # 2. Furnace v139+ 1-slot speeds never expand to 2 slots; pre-v139 preserves 2-slot speeds
    s1 = FurnaceSong(n_rows=8, tick_hz=60.0, speeds=(6,))
    s1.subsong.effect_columns[0] = 2
    s1.set_effect(0, 1, 0, "0905", column=0)
    s1.set_effect(0, 1, 0, "0F07", column=1)
    assert sum(r.ticks for r in s1.iter_playback_rows()) == 55

    s2 = FurnaceSong(n_rows=6, tick_hz=60.0, speeds=(6,))
    s2.set_effect(0, 0, 0, "0905")
    s2.set_effect(0, 1, 0, "0F07")
    assert sum(r.ticks for r in s2.iter_playback_rows()) == 40

    # Pre-v139 wire format (v138) loads (6, 6) as 2-slot -> 49 ticks on the same pattern!
    s_pre = FurnaceSong(n_rows=8, tick_hz=60.0, speeds=(6, 6), compressed=False)
    s_pre.subsong.effect_columns[0] = 2
    s_pre.set_effect(0, 1, 0, "0905", column=0)
    s_pre.set_effect(0, 1, 0, "0F07", column=1)
    rt_v138 = FurnaceSong.from_bytes(s_pre.to_bytes(format_version=138))
    assert rt_v138.subsong.speeds == [6, 6]
    assert sum(r.ticks for r in rt_v138.iter_playback_rows()) == 49

    # 3. export.py single-pass guard respects custom iter_note_events() overrides AND allows single-chip VT2
    class _CustomNoteSong(FurnaceSong):
        def iter_note_events(self, *args: Any, **kwargs: Any):  # type: ignore[override]
            yield NoteEvent(
                start_seconds=0.0,
                duration_seconds=0.5,
                order_idx=0,
                row=0,
                channel=0,
                note="C-4",
                midi_note=60,
                instrument=0,
                volume=15,
            )

    custom = _CustomNoteSong(n_rows=4)
    assert custom._supports_single_pass_export() is False
    d_custom = custom.to_dict(include_timing=True, include_note_events=True)
    assert len(d_custom["subsongs"][0]["note_events"]) == 1
    assert d_custom["subsongs"][0]["note_events"][0]["note"] == "C-4"

    vt = VT2Song(n_rows=4, speed=3)
    assert vt._supports_single_pass_export() is True
