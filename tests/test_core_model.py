"""Unit tests for the Phase 0 core chip-tracker data model (Issue #3)."""

from __future__ import annotations

import pickle
from typing import BinaryIO

import pytest

from pulseroll import (
    Cell,
    CellView,
    Effect,
    EffectInfo,
    EffectView,
    OrderMatrix,
    PlaybackRowView,
    RowView,
    Song,
    SongDifference,
    SongView,
    SubsongView,
    Track,
    merge_xy,
    parse_effect_text,
    split_xy,
)


class _DummySong(Song):
    FORMAT_NAME = "dummy"
    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    MIN_SEMITONE = 0
    MAX_SEMITONE = 119
    MIN_VOLUME = 0
    MAX_VOLUME = 15
    GLOBAL_EFFECT_CODES = frozenset({"B", "D", "F"})

    def load(self, source: str | bytes | BinaryIO, *, filename: str = "") -> None:  # type: ignore[override]
        pass

    def to_bytes(self) -> bytes:
        return b"DUMMY"


class _SharedPoolSong(_DummySong):
    FORMAT_NAME = "shared_dummy"
    MIN_VOLUME = None
    MAX_VOLUME = None
    IMMUTABLE_SHARED_TRACK_ZERO = True

    def __init__(self) -> None:
        super().__init__(n_channels=4, n_rows=16, shared_track_pool=True, supports_transposes=True)
        self.subsong.tracks[0][1] = Track(16)
        self.subsong.orders.set(0, 0, 1)
        self.subsong.orders.set(0, 1, 1)


def test_slots_enforced_on_cells_and_views() -> None:
    cell = Cell("C-4", 0, 15, (Effect("F", 6),))
    assert not hasattr(cell, "__dict__")
    for obj in (
        Effect("F", 6),
        EffectInfo("F06", "F", 6, 0, 6),
        EffectView(0, 0, 0, 0, "F", 6, "F06"),
        CellView(0, 0, 0, 0, "C-4", 0, 15, ()),
        RowView(0, 0, ()),
        PlaybackRowView(0, 0, 0, 0, 0.0, 0.1, 6, 60.0),
        SubsongView(0, "", 1, 64, 4, 60.0, (6,), (1,)),
        SongView("dummy", "", "", "", "", 1, 4),
        SongDifference("song", (), "title", "a", "b"),
        Track(16),
        OrderMatrix(4),
    ):
        assert not hasattr(obj, "__dict__"), f"{type(obj).__name__} should use __slots__"


def test_effect_value_and_text_helpers() -> None:
    assert split_xy(0x8A) == (8, 10)
    assert merge_xy(8, 10) == 0x8A

    fx = Effect("04", 0x81)
    assert fx.code == "04"
    assert fx.param == 0x81
    assert fx.x == 8 and fx.y == 1
    assert fx.raw() == "0481"

    fx_no_param = Effect("01", None)
    assert fx_no_param.x is None and fx_no_param.y is None
    assert fx_no_param.raw() == "01.."

    assert parse_effect_text("f06", code_width=1) == Effect("F", 6)
    assert parse_effect_text("0481", code_width=2) == Effect("04", 0x81)
    assert parse_effect_text("01..", code_width=2, allow_missing_param=True) == Effect("01", None)

    with pytest.raises(TypeError):
        Effect("F", True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        parse_effect_text("01..", code_width=2, allow_missing_param=False)


def test_lazy_sparse_track_stays_unmaterialized_during_scans_and_edits() -> None:
    track = Track._from_cells(256, {12: Cell("C-4", 0), 2: Cell("E-4", 1)})
    assert not track.is_materialized
    assert [row for row, _ in track.iter_nonempty()] == [2, 12]
    assert track.peek_cell(0).is_empty()
    assert track.peek_cell(2).note == "E-4"
    assert not track.is_materialized

    # Setting a cell and copying keep it lazy
    track.set_cell(5, Cell("G-4", 2))
    assert not track.is_materialized
    copied = track.copy()
    assert not copied.is_materialized
    assert copied == track

    # Pickling preserves laziness and contents
    restored = pickle.loads(pickle.dumps(track))
    assert not restored.is_materialized
    assert restored == track

    # Accessing .cells materializes once
    dense = track.cells
    assert track.is_materialized
    assert len(dense) == 256
    assert dense[5].note == "G-4"
    assert dense[0].is_empty()


def test_order_matrix_indexing_and_transposes() -> None:
    om = OrderMatrix(4, [[0, 1, 2, 3], [4, 5, 6, 7]])
    assert len(om) == 2
    assert om[0][2] == 2
    assert om[1, 3] == 7
    om[1, 3] = 9
    assert om[1, 3] == 9
    assert om.channel_order(3) == (3, 9)
    assert om.get_transpose(0, 0) == 0
    with pytest.raises(NotImplementedError):
        om.set_transpose(0, 0, 12)

    om_tr = OrderMatrix(2, [[1, 2]], transposes=[[0, -12]])
    assert om_tr.has_transposes
    assert om_tr.get_transpose(0, 1) == -12
    om_tr.set_transpose(0, 0, 7)
    assert om_tr.get_transpose(0, 0) == 7
    idx = om_tr.duplicate_order(0)
    assert idx == 1
    assert om_tr.get_transpose(1, 0) == 7
    om_tr.remove_order(0)
    assert len(om_tr) == 1
    with pytest.raises(ValueError):
        om_tr.remove_order(0)


def test_song_uniform_coordinates_multi_fx_and_if_occupied() -> None:
    song = _DummySong(n_channels=4, n_rows=16)
    song.subsong.effect_columns = [2, 2, 1, 1]
    song.instruments = ["lead", "bass", "unused"]

    # Uniform (order_idx, row, channel)
    song.set_note(0, 4, 1, "C-4", instrument=0, volume=12, effect="481", column=0)
    cv = song.get_cell(0, 4, 1)
    assert (cv.order_idx, cv.row, cv.channel) == (0, 4, 1)
    assert cv.note == "C-4"
    assert cv.instrument == 0
    assert cv.volume == 12
    assert cv.get_effect(0) == Effect("4", 0x81)
    # Track stays lazy!
    tr = song.get_track_at(0, 1)
    assert tr is not None and not tr.is_materialized

    # Variable effect columns & if_occupied policies
    with pytest.raises(ValueError, match="already occupied"):
        song.set_effect(0, 4, 1, "F06", column=0, if_occupied="raise")

    written = song.set_effect(0, 4, 1, "F06", column=0, if_occupied="free_column")
    assert written == (1, 1)
    assert song.get_cell(0, 4, 1).effects == (Effect("4", 0x81), Effect("F", 0x06))

    # Global effect protected from accidental replacement by different command
    with pytest.raises(ValueError, match="global effect"):
        song.set_effect(0, 4, 1, "444", column=1, if_occupied="replace")

    # free_channel finds channel 2, column 0 when channel 1's columns are full
    written2 = song.set_effect(0, 4, 1, "B00", column=0, if_occupied="free_channel")
    assert written2 == (2, 0)

    # clear_channel_notes preserves global effects by default
    song.clear_channel_notes(1, preserve_global_effects=True)
    after = song.get_cell(0, 4, 1)
    assert after.note == "" and after.instrument is None and after.volume is None
    assert after.effects == (None, Effect("F", 0x06))

    # Iterators & views stay lazy
    fx_views = list(song.iter_effects(decoded=True))
    assert [(v.order_idx, v.row, v.channel, v.column, v.raw) for v in fx_views] == [
        (0, 4, 1, 1, "F06"),
        (0, 4, 2, 0, "B00"),
    ]
    assert not tr.is_materialized


def test_multi_subsong_transpose_cleanup_and_shared_pool() -> None:
    song = _DummySong(n_channels=2, n_rows=8)
    song.instruments = ["i0", "i1", "i2"]
    song.set_note(0, 0, 0, "C-4", instrument=2)
    # Duplicate order row 0 -> both order 0 and 1 point to track 0
    song.orders.duplicate_order(0)

    # Transposing must NOT double-transpose track 0!
    song.transpose(12)
    assert song.get_cell(0, 0, 0).note == "C-5"
    assert song.get_cell(1, 0, 0).note == "C-5"

    # Multi-subsong isolation
    sub1 = song.add_subsong("Boss")
    assert sub1 == 1
    song.set_note(0, 1, 1, "D-4", instrument=1, subsong=1)
    assert song.get_cell(0, 1, 1, subsong=0).note == ""
    assert song.get_cell(0, 1, 1, subsong=1).note == "D-4"
    assert song.get_used_instruments(subsong=0) == [2]
    assert song.get_used_instruments(subsong=1) == [1]

    # Remove unused instruments compacts [i1, i2] -> [0, 1] and renumbers cells across all subsongs
    remap = song.remove_unused_instruments()
    assert remap == {1: 0, 2: 1}
    assert song.instruments == ["i1", "i2"]
    assert song.get_cell(0, 0, 0, subsong=0).instrument == 1
    assert song.get_cell(0, 1, 1, subsong=1).instrument == 0

    # Shared track pool behavior (AHX/HVL model)
    shared = _SharedPoolSong()
    with pytest.raises(ValueError, match="immutable empty track"):
        shared.set_note(0, 0, 2, "C-4")  # channel 2 points to track 0
    with pytest.raises(NotImplementedError):
        shared.set_volume(0, 0, 0, 10)  # no volume column
    shared.set_note(0, 0, 0, "C-4", instrument=0)
    # Channel 1 also references shared track 1 -> transpose must apply ONCE!
    shared.transpose(5)
    assert shared.get_cell(0, 0, 0).note == "F-4"
    assert shared.get_cell(0, 0, 1).note == "F-4"

    # Unused tracks removed cleanly while preserving track 0
    shared.subsong.tracks[0][9] = Track(16)
    tr_remap = shared.remove_unused_tracks()
    assert tr_remap == {(None, 0): 0, (None, 1): 1}
    assert sorted(shared.subsong.tracks[0]) == [0, 1]

    # ASCII dump & pickle
    ascii_text = shared.to_ascii()
    assert "SHARED_DUMMY" in ascii_text
    assert "F-4" in ascii_text
    roundtripped = pickle.loads(pickle.dumps(song))
    assert roundtripped.get_cell(0, 0, 0, subsong=0).note == "C-5"
    assert roundtripped.get_cell(0, 1, 1, subsong=1).note == "D-4"


def test_audit_regressions_core_model_atomicity_and_invariants() -> None:
    from pulseroll import CellView, OrderMatrix, parse_effect_text

    # parse_effect_text rejects signed/spaced hex params and whitespace inside multi-char codes
    for bad in ("F+5", "F 5", "0 12"):
        with pytest.raises(ValueError):
            parse_effect_text(bad, code_width=2 if bad == "0 12" else 1)

    # CellView.get_effect validates column like Cell.get_effect
    cv = CellView(0, 0, 0, 0, "C-4", 0, None, (Effect("F", 6),))
    with pytest.raises(TypeError):
        cv.get_effect(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        cv.get_effect(-1)

    # OrderMatrix rejects empty rows
    with pytest.raises(ValueError, match="at least one order"):
        OrderMatrix(4, rows=[])

    # set_note atomicity: failed effect leaves note/instrument/volume untouched
    s = _DummySong(n_channels=2, n_rows=8)
    s.set_effect(0, 0, 0, "F06")
    with pytest.raises(ValueError, match="global effect"):
        s.set_note(0, 0, 0, "C-4", instrument=0, effect="401")
    assert s.get_cell(0, 0, 0).note == ""
    assert s.get_cell(0, 0, 0).instrument is None

    # set_effect(if_occupied="free_channel") skips shorter tracks
    s2 = _DummySong(n_channels=3, n_rows=8)
    s2.subsong.set_track(0, 0, Track(16))
    s2.subsong.set_track(1, 0, Track(4))
    s2.subsong.set_track(2, 0, Track(16))
    s2.set_effect(0, 10, 0, "F06")
    assert s2.set_effect(0, 10, 0, "401", if_occupied="free_channel") == (2, 0)

    # get_used_instruments(scope="order", order="first_use") scans chronologically (row, ch)
    s3 = _DummySong(n_channels=2, n_rows=8)
    s3.set_note(0, 0, 1, "C-4", instrument=5)
    s3.set_note(0, 4, 0, "E-4", instrument=2)
    assert s3.get_used_instruments(scope="order", order="first_use") == [5, 2]

    # remove_unused_instruments preserves out-of-range orphan instrument references
    s4 = _DummySong(n_channels=2, n_rows=8)
    s4.instruments = ["i0", "i1"]
    s4.set_note(0, 0, 0, "C-4", instrument=0)
    s4.set_note(0, 1, 0, "D-4", instrument=5)
    s4.remove_unused_instruments()
    assert s4.get_cell(0, 1, 0).instrument == 5

    # remove_subsong(0) keeps active subsong pointing at the same subsong
    s5 = _DummySong(n_channels=2, n_rows=4)
    s5.add_subsong("B")
    s5.add_subsong("C")
    s5.select_subsong(1)
    assert s5.subsong.name == "B"
    s5.remove_subsong(0)
    assert s5.current_subsong == 0
    assert s5.subsong.name == "B"

    # transpose(0, subsong=999) validates arguments before returning early
    with pytest.raises(ValueError):
        s5.transpose(0, subsong=999)


def test_transpose_on_zero_order_subsong_raises_for_explicit_orders() -> None:
    from pulseroll import GoatTrackerSong

    gt = GoatTrackerSong()
    for ol in gt.order_lists[0]:
        ol.steps.clear()
    # orders=None or orders=[] are harmless no-ops on 0-order subsongs
    gt.transpose(1)
    gt.transpose(1, orders=[])
    # Explicit order index on 0-order subsong must raise ValueError
    with pytest.raises(ValueError, match="no order entries"):
        gt.transpose(1, orders=[0])


# regression #229
def test_transpose_skips_percussion_across_all_formats_and_clones_shared_tracks() -> None:
    from pulseroll import (
        A2MSong,
        BambooTrackerSong,
        DMF_SYSTEM_GENESIS,
        DMF_SYSTEM_NES,
        DMFSong,
        FTMSong,
        FurnaceChip,
        FurnaceSong,
        LSDJInstrument,
        LSDJSong,
        UGESong,
    )

    # 1. FTMSong skips DPCM ch 4 (and Noise ch 3) by default, transposes ch 0..2
    ftm = FTMSong(n_rows=8)
    ftm.set_note(0, 0, 0, "C-4")
    ftm.set_note(0, 0, 4, "E-3")  # DPCM keymap note
    ftm.transpose(+2)
    assert ftm.get_cell(0, 0, 0).note == "D-4"
    assert ftm.get_cell(0, 0, 4).note == "E-3"
    # Explicit channels=[4] still transposes DPCM intentionally
    ftm.transpose(+2, channels=[4])
    assert ftm.get_cell(0, 0, 4).note == "F#3"

    # 2. FurnaceSong skips NES Noise/DPCM (3, 4) and GB CH4 Noise (8)
    fur = FurnaceSong(chips=[FurnaceChip(0x06, 5), FurnaceChip(0x04, 4)], n_rows=8)
    fur.set_note(0, 0, 0, "C-4")  # NES Pulse 1
    fur.set_note(0, 0, 3, "A-4")  # NES Noise
    fur.set_note(0, 0, 4, "E-3")  # NES DPCM
    fur.set_note(0, 0, 5, "C-4")  # GB Pulse 1
    fur.set_note(0, 0, 8, "A-5")  # GB Noise
    fur.transpose(+2)
    assert fur.get_cell(0, 0, 0).note == "D-4"
    assert fur.get_cell(0, 0, 3).note == "A-4"
    assert fur.get_cell(0, 0, 4).note == "E-3"
    assert fur.get_cell(0, 0, 5).note == "D-4"
    assert fur.get_cell(0, 0, 8).note == "A-5"

    # 3. DMFSong skips Genesis PSG Noise (ch 9) and NES Noise/DPCM (ch 3, 4)
    dmf_gen = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=8)
    dmf_gen.set_note(0, 0, 0, "C-4")
    dmf_gen.set_note(0, 0, 9, "C-5")
    dmf_gen.transpose(+2)
    assert dmf_gen.get_cell(0, 0, 0).note == "D-4"
    assert dmf_gen.get_cell(0, 0, 9).note == "C-5"

    dmf_nes = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8)
    dmf_nes.set_note(0, 0, 0, "C-4")
    dmf_nes.set_note(0, 0, 3, "C-4")
    dmf_nes.set_note(0, 0, 4, "E-3")
    dmf_nes.transpose(+2)
    assert dmf_nes.get_cell(0, 0, 0).note == "D-4"
    assert dmf_nes.get_cell(0, 0, 3).note == "C-4"
    assert dmf_nes.get_cell(0, 0, 4).note == "E-3"

    # 4. BambooTrackerSong skips YM2608 Rhythm channels 9..14
    btm = BambooTrackerSong(n_rows=8)
    btm.set_note(0, 0, 0, "C-4")
    btm.set_note(0, 0, 9, "C-4")
    btm.transpose(+2)
    assert btm.get_cell(0, 0, 0).note == "D-4"
    assert btm.get_cell(0, 0, 9).note == "C-4"

    # 5. A2MSong skips OPL3 percussion channels 15..19 when percussion_mode=True
    a2m = A2MSong(n_rows=8, n_channels=20)
    a2m.percussion_mode = True
    a2m.set_note(0, 0, 0, "C-4")
    a2m.set_note(0, 0, 15, "C-4")
    a2m.transpose(+2)
    assert a2m.get_cell(0, 0, 0).note == "D-4"
    assert a2m.get_cell(0, 0, 15).note == "C-4"

    # 6. Shared-track clone-on-write: UGE pattern 0 shared between Duty 1 (ch 0) & Noise (ch 3)
    uge = UGESong(title="SharedPat0")
    uge.orders.set(0, 0, 0)
    uge.orders.set(0, 3, 0)  # ch 0 and ch 3 point to SAME track 0!
    uge.set_cell(0, 0, 0, note="C-4", instrument=0)
    uge.transpose(+2)
    assert uge.get_cell(0, 0, 0).note == "D-4"
    assert uge.get_cell(0, 0, 3).note == "C-4"  # Noise track untouched via clone-on-write!
    assert uge.orders.get(0, 0) != uge.orders.get(0, 3)

    # 7. Shared-track clone-on-write on LSDJSong when melodic ch 0 & skipped Noise ch 3 share a phrase
    lsdj = LSDJSong(name="SHAREDPH")
    lsdj.instruments[0] = LSDJInstrument(name="PU", instrument_type="pulse")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_song_chain(0, 3, 1)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_chain_step(1, 0, 0)  # Both chains share phrase 0!
    lsdj.set_cell(0, 0, 0, note="C-5", instrument=0)
    lsdj.transpose(+2)
    assert lsdj.get_cell(0, 0, 0).note == "D-5"
    assert lsdj.get_cell(0, 0, 3).note == "C-5"


# regression #229
def test_diff_and_cell_eq_normalize_list_vs_tuple_effects() -> None:
    from pulseroll import Effect, FTMSong

    a = FTMSong(n_rows=4)
    a.set_cell(0, 0, 0, note="C-4", effects=[Effect("4", 0x42)])
    b = a.copy()
    # Mutating cell.effects directly to a list must NOT cause false diffs!
    c0 = b.subsongs[0].tracks[0][0].peek_cell(0)
    c0.effects = [Effect("4", 0x42)]  # type: ignore[assignment]
    assert a.diff(b) == []

    a2 = FTMSong(n_rows=4)
    a2.set_cell(0, 0, 0, note="C-4")
    b2 = a2.copy()
    b2.subsongs[0].tracks[0][0].peek_cell(0).effects = []  # type: ignore[assignment]
    assert a2.diff(b2) == []
    assert Cell(note="C-4", effects=()) == b2.subsongs[0].tracks[0][0].peek_cell(0)


# regression #234
def test_cell_copy_normalizes_and_detaches_mutated_list_effects() -> None:
    from pulseroll import Effect

    fx = Effect("4", 0x42)
    c = Cell(note="C-4")
    c.effects = [fx]  # type: ignore[assignment]
    clone = c.copy()
    c.effects.clear()  # type: ignore[attr-defined]
    assert isinstance(clone.effects, tuple)
    assert clone.effects == (fx,)


# regression #235
def test_song_to_ascii_orders_rows_channels_filtering() -> None:
    from pulseroll import ArkosSong, FTMSong, LSDJSong, VT2Song

    ftm = FTMSong(n_rows=8, title="AsciiDemo")
    ftm.orders.append_order([1, 1, 1, 1, 1])
    ftm.orders.append_order([2, 2, 2, 2, 2])
    for ch in range(5):
        ftm.subsongs[0].tracks[ch][1] = Track(8)
        ftm.subsongs[0].tracks[ch][2] = Track(8)
    ftm.set_note(0, 0, 0, "C-4")
    ftm.set_note(0, 4, 2, "E-4")
    ftm.set_note(1, 2, 0, "G-4")
    ftm.set_note(1, 5, 1, "A-4")
    ftm.set_note(2, 7, 4, "C-5")

    # 1. Single int filters + slice preserving real hex row indices
    out1 = ftm.to_ascii(orders=1, rows=slice(2, 6), channels=[0, 1])
    assert "Channels: ch 0,1 | Orders: 1/3 | Rows: 2:6" in out1
    assert "=== Order 01 [01 01] ===" in out1
    assert "=== Order 00" not in out1
    assert "02 | G-4" in out1
    assert "05 | " in out1 and "A-4" in out1
    assert "00 | " not in out1 and "06 | " not in out1

    # 2. Sequence / range orders, channels, and stepped/explicit rows
    out2 = ftm.to_ascii(orders=[2, 0], rows=[0, 7], channels=range(0, 5, 4), include_headers=False)
    lines2 = out2.splitlines()
    assert lines2[0] == "=== Order 02 [02 02] ==="
    assert any(ln.startswith("07 | ") and "C-5" in ln for ln in lines2)
    assert any(ln == "=== Order 00 [00 00] ===" for ln in lines2)
    assert any(ln.startswith("00 | C-4") for ln in lines2)
    assert "FTM -" not in out2

    # 3. Single channel int filter matches CLI header formatting
    out_ch = ftm.to_ascii(orders=0, channels=2, rows=range(4, 6))
    assert "Channels: ch 2 | Orders: 1/3 | Rows: 4,5" in out_ch
    assert "04 | E-4" in out_ch

    # 4. order_only=False supports channels & rows, rejects orders
    out_all = ftm.to_ascii(order_only=False, channels=0, rows=slice(0, 3))
    assert "--- Track ch0:00 (8 rows) ---" in out_all
    assert "--- Track ch1:" not in out_all
    assert "02 | G-4" in out_all
    assert "03 | " not in out_all
    with pytest.raises(ValueError, match="order_only=False"):
        ftm.to_ascii(order_only=False, orders=0)

    # 5. Multi-subsong support
    sub1_idx = ftm.add_subsong(name="Second")
    ftm.set_note(0, 1, 0, "F-4", subsong=sub1_idx)
    out_sub = ftm.to_ascii(subsong=sub1_idx, orders=0, rows=slice(1, 3), channels=0)
    assert "[1: Second]" in out_sub
    assert "01 | F-4" in out_sub
    assert "00 | " not in out_sub

    # 6. LSDJ, VT2 (variable length slice clamping), and Arkos
    lsdj = LSDJSong(name="ASCII")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_cell(0, 2, 0, note="D-5", instrument=0)
    lsdj_out = lsdj.to_ascii(orders=0, rows=slice(2, 4), channels=0)
    assert "02 | D-5" in lsdj_out and "00 | " not in lsdj_out

    vt2 = VT2Song(n_rows=6, title="VT2A")
    vt2.set_note(0, 5, 0, "C-4")
    vt2_out = vt2.to_ascii(orders=0, rows=slice(4, 100), channels=[0, 2])
    assert "05 | C-4" in vt2_out and "03 | " not in vt2_out

    aks = ArkosSong(n_rows=8, title="AKSA")
    aks.set_note(0, 3, 1, "A-5", instrument=1)
    aks_out = aks.to_ascii(orders=0, rows=[3], channels=1)
    assert "03 | A-5" in aks_out

    # 7. Validation errors
    with pytest.raises(ValueError, match="order"):
        ftm.to_ascii(orders=99)
    with pytest.raises(ValueError, match="order"):
        ftm.to_ascii(orders=[-1])
    with pytest.raises(ValueError, match="channel"):
        ftm.to_ascii(channels=99)
    with pytest.raises(ValueError, match="empty"):
        ftm.to_ascii(channels=[])
    with pytest.raises(ValueError, match="row"):
        ftm.to_ascii(rows=[99])
    with pytest.raises(ValueError, match="row"):
        ftm.to_ascii(rows=[-1])
    with pytest.raises(ValueError, match="step"):
        ftm.to_ascii(rows=slice(0, 4, 0))
    with pytest.raises(TypeError, match="bool"):
        ftm.to_ascii(orders=True)
    with pytest.raises(TypeError, match="bool"):
        ftm.to_ascii(channels=False)
    with pytest.raises(TypeError, match="slice or sequence"):
        ftm.to_ascii(rows=0)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="int or sequence"):
        ftm.to_ascii(orders="0")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="int or sequence"):
        ftm.to_ascii(channels="0")  # type: ignore[arg-type]

