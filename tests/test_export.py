"""Tests for structured dict/JSON export (Song.to_dict / Song.to_json, #86)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from pulseroll import (
    DICT_SCHEMA_VERSION,
    A2MSong,
    AHXSong,
    BambooTrackerSong,
    DMFSong,
    Effect,
    FTMSong,
    FurnaceChip,
    FurnaceSong,
    GoatTrackerSong,
    HVLSong,
    RADSong,
    RawBlock,
    SampleBuffer,
    Song,
    VT2Song,
    Wavetable,
    load_song,
    probe_file,
    song_to_dict,
    song_to_json,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _make_all_10_songs() -> list[tuple[str, Song]]:
    fur = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=8, title="Fur Demo", author="Tester")
    fur.set_cell(0, 0, 0, note="C-4", instrument=0, volume=15, effects=[Effect("04", 0x37)])
    fur.set_note(0, 4, 0, "off")

    ftm = FTMSong(n_rows=8, title="FTM Demo")
    ftm.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    ftm.set_note(0, 4, 0, "cut")

    ahx = AHXSong(n_rows=8, title="AHX Demo")
    ahx.subsong.orders.set(0, 0, 1)
    ahx.set_note(0, 0, 0, "C-4", instrument=0)

    hvl = HVLSong(n_channels=4, n_rows=8, title="HVL Demo")
    hvl.subsong.orders.set(0, 0, 1)
    hvl.set_note(0, 0, 0, "C-4", instrument=0)

    dmf = DMFSong(n_rows=8, title="DMF Demo")
    dmf.set_note(0, 0, 0, "C-4", instrument=0, volume=127)
    dmf.set_note(0, 4, 0, "off")

    vt2 = VT2Song(n_rows=8, title="VT2 Demo")
    vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    vt2.set_note(0, 4, 0, "off")

    gt = GoatTrackerSong(n_rows=8)
    gt.title = "GT Demo"
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    gt.set_note(0, 4, 0, "off")

    btm = BambooTrackerSong(n_rows=8, title="BTM Demo")
    btm.set_note(0, 0, 0, "C-4", instrument=0, volume=0)
    btm.set_note(0, 4, 0, "off")

    rad = RADSong()
    rad.title = "RAD Demo"
    rad.set_note(0, 0, 0, "C-4", instrument=0)
    rad.set_note(0, 4, 0, "off")

    a2m = A2MSong()
    a2m.title = "A2M Demo"
    a2m.set_note(0, 0, 0, "C-4", instrument=0)
    a2m.set_note(0, 4, 0, "off")

    return [
        ("fur", fur),
        ("ftm", ftm),
        ("ahx", ahx),
        ("hvl", hvl),
        ("dmf", dmf),
        ("vt2", vt2),
        ("gt2", gt),
        ("btm", btm),
        ("rad", rad),
        ("a2m", a2m),
    ]


def _all_real_fixtures() -> list[Path]:
    paths: list[Path] = []
    for p in sorted(FIXTURES_DIR.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        res = probe_file(p)
        if res.supported and not res.errors:
            paths.append(p)
    return paths


def test_all_10_formats_to_dict_and_to_json() -> None:
    for label, song in _make_all_10_songs():
        data = song.to_dict(include_timing=True, include_note_events=True)
        assert data["schema_version"] == DICT_SCHEMA_VERSION == "1.0", label
        assert data["format"] == song.FORMAT_NAME, label
        assert data["title"] == song.title, label
        assert isinstance(data["chips"], list) and len(data["chips"]) >= 1, label
        assert len(data["subsongs"]) == 1, label
        sub = data["subsongs"][0]
        assert "tracks" in sub and "timing" in sub and "note_events" in sub
        assert len(sub["note_events"]) >= 1, label

        raw_json = song.to_json(indent=2, sort_keys=True, include_timing=True, include_note_events=True)
        parsed = json.loads(raw_json)
        assert parsed == data, label
        # Deterministic across repeated calls
        assert song.to_json(sort_keys=True) == song_to_json(song, sort_keys=True)


def test_to_dict_options_and_subsong_selection() -> None:
    song = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=8)
    song.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    s1 = song.add_subsong("Second")
    song.select_subsong(s1)
    song.set_note(0, 1, 0, "E-4", instrument=1, volume=10)

    all_subs = song.to_dict(include_tracks=False)
    assert len(all_subs["subsongs"]) == 2
    assert "tracks" not in all_subs["subsongs"][0]
    assert "timing" not in all_subs["subsongs"][0]
    assert "note_events" not in all_subs["subsongs"][0]

    only_one = song.to_dict(subsong=1, include_empty_cells=True)
    assert len(only_one["subsongs"]) == 1
    assert only_one["subsongs"][0]["index"] == 1
    assert only_one["subsongs"][0]["name"] == "Second"
    # Track should have all 8 rows when include_empty_cells=True
    tr0 = next(t for t in only_one["subsongs"][0]["tracks"] if t["channel"] == 0)
    assert len(tr0["cells"]) == 8
    assert tr0["cells"][1]["note"] == "E-4"


def test_preserves_sparse_tracks_and_lazy_buffers() -> None:
    song = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=16)
    song.set_note(0, 3, 0, "A-4", instrument=0)

    def _decode_pcm(raw: bytes):
        import array

        return array.array("b", raw)

    def _decode_wt(raw: bytes):
        return list(raw)

    smp = SampleBuffer(name="kick", depth=8, sample_rate=8363, pending=(b"\x01\x02\x03\x04", _decode_pcm))
    wt = Wavetable(width=4, max_val=15, pending=(b"\x00\x05\x0A\x0F", _decode_wt))
    song.samples.append(smp)
    song.wavetables.append(wt)

    tr = song.subsong.get_track_at(0, 0)
    assert tr is not None
    assert tr._cells is None
    assert not smp.is_decoded
    assert not wt.is_decoded

    d_no_buf = song.to_dict(include_buffers=False, include_empty_cells=True)
    assert tr._cells is None
    assert not smp.is_decoded
    assert not wt.is_decoded
    assert "is_decoded" not in d_no_buf["samples"][0]
    assert "pcm" not in d_no_buf["samples"][0]
    assert "is_decoded" not in d_no_buf["wavetables"][0]
    assert "data" not in d_no_buf["wavetables"][0]

    d_with_buf = song.to_dict(include_buffers=True)
    # _decoded_view() must NOT mutate lazy state!
    assert not smp.is_decoded
    assert not wt.is_decoded
    assert d_with_buf["samples"][0]["pcm"] == [1, 2, 3, 4]
    assert d_with_buf["samples"][0]["frame_count"] == 4
    assert d_with_buf["wavetables"][0]["data"] == [0, 5, 10, 15]

    # Triggering read-only .data access MUST NOT alter to_dict() output!
    _ = smp.data
    _ = wt.data
    assert smp.is_decoded and wt.is_decoded
    assert song.to_dict(include_buffers=False, include_empty_cells=True) == d_no_buf
    assert song.to_dict(include_buffers=True) == d_with_buf


def test_raw_block_and_non_finite_float_sanitization() -> None:
    song = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=4)
    song.subsong.tick_hz = float("nan")
    song._test_extra_ignore = 1
    song.extra_blob = RawBlock.capture(b"TEST", b"\xDE\xAD\xBE\xEF")  # type: ignore[attr-defined]

    d_no = song.to_dict(include_buffers=False)
    assert d_no["subsongs"][0]["tick_hz"] is None
    assert d_no["format_metadata"]["extra_blob"]["encoding"] == "omitted"
    assert d_no["format_metadata"]["extra_blob"]["byte_length"] == 4

    d_yes = song.to_dict(include_buffers=True)
    blob = d_yes["format_metadata"]["extra_blob"]
    assert blob["encoding"] == "base64"
    assert base64.b64decode(blob["data"]) == b"\xDE\xAD\xBE\xEF"

    # Must produce strictly valid JSON (allow_nan=False)
    text = song.to_json(include_buffers=True)
    assert json.loads(text) == d_yes


def test_vt2_turbosound_export_includes_second_chip() -> None:
    chip1 = VT2Song(n_rows=4, title="TS Chip 1")
    chip1.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    chip2 = VT2Song(n_rows=4, title="TS Chip 2")
    chip2.set_note(0, 0, 0, "G-4", instrument=0, volume=15)
    chip1.second_chip = chip2

    d = chip1.to_dict(include_timing=True, include_note_events=True)
    assert d["chips"] == ["AY-3-8910 #1", "AY-3-8910 #2"]
    assert "second_chip" in d["format_metadata"]
    sc = d["format_metadata"]["second_chip"]
    assert sc["title"] == "TS Chip 2"
    # Auxiliary second_chip must not duplicate timing/note_events under conflicting 0..2 channels
    assert "timing" not in sc["subsongs"][0]
    assert "note_events" not in sc["subsongs"][0]
    assert len(d["subsongs"][0]["note_events"]) == 2
    assert {ev["channel"] for ev in d["subsongs"][0]["note_events"]} == {0, 3}


def test_v131_export_determinism_enums_float_arrays_and_hvl_track_pool() -> None:
    import array
    import enum

    class _Color(enum.Enum):
        RED = "red"

    class _Code(enum.IntEnum):
        OK = 7

    class _Tag(str, enum.Enum):
        MAIN = "main"

    # 1. Lazy-cache determinism on real 8-bit DMF sample
    dmf_fixture = FIXTURES_DIR / "dmf_v24_genesis.dmf"
    if dmf_fixture.is_file():
        dmf = load_song(dmf_fixture)
        if dmf.samples:
            d1_buf = dmf.to_dict(include_buffers=True)
            d1_nobuf = dmf.to_dict(include_buffers=False)
            _ = dmf.samples[0].data
            assert dmf.to_dict(include_buffers=True) == d1_buf
            assert dmf.to_dict(include_buffers=False) == d1_nobuf

    # 2. Float array.array NaN/inf + Enum/IntEnum/StrEnum + standalone Effect + RawBlock(payload=None) + dense Track
    fur = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=4)
    fur.set_note(0, 1, 0, "C-4", instrument=0)
    tr0 = fur.subsong.get_track_at(0, 0)
    assert tr0 is not None
    _ = tr0.cells  # materialize dense Track
    assert tr0._cells is not None
    fur.extra_farr = array.array("f", [float("nan"), float("inf"), 1.5])  # type: ignore[attr-defined]
    fur.extra_darr = array.array("d", [float("-inf"), 2.25])  # type: ignore[attr-defined]
    fur.extra_enums = {  # type: ignore[attr-defined]
        _Tag.MAIN: [_Color.RED, _Code.OK, _Tag.MAIN],
    }
    fur.extra_fx = Effect("04", 0x22)  # type: ignore[attr-defined]
    fur.extra_empty_raw = RawBlock(tag=b"NULL", payload=None, exact=False)  # type: ignore[attr-defined]

    d = fur.to_dict(include_empty_cells=True)
    meta = d["format_metadata"]
    assert meta["extra_farr"] == [None, None, 1.5]
    assert meta["extra_darr"] == [None, 2.25]
    enum_vals = meta["extra_enums"]["main"]
    assert enum_vals == ["red", 7, "main"]
    assert type(enum_vals[0]) is str and type(enum_vals[1]) is int and type(enum_vals[2]) is str
    assert all(type(k) is str for k in meta["extra_enums"].keys())
    assert meta["extra_fx"] == {"code": "04", "param": 0x22}
    assert meta["extra_empty_raw"]["encoding"] == "none"
    assert meta["extra_empty_raw"]["byte_length"] is None
    # Strictly RFC 8259 JSON serializable
    parsed = json.loads(fur.to_json(include_empty_cells=True))
    assert parsed == d

    # 3. AHX/HVL track_pool must not leak hollow stubs when include_tracks=False
    hvl_fixture = FIXTURES_DIR / "hvl_v1_multisubsong.hvl"
    if hvl_fixture.is_file():
        hvl = load_song(hvl_fixture)
        dh = hvl.to_dict(include_tracks=False)
        assert "track_pool" not in dh["format_metadata"]

    # 4. Single-pass simulation when both include_timing and include_note_events are True
    calls = 0
    orig_sim = FurnaceSong._simulate_playback_rows

    def _counting_sim(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_sim(self, *args, **kwargs)

    FurnaceSong._simulate_playback_rows = _counting_sim  # type: ignore[method-assign]
    try:
        res = fur.to_dict(include_timing=True, include_note_events=True)
        assert calls == 1
        assert res["subsongs"][0]["timing"]["total_seconds"] > 0.0
        assert len(res["subsongs"][0]["note_events"]) == 1
    finally:
        FurnaceSong._simulate_playback_rows = orig_sim  # type: ignore[method-assign]


def test_to_dict_and_to_json_validation() -> None:
    song = FTMSong(n_rows=4)
    with pytest.raises(TypeError):
        song_to_dict("not a song")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        song.to_dict(include_tracks=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        song.to_dict(include_buffers="yes")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        song.to_json(indent=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        song.to_dict(subsong=99)
    with pytest.raises(ValueError):
        song.to_dict(legato_mode="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        song.to_dict(max_loops=0)
    with pytest.raises(ValueError):
        song.to_dict(max_seconds=-1.0)


@pytest.mark.parametrize("fixture_path", _all_real_fixtures(), ids=lambda p: p.name)
def test_all_real_fixtures_to_json(fixture_path: Path) -> None:
    song = load_song(fixture_path)
    raw = song.to_json(include_timing=True)
    parsed = json.loads(raw)
    assert parsed["schema_version"] == DICT_SCHEMA_VERSION
    assert parsed["format"] == song.FORMAT_NAME
    assert len(parsed["subsongs"]) == song.n_subsongs
    for smp in song.samples:
        if hasattr(smp, "is_decoded"):
            # Exporting with include_buffers=False must not eagerly decode samples
            assert smp._pending is None or not smp.is_decoded
