"""Type-checking and runtime smoke test for pulseroll's public API.

Not a pytest module (the name does not match ``test_*.py``). Checked both with
mypy (reading ``pulseroll/py.typed``) and directly via ``python -I``.
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING, Any

import pulseroll
from pulseroll import (
    A2MArpeggioTable,
    A2MFMOPLData,
    A2MFMRegEntry,
    A2MFMRegTable,
    A2MInstrument,
    A2MSong,
    A2MVibratoTable,
    AHXInstrument,
    AHXSong,
    ArkosArpeggio,
    ArkosAutoSpread,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPSGConfig,
    ArkosPattern,
    ArkosPitchTable,
    ArkosPosition,
    ArkosSampleData,
    ArkosSong,
    ArkosSpecialTrack,
    ArkosSubsong,
    BTMADPCMSample,
    BTMBookmark,
    BTMDrumkitEntry,
    BTMFMEnvelope,
    BTMFMLFO,
    BTMFMOperator,
    BTMInstrument,
    BTMKeySignature,
    BTMProperties,
    BTMRawSection,
    BTMSequence,
    BTMSequenceLoop,
    BTMSubsong,
    BambooTrackerSong,
    Cell,
    CellView,
    CompactReport,
    DEFAULT_MAX_ZIP_CD_BYTES,
    DEFAULT_MAX_ZIP_ENTRIES,
    DICT_SCHEMA_VERSION,
    DMFC64Params,
    DMFFMOperator,
    DMFFMParams,
    DMFGBParams,
    DMFInstrument,
    DMFMacro,
    DMFSample,
    DMFSong,
    DMFSystemInfo,
    DMFWavetable,
    DMF_SYSTEM_GENESIS,
    DiscoveredSubsong,
    Effect,
    EffectInfo,
    EffectView,
    EventKind,
    FMFeature,
    FTM_INST_HOLD,
    FTMBookmark,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FTMSubsong,
    FUR_CHIP_NES,
    FUR_CHIP_SN76489,
    FUR_CHIP_YM2612,
    FUR_INST_FM,
    FUR_INST_NES,
    FUR_MACRO_ARP,
    FUR_MACRO_VOL,
    FUR_MACRO_WS_I8,
    FUR_MACRO_WS_I16,
    FUR_MACRO_WS_I32,
    FUR_MACRO_WS_U8,
    FormatError,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    FurnaceSubsong,
    FurnaceWavetable,
    GBFeature,
    GoatInstrument,
    GoatOrderList,
    GoatOrderStep,
    GoatTableEntry,
    GoatTrackerSong,
    HVLSong,
    IBKBank,
    InstrumentProbeResult,
    LSDJBankInfo,
    LSDJChain,
    LSDJChainStep,
    LSDJInstrument,
    LSDJProjectSlot,
    LSDJSong,
    LSDJSynth,
    LSDJTable,
    LSDJTableStep,
    LSDJWave,
    LegatoMode,
    LintDiagnostic,
    LintLocation,
    LintReport,
    LintSeverity,
    LintTargetInfo,
    NESFeature,
    PROP_ADPCM_SAMPLE,
    PROP_FM_ENVELOPE,
    PROP_SSG_WAVEFORM,
    SampleMapFeature,
    LoopInfo,
    LoopRules,
    NoteEndReason,
    NoteEvent,
    OrderMatrix,
    PListEntry,
    PlaybackRowView,
    PlayedRow,
    ProbeResult,
    PulserollError,
    RADInstrument,
    RADOPLOperator,
    RADRiff,
    RADSong,
    RowView,
    SBIInstrument,
    DEFAULT_SF2_NTSC_HZ,
    DEFAULT_SF2_PAL_HZ,
    DEFAULT_SF2_SEQUENCE_ROWS,
    MAX_SF2_COMMANDS,
    MAX_SF2_INSTRUMENTS,
    MAX_SF2_ORDERLIST_BYTES,
    MAX_SF2_SEQUENCES,
    MAX_SF2_SEQUENCE_EVENTS,
    SF2AuxiliaryData,
    SF2DriverCommon,
    SF2DriverDescriptor,
    SF2Instrument,
    SF2MusicData,
    SF2OrderList,
    SF2OrderStep,
    SF2Song,
    SF2Table,
    SF2TableDefinition,
    SF2_LAYOUT_COLUMN_MAJOR,
    SF2_LAYOUT_ROW_MAJOR,
    SF2_MAGIC,
    SF2_SID_8580,
    SF2_TABLE_COMMANDS,
    SF2_TABLE_GENERIC,
    SF2_TABLE_INSTRUMENTS,
    decode_sf2_effect,
    SampleBuffer,
    Song,
    SongDifference,
    SongView,
    Subsong,
    SubsongView,
    TerminationReason,
    TimingEvent,
    TimingSetup,
    Track,
    TruncatedDataError,
    UGEInstrument,
    UGESong,
    UGESubpatternRow,
    UGEWave,
    UnreachableOrderSpan,
    UnsupportedFormatError,
    VT2Ornament,
    VT2Sample,
    arkos_effect,
    check_driver,
    compact_song,
    concatenate_songs,
    decode_arkos_effect,
    VT2SampleLine,
    VT2Song,
    Wavetable,
    detect_instrument_format,
    detect_instrument_format_from_bytes,
    discover_subsongs,
    export_html_report,
    find_unreachable_orders,
    get_loop_info,
    lint_song,
    list_lint_targets,
    load_instrument,
    load_instrument_from_bytes,
    optimize_song,
    probe_instrument,
    register_lint_target,
    save_song_midi,
    song_to_dict,
    song_to_html,
    song_to_json,
    song_to_midi,
    split_stems,
    probe_instrument_bytes,
)

if TYPE_CHECKING:
    import array  # noqa: F401
    from typing_extensions import assert_type
else:

    def assert_type(value: Any, _type: Any) -> Any:
        return value


def check_package() -> str:
    version = assert_type(pulseroll.__version__, str)
    assert version
    err = assert_type(TruncatedDataError("short read"), TruncatedDataError)
    assert isinstance(err, FormatError)
    assert isinstance(err, PulserollError)
    assert isinstance(err, ValueError)
    unsupported = assert_type(UnsupportedFormatError("unsupported"), UnsupportedFormatError)
    assert isinstance(unsupported, NotImplementedError)
    return version


def check_core_types() -> None:
    fx = assert_type(Effect("F", 6), Effect)
    assert_type(fx.raw(), str)
    cell = assert_type(Cell("C-4", 0, 15, (fx,)), Cell)
    assert_type(cell.get_effect(0), "Effect | None")
    track = assert_type(Track(64), Track)
    assert_type(track.n_rows, int)
    orders = assert_type(OrderMatrix(4), OrderMatrix)
    assert_type(orders[0, 0], int)
    assert_type(orders[0], "tuple[int, ...]")
    sub = assert_type(Subsong(4), Subsong)
    assert_type(sub.n_channels, int)
    pcm = assert_type(pulseroll.floats_to_pcm([0.0, 0.5], 2), "array.array[int]")
    assert_type(pulseroll.pcm_to_floats(pcm), "list[float]")
    assert_type(pulseroll.probe_bytes(b"unknown"), ProbeResult)
    assert_type(pulseroll.detect_format_from_bytes(b"unknown"), "str | None")

    fur = assert_type(FurnaceSong(chips=[FurnaceChip(0x06, 5)]), FurnaceSong)
    fur.set_note(0, 0, 0, "C-4", instrument=0)
    raw = assert_type(fur.to_bytes(), bytes)
    loaded = assert_type(pulseroll.load_song_from_bytes(raw), Song)
    assert_type(loaded.get_duration(), float)
    assert_type(fur.copy(), FurnaceSong)

    ftm = assert_type(FTMSong(), FTMSong)
    ftm.instruments = [assert_type(FTMInstrument(index=0, name="Pulse"), FTMInstrument)]
    ftm.sequences = [assert_type(FTMSequence(index=0, seq_type=0, data=[15]), FTMSequence)]
    ftm.samples = [assert_type(FTMDPCMSample(index=0, name="Kick", raw_payload=b"\xaa"), FTMDPCMSample)]
    ftm.bookmarks = [assert_type(FTMBookmark(name="Start"), FTMBookmark)]
    ftm.set_note(0, 0, 0, "C-4", instrument=0)
    ftm.set_note(0, 1, 0, "D-4", instrument=assert_type(FTM_INST_HOLD, int))
    assert_type(ftm.to_bytes(), bytes)
    assert_type(ftm.copy(), FTMSong)
    assert isinstance(ftm.subsong, FTMSubsong)

    ahx = assert_type(AHXSong(), AHXSong)
    ahx.instruments = [assert_type(AHXInstrument(name="Saw", plist=[PListEntry(note=1, waveform=2)]), AHXInstrument)]
    assert_type(ahx.to_bytes(), bytes)
    hvl = assert_type(HVLSong(n_channels=8), HVLSong)
    assert_type(hvl.to_bytes(), bytes)

    dmf = assert_type(DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=16), DMFSong)
    dmf.instruments = [
        assert_type(DMFInstrument(name="FM", mode=1, fm=DMFFMParams(alg=4)), DMFInstrument),
        assert_type(DMFInstrument(name="PSG", mode=0, vol_macro=DMFMacro(values=[15, 8])), DMFInstrument),
    ]
    dmf.wavetables = [assert_type(DMFWavetable(width=4, max_val=31, data=[0, 10, 20, 31]), DMFWavetable)]
    dmf.samples = [assert_type(DMFSample(name="Kick", depth=16, data=pcm), DMFSample)]
    dmf.set_note(0, 0, 0, "C-4", instrument=0, volume=127, effect="0424")
    assert_type(dmf.to_bytes(), bytes)
    assert_type(dmf.copy(), DMFSong)

    vt2 = assert_type(VT2Song(n_rows=8), VT2Song)
    vt2.ornaments = [assert_type(VT2Ornament(index=1, values=[0, 3, 7]), VT2Ornament)]
    vt2.instruments = [assert_type(VT2Sample(index=1, lines=[VT2SampleLine(tone=True, volume=15)]), VT2Sample)]
    vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="B..3")
    assert_type(vt2.to_bytes(), bytes)
    assert_type(vt2.copy(), VT2Song)

    gt = assert_type(GoatTrackerSong(n_rows=16), GoatTrackerSong)
    gt.instruments = [assert_type(GoatInstrument(name="Lead", ad=0x09, sr=0xA4, wave_ptr=1), GoatInstrument)]
    gt.wave_table = [assert_type(GoatTableEntry(0x41, 0x00), GoatTableEntry), GoatTableEntry(0xFF, 0x00)]
    gt.set_order_list(0, assert_type(GoatOrderList([GoatOrderStep(0, repeat=2, transpose=0)], loop_step=0), GoatOrderList))
    gt.set_note(0, 0, 0, "C-4", instrument=0, effect="F06")
    assert_type(gt.to_bytes(), bytes)
    assert_type(gt.copy(), GoatTrackerSong)

    btm = assert_type(BambooTrackerSong(n_rows=16), BambooTrackerSong)
    btm.instruments = [assert_type(BTMInstrument(index=0, name="FM"), BTMInstrument)]
    btm.properties.fm_envelopes[0] = assert_type(BTMFMEnvelope(index=0), BTMFMEnvelope)
    btm.samples = [assert_type(BTMADPCMSample(index=0, raw_adpcm=b"\x00\x11"), BTMADPCMSample)]
    btm.set_note(0, 0, 0, "C-4", instrument=0, volume=0, effect="0F06")
    assert_type(btm.to_bytes(), bytes)
    assert_type(btm.copy(), BambooTrackerSong)
    assert isinstance(btm.subsong, BTMSubsong)

    rad = assert_type(RADSong(speed=6, bpm=125), RADSong)
    rad.instruments = [assert_type(RADInstrument(index=1, name="Lead", operators=[RADOPLOperator() for _ in range(4)]), RADInstrument)]
    rad.set_riff(0, 1, assert_type(RADRiff(cells={(0, 0): Cell(note="C-4", instrument=0)}), RADRiff))
    rad.set_note(0, 0, 0, "C-4", instrument=0, effect="F06")
    assert_type(rad.to_bytes(), bytes)
    assert_type(rad.copy(), RADSong)

    a2m = assert_type(A2MSong(n_channels=18, n_rows=16, tempo=50, speed=6), A2MSong)
    a2m.instruments = [assert_type(A2MInstrument(name="Lead", fm_data=A2MFMOPLData()), A2MInstrument)]
    a2m.arpeggio_tables[1] = assert_type(A2MArpeggioTable(length=2, data=[0, 4]), A2MArpeggioTable)
    a2m.vibrato_tables[1] = assert_type(A2MVibratoTable(length=2, data=[0, 3]), A2MVibratoTable)
    a2m.set_note(0, 0, 0, "C-4", instrument=0, effect="F06")
    assert_type(a2m.to_bytes(), bytes)
    assert_type(a2m.copy(), A2MSong)

    # Standalone instrument & patch I/O (v1.1.0)
    sbi = assert_type(SBIInstrument(name="Piano", fm_data=A2MFMOPLData()), SBIInstrument)
    sbi_raw = assert_type(sbi.to_bytes(), bytes)
    assert_type(SBIInstrument.from_bytes(sbi_raw, max_decompressed_bytes=65536), SBIInstrument)
    assert_type(detect_instrument_format_from_bytes(sbi_raw, max_decompressed_bytes=65536), str | None)
    assert_type(probe_instrument_bytes(sbi_raw, max_decompressed_bytes=65536), InstrumentProbeResult)
    _loaded_patch = load_instrument_from_bytes(sbi_raw, max_decompressed_bytes=65536)
    assert_type(detect_instrument_format(io.BytesIO(sbi_raw), max_decompressed_bytes=65536), str | None)
    assert_type(probe_instrument(io.BytesIO(sbi_raw), max_decompressed_bytes=65536), InstrumentProbeResult)
    _loaded_patch_s = load_instrument(io.BytesIO(sbi_raw), max_decompressed_bytes=65536)
    assert_type(pulseroll.detect_format(io.BytesIO(raw), max_decompressed_bytes=65536), str | None)
    assert_type(pulseroll.detect_format_from_bytes(raw, max_decompressed_bytes=65536), str | None)
    assert_type(pulseroll.probe_file(io.BytesIO(raw), max_decompressed_bytes=65536), ProbeResult)
    assert_type(pulseroll.probe_bytes(raw, max_decompressed_bytes=65536), ProbeResult)
    assert_type(pulseroll.load_song(io.BytesIO(raw), max_decompressed_bytes=65536), Song)
    assert_type(pulseroll.load_song_from_bytes(raw, max_decompressed_bytes=65536), Song)
    assert_type(FurnaceSong.from_file(io.BytesIO(raw), max_decompressed_bytes=65536), FurnaceSong)
    assert_type(FurnaceSong.from_bytes(raw, max_decompressed_bytes=65536), FurnaceSong)
    bank = assert_type(IBKBank(), IBKBank)
    assert_type(bank[0], SBIInstrument)
    assert_type(IBKBank.from_bytes(bank.to_bytes(), max_decompressed_bytes=65536), IBKBank)
    fur_inst = assert_type(FurnaceInstrument(name="Square"), FurnaceInstrument)
    fur_slot = assert_type(fur.import_instrument(fur_inst), int)
    assert_type(fur.export_instrument(fur_slot), FurnaceInstrument)
    ftm_slot = assert_type(ftm.import_instrument(FTMInstrument(index=0, name="Pulse2")), int)
    assert_type(ftm.export_instrument(ftm_slot), FTMInstrument)
    assert_type(a2m.import_instrument(sbi), int)
    assert_type(a2m.export_instrument(0), A2MInstrument)
    assert_type(rad.import_instrument(sbi), int)
    assert_type(rad.export_instrument(0), RADInstrument)
    assert_type(dmf.export_instrument(0), DMFInstrument)
    assert_type(gt.export_instrument(0), GoatInstrument)
    assert_type(btm.export_instrument(0), BTMInstrument)
    _ = (_loaded_patch, _loaded_patch_s)

    # Full-simulation note-event timeline & loop/subsong analysis (v1.2.0 / v1.2.1)
    lmode: LegatoMode = "split"
    ev_list = assert_type(
        list(fur.iter_note_events(max_loops=2, max_seconds=1.0, start_order=0, legato_mode=lmode)),
        list[NoteEvent],
    )
    if ev_list:
        assert_type(ev_list[0].end_seconds, float)
        assert_type(ev_list[0].end_reason, NoteEndReason)
        assert_type(ev_list[0].is_legato, bool)
    assert_type(list(vt2.iter_note_events(include_second_chip=True)), list[NoteEvent])
    assert_type(fur.get_duration(start_order=0), float)
    assert_type(list(fur.iter_playback_rows(start_order=0)), list[PlaybackRowView])
    linfo = assert_type(get_loop_info(fur, start_order=0, max_steps=10_000), LoopInfo)
    assert_type(linfo.intro_seconds, float)
    assert_type(linfo.termination_reason, TerminationReason)
    unreach = assert_type(find_unreachable_orders(fur, max_steps=10_000), list[UnreachableOrderSpan])
    if unreach:
        assert_type(unreach[0].start_order, int)
        assert_type(unreach[0].orders, tuple[int, ...])
        assert_type(unreach[0].has_notes, bool)
    discovered = assert_type(
        discover_subsongs(fur, 0, include_empty=False, max_steps=10_000),
        list[DiscoveredSubsong],
    )
    assert_type(discovered[0].duration_seconds, float)

    # Structured dict/JSON & Standard MIDI export + CLI (v1.3.0)
    assert_type(DICT_SCHEMA_VERSION, str)
    exported_dict = assert_type(fur.to_dict(include_timing=True, include_note_events=True), dict[str, Any])
    assert_type(song_to_dict(fur, include_tracks=False), dict[str, Any])
    assert_type(fur.to_json(indent=2, sort_keys=True), str)
    assert_type(song_to_json(fur), str)
    midi_bytes = assert_type(fur.to_midi(max_loops=1, include_pitch_bend=True), bytes)
    assert_type(song_to_midi(fur), bytes)
    assert_type(vt2.to_midi(include_second_chip=True), bytes)
    midi_buf = io.BytesIO()
    fur.save_midi(midi_buf)
    save_song_midi(fur, io.BytesIO())
    vt2.save_midi(io.BytesIO(), include_second_chip=False)
    assert exported_dict["schema_version"] == DICT_SCHEMA_VERSION
    assert midi_bytes.startswith(b"MThd")
    assert midi_buf.getvalue() == fur.to_midi()
    from pulseroll.cli import build_parser, main as cli_main

    assert_type(cli_main(["--version"]), int)
    assert build_parser().prog == "pulseroll"

    _ = (
        A2MFMRegEntry,
        A2MFMRegTable,
        BTMBookmark,
        BTMDrumkitEntry,
        BTMFMLFO,
        BTMFMOperator,
        BTMKeySignature,
        BTMProperties,
        BTMRawSection,
        BTMSequence,
        BTMSequenceLoop,
        CellView,
        DMFC64Params,
        DMFFMOperator,
        DMFGBParams,
        DMFSystemInfo,
        EffectInfo,
        EffectView,
        EventKind,
        FMFeature,
        FurnaceInstrument,
        FurnaceSample,
        FurnaceSubsong,
        FurnaceWavetable,
        LoopRules,
        LegatoMode,
        NoteEndReason,
        PlaybackRowView,
        PlayedRow,
        RowView,
        SampleBuffer,
        SongDifference,
        SongView,
        SubsongView,
        TerminationReason,
        TimingEvent,
        TimingSetup,
        Wavetable,
    )


def main() -> None:
    check_package()
    check_core_types()
    lsdj = LSDJSong(name="TYPECHK", tempo=128)
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_cell(0, 0, 0, note="C-4", instrument=0)
    lsdj_bank_info: LSDJBankInfo = lsdj.bank_info()
    lsdj_bytes: bytes = lsdj.to_bytes()
    assert lsdj_bank_info.total_blocks == 191 and len(lsdj_bytes) > 512
    assert isinstance(lsdj.instruments[0], LSDJInstrument)
    assert isinstance(lsdj.synths[0], LSDJSynth)
    assert isinstance(lsdj.wavetables[0], LSDJWave)
    assert isinstance(lsdj.tables[0], LSDJTable)
    assert isinstance(lsdj.tables[0].steps[0], LSDJTableStep)
    assert isinstance(lsdj.chains[0], LSDJChain)
    assert isinstance(lsdj.chains[0].steps[0], LSDJChainStep)
    assert isinstance(lsdj_bank_info.projects[0], LSDJProjectSlot)

    fur_ver = FurnaceSong(n_rows=4, compressed=False)
    b_info: bytes = fur_ver.to_bytes(format_version=232)
    b_inf2: bytes = fur_ver.to_bytes(format_version=245)
    assert b_info[32:36] == b"INFO" and b_inf2[32:36] == b"INF2"

    uge = UGESong(title="TYPECHK")
    uge.set_cell(0, 0, 0, note="C-4", instrument=0)
    uge_bytes: bytes = uge.to_bytes()
    assert len(uge_bytes) > 1024
    assert isinstance(uge.duty_instruments[0], UGEInstrument)
    assert isinstance(uge.duty_instruments[0].subpattern[0], UGESubpatternRow)
    assert isinstance(uge.wavetables[0], UGEWave)

    aks = ArkosSong(title="TYPECHK", psgs=[ArkosPSGConfig.atari_st()])
    aks.instruments.append(
        ArkosInstrument(name="Lead", cells=[ArkosInstrumentCell(volume=15, link="softwareOnly")])
    )
    aks.arpeggios.append(ArkosArpeggio(name="Maj", values=[0, 4, 7]))
    aks.pitch_tables.append(ArkosPitchTable(name="Vib", values=[0, 1, -1]))
    aks.speed_tracks[0] = ArkosSpecialTrack(index=0, cells={0: 6})
    fx = arkos_effect("pitchGlide", 0x240)
    ename, lval = decode_arkos_effect(fx)
    assert ename == "pitchGlide" and lval == 0x240
    aks.set_cell(0, 0, 0, note="C-4", instrument=1, effects=[fx])
    aks_xml: bytes = aks.to_bytes()
    aks_zip: bytes = aks.to_bytes(compressed=True)
    assert b"<formatVersion>3.0</formatVersion>" in aks_xml and aks_zip.startswith(b"PK\x03\x04")
    assert isinstance(aks.subsongs[0], ArkosSubsong)
    assert isinstance(aks.positions[0], ArkosPosition)
    assert isinstance(aks.patterns[0], ArkosPattern)
    _smp = ArkosSampleData(pcm_u8=b"\x80\x80")
    assert _smp.to_sample_buffer().depth == 8
    _spread = ArkosAutoSpread(psg_section="primaryPitch", loop_start_index=0, end_index=1, is_looping=True)
    assert _spread.psg_section == "primaryPitch"

    # v1.6.0 lint & HTML report smoke
    targets_info: tuple[LintTargetInfo, ...] = list_lint_targets()
    assert len(targets_info) >= 12
    lint_rep: LintReport = lint_song(uge, "hugedriver")
    drv_rep: LintReport = check_driver(aks, "arkos_psg")
    assert lint_rep.ok and drv_rep.ok
    _sev: LintSeverity = "warning"
    _loc = LintLocation(subsong=0, order_idx=0, row=0, channel=0)
    _diag = LintDiagnostic(severity=_sev, code="SMOKE1", target="smoke", message="ok", location=_loc)
    assert _diag.code == "SMOKE1"
    assert callable(register_lint_target)
    html_str: str = song_to_html(aks, include_lint="arkos_psg")
    assert html_str.startswith("<!DOCTYPE html>")
    html_buf = io.StringIO()
    export_html_report(uge, html_buf)
    assert html_buf.getvalue().startswith("<!DOCTYPE html>")

    # v1.7.0 optimization, stem splitting & concatenation smoke
    ftm_s = FTMSong(n_rows=8)
    ftm_s.instruments.append(FTMInstrument(index=0, name="Lead"))
    ftm_s.set_note(0, 0, 0, "C-4", instrument=0)
    opt_ftm, opt_rep = optimize_song(ftm_s, deduplicate_instruments=True)
    assert isinstance(opt_rep, CompactReport)
    assert isinstance(opt_ftm, FTMSong)
    assert opt_rep.instruments_deduplicated == 0
    rep_in_place: CompactReport = opt_ftm.compact(deduplicate_instruments=True)
    assert rep_in_place.bytes_after >= 0
    _ = compact_song(opt_ftm, deduplicate_instruments=True)
    stems_map: dict[str, FTMSong] = split_stems(ftm_s, groups={"lead": [0], "bass": [2]})
    assert set(stems_map) == {"lead", "bass"}
    stems_meth: dict[str, FTMSong] = ftm_s.split_stems(by="chip")
    assert len(stems_meth) >= 1
    joined: FTMSong = concatenate_songs([ftm_s, ftm_s], deduplicate_instruments=True)
    assert joined.n_orders >= ftm_s.n_orders * 2

    # v1.7.1 UX QoL smoke
    _c_nes: int = FUR_CHIP_NES
    _c_ym: int = FUR_CHIP_YM2612
    _c_psg: int = FUR_CHIP_SN76489
    assert _c_nes == 0x06 and _c_ym == 0x83 and _c_psg == 0x03
    tr_smoke = Track(16)
    tr_smoke.set_note(0, "C-4", instrument=0, volume=15, effect="F04")
    tr_smoke.set_note(1, "E-4", instrument=0, effects=["0481", Effect("0B", 0)])
    assert tr_smoke.peek_cell(0).note == "C-4" and tr_smoke.peek_cell(1).get_effect(1) == Effect("0B", 0)
    ec: int = lint_rep.error_count
    wc: int = lint_rep.warning_count
    ic: int = lint_rep.info_count
    assert ec == 0 and wc >= 0 and ic >= 0

    # v1.7.3 exports, CompactReport.sequences_removed, LSDJProjectSlot.subsong_index
    assert FUR_INST_FM == 1 and FUR_INST_NES == 34
    assert FUR_MACRO_VOL == 0 and FUR_MACRO_ARP == 1
    assert PROP_FM_ENVELOPE == 0x00 and PROP_SSG_WAVEFORM == 0x30 and PROP_ADPCM_SAMPLE == 0x40
    _sr: int = opt_rep.sequences_removed
    _si: int = lsdj_bank_info.projects[0].subsong_index
    _ = (FurnaceMacro(code=FUR_MACRO_VOL, data=[15]), GBFeature(), NESFeature(), SampleMapFeature())
    assert _sr >= 0 and _si == 0

    # v1.8.0 SID Factory II (.sf2) smoke
    sf2_s = SF2Song(n_channels=3, n_rows=16, tempo_ticks=6)
    sf2_s.set_note(0, 0, 0, "C-4", instrument=0)
    sf2_s.set_effect(0, 0, 0, "C00")
    sf2_bytes: bytes = sf2_s.to_bytes()
    sf2_reloaded: SF2Song = SF2Song.from_bytes(sf2_bytes)
    assert sf2_reloaded.driver_version[0] == 11 and SF2_MAGIC == 0x1337 and SF2_SID_8580 == 1
    _sf2_types = (
        SF2AuxiliaryData,
        SF2DriverCommon,
        SF2DriverDescriptor,
        SF2Instrument,
        SF2MusicData,
        SF2OrderList,
        SF2OrderStep,
        SF2Table,
        SF2TableDefinition,
    )
    assert len(_sf2_types) == 9
    assert sf2_reloaded.get_duration() > 0.0
    assert DEFAULT_SF2_PAL_HZ == 50.0 and DEFAULT_SF2_NTSC_HZ == 60.0 and DEFAULT_SF2_SEQUENCE_ROWS == 32
    assert MAX_SF2_SEQUENCES == 128 and MAX_SF2_INSTRUMENTS == 32 and MAX_SF2_COMMANDS == 64
    assert MAX_SF2_ORDERLIST_BYTES == 256 and MAX_SF2_SEQUENCE_EVENTS == 1024
    assert SF2_TABLE_GENERIC == 0 and SF2_TABLE_INSTRUMENTS == 0x80 and SF2_TABLE_COMMANDS == 0x81
    assert SF2_LAYOUT_ROW_MAJOR == 0 and SF2_LAYOUT_COLUMN_MAJOR == 1
    assert decode_sf2_effect(Effect("C", 0)).code == "C"
    assert lint_song(sf2_reloaded, target="sf2_standard").ok

    # v1.8.4 exports & Song.set_note collision policy smoke
    assert DEFAULT_MAX_ZIP_CD_BYTES == 2 * 1024 * 1024 and DEFAULT_MAX_ZIP_ENTRIES == 1024
    assert FUR_MACRO_WS_U8 == 0x00 and FUR_MACRO_WS_I8 == 0x40 and FUR_MACRO_WS_I16 == 0x80 and FUR_MACRO_WS_I32 == 0xC0
    fur_v184 = FurnaceSong(n_rows=8, tick_hz=62.4)
    fur_v184.subsong.effect_columns[0] = 2
    fur_v184.set_effect(0, 0, 0, "0F06", column=0)
    fur_v184.set_note(0, 0, 0, "C-4", instrument=0, effect="08FF", if_occupied="free_column")
    fur_v184.set_note(0, 1, 0, "E-4", instrument=0, effect="0481", effect_column=1)


if __name__ == "__main__":
    main()
