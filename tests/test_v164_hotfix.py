"""Comprehensive regression tests for v1.6.4 cross-format ground-truth parity (#217–#222)."""

from __future__ import annotations

import pytest

from pulseroll import (
    A2MSong,
    ARKOS_DEFAULT_DIGIDRUM_NOTE,
    ArkosInstrument,
    ArkosSampleData,
    ArkosSong,
    ArkosSpecialTrack,
    BambooTrackerSong,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_NES_FDS,
    DMF_SYSTEM_PCE,
    DMF_SYSTEM_SMS,
    DMFSong,
    Effect,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceChip,
    FurnaceSample,
    FurnaceSong,
    GoatInstrument,
    GoatTrackerSong,
    LSDJInstrument,
    LSDJSong,
    RADSong,
    UGESong,
    VT2Song,
    check_driver,
    lint_song,
    list_lint_targets,
    load_song_from_bytes,
    song_to_html,
)
from pulseroll.formats.famitracker.blocks import EXP_FDS, EXP_MMC5, EXP_VRC6
from pulseroll.lint import _gt2_packed_pattern_bytes
from test_midi import _assert_valid_note_pairing, _parse_smf


# ---------------------------------------------------------------------------
# #217: Arkos ARKOS_DEFAULT_DIGIDRUM_NOTE = 72 (C-6)
# ---------------------------------------------------------------------------


def test_217_arkos_default_digidrum_note_72() -> None:
    assert ARKOS_DEFAULT_DIGIDRUM_NOTE == 72

    # Missing <digiNote> loads as 72 and omits <digiNote> on canonical AT3 save
    aks = ArkosSong(n_rows=16)
    aks.instruments.append(
        ArkosInstrument(
            name="Kick",
            instrument_type="sample",
            sample=ArkosSampleData(pcm_u8=b"\x80" * 64),
        )
    )
    assert aks.instruments[1].sample is not None
    assert aks.instruments[1].sample.digidrum_note == 72
    xml_bytes = aks.to_bytes(compressed=False)
    assert b"<digiNote>" not in xml_bytes
    rt = load_song_from_bytes(xml_bytes, filename="digi.aks")
    assert isinstance(rt, ArkosSong)
    assert rt.instruments[1].sample is not None
    assert rt.instruments[1].sample.digidrum_note == 72

    # Explicit non-default digidrum_note is preserved in XML
    aks.instruments[1].sample.digidrum_note = 60
    xml_custom = aks.to_bytes(compressed=False)
    assert b"<digiNote>60</digiNote>" in xml_custom
    rt_custom = load_song_from_bytes(xml_custom, filename="digi60.aks")
    assert isinstance(rt_custom, ArkosSong)
    assert rt_custom.instruments[1].sample is not None
    assert rt_custom.instruments[1].sample.digidrum_note == 60


# ---------------------------------------------------------------------------
# #218: HTML Report SVG Zoom & bounded #lint-panel
# ---------------------------------------------------------------------------


def test_218_html_report_svg_zoom_and_bounded_lint_panel() -> None:
    ftm = FTMSong(n_rows=16, title="ZoomAndLint")
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0)
    doc = song_to_html(ftm, include_lint="general,famitone2")

    # SVG uses left-aligned preserveAspectRatio and JS scales BOTH width & height on zoom
    assert 'preserveAspectRatio="xMinYMin meet"' in doc
    assert 'svg.setAttribute("height", String(Math.round(svg.viewBox.baseVal.height * z)))' in doc
    assert "applyZoom(imported, activeZoom)" in doc

    # .lint-list has bounded max-height & overflow-y: auto so large lint lists don't blow up page height
    assert ".lint-list {" in doc
    assert "max-height: 420px; overflow-y: auto;" in doc


# ---------------------------------------------------------------------------
# #219: Cross-format hardware sounding-pitch parity
# ---------------------------------------------------------------------------


def test_219_cross_format_hardware_pitch_parity() -> None:
    # 1. SN76489 (+24 st) on Furnace & DMF
    fur_sn = FurnaceSong(chips=[FurnaceChip(chip_id=0x03, channels=4)], n_rows=8)
    fur_sn.set_note(0, 0, 0, "A-4")  # 1747.82 Hz = ISO A6 = MIDI 93
    assert list(fur_sn.iter_note_events())[0].midi_note == 93

    dmf_gen = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=8)
    dmf_gen.set_note(0, 0, 6, "D-2")  # exception.vgm: 293.60 Hz = MIDI 62
    dmf_gen.set_note(0, 1, 6, "G-1")  # exception.vgm: 195.90 Hz = MIDI 55
    assert [e.midi_note for e in dmf_gen.iter_note_events()] == [62, 55]

    dmf_sms = DMFSong(system_id=DMF_SYSTEM_SMS, n_rows=8)
    dmf_sms.set_note(0, 0, 0, "A-4")
    assert list(dmf_sms.iter_note_events())[0].midi_note == 93

    # 2. NES 2A03 Pulse (+12 st) vs Triangle (0 st), VRC6 (+12 st), MMC5 (+12 st), FDS (-12 st)
    ftm = FTMSong(n_rows=8, expansion=EXP_VRC6 | EXP_MMC5 | EXP_FDS)
    ftm.set_note(0, 0, 0, "A-4")   # 2A03 Pulse 1 -> 81
    ftm.set_note(0, 0, 2, "A-4")   # 2A03 Triangle -> 69
    for ch, cid in enumerate(ftm.channel_ids):
        if cid in (5, 7, 8, 19):
            ftm.set_note(0, 0, ch, "A-4")
    by_cid = {ftm.channel_ids[e.channel]: e.midi_note for e in ftm.iter_note_events()}
    assert by_cid[0] == 81   # 2A03 Pulse 1
    assert by_cid[2] == 69   # 2A03 Triangle
    assert by_cid[5] == 81   # VRC6 Pulse 1
    assert by_cid[7] == 81   # VRC6 Saw
    assert by_cid[8] == 81   # MMC5 Pulse 1
    assert by_cid[19] == 57  # FDS (-12 st)

    fur_nes = FurnaceSong(
        chips=[FurnaceChip(0x06, 5), FurnaceChip(0x8A, 1), FurnaceChip(0x05, 6)],
        n_rows=8,
    )
    fur_nes.set_note(0, 0, 0, "A-4")  # NES Pulse 1 -> 81
    fur_nes.set_note(0, 0, 2, "A-4")  # NES Triangle -> 69
    fur_nes.set_note(0, 0, 5, "A-4")  # FDS -> 57
    fur_nes.set_note(0, 0, 6, "A-4")  # PC Engine HuC6280 -> 81
    by_ch = {e.channel: e.midi_note for e in fur_nes.iter_note_events()}
    assert by_ch == {0: 81, 2: 69, 5: 57, 6: 81}

    dmf_pce = DMFSong(system_id=DMF_SYSTEM_PCE, n_rows=8)
    dmf_pce.set_note(0, 0, 0, "A-4")
    assert list(dmf_pce.iter_note_events())[0].midi_note == 81

    dmf_fds = DMFSong(system_id=DMF_SYSTEM_NES_FDS, n_rows=8)
    dmf_fds.set_note(0, 0, 0, "A-4")
    dmf_fds.set_note(0, 0, 2, "A-4")
    dmf_fds.set_note(0, 0, 5, "A-4")
    assert {e.channel: e.midi_note for e in dmf_fds.iter_note_events()} == {0: 81, 2: 69, 5: 57}

    # 3. Game Boy Wave CH3 (-12 st) across all 4 GB formats
    fur_gb = FurnaceSong(chips=[FurnaceChip(0x04, 4)], n_rows=8)
    fur_gb.set_note(0, 0, 0, "A-4")  # Pulse 1 -> 69
    fur_gb.set_note(0, 0, 2, "A-4")  # Wave CH3 -> 57
    assert {e.channel: e.midi_note for e in fur_gb.iter_note_events()} == {0: 69, 2: 57}

    dmf_gb = DMFSong(system_id=DMF_SYSTEM_GB, n_rows=8)
    dmf_gb.set_note(0, 0, 0, "A-4")
    dmf_gb.set_note(0, 0, 2, "A-4")
    assert {e.channel: e.midi_note for e in dmf_gb.iter_note_events()} == {0: 69, 2: 57}

    uge = UGESong(title="GBWave")
    uge.set_cell(0, 0, 0, note="A-5", instrument=0)  # Pulse 1 -> 69
    uge.set_cell(0, 0, 2, note="A-5", instrument=0)  # Wave CH3 -> 57
    assert {e.channel: e.midi_note for e in uge.iter_note_events()} == {0: 69, 2: 57}

    lsdj = LSDJSong(name="WAVEFFT")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_song_chain(0, 2, 1)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_chain_step(1, 0, 1)
    lsdj.instruments[0] = LSDJInstrument(name="PU", instrument_type="pulse")
    lsdj.instruments[1] = LSDJInstrument(name="WV", instrument_type="wave")
    lsdj.set_cell(0, 0, 0, note="A-5", instrument=0)  # PU1 A-5 = 439.92 Hz -> MIDI 69
    lsdj.set_cell(0, 0, 2, note="A-5", instrument=1)  # WAV A-5 = 219.87 Hz -> MIDI 57
    lsdj.set_cell(0, 1, 2, note="C-5", instrument=1)  # WAV C-5 = 130.71 Hz -> MIDI 48
    lsdj_evs = [(e.channel, e.note, e.midi_note) for e in lsdj.iter_note_events()]
    assert lsdj_evs == [(0, "A-5", 69), (2, "A-5", 57), (2, "C-5", 48)]

    # 4. AdLib Tracker II (-12 st on every note: C-1=12, C-5=60, A-5=69)
    a2m = A2MSong(n_rows=8)
    a2m.set_note(0, 0, 0, "C-1")
    a2m.set_note(0, 1, 0, "C-5")
    a2m.set_note(0, 2, 0, "A-5")
    assert [e.midi_note for e in a2m.iter_note_events()] == [12, 60, 69]

    # 5. VT2 ChipFreq and NoteTable (ASM=2 @ 1.75MHz -> A-4=69; @ 894,887 Hz -> 57; Sound Tracker=1 -> 67)
    vt_asm = VT2Song(n_rows=8, note_table=2, chip_freq=1_750_000)
    vt_asm.set_note(0, 0, 0, "A-4", instrument=0)
    assert list(vt_asm.iter_note_events())[0].midi_note == 69

    vt_low = VT2Song(n_rows=8, note_table=2, chip_freq=894_887)
    vt_low.set_note(0, 0, 0, "A-4", instrument=0)
    assert list(vt_low.iter_note_events())[0].midi_note == 57

    vt_st = VT2Song(n_rows=8, note_table=1, chip_freq=1_750_000)
    vt_st.set_note(0, 0, 0, "A-4", instrument=0)
    assert list(vt_st.iter_note_events())[0].midi_note == 67


# ---------------------------------------------------------------------------
# #220: SMF trailing silence, GT2 ad==2, LSDJ Pxx, FTM Noise, Arkos digidrums, gm_percussion
# ---------------------------------------------------------------------------


def test_220_midi_trailing_silence_noise_digidrums_and_gm_percussion() -> None:
    # 1. Trailing silence preserved in Track 0 EOT (even on silent/short-note songs)
    rad = RADSong()
    rad.set_effect(0, 3, 0, Effect("D", 0))  # 4 rows @ 6 ticks / 50 Hz = 0.48s, NO notes!
    dur_rad = rad.get_duration()
    smf_rad = _parse_smf(rad.to_midi(bpm=120.0, ticks_per_beat=480))
    # Track 0 EOT tick corresponds to dur_rad (0.48s @ 120 BPM * 480 PPQ = 461 ticks)
    assert smf_rad.tracks[0].end_tick == pytest.approx(round(dur_rad * 960.0), abs=1)

    ftm_tail = FTMSong(n_rows=16, speed=6, tempo=150)
    ftm_tail.set_note(0, 0, 0, "C-4")
    ftm_tail.set_note(0, 2, 0, "cut")  # ends at row 2, trailing silence rows 2..15!
    dur_ftm = ftm_tail.get_duration()
    smf_tail = _parse_smf(ftm_tail.to_midi(bpm=120.0, ticks_per_beat=480))
    assert smf_tail.tracks[0].end_tick == pytest.approx(round(dur_ftm * 960.0), abs=1)
    assert smf_tail.tracks[0].end_tick > smf_tail.tracks[1].end_tick

    # 2. FTM 2A03 Noise notes ('0-#'..'F-#') are preserved in iter_note_events() & to_midi()
    ftm_n = FTMSong(n_rows=8)
    ftm_n.set_note(0, 0, 0, "C-4")
    ftm_n.set_note(0, 0, 3, "0-#")
    ftm_n.set_note(0, 2, 3, "F-#")
    noise_evs = [e for e in ftm_n.iter_note_events() if e.channel == 3]
    assert [(e.note, e.midi_note) for e in noise_evs] == [("0-#", 36), ("F-#", 51)]

    # gm_percussion=True routes Noise track to GM Channel 10 (0-based 9); default False skips ch 9
    smf_def = _parse_smf(ftm_n.to_midi(gm_percussion=False))
    _assert_valid_note_pairing(smf_def)
    assert all(e.channel != 9 for t in smf_def.tracks[1:] for e in t.events if e.channel is not None)

    smf_gm = _parse_smf(ftm_n.to_midi(gm_percussion=True))
    noise_trk = smf_gm.tracks[2]
    assert any(e.kind == "note_on" and e.channel == 9 for e in noise_trk.events)
    assert not any(e.kind == "program" for e in noise_trk.events)

    # BTM Rhythm channels route to GM ch 9 when gm_percussion=True
    btm = BambooTrackerSong(n_rows=4)
    btm.set_note(0, 0, 0, "C-4")
    btm.set_note(0, 0, 9, "C-4")  # Rhythm BD channel
    smf_btm = _parse_smf(btm.to_midi(gm_percussion=True))
    assert any(e.kind == "note_on" and e.channel == 9 for e in smf_btm.tracks[2].events)

    # 3. Arkos event_tracks digidrums emitted in iter_note_events() & to_midi()
    aks = ArkosSong(n_rows=8)
    aks.instruments.append(
        ArkosInstrument(name="Kick", instrument_type="sample", sample=ArkosSampleData(pcm_u8=b"\x80" * 32))
    )
    aks.subsongs[0].event_tracks[0] = ArkosSpecialTrack(index=0, cells={0: 1, 4: 1})
    aks.set_note(0, 0, 0, "C-5", instrument=1)
    digi_evs = [e for e in aks.iter_note_events() if e.chip == "Digidrum"]
    assert len(digi_evs) == 2
    assert all(e.midi_note == 72 and e.instrument == 1 and e.channel == 3 for e in digi_evs)
    smf_aks = _parse_smf(aks.to_midi(gm_percussion=True))
    assert smf_aks.tracks[-1].name == "Digidrum"
    assert any(e.kind == "note_on" and e.channel == 9 for e in smf_aks.tracks[-1].events)


# ---------------------------------------------------------------------------
# #221: VT2 canonical [Ornament1..15]/[Sample1..31] & [Info] CRLF
# ---------------------------------------------------------------------------


def test_221_vt2_canonical_sections_and_info_crlf() -> None:
    vt2 = VT2Song(n_rows=4, title="FreshVT2")
    vt2.show_info = True
    vt2.info = "Line A\nLine B\nLine C"
    raw = vt2.to_bytes()
    text = raw.decode("utf-8")

    # All [Ornament1..15] and [Sample1..31] sections emitted for VT2 & Arkos Tracker 3 compatibility
    for i in range(1, 16):
        assert f"[Ornament{i}]\r\n" in text
    for i in range(1, 32):
        assert f"[Sample{i}]\r\n" in text

    # Zero bare LF anywhere in the serialized file, including inside [Info]...[/Info]
    assert "\n" not in text.replace("\r\n", "")
    assert "[Info]\r\nLine A\r\nLine B\r\nLine C\r\n[/Info]\r\n" in text

    rt = load_song_from_bytes(raw, filename="fresh.vt2")
    assert isinstance(rt, VT2Song)
    assert rt.info == "Line A\nLine B\nLine C"
    assert rt.to_bytes() == raw


# ---------------------------------------------------------------------------
# #222: Linter compiler boundary polish
# ---------------------------------------------------------------------------


def test_222_linter_compiler_boundary_polish() -> None:
    # 1. ggsound GGS006: unattached arpeggio is 1B (vol(245) = 256B OK; vol(244, loop=0) = 256B OK)
    s_arp = FTMSong(n_rows=16)
    s_arp.sequences.append(FTMSequence(index=0, seq_type=0, data=[15] * 245, loop=-1))
    s_arp.instruments.append(
        FTMInstrument(index=0, name="Fit245", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    assert check_driver(s_arp, "ggsound").ok is True

    # 2. ggsound seq_by_key respects seq.chip (N163 seq 0 must NOT overwrite 2A03 seq 0) & skips non-2A03 insts
    s_chip = FTMSong(n_rows=16)
    s_chip.sequences.append(FTMSequence(index=0, seq_type=0, chip="2a03", data=[15, 10]))
    s_chip.sequences.append(FTMSequence(index=0, seq_type=0, chip="n163", data=[15] * 250))
    s_chip.instruments.append(
        FTMInstrument(index=0, name="Pulse", inst_type=1, sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    s_chip.instruments.append(FTMInstrument(index=1, name="N163Inst", inst_type=5))
    assert not any(d.code == "GGS006" for d in check_driver(s_chip, "ggsound").errors)

    # 3. gt2_standard: exact 256-byte packed pattern fits (endmark omitted at 256 per greloc.c:1875-1879)
    gt256 = GoatTrackerSong(n_rows=128)
    gt256.instruments = [GoatInstrument(name="I0"), GoatInstrument(name="I1")]
    for r in range(128):
        gt256.set_cell(0, r, 0, note="C-4", instrument=r % 2)
    # 128 rows * (1 inst + 1 note) = 256 bytes (no_effects=True -> no FX bytes)
    assert _gt2_packed_pattern_bytes(gt256.subsongs[0].tracks[0][0], no_effects=True) == 256
    assert check_driver(gt256, "gt2_standard").ok is True

    # 4. gt2_standard: instrument 0 is ALWAYS traced by gt2reloc (instrused[1] = 1)
    gt_i0 = GoatTrackerSong(n_rows=8)
    gt_i0.instruments = [GoatInstrument(name="UnusedInst0", wave_ptr=250)]
    rep_i0 = check_driver(gt_i0, "gt2_standard")
    assert rep_i0.ok is False and any(d.code == "GT2005" for d in rep_i0.errors)

    # 5. gt2_standard: unused pattern > 256B does NOT error (warning only)
    gt_up = GoatTrackerSong(n_rows=100)
    gt_up.instruments = [GoatInstrument(name="I0"), GoatInstrument(name="I1")]
    from pulseroll import Cell, Track
    unused_tr = Track(100)
    for r in range(100):
        unused_tr.set_cell(r, Cell(note="C-4", instrument=r % 2, effects=(Effect("5", (r % 255) + 1),)))
    gt_up.subsongs[0].tracks[0][5] = unused_tr
    rep_up = check_driver(gt_up, "gt2_standard")
    assert rep_up.ok is True
    assert any(d.code == "GT2004" for d in rep_up.warnings)

    # 6. gt2_standard: active pattern 8xx/9xx/Axx table-pointer overflow aborts gt2reloc -> error
    gt_fx = GoatTrackerSong(n_rows=8)
    gt_fx.set_cell(0, 0, 0, note="C-4", effects=[Effect("8", 250)])
    rep_fx = check_driver(gt_fx, "gt2_standard")
    assert rep_fx.ok is False and any(d.code == "GT2005" for d in rep_fx.errors)

    # 7. nes_hardware description reflects Pulse/Triangle A-0 floor
    nes_info = next(t for t in list_lint_targets() if t.name == "nes_hardware")
    assert "Pulse/Triangle A-0 floor" in nes_info.description

    # 8. Furnace ZX Beeper (0x9F) pattern 17xx marks referenced sample as used (no false GEN004)
    fur_zx = FurnaceSong(chips=[FurnaceChip(chip_id=0x9F, channels=6)], n_rows=8)
    fur_zx.samples.append(FurnaceSample(name="Beep0", raw_payload=b"\x00" * 16))
    fur_zx.set_cell(0, 0, 0, note="C-4", effects=[Effect("17", 0)])
    assert not any(d.code == "GEN004" for d in lint_song(fur_zx, "general").infos)
