"""Comprehensive tests for self-contained interactive HTML song reports (#124)."""

from __future__ import annotations

import io
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pulseroll import (
    A2MInstrument,
    A2MSong,
    AHXInstrument,
    AHXSong,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPSGConfig,
    ArkosSong,
    BambooTrackerSong,
    DMF_SYSTEM_GENESIS,
    DMFInstrument,
    DMFSong,
    Effect,
    FTMInstrument,
    FTMSong,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceSong,
    FurnaceWavetable,
    GoatInstrument,
    GoatTrackerSong,
    HVLSong,
    LSDJSong,
    RADInstrument,
    RADSong,
    Song,
    UGESong,
    VT2Song,
    arkos_effect,
    export_html_report,
    song_to_html,
)
from pulseroll.cli import main as cli_main

_EXTERNAL_URL_RE = re.compile(r"(?:https?:|//cdn|<link\b[^>]+href=|<script\b[^>]+src=|@import\b)", re.IGNORECASE)
_JSON_TAG_RE = re.compile(
    r'<script type="application/json" id="pulseroll-report-data">(.*?)</script>',
    re.DOTALL,
)
_SVG_RE = re.compile(r"<svg\b.*?</svg>", re.DOTALL)


def _make_all_13_songs() -> list[tuple[str, Song]]:
    fur = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=16, title="Furnace Demo", author="Tester")
    fur.instruments.append(FurnaceInstrument(name="Lead"))
    fur.wavetables.append(FurnaceWavetable(data=list(range(16)), max_val=15))
    fur.set_cell(0, 0, 0, note="C-4", instrument=0, volume=12, effects=[Effect("04", 0x34)])

    ftm = FTMSong(n_rows=16, title="FTM Demo", author="Tester")
    ftm.instruments.append(FTMInstrument(index=0, name="Pulse"))
    ftm.set_cell(0, 0, 0, note="E-4", instrument=0, effects=[Effect("F", 6)])

    ahx = AHXSong(n_rows=16, title="AHX Demo")
    ahx.instruments.append(AHXInstrument(name="Saw"))
    ahx.subsongs[0].orders.set(0, 0, 1)
    ahx.set_cell(0, 0, 0, note="C-3", instrument=1, effects=[Effect("C", 0x40)])

    hvl = HVLSong(n_channels=4, n_rows=16, title="HVL Demo")
    hvl.instruments.append(AHXInstrument(name="HvlSaw"))
    hvl.subsongs[0].orders.set(0, 0, 1)
    hvl.set_cell(0, 0, 0, note="G-3", instrument=1, effects=[Effect("F", 5)])

    dmf = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=16, title="DMF Demo", author="Tester")
    dmf.instruments.append(DMFInstrument(name="FM Bass", mode=1))
    dmf.set_cell(0, 0, 0, note="C-3", instrument=0, effects=[Effect("0F", 6)])

    vt2 = VT2Song(n_rows=16, title="VT2 Demo", author="Tester")
    vt2.set_cell(0, 0, 0, note="A-4", instrument=1, volume=15, effects=[Effect("B0", 6)])

    gt = GoatTrackerSong(n_rows=16)
    gt.title = "GT2 Demo"
    gt.instruments.append(GoatInstrument(name="SID Lead", ad=0x09, sr=0xA4))
    gt.set_cell(0, 0, 0, note="D-4", instrument=0, effects=[Effect("F", 6)])

    btm = BambooTrackerSong(n_rows=16)
    btm.title = "BTM Demo"
    btm.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("0F", 6)])

    rad = RADSong()
    rad.title = "RAD Demo"
    rad.instruments.append(RADInstrument(index=1, name="OPL3 Lead"))
    rad.set_cell(0, 0, 0, note="C-4", instrument=1, effects=[Effect("F", 6)])

    a2m = A2MSong(n_rows=16, title="A2M Demo")
    a2m.instruments.append(A2MInstrument(name="OPL Lead"))
    a2m.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("F", 6)])

    lsdj = LSDJSong(name="LSDJHTML", tempo=128)
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_cell(0, 0, 0, note="C-5", instrument=0, effects=[Effect("E", 0xA8)])

    uge = UGESong(title="UGE Demo", author="Tester")
    uge.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("F", 6)])

    aks = ArkosSong(title="Arkos Demo", author="Tester", psgs=[ArkosPSGConfig.atari_st()], n_rows=16)
    aks.instruments.append(ArkosInstrument(name="PSG Lead", cells=[ArkosInstrumentCell(volume=15)]))
    aks.set_cell(0, 0, 0, note="C-4", instrument=1, effects=[arkos_effect("volume", 12)])

    return [
        ("furnace", fur),
        ("ftm", ftm),
        ("ahx", ahx),
        ("hvl", hvl),
        ("dmf", dmf),
        ("vt2", vt2),
        ("goattracker", gt),
        ("bambootracker", btm),
        ("rad", rad),
        ("a2m", a2m),
        ("lsdj", lsdj),
        ("uge", uge),
        ("arkos", aks),
    ]


@pytest.mark.parametrize(("fmt_name", "song"), _make_all_13_songs(), ids=lambda x: x if isinstance(x, str) else "")
def test_html_report_all_13_formats_offline_and_valid(fmt_name: str, song: Song) -> None:
    doc = song.to_html()
    assert doc.startswith("<!DOCTYPE html>")
    assert "</html>" in doc
    # Strictly zero external URLs / CDN links (excluding the standard W3C SVG XML namespace URI)
    doc_without_svg_ns = doc.replace('xmlns="http://www.w3.org/2000/svg"', "")
    assert _EXTERNAL_URL_RE.search(doc_without_svg_ns) is None, (
        f"Unexpected external asset reference in {fmt_name} HTML"
    )

    # Embedded JSON parses cleanly
    m = _JSON_TAG_RE.search(doc)
    assert m is not None
    payload = json.loads(m.group(1))
    assert payload["format"] == song.FORMAT_NAME
    assert len(payload["subsongs"]) >= 1

    # Inline SVG(s) carry xmlns="http://www.w3.org/2000/svg" and parse strictly as XML
    svgs = _SVG_RE.findall(doc)
    assert len(svgs) >= 1
    for svg_xml in svgs:
        root = ET.fromstring(svg_xml)
        assert root.tag == "{http://www.w3.org/2000/svg}svg"

    # Pattern grid & effect decode badges present
    assert "pat-table" in doc
    assert "data-fx-name=" in doc
    assert "data-fx-desc=" in doc


def test_html_report_xss_and_control_char_hardening() -> None:
    evil = '</script><script>alert("xss")</script><img src=x onerror=alert(1)> " \' & \x00\x07\x1f'
    song = ArkosSong(title=evil, author=evil, n_rows=8)
    song.instruments.append(ArkosInstrument(name=evil, cells=[ArkosInstrumentCell(volume=15)]))
    song.subsongs[0].name = evil
    song.set_cell(0, 0, 0, note="C-4", instrument=1, effects=[arkos_effect("volume", 10)])

    doc = song_to_html(song, include_lint="general")
    assert '<script>alert("xss")</script>' not in doc
    assert "<img src=x onerror=alert(1)>" not in doc
    assert "\x00" not in doc and "\x07" not in doc and "\x1f" not in doc

    # JSON script payload still parses cleanly with zero breakout
    m = _JSON_TAG_RE.search(doc)
    assert m is not None
    payload = json.loads(m.group(1))
    assert "alert" in payload["title"]

    # Every inline SVG parses cleanly as XML
    for svg_xml in _SVG_RE.findall(doc):
        ET.fromstring(svg_xml)


def test_html_report_fallback_multisubsong_sparkline_lint_and_targets(tmp_path: Path) -> None:
    # 1. Row-grid fallback when song has zero notes
    empty_song = FTMSong(n_rows=8, title="Silent")
    empty_doc = empty_song.to_html()
    assert "Channel activity timeline" in empty_doc
    for svg_xml in _SVG_RE.findall(empty_doc):
        ET.fromstring(svg_xml)

    # 2. Multi-subsong selector + lint panel + light/auto themes + section toggles
    aks = ArkosSong(title="Multi", n_rows=8)
    aks.instruments.append(ArkosInstrument(name="Tone"))
    aks.set_cell(0, 0, 0, note="C-4", instrument=1)
    aks.add_subsong(name="Boss", n_rows=8)
    aks.set_cell(0, 0, 0, note="G-4", instrument=1, subsong=1)

    doc_multi = aks.to_html(include_lint="arkos_psg", theme="light")
    assert 'data-theme="light"' in doc_multi
    assert 'id="subsong-select"' in doc_multi
    assert 'id="lint-panel"' in doc_multi

    doc_min = aks.to_html(
        subsong=1,
        title="Custom Heading",
        include_piano_roll=False,
        include_patterns=False,
        include_instruments=False,
        theme="auto",
    )
    assert 'data-theme="auto"' in doc_min
    assert "Custom Heading" in doc_min
    assert 'id="piano-roll-panel"' not in doc_min
    assert 'id="pattern-panel"' not in doc_min
    assert 'id="instruments-panel"' not in doc_min

    # 3. Wavetable sparkline on UGE
    uge = UGESong(title="Waves")
    uge_doc = uge.to_html()
    assert 'class="wt-spark"' in uge_doc

    # 4. export_html_report / save_html with Path, StringIO, BytesIO
    out_file = tmp_path / "report.html"
    aks.save_html(out_file)
    assert out_file.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")

    sio = io.StringIO()
    export_html_report(aks, sio)
    assert sio.getvalue().startswith("<!DOCTYPE html>")

    bio = io.BytesIO()
    export_html_report(aks, bio)
    assert bio.getvalue().startswith(b"<!DOCTYPE html>")


def test_cli_html_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    uge = UGESong(title="CLI HTML")
    uge.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("F", 6)])
    src = tmp_path / "demo.uge"
    uge.save(src)

    out_html = tmp_path / "demo.html"
    rc = cli_main(["html", str(src), "-o", str(out_html), "--lint", "hugedriver", "--theme", "light"])
    assert rc == 0
    txt = out_html.read_text(encoding="utf-8")
    assert "CLI HTML" in txt and 'id="lint-panel"' in txt and 'data-theme="light"' in txt

    # Stdout output when -o omitted
    rc2 = cli_main(["html", str(src), "--no-instruments"])
    assert rc2 == 0
    stdout_doc = capsys.readouterr().out
    assert stdout_doc.startswith("<!DOCTYPE html>")
    assert 'id="instruments-panel"' not in stdout_doc


# ---------------------------------------------------------------------------
# Regressions folded from v1.6.1-v1.6.4 (#205, #206, #211, #218) + #225
# ---------------------------------------------------------------------------



from pulseroll import (  # noqa: E402
    ArkosSampleData,
    ArkosSpecialTrack,
    LSDJInstrument,
)
from pulseroll.cli import build_parser  # noqa: E402

_SVG_RE = re.compile(r"<svg\b.*?</svg>", re.DOTALL)


# regression #205, #206
def test_205_html_svg_xmlns_lsdj_sav_scoping_and_lazy_waves() -> None:
    # 1. Lazy wavetables remain undecoded after to_html()
    uge = UGESong(title="LazyWave")
    assert all(not w.is_decoded for w in uge.wavetables)
    doc_uge = uge.to_html()
    assert all(not w.is_decoded for w in uge.wavetables)
    assert 'xmlns="http://www.w3.org/2000/svg"' in doc_uge
    # Single-subsong report omits duplicated piano_roll_svg from JSON
    m = _JSON_TAG_RE.search(doc_uge)
    assert m is not None
    payload = json.loads(m.group(1))
    assert "piano_roll_svg" not in payload["subsongs"][0]
    # No duplicated data-tip on <rect class="pr-note">
    assert 'data-tip="' not in doc_uge

    # 2. Multi-subsong LSDJ .sav subsong asset scoping
    p0 = LSDJSong(name="SUBZERO", container_format="sav")
    p0.instruments[0] = LSDJInstrument(name="LEAD0")
    p0.set_song_chain(0, 0, 0)
    p0.set_chain_step(0, 0, 0)
    p0.set_cell(0, 0, 0, note="C-5", instrument=0)

    p1 = LSDJSong(name="SUBONE")
    p1.instruments[0] = LSDJInstrument(name="BASS1")
    p1.set_song_chain(0, 0, 0)
    p1.set_chain_step(0, 0, 0)
    p1.set_cell(0, 0, 0, note="C-4", instrument=0)
    p0.import_project(0, p1, name="SUBONE")

    doc_sub1 = p0.to_html(subsong=1)
    assert "BASS1" in doc_sub1
    assert "LEAD0" not in doc_sub1

    # Multi-subsong report embeds both project asset blocks and SVG with xmlns
    doc_all = p0.to_html()
    assert "LEAD0" in doc_all and "BASS1" in doc_all
    assert 'data-sub-pos="0"' in doc_all and 'data-sub-pos="1"' in doc_all
    m_all = _JSON_TAG_RE.search(doc_all)
    assert m_all is not None
    p_all = json.loads(m_all.group(1))
    assert 'xmlns="http://www.w3.org/2000/svg"' in p_all["subsongs"][1]["piano_roll_svg"]


def test_206_html_ticks_max_seconds_max_notes_and_polish() -> None:
    # Slow song (> 15 min) must NOT emit trailing dot ("0:00.") or explode tick count
    song = FTMSong(n_rows=256, speed=200, tempo=32, title="VeryLong\ufffe\uffff")
    song.instruments.append(FTMInstrument(index=0, name="Pad"))
    for r in range(0, 256, 2):
        song.set_cell(0, r, 0, note="C-4", instrument=0)

    doc = song.to_html(max_notes=20, include_lint="famitone2")
    assert "\ufffe" not in doc and "\uffff" not in doc
    assert ">0:00.<" not in doc
    assert ">0:00<" in doc
    # Tick count bounded (<= 20 vertical gridlines even on >15 min song)
    assert doc.count('class="pr-grid-v"') <= 20
    # Visible truncation banner for max_notes=20
    assert "Showing first 20 of" in doc
    # Styled severity badges in CSS
    assert ".badge.sev-err" in doc and ".badge.sev-warn" in doc and ".badge.sev-info" in doc

    # max_seconds scales x-axis duration so notes are NOT squished to the left edge
    doc_5s = song.to_html(max_seconds=5.0)
    svgs = _SVG_RE.findall(doc_5s)
    root = ET.fromstring(svgs[0])
    assert int(root.attrib["width"]) <= 800

    # Non-str title raises TypeError
    with pytest.raises(TypeError, match="title"):
        song_to_html(song, title=123)  # type: ignore[arg-type]


# regression #211
def test_211_html_max_seconds_zero_and_cli_lint_help() -> None:
    ftm = FTMSong(n_rows=32, title="ZeroSec")
    ftm.instruments.append(FTMInstrument(index=0, name="Pulse"))
    for r in range(32):
        ftm.set_cell(0, r, 0, note="C-4", instrument=0)

    doc = song_to_html(ftm, max_seconds=0.0)
    # Must NOT fall back to full-song scan emitting note rectangles
    assert 'class="pr-note"' not in doc

    # CLI html --help documents comma-separated --lint
    parser = build_parser()
    html_help = parser._subparsers._group_actions[0].choices["html"].format_help()  # type: ignore[union-attr]
    assert "repeatable or comma-separated" in html_help


# regression #218
def test_218_html_report_svg_zoom_and_bounded_lint_panel() -> None:
    ftm = FTMSong(n_rows=16, title="ZoomAndLint")
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0)
    doc = song_to_html(ftm, include_lint="general,famitone2")

    # SVG uses left-aligned preserveAspectRatio and JS scales BOTH width & height on zoom
    assert 'preserveAspectRatio="xMinYMin meet"' in doc
    assert 'svg.setAttribute("height", String(Math.round(svg.viewBox.baseVal.height * z)))' in doc
    assert "applyZoom(imported, activeZoom)" in doc

    # .lint-list has bounded max-height & overflow-y: auto so large lint lists don't blow up page height
    assert ".lint-list {" in doc
    assert "max-height: 420px; overflow-y: auto;" in doc


# regression #225
def test_html_report_zoom_button_sync_and_virtual_channels() -> None:
    # 1. Subsong switch syncs zoom buttons with activeZoom (no desync)
    ftm = FTMSong(n_rows=8, title="MultiSubZoom")
    ftm.add_subsong("Sub1")
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0)
    doc = song_to_html(ftm)
    assert "syncZoomButtons(activeZoom);" in doc
    assert "resetZoomButtons()" not in doc

    # 2. Arkos event_tracks Digidrum channel gets pill, label, and fits inside fallback SVG
    aks = ArkosSong(n_rows=8)
    aks.instruments.append(
        ArkosInstrument(name="Kick", instrument_type="sample", sample=ArkosSampleData(pcm_u8=b"\x80" * 32))
    )
    aks.subsongs[0].event_tracks[0] = ArkosSpecialTrack(index=0, cells={0: 1, 4: 1})
    doc_aks = song_to_html(aks)
    m_aks = _JSON_TAG_RE.search(doc_aks)
    assert m_aks is not None
    sub_aks = json.loads(m_aks.group(1))["subsongs"][0]
    assert len(sub_aks["channels"]) == 3
    assert len(sub_aks["piano_roll_channels"]) == 4
    assert sub_aks["piano_roll_channels"][3]["label"] == "Digidrum"
    assert "| Digidrum |" in doc_aks
    assert "| CH3 |" not in doc_aks

    # 3. VT2 TurboSound 2nd chip channels (3..5) get AY2 pills/labels
    vt1 = VT2Song(n_rows=8)
    vt2 = VT2Song(n_rows=8)
    vt1.set_note(0, 0, 0, "C-4", instrument=0)
    vt2.set_note(0, 0, 1, "E-4", instrument=0)
    vt1.second_chip = vt2
    doc_ts = song_to_html(vt1)
    m_ts = _JSON_TAG_RE.search(doc_ts)
    assert m_ts is not None
    sub_ts = json.loads(m_ts.group(1))["subsongs"][0]
    assert len(sub_ts["channels"]) == 3
    pr_labels = [c["label"] for c in sub_ts["piano_roll_channels"]]
    assert "AY2 B" in pr_labels
    assert "| AY2 B |" in doc_ts

    # 4. Unpitched fallback SVG expands .pr-bg height to include extra virtual channels
    aks_unpitched = ArkosSong(n_rows=8)
    aks_unpitched.instruments.append(
        ArkosInstrument(
            name="UnpitchedKick",
            instrument_type="sample",
            sample=ArkosSampleData(pcm_u8=b"\x80" * 32, digidrum_note=120),
        )
    )
    aks_unpitched.subsongs[0].event_tracks[0] = ArkosSpecialTrack(index=0, cells={0: 1})
    # Force fallback via a pitched-less song with extra channel event check on _build_piano_roll_svg
    from pulseroll import NoteEvent
    from pulseroll.html_report import _build_piano_roll_svg

    ev_extra = NoteEvent(
        start_seconds=0.0,
        duration_seconds=0.2,
        order_idx=0,
        row=0,
        channel=3,
        note="DIGI",
        midi_note=None,
        instrument=1,
        volume=None,
        chip="Digidrum",
        subsong=0,
        end_reason="song_end",
    )
    svg_fb, is_fb, _, _ = _build_piano_roll_svg(
        aks_unpitched,
        0,
        [ev_extra],
        total_seconds=1.0,
        max_seconds=None,
        loop_intro_seconds=None,
        labels=["A", "B", "C", "Digidrum"],
    )
    assert is_fb is True
    root_fb = ET.fromstring(svg_fb)
    bg_rect = next(el for el in root_fb if el.attrib.get("class") == "pr-bg")
    note_rect = next(el for el in root_fb if el.attrib.get("class") == "pr-note")
    bg_bottom = float(bg_rect.attrib["y"]) + float(bg_rect.attrib["height"])
    note_bottom = float(note_rect.attrib["y"]) + float(note_rect.attrib["height"])
    assert note_bottom <= bg_bottom
    assert "Digidrum" in svg_fb


# regression #231
def test_html_report_vt2_turbosound_always_emits_all_6_symmetric_pills() -> None:
    vt1 = VT2Song(n_rows=8)
    vt2 = VT2Song(n_rows=8)
    vt1.set_note(0, 0, 0, "C-4", instrument=0)
    # Sparse Chip 2: ONLY ch 4 (AY2 B) has a note; ch 3 (AY2 A) and ch 5 (AY2 C) are empty!
    vt2.set_note(0, 0, 1, "E-4", instrument=0)
    vt1.second_chip = vt2

    doc = song_to_html(vt1)
    m = _JSON_TAG_RE.search(doc)
    assert m is not None
    sub = json.loads(m.group(1))["subsongs"][0]
    assert [c["label"] for c in sub["channels"]] == ["AY1 A", "AY1 B", "AY1 C"]
    assert [c["label"] for c in sub["piano_roll_channels"]] == [
        "AY1 A",
        "AY1 B",
        "AY1 C",
        "AY2 A",
        "AY2 B",
        "AY2 C",
    ]
    assert "| AY1 A |" in doc and "| AY2 B |" in doc
    assert "Ch 3" not in doc and "AY-3-8910 #1 0" not in doc
