"""Regression tests for v1.8.1 (issues #263, #264, #265, #266)."""

from __future__ import annotations

import io
import json
import math
from contextlib import redirect_stdout
from pathlib import Path

import pytest

import pulseroll
from pulseroll import (
    Cell,
    Effect,
    FormatError,
    FurnaceSong,
    SF2Instrument,
    SF2OrderList,
    SF2OrderStep,
    SF2Song,
    concatenate_songs,
    decode_sf2_effect,
    get_loop_info,
    lint_song,
    load_song,
    load_song_from_bytes,
    optimize_song,
    probe_bytes,
    split_stems,
)
from pulseroll.cli import main as cli_main
from pulseroll.formats.furnace.chips import FUR_CHIP_NES
from pulseroll.formats.sf2.codec import _serialize_aux_songs
from pulseroll.formats.sf2.instruments import SF2_SID_6581, SF2AuxiliaryData

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Issue #263 — SF2Song core bounds, CoW/orders sync, live-6510 & diff parity
# ---------------------------------------------------------------------------


def test_263_1_sf2_class_bounds_and_transpose() -> None:
    s = SF2Song(n_rows=8)
    assert SF2Song.MIN_SEMITONE == 1
    assert SF2Song.MAX_SEMITONE == 0x6F
    assert SF2Song.MIN_VOLUME is None
    assert SF2Song.MAX_VOLUME is None
    assert SF2Song.MAX_INSTRUMENTS == 32
    assert SF2Song.ALLOWED_SPECIAL_NOTES == frozenset({"off", "keyon"})

    with pytest.raises(NotImplementedError):
        s.set_volume(0, 0, 0, 10)

    # C#0 transpose(-1) must reject when clamp=False and clamp to C#0 when clamp=True
    s.set_note(0, 0, 0, "C#0", instrument=0)
    with pytest.raises(ValueError):
        s.transpose(-1, clamp=False)
    s.transpose(-1, clamp=True)
    assert s.get_cell(0, 0, 0).note == "C#0"
    assert SF2Song.from_bytes(s.to_bytes()).get_cell(0, 0, 0).note == "C#0"

    # D#9 transpose(+1) must reject when clamp=False and clamp to D#9 when clamp=True
    s.set_note(0, 1, 0, "D#9", instrument=0)
    with pytest.raises(ValueError):
        s.transpose(+1, clamp=False)
    s.transpose(+1, clamp=True)
    assert s.get_cell(0, 1, 0).note == "D#9"
    assert SF2Song.from_bytes(s.to_bytes()).get_cell(0, 1, 0).note == "D#9"


def test_263_2_sf2_shared_cow_and_order_matrix_sync() -> None:
    # Shared sequence across channels 0 and 1: transpose(channels=[0]) and clear_channel_notes(0) must CoW-clone
    s = SF2Song(n_rows=8)
    s.set_note(0, 0, 0, "C-4", instrument=0)
    s.set_order_list(1, SF2OrderList(steps=[SF2OrderStep(0, transpose=0)], loop_step=0))
    assert s.get_order_list(0).steps[0].sequence == s.get_order_list(1).steps[0].sequence == 0

    s.transpose(+2, channels=[0])
    assert s.get_order_list(0).steps[0].sequence != s.get_order_list(1).steps[0].sequence
    assert s.get_cell(0, 0, 0).note == "D-4"
    assert s.get_cell(0, 0, 1).note == "C-4"
    reloaded = SF2Song.from_bytes(s.to_bytes())
    assert reloaded.get_cell(0, 0, 0).note == "D-4"
    assert reloaded.get_cell(0, 0, 1).note == "C-4"

    # clear_channel_notes(0) must clone shared sequence instead of wiping ch1
    s2 = SF2Song(n_rows=8)
    s2.set_note(0, 0, 0, "E-4", instrument=0)
    s2.set_order_list(1, SF2OrderList(steps=[SF2OrderStep(0, transpose=0)], loop_step=0))
    s2.clear_channel_notes(0)
    assert s2.get_cell(0, 0, 0).note == ""
    assert s2.get_cell(0, 0, 1).note == "E-4"
    assert SF2Song.from_bytes(s2.to_bytes()).get_cell(0, 0, 1).note == "E-4"

    # Direct orders.set / set_transpose sync to order_lists and persist on save
    s3 = SF2Song(n_rows=8)
    s3.subsong.ensure_track(0, 5).set_note(0, "G-4", instrument=0)
    s3.subsong.orders.set(0, 0, 5)
    s3.subsong.orders.set_transpose(0, 0, +7)
    assert s3.get_order_list(0).steps[0] == SF2OrderStep(sequence=5, transpose=7)
    r3 = SF2Song.from_bytes(s3.to_bytes())
    assert r3.get_order_list(0).steps[0] == SF2OrderStep(sequence=5, transpose=7)
    assert r3.get_cell(0, 0, 0).note == "G-4"

    # sync_order_lists_from_orders() must NOT pad unequal-length order lists
    arp = SF2Song.from_file(FIXTURES / "sf2_driver11_arpeggio.sf2")
    dur_before = arp.get_duration()
    lens_before = [len(ol.steps) for ol in arp.order_lists[0]]
    arp.sync_order_lists_from_orders()
    assert [len(ol.steps) for ol in arp.order_lists[0]] == lens_before
    assert arp.get_duration() == pytest.approx(dur_before, rel=1e-6)


def test_263_3_sf2_remove_unused_instruments_pins_slot0_and_syncs_tables() -> None:
    s = SF2Song(n_rows=8)
    s.instruments[0] = SF2Instrument(raw_bytes=[0x11, 0x22, 0x80, 0, 0, 0], name="Default0")
    s.instruments[1] = SF2Instrument(raw_bytes=[0x33, 0x44, 0x80, 0, 0, 0], name="Unused1")
    s.instruments[2] = SF2Instrument(raw_bytes=[0x55, 0x66, 0x80, 0, 0, 0], name="Used2")
    s.set_note(0, 0, 0, "C-4", instrument=2)

    remap = s.remove_unused_instruments()
    # Slot 0 MUST stay pinned intact; Used2 compacts to slot 1 (NOT slot 0!)
    assert remap == {2: 1}
    assert s.instruments[0].raw_bytes == [0x11, 0x22, 0x80, 0, 0, 0]
    assert s.instruments[1].raw_bytes == [0x55, 0x66, 0x80, 0, 0, 0]
    assert s.get_cell(0, 0, 0).instrument == 1
    inst_tbl = s._get_instrument_table()
    assert inst_tbl is not None
    assert inst_tbl.rows[0] == [0x11, 0x22, 0x80, 0, 0, 0]
    assert inst_tbl.rows[1] == [0x55, 0x66, 0x80, 0, 0, 0]
    assert s.diff(SF2Song.from_bytes(s.to_bytes())) == []

    # Blank surviving names must NOT cause table_texts mismatch on reload or 2nd pass
    s_blank = SF2Song(n_rows=8)
    s_blank.instruments[0] = SF2Instrument(raw_bytes=[0x09, 0xA0, 0x80, 0, 0, 0], name="")
    s_blank.instruments[1] = SF2Instrument(raw_bytes=[0x09, 0xA0, 0x80, 0, 0, 0], name="UnusedName")
    s_blank.set_note(0, 0, 0, "C-4", instrument=0)
    s_blank.remove_unused_instruments()
    r1 = SF2Song.from_bytes(s_blank.to_bytes())
    assert s_blank.diff(r1) == []
    r1.remove_unused_instruments()
    assert r1.diff(SF2Song.from_bytes(r1.to_bytes())) == []


def test_263_4_sf2_add_remove_subsong_init_table_parity() -> None:
    s = SF2Song(n_rows=8, tempo_ticks=6)
    s.title = "Sub0"
    init_tbl = s.get_table("Init")
    assert init_tbl is not None
    tempo_tbl = s.get_table("Tempo")
    assert tempo_tbl is not None
    tempo_tbl.set_row(2, [3])
    tempo_tbl.set_row(3, [0x7F])

    idx1 = s.add_subsong("Sub1")
    assert idx1 == 1
    # Must copy Init[0] (volume=0x0F), never leave master volume at 0!
    assert init_tbl.rows[1][1] == 0x0F
    init_tbl.set_row(1, [2, 0x0E])
    s._sync_subsong_timing()

    idx2 = s.add_subsong("Sub2")
    assert idx2 == 2
    assert init_tbl.rows[2] == [2, 0x0E]

    # Removing subsong 0 shifts Init[1] -> Init[0], Init[2] -> Init[1], clears Init[2], updates title
    s.select_subsong(2)
    s.remove_subsong(0)
    assert s.n_subsongs == 2
    assert s.title == "Sub1"
    assert s.current_subsong == 1
    assert s.auxiliary.selected_song == 1
    assert init_tbl.rows[0] == [2, 0x0E]
    assert init_tbl.rows[1] == [2, 0x0E]
    assert init_tbl.rows[2] == [0, 0]
    assert s.get_tempo_groove(subsong=0) == (4,)
    reloaded = SF2Song.from_bytes(s.to_bytes())
    assert s.diff(reloaded) == []


def test_263_5_sf2_edit_roundtrip_diff_and_validation() -> None:
    # 1. title, pal, sid_model, instrument name, select_subsong, Tempo table edit -> 0-diff
    s = SF2Song.from_file(FIXTURES / "sf2_driver11_2sid.sf2")
    s.title = "Edited Title"
    s.pal = False
    s.sid_model = SF2_SID_6581
    s.instruments[0].name = "Bass"
    tempo_tbl = s.get_table("Tempo")
    assert tempo_tbl is not None
    tempo_tbl.set_row(0, [3])
    s.add_subsong("Second")
    s.select_subsong(1)
    reloaded = SF2Song.from_bytes(s.to_bytes())
    assert reloaded.title == "Edited Title"
    assert reloaded.pal is False
    assert reloaded.sid_model == SF2_SID_6581
    assert reloaded.instruments[0].name == "Bass"
    assert reloaded.current_subsong == 1
    assert reloaded.subsongs[0].speeds == [4]
    assert s.diff(reloaded) == []

    # 2. Direct tables["Instruments"].rows edit persists AND to_bytes() does NOT mutate song in place
    s_tbl = SF2Song(n_rows=8)
    s_tbl.tables["Instruments"].rows[0] = [0x19, 0xB4, 0x80, 0x00, 0x00, 0x00]
    inst_before = list(s_tbl.instruments[0].raw_bytes)
    raw = s_tbl.to_bytes()
    assert s_tbl.instruments[0].raw_bytes == inst_before  # no in-place mutation on to_bytes()!
    r_tbl = SF2Song.from_bytes(raw)
    assert r_tbl.tables["Instruments"].rows[0] == [0x19, 0xB4, 0x80, 0x00, 0x00, 0x00]
    assert r_tbl.instruments[0].raw_bytes == [0x19, 0xB4, 0x80, 0x00, 0x00, 0x00]
    assert s_tbl.diff(r_tbl) == []

    # 3. Reject instrument + L00 and 2x Cxx at edit time; normalize C before L
    s_fx = SF2Song(n_rows=8)
    with pytest.raises(ValueError, match="tie-note"):
        s_fx.set_note(0, 0, 0, "C-4", instrument=1, effect="L00")
    assert s_fx.get_cell(0, 0, 0).note == ""  # atomic rejection!
    with pytest.raises(ValueError, match="at most one command"):
        s_fx.set_cell(0, 0, 0, effects=[Effect("C", 1), Effect("C", 2)])
    s_fx.set_cell(0, 0, 0, note="C-4", effects=[Effect("L", 0), Effect("C", 3)])
    assert s_fx.get_cell(0, 0, 0).effects == (Effect("C", 3), Effect("L", 0))
    assert s_fx.diff(SF2Song.from_bytes(s_fx.to_bytes())) == []

    # 4. Row-0 "off" and gate-on "keyon" pass round-trip diff == []
    s_gate = SF2Song(n_rows=8)
    s_gate.set_note(0, 0, 0, "off")
    s_gate.set_note(0, 2, 0, "C-4", instrument=0)
    s_gate.set_note(0, 4, 0, "keyon")
    assert s_gate.diff(SF2Song.from_bytes(s_gate.to_bytes())) == []

    # 5. No-op optimize_song() on sf2_driver11_2sid.sf2 must NOT inflate (+253B)
    dual = SF2Song.from_file(FIXTURES / "sf2_driver11_2sid.sf2")
    orig_len = len(dual.to_bytes())
    opt, _rep = optimize_song(dual)
    assert len(opt.to_bytes()) <= orig_len

    # 6. Driver 11.00 does NOT treat 0x0D (Td) as global tempo command
    arp = SF2Song.from_file(FIXTURES / "sf2_driver11_arpeggio.sf2")
    assert arp.driver_version == (11, 0, 0)
    cmds = arp._get_commands_table()
    assert cmds is not None
    cmds.set_row(10, [0x0D, 0x00, 0x00])
    assert arp._is_global_effect(Effect("C", 10)) is False


# ---------------------------------------------------------------------------
# Issue #264 — concatenate_songs() SF2 table/tempo, Furnace vtn>255, GT2 mono
# ---------------------------------------------------------------------------


def test_264_1_sf2_merge_sound_tables_and_dedup() -> None:
    s1 = SF2Song(n_rows=8, tempo_ticks=6)
    s1.instruments[0] = SF2Instrument(raw_bytes=[0x09, 0xA0, 0x80, 0, 0, 0], name="Saw")
    w1 = s1.get_table("Wave")
    assert w1 is not None
    w1.set_row(0, [0x21, 0x00])
    w1.set_row(1, [0x7F, 0x00])
    s1.set_note(0, 0, 0, "C-4", instrument=0)

    s2 = SF2Song(n_rows=8, tempo_ticks=6)
    # Same raw_bytes as s1.instruments[0] (wave_ptr=0), but DIFFERENT Wave table content!
    s2.instruments[0] = SF2Instrument(raw_bytes=[0x09, 0xA0, 0x80, 0, 0, 0], name="Tri")
    w2 = s2.get_table("Wave")
    assert w2 is not None
    w2.set_row(0, [0x11, 0x00])
    w2.set_row(1, [0x7F, 0x00])
    # Also include a Driver 11.02+ Td tempo command pointing to Tempo[2] = 3 (4 ticks)
    t2 = s2.get_table("Tempo")
    assert t2 is not None
    t2.set_row(2, [3])
    t2.set_row(3, [0x7F])
    c2 = s2.get_table("Commands")
    assert c2 is not None
    c2.set_row(0, [0x0D, 0x00, 0x02])
    s2.set_note(0, 0, 0, "G-4", instrument=0)
    s2.set_note(0, 4, 0, "A-4", effect="C00")

    joined = concatenate_songs([s1, s2], deduplicate_instruments=True, preserve_tempo=True)
    # Must NOT have falsely merged s2's Tri instrument into s1's Saw slot!
    inst_sec1 = joined.get_cell(1, 0, 0).instrument
    assert inst_sec1 is not None and inst_sec1 != 0
    jw = joined.get_table("Wave")
    assert jw is not None
    wptr = joined.instruments[inst_sec1].wave_ptr
    assert jw.rows[wptr] == [0x11, 0x00]
    assert jw.rows[wptr + 1] == [0x7F, wptr]  # relocated 0x7F jump target!
    assert joined.get_duration() == pytest.approx(s1.get_duration() + s2.get_duration(), rel=1e-4)
    assert joined.diff(SF2Song.from_bytes(joined.to_bytes())) == []


def test_264_2_sf2_concat_tempo_guards_mid_song_td_and_funktempo() -> None:
    # 1. Driver 11.00 cannot switch tempo -> must raise ValueError when preserve_tempo=True
    arp1 = SF2Song.from_file(FIXTURES / "sf2_driver11_arpeggio.sf2")
    arp2 = arp1.copy()
    t2 = arp2.get_table("Tempo")
    assert t2 is not None
    t2.set_row(0, [3])
    arp2._sync_subsong_timing()
    with pytest.raises(ValueError, match="Td tempo-program"):
        concatenate_songs([arp1, arp2], preserve_tempo=True)

    # 2. Mismatched driver minor versions (11.00 vs 11.05) rejected
    s1105 = SF2Song(n_rows=8)
    with pytest.raises(ValueError, match="driver version mismatch"):
        concatenate_songs([arp1, s1105])

    # 3. Mid-song Td tempo change in section 0 (starts 6, switches to 4 mid-section) + section 1 at 6
    a = SF2Song(n_rows=8, tempo_ticks=6)
    ta = a.get_table("Tempo")
    ca = a.get_table("Commands")
    assert ta is not None and ca is not None
    ta.set_row(2, [3])
    ta.set_row(3, [0x7F])
    ca.set_row(0, [0x0D, 0x00, 0x02])
    a.set_note(0, 0, 0, "C-4", instrument=0)
    a.set_note(0, 4, 0, "E-4", effect="C00")

    b = SF2Song(n_rows=8, tempo_ticks=6)
    b.set_note(0, 0, 0, "G-4", instrument=0)

    joined = concatenate_songs([a, b], preserve_tempo=True)
    assert joined.get_duration() == pytest.approx(a.get_duration() + b.get_duration(), rel=1e-4)

    # 4. Funktempo phase reset: section 0 has odd 5 rows at groove (8, 6) -> ends at phase 1;
    #    section 1 also has groove (8, 6) -> must reset phase 0 so durations match exactly!
    f1 = SF2Song(n_rows=5)
    tf1 = f1.get_table("Tempo")
    assert tf1 is not None
    tf1.set_row(0, [7])
    tf1.set_row(1, [5])
    tf1.set_row(2, [0x7F])
    f1._sync_subsong_timing()
    f1.set_note(0, 0, 0, "C-4", instrument=0)

    f2 = SF2Song(n_rows=5)
    tf2 = f2.get_table("Tempo")
    assert tf2 is not None
    tf2.set_row(0, [7])
    tf2.set_row(1, [5])
    tf2.set_row(2, [0x7F])
    f2._sync_subsong_timing()
    f2.set_note(0, 0, 0, "G-4", instrument=0)

    jf = concatenate_songs([f1, f2], preserve_tempo=True)
    assert jf.get_duration() == pytest.approx(f1.get_duration() + f2.get_duration(), rel=1e-4)
    assert get_loop_info(jf).total_seconds == pytest.approx(f1.get_duration() + f2.get_duration(), rel=1e-4)


def test_264_3_furnace_vtn_gt_255_scales_header_and_loop_wrap() -> None:
    f1 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=16, tick_hz=60.0, speeds=(6,), compressed=False)
    f1.subsongs[0].virtual_tempo_num = 300
    f1.subsongs[0].virtual_tempo_den = 150
    f1.set_note(0, 0, 0, "C-4")

    f2 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=16, tick_hz=60.0, speeds=(6,), compressed=False)
    f2.subsongs[0].virtual_tempo_num = 150
    f2.subsongs[0].virtual_tempo_den = 150
    f2.set_note(0, 0, 0, "E-4")

    joined = concatenate_songs([f1, f2], preserve_tempo=True)
    # Header must be scaled into 1..255 with exact 2:1 ratio (254/127), matching injected FD/FE on Order 0!
    assert joined.subsongs[0].virtual_tempo_num == 254
    assert joined.subsongs[0].virtual_tempo_den == 127
    assert math.isclose(joined.get_duration(), f1.get_duration() + f2.get_duration(), rel_tol=1e-4)
    assert math.isclose(get_loop_info(joined).total_seconds, f1.get_duration() + f2.get_duration(), rel_tol=1e-4)
    assert joined.diff(load_song_from_bytes(joined.to_bytes())) == []


def test_264_4_gt2_mono_self_concat_preserves_tuplet_timing() -> None:
    gt = load_song(FIXTURES / "gt2_gts5_mono.sng")
    joined = concatenate_songs([gt, gt.copy()], deduplicate_instruments=True, preserve_tempo=True)
    assert joined.get_duration() == pytest.approx(2.0 * gt.get_duration(), rel=1e-4)
    assert get_loop_info(joined).total_seconds == pytest.approx(2.0 * gt.get_duration(), rel=1e-4)
    assert joined.diff(load_song_from_bytes(joined.to_bytes())) == []


# ---------------------------------------------------------------------------
# Issue #265 — Fuzz/crash hardening & CLI --json DEL/C1 security
# ---------------------------------------------------------------------------


def test_265_1_sf2_zero_col_tempo_table_rejected_and_guarded() -> None:
    s = SF2Song(n_rows=8)
    raw = bytearray(s.to_bytes())
    # Patch Tempo table definition's column_count to 0 in header block 3
    from pulseroll.formats.sf2.codec import encode_screencode

    idx = raw.find(encode_screencode("Tempo") + b"\x00")
    assert idx > 0
    # After name NUL: layout(1), props(1), idr(1), ear(1), cr(1), addr(2), cols(2), rows(2)
    cols_off = idx + 6 + 5 + 2
    raw[cols_off] = 0
    raw[cols_off + 1] = 0
    with pytest.raises(FormatError, match="0 columns"):
        load_song_from_bytes(bytes(raw))

    # Also guard in-memory empty Tempo rows against IndexError
    s_mem = SF2Song(n_rows=8)
    tempo_tbl = s_mem.get_table("Tempo")
    assert tempo_tbl is not None
    tempo_tbl.rows = [[] for _ in range(4)]
    assert s_mem.get_duration() > 0.0


def test_265_2_cli_json_escapes_del_and_c1_controls(tmp_path: Path) -> None:
    poison = "Safe\x7fDEL\x9b2JCSI\x9dOSC"
    s = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, title=poison, compressed=False)
    s.set_note(0, 0, 0, "C-4", instrument=0)
    mod_path = tmp_path / "poison.fur"
    s.save(mod_path)

    for argv in (
        ["probe", "--json", str(mod_path)],
        ["info", "--json", str(mod_path)],
        ["timing", "--json", str(mod_path)],
        ["instruments", "--json", str(mod_path)],
        ["diff", "--json", str(mod_path), str(mod_path)],
        ["lint", "--json", str(mod_path)],
    ):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(argv)
        assert rc == 0, argv
        out = buf.getvalue()
        assert not any(0x7F <= ord(ch) <= 0x9F for ch in out), f"Raw DEL/C1 leaked in {argv}"
        json.loads(out)  # Must remain strictly valid JSON


def test_265_3_sf2_zero_order_probe_load_roundtrip() -> None:
    s = SF2Song(n_rows=8)
    for ch in range(3):
        s.order_lists[0][ch] = SF2OrderList(steps=[], loop_step=None)
    raw = s.to_bytes()
    pr = probe_bytes(raw, filename="empty.sf2")
    assert pr.supported is True and pr.errors == ()
    reloaded = load_song_from_bytes(raw, filename="empty.sf2")
    assert isinstance(reloaded, SF2Song)
    reloaded.sync_orders_from_order_lists()
    assert reloaded.get_duration() == 0.0
    assert reloaded.to_midi().startswith(b"MThd")
    assert "SID Factory II" in reloaded.to_html()
    assert lint_song(reloaded, target="sf2_standard").ok
    assert s.diff(reloaded) == []


def test_265_4_sf2_aux_overflow_raises_format_error_and_empty_song_names() -> None:
    s = SF2Song(n_rows=8)
    wave_tbl = s.get_table("Wave")
    assert wave_tbl is not None
    wave_tbl.row_texts = ["A" * 255 for _ in range(270)]
    with pytest.raises(FormatError, match="65535"):
        s.to_bytes()

    ver, payload = _serialize_aux_songs(SF2AuxiliaryData(song_names=[], songs_version=2))
    assert ver == 2 and len(payload) == 3  # count=1, selected=0, len=0 empty string


# ---------------------------------------------------------------------------
# Issue #266 — SF2 parity, sf2_standard linter, SID002/003, exports, 14-format
# ---------------------------------------------------------------------------


def test_266_1_sf2_dict_json_and_diff_hygiene() -> None:
    arp = SF2Song.from_file(FIXTURES / "sf2_driver11_arpeggio.sf2")
    d = arp.to_dict()
    fm = d["format_metadata"]
    assert "tables" not in fm
    assert "sequences" not in fm
    assert "table_list" in fm

    arp2 = arp.copy()
    w = arp2.get_table("Wave")
    assert w is not None
    w.rows[0][0] = 0x41
    diffs = arp.diff(arp2)
    assert len(diffs) == 1


def test_266_2_sf2_standard_and_sid_hardware_lint() -> None:
    # 1. sf2_standard passes on real fixtures
    for fn in (
        "sf2_driver11_arpeggio.sf2",
        "sf2_driver12_barber.sf2",
        "sf2_driver16_busy.sf2",
        "sf2_driver11_2sid.sf2",
    ):
        s = SF2Song.from_file(FIXTURES / fn)
        assert lint_song(s, target="sf2_standard").ok, fn

    # 2. sf2_standard flags >256B packed sequence (SF2003) and >256B orderlist (SF2002)
    bad = SF2Song(n_rows=200)
    for r in range(200):
        bad.set_note(0, r, 0, "C-4" if r % 2 == 0 else "D-4", instrument=r % 2, effect=f"C{r % 4:02X}")
    rep = lint_song(bad, target="sf2_standard")
    assert any(d.code == "SF2003" and d.severity == "error" for d in rep.diagnostics)

    bad_ol = SF2Song(n_rows=8)
    bad_ol.set_order_list(0, SF2OrderList(steps=[SF2OrderStep(0, transpose=i % 2) for i in range(200)], loop_step=0))
    rep_ol = lint_song(bad_ol, target="sf2_standard")
    assert any(d.code == "SF2002" and d.severity == "error" for d in rep_ol.diagnostics)

    # 3. sid_hardware SID002 catches SF2 orderlist-transposed note exceeding A#7 (PAL)
    tr_s = SF2Song(n_rows=8, pal=True)
    tr_s.set_note(0, 0, 0, "A-7", instrument=0)
    tr_s.set_order_list(0, SF2OrderList(steps=[SF2OrderStep(0, transpose=+12)], loop_step=0))
    rep_tr = lint_song(tr_s, target="sid_hardware")
    sid002 = [d for d in rep_tr.diagnostics if d.code == "SID002"]
    assert sid002 and "C#0..A#7 (PAL)" in sid002[0].message and "+12" in sid002[0].message

    # 4. sid_hardware SID003 ignores UNUSED Wave table rows and handles Driver 12 cleanly
    clean = SF2Song(n_rows=8)
    w = clean.get_table("Wave")
    assert w is not None
    w.set_row(0, [0x21, 0x00])
    w.set_row(1, [0x7F, 0x00])
    w.set_row(50, [0x91, 0x00])  # unused row — must NOT trigger SID003!
    clean.set_note(0, 0, 0, "C-4", instrument=0)
    assert not any(d.code == "SID003" for d in lint_song(clean, target="sid_hardware").diagnostics)

    barber = SF2Song.from_file(FIXTURES / "sf2_driver12_barber.sf2")
    assert not any(d.code == "SID003" for d in lint_song(barber, target="sid_hardware").diagnostics)


def test_266_3_and_4_parity_ascii_stems_probe_decode_cli_exports_14formats(tmp_path: Path) -> None:
    # 1. to_ascii / repr renders keyon as 3-char '+++'
    assert repr(Cell(note="keyon")).startswith("+++ ")
    s = SF2Song(n_rows=4)
    s.set_note(0, 0, 0, "keyon")
    assert "+++" in s.to_ascii() and "keyon" not in s.to_ascii()

    # 2. split_stems(prune_unused=True) produces stems <= original size
    arp = SF2Song.from_file(FIXTURES / "sf2_driver11_arpeggio.sf2")
    orig_sz = len(arp.to_bytes())
    for st in split_stems(arp, prune_unused=True).values():
        assert len(st.to_bytes()) <= orig_sz
        assert st.diff(SF2Song.from_bytes(st.to_bytes())) == []

    # 3. probe_sf2() matches SF2Song system & chips naming
    dual_raw = (FIXTURES / "sf2_driver11_2sid.sf2").read_bytes()
    dual = SF2Song.from_bytes(dual_raw)
    pr = probe_bytes(dual_raw, filename="dual.sf2")
    assert pr.metadata["system"] == dual.system
    assert pr.metadata["chips"] == dual.to_dict()["chips"]

    # 4. SF2Song.decode_effect() decodes Driver 11 command opcodes + descriptions
    info_vib = arp.decode_effect("C00")
    assert info_vib.name is not None and info_vib.name.startswith("vibrato")
    info_arp = arp.decode_effect("C01")
    assert info_arp.name is not None and info_arp.name.startswith("arpeggio")
    assert decode_sf2_effect(Effect("L", 0)).name == "tie_note"

    # 5. CLI instruments & HTML skip blank trailing SF2 slots
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert cli_main(["instruments", "--json", str(FIXTURES / "sf2_driver11_arpeggio.sf2")]) == 0
    inst_payload = json.loads(buf.getvalue())
    assert len(inst_payload["instruments"]) < 32
    assert len(inst_payload["instruments"]) == 3

    # 6. Top-level __all__ sorted around DEFAULT_SF2_* and exposes new SF2 exports
    idx_lsdj = pulseroll.__all__.index("DEFAULT_LSDJ_TEMPO")
    idx_sf2 = pulseroll.__all__.index("DEFAULT_SF2_NTSC_HZ")
    assert idx_lsdj < idx_sf2
    for sym in ("decode_sf2_effect", "MAX_SF2_SEQUENCES", "SF2_TABLE_INSTRUMENTS", "SF2_LAYOUT_COLUMN_MAJOR"):
        assert hasattr(pulseroll, sym) and sym in pulseroll.__all__

    # 7. pulseroll lint --list-targets reports "14 formats" and includes sf2_standard
    buf2 = io.StringIO()
    with redirect_stdout(buf2):
        assert cli_main(["lint", "--list-targets"]) == 0
    txt = buf2.getvalue()
    assert "all 14 formats" in txt
    assert "sf2_standard" in txt
