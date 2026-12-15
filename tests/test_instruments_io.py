"""Tests for standalone chip instrument & patch file I/O (.fui, .fti, .dmp, .bti, .ins, .a2i, .sbi, .ibk)."""

from __future__ import annotations

import gzip
import io
import struct
from pathlib import Path

import pytest

from pulseroll import (
    BTM_INST_ADPCM,
    BTM_INST_DRUMKIT,
    BTM_INST_FM,
    BTM_INST_SSG,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_NES,
    INST_2A03,
    INST_FDS,
    INST_N163,
    INST_S5B,
    INST_VRC6,
    INST_VRC7,
    A2MFMOPLData,
    A2MInstrument,
    A2MSong,
    BambooTrackerSong,
    BTMADPCMSample,
    BTMDrumkitEntry,
    BTMFMEnvelope,
    BTMFMLFO,
    BTMFMOperator,
    BTMInstrument,
    BTMProperties,
    BTMSequence,
    BTMSequenceLoop,
    C64Feature,
    DMFC64Params,
    DMFFMOperator,
    DMFFMParams,
    DMFGBParams,
    DMFInstrument,
    DMFMacro,
    DMFSong,
    FMFeature,
    FMOperator,
    FormatError,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSong,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    IBKBank,
    RADInstrument,
    RADSong,
    RawBlock,
    RawFeatureBlock,
    SBIInstrument,
    TruncatedDataError,
    detect_instrument_format,
    detect_instrument_format_from_bytes,
    load_instrument,
    load_instrument_from_bytes,
    load_song_from_bytes,
    probe_instrument,
    probe_instrument_bytes,
)
from pulseroll.formats.a2m.patch import A2I_MAGIC, compute_a2i_crc16
from pulseroll.formats.bambootracker.instruments import (
    PROP_ADPCM_ENVELOPE,
    PROP_FM_ARPEGGIO,
    PROP_FM_OPSEQ_START,
    PROP_FM_PAN,
    PROP_FM_PITCH,
    PROP_SSG_ENVELOPE,
    PROP_SSG_WAVEFORM,
)


def test_fui_modern_and_legacy_roundtrip_and_song_integration(tmp_path: Path) -> None:
    inst = FurnaceInstrument(
        name="FM Brass",
        type=1,
        format_version=245,
        fm=FMFeature(
            alg=4,
            fb=5,
            fms=2,
            ams=1,
            operators=[
                FMOperator(enabled=True, dt=3, mult=1, tl=22, ar=28, dr=8, sl=3, rr=6),
                FMOperator(enabled=True, dt=5, mult=2, tl=10, ar=31, dr=6, sl=2, rr=8),
                FMOperator(enabled=True, dt=1, mult=1, tl=18, ar=25, dr=10, sl=4, rr=5),
                FMOperator(enabled=True, dt=0, mult=1, tl=0, ar=31, dr=4, sl=1, rr=7),
            ],
        ),
        macros=[FurnaceMacro(code=0, loop=1, data=[15, 12, 10, 8])],
        op_macros={0: [FurnaceMacro(code=6, data=[20, 18, 16])]},
        c64=C64Feature(flags1=0x21, attack=1, decay=6, sustain=10, release=4, duty=1024),
        raw_features=[RawFeatureBlock(code=b"ZZ", raw=RawBlock.capture(b"ZZ", b"\x01\x02\x03", expected_len=3))],
    )

    path = tmp_path / "brass.fui"
    inst.save(path)
    raw = path.read_bytes()
    assert raw.startswith(b"FINS")

    assert detect_instrument_format(path) == "fui"
    pr = probe_instrument(path)
    assert pr.supported is True
    assert pr.detected_format == "fui"
    assert pr.metadata["name"] == "FM Brass"
    assert pr.metadata["variant"] == "fins"

    loaded = load_instrument(path)
    assert isinstance(loaded, FurnaceInstrument)
    assert loaded == inst
    assert loaded.to_bytes() == raw

    # Edit & re-save
    loaded.name = "FM Lead"
    assert loaded.fm is not None
    loaded.fm.fb = 7
    edited = FurnaceInstrument.from_bytes(loaded.to_bytes())
    assert edited.name == "FM Lead"
    assert edited.fm is not None and edited.fm.fb == 7

    # Song export / import
    song = FurnaceSong(n_rows=8)
    slot = song.import_instrument(edited)
    assert slot == 0
    exported = song.export_instrument(0)
    assert exported == edited
    assert exported is not song.instruments[0]

    # Legacy -Furnace instr.- container round-trip
    legacy_payload = struct.pack("<HBB", 99, 1, 0) + b"OldFM\x00" + b"\x11\x22\x33\x44"
    legacy_fui = (
        b"-Furnace instr.-"
        + struct.pack("<HHIHHI", 99, 0, 32, 0, 0, 0)
        + b"INST"
        + struct.pack("<I", len(legacy_payload))
        + legacy_payload
    )
    pr_leg = probe_instrument_bytes(legacy_fui)
    assert pr_leg.supported is True
    assert pr_leg.metadata["variant"] == "legacy"
    leg_inst = load_instrument_from_bytes(legacy_fui)
    assert isinstance(leg_inst, FurnaceInstrument)
    assert leg_inst.name == "OldFM"
    assert leg_inst.to_bytes() == legacy_fui


def test_fti_all_chips_roundtrip_and_song_integration(tmp_path: Path) -> None:
    # 2A03 with sequences + DPCM keymap + embedded DPCM sample
    dpcm = FTMDPCMSample(index=2, name="kick", raw_payload=b"\x55\xAA\x33\xCC" * 4)
    inst_2a03 = FTMInstrument(
        name="NES Drum",
        inst_type=INST_2A03,
        sequences=[(True, 0), (True, 0), (False, 0), (False, 0), (True, 0)],
        dpcm_keymap={36: (3, 0x8F, 64)},
        embedded_sequences={
            0: FTMSequence(index=0, seq_type=0, chip="2a03", loop=1, release=2, data=[15, 12, 8, 4]),
            1: FTMSequence(index=0, seq_type=1, chip="2a03", setting=1, data=[0, 4, 7]),
            4: FTMSequence(index=0, seq_type=4, chip="2a03", data=[2, 1]),
        },
        embedded_samples=[dpcm],
    )
    raw_2a03 = inst_2a03.to_bytes()
    assert raw_2a03.startswith(b"FTI2.4")
    pr = probe_instrument_bytes(raw_2a03)
    assert pr.supported is True and pr.detected_format == "fti" and pr.metadata["chip"] == "2a03"
    loaded_2a03 = load_instrument_from_bytes(raw_2a03)
    assert isinstance(loaded_2a03, FTMInstrument)
    assert loaded_2a03.name == "NES Drum"
    assert loaded_2a03.dpcm_keymap == {36: (3, 0x8F, 64)}
    assert len(loaded_2a03.embedded_samples) == 1
    assert loaded_2a03.embedded_samples[0].encoded_dpcm_bytes() == dpcm.encoded_dpcm_bytes()
    assert loaded_2a03.to_bytes() == raw_2a03

    # Import into FTMSong -> sequences & DPCM sample get wired into song pools -> re-export
    ftm = FTMSong(n_rows=8)
    slot = ftm.import_instrument(loaded_2a03)
    assert slot == 0
    assert len(ftm.sequences) == 3
    assert len(ftm.samples) == 1
    re_exported = ftm.export_instrument(slot)
    assert re_exported.embedded_sequences[0].data == [15, 12, 8, 4]
    assert len(re_exported.embedded_samples) == 1
    assert re_exported.embedded_samples[0].encoded_dpcm_bytes() == dpcm.encoded_dpcm_bytes()

    # VRC6, VRC7, FDS, N163, S5B round-trips
    other_chips = [
        FTMInstrument(
            name="VRC6 Saw",
            inst_type=INST_VRC6,
            sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)],
            embedded_sequences={0: FTMSequence(index=0, seq_type=0, chip="vrc6", data=[31, 20, 10])},
        ),
        FTMInstrument(name="VRC7 Bell", inst_type=INST_VRC7, vrc7_patch=0, vrc7_regs=b"\x21\x22\x10\x05\xF1\xF2\x23\x24"),
        FTMInstrument(
            name="FDS Pad",
            inst_type=INST_FDS,
            fds_wave=[i % 64 for i in range(64)],
            fds_mod_table=[i % 8 for i in range(32)],
            fds_mod_rate=120,
            fds_mod_depth=16,
            fds_mod_delay=4,
            fds_sequences=[
                FTMSequence(index=0, seq_type=0, chip="fds", data=[31, 24, 16]),
                FTMSequence(index=0, seq_type=1, chip="fds", data=[0, 12]),
                FTMSequence(index=0, seq_type=2, chip="fds", data=[-2, 2]),
            ],
        ),
        FTMInstrument(
            name="N163 Wave",
            inst_type=INST_N163,
            n163_wave_size=16,
            n163_wave_pos=32,
            n163_waves=[[i for i in range(16)], [15 - i for i in range(16)]],
        ),
        FTMInstrument(
            name="S5B Lead",
            inst_type=INST_S5B,
            sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)],
            embedded_sequences={0: FTMSequence(index=0, seq_type=0, chip="s5b", data=[15, 14, 13])},
        ),
    ]
    for chip_inst in other_chips:
        p = tmp_path / f"{chip_inst.name.replace(' ', '_')}.fti"
        chip_inst.save(p)
        reloaded = load_instrument(p)
        assert isinstance(reloaded, FTMInstrument)
        assert reloaded.inst_type == chip_inst.inst_type
        assert reloaded.to_bytes() == chip_inst.to_bytes()


def test_dmp_fm_std_c64_gb_roundtrip_and_song_integration(tmp_path: Path) -> None:
    fm_inst = DMFInstrument(
        name="MD Bass",
        mode=1,
        fm=DMFFMParams(
            alg=2,
            fb=6,
            fms=1,
            ams=2,
            operators=[
                DMFFMOperator(mult=1, tl=25, ar=31, dr=12, sl=3, rr=8, am=0, rs=1, dt=3, dt2=0, d2r=4, ssg_eg=0),
                DMFFMOperator(mult=2, tl=18, ar=28, dr=8, sl=2, rr=7, am=1, rs=0, dt=5, dt2=1, d2r=2, ssg_eg=0),
                DMFFMOperator(mult=1, tl=30, ar=31, dr=10, sl=4, rr=6, am=0, rs=2, dt=1, dt2=0, d2r=0, ssg_eg=0),
                DMFFMOperator(mult=1, tl=0, ar=31, dr=6, sl=1, rr=9, am=0, rs=0, dt=0, dt2=0, d2r=1, ssg_eg=0),
            ],
        ),
        dmp_system=DMF_SYSTEM_GENESIS,
    )
    fm_bytes = fm_inst.to_bytes()
    assert len(fm_bytes) == 51
    assert detect_instrument_format_from_bytes(fm_bytes) == "dmp"
    pr = probe_instrument_bytes(fm_bytes)
    assert pr.supported is True and pr.metadata["mode"] == "fm" and pr.metadata["system"] == "Genesis"
    reloaded_fm = load_instrument_from_bytes(fm_bytes)
    assert isinstance(reloaded_fm, DMFInstrument)
    assert reloaded_fm.fm == fm_inst.fm
    assert reloaded_fm.to_bytes() == fm_bytes

    # C64 STD preset
    c64_inst = DMFInstrument(
        mode=0,
        vol_macro=DMFMacro(values=[15, 10, 5], loop=255),
        arp_macro=DMFMacro(values=[12, 16, 19], loop=0, mode=0),
        c64=DMFC64Params(pulse_on=True, saw_on=False, attack=1, decay=8, sustain=12, release=5, duty=40, lp=True),
        dmp_system=DMF_SYSTEM_C64_8580,
    )
    c64_path = tmp_path / "sid.dmp"
    c64_inst.save(c64_path)
    loaded_c64 = load_instrument(c64_path)
    assert isinstance(loaded_c64, DMFInstrument)
    assert loaded_c64.c64 == c64_inst.c64
    assert loaded_c64.to_bytes() == c64_path.read_bytes()

    # GB STD preset
    gb_inst = DMFInstrument(
        mode=0,
        arp_macro=DMFMacro(values=[12, 24], loop=0, mode=1),
        gb=DMFGBParams(env_vol=15, env_dir=0, env_len=3, sound_len=64),
        dmp_system=DMF_SYSTEM_GB,
    )
    gb_re = DMFInstrument.from_bytes(gb_inst.to_bytes(system=DMF_SYSTEM_GB))
    assert gb_re.gb == gb_inst.gb
    assert gb_re.to_bytes() == gb_inst.to_bytes()

    # Song export / import
    dmf_song = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8)
    slot = dmf_song.import_instrument(DMFInstrument(name="NES Sq", mode=0, vol_macro=DMFMacro(values=[15, 12, 8])))
    assert slot == 0
    exported = dmf_song.export_instrument(0)
    assert exported.dmp_system == DMF_SYSTEM_NES
    assert load_instrument_from_bytes(exported.to_bytes(), filename="nes.dmp").vol_macro.values == [15, 12, 8]


def test_bti_all_types_roundtrip_and_song_integration(tmp_path: Path) -> None:
    # FM instrument with envelope, LFO, opseq, arp, pitch, pan
    fm_props = BTMProperties(
        fm_envelopes={
            0: BTMFMEnvelope(
                index=0,
                al=4,
                fb=5,
                operators=[
                    BTMFMOperator(enabled=True, ar=31, dr=10, sr=2, rr=7, sl=3, tl=20, ks=1, ml=2, dt=3, ssg_eg=2),
                    BTMFMOperator(enabled=True, ar=28, dr=8, sr=1, rr=6, sl=2, tl=0, ks=0, ml=1, dt=0, ssg_eg=-1),
                    BTMFMOperator(enabled=True, ar=25, dr=12, sr=0, rr=5, sl=4, tl=15, ks=2, ml=1, dt=5, ssg_eg=-1),
                    BTMFMOperator(enabled=True, ar=31, dr=6, sr=0, rr=8, sl=1, tl=0, ks=0, ml=1, dt=0, ssg_eg=-1),
                ],
            )
        },
        fm_lfos={0: BTMFMLFO(index=0, freq=3, pms=2, ams=1, am=(False, True, False, True), count=4)},
        sequences={
            (PROP_FM_OPSEQ_START, 0): BTMSequence(prop_id=PROP_FM_OPSEQ_START, index=0, data=[4, 5, 4]),
            (PROP_FM_ARPEGGIO, 0): BTMSequence(
                prop_id=PROP_FM_ARPEGGIO, index=0, data=[48, 52, 55], loops=[BTMSequenceLoop(0, 2, 0)], seq_type=0
            ),
            (PROP_FM_PITCH, 0): BTMSequence(prop_id=PROP_FM_PITCH, index=0, data=[127, 129], seq_type=2),
            (PROP_FM_PAN, 0): BTMSequence(prop_id=PROP_FM_PAN, index=0, data=[3, 1, 2]),
        },
    )
    fm_inst = BTMInstrument(
        name="OPNA Brass",
        inst_type=BTM_INST_FM,
        env_idx=0,
        lfo_enabled=True,
        lfo_idx=0,
        opseq_enabled=[True] + [False] * 37,
        arp_enabled=[True, False, False, False, False],
        pitch_enabled=[True, False, False, False, False],
        pan_enabled=True,
        embedded_properties=fm_props,
    )
    fm_path = tmp_path / "opna.bti"
    fm_inst.save(fm_path)
    assert detect_instrument_format(fm_path) == "bti"
    pr = probe_instrument(fm_path)
    assert pr.supported is True and pr.metadata["type_name"] == "FM"

    loaded_fm = load_instrument(fm_path)
    assert isinstance(loaded_fm, BTMInstrument)
    assert loaded_fm.name == "OPNA Brass"
    assert loaded_fm.embedded_properties is not None
    assert loaded_fm.embedded_properties.fm_envelopes[0].al == 4
    assert loaded_fm.embedded_properties.fm_lfos[0].freq == 3
    assert loaded_fm.to_bytes() == fm_path.read_bytes()

    # SSG, ADPCM, and Drumkit BTI round-trips + BambooTrackerSong import/export
    ssg_inst = BTMInstrument(
        name="SSG Bell",
        inst_type=BTM_INST_SSG,
        ssg_wave_enabled=True,
        ssg_env_enabled=True,
        embedded_properties=BTMProperties(
            sequences={
                (PROP_SSG_WAVEFORM, 0): BTMSequence(prop_id=PROP_SSG_WAVEFORM, index=0, data=[0, 1], subdata=[-1, -1]),
                (PROP_SSG_ENVELOPE, 0): BTMSequence(prop_id=PROP_SSG_ENVELOPE, index=0, data=[15, 10, 5], subdata=[-1, -1, -1]),
            }
        ),
    )
    adpcm_smp = BTMADPCMSample(index=0, root_key=60, root_delta_n=0x49BA, repeat=True, repeat_begin=0, repeat_end=1, raw_adpcm=b"\x12\x34" * 32)
    adpcm_inst = BTMInstrument(
        name="Snare",
        inst_type=BTM_INST_ADPCM,
        adpcm_env_enabled=True,
        embedded_properties=BTMProperties(
            sequences={(PROP_ADPCM_ENVELOPE, 0): BTMSequence(prop_id=PROP_ADPCM_ENVELOPE, index=0, data=[255, 128])}
        ),
        embedded_samples=[adpcm_smp],
    )
    kit_inst = BTMInstrument(
        name="Drumkit",
        inst_type=BTM_INST_DRUMKIT,
        drumkit=[BTMDrumkitEntry(key=36, sample_idx=0, pitch=0, pan=3), BTMDrumkitEntry(key=38, sample_idx=1, pitch=2, pan=1)],
        embedded_samples=[
            BTMADPCMSample(index=0, raw_adpcm=b"\x11" * 32),
            BTMADPCMSample(index=1, raw_adpcm=b"\x22" * 32),
        ],
    )

    btm_song = BambooTrackerSong(n_rows=8)
    for bti in (loaded_fm, ssg_inst, adpcm_inst, kit_inst):
        raw_b = bti.to_bytes()
        reloaded = load_instrument_from_bytes(raw_b)
        assert isinstance(reloaded, BTMInstrument)
        assert reloaded.to_bytes() == raw_b

        slot = btm_song.import_instrument(reloaded)
        re_exported = btm_song.export_instrument(slot)
        assert re_exported.to_bytes() == raw_b


def test_goattracker_ins_roundtrip_legacy_and_relocation(tmp_path: Path) -> None:
    inst = GoatInstrument(
        name="SID Acid",
        ad=0x09,
        sr=0xA4,
        vib_delay=3,
        gate_timer=0x02,
        first_wave=0x09,
        wave_table=[GoatTableEntry(0x41, 0x00), GoatTableEntry(0x41, 0x0C), GoatTableEntry(0xFF, 0x01)],
        pulse_table=[GoatTableEntry(0x88, 0x00), GoatTableEntry(0x10, 0x20), GoatTableEntry(0xFF, 0x02)],
        filter_table=[GoatTableEntry(0x90, 0xF1), GoatTableEntry(0xFF, 0x00)],
        speed_table=[GoatTableEntry(0x04, 0x20)],
    )
    p = tmp_path / "acid.ins"
    inst.save(p)
    assert p.read_bytes().startswith(b"GTI5")
    assert detect_instrument_format(p) == "ins"
    pr = probe_instrument(p)
    assert pr.supported is True and pr.metadata["wave_rows"] == 3

    loaded = load_instrument(p)
    assert isinstance(loaded, GoatInstrument)
    assert loaded.name == "SID Acid"
    assert loaded.wave_table == inst.wave_table
    assert loaded.to_bytes() == p.read_bytes()

    # Import into GoatTrackerSong that already has existing table rows -> verifies jump relocation!
    gt_song = GoatTrackerSong()
    gt_song.wave_table = [GoatTableEntry(0x11, 0x00), GoatTableEntry(0xFF, 0x00)]
    gt_song.pulse_table = [GoatTableEntry(0x84, 0x00), GoatTableEntry(0xFF, 0x00)]
    slot = gt_song.import_instrument(loaded)
    assert gt_song.instruments[slot].wave_ptr == 3  # appended after 2 existing rows
    assert gt_song.wave_table[4] == GoatTableEntry(0xFF, 0x03)  # jump 1 relocated to 3!
    assert gt_song.pulse_table[4] == GoatTableEntry(0xFF, 0x04)  # jump 2 relocated to 4!

    # Export back from song -> jumps normalize back to 1-based local slice coordinates!
    re_exp = gt_song.export_instrument(slot)
    assert re_exp.wave_table == inst.wave_table
    assert re_exp.pulse_table == inst.pulse_table
    assert re_exp.to_bytes() == p.read_bytes()

    # Legacy GTI2 parsing
    gti2 = (
        b"GTI2"
        + bytes([0x12, 0xF3, 1, 0, 0, 2, 0x34, 0x02, 0x89])
        + b"LegacyGT2\x00\x00\x00\x00\x00\x00\x00"
        + bytes([1, 0x21, 0x00, 0, 0])
    )
    leg2 = load_instrument_from_bytes(gti2)
    assert isinstance(leg2, GoatInstrument)
    assert leg2.name == "LegacyGT2"
    assert leg2.no_hardrestart is True
    assert leg2.first_wave == 0x09


def test_a2i_sbi_ibk_roundtrip_and_song_integration(tmp_path: Path) -> None:
    fm0 = A2MFMOPLData(
        am_vib_eg_mod=0x21,
        am_vib_eg_car=0x21,
        ksl_vol_mod=0x4F,
        ksl_vol_car=0x00,
        attck_dec_mod=0xF2,
        attck_dec_car=0xF3,
        sustn_rel_mod=0x35,
        sustn_rel_car=0x17,
        waveform_mod=1,
        waveform_car=0,
        feedback_fm=0x06,
    )
    fm1 = A2MFMOPLData(
        am_vib_eg_mod=0x22,
        am_vib_eg_car=0x21,
        ksl_vol_mod=0x20,
        ksl_vol_car=0x04,
        attck_dec_mod=0xE1,
        attck_dec_car=0xD2,
        sustn_rel_mod=0x24,
        sustn_rel_car=0x16,
        waveform_mod=2,
        waveform_car=1,
        feedback_fm=0x01,
    )

    # 2-op & 4-op .a2i
    a2i_4op = A2MInstrument(
        name="OPL3 Lead",
        fm_data=fm0,
        panning=0,
        fine_tune=-3,
        perc_voice=0,
        second_voice=A2MInstrument(name="OPL3 Lead 2", fm_data=fm1, fine_tune=2),
    )
    a2i_path = tmp_path / "lead.a2i"
    a2i_4op.save(a2i_path)
    raw_a2i = a2i_path.read_bytes()
    assert raw_a2i.startswith(A2I_MAGIC)
    pr_a2i = probe_instrument(a2i_path)
    assert pr_a2i.supported is True and pr_a2i.metadata["is_4op"] is True

    loaded_a2i = load_instrument(a2i_path)
    assert isinstance(loaded_a2i, A2MInstrument)
    assert loaded_a2i == a2i_4op
    assert loaded_a2i.to_bytes() == raw_a2i

    # Corrupt CRC-16 rejected cleanly
    bad_a2i = raw_a2i[:7] + bytes([raw_a2i[7] ^ 0xFF]) + raw_a2i[8:]
    with pytest.raises(FormatError, match="CRC-16"):
        load_instrument_from_bytes(bad_a2i)

    # Legacy v8 unpacked .a2i
    legacy_payload = fm0.to_bytes() + struct.pack("<Bb", 1, -2) + bytes([4]) + b"Old8"
    legacy_crc = compute_a2i_crc16(len(legacy_payload), legacy_payload)
    v8_a2i = A2I_MAGIC + struct.pack("<HBB", legacy_crc, 8, len(legacy_payload)) + legacy_payload
    loaded_v8 = load_instrument_from_bytes(v8_a2i)
    assert isinstance(loaded_v8, A2MInstrument)
    assert loaded_v8.name == "Old8" and loaded_v8.panning == 1 and loaded_v8.fine_tune == -2

    # Import 4-op .a2i into A2MSong and export back
    a2m_song = A2MSong(n_rows=8)
    slot = a2m_song.import_instrument(loaded_a2i)
    assert slot == 0 and len(a2m_song.instruments) == 2
    assert 0 in a2m_song._active_4op_pairs()
    re_a2i = a2m_song.export_instrument(0)
    assert re_a2i.second_voice is not None
    assert re_a2i.to_bytes() == raw_a2i

    # .sbi (2-op and 4-op) + cross-format import into A2MSong and RADSong
    sbi2 = SBIInstrument(name="AdLib Piano", fm_data=fm0, perc_voice=0, transpose=-12)
    sbi2_bytes = sbi2.to_bytes()
    assert len(sbi2_bytes) == 52 and sbi2_bytes.startswith(b"SBI\x1a")
    loaded_sbi2 = load_instrument_from_bytes(sbi2_bytes)
    assert isinstance(loaded_sbi2, SBIInstrument)
    assert loaded_sbi2 == sbi2

    sbi4 = SBIInstrument(name="OPL3 Strings", fm_data=fm0, fm_data_4op=fm1)
    sbi4_bytes = sbi4.to_bytes()
    assert sbi4_bytes.startswith(b"4OP\x1a")
    loaded_sbi4 = load_instrument_from_bytes(sbi4_bytes)
    assert isinstance(loaded_sbi4, SBIInstrument) and loaded_sbi4.is_4op

    # Import SBI directly into RADSong and export/round-trip RADInstrument <-> SBI
    rad_song = RADSong()
    r_slot = rad_song.import_instrument(loaded_sbi2)
    assert r_slot == 0
    rad_inst = rad_song.export_instrument(0)
    assert isinstance(rad_inst, RADInstrument)
    assert rad_inst.operators[0].reg_20 == fm0.am_vib_eg_car
    assert rad_inst.operators[1].reg_20 == fm0.am_vib_eg_mod
    back_to_sbi = SBIInstrument.from_rad_instrument(rad_inst)
    assert back_to_sbi.fm_data == fm0

    # Import SBI into A2MSong
    a2_slot = a2m_song.import_instrument(loaded_sbi2)
    assert a2m_song.instruments[a2_slot].fm_data == fm0

    # .ibk 128-patch bank round-trip
    bank = IBKBank()
    bank[0] = SBIInstrument(name="Piano", fm_data=fm0)
    bank[42] = SBIInstrument(name="Synth", fm_data=fm1, transpose=5)
    ibk_path = tmp_path / "gm.ibk"
    bank.save(ibk_path)
    assert len(ibk_path.read_bytes()) == 3204
    assert detect_instrument_format(ibk_path) == "ibk"
    pr_ibk = probe_instrument(ibk_path)
    assert pr_ibk.supported is True and pr_ibk.metadata["instrument_count"] == 128

    loaded_bank = load_instrument(ibk_path)
    assert isinstance(loaded_bank, IBKBank)
    assert len(loaded_bank) == 128
    assert loaded_bank[0].name == "Piano" and loaded_bank[0].fm_data == fm0
    assert loaded_bank[42].name == "Synth" and loaded_bank[42].transpose == 5
    assert loaded_bank.to_bytes() == ibk_path.read_bytes()


def test_instrument_probing_stream_restore_compressed_and_error_handling() -> None:
    sbi = SBIInstrument(name="GzippedSBI", fm_data=A2MFMOPLData(am_vib_eg_car=0x21))
    gz_sbi = gzip.compress(sbi.to_bytes())

    stream = io.BytesIO(b"PAD" + gz_sbi)
    stream.seek(3)
    assert detect_instrument_format(stream) == "sbi"
    assert stream.tell() == 3
    pr = probe_instrument(stream, filename="patch.sbi.gz")
    assert pr.supported is True and pr.detected_format == "sbi" and pr.metadata.get("container") == "gzip"
    assert stream.tell() == 3
    loaded = load_instrument(stream)
    assert isinstance(loaded, SBIInstrument) and loaded.name == "GzippedSBI"

    # Random binary must not false-positive as headerless .dmp
    assert detect_instrument_format_from_bytes(b"\xFF\xFE\xFD\xFC" * 16) is None
    assert probe_instrument_bytes(b"random garbage bytes").supported is False
    with pytest.raises(FormatError):
        load_instrument_from_bytes(b"random garbage bytes")

    # Truncated magic headers raise FormatError / TruncatedDataError
    for bad in (b"FINS\x00", b"FTI2.4", b"BambooTrackerIst\x00", b"GTI5\x01\x02", b"_A2ins_\x00\x00\x0a", b"SBI\x1a\x00", b"IBK\x1a\x00"):
        pr_bad = probe_instrument_bytes(bad)
        assert pr_bad.supported is False and pr_bad.errors
        with pytest.raises((FormatError, TruncatedDataError)):
            load_instrument_from_bytes(bad)


def test_persona_instrument_and_core_regressions(tmp_path: Path) -> None:
    import collections.abc
    import tracemalloc

    from pulseroll.formats.bambootracker.instruments import PROP_ADPCM_SAMPLE
    from pulseroll.formats.rad.instruments import RAD_ALG_4OP_ALL_ADD

    # P4 #1: probe_instrument(path) must NOT allocate 64 MiB on a 52-byte .sbi file
    tiny_sbi = tmp_path / "tiny.sbi"
    tiny_sbi.write_bytes(SBIInstrument(name="Tiny").to_bytes())
    tracemalloc.start()
    try:
        assert probe_instrument(tiny_sbi).supported is True
        assert detect_instrument_format(tiny_sbi) == "sbi"
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 512 * 1024, f"Expected tiny peak RAM (<512 KiB), got {peak:,} bytes"

    # P4 #3 & #5: All 5 malformed BTI payloads + drumkit overrun raise FormatError (never raw ValueError)
    def _make_bti(ver: int, inst_body: bytes, prop_body: bytes) -> bytes:
        inst_sec = b"INSTRMNT" + struct.pack("<I", 4 + len(inst_body)) + inst_body
        prop_sec = b"INSTPROP" + struct.pack("<I", 4 + len(prop_body)) + prop_body
        return b"BambooTrackerIst" + struct.pack("<II", 8 + len(inst_sec) + len(prop_sec), ver) + inst_sec + prop_sec

    seq_rel2 = struct.pack("<HHHBH", 1, 48, 0, 2, 0)
    bad_btis = [
        _make_bti(0x010501, struct.pack("<I", 0) + bytes([99]), b""),
        _make_bti(0x010501, struct.pack("<I", 0) + bytes([3, 1, 255, 0, 0, 3]), b""),
        _make_bti(0x010501, struct.pack("<I", 0) + bytes([3, 1, 36, 0, 0, 255]), b""),
        _make_bti(0x010501, struct.pack("<I", 0) + bytes([1]), bytes([0x28]) + struct.pack("<H", 2 + len(seq_rel2)) + seq_rel2),
        _make_bti(0x010501, struct.pack("<I", 0) + bytes([2]), (bytes([0x40]) + struct.pack("<IBHBI", 12, 48, 0x49BA, 0, 0)) * 129),
        _make_bti(0x010400, struct.pack("<I", 0) + bytes([3, 1]), b""),  # drumkit overrun into INSTPROP
    ]
    for bad_bti in bad_btis:
        pr = probe_instrument_bytes(bad_bti)
        assert pr.supported is False and pr.errors
        with pytest.raises(FormatError):
            BTMInstrument.from_bytes(bad_bti)

    # P2 #3: BTI drumkit with non-ascending smp_ref preserves exact sample mapping (no swap!)
    ib = struct.pack("<I", 3) + b"Kit" + bytes([BTM_INST_DRUMKIT, 2])
    ib += struct.pack("<BBbB", 36, 1, 0, 3) + struct.pack("<BBbB", 38, 0, 0, 3)
    def _adpcm_blk(raw_b: bytes) -> bytes:
        body = struct.pack("<BHBI", 48, 0x49CD, 0, len(raw_b)) + raw_b + struct.pack("<HH", 0, 0)
        return bytes([PROP_ADPCM_SAMPLE]) + struct.pack("<I", 4 + len(body)) + body
    kit_bti = _make_bti(0x010501, ib, _adpcm_blk(b"\xAA" * 32) + _adpcm_blk(b"\x55" * 32))
    kit_loaded = BTMInstrument.from_bytes(kit_bti)
    smap = {s.index: s.raw_adpcm_bytes()[:2] for s in kit_loaded.embedded_samples}
    kmap = {e.key: smap[e.sample_idx] for e in kit_loaded.drumkit}
    assert kmap == {36: b"\x55\x55", 38: b"\xAA\xAA"}

    # P2 #1: A2MSong.import_instrument clears conflicting 4-op pairs
    a2m = A2MSong(n_rows=8)
    p4 = A2MInstrument(name="P", second_voice=A2MInstrument(name="S"))
    a2m.import_instrument(p4, index=0)
    assert a2m._active_4op_pairs() == [0]
    a2m.import_instrument(A2MInstrument(name="2OP"), index=0)
    assert a2m._active_4op_pairs() == []
    assert a2m.export_instrument(0).second_voice is None
    a2m.import_instrument(p4, index=0)
    a2m.import_instrument(p4, index=1)
    assert a2m._active_4op_pairs() == [1]

    # P2 #2: GoatTrackerSong.export_instrument preserves backward shared-tail & forward jumps
    gt = GoatTrackerSong()
    gt.wave_table = [
        GoatTableEntry(0x41, 0x00),  # 1
        GoatTableEntry(0x41, 0x07),  # 2: shared sustain
        GoatTableEntry(0xFF, 2),     # 3: loop to 2
        GoatTableEntry(0x81, 0x00),  # 4: inst 1 attack
        GoatTableEntry(0xFF, 2),     # 5: jump back to shared row 2
    ]
    gt.instruments = [GoatInstrument(name="A", wave_ptr=1), GoatInstrument(name="B", wave_ptr=4)]
    exp_b = gt.export_instrument(1)
    # Local rows: 1=(0x81,0), 2=(0xFF,3), 3=(0x41,7), 4=(0xFF,3)
    assert len(exp_b.wave_table) == 4
    assert exp_b.wave_table[1] == GoatTableEntry(0xFF, 3)
    assert exp_b.wave_table[3] == GoatTableEntry(0xFF, 3)

    # P2 #4 / P3 #2: FTMInstrument.to_bytes emits embedded_sequences without manually flipping sequences[i]
    ft_inst = FTMInstrument(
        name="AutoSeq",
        inst_type=INST_2A03,
        embedded_sequences={0: FTMSequence(index=0, seq_type=0, chip="2a03", data=[15, 10, 5])},
    )
    ft_rt = FTMInstrument.from_bytes(ft_inst.to_bytes())
    assert ft_rt.embedded_sequences[0].data == [15, 10, 5]

    # P2 #5: Atomic import_instrument does not leak pool entries on capacity error
    gt_full = GoatTrackerSong()
    gt_full.pulse_table = [GoatTableEntry(0x10, 0x10)] * 254
    with pytest.raises(ValueError, match="pulse_table"):
        gt_full.import_instrument(
            GoatInstrument(
                name="Overflow",
                wave_table=[GoatTableEntry(0x41, 0x00), GoatTableEntry(0xFF, 0x00)],
                pulse_table=[GoatTableEntry(0x88, 0x00), GoatTableEntry(0x10, 0x10), GoatTableEntry(0xFF, 0x00)],
            )
        )
    assert gt_full.wave_table == []

    # P2 #8 / P3 #6: Per-class from_bytes / from_file transparently unwrap compressed containers
    gz_fui = gzip.compress(FurnaceInstrument(name="GzFui").to_bytes())
    assert FurnaceInstrument.from_bytes(gz_fui).name == "GzFui"
    assert SBIInstrument.from_bytes(gzip.compress(SBIInstrument(name="GzSbi").to_bytes())).name == "GzSbi"

    # P2 #9: Empty song export_instrument raises clear IndexError (not "index must be <= -1")
    for empty_song in (FurnaceSong(n_rows=8), DMFSong(n_rows=8), GoatTrackerSong(), A2MSong(n_rows=8)):
        with pytest.raises(IndexError, match="no instruments"):
            empty_song.export_instrument(0)

    # P2 #11: RADSong.import_instrument checks type before capacity
    rad_full = RADSong()
    for i in range(127):
        rad_full.import_instrument(RADInstrument(name=f"I{i}"))
    with pytest.raises(TypeError):
        rad_full.import_instrument("not_an_instrument")

    # P2 #12 / P3 #8: IBKBank is Iterable, supports slice assignment, rejects 4-op & NUL names
    bank = IBKBank()
    assert isinstance(bank, collections.abc.Iterable)
    bank[0:2] = [SBIInstrument(name="A"), SBIInstrument(name="B")]
    assert bank[0].name == "A" and bank[1].name == "B"
    with pytest.raises(ValueError, match="2-op"):
        bank[0] = SBIInstrument(name="4op", fm_data_4op=A2MFMOPLData())
    bank[0] = SBIInstrument(name="12345678\x00")
    with pytest.raises(FormatError, match="NUL"):
        bank.to_bytes()
    with pytest.raises(FormatError, match="RAD_ALG_4OP_ALL_ADD"):
        SBIInstrument.from_rad_instrument(RADInstrument(algorithm=RAD_ALG_4OP_ALL_ADD))

    # P3 #5: DMFInstrument.to_bytes rejects conflicting explicit system
    c64 = DMFInstrument(mode=0, c64=DMFC64Params(pulse_on=True))
    with pytest.raises(FormatError, match="C64"):
        c64.to_bytes(system=DMF_SYSTEM_GENESIS)

    # P3 #1 & #4: GoatTrackerSong.add_subsong allocates fresh distinct patterns & order_lists stays synced
    gt_sub = GoatTrackerSong(n_channels=3, n_rows=8)
    gt_sub.set_note(0, 0, 0, "C-3", instrument=0)
    sub1 = gt_sub.add_subsong()
    gt_sub.set_note(0, 0, 0, "A-2", instrument=0, subsong=sub1)
    assert gt_sub.get_cell(0, 0, 0, subsong=0).note == "C-3"
    assert gt_sub.get_cell(0, 0, 1, subsong=sub1).note == ""
    gt_sub.order_lists[0][0].steps.append(gt_sub.order_lists[0][0].steps[0].copy())
    assert gt_sub.n_orders == 2
    assert gt_sub.diff(load_song_from_bytes(gt_sub.to_bytes())) == []


def test_v110_audit_patch_regressions() -> None:
    import struct
    import zlib

    from pulseroll.formats.bambootracker.instruments import PROP_FM_PITCH
    from pulseroll.formats.furnace.instruments import N163Feature
    from pulseroll.formats.goattracker.patch import extract_table_slice

    # 1a. Zlib-compressed Furnace .fui (both modern FINS and legacy -Furnace instr.-)
    modern = FurnaceInstrument(name="ZlibModern", type=1, macros=[FurnaceMacro(code=0, data=[15, 10, 5])])
    z_modern = zlib.compress(modern.to_bytes())
    assert detect_instrument_format_from_bytes(z_modern) == "fui"
    pr_zm = probe_instrument_bytes(z_modern)
    assert pr_zm.supported is True and pr_zm.detected_format == "fui" and pr_zm.metadata.get("compressed") is True
    assert pr_zm.metadata.get("name") == "ZlibModern"
    assert load_instrument_from_bytes(z_modern).name == "ZlibModern"
    assert FurnaceInstrument.from_bytes(z_modern).name == "ZlibModern"

    leg_payload = struct.pack("<HBB", 99, 1, 0) + b"ZlibLegacy\x00" + b"\x01\x02\x03\x04"
    leg_raw = (
        b"-Furnace instr.-"
        + struct.pack("<HHIHHI", 99, 0, 32, 0, 0, 0)
        + b"INST"
        + struct.pack("<I", len(leg_payload))
        + leg_payload
    )
    z_legacy = zlib.compress(leg_raw)
    assert detect_instrument_format_from_bytes(z_legacy) == "fui"
    pr_zl = probe_instrument_bytes(z_legacy)
    assert pr_zl.supported is True and pr_zl.metadata.get("variant") == "legacy" and pr_zl.metadata.get("compressed") is True
    assert FurnaceInstrument.from_bytes(z_legacy).name == "ZlibLegacy"

    # 1b. Tight max_decompressed_bytes honored on uncompressed .fui feature budget AND zlib .fui
    big_fui_raw = FurnaceInstrument(
        name="BudgetTest",
        macros=[FurnaceMacro(code=i, data=[1] * 100) for i in range(4)],
    ).to_bytes()
    with pytest.raises(FormatError, match="budget|exceeds"):
        FurnaceInstrument.from_bytes(big_fui_raw, max_decompressed_bytes=512)
    with pytest.raises(FormatError, match="budget|exceeds"):
        load_instrument_from_bytes(big_fui_raw, max_decompressed_bytes=512)
    pr_tight = probe_instrument_bytes(big_fui_raw, max_decompressed_bytes=512)
    assert pr_tight.supported is False

    # 1c. Legacy .fui inst_ptr overlapping header reserved2 (< 32 + ptr_bytes) rejected
    bad_ptr_fui = b"-Furnace instr.-" + struct.pack("<HHIHHI", 99, 0, 28, 0, 0, 0) + b"INST\x00\x00\x00\x00"
    with pytest.raises(FormatError, match="out of bounds"):
        FurnaceInstrument.from_bytes(bad_ptr_fui)

    # 2. DMFSong.import_instrument clears dmp_system so save/reload diff() == []
    dmf = DMFSong(n_rows=8)
    dmf.instruments = [DMFInstrument(name="Orig", mode=1, fm=DMFFMParams(alg=3))]
    exported_dmf = dmf.export_instrument(0)
    assert exported_dmf.dmp_system is not None
    dmf.import_instrument(exported_dmf)
    assert dmf.instruments[-1].dmp_system is None
    assert dmf.diff(load_song_from_bytes(dmf.to_bytes())) == []

    # 3. GoatTracker 2 extract_table_slice preserves sequential fallthrough into already-visited row
    tbl = [
        GoatTableEntry(0x11, 0),  # 1
        GoatTableEntry(0xFF, 4),  # 2 -> jump to 4
        GoatTableEntry(0x33, 0),  # 3 -> fallthrough to 4!
        GoatTableEntry(0x44, 0),  # 4
        GoatTableEntry(0xFF, 3),  # 5 -> jump to 3
    ]

    def _trace(entries: list[GoatTableEntry], start_1based: int, steps: int = 8) -> list[int]:
        out: list[int] = []
        pos = start_1based - 1
        for _ in range(steps * 3):
            if len(out) >= steps or not (0 <= pos < len(entries)):
                break
            e = entries[pos]
            if e.left == 0xFF:
                if e.right == 0:
                    break
                pos = e.right - 1
            else:
                out.append(e.left)
                pos += 1
        return out

    extracted = extract_table_slice(tbl, 1)
    assert _trace(extracted, 1, 8) == _trace(tbl, 1, 8) == [0x11, 0x44, 0x33, 0x44, 0x33, 0x44, 0x33, 0x44]

    # 4a. FTI: parse_fti validates FDS loop/release bounds; serialize_fti rejects >64 embedded_samples
    fds_ok = bytearray(FTMInstrument(name="FDS", inst_type=INST_FDS).to_bytes())
    # Patch first FDS sequence (after 3+3+1+4+3+64+32+12 = 122 bytes): item_count=1, loop=999, release=-50
    fds_hdr_end = 3 + 3 + 1 + 4 + 3 + 64 + 32 + 12
    bad_fds = bytes(fds_ok[:fds_hdr_end]) + struct.pack("<IiiI", 1, 999, -50, 0) + b"\x05" + bytes(fds_ok[fds_hdr_end + 16 :])
    with pytest.raises(FormatError, match="loop"):
        FTMInstrument.from_bytes(bad_fds)

    too_many_dpcm = FTMInstrument(
        name="Many",
        inst_type=INST_2A03,
        embedded_samples=[FTMDPCMSample(index=i % 64, name=f"S{i}", raw_payload=b"\xaa") for i in range(65)],
    )
    with pytest.raises(FormatError, match="64"):
        too_many_dpcm.to_bytes()

    # 4b. DMP: parse_dmp validates macro loop & GB params; probe & load agree on trailing bytes
    bad_dmp_loop = bytes([11, DMF_SYSTEM_NES, 0, 2]) + struct.pack("<ii", 15, 10) + bytes([50, 0, 0, 0, 0])
    with pytest.raises(FormatError, match="loop"):
        DMFInstrument.from_bytes(bad_dmp_loop)
    bad_dmp_gb = bytes([11, DMF_SYSTEM_GB, 0, 0, 0, 0, 0, 255, 0, 0, 0])
    with pytest.raises(FormatError, match="Game Boy"):
        DMFInstrument.from_bytes(bad_dmp_gb)
    good_dmp = DMFInstrument(mode=1, fm=DMFFMParams(alg=1), dmp_system=DMF_SYSTEM_GENESIS).to_bytes()
    trailing_dmp = good_dmp + b"\x00\x00"
    assert probe_instrument_bytes(trailing_dmp, filename="x.dmp").supported is False
    with pytest.raises(FormatError, match="trailing"):
        load_instrument_from_bytes(trailing_dmp, filename="x.dmp")
    with pytest.raises(FormatError, match="trailing"):
        DMFInstrument.from_bytes(trailing_dmp)

    # 4c. BTI: pitch seq_type=1, len>4096, root_key>95, and drumkit empty embedded_samples
    bti_pitch = BTMInstrument(name="BadPitch", inst_type=BTM_INST_FM)
    bti_pitch.pitch_enabled[0] = True
    bti_pitch.pitch_idx[0] = 0
    bti_pitch.embedded_properties = BTMProperties(
        sequences={(PROP_FM_PITCH, 0): BTMSequence(prop_id=PROP_FM_PITCH, index=0, data=[128], seq_type=1)}
    )
    with pytest.raises(FormatError, match="pitch sequence type"):
        bti_pitch.to_bytes()

    bti_long = BTMInstrument(name="LongSeq", inst_type=BTM_INST_FM)
    bti_long.pitch_enabled[0] = True
    bti_long.pitch_idx[0] = 0
    bti_long.embedded_properties = BTMProperties(
        sequences={(PROP_FM_PITCH, 0): BTMSequence(prop_id=PROP_FM_PITCH, index=0, data=[128] * 4097, seq_type=0)}
    )
    with pytest.raises(FormatError, match="4096"):
        bti_long.to_bytes()

    smp_bad_rk = BTMADPCMSample(index=0, root_key=48, raw_adpcm=b"\x00" * 32)
    smp_bad_rk.root_key = 96
    bti_rk = BTMInstrument(
        name="BadRK",
        inst_type=BTM_INST_ADPCM,
        embedded_samples=[smp_bad_rk],
    )
    with pytest.raises(FormatError, match="root_key"):
        bti_rk.to_bytes()

    # Drumkit with key referencing sample 0 but zero INSTPROP ADPCM samples
    kit_inst_body = struct.pack("<I", 3) + b"Kit" + bytes([BTM_INST_DRUMKIT, 1, 36, 0, 0, 3])
    kit_secs = b"INSTRMNT" + struct.pack("<I", 4 + len(kit_inst_body)) + kit_inst_body + b"INSTPROP" + struct.pack("<I", 4)
    bad_kit_bti = b"BambooTrackerIst" + struct.pack("<II", 8 + len(kit_secs), 0x010501) + kit_secs
    with pytest.raises(FormatError, match="only 0 samples"):
        BTMInstrument.from_bytes(bad_kit_bti)

    # 5. Mutated serializer fields raise FormatError (never raw TypeError/ValueError/AttributeError/IndexError)
    mut_fui = FurnaceInstrument(name="Mut", fm=FMFeature())
    mut_fui.fm.alg = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        mut_fui.to_bytes()
    mut_fui2 = FurnaceInstrument(name="MutN1", n163=N163Feature(wave=1 << 40))
    with pytest.raises(FormatError):
        mut_fui2.to_bytes()
    mut_leg = FurnaceInstrument.from_bytes(leg_raw)
    mut_leg.format_version = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        mut_leg.to_bytes(legacy=True)

    mut_fti_vrc = FTMInstrument(name="V", inst_type=INST_VRC7)
    mut_fti_vrc.vrc7_regs = "12345678"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        mut_fti_vrc.to_bytes()
    mut_fti_fds = FTMInstrument(name="F", inst_type=INST_FDS)
    mut_fti_fds.fds_mod_rate = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        mut_fti_fds.to_bytes()
    mut_fti_dpcm = FTMInstrument(name="D", inst_type=INST_2A03)
    mut_fti_dpcm.dpcm_keymap = {0: (1,)}  # type: ignore[dict-item]
    with pytest.raises(FormatError):
        mut_fti_dpcm.to_bytes()

    mut_dmp_fm = DMFInstrument(mode=1)
    mut_dmp_fm.fm = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        mut_dmp_fm.to_bytes()
    mut_dmp_std = DMFInstrument(mode=0)
    mut_dmp_std.vol_macro = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        mut_dmp_std.to_bytes()

    mut_bti_rst = BTMInstrument(name="R", inst_type=BTM_INST_FM)
    mut_bti_rst.env_reset = [True]
    with pytest.raises(FormatError):
        mut_bti_rst.to_bytes()
    mut_bti_lfo = BTMInstrument(name="L", inst_type=BTM_INST_FM, lfo_enabled=True, lfo_idx=0)
    lfo_bad = BTMFMLFO(index=0)
    lfo_bad.freq = "bad"  # type: ignore[assignment]
    mut_bti_lfo.embedded_properties = BTMProperties(fm_lfos={0: lfo_bad})
    with pytest.raises(FormatError):
        mut_bti_lfo.to_bytes()

    mut_gti = GoatInstrument(name="G")
    mut_gti.name = 123  # type: ignore[assignment]
    with pytest.raises(FormatError):
        mut_gti.to_bytes()
    mut_gti2 = GoatInstrument(name="G2")
    mut_gti2.wave_table = ["bad"]  # type: ignore[list-item]
    with pytest.raises(FormatError):
        mut_gti2.to_bytes()

    mut_sbi = SBIInstrument(name="S")
    mut_sbi.name = 123  # type: ignore[assignment]
    with pytest.raises(FormatError):
        mut_sbi.to_bytes()

    # IBKBank validates full name for Latin-1 before slicing to 8 bytes
    ibk_bad = IBKBank()
    ibk_bad[0] = SBIInstrument(name="12345678\u2603")
    with pytest.raises(FormatError, match="Latin-1"):
        ibk_bad.to_bytes()

    # 6a. FTMSong.import_instrument with INST_S5B updates variant/tracker so save/reload diff() == []
    ftm_s5b = FTMSong(n_rows=8)
    assert ftm_s5b.variant == "ftm"
    s5b_inst = FTMInstrument(
        name="Sunsoft",
        inst_type=INST_S5B,
        embedded_sequences={0: FTMSequence(index=0, seq_type=0, chip="s5b", data=[15, 12, 8])},
    )
    ftm_s5b.import_instrument(s5b_inst)
    assert ftm_s5b.variant == "0cc" and ftm_s5b.tracker == "0CC-FamiTracker"
    assert ftm_s5b.diff(load_song_from_bytes(ftm_s5b.to_bytes())) == []

    # 6b. Non-seekable stream probe_instrument preserves container metadata on decompression failure
    class _Pipe(io.RawIOBase):
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)

        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return False

        def read(self, size: int = -1) -> bytes:
            return self._buf.read(size)

    pr_inst_pipe = probe_instrument(_Pipe(b"\x1f\x8b\x08\x00corrupt"))  # type: ignore[arg-type]
    assert pr_inst_pipe.supported is False
    assert pr_inst_pipe.metadata.get("container") == "gzip"


