"""Comprehensive v0.3.1 regression tests for Issues #26, #27, #28, #29, and #30."""

from __future__ import annotations

import array
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from pulseroll import (
    FTM_INST_HOLD,
    AHXInstrument,
    AHXSong,
    Cell,
    Effect,
    EventKind,
    FMFeature,
    FTMDPCMSample,
    FTMSong,
    FTMSubsong,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    HVLSong,
    LoopRules,
    N163Feature,
    PListEntry,
    SampleBuffer,
    Subsong,
    TimingEvent,
    TimingSetup,
    Track,
    Wavetable,
    as_pcm,
    decode_dpcm_1bit,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
    simulate,
)
from pulseroll._binary import peek_zlib_prefix
from pulseroll.errors import FormatError

# ---------------------------------------------------------------------------
# Issue #26: Core regressions
# ---------------------------------------------------------------------------


def test_inplace_sample_mutation_persists_ftm_and_furnace() -> None:
    # 1. FTMDPCMSample in-place mutation invalidates _raw_dpcm on save
    s_ftm = FTMSong(n_rows=4)
    s_ftm.samples = [FTMDPCMSample(index=0, name="Kick", raw_payload=b"\x00\x00")]
    loaded_ftm = load_song_from_bytes(s_ftm.to_bytes())
    assert isinstance(loaded_ftm, FTMSong)
    loaded_ftm.samples[0].data[0] = 120
    loaded_ftm.samples[0].data[1] = 120
    loaded_ftm.samples[0].data[2] = 120
    reloaded_ftm = load_song_from_bytes(loaded_ftm.to_bytes())
    assert isinstance(reloaded_ftm, FTMSong)
    assert reloaded_ftm.samples[0].raw_pending_bytes() != b"\x00\x00"
    assert loaded_ftm.samples[0].data[2] == 120

    # 2. FurnaceSample in-place mutation invalidates _raw_payload & updates declared_length
    s_fur = FurnaceSong(n_rows=4)
    s_fur.samples = [FurnaceSample(name="PCM", depth=16, data=as_pcm([100, 200, 300, 400], 2))]
    loaded_fur = load_song_from_bytes(s_fur.to_bytes())
    assert isinstance(loaded_fur, FurnaceSong)
    # Read-only to_floats() preserves laziness!
    assert not loaded_fur.samples[0].is_decoded
    _ = loaded_fur.samples[0].to_floats()
    assert not loaded_fur.samples[0].is_decoded
    # In-place mutation & resize persists cleanly and passes diff!
    loaded_fur.samples[0].data[1] = -9999
    loaded_fur.samples[0].data.append(5555)
    assert loaded_fur.samples[0].declared_length == 5
    reloaded_fur = load_song_from_bytes(loaded_fur.to_bytes())
    assert isinstance(reloaded_fur, FurnaceSong)
    assert list(reloaded_fur.samples[0].data) == [100, -9999, 300, 400, 5555]
    assert loaded_fur.diff(reloaded_fur) == []


def test_core_copy_track_validation_mutable_lengths_and_pcm_validation() -> None:
    fur = FurnaceSong(n_rows=64)
    fur.set_note(0, 0, 0, "C-4")
    ahx = AHXSong(n_rows=32)

    # Oversize source track rejected at edit time (64 > 32)
    with pytest.raises(ValueError, match="exceeds destination"):
        ahx.copy_track_from(fur, 0, 0, 0, 1)

    # Out-of-range dst_track_idx rejected at edit time
    fur_small = FurnaceSong(n_rows=16)
    fur_small.set_note(0, 0, 0, "C-4")
    with pytest.raises(ValueError):
        ahx.copy_track_from(fur_small, 0, 0, 0, 99999)
    with pytest.raises(ValueError):
        ahx.subsong.set_track(0, 99999, Track(16))
    with pytest.raises(ValueError):
        ahx.subsong.ensure_track(0, 99999)

    # src_subsong defaults to active subsong of `other`
    s_src = FurnaceSong(n_rows=8)
    sub1 = s_src.add_subsong("S1")
    s_src.select_subsong(sub1)
    s_src.set_note(0, 0, 0, "G-4")
    s_dst = FurnaceSong(n_rows=8)
    s_dst.copy_track_from(s_src, 0, 0, 0, 0)
    assert s_dst.get_cell(0, 0, 0).note == "G-4"

    # Track.cells & Wavetable.data live length sync
    tr = Track(4)
    tr.cells.append(Cell("C-4"))
    assert tr.n_rows == 5
    assert tr.peek_cell(4).note == "C-4"
    wt = Wavetable(data=[1, 2, 3])
    wt.data.append(4)
    assert wt.width == 4

    # PCM validation gaps
    with pytest.raises(TypeError):
        decode_dpcm_1bit("not bytes")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        SampleBuffer(name=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        SampleBuffer(data=array.array("f", [0.0]))  # type: ignore[arg-type]

    # Non-byte memoryview in peek_zlib_prefix slices by byte count
    z = zlib.compress(b"-Furnace module-" + b"\x00" * 64)
    if len(z) % 2:
        z += b"\x00"
    mv16 = memoryview(z).cast("H")
    assert peek_zlib_prefix(mv16, max_bytes=32) is not None


def test_core_diff_missing_sentinel_nan_and_timing_edge_cases() -> None:
    s1 = FurnaceSong(n_rows=4)
    s2 = FurnaceSong(n_rows=4)
    s1.extra_map = {"k": None}  # type: ignore[attr-defined]
    s2.extra_map = {}  # type: ignore[attr-defined]
    diffs = s1.diff(s2)
    assert len(diffs) == 1
    assert repr(diffs[0].b) == "<missing>"
    assert "None != <missing>" in str(diffs[0])

    # Distinct float('nan') compares equal in diff()
    s1.extra_map = {"x": float("nan")}  # type: ignore[attr-defined]
    s2.extra_map = {"x": float("nan")}  # type: ignore[attr-defined]
    assert s1.diff(s2) == []

    # timing.py: halt_stops_immediately=False defers halt to end of order
    def _ev_defer(o: int, r: int) -> list[TimingEvent]:
        return [TimingEvent(EventKind.HALT)] if (o == 0 and r == 1) else []

    rows_def = list(
        simulate(
            TimingSetup(
                n_orders=2,
                n_rows_for_order=lambda _o: 4,
                row_events=_ev_defer,
                tick_hz=60.0,
                speeds=(6,),
                loop_rules=LoopRules(halt_stops_immediately=False),
            )
        )
    )
    assert [(r.order_idx, r.row) for r in rows_def] == [(0, 0), (0, 1), (0, 2), (0, 3)]

    # timing.py: two channels emitting LOOP_END on same row executes only first active loop
    def _ev_dual_loop(o: int, r: int) -> list[TimingEvent]:
        if r == 0:
            return [TimingEvent(EventKind.LOOP_START, channel=0), TimingEvent(EventKind.LOOP_START, channel=1)]
        if r == 1:
            return [
                TimingEvent(EventKind.LOOP_END, arg=1, channel=0),
                TimingEvent(EventKind.LOOP_END, arg=1, channel=1),
            ]
        return []

    rows_dl = list(
        simulate(
            TimingSetup(
                n_orders=1,
                n_rows_for_order=lambda _o: 2,
                row_events=_ev_dual_loop,
                tick_hz=60.0,
                speeds=(6,),
            )
        )
    )
    # Channel 0's 1-repeat loop nests cleanly inside channel 1's 1-repeat loop -> (1+1)*(1+1) = 4 passes = 8 rows!
    assert len(rows_dl) == 8

    # timing.py: reset_loops_on_order_change fires on single-order BREAK_ROW wrap
    def _ev_wrap(o: int, r: int) -> list[TimingEvent]:
        if r == 0:
            return [TimingEvent(EventKind.LOOP_START, arg=0)]
        if r == 1:
            return [TimingEvent(EventKind.BREAK_ROW, arg=0)]
        return []

    rows_w = list(
        simulate(
            TimingSetup(
                n_orders=1,
                n_rows_for_order=lambda _o: 2,
                row_events=_ev_wrap,
                tick_hz=60.0,
                speeds=(6,),
                loop_rules=LoopRules(reset_loops_on_order_change=True),
            )
        )
    )
    assert len(rows_w) == 2

    # timing.py: SET_SPEED slot index bounded (< 256)
    with pytest.raises(ValueError, match="exceeds maximum"):
        list(
            simulate(
                TimingSetup(
                    n_orders=1,
                    n_rows_for_order=lambda _o: 1,
                    row_events=lambda _o, _r: [TimingEvent(EventKind.SET_SPEED, arg=4, arg2=10_000_000)],
                    tick_hz=60.0,
                    speeds=(6,),
                )
            )
        )


def test_core_song_validation_free_channel_probe_path_and_ascii(tmp_path: Path) -> None:
    # set_effect(if_occupied="free_channel") falls back off immutable Track 0!
    ahx = AHXSong(n_rows=4)
    ahx.track_pool[1] = Track(4)
    ahx.orders.set(0, 2, 1)  # ch0/ch1 are immutable Track 0; ch2 is mutable Track 1
    written_ch, written_col = ahx.set_effect(0, 0, 0, "F04", if_occupied="free_channel")
    assert (written_ch, written_col) == (2, 0)
    assert ahx.get_cell(0, 0, 2).effects == (Effect("F", 0x04),)

    # set_cell rejects str for effects & honors global-effect overwrite protection
    fur = FurnaceSong(n_rows=4)
    with pytest.raises(TypeError):
        fur.set_cell(0, 0, 0, effects="0481")  # type: ignore[arg-type]
    fur.set_effect(0, 0, 0, "0F06")
    with pytest.raises(ValueError, match="global effect"):
        fur.set_cell(0, 0, 0, effects=["0481"])

    # Song/Subsong str validation, shared_track_pool identity check, bool flags
    with pytest.raises(TypeError):
        FurnaceSong(title=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Subsong(2, shared_track_pool=True, tracks=[{}, {}])
    with pytest.raises(TypeError):
        fur.clear_cell(0, 0, 0, preserve_global_effects=1)  # type: ignore[arg-type]

    # probe_file preserves actual path even when filename hint is supplied
    p = tmp_path / "module.bin"
    p.write_bytes(ahx.to_bytes())
    pr = probe_file(p, filename="hint.ahx")
    assert pr.path == str(p)

    # to_ascii aligns vertical bars consistently across rows with/without effects
    fur.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    fur.set_note(0, 1, 0, "D-4")
    ascii_lines = [ln for ln in fur.to_ascii(include_headers=False).splitlines() if ln.startswith("0")]
    pipe_positions = [{i for i, ch in enumerate(ln) if ch == "|"} for ln in ascii_lines]
    assert len(set(frozenset(s) for s in pipe_positions)) == 1


# ---------------------------------------------------------------------------
# Issue #27: Furnace regressions
# ---------------------------------------------------------------------------


def test_furnace_dpcm_unsigned_b_dynamic_speeds_and_save_validation() -> None:
    # 1. FurnaceSample depth=1 DPCM save & depth=8 unsigned 'B' conversion
    s = FurnaceSong(n_rows=4)
    s.samples = [
        FurnaceSample(name="DPCM", depth=1, data=as_pcm([0, 64, 120, 64, 0, -64, -120, -64], 1)),
        FurnaceSample(name="U8", depth=8, data=array.array("B", [128, 255, 0, 128])),
    ]
    rt = load_song_from_bytes(s.to_bytes())
    assert isinstance(rt, FurnaceSong)
    assert rt.samples[0].depth == 1
    assert len(rt.samples[0].raw_pending_bytes() or b"") == 1
    assert list(rt.samples[1].data) == [0, 127, -128, 0]

    # 2. 09xx / 0Fxx speed-slot tracking: 1-slot (v139+) writes slot 0 only; 2-slot writes slots 0 & 1
    dyn1 = FurnaceSong(n_rows=4, tick_hz=60.0, speeds=(6,))
    dyn1.set_effect(0, 0, 0, "0905")
    dyn1.set_effect(0, 1, 0, "0F07")
    assert [r.ticks for r in dyn1.iter_playback_rows()] == [5, 7, 7, 7]

    dyn2 = FurnaceSong(n_rows=4, tick_hz=60.0, speeds=(6, 6))
    dyn2.set_effect(0, 0, 0, "0905")
    dyn2.set_effect(0, 1, 0, "0F07")
    assert [r.ticks for r in dyn2.iter_playback_rows()] == [5, 7, 5, 7]

    # 3. Missing standard Furnace effect names
    for code, expected in (("81", "panning_left"), ("90", "set_sample_offset_high"), ("E6", "quick_legato"), ("EF", "global_fine_pitch")):
        assert dyn1.decode_effect(f"{code}00").name == expected

    # 4. Auto-enable FMFeature.has_block & N163Feature.has_extra; reject macro code 0xFF
    ins = FurnaceInstrument(
        name="Auto",
        fm=FMFeature(block=3, has_block=False),
        n163=N163Feature(per_ch_pos_len=True, ch_wave_pos=(1,) * 8, ch_wave_len=(16,) * 8, has_extra=False),
        macros=[FurnaceMacro(code=0, data=[1, 2], header_extra=b"\xaa\xbb")],
    )
    s_ins = FurnaceSong(n_rows=4)
    s_ins.instruments = [ins]
    rt_ins = load_song_from_bytes(s_ins.to_bytes())
    assert isinstance(rt_ins, FurnaceSong)
    assert rt_ins.instruments[0].fm is not None and rt_ins.instruments[0].fm.block == 3
    assert rt_ins.instruments[0].n163 is not None and rt_ins.instruments[0].n163.per_ch_pos_len is True
    assert rt_ins.instruments[0].macros[0].header_extra == b"\xaa\xbb"

    s_ins.instruments = [FurnaceInstrument(name="BadMacro", macros=[FurnaceMacro(code=0xFF, data=[1])])]
    with pytest.raises(FormatError):
        s_ins.to_bytes()

    # 5. Save-time validation raises FormatError
    bad_grov = FurnaceSong(n_rows=4)
    bad_grov.grooves = [[0]]
    with pytest.raises(FormatError):
        bad_grov.to_bytes()

    bad_ch = FurnaceSong(n_rows=4)
    bad_ch.chips = [FurnaceChip(chip_id=0x06, channels=3)]  # mismatches n_channels=5
    with pytest.raises(FormatError):
        bad_ch.to_bytes()

    bad_nan = FurnaceSong(n_rows=4)
    bad_nan.tuning = float("nan")
    with pytest.raises(FormatError):
        bad_nan.to_bytes()


# ---------------------------------------------------------------------------
# Issue #28: FamiTracker regressions
# ---------------------------------------------------------------------------


def test_ftm_engine_speed_timing_bxx_dyy_unknown_fx_and_state_sync() -> None:
    # 1. Custom engine_speed=120 with tempo=150 -> tick_hz = 0.4 * 150 = 60 Hz (NOT 120 Hz!)
    s = FTMSong(n_rows=4, engine_speed=120, speed=6, tempo=150)
    assert s.get_duration() == pytest.approx(4 * 6 / 60.0)
    # tempo=0 uses engine_speed directly (120 Hz)
    s0 = FTMSong(n_rows=4, engine_speed=120, speed=6, tempo=0)
    assert s0.get_duration() == pytest.approx(4 * 6 / 120.0)

    # 2. Same-row Bxx + Dyy: Bxx overrides Dyy to (order=xx, row=0)
    flow = FTMSong(n_rows=4, speed=6, tempo=150)
    flow.subsong.effect_columns[0] = 2
    flow.orders.append_order([0, 0, 0, 0, 0])
    flow.orders.append_order([1, 0, 0, 0, 0])
    flow.set_effect(0, 0, 0, "D02", column=0)
    flow.set_effect(0, 0, 0, "B02", column=1)
    rows = list(flow.iter_playback_rows())
    assert (rows[0].order_idx, rows[0].row) == (0, 0)
    assert (rows[1].order_idx, rows[1].row) == (2, 0)

    # 3. Unknown effect ID & raw legacy portamento-off (#07) survive roundtrip without crashing or mutating to '3'
    unk = FTMSong(n_rows=4)
    unk.set_effect(0, 0, 0, Effect("#07", 0x10))
    unk.set_effect(0, 1, 0, Effect("#63", 0x42))
    rt_unk = load_song_from_bytes(unk.to_bytes())
    assert rt_unk.get_cell(0, 0, 0).effects == (Effect("#07", 0x10),)
    assert rt_unk.get_cell(0, 1, 0).effects == (Effect("#63", 0x42),)
    assert unk.decode_effect(Effect("#07", 0x10)).name == "porta_off"

    # 4. Channel-aware decode_effect + noise vs pitch channel validation
    assert unk.decode_effect("H04", channel_id=19).name == "fds_mod_depth"
    assert unk.decode_effect("W0F", channel_id=26).name == "s5b_noise"
    with pytest.raises(ValueError):
        unk.set_note(0, 0, 0, "A-#")  # noise note rejected on Pulse 1
    with pytest.raises(ValueError):
        unk.set_note(0, 0, 3, "C-4")  # pitched note rejected on Noise

    # 5. FTMSubsong edit->save state synchronization & add_subsong highlights
    sync = FTMSong(n_rows=4, speed=6, tempo=150)
    assert isinstance(sync.subsong, FTMSubsong)
    sync.subsong.speeds = [4]
    assert sync.subsong.speed == 4
    sync.subsong.tick_hz = 48.0
    assert sync.subsong.tempo == 120
    sync.subsong.highlight_a = 3
    sync.subsong.highlight_b = 12
    sync.add_subsong("Sub1")
    assert sync.subsongs[1].highlight_a == 3 and sync.subsongs[1].highlight_b == 12
    assert sync.diff(load_song_from_bytes(sync.to_bytes())) == []

    # 6. Constructor validation & top-level FTM_INST_HOLD export
    assert FTM_INST_HOLD == 0x41
    with pytest.raises(TypeError):
        FTMSong(expansion=True)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        FTMSubsong(5, use_groove=1)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Issue #29: AHX / HVL regressions
# ---------------------------------------------------------------------------


def test_ahx_hvl_thx0_validation_timing_and_probe_bounds() -> None:
    # 1. THX\x00 with b6 bits 5-6 set still loads speed_multiplier=1 (50 Hz)
    base_v0 = bytearray((Path(__file__).parent / "fixtures" / "ahx_v0_thx0.ahx").read_bytes())
    base_v0[6] |= 0x60  # set bits 5-6 to 3
    pr = probe_bytes(bytes(base_v0))
    assert pr.supported and pr.metadata["speed_multiplier"] == 1
    s_v0 = load_song_from_bytes(bytes(base_v0))
    assert isinstance(s_v0, AHXSong)
    assert s_v0.speed_multiplier == 1 and s_v0.subsong.tick_hz == 50.0

    # 2. Post-init mutation on AHXInstrument / PListEntry / HVLSong.mixgain raises FormatError
    hvl = HVLSong(n_channels=4, n_rows=4)
    hvl.instruments = [AHXInstrument(name="Inst", plist=[PListEntry()])]
    hvl.instruments[0].filter_speed = 100
    with pytest.raises(FormatError):
        hvl.to_bytes()
    hvl.instruments[0].filter_speed = 0
    hvl.instruments[0].plist[0].note = 100
    with pytest.raises(FormatError):
        hvl.to_bytes()
    hvl.instruments[0].plist[0].note = 0
    hvl.mixgain = True  # type: ignore[assignment]
    with pytest.raises(FormatError):
        hvl.to_bytes()

    # 3. Probe rejects truncated payloads and name_ptr=0
    bad_trunc = b"THX\x01\x00\x0e\x80\x01\x00\x00\x40\x05\x01\x00\x00"
    assert not probe_bytes(bad_trunc).supported
    bad_ptr0 = bytearray(AHXSong(n_rows=4).to_bytes())
    bad_ptr0[4] = 0
    bad_ptr0[5] = 0
    assert not probe_bytes(bytes(bad_ptr0)).supported

    # 4. Same-row D02 + B02 preserves row 2; same-row F00 + F06 clears halt
    t = HVLSong(n_channels=4, n_rows=4)
    t.track_pool[1] = Track(4)
    t.track_pool[2] = Track(4)
    t.orders.set(0, 0, 1)
    t.orders.append_order([2, 0, 0, 0])
    t.orders.append_order([2, 0, 0, 0])
    t.set_effect(0, 0, 0, "D02", column=0)
    t.set_effect(0, 0, 0, "B02", column=1)
    rows_t = list(t.iter_playback_rows())
    assert (rows_t[0].order_idx, rows_t[0].row) == (0, 0)
    assert (rows_t[1].order_idx, rows_t[1].row) == (2, 2)

    f_song = HVLSong(n_channels=4, n_rows=2)
    f_song.track_pool[1] = Track(2)
    f_song.orders.set(0, 0, 1)
    f_song.set_effect(0, 0, 0, "F00", column=0)
    f_song.set_effect(0, 0, 0, "F06", column=1)
    assert [r.ticks for r in f_song.iter_playback_rows()] == [6, 6]

    # 5. Raw Effect("0", 0) in HVL normalizes to empty 0x3F step (100% byte-stable)
    raw_hvl = HVLSong(n_channels=4, n_rows=4)
    raw_hvl.track_pool[1] = Track._from_cells(4, {0: Cell("", None, None, [Effect("0", 0)])})
    raw_hvl.orders.set(0, 0, 1)
    b1 = raw_hvl.to_bytes()
    b2 = load_song_from_bytes(b1).to_bytes()
    assert b1 == b2


# ---------------------------------------------------------------------------
# Issue #30: benchmarks/scan.py CLI regression
# ---------------------------------------------------------------------------


def test_benchmarks_scan_cli_no_args_exits_nonzero() -> None:
    scan_py = Path(__file__).resolve().parents[1] / "benchmarks" / "scan.py"
    res = subprocess.run([sys.executable, str(scan_py)], capture_output=True, text=True)
    assert res.returncode != 0
    assert "usage:" in res.stderr.lower()
