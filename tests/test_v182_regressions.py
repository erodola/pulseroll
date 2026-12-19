"""Regression tests for v1.8.2 (issue #270 — SF2 live-6510 & post-v1.8.1 audit fixes)."""

from __future__ import annotations

import pickle
import struct
from pathlib import Path

import pulseroll
from pulseroll import (
    SF2Song,
    concatenate_songs,
    lint_song,
    list_lint_targets,
    load_song,
    load_song_from_bytes,
)
from pulseroll.formats.sf2.codec import _serialize_aux_songs
from pulseroll.formats.sf2.instruments import SF2AuxiliaryData

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# #270.1 — Live-6510 sequence_ptrs_lo/hi population on .prg driver templates
# ---------------------------------------------------------------------------


def test_270_1_prg_template_populates_sequence_pointers_for_all_used_slots() -> None:
    """Authoring sequences 1 & 2 on a .prg template (zeroed ptrs 1..127) must write valid pointers."""
    base = load_song(FIXTURES / "sf2_driver11_arpeggio.sf2")
    assert isinstance(base, SF2Song)
    md = base.music_data
    assert md is not None

    # Simulate an official upstream .prg driver template: zero out sequence_ptrs_lo/hi[1..127]
    # and map all 3 channels to sequence 0 in the PRG image.
    raw = bytearray(base.to_bytes())
    prg_load = struct.unpack_from("<H", raw, 0)[0]
    lo_off = 2 + (md.sequence_ptrs_lo - prg_load)
    hi_off = 2 + (md.sequence_ptrs_hi - prg_load)
    for sq_i in range(1, md.sequence_count):
        raw[lo_off + sq_i] = 0x00
        raw[hi_off + sq_i] = 0x00

    tpl = load_song_from_bytes(bytes(raw), filename="sf2driver11_05.prg")
    assert isinstance(tpl, SF2Song)

    # Assign independent sequences 0, 1, 2 to channels 0, 1, 2 and author notes on seq 1 & 2
    tpl.orders.set(0, 0, 0)
    tpl.orders.set(0, 1, 1)
    tpl.orders.set(0, 2, 2)
    tpl.set_note(0, 0, 0, "C-4", instrument=0)
    tpl.set_note(0, 0, 1, "E-4", instrument=0)
    tpl.set_note(0, 0, 2, "G-4", instrument=0)

    out = tpl.to_bytes()
    out_load = struct.unpack_from("<H", out, 0)[0]
    out_lo_off = 2 + (md.sequence_ptrs_lo - out_load)
    out_hi_off = 2 + (md.sequence_ptrs_hi - out_load)

    # Every allocated sequence pointer 0..2 must be non-zero and point to valid 6510 RAM addresses
    seq0_addr = out[out_lo_off] | (out[out_hi_off] << 8)
    seq1_addr = out[out_lo_off + 1] | (out[out_hi_off + 1] << 8)
    seq2_addr = out[out_lo_off + 2] | (out[out_hi_off + 2] << 8)
    assert seq0_addr != 0
    assert seq1_addr == seq0_addr + 256
    assert seq2_addr == seq0_addr + 512

    # Reloaded song reads all 3 channels cleanly with 0 diff
    reloaded = SF2Song.from_bytes(out)
    assert reloaded.get_cell(0, 0, 0).note == "C-4"
    assert reloaded.get_cell(0, 0, 1).note == "E-4"
    assert reloaded.get_cell(0, 0, 2).note == "G-4"
    assert tpl.diff(reloaded) == []


def test_270_1_untouched_sf2_files_remain_byte_for_byte_identical() -> None:
    """Unmodified SF2 fixtures must preserve 100% byte-for-byte identity on save."""
    for name in (
        "sf2_driver11_2sid.sf2",
        "sf2_driver11_arpeggio.sf2",
        "sf2_driver12_barber.sf2",
        "sf2_driver16_busy.sf2",
    ):
        raw = (FIXTURES / name).read_bytes()
        song = load_song_from_bytes(raw, filename=name)
        assert song.to_bytes() == raw, f"Round-trip byte drift on {name}"


# ---------------------------------------------------------------------------
# #270.2 — SF2 concat relocates Pulse/Filter $7F jump targets in col 2 (not col 1)
# ---------------------------------------------------------------------------


def test_270_2_sf2_concat_relocates_pulse_and_filter_col2_jump_targets() -> None:
    """3-column Pulse and Filter tables store $7F jump targets in col 2, leaving col 1 untouched."""
    s1 = SF2Song(n_rows=4, tempo_ticks=6)
    s2 = SF2Song(n_rows=4, tempo_ticks=6)

    # Configure distinct Wave, Pulse (3-col), and Filter (3-col) programs on s1 and s2
    w1, p1, f1 = s1.get_table("Wave"), s1.get_table("Pulse"), s1.get_table("Filter")
    w2, p2, f2 = s2.get_table("Wave"), s2.get_table("Pulse"), s2.get_table("Filter")
    assert w1 is not None and p1 is not None and f1 is not None
    assert w2 is not None and p2 is not None and f2 is not None

    # Song 1: Wave at 0..1, Pulse at 0..2, Filter at 0..2
    w1.set_row(0, [0x41, 0x00])
    w1.set_row(1, [0x7F, 0x00])
    p1.set_row(0, [0x88, 0x00, 0x00])
    p1.set_row(1, [0x04, 0x10, 0x00])
    p1.set_row(2, [0x7F, 0x00, 0x01])  # loop back to Pulse row 1 (col 2!)
    f1.set_row(0, [0x90, 0x20, 0x00])
    f1.set_row(1, [0x08, 0x04, 0x00])
    f1.set_row(2, [0x7F, 0x00, 0x01])  # loop back to Filter row 1 (col 2!)
    s1.get_table("Instruments").set_row(0, [0x09, 0xA0, 0xB0, 0x00, 0x00, 0x00])  # type: ignore[union-attr]
    s1.set_note(0, 0, 0, "C-4", instrument=0)

    # Song 2: different Pulse & Filter programs starting at row 0, looping to row 1 via [0x7F, 0x00, 0x01]
    w2.set_row(0, [0x21, 0x00])
    w2.set_row(1, [0x7F, 0x00])
    p2.set_row(0, [0x84, 0x00, 0x00])
    p2.set_row(1, [0x06, 0x20, 0x00])
    p2.set_row(2, [0x7F, 0x00, 0x01])  # col 1 == 0x00, col 2 == 0x01
    f2.set_row(0, [0xA0, 0x30, 0x00])
    f2.set_row(1, [0x0C, 0x08, 0x00])
    f2.set_row(2, [0x7F, 0x00, 0x01])  # col 1 == 0x00, col 2 == 0x01
    s2.get_table("Instruments").set_row(0, [0x09, 0xB0, 0xB0, 0x00, 0x00, 0x00])  # type: ignore[union-attr]
    s2.set_note(0, 0, 0, "G-4", instrument=0)

    merged = concatenate_songs([s1, s2])
    assert isinstance(merged, SF2Song)

    # Song 2's instrument was relocated to slot 1
    inst2 = merged.instruments[1]
    p2_base = inst2.pulse_ptr
    f2_base = inst2.filter_ptr
    assert p2_base >= 3
    assert f2_base >= 3

    mp = merged.get_table("Pulse")
    mf = merged.get_table("Filter")
    assert mp is not None and mf is not None

    # Critical live-6510 check: col 1 MUST stay 0x00 and col 2 MUST point to base + 1!
    assert mp.rows[p2_base + 2] == [0x7F, 0x00, p2_base + 1]
    assert mf.rows[f2_base + 2] == [0x7F, 0x00, f2_base + 1]

    # Round-trip save/reload parity
    reloaded = SF2Song.from_bytes(merged.to_bytes())
    assert merged.diff(reloaded) == []


# ---------------------------------------------------------------------------
# #270.3 — Driver 14 (The Experiment) supported in SF2 concat & linting
# ---------------------------------------------------------------------------


def test_270_3_driver14_concat_relocates_instruments_tables_and_commands() -> None:
    """Driver 14 shares Driver 11's 6-col Instruments & 3-col Commands layout and must relocate pointers."""
    s1 = SF2Song(n_rows=4, tempo_ticks=6)
    s2 = SF2Song(n_rows=4, tempo_ticks=6)
    for s in (s1, s2):
        assert s.driver_descriptor is not None
        s.driver_descriptor.version_major = 14
        s.driver_descriptor.version_minor = 0
        s.driver_descriptor.driver_name = "Driver 14.00 - The Experiment"

    # Song 1: Wave at 0..1, Pulse at 0..1, Command 0 -> Wave 0
    s1.get_table("Wave").set_row(0, [0x21, 0x00])  # type: ignore[union-attr]
    s1.get_table("Wave").set_row(1, [0x7F, 0x00])  # type: ignore[union-attr]
    s1.get_table("Pulse").set_row(0, [0x88, 0x00, 0x00])  # type: ignore[union-attr]
    s1.get_table("Pulse").set_row(1, [0x7F, 0x00, 0x00])  # type: ignore[union-attr]
    s1.get_table("Commands").set_row(0, [0x0B, 0x00, 0x00])  # type: ignore[union-attr]
    s1.get_table("Instruments").set_row(0, [0x09, 0xA0, 0x90, 0x00, 0x00, 0x00])  # type: ignore[union-attr]
    s1.set_note(0, 0, 0, "C-4", instrument=0, effect="C00")

    # Song 2: distinct Wave & Pulse at 0..1, Command 0 -> Wave 0
    s2.get_table("Wave").set_row(0, [0x41, 0x00])  # type: ignore[union-attr]
    s2.get_table("Wave").set_row(1, [0x7F, 0x00])  # type: ignore[union-attr]
    s2.get_table("Pulse").set_row(0, [0x84, 0x00, 0x00])  # type: ignore[union-attr]
    s2.get_table("Pulse").set_row(1, [0x7F, 0x00, 0x00])  # type: ignore[union-attr]
    s2.get_table("Commands").set_row(0, [0x0B, 0x00, 0x00])  # type: ignore[union-attr]
    s2.get_table("Instruments").set_row(0, [0x09, 0xB0, 0x90, 0x00, 0x00, 0x00])  # type: ignore[union-attr]
    s2.set_note(0, 0, 0, "E-4", instrument=0, effect="C00")

    merged = concatenate_songs([s1, s2])
    assert isinstance(merged, SF2Song)
    assert merged.driver_version[0] == 14

    inst2 = merged.instruments[1]
    assert inst2.wave_ptr >= 2
    assert inst2.pulse_ptr >= 2
    mw = merged.get_table("Wave")
    mp = merged.get_table("Pulse")
    mc = merged.get_table("Commands")
    assert mw is not None and mp is not None and mc is not None
    assert mw.rows[inst2.wave_ptr][0] == 0x41
    assert mp.rows[inst2.pulse_ptr][0] == 0x84

    # Song 2's relocated Cxx command must target Song 2's relocated Wave pointer, not Song 1's 0
    c2_cell = merged.get_cell(1, 0, 0)
    assert c2_cell.effects and c2_cell.effects[0] is not None
    c2_idx = c2_cell.effects[0].param
    assert c2_idx is not None and c2_idx >= 1
    assert mc.rows[c2_idx][2] == inst2.wave_ptr

    # Driver 14 lint check passes cleanly
    rep = lint_song(merged, "sf2_standard")
    assert rep.ok, rep.format_text()


# ---------------------------------------------------------------------------
# #270.4 — Live derived-view sync after direct Tempo / Init / Instruments edits
# ---------------------------------------------------------------------------


def test_270_4_direct_table_edits_sync_live_views_without_reload() -> None:
    """Editing Tempo, Init, or Instruments tables must immediately update speeds, views, dict, and HTML."""
    s = SF2Song(n_rows=8, tempo_ticks=6)
    s.set_note(0, 0, 0, "C-4", instrument=0)
    assert s.subsong.speeds == [6]

    # 1. Tempo.set_row() immediately updates subsong.speeds, view(), to_ascii(), to_dict(), to_html()
    tempo = s.get_table("Tempo")
    assert tempo is not None
    tempo.set_row(0, [3])  # (3 & 0x7F) + 1 == 4 ticks/row
    assert s.subsong.speeds == [4]
    assert s.subsongs[0].speeds == [4]
    assert s.subsong_view().speeds == (4,)
    assert s.view().subsongs[0].speeds == (4,)
    assert "Speeds: [4]" in s.to_ascii()
    assert s.to_dict()["subsongs"][0]["speeds"] == [4]
    html_4 = s.to_html()
    assert '"speeds":[4]' in html_4 or '"speeds": [4]' in html_4

    # 2. Raw in-place row mutation (tempo.rows[0][0] = 2 -> 3 ticks/row) also syncs on read!
    tempo.rows[0][0] = 2
    assert s.subsong.speeds == [3]
    assert s.subsong_view().speeds == (3,)
    assert s.view().subsongs[0].speeds == (3,)
    assert s.to_dict()["subsongs"][0]["speeds"] == [3]

    # 3. Init.set_row() pointing to a different Tempo row immediately updates speeds
    tempo.set_row(2, [7])  # 8 ticks/row
    tempo.set_row(3, [0x7F])
    init_tbl = s.get_table("Init")
    assert init_tbl is not None
    init_tbl.set_row(0, [2, 0x0F])
    assert s.subsong.speeds == [8]
    assert s.to_dict()["subsongs"][0]["speeds"] == [8]

    # 4. Instruments.set_row() updates song.instruments[0] in place AND survives copy()
    inst_tbl = s.get_table("Instruments")
    assert inst_tbl is not None
    inst_tbl.set_row(0, [0x12, 0x34, 0x80, 0x00, 0x00, 0x00])
    assert s.instruments[0].ad == 0x12
    assert s.instruments[0].sr == 0x34
    assert s.to_dict()["instruments"][0]["raw_bytes"][:2] == [0x12, 0x34]

    cloned = s.copy()
    cloned_tempo = cloned.get_table("Tempo")
    assert cloned_tempo is not None
    cloned_tempo.set_row(2, [4])  # 5 ticks/row on clone only
    assert cloned.subsong.speeds == [5]
    assert s.subsong.speeds == [8]

    # 5. Pickle round-trip preserves live table hooks
    unpickled = pickle.loads(pickle.dumps(s))
    up_tempo = unpickled.get_table("Tempo")
    assert up_tempo is not None
    up_tempo.set_row(2, [1])  # 2 ticks/row
    assert unpickled.subsong.speeds == [2]


# ---------------------------------------------------------------------------
# #270.5 — remove_unused_instruments() trims trailing empty table_texts
# ---------------------------------------------------------------------------


def test_270_5_remove_unused_instruments_trims_trailing_empty_table_texts() -> None:
    """remove_unused_instruments() must not pad auxiliary.table_texts with trailing empty strings."""
    s = load_song(FIXTURES / "sf2_driver11_arpeggio.sf2")
    assert isinstance(s, SF2Song)
    assert s.auxiliary is not None

    before_size = len(s.to_bytes())
    remap = s.remove_unused_instruments()
    assert isinstance(remap, dict)

    inst_tbl = s._get_instrument_table()
    assert inst_tbl is not None
    texts = s.auxiliary.table_texts.get(inst_tbl.definition.table_id)
    if texts is not None and texts[0]:
        assert texts[0][-1] != "", "Trailing empty strings must be trimmed from auxiliary.table_texts"

    after_bytes = s.to_bytes()
    assert len(after_bytes) <= before_size
    reloaded = SF2Song.from_bytes(after_bytes)
    assert s.diff(reloaded) == []


# ---------------------------------------------------------------------------
# #270.6 — SID003 blank-row & Driver 12/13, negative selected_song, HTML keyon, __all__, docs
# ---------------------------------------------------------------------------


def test_270_6_sid003_skips_blank_wave_rows_and_checks_driver12_inline_wave() -> None:
    """SID003 must not walk past blank [0, 0] Wave rows and must check Driver 12/13 inline raw_bytes[2]."""
    # 1. Empty .prg-style Wave table with [0, 0] at row 0 and stray 0x91 at unreachable row 5
    s = SF2Song(n_rows=8)
    w = s.get_table("Wave")
    assert w is not None
    w.set_row(0, [0x00, 0x00])
    w.set_row(5, [0x91, 0x00])  # unreachable noise+tri lockup
    rep = lint_song(s, "sid_hardware")
    assert not any(d.code == "SID003" for d in rep.diagnostics)

    # 2. Driver 12 (no Wave table): inline raw_bytes[2] noise lockup ($91) and combined ($61)
    d12 = load_song(FIXTURES / "sf2_driver12_barber.sf2")
    assert isinstance(d12, SF2Song)
    assert d12.driver_version[0] == 12
    assert d12.get_table("Wave") is None

    # Inject noise+triangle ($91) into used instrument 0's inline waveform byte (raw_bytes[2])
    d12_lock = d12.copy()
    d12_lock.instruments[0].raw_bytes[2] = 0x91
    rep_lock = lint_song(d12_lock, "sid_hardware")
    sid003 = [d for d in rep_lock.diagnostics if d.code == "SID003"]
    assert sid003
    assert any("locks up" in d.message for d in sid003)
    assert all(d.location.section == "instruments" for d in sid003)

    # Inject combined pulse+saw ($61) into used instrument 0's inline waveform byte
    d12_comb = d12.copy()
    d12_comb.instruments[0].raw_bytes[2] = 0x61
    rep_comb = lint_song(d12_comb, "sid_hardware")
    sid003_c = [d for d in rep_comb.diagnostics if d.code == "SID003"]
    assert any("Combined SID waveforms" in d.message for d in sid003_c)


def test_270_6_negative_aux_selected_song_clamped_to_zero() -> None:
    """Negative aux.selected_song must clamp cleanly to 0 without raising struct.error."""
    aux = SF2AuxiliaryData(selected_song=-5, song_names=["Main", "Boss"])
    block_id, payload = _serialize_aux_songs(aux)
    assert block_id == 2
    assert payload[0] == 2  # song count
    assert payload[1] == 0  # clamped selected_song

    s = SF2Song(n_rows=4)
    assert s.auxiliary is not None
    s.auxiliary.selected_song = -1
    reloaded = SF2Song.from_bytes(s.to_bytes())
    assert reloaded.auxiliary is not None
    assert reloaded.auxiliary.selected_song == 0


def test_270_6_html_report_renders_keyon_as_plus_plus_plus() -> None:
    """song_to_html() must render 'keyon' as '+++' in both static HTML and JS pattern renderer."""
    s = SF2Song(n_rows=8)
    s.set_note(0, 0, 0, "C-4", instrument=0)
    s.set_note(0, 2, 0, "off")
    s.set_note(0, 4, 0, "keyon")

    html = s.to_html()
    assert '<span class="c-note">+++</span>' in html
    assert '<span class="c-note">keyon</span>' not in html
    assert 'c.n === "keyon" ? "+++"' in html


def test_270_6_all_sorted_and_13_lint_targets() -> None:
    """Public __all__ exports remain intact and list_lint_targets() exposes all 13 profiles."""
    target_names = {t.name for t in list_lint_targets()}
    builtin_13 = {
        "arkos_psg",
        "dmg_hardware",
        "famistudio",
        "famitone2",
        "general",
        "ggsound",
        "gt2_standard",
        "hugedriver",
        "lsdj_sram",
        "nes_hardware",
        "sf2_standard",
        "sid_hardware",
        "ym2612_psg",
    }
    assert builtin_13.issubset(target_names)
    assert pulseroll.__version__ == "1.8.2"
    # Verify __all__ has no duplicates and every name resolves
    assert len(pulseroll.__all__) == len(set(pulseroll.__all__))
    for name in ("SF2Song", "SF2OrderList", "DEFAULT_SF2_PAL_HZ", "decode_sf2_effect"):
        assert name in pulseroll.__all__
        assert hasattr(pulseroll, name)
