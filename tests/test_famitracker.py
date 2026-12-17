"""Comprehensive unit tests for FamiTracker / 0CC / Dn-FamiTracker (.ftm/.0cc/.dnm)."""

from __future__ import annotations

import pytest

from pulseroll import (
    EXP_FDS,
    EXP_N163,
    EXP_VRC6,
    EXP_VRC7,
    INST_2A03,
    INST_FDS,
    INST_N163,
    INST_VRC6,
    INST_VRC7,
    FTMBookmark,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    detect_format_from_bytes,
    load_song_from_bytes,
    probe_bytes,
)


def _build_rich_ftm_song(*, variant: str = "ftm") -> FTMSong:
    song = FTMSong(
        expansion=EXP_VRC6 | EXP_VRC7 | EXP_FDS | EXP_N163,
        n163_channels=2,
        n_rows=16,
        title="NES Expansion Demo",
        author="Pulseroll",
        copyright="2026",
        speed=6,
        tempo=150,
    )
    song.variant = variant
    song.comment = "Multi-chip NES module"
    song.show_comment_on_open = True
    song.linear_pitch = True
    song.global_semitone = 1
    song.global_cent = -5
    song.subsong.effect_columns = [3] * song.n_channels
    song.grooves = {0: [5, 3], 1: [4, 4, 2]}
    song.bookmarks = [FTMBookmark(track=0, frame=0, row=4, highlight1=4, highlight2=16, persist=True, name="Verse")]

    song.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="481", column=0)
    song.set_effect(0, 0, 0, "V02", column=1)
    song.set_note(0, 2, 3, "A-#", instrument=0, volume=10)  # Noise note
    song.set_note(0, 4, 0, "cut")
    song.set_note(0, 6, 0, "release")
    song.set_note(0, 8, 0, "echo")

    sub1 = song.add_subsong("Victory")
    song.set_note(0, 0, 0, "G-5", instrument=1, subsong=sub1)
    song.set_effect(0, 3, 0, "C00", subsong=sub1)

    song.sequences = [
        FTMSequence(index=0, seq_type=0, chip="2a03", loop=0, release=-1, setting=0, data=[15, 12, 8, 4]),
        FTMSequence(index=0, seq_type=0, chip="vrc6", loop=-1, release=-1, setting=0, data=[15, 10]),
        FTMSequence(index=0, seq_type=0, chip="n163", loop=-1, release=-1, setting=0, data=[15, 14]),
    ]
    song.instruments = [
        FTMInstrument(
            index=0,
            name="2A03 Lead",
            inst_type=INST_2A03,
            sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)],
            dpcm_keymap={36: (1, 15, 64)},
        ),
        FTMInstrument(index=1, name="VRC6 Saw", inst_type=INST_VRC6, sequences=[(True, 0)] + [(False, 0)] * 4),
        FTMInstrument(index=2, name="VRC7 FM", inst_type=INST_VRC7, vrc7_patch=3, vrc7_regs=b"\x01\x02\x03\x04\x05\x06\x07\x08"),
        FTMInstrument(
            index=3,
            name="FDS Synth",
            inst_type=INST_FDS,
            fds_wave=[i % 64 for i in range(64)],
            fds_mod_table=[0] * 32,
            fds_mod_rate=100,
            fds_mod_depth=16,
            fds_mod_delay=2,
            fds_sequences=[
                FTMSequence(index=3, seq_type=0, chip="fds", data=[31, 24]),
                FTMSequence(index=3, seq_type=1, chip="fds", data=[]),
                FTMSequence(index=3, seq_type=2, chip="fds", data=[]),
            ],
        ),
        FTMInstrument(
            index=4,
            name="N163 Wave",
            inst_type=INST_N163,
            sequences=[(True, 0)] + [(False, 0)] * 4,
            n163_wave_size=16,
            n163_wave_pos=0,
            n163_waves=[[i for i in range(16)]],
        ),
    ]
    song.samples = [FTMDPCMSample(index=0, name="Kick", raw_payload=b"\xff\x00\xaa\x55")]
    return song


@pytest.mark.parametrize("variant,hint", [("0cc", "demo.0cc"), ("dn", "demo.dnm")])
def test_ftm_roundtrip_probe_lazy_and_byte_stability(variant: str, hint: str) -> None:
    song = _build_rich_ftm_song(variant=variant)
    b1 = song.to_bytes()
    # Canonical 0x0440 output always uses real "FamiTracker Module" magic
    assert b1.startswith(b"FamiTracker Module")

    assert detect_format_from_bytes(b1) == "ftm"
    pr = probe_bytes(b1, filename=hint)
    assert pr.supported and pr.detected_format == "ftm"
    assert pr.metadata["variant"] == variant

    loaded = load_song_from_bytes(b1, filename=hint)
    assert isinstance(loaded, FTMSong)
    assert loaded.n_channels == 5 + 3 + 6 + 1 + 2
    assert loaded.n_subsongs == 2
    assert loaded.get_cell(0, 2, 3).note == "A-#"
    assert loaded.get_cell(0, 4, 0).note == "cut"

    # Lazy invariants
    tr0 = loaded.get_track_at(0, 0)
    assert tr0 is not None and not tr0.is_materialized
    assert not loaded.samples[0].is_decoded

    assert song.diff(loaded) == []
    assert b1 == loaded.to_bytes()

    # Lazy DPCM sample decodes cleanly on access
    pcm = loaded.samples[0].data
    assert len(pcm) == 32


def test_ftm_timing_grooves_and_effect_decoder() -> None:
    song = FTMSong(n_rows=8, speed=6, tempo=150, machine=0)
    song.grooves = {0: [4, 2]}
    # Row 0: speed 6 @ 60 Hz (0.1s)
    # Row 1: O00 -> groove 0: ticks 4 @ 60 Hz (4/60s)
    # Row 2: ticks 2 @ 60 Hz, F78 -> tempo 120 (48 Hz): 2/48s
    # Row 3: ticks 4 @ 48 Hz (4/48s)
    # Row 4: C00 halt -> halts immediately (0 ticks)
    song.set_effect(0, 1, 0, "O00")
    song.set_effect(0, 2, 0, "F78")
    song.set_effect(0, 4, 0, "C00")

    rows = list(song.iter_playback_rows())
    assert len(rows) == 5
    assert [r.ticks for r in rows] == [6, 4, 2, 4, 0]
    expected = (6 + 4) / 60.0 + (2 + 4) / 48.0
    assert song.get_duration() == pytest.approx(expected)

    assert song.decode_effect("F06").name == "speed"
    assert song.decode_effect("F96").name == "tempo"
    assert song.decode_effect("F00").name == "nop"
    assert song.decode_effect("O00").name == "select_groove"


def test_ftm_damaged_header_and_edit_validation() -> None:
    damaged = b"FamiTracker Module\x40\x04\x00\x00"
    assert detect_format_from_bytes(damaged) == "ftm"
    assert not probe_bytes(damaged).supported

    song = FTMSong()
    with pytest.raises(ValueError):
        song.set_volume(0, 0, 0, 16)
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "C-8")
    with pytest.raises(TypeError):
        song.set_volume(0, 0, 0, False)  # type: ignore[arg-type]


def test_audit_regressions_ftm_dpcm_effects_pal_grooves_and_security() -> None:
    import struct
    from pulseroll import FormatError, TruncatedDataError, as_pcm
    from pulseroll._binary import BinaryWriter, RawBlock
    from pulseroll.formats.famitracker import (
        EXP_FDS,
        EXP_N163,
        EXP_S5B,
        EXP_VRC7,
        FTM_INST_HOLD,
        FTMSubsong,
        canonical_channel_ids,
    )
    from pulseroll.formats.famitracker.effects import FTM_EFFECT_ID_TO_CODE, effect_code_to_id

    # 1. Reading sample.data must NOT wipe DPCM bytes on subsequent to_bytes()!
    s = FTMSong(n_rows=8)
    s.samples = [FTMDPCMSample(index=0, name="Kick", raw_payload=b"\xff\x00\xaa\x55")]
    loaded = load_song_from_bytes(s.to_bytes())
    assert isinstance(loaded, FTMSong)
    _ = loaded.samples[0].data  # read-only access
    reloaded = load_song_from_bytes(loaded.to_bytes())
    assert isinstance(reloaded, FTMSong)
    assert reloaded.samples[0].raw_pending_bytes() == b"\xff\x00\xaa\x55"

    # User-created data= DPCM sample encodes non-empty 1-bit DPCM bytes
    s_pcm = FTMSong(n_rows=8)
    s_pcm.samples = [FTMDPCMSample(index=0, name="Synth", data=as_pcm([0, 64, 120, 64, 0, -64, -120, -64], 1))]
    rt_pcm = load_song_from_bytes(s_pcm.to_bytes())
    assert isinstance(rt_pcm, FTMSong)
    assert len(rt_pcm.samples[0].raw_pending_bytes() or b"") == 1

    # 2. Exact FamiTracker / 0CC / Dn effect IDs + chip-dispatched encoding
    assert FTM_EFFECT_ID_TO_CODE[10] == "0"
    assert FTM_EFFECT_ID_TO_CODE[11] == "4"
    assert FTM_EFFECT_ID_TO_CODE[13] == "P"
    assert FTM_EFFECT_ID_TO_CODE[14] == "G"
    assert FTM_EFFECT_ID_TO_CODE[18] == "V"
    assert FTM_EFFECT_ID_TO_CODE[22] == "A"
    assert FTM_EFFECT_ID_TO_CODE[23] == "S"
    assert FTM_EFFECT_ID_TO_CODE[33] == "L"
    assert FTM_EFFECT_ID_TO_CODE[34] == "O"
    assert FTM_EFFECT_ID_TO_CODE[35] == "T"
    assert effect_code_to_id("H", channel_id=0) == 8
    assert effect_code_to_id("H", channel_id=19) == 26   # FDS mod depth
    assert effect_code_to_id("H", channel_id=26) == 30   # S5B env type
    assert effect_code_to_id("H", channel_id=20) == 40   # VRC7 port
    assert effect_code_to_id("Z", channel_id=11) == 36   # N163 wave buffer

    # 3. Canonical channel_ids & channel_names for expansion chips
    s_fds = FTMSong(expansion=EXP_FDS)
    assert s_fds.channel_ids == [0, 1, 2, 3, 4, 19]
    assert s_fds.subsong.channel_names[-1] == "FDS"
    assert canonical_channel_ids(EXP_VRC7)[-1] == 25
    assert canonical_channel_ids(EXP_S5B)[-3:] == [26, 27, 28]
    s_n163 = FTMSong(expansion=EXP_N163, n163_channels=0)
    assert s_n163.n163_channels == 1 and s_n163.n_channels == 6

    # 4. PAL timing (125 BPM base) & tempo=0
    pal = FTMSong(n_rows=8, machine=1, tempo=125, speed=6)
    assert pal.get_duration() == pytest.approx(8 * 6 / 50.0)
    pal_t0 = FTMSong(n_rows=8, machine=1, tempo=0, speed=6)
    assert pal_t0.get_duration() == pytest.approx(8 * 6 / 50.0)

    # 5. Groove 0 (speed=0 with use_groove=True) & undefined Oxx is a no-op
    g_song = FTMSong(n_rows=4, speed=3)
    g_song.grooves = {0: [4, 2]}
    assert isinstance(g_song.subsong, FTMSubsong)
    g_song.subsong.speed = 0
    g_song.subsong.use_groove = True
    g_rt = load_song_from_bytes(g_song.to_bytes())
    assert isinstance(g_rt, FTMSong)
    assert [r.ticks for r in g_rt.iter_playback_rows()] == [4, 2, 4, 2]

    g_undef = FTMSong(n_rows=4, speed=3)
    g_undef.grooves = {2: [5, 5]}
    g_undef.set_effect(0, 1, 0, "O00")  # Groove 0 undefined -> stays speed 3
    assert [r.ticks for r in g_undef.iter_playback_rows()] == [3, 3, 3, 3]

    # 6. 0CC/Dn instrument hold (FTM_INST_HOLD = 0x41) + sparse remove_unused_instruments
    h_song = FTMSong(n_rows=8)
    h_song.instruments = [FTMInstrument(index=5, name="Sparse")]
    h_song.set_note(0, 0, 0, "C-4", instrument=5)
    h_song.set_note(0, 1, 0, "D-4", instrument=FTM_INST_HOLD)
    assert h_song.get_used_instruments() == [5]
    h_rt = load_song_from_bytes(h_song.to_bytes())
    assert h_rt.get_cell(0, 1, 0).instrument == FTM_INST_HOLD
    remap = h_song.remove_unused_instruments()
    assert remap == {5: 0}
    assert h_song.instruments[0].index == 0
    assert h_song.get_cell(0, 0, 0).instrument == 0
    assert h_song.get_cell(0, 1, 0).instrument == FTM_INST_HOLD

    # 7. FTMSubsong.copy(), unknown_blocks in diff(), and clear_cell() round-trip diff
    assert isinstance(h_song.subsong.copy(), FTMSubsong)
    h_song.clear_cell(0, 0, 0)
    h_song.clear_cell(0, 1, 0)
    assert h_song.diff(load_song_from_bytes(h_song.to_bytes())) == []

    u1 = FTMSong(n_rows=4)
    u2 = u1.copy()
    u1.unknown_blocks = [(b"DETUNETABLES", 1, RawBlock.capture(b"DETUNETABLES", b"\x00"))]
    assert len(u1.diff(u2)) == 1

    # 8. Edit-time invalid effect rejected & truncated END marker raises TruncatedDataError
    with pytest.raises(ValueError):
        h_song.set_effect(0, 0, 0, "U99")
    valid_bytes = FTMSong(n_rows=4).to_bytes()
    with pytest.raises(TruncatedDataError):
        FTMSong.from_bytes(valid_bytes[:-3])
    with pytest.raises(TruncatedDataError):
        FTMSong.from_bytes(valid_bytes[:-1])

    # 9. Malformed FRAMES speed > 255 & INST_N163 OOM bomb raise FormatError (never raw ValueError/MemoryError)
    bad_frames = bytearray(valid_bytes)
    f_pos = bad_frames.index(b"FRAMES\x00")
    struct.pack_into("<I", bad_frames, f_pos + 24 + 4, 300)  # speed = 300
    with pytest.raises(FormatError):
        FTMSong.from_bytes(bytes(bad_frames))

    # Crafted INST_N163 with wsize=0 and wcount=0xFFFFFFFF
    bw = BinaryWriter()
    bw.write_bytes(b"FamiTracker Module")
    bw.write_u32le(0x0440)
    # PARAMS v6
    pw = BinaryWriter()
    pw.write_u8(EXP_N163)
    pw.write_u32le(6)
    for v in (0, 0, 1, 4, 16, 1, 32):
        pw.write_u32le(v)
    pp = pw.to_bytes()
    bw.write_bytes(b"PARAMS".ljust(16, b"\x00"))
    bw.write_u32le(6)
    bw.write_u32le(len(pp))
    bw.write_bytes(pp)
    # INSTRUMENTS with malicious N163
    iw = BinaryWriter()
    iw.write_u32le(1)
    iw.write_u32le(0)
    iw.write_u8(5)  # INST_N163
    iw.write_u32le(0)
    iw.write_u32le(0)  # wsize = 0
    iw.write_u32le(0)  # wpos = 0
    iw.write_u32le(0xFFFFFFFF)  # wcount = 4B
    iw.write_u32le(0)
    ip = iw.to_bytes()
    bw.write_bytes(b"INSTRUMENTS".ljust(16, b"\x00"))
    bw.write_u32le(6)
    bw.write_u32le(len(ip))
    bw.write_bytes(ip)
    bw.write_bytes(b"END")
    with pytest.raises(FormatError):
        FTMSong.from_bytes(bw.to_bytes())


def test_ftm_v092_wave1_audit_regressions() -> None:
    # 1. FTMSubsong.tick_hz.setter rejects bool, <= 0, NaN, Inf without mutating state
    s = FTMSong(n_rows=4)
    orig_hz = s.subsong.tick_hz
    orig_tempo = s.subsong.tempo
    with pytest.raises(TypeError):
        s.subsong.tick_hz = True  # type: ignore[assignment]
    for bad in (0.0, -5.0, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            s.subsong.tick_hz = bad
    assert s.subsong.tick_hz == orig_hz
    assert s.subsong.tempo == orig_tempo

    # 2. variant="dn" preserves Dn-FamiTracker identity on save/reload without filename hint
    dn = FTMSong(n_rows=4, variant="dn")
    dn.global_semitone = -2
    dn.global_cent = 15
    raw_dn = dn.to_bytes()
    assert raw_dn.startswith(b"FamiTracker Module")
    assert probe_bytes(raw_dn).metadata["variant"] == "dn"
    rt_dn = load_song_from_bytes(raw_dn)
    assert isinstance(rt_dn, FTMSong)
    assert rt_dn.variant == "dn" and rt_dn.tracker == "Dn-FamiTracker"
    assert rt_dn.global_semitone == -2 and rt_dn.global_cent == 15
    assert dn.diff(rt_dn) == []


# regression #230
def test_ftm_expansion_validation_set_expansion_and_sequence_constants() -> None:
    from pulseroll import (
        EXP_VRC6,
        FormatError,
        SEQ_ARPEGGIO,
        SEQ_DUTY,
        SEQ_HIPITCH,
        SEQ_PITCH,
        SEQ_VOLUME,
        lint_song,
    )

    assert (SEQ_VOLUME, SEQ_ARPEGGIO, SEQ_PITCH, SEQ_HIPITCH, SEQ_DUTY) == (0, 1, 2, 3, 4)

    # 1. Corrupting song.expansion = 0 on an 8-ch VRC6 song is caught on save AND in famitone2 lint
    vrc = FTMSong(expansion=EXP_VRC6, n_rows=8)
    vrc.set_note(0, 0, 0, "C-4")
    vrc.set_note(0, 0, 5, "E-4")  # VRC6 Pulse 1
    vrc.expansion = 0
    with pytest.raises(FormatError, match="set_expansion"):
        vrc.to_bytes()
    rep_corrupt = lint_song(vrc, "famitone2")
    assert not rep_corrupt.ok and any(d.code == "FT2001" for d in rep_corrupt.errors)

    # 2. Proper set_expansion(0) strips expansion channels cleanly, refreshes system, and round-trips
    vrc.expansion = EXP_VRC6
    vrc.set_expansion(0)
    assert vrc.expansion == 0
    assert vrc.n_channels == 5
    assert vrc.channel_ids == [0, 1, 2, 3, 4]
    assert vrc.system == "2A03"
    assert vrc.get_cell(0, 0, 0).note == "C-4"
    rt = load_song_from_bytes(vrc.to_bytes())
    assert isinstance(rt, FTMSong) and rt.n_channels == 5 and rt.diff(vrc) == []

    # 3. FTMInstrument validates sequences at construction (rejects dict / bad entries)
    with pytest.raises(TypeError, match="FTMInstrument.sequences"):
        FTMInstrument(index=0, name="BadDict", sequences={0: 0})  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="2-tuple"):
        FTMInstrument(index=0, name="BadTuple", sequences=[(True,)])  # type: ignore[list-item]

    # 4. FTMSequence docstring cross-references SEQ_VOLUME..SEQ_DUTY (#234)
    doc = FTMSequence.__doc__ or ""
    for const_name in ("SEQ_VOLUME", "SEQ_ARPEGGIO", "SEQ_PITCH", "SEQ_HIPITCH", "SEQ_DUTY"):
        assert const_name in doc

