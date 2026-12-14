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

