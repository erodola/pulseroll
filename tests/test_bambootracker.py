"""Comprehensive tests for BambooTracker (``.btm``) PC-98 YM2608 (OPNA) support."""

from __future__ import annotations

import array
import io
import struct
from pathlib import Path
from typing import Any

import pytest

from pulseroll import (
    BTMADPCMSample,
    BTMBookmark,
    BTMDrumkitEntry,
    BTMFMEnvelope,
    BTMFMLFO,
    BTMInstrument,
    BTMKeySignature,
    BTMRawSection,
    BTMSequence,
    BTMSequenceLoop,
    BTMSubsong,
    BambooTrackerSong,
    Cell,
    Effect,
    FormatError,
    PulserollError,
    SampleBuffer,
    Track,
    TruncatedDataError,
    UnsupportedFormatError,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)
from pulseroll.formats.bambootracker import (
    BTM_INST_ADPCM,
    BTM_INST_DRUMKIT,
    BTM_INST_FM,
    BTM_INST_SSG,
    BTM_MIXER_CUSTOM,
    BTM_SONG_FM3_EXPANDED,
    BTM_SONG_STANDARD,
    MAX_BTM_SONGS,
    PROP_FM_ARPEGGIO,
    PROP_FM_PAN,
    PROP_SSG_ENVELOPE,
    PROP_SSG_TONE_NOISE,
    PROP_SSG_WAVEFORM,
    decode_ym2608_adpcm,
    encode_ym2608_adpcm,
    is_damaged_btm,
    is_valid_btm,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_btm_probe_and_header_validation() -> None:
    raw = (FIXTURES_DIR / "btm_v161_standard.btm").read_bytes()
    assert is_valid_btm(raw)
    assert is_damaged_btm(raw)

    pr = probe_bytes(raw, filename="demo.btm")
    assert pr.supported
    assert pr.detected_format == "btm"
    assert pr.metadata["version"] == "1.6.1"
    assert pr.metadata["title"] == "BTM Golden Standard"

    # Bad magic
    assert not is_valid_btm(b"NotBambooTracker" + raw[16:])
    assert not is_damaged_btm(b"NotBambooTracker" + raw[16:])

    # Truncated header with valid magic -> damaged
    assert not is_valid_btm(b"BambooTrackerMod\x10\x00")
    assert is_damaged_btm(b"BambooTrackerMod\x10\x00")

    # Invalid BCD version nibble (0x010A00)
    bad_bcd = raw[:20] + struct.pack("<I", 0x010A00) + raw[24:]
    assert not is_valid_btm(bad_bcd)
    assert is_damaged_btm(bad_bcd)
    with pytest.raises(FormatError):
        load_song_from_bytes(bad_bcd, filename="bad.btm")

    # Future valid BCD version (v2.0.0 > v1.6.1) -> UnsupportedFormatError
    future = raw[:20] + struct.pack("<I", 0x020000) + raw[24:]
    assert not is_valid_btm(future)
    pr_fut = probe_bytes(future, filename="future.btm")
    assert not pr_fut.supported
    with pytest.raises(UnsupportedFormatError):
        BambooTrackerSong().load(io.BytesIO(future))


def test_btm_golden_v161_standard_roundtrip_and_lazy_adpcm() -> None:
    path = FIXTURES_DIR / "btm_v161_standard.btm"
    raw = path.read_bytes()
    pr = probe_file(path)
    assert pr.supported and pr.detected_format == "btm"

    song = load_song(path)
    assert isinstance(song, BambooTrackerSong)
    assert song.title == "BTM Golden Standard"
    assert song.author == "Pulseroll"
    assert song.copyright == "2026"
    assert song.comment == "Full OPNA test fixture"
    assert song.source_version == "1.6.1"
    assert song.tick_frequency == 60
    assert song.highlight_a == 4
    assert song.highlight_b == 16
    assert song.mixer_type == BTM_MIXER_CUSTOM
    assert song.custom_fm_level == pytest.approx(1.5)
    assert song.custom_ssg_level == pytest.approx(-2.0)

    # Instruments (sparse slots 0, 2, 5, 9)
    assert [ins.index for ins in song.instruments] == [0, 2, 5, 9]
    assert [ins.inst_type for ins in song.instruments] == [
        BTM_INST_FM,
        BTM_INST_SSG,
        BTM_INST_ADPCM,
        BTM_INST_DRUMKIT,
    ]
    assert song.instruments[3].drumkit == [
        BTMDrumkitEntry(key=36, sample_idx=0, pitch=2, pan=3),
        BTMDrumkitEntry(key=38, sample_idx=1, pitch=-3, pan=1),
    ]

    # Shared INSTPROP tables
    assert 0 in song.properties.fm_envelopes
    assert song.properties.fm_envelopes[0].al == 4
    assert song.properties.fm_envelopes[0].fb == 5
    assert song.properties.fm_envelopes[0].operators[3].ssg_eg == 4
    assert 0 in song.properties.fm_lfos
    assert song.properties.fm_lfos[0].am == (False, True, False, True)
    assert song.properties.sequences[(PROP_SSG_WAVEFORM, 0)].subdata == [-1, 440]

    # ADPCM samples stay lazy through load, diff, and save
    assert len(song.samples) == 2
    assert not song.samples[0].is_decoded
    assert not song.samples[1].is_decoded
    assert song.samples[1].repeat is True

    # Subsong metadata, invisible channel, bookmark, key signature, extra section
    sub = song.subsongs[0]
    assert isinstance(sub, BTMSubsong)
    assert sub.n_channels == 16
    assert sub.channel_enabled[14] is False
    assert sub.channel_enabled[0] is True
    assert sub.bookmarks == [BTMBookmark(name="Chorus", order=1, step=4)]
    assert sub.key_signatures == [BTMKeySignature(sig_type=2, order=0, step=0)]
    assert song.extra_sections == [BTMRawSection(tag=b"XTRA    ", payload=b"\xde\xad\xbe\xef")]

    # Cells & special notes
    c0 = song.get_cell(0, 0, 0)
    assert c0.note == "C-4"
    assert c0.instrument == 0
    assert c0.volume == 127
    assert c0.effects == (Effect("0F", 4), Effect("T1", 0x20))
    assert song.get_cell(0, 4, 0).note == "off"
    assert song.get_cell(0, 8, 0).note == "^0"
    assert song.get_cell(0, 12, 0).note == "cut"

    # Exact byte-for-byte v1.6.1 round-trip
    out = song.to_bytes()
    assert out == raw
    assert not song.samples[0].is_decoded

    reloaded = load_song_from_bytes(out, filename="btm_v161_standard.btm")
    assert song.diff(reloaded) == []
    assert out == reloaded.to_bytes()

    # Exact playback duration: 16*4/60 + (4+8+4+8+4)/60 = 92/60 s
    assert song.get_duration() == pytest.approx(92.0 / 60.0)


def test_btm_golden_v161_fm3_multisubsong() -> None:
    path = FIXTURES_DIR / "btm_v161_fm3_multisubsong.btm"
    raw = path.read_bytes()
    song = load_song(path)
    assert isinstance(song, BambooTrackerSong)
    assert song.tick_frequency == 50
    assert len(song.subsongs) == 2

    # Subsong 0: Standard 16-ch groove mode ([3, 5] at 50 Hz -> 32/50 = 0.64 s)
    sub0 = song.subsongs[0]
    assert isinstance(sub0, BTMSubsong)
    assert sub0.song_type == BTM_SONG_STANDARD
    assert sub0.n_channels == 16
    assert sub0.use_tempo is False
    assert sub0.groove_idx == 1
    assert song.get_duration(subsong=0) == pytest.approx(32.0 / 50.0)

    # Subsong 1: FM3-expanded 19-ch tempo mode (125 BPM -> 50 Hz, speed 5, 8 rows -> 0.8 s)
    sub1 = song.subsongs[1]
    assert isinstance(sub1, BTMSubsong)
    assert sub1.song_type == BTM_SONG_FM3_EXPANDED
    assert sub1.n_channels == 19
    assert sub1.channel_names[2:6] == ["FM3-OP1", "FM3-OP2", "FM3-OP3", "FM3-OP4"]
    assert song.get_cell(0, 0, 18, subsong=1).note == "F#5"
    assert song.get_duration(subsong=1) == pytest.approx(8 * 5 / (125.0 / 2.5))

    assert song.to_bytes() == raw


def test_btm_golden_v102_legacy_migrations() -> None:
    path = FIXTURES_DIR / "btm_v102_legacy.btm"
    song = load_song(path)
    assert isinstance(song, BambooTrackerSong)
    assert song.source_version == "1.0.2"
    assert song.title == "Legacy 1.0.2"
    assert song.comment == "Old comment"
    assert song.highlight_a == 4
    assert song.highlight_b == 16
    assert song.subsongs[0].n_channels == 16  # ADPCM ch 15 synthesized from 15-ch v1.0.2

    # SSG Tone/Noise noise pitch inverted (1 -> 32) on v < 1.3.1
    tn_seq = song.properties.sequences[(PROP_SSG_TONE_NOISE, 0)]
    assert tn_seq.data == [0, 32]

    # SSG 0W01 noise pitch effect inverted (0x01 -> 0x1E) on v < 1.3.1
    ssg_cell = song.get_cell(0, 0, 6)
    assert ssg_cell.note == "C-5"
    assert ssg_cell.effects == (Effect("0W", 0x1E),)

    # Canonical v1.6.1 round-trip yields zero diffs (source_version excluded)
    b1 = song.to_bytes()
    s2 = load_song_from_bytes(b1, filename="migrated.btm")
    assert isinstance(s2, BambooTrackerSong)
    assert s2.source_version == "1.6.1"
    assert song.diff(s2) == []
    assert b1 == s2.to_bytes()


def test_btm_adpcm_codec_lazy_mutation_and_equality() -> None:
    raw_adpcm = bytes([0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE, 0xF0])
    s1 = BTMADPCMSample(index=3, root_key=60, root_delta_n=0x49BA, raw_adpcm=raw_adpcm)
    s2 = BTMADPCMSample(index=3, root_key=60, root_delta_n=0x49BA, raw_adpcm=raw_adpcm)
    assert s1 == s2
    assert not s1.is_decoded
    assert s1.raw_adpcm_bytes() == raw_adpcm
    assert not s1.is_decoded

    # Exact-class equality (not equal to plain SampleBuffer)
    plain = SampleBuffer(data=decode_ym2608_adpcm(raw_adpcm), sample_rate=s1.sample_rate, depth=16)
    assert s1 != plain

    # Lazy decode on .data access preserves raw pass-through until mutated
    pcm = s1.data
    assert s1.is_decoded
    assert len(pcm) == len(raw_adpcm) * 2
    assert s1.raw_adpcm_bytes() == raw_adpcm

    # Mutating PCM invalidates raw cache and re-encodes
    pcm[0] = 12000
    pcm[1] = -12000
    reencoded = s1.raw_adpcm_bytes()
    assert reencoded != raw_adpcm
    assert len(reencoded) == len(raw_adpcm)

    # Encode/decode sanity on a smooth ramp
    ramp = array.array("h", [min(32767, i * 256) for i in range(64)])
    enc = encode_ym2608_adpcm(ramp)
    assert len(enc) == 32
    dec = decode_ym2608_adpcm(enc)
    assert len(dec) == 64
    assert dec[-1] > dec[0]


def test_btm_adpcm_from_numpy_optional() -> None:
    np = pytest.importorskip("numpy")
    arr = np.linspace(-0.5, 0.5, 32, dtype=np.float32)
    smp = BTMADPCMSample.from_numpy(arr, index=2, sample_rate=16000, root_key=48)
    assert isinstance(smp, BTMADPCMSample)
    assert smp.index == 2
    assert smp.root_key == 48
    assert len(smp.data) == 32
    assert len(smp.raw_adpcm_bytes()) == 16


def test_btm_song_editing_subsongs_effects_and_sparse_cleanup() -> None:
    song = BambooTrackerSong(n_rows=16, title="Edit Demo", author="Tester")
    idx2 = song.add_subsong("FM3 Part", song_type=BTM_SONG_FM3_EXPANDED, n_rows=8)
    assert idx2 == 1
    assert song.subsongs[1].n_channels == 19

    song.instruments = [
        BTMInstrument(index=0, name="Unused0", inst_type=BTM_INST_FM),
        BTMInstrument(index=4, name="UsedFM", inst_type=BTM_INST_FM),
        BTMInstrument(index=7, name="Unused7", inst_type=BTM_INST_SSG),
        BTMInstrument(index=12, name="UsedSSG", inst_type=BTM_INST_SSG),
    ]
    song.set_note(0, 0, 0, "C-4", instrument=4, volume=100, effect="0F04")
    song.set_note(0, 0, 6, "E-4", instrument=12, subsong=1)

    # Effect decoding & clearing via "" / "--"
    assert song.decode_effect("0F04").name == "Set Speed"
    assert song.decode_effect("0F96").name == "Set Tempo"
    assert song.decode_effect("M340").name == "Volume Delay"
    assert song.decode_effect("T120").name == "OP1 Total Level"
    assert song.decode_effect("ZZ99").name == "Unknown (ZZ)"
    song.set_effect(0, 0, 0, "", column=0)
    assert song.get_cell(0, 0, 0).effects == ()
    song.set_effect(0, 0, 0, "0F06", column=0)
    song.set_effect(0, 0, 0, "--", column=0)
    assert song.get_cell(0, 0, 0).effects == ()

    # Sparse remove_unused_instruments remaps 4 -> 0, 12 -> 1 across both subsongs
    remap = song.remove_unused_instruments()
    assert remap == {4: 0, 12: 1}
    assert [(ins.index, ins.name) for ins in song.instruments] == [(0, "UsedFM"), (1, "UsedSSG")]
    assert song.get_cell(0, 0, 0).instrument == 0
    assert song.get_cell(0, 0, 6, subsong=1).instrument == 1

    # tick_frequency updates groove-mode duration without breaking diff invariance
    sub0 = song.subsongs[0]
    assert isinstance(sub0, BTMSubsong)
    sub0.use_tempo = False
    song.tick_frequency = 50
    assert song.get_duration(subsong=0) == pytest.approx(16 * 6 / 50.0)

    # Stream round-trip
    buf = io.BytesIO()
    song.save(buf)
    buf.seek(0)
    loaded = load_song(buf, filename="stream.btm")
    assert song.diff(loaded) == []


def test_btm_timing_speed_tempo_groove_jump_break_halt() -> None:
    song = BambooTrackerSong(n_rows=8, tick_frequency=60, tempo=150, speed=6)
    song.grooves = [[6, 6], [2, 4]]
    song.orders.append_order([1] * 16)
    # Order 0: row 0 sets groove 1 ([2, 4] at 60 Hz); row 3 breaks to row 2 of order 1
    # Played rows on order 0: rows 0, 1, 2, 3 -> ticks 2+4+2+4 = 12 ticks @ 60 Hz = 0.2 s
    song.set_effect(0, 0, 0, "0O01")
    song.set_effect(0, 3, 0, "0D02")
    # Order 1: row 2 sets tempo 120 (exits groove -> speed 6 @ 48 Hz); row 3 halts
    # Played rows on order 1: rows 2, 3 -> 2 * 6 / 48 = 0.25 s
    song.set_effect(1, 2, 0, "0F78")
    song.set_effect(1, 3, 0, "0C00")
    assert song.get_duration() == pytest.approx(0.2 + 0.25)

    # Order jump backward loops cleanly
    song2 = BambooTrackerSong(n_rows=4, tempo=150, speed=6)
    song2.set_effect(0, 1, 0, "0B00")
    assert song2.get_duration() == pytest.approx(2 * 6 / 60.0)


def test_btm_save_time_validation_parity() -> None:
    def _check_bad(mutator: Any) -> None:
        s = BambooTrackerSong(n_rows=8)
        mutator(s)
        with pytest.raises(FormatError):
            s.to_bytes()

    _check_bad(lambda s: setattr(s, "subsongs", []))
    _check_bad(lambda s: setattr(s, "grooves", []))
    _check_bad(lambda s: s.grooves.__setitem__(0, []))
    _check_bad(lambda s: s.grooves.__setitem__(0, [True]))
    _check_bad(lambda s: setattr(s, "mixer_type", 99))
    _check_bad(lambda s: setattr(s, "mixer_type", True))
    _check_bad(lambda s: setattr(s, "_highlight_a", True))
    _check_bad(lambda s: s.instruments.extend([BTMInstrument(index=0), BTMInstrument(index=0)]))
    _check_bad(lambda s: s.samples.extend([BTMADPCMSample(index=1), BTMADPCMSample(index=1)]))
    _check_bad(lambda s: s.properties.sequences.__setitem__((0x99, 0), BTMSequence(prop_id=PROP_FM_ARPEGGIO, index=0, data=[1])))
    _check_bad(lambda s: s.properties.sequences.__setitem__((PROP_FM_PAN, 0), BTMSequence(prop_id=PROP_FM_PAN, index=0, data=[])))
    _check_bad(lambda s: s.properties.sequences.__setitem__((PROP_FM_ARPEGGIO, 0), "bad"))
    _check_bad(lambda s: s.extra_sections.append(BTMRawSection(tag=b"MODULE  ", payload=b"")))
    _check_bad(lambda s: setattr(s.subsongs[0], "use_tempo", False) or setattr(s.subsongs[0], "groove_idx", 5))
    _check_bad(lambda s: s.subsongs[0].tracks[0].__setitem__(0, Track(16)))  # exceeds n_rows
    _check_bad(lambda s: setattr(s.subsongs[0], "channel_enabled", [True]))
    _check_bad(lambda s: setattr(s.subsongs[0], "effect_columns", [1]))
    _check_bad(lambda s: s.subsongs[0].tracks[0].__setitem__(0, Track._from_cells(8, {0: Cell(note="C-9")})))
    _check_bad(lambda s: s.subsongs[0].tracks[0].__setitem__(0, Track._from_cells(8, {0: Cell(effects=(Effect("X", 0),))})))

    # Truncated input raises TruncatedDataError (a PulserollError)
    raw = (FIXTURES_DIR / "btm_v161_standard.btm").read_bytes()
    with pytest.raises((TruncatedDataError, PulserollError)):
        load_song_from_bytes(raw[:-5], filename="trunc.btm")


def test_btm_v071_codec_migrations_probe_and_serializer_parity() -> None:
    # 1. MAX_BTM_SONGS == 255 fits uint8 cleanly; adding a 256th fails at edit time
    assert MAX_BTM_SONGS == 255
    s_max = BambooTrackerSong(n_rows=4)
    for _ in range(254):
        s_max.add_subsong(n_rows=4)
    assert len(s_max.subsongs) == 255
    with pytest.raises(ValueError):
        s_max.add_subsong(n_rows=4)
    rt_max = load_song_from_bytes(s_max.to_bytes(), filename="max.btm")
    assert len(rt_max.subsongs) == 255

    # 2. Invalid/whitespace/non-ASCII 2-byte effect IDs raise FormatError (never raw ValueError)
    base_song = BambooTrackerSong(n_rows=4)
    base_song.set_effect(0, 0, 0, "0F06")
    base_raw = base_song.to_bytes()
    pos = base_raw.index(b"0F")
    for bad_fx in (b"  ", b" 0", b"\x80\x81"):
        patched = base_raw[:pos] + bad_fx + base_raw[pos + 2 :]
        with pytest.raises(FormatError):
            load_song_from_bytes(patched, filename="badfx.btm")

    # 3. Pre-v1.6.1 ADPCM > 2 MiB raises TruncatedDataError/FormatError (not raw ValueError)
    s_adp = BambooTrackerSong(n_rows=4)
    s_adp.samples = [BTMADPCMSample(index=0, raw_adpcm=b"\x00" * 16)]
    raw_adp = bytearray(s_adp.to_bytes())
    raw_adp[20:24] = struct.pack("<I", 0x010600)
    # Patch smp_len u32le inside INSTPROP right before the 16 zero bytes to > 2 MiB
    ip_pos = raw_adp.index(b"INSTPROP")
    smp_pos = raw_adp.index(struct.pack("<I", 16), ip_pos)
    raw_adp[smp_pos : smp_pos + 4] = struct.pack("<I", 2 * 1024 * 1024 + 32)
    with pytest.raises(FormatError):
        load_song_from_bytes(bytes(raw_adp), filename="bigadpcm.btm")

    # 4. Pre-v1.2.0 PROP_SSG_WAVEFORM subdata migration (SQM -> YM2608 TP, non-SQM -> -1)
    def _sec(tag: bytes, payload: bytes) -> bytes:
        return tag + struct.pack("<I", len(payload) + 4) + payload

    def _u32s(t: str) -> bytes:
        b = t.encode("utf-8")
        return struct.pack("<I", len(b)) + b

    mod = _u32s("v101") + _u32s("") + _u32s("") + _u32s("") + struct.pack("<II", 60, 4)
    # SSG waveform with Square (0, sub=100 -> -1) and legacy triangle waveform (3 -> 4, sub=0 -> C-0 TP 3816)
    w_body = struct.pack("<H", 2) + struct.pack("<HHHH", 0, 100, 3, 0) + struct.pack("<HBB", 0, 0, 0)
    prop = bytes([0x30, 1, 0]) + struct.pack("<H", len(w_body) + 2) + w_body
    # FM3-expanded v1.0.1 song with note C-3 (36) on track 0 (FM1) and track 6 (FM4) -> both shift +12 to C-4
    sw = _u32s("FM3") + struct.pack("<IBIBB", 150, 0x80, 6, 3, 1)
    for ch in range(18):
        tw = bytearray([0, 0])
        if ch in (0, 6):
            pw = struct.pack("<BHb", 0, 0x0001, 36)
            tw += struct.pack("<BI", 0, len(pw) + 4) + pw
        sw += struct.pack("<BI", ch, len(tw) + 4) + tw
    body = (
        _sec(b"SONG    ", bytes([1, 0]) + struct.pack("<I", len(sw) + 4) + sw)
        + _sec(b"MODULE  ", mod)
        + _sec(b"INSTRMNT", bytes([0]))
        + _sec(b"INSTPROP", prop)
        + _sec(b"GROOVE  ", bytes([0, 0, 2, 6, 6]))
    )
    v101_raw = b"BambooTrackerMod" + struct.pack("<II", 8 + len(body), 0x010001) + body
    s_v101 = load_song_from_bytes(v101_raw, filename="v101.btm")
    assert isinstance(s_v101, BambooTrackerSong)
    wf = s_v101.properties.sequences[(PROP_SSG_WAVEFORM, 0)]
    assert wf.data == [0, 4]
    assert wf.subdata == [-1, 3816]
    # Pre-v1.0.2 FM octave migration applied to BOTH FM1 (ch 0) and FM4 (ch 6) in FM3-expanded mode!
    assert s_v101.get_cell(0, 0, 0).note == "C-4"
    assert s_v101.get_cell(0, 0, 6).note == "C-4"
    # SONG before MODULE still synced highlight_a/highlight_b cleanly
    assert s_v101.subsongs[0].highlight_a == 4 and s_v101.subsongs[0].highlight_b == 16

    # 5. Truncated seq_type byte raises TruncatedDataError
    trunc_seq = struct.pack("<H", 1) + struct.pack("<HH", 48, 0) + struct.pack("<HB", 0, 0)  # missing seq_type
    bad_prop = bytes([0x28, 1, 0]) + struct.pack("<H", len(trunc_seq) + 2) + trunc_seq
    body_ts = (
        _sec(b"MODULE  ", mod)
        + _sec(b"INSTRMNT", bytes([0]))
        + _sec(b"INSTPROP", bad_prop)
        + _sec(b"SONG    ", bytes([1, 0]) + struct.pack("<I", len(sw) + 4) + sw)
    )
    with pytest.raises(TruncatedDataError):
        load_song_from_bytes(
            b"BambooTrackerMod" + struct.pack("<II", 8 + len(body_ts), 0x010001) + body_ts,
            filename="truncseq.btm",
        )

    # 6. release_type 2/3 rejected on non-envelope sequences (edit time & save time)
    with pytest.raises(ValueError):
        BTMSequence(prop_id=PROP_FM_ARPEGGIO, index=0, data=[0, 12], release_type=2, release_pos=1)
    valid_env = BTMSequence(prop_id=PROP_SSG_ENVELOPE, index=0, data=[15, 0], subdata=[-1, -1], release_type=2, release_pos=1)
    assert valid_env.release_type == 2
    mut_seq = BTMSequence(prop_id=PROP_FM_ARPEGGIO, index=0, data=[0, 12])
    mut_seq.release_type = 2
    s_bad = BambooTrackerSong(n_rows=4)
    s_bad.properties.sequences[(PROP_FM_ARPEGGIO, 0)] = mut_seq
    with pytest.raises(FormatError):
        s_bad.to_bytes()

    # 7. Oversized seq.data/loops, mixed dict keys, and lone surrogates raise FormatError
    for mut in (
        lambda s: s.properties.sequences.__setitem__(
            (PROP_FM_ARPEGGIO, 0), BTMSequence(prop_id=PROP_FM_ARPEGGIO, index=0, data=[0] * 65536)
        ),
        lambda s: s.properties.sequences.__setitem__(
            (PROP_FM_ARPEGGIO, 0),
            BTMSequence(prop_id=PROP_FM_ARPEGGIO, index=0, data=[0], loops=[BTMSequenceLoop()] * 65536),
        ),
        lambda s: setattr(s.properties, "fm_envelopes", {0: BTMFMEnvelope(index=0), "bad": BTMFMEnvelope(index=1)}),
        lambda s: setattr(s.properties, "fm_lfos", {0: BTMFMLFO(index=0), "bad": BTMFMLFO(index=1)}),
        lambda s: s.subsongs[0].tracks[0].__setitem__("bad", Track(4)),
        lambda s: setattr(s, "title", "bad\ud800surrogate"),
    ):
        s_err = BambooTrackerSong(n_rows=4)
        mut(s_err)
        with pytest.raises(FormatError):
            s_err.to_bytes()

    # 8. copy_track_from with shorter track saves cleanly
    src = BambooTrackerSong(n_rows=4)
    src.set_note(0, 0, 0, "C-4")
    dst = BambooTrackerSong(n_rows=8)
    dst.copy_track_from(src, 0, 0, 0, 0)
    rt_dst = load_song_from_bytes(dst.to_bytes(), filename="copy.btm")
    assert rt_dst.get_cell(0, 0, 0).note == "C-4"

    # 9. probe_btm rejects invalid MODULE/INSTRMNT/SONG headers
    bad_probe_body = (
        _sec(b"MODULE  ", _u32s("T") + _u32s("") + _u32s("") + _u32s("") + struct.pack("<IIIB", 0, 4, 16, 0))
        + _sec(b"SONG    ", bytes([0]))
    )
    bad_probe = b"BambooTrackerMod" + struct.pack("<II", 8 + len(bad_probe_body), 0x010601) + bad_probe_body
    pr_bad = probe_bytes(bad_probe, filename="bad.btm")
    assert not pr_bad.supported

    # 10. Tempo-mode 1-interrupt-tick floor (tempo=255, speed=1 @ 60 Hz -> 1/60 s/row) + empty groove guard
    s_fast = BambooTrackerSong(n_rows=4, tick_frequency=60, tempo=255, speed=1)
    assert s_fast.get_duration() == pytest.approx(4.0 / 60.0)
    s_grv = BambooTrackerSong(n_rows=4, tick_frequency=50, tempo=150, speed=6)
    s_grv.grooves = [[6, 6], []]  # mutated empty groove 1
    s_grv.set_effect(0, 0, 0, "0O01")
    assert s_grv.get_duration() == pytest.approx(4 * 6 / 60.0)  # empty groove ignored, stayed in tempo mode


def test_btm_v071_subsong_highlights_and_adpcm_invariants() -> None:
    # 1. BTMSubsong constructor invariants
    sub_fm3 = BTMSubsong(song_type=BTM_SONG_FM3_EXPANDED, tempo=125, speed=4)
    assert sub_fm3.n_channels == 19
    assert sub_fm3.tick_hz == pytest.approx(50.0)
    assert sub_fm3.speeds == [4]
    with pytest.raises(ValueError):
        BTMSubsong(16, song_type=BTM_SONG_FM3_EXPANDED)
    with pytest.raises(TypeError):
        BTMSubsong(bookmarks="bad")  # type: ignore[arg-type]

    # 2. Bidirectional tempo <-> tick_hz, speed <-> speeds, highlight_a/b sync and diff invariance
    s = BambooTrackerSong(n_rows=4)
    sub = s.subsongs[0]
    assert isinstance(sub, BTMSubsong)
    sub.tempo = 120
    sub.speed = 4
    s.highlight_a = 8
    s.highlight_b = 32
    assert sub.tick_hz == pytest.approx(48.0)
    assert sub.speeds == [4]
    assert sub.highlight_a == 8 and sub.highlight_b == 32
    rt = load_song_from_bytes(s.to_bytes(), filename="sync.btm")
    assert s.diff(rt) == []

    sub.tick_hz = 60.0
    sub.speeds = [6]
    assert sub.tempo == 150 and sub.speed == 6
    assert s.diff(load_song_from_bytes(s.to_bytes(), filename="sync2.btm")) == []

    # 3. BTMADPCMSample 8-bit PCM normalization, bool rejection, name/rate/loop sync & diff invariance
    smp8 = BTMADPCMSample(index=0, data=array.array("b", [127, -128, 127, -128]))
    assert smp8.data.typecode == "h"
    assert max(abs(x) for x in smp8.data) >= 32512
    smp8.data = array.array("B", [255, 0, 255, 0])
    assert smp8.data.typecode == "h" and smp8.data[0] == 127 << 8
    with pytest.raises(TypeError):
        BTMADPCMSample(index=0, data=[True, False])  # type: ignore[list-item]

    s_smp = BambooTrackerSong(n_rows=4)
    smp = BTMADPCMSample(index=0, raw_adpcm=b"\x12\x34\x56\x78")
    smp.sample_rate = 22050
    smp.loop_start = 64
    smp.loop_end = 128
    assert smp.repeat is True and smp.repeat_begin == 1 and smp.repeat_end == 1
    s_smp.samples = [smp]
    rt_smp = load_song_from_bytes(s_smp.to_bytes(), filename="smp.btm")
    assert s_smp.diff(rt_smp) == []


def test_btm_v093_wave2_audit_regressions() -> None:
    from pulseroll.formats.bambootracker.instruments import (
        PROP_ADPCM_PAN,
        PROP_SSG_ENVELOPE,
        PROP_SSG_WAVEFORM,
    )

    # 1. Non-printable / space ASCII effect IDs rejected at edit time and save time
    s = BambooTrackerSong(n_rows=4)
    for bad_code in ("\x00\x01", "0 ", " 1", "\x7fA"):
        with pytest.raises(ValueError):
            s.set_effect(0, 0, 0, Effect(bad_code, 0x10))
    s_bad = BambooTrackerSong(n_rows=4)
    s_bad.get_cell_raw(0, 0, 0).effects = (Effect("\x00\x01", 0x10),)
    with pytest.raises(FormatError, match="printable"):
        s_bad.to_bytes()

    # 2. Effect("0C", None) halts timing identically to 0C00
    s_halt = BambooTrackerSong(n_rows=8, tempo=150, speed=6)
    s_halt.set_effect(0, 2, 0, Effect("0C", None))
    s_halt_00 = BambooTrackerSong(n_rows=8, tempo=150, speed=6)
    s_halt_00.set_effect(0, 2, 0, Effect("0C", 0))
    rows_halt = list(s_halt.iter_playback_rows())
    assert len(rows_halt) == 3
    assert [r.ticks for r in rows_halt] == [6, 6, 6]
    assert s_halt.get_duration() == pytest.approx(s_halt_00.get_duration())

    # 3. Pre-v1.2.0 PROP_SSG_ENVELOPE reads legacy 16-bit subdata as signed i16le (0xFFFF -> -1)
    def _sec(tag: bytes, payload: bytes) -> bytes:
        return tag + struct.pack("<I", len(payload) + 4) + payload

    def _u32s(t: str) -> bytes:
        b = t.encode("utf-8")
        return struct.pack("<I", len(b)) + b

    mod_v101 = _u32s("v101") + _u32s("") + _u32s("") + _u32s("") + struct.pack("<II", 60, 4)
    env_body = struct.pack("<HHhHBB", 1, 15, -1, 0, 0, 0)  # len=1, data=15, subdata=-1 (0xFFFF)
    prop_env = bytes([PROP_SSG_ENVELOPE, 1, 0]) + struct.pack("<H", len(env_body) + 2) + env_body
    sw_v101 = _u32s("S0") + struct.pack("<IBIBB", 150, 0x80, 6, 3, 0)
    for ch in range(15):
        tw = bytes([0, 0])
        sw_v101 += struct.pack("<BI", ch, len(tw) + 4) + tw
    body_v101 = (
        _sec(b"MODULE  ", mod_v101)
        + _sec(b"INSTRMNT", bytes([0]))
        + _sec(b"INSTPROP", prop_env)
        + _sec(b"GROOVE  ", bytes([0, 0, 2, 6, 6]))
        + _sec(b"SONG    ", bytes([1, 0]) + struct.pack("<I", len(sw_v101) + 4) + sw_v101)
    )
    v101_raw = b"BambooTrackerMod" + struct.pack("<II", 8 + len(body_v101), 0x010001) + body_v101
    s_v101 = load_song_from_bytes(v101_raw, filename="legacy101.btm")
    assert isinstance(s_v101, BambooTrackerSong)
    assert s_v101.properties.sequences[(PROP_SSG_ENVELOPE, 0)].subdata == [-1]

    # 4. BTMSequence validation: release_pos >= len(data), SSG subdata default [-1], dict-key mismatch, ADPCM pan bounds
    with pytest.raises(ValueError, match="release_pos"):
        BTMSequence(prop_id=PROP_FM_ARPEGGIO, index=0, data=[0, 12], release_type=1, release_pos=2)

    ssg_w = BTMSequence(prop_id=PROP_SSG_WAVEFORM, index=0, data=[0, 1])
    assert ssg_w.subdata == [-1, -1]
    s_seq = BambooTrackerSong(n_rows=4)
    s_seq.properties.sequences[(PROP_SSG_WAVEFORM, 0)] = ssg_w
    assert s_seq.diff(load_song_from_bytes(s_seq.to_bytes())) == []

    # Dict-key mismatch raises FormatError
    s_mismatch = BambooTrackerSong(n_rows=4)
    s_mismatch.properties.sequences[(PROP_SSG_WAVEFORM, 0)] = BTMSequence(prop_id=PROP_SSG_ENVELOPE, index=0, data=[15])
    with pytest.raises(FormatError, match="mismatches"):
        s_mismatch.to_bytes()

    # PROP_ADPCM_PAN bounds match PROP_FM_PAN (non-empty, 0..3)
    s_pan_bad = BambooTrackerSong(n_rows=4)
    s_pan_bad.properties.sequences[(PROP_ADPCM_PAN, 0)] = BTMSequence(prop_id=PROP_ADPCM_PAN, index=0, data=[4])
    with pytest.raises(FormatError, match="Pan"):
        s_pan_bad.to_bytes()

    # 5. Non-bytes _raw_adpcm -> FormatError; direct subsong.highlight_a/b edit syncs & saves; extra fx col -> FormatError
    s_adpcm = BambooTrackerSong(n_rows=4)
    bad_smp = BTMADPCMSample(index=0, raw_adpcm=b"\x00\x01")
    bad_smp._raw_adpcm = 12345  # type: ignore[assignment]
    s_adpcm.samples = [bad_smp]
    with pytest.raises(FormatError):
        s_adpcm.to_bytes()

    s_hl = BambooTrackerSong(n_rows=4)
    s_hl.subsong.highlight_a = 8
    s_hl.subsong.highlight_b = 24
    assert s_hl.highlight_a == 8 and s_hl.highlight_b == 24
    rt_hl = load_song_from_bytes(s_hl.to_bytes())
    assert isinstance(rt_hl, BambooTrackerSong)
    assert rt_hl.highlight_a == 8 and rt_hl.highlight_b == 24
    assert s_hl.diff(rt_hl) == []

    s_col = BambooTrackerSong(n_rows=4)
    s_col.get_cell_raw(0, 0, 0).effects = (None, Effect("04", 0x42))  # effect_columns[0] == 1!
    with pytest.raises(FormatError, match="effect_columns"):
        s_col.to_bytes()

