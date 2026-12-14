"""Regression tests for v0.9.6 audit bug fixes (#99) and efficiency invariants (#78)."""

from __future__ import annotations

import array
import copy
import io
import zlib
from pathlib import Path

import pytest

from pulseroll import (
    A2MSong,
    BambooTrackerSong,
    BTMADPCMSample,
    BTMSequence,
    Cell,
    DMFSample,
    DMFSong,
    Effect,
    FormatError,
    FurnaceSample,
    FurnaceSong,
    GoatOrderList,
    GoatOrderStep,
    GoatTrackerSong,
    RADInstrument,
    RADRiff,
    RADSong,
    SampleBuffer,
    VT2Song,
    Wavetable,
    detect_format,
    load_song,
    load_song_from_bytes,
    probe_file,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_v096_set_cell_a2m_global_effect_subcommand_guard() -> None:
    s = A2MSong(n_rows=4)
    s.set_effect(0, 0, 0, "ZC2")
    with pytest.raises(ValueError, match="global effect"):
        s.set_cell(0, 0, 0, effects=["Z01"])
    # Same global subcommand family is allowed
    s.set_cell(0, 0, 0, effects=["ZD1"])
    assert s.get_cell(0, 0, 0).effects[0] is not None
    assert s.get_cell(0, 0, 0).effects[0].raw() == "ZD1"

    s.set_effect(0, 1, 0, "&04")
    with pytest.raises(ValueError, match="global effect"):
        s.set_cell(0, 1, 0, effects=["&20"])
    s.set_cell(0, 1, 0, effects=["&12"])
    assert s.get_cell(0, 1, 0).effects[0] is not None
    assert s.get_cell(0, 1, 0).effects[0].raw() == "&12"


def test_v096_goattracker_order_matrix_halt_and_loop_prefix_skip() -> None:
    # 1. append_order() and _ensure_step() preserve halting order lists (loop_step == len(steps))
    gt = GoatTrackerSong(n_channels=3, n_rows=8)
    gt.order_lists[0][0] = GoatOrderList(steps=[GoatOrderStep(0), GoatOrderStep(1)], loop_step=2)  # halt
    gt.order_lists[0][1] = GoatOrderList(steps=[GoatOrderStep(0)], loop_step=1)  # shorter halt
    gt.order_lists[0][2] = GoatOrderList(steps=[GoatOrderStep(0)], loop_step=0)  # looping
    from pulseroll.formats.goattracker.codec import build_subsong_orders

    mat, restart = build_subsong_orders(gt.order_lists[0], n_channels=3)
    gt.subsongs[0].orders = mat
    gt.subsongs[0].restart_order = restart

    # _ensure_step via orders.set on shorter halting channel 1 preserves halt
    gt.orders.set(1, 1, 2)
    assert gt.order_lists[0][1].loop_step == len(gt.order_lists[0][1].steps) == 2

    # append_order preserves halting on ch 0 & 1 and looping on ch 2
    gt.orders.append_order([0, 0, 0])
    assert gt.order_lists[0][0].loop_step == len(gt.order_lists[0][0].steps) == 3
    assert gt.order_lists[0][1].loop_step == len(gt.order_lists[0][1].steps) == 3
    assert gt.order_lists[0][2].loop_step == 0

    # 2. remove_order(order_idx) preserves loop_prefix_skip when order_idx < loop_step
    gt2 = GoatTrackerSong(n_channels=3, n_rows=8)
    gt2.order_lists[0][0] = GoatOrderList(
        steps=[GoatOrderStep(0), GoatOrderStep(1), GoatOrderStep(2, repeat=2, transpose=3)],
        loop_step=2,
        loop_prefix_skip=1,
    )
    gt2.order_lists[0][1] = GoatOrderList(steps=[GoatOrderStep(0), GoatOrderStep(1), GoatOrderStep(2)], loop_step=0)
    gt2.order_lists[0][2] = GoatOrderList(steps=[GoatOrderStep(0), GoatOrderStep(1), GoatOrderStep(2)], loop_step=0)
    mat2, restart2 = build_subsong_orders(gt2.order_lists[0], n_channels=3)
    gt2.subsongs[0].orders = mat2
    gt2.subsongs[0].restart_order = restart2

    gt2.orders.remove_order(0)  # order_idx=0 < loop_step=2 -> shifts to loop_step=1, preserves loop_prefix_skip=1
    assert gt2.order_lists[0][0].loop_step == 1
    assert gt2.order_lists[0][0].loop_prefix_skip == 1

    gt2.orders.remove_order(1)  # removing the loop target itself clears loop_prefix_skip
    assert gt2.order_lists[0][0].loop_prefix_skip == 0


def test_v096_bambootracker_copy_detach_and_prop_id_validation() -> None:
    # 1. BTMADPCMSample.root_delta_n exact preservation on copy() (16384 must not round to 16383)
    smp = BTMADPCMSample(index=0, root_delta_n=16384, raw_adpcm=b"\x00" * 32)
    btm = BambooTrackerSong()
    btm.samples.append(smp)
    dup = btm.copy()
    assert dup.samples[0].root_delta_n == 16384
    assert btm.diff(dup) == []

    # 2. Detached BTMSubsong clears _owner after remove_subsong()
    btm2 = BambooTrackerSong()
    btm2.add_subsong("Sub1")
    detached = btm2.subsongs[1]
    btm2.remove_subsong(1)
    orig_hl_a = btm2.highlight_a
    detached.highlight_a = 12
    assert btm2.highlight_a == orig_hl_a

    # 3. serialize_btm() raises FormatError (not ValueError/TypeError) on non-int or bool prop_id
    btm3 = BambooTrackerSong()
    bad_seq = BTMSequence(prop_id=0x02, index=0, data=[0])
    bad_seq.prop_id = "bad"  # type: ignore[assignment]
    btm3.properties.sequences[(0x02, 0)] = bad_seq
    with pytest.raises(FormatError):
        btm3.to_bytes()

    bool_seq = BTMSequence(prop_id=0x02, index=0, data=[0])
    bool_seq.prop_id = True  # type: ignore[assignment]
    btm3.properties.sequences[(0x02, 0)] = bool_seq
    with pytest.raises(FormatError):
        btm3.to_bytes()


def test_v096_vt2_copy_track_from_self_preserves_cell_env_orn() -> None:
    s = VT2Song(n_rows=8)
    s.set_note(0, 0, 0, "C-4", instrument=0)
    s.set_cell_ornament(0, 0, 0, 2)
    s.cell_env_orn[(0, 0, 0)] = (0xA, 2)
    s.copy_track_from(s, 0, 0, 0, 0)
    assert s.cell_env_orn[(0, 0, 0)] == (0xA, 2)


def test_v096_rad_riff_cleanup_and_retrigger_off_guard() -> None:
    # 1. remove_unused_instruments() drops empty riff cells & empty riffs so to_bytes() succeeds
    s = RADSong()
    # Instruments at 1-based slots 1 and 3 (0-based 0 and 2); 0-based 1 is dangling and collides with remapped slot 1
    s.instruments = [RADInstrument(index=1, name="UsedA"), RADInstrument(index=3, name="UsedB")]
    s.set_note(0, 0, 0, "C-4", instrument=0)
    s.set_note(0, 1, 0, "E-4", instrument=2)
    s.riffs[(0, 0)] = RADRiff(cells={(0, 0): Cell(instrument=1)})
    s.instruments[0].riff = RADRiff(cells={(0, 0): Cell(instrument=1)})
    s.remove_unused_instruments()
    assert (0, 0) not in s.riffs
    assert s.instruments[0].riff is None
    raw = s.to_bytes()
    assert load_song_from_bytes(raw).diff(s) == []

    # 2. copy_track_from() does not propagate retrigger flag onto note="off"
    s2 = RADSong()
    s2.set_note(0, 0, 0, "off")
    s2.retrigger_cells[0] = {(0, 0)}  # stale corrupt flag on source
    s2.copy_track_from(s2, 0, 0, 1, 0)
    assert (0, 1) not in s2.retrigger_cells.get(0, set())


def test_v096_copy_diff_clean_across_all_golden_fixtures() -> None:
    fixtures = sorted(p for p in FIXTURES_DIR.iterdir() if p.is_file())
    assert len(fixtures) >= 33
    for path in fixtures:
        song = load_song(path)
        dup = song.copy()
        assert song.diff(dup) == [], f"song.diff(song.copy()) not empty for {path.name}"
        assert song.to_bytes() == dup.to_bytes(), f"copied bytes diverged for {path.name}"


class _CountingStream:
    def __init__(self, payload: bytes, *, seekable: bool = True, offset: int = 0) -> None:
        self._buf = io.BytesIO(payload)
        self._buf.seek(offset)
        self._seekable = seekable
        self.bytes_read = 0

    def read(self, n: int = -1) -> bytes:
        chunk = self._buf.read(n)
        self.bytes_read += len(chunk)
        return chunk

    def seekable(self) -> bool:
        return self._seekable

    def tell(self) -> int:
        return self._buf.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        if not self._seekable:
            raise OSError("Stream is not seekable")
        return self._buf.seek(pos, whence)


def test_v096_bounded_head_peek_on_large_fur_and_dmf() -> None:
    # Build >1 MiB uncompressed Furnace module
    fur = FurnaceSong()
    fur.samples.append(FurnaceSample(name="big", depth=16, data=array.array("h", [0] * 600_000)))
    fur_raw = zlib.decompress(fur.to_bytes())
    assert len(fur_raw) > 1_000_000

    prefix = b"PREFIX1234"
    s1 = _CountingStream(prefix + fur_raw, seekable=True, offset=len(prefix))
    assert detect_format(s1) == "fur"
    assert s1.bytes_read <= 4096
    assert s1.tell() == len(prefix)

    s2 = _CountingStream(prefix + fur_raw, seekable=True, offset=len(prefix))
    res = probe_file(s2)
    assert res.detected_format == "fur"
    assert res.supported is True
    assert s2.bytes_read <= 4096
    assert s2.tell() == len(prefix)

    # Build >1 MiB uncompressed DefleMask module
    dmf = DMFSong()
    dmf.samples.append(DMFSample(name="big", depth=16, data=array.array("h", [0] * 600_000)))
    dmf_raw = zlib.decompress(dmf.to_bytes())
    assert len(dmf_raw) > 1_000_000

    s3 = _CountingStream(dmf_raw, seekable=True)
    assert detect_format(s3) == "dmf"
    assert s3.bytes_read <= 4096
    assert s3.tell() == 0

    s4 = _CountingStream(dmf_raw, seekable=True)
    res_dmf = probe_file(s4)
    assert res_dmf.detected_format == "dmf"
    assert res_dmf.supported is True
    assert s4.bytes_read <= 4096
    assert s4.tell() == 0


def test_v096_non_seekable_stream_probe_and_detect() -> None:
    fur_raw = zlib.decompress(FurnaceSong().to_bytes())
    ns1 = _CountingStream(fur_raw, seekable=False)
    assert detect_format(ns1) == "fur"

    ns2 = _CountingStream(fur_raw, seekable=False)
    res = probe_file(ns2)
    assert res.detected_format == "fur"
    assert res.supported is True


def test_v096_fast_copy_isolation_core_containers() -> None:
    # Frozen Effect returns self
    fx = Effect("04", 0x23)
    assert copy.copy(fx) is fx
    assert copy.deepcopy(fx) is fx

    # SampleBuffer / Wavetable mutation isolation
    sb = SampleBuffer(name="s", depth=16, data=array.array("h", [1, 2, 3]))
    sb2 = copy.deepcopy(sb)
    sb2.data[0] = 99
    assert sb.data[0] == 1

    wt = Wavetable(width=4, max_val=15, data=[0, 5, 10, 15])
    wt2 = copy.deepcopy(wt)
    wt2.data[1] = 12
    assert wt.data[1] == 5

    # RAD order_jumps shared identity preserved in copy and isolated from original
    rad = RADSong()
    rad.subsong.orders.append_order([0] * 9)
    rad.order_jumps[1] = 0
    rad2 = rad.copy()
    rad2.order_jumps[0] = 1
    assert 0 not in rad.order_jumps
    assert rad2.subsong.orders._order_jumps is rad2.order_jumps  # type: ignore[attr-defined]


def test_v096_sparse_iter_cells_matches_full_filter() -> None:
    song = FurnaceSong(n_rows=16)
    song.set_cell(0, 0, 0, note="C-4", instrument=0, effects=["0423"])
    song.set_cell(0, 7, 2, note="E-4", volume=0x40)
    song.set_cell(0, 15, 1, note="off")

    for materialize in (False, True):
        if materialize:
            _ = song.subsong.get_track(0, 0).cells  # type: ignore[union-attr]
        sparse_nonempty = list(song.iter_cells(order_only=True, include_empty=False))
        filtered_full = [
            cv
            for cv in song.iter_cells(order_only=True, include_empty=True)
            if not (cv.note == "" and cv.instrument is None and cv.volume is None and not cv.effects)
        ]
        assert sparse_nonempty == filtered_full
