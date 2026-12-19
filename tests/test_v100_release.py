"""v1.0.0 release regression tests for #112 and documentation/API invariants."""

from __future__ import annotations

import dataclasses
import importlib
import struct
from pathlib import Path

import pytest

from pulseroll import FormatError, FurnaceSong, probe_bytes
from pulseroll.formats.furnace.blocks import _peek_fur_info_tag

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _build_inf2_with_ins2(ins2_payloads: list[bytes]) -> bytes:
    sng2_payload = (
        struct.pack("<fBBHHBBHHB", 60.0, 1, 1, 16, 1, 4, 16, 150, 150, 1)
        + struct.pack("<16H", 6, *([0] * 15))
        + b"\x00\x00\x00\x01\x00\x00\x00\x00"
        + struct.pack("<I", 0)
    )
    sng2_blk = b"SNG2" + struct.pack("<I", len(sng2_payload)) + sng2_payload
    ins_blks = [b"INS2" + struct.pack("<I", len(p)) + p for p in ins2_payloads]

    def _make_inf2(sng_off: int, ins_ptrs: list[int]) -> bytes:
        body = bytearray()
        body += b"\x00" * 8
        body += struct.pack("<fBfHH", 440.0, 1, 1.0, 1, 1)
        body += struct.pack("<HHfff", 0x03, 1, 1.0, 0.0, 0.0)
        body += struct.pack("<IB", 0, 1)
        body += struct.pack("<BII", 0x01, 1, sng_off)
        body += struct.pack("<BI", 0x04, len(ins_ptrs))
        body += struct.pack(f"<{len(ins_ptrs)}I", *ins_ptrs)
        body += b"\x00"
        return b"INF2" + struct.pack("<I", len(body)) + bytes(body)

    dummy = _make_inf2(0, [0] * len(ins_blks))
    cursor = 32 + len(dummy)
    sng_off = cursor
    cursor += len(sng2_blk)
    ins_ptrs: list[int] = []
    for blk in ins_blks:
        ins_ptrs.append(cursor)
        cursor += len(blk)
    inf2_blk = _make_inf2(sng_off, ins_ptrs)
    header = b"-Furnace module-" + struct.pack("<HHIQ", 245, 0, 32, 0)
    return header + inf2_blk + sng2_blk + b"".join(ins_blks)


def test_112_1_furnace_ne_sm_gb_features_charged_against_budget() -> None:
    # NE: 2048 entries * 128 B = 262,144 B per INS2 -> 260 distinct INS2 exceeds 64 MiB budget
    ne_body = b"\x01" + (b"\x00\x00" * 2048)
    ne_ins = struct.pack("<HH", 245, 0) + b"NE" + struct.pack("<H", len(ne_body)) + ne_body + b"EN"
    fur_ne = _build_inf2_with_ins2([ne_ins] * 265)
    with pytest.raises(FormatError, match="INS2 NE feature exceeds memory budget"):
        FurnaceSong.from_bytes(fur_ne)

    # SM: 1024 entries * 128 B = 131,072 B per INS2 -> 520 distinct INS2 exceeds 64 MiB budget
    sm_body = struct.pack("<HBB", 0, 1, 0) + (b"\x00\x00\xff\xff" * 1024)
    sm_ins = struct.pack("<HH", 245, 0) + b"SM" + struct.pack("<H", len(sm_body)) + sm_body + b"EN"
    fur_sm = _build_inf2_with_ins2([sm_ins] * 525)
    with pytest.raises(FormatError, match="INS2 SM feature exceeds memory budget"):
        FurnaceSong.from_bytes(fur_sm)

    # GB: 255 entries * 128 B = 32,640 B per INS2 -> 2100 distinct INS2 exceeds 64 MiB budget
    gb_body = bytes([0, 0, 0, 255]) + (b"\x00\x00\x00" * 255)
    gb_ins = struct.pack("<HH", 245, 0) + b"GB" + struct.pack("<H", len(gb_body)) + gb_body + b"EN"
    fur_gb = _build_inf2_with_ins2([gb_ins] * 2100)
    with pytest.raises(FormatError, match="INS2 GB feature exceeds memory budget"):
        FurnaceSong.from_bytes(fur_gb)


def test_112_2_dataclasses_replace_on_legacy_furnace_instrument_persists_edits() -> None:
    s = FurnaceSong.from_file(FIXTURES_DIR / "furnace_v119_info_inst.fur")
    assert s.instruments
    s.instruments[0] = dataclasses.replace(s.instruments[0], name="NewName")
    reloaded = FurnaceSong.from_bytes(s.to_bytes())
    assert reloaded.instruments[0].name == "NewName"


def test_112_4_register_absent_from_format_all_and_oversized_uncompressed_fur_probe_bytes() -> None:
    for fmt in ("furnace", "famitracker", "ahx", "dmf", "vt2", "goattracker", "bambootracker", "rad", "a2m"):
        mod = importlib.import_module(f"pulseroll.formats.{fmt}")
        assert "register" not in mod.__all__, f"'register' leaked in pulseroll.formats.{fmt}.__all__"
        assert callable(mod.register)

    # >64 MiB uncompressed .fur rejected by _peek_fur_info_tag() and probe_bytes()
    base = FurnaceSong(compressed=False).to_bytes()
    huge = base + bytes(65 * 1024 * 1024)
    tag, err = _peek_fur_info_tag(huge, huge[:32], False, 32)
    assert tag is None and err is not None and "exceeds safety limit" in err
    pr = probe_bytes(huge, filename="huge.fur")
    assert pr.supported is False
    assert any("exceeds maximum allowed size" in e for e in pr.errors)
    pr_fur = probe_bytes(huge, filename="huge.fur", max_input_bytes=len(huge))
    assert pr_fur.supported is False
    assert any("exceeds safety limit" in e for e in pr_fur.errors)
