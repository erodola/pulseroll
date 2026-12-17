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
