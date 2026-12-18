"""NES hardware and sound-driver lint profiles (``nes_hardware``, ``famitone2``, ``ggsound``, ``famistudio``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..formats.dmf.systems import DMF_SYSTEM_NES_FDS, DMF_SYSTEM_NES_VRC7
from ..formats.furnace.chips import FUR_NES_BASE_CHIP_IDS, chip_name
from .helpers import (
    _dpcm_sample_bytes,
    _fur_chips,
    _incompatible_diag,
    _is_nes_song,
    _iter_order_cells,
    _nes_2a03_channel_kind,
    _normalize_nes_effect_code,
    _parse_semitone_safe,
)
from .models import LintDiagnostic, LintLocation

if TYPE_CHECKING:
    from ..song import Song


# ---------------------------------------------------------------------------
# 2. NES Hardware & Drivers (`nes_hardware`, `famitone2`, `ggsound`, `famistudio`)
# ---------------------------------------------------------------------------


def _nes_expansion_summary(song: Song) -> tuple[int, str]:
    """Return ``(expansion_chip_count, human_detail)`` for an NES module."""
    if song.FORMAT_NAME == "ftm":
        exp = int(getattr(song, "expansion", 0) or 0)
        exp_bits = bin(exp).count("1")
        if exp_bits > 0:
            return exp_bits, f"expansion mask={exp:#x}"
        ch_ids = list(getattr(song, "channel_ids", ()) or ())
        extra_cids = [cid for cid in ch_ids if cid not in (0, 1, 2, 3, 4)]
        max_ch = max((sub.n_channels for sub in song.subsongs), default=0)
        if extra_cids or max_ch > 5:
            return 1, f"non-2A03 channels (n_channels={max_ch}, channel_ids={ch_ids})"
        return 0, ""
    if song.FORMAT_NAME == "fur":
        exp_names = [
            chip_name(int(c.chip_id))
            for c in _fur_chips(song)
            if int(c.chip_id) not in FUR_NES_BASE_CHIP_IDS
        ]
        return len(exp_names), ", ".join(exp_names)
    if song.FORMAT_NAME == "dmf":
        sid = int(getattr(song, "system_id", 0))
        if sid == DMF_SYSTEM_NES_VRC7:
            return 1, "VRC7"
        if sid == DMF_SYSTEM_NES_FDS:
            return 1, "FDS"
    return 0, ""


def _ftm_seq_binding(inst: Any, seq_type: int) -> tuple[bool, int]:
    """Safely extract ``(enabled, seq_index)`` from ``inst.sequences`` even if mutated."""
    seqs = getattr(inst, "sequences", ())
    if isinstance(seqs, (list, tuple)) and 0 <= seq_type < len(seqs):
        entry = seqs[seq_type]
        if isinstance(entry, (tuple, list)) and len(entry) == 2:
            return bool(entry[0]), int(entry[1])
    return False, 0


_NES_DPCM_SINGLE_MAX_BYTES = 4081   # NES $4013 register max: 16 * 255 + 1
_NES_DPCM_MAX_START_OFFSET = 16320  # $FFC0 - $C000 (max $4012 start address)
_NES_DPCM_UNBANKED_MAX = 16369      # $C000..$FFF0 respecting 6502 vectors at $FFFA-$FFFF


def _check_nes_dpcm_bank(
    song: Song,
    target: str,
    code_size: str,
    *,
    hard_limit: int = _NES_DPCM_UNBANKED_MAX,
    warn_limit: int = 12288,
    max_samples: int = 63,
    check_unbanked_start_addr: bool = True,
) -> list[LintDiagnostic]:
    diags: list[LintDiagnostic] = []
    # DefleMask stores 8/16-bit PCM wire bytes (not 1-bit DPCM), so skip DMF sample wire checks
    if song.FORMAT_NAME not in ("ftm", "fur"):
        return diags

    dpcm_items: list[tuple[int, Any]] = []
    for i, smp in enumerate(song.samples):
        if song.FORMAT_NAME == "fur":
            # Strictly require depth == 1 (never coerce depth == 0 into 1)
            raw_depth = getattr(smp, "depth", None)
            if raw_depth != 1:
                continue
        dpcm_items.append((song._sample_slot(i, smp), smp))

    if len(dpcm_items) > max_samples:
        diags.append(
            LintDiagnostic(
                severity="error",
                code=code_size,
                target=target,
                message=f"DPCM sample count ({len(dpcm_items)}) exceeds limit of {max_samples}.",
                location=LintLocation(section="samples"),
            )
        )

    offset = 0
    for idx, (slot, smp) in enumerate(dpcm_items):
        sz = _dpcm_sample_bytes(smp)
        if sz <= 0:
            continue
        # Align start address of each subsequent sample to 64-byte $4012 boundary (no trailing padding after final sample)
        if idx > 0 and offset % 64 != 0:
            offset = ((offset + 63) // 64) * 64
        if check_unbanked_start_addr and offset > _NES_DPCM_MAX_START_OFFSET:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code=code_size,
                    target=target,
                    message=(
                        f"DPCM sample {slot} start offset ({offset} bytes) exceeds NES $4012 "
                        f"maximum start address $FFC0 ({_NES_DPCM_MAX_START_OFFSET} bytes)."
                    ),
                    location=LintLocation(section="samples", sample=slot),
                )
            )
        if sz > _NES_DPCM_SINGLE_MAX_BYTES:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code=code_size,
                    target=target,
                    message=(
                        f"DPCM sample {slot} ({sz} bytes) exceeds NES $4013 hardware single-sample "
                        f"maximum of {_NES_DPCM_SINGLE_MAX_BYTES} bytes (16 * 255 + 1)."
                    ),
                    location=LintLocation(section="samples", sample=slot),
                    suggestion="Trim or split the DPCM sample into <= 4,081-byte chunks.",
                )
            )
        elif (sz - 1) % 16 != 0:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code=code_size,
                    target=target,
                    message=f"DPCM sample {slot} length ({sz} bytes) is not 16*n + 1.",
                    location=LintLocation(section="samples", sample=slot),
                    suggestion="Pad DPCM samples to (16 * n + 1) bytes for exact NES DMC register length.",
                )
            )
        offset += sz

    if offset > hard_limit:
        diags.append(
            LintDiagnostic(
                severity="error",
                code=code_size,
                target=target,
                message=(
                    f"Aligned DPCM sample bank ({offset} bytes) exceeds the "
                    f"{hard_limit}-byte NES unbanked DPCM window ($C000-$FFF0)."
                ),
                location=LintLocation(section="samples"),
                suggestion="Shorten or downsample DPCM samples, or use bankswitched DPCM.",
            )
        )
    elif offset > warn_limit:
        if warn_limit == _NES_DPCM_UNBANKED_MAX and hard_limit > _NES_DPCM_UNBANKED_MAX:
            warn_msg = (
                f"Aligned DPCM sample bank ({offset} bytes) exceeds the {_NES_DPCM_UNBANKED_MAX}-byte "
                f"unbanked NES $C000-$FFF0 window and requires DPCM bankswitching "
                f"(within {hard_limit}-byte banked limit)."
            )
            warn_sug = "Enable DPCM bankswitching in your mapper/driver build, or trim samples to <= 16,369 bytes."
        else:
            warn_msg = f"Aligned DPCM sample bank uses {offset}/{hard_limit} bytes ({offset * 100 // hard_limit}%)."
            warn_sug = ""
        diags.append(
            LintDiagnostic(
                severity="warning",
                code=code_size,
                target=target,
                message=warn_msg,
                location=LintLocation(section="samples"),
                suggestion=warn_sug,
            )
        )
    return diags


def _check_nes_hardware(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("nes_hardware", song, "an NES / 2A03 module (.ftm/.0cc/.dnm, Furnace NES, or DMF NES)")
    diags: list[LintDiagnostic] = []

    exp_count, exp_detail = _nes_expansion_summary(song)
    if exp_count > 0:
        diags.append(
            LintDiagnostic(
                severity="info",
                code="NES001",
                target="nes_hardware",
                message=f"Module uses expansion audio hardware ({exp_detail}); requires expansion-capable cartridge/Famicom.",
                location=LintLocation(section="header"),
            )
        )

    diags.extend(_check_nes_dpcm_bank(song, "nes_hardware", "NES002"))

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if abs(sub.tick_hz - 60.0) > 1.5 and abs(sub.tick_hz - 50.0) > 1.5 and song.FORMAT_NAME == "ftm":
            engine_spd = int(getattr(song, "engine_speed", 0) or 0)
            if engine_spd not in (0, 50, 60):
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="NES003",
                        target="nes_hardware",
                        message=f"Custom engine rate ({engine_spd} Hz) requires custom NES IRQ timing beyond NMI VBlank.",
                        location=LintLocation(subsong=sub_idx),
                    )
                )
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            kind = _nes_2a03_channel_kind(song, sub_idx, ch)
            if kind not in ("pulse", "triangle"):
                continue
            semi = _parse_semitone_safe(cell.note)
            if semi is None:
                continue
            # NTSC 2A03 11-bit period t <= 2047: in tracker octave notation (A-3 = 440 Hz),
            # A-0 (semi=9) has period 2033 (55.0 Hz Pulse / 27.5 Hz Triangle); G#0 (2154) overflows.
            if semi < 9 or semi > 95:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="NES004",
                        target="nes_hardware",
                        message=f"Note {cell.note} on 2A03 {kind} is outside stock 11-bit period range (A-0..B-7).",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                    )
                )
    return diags


_FAMITONE2_ALLOWED_EFFECTS = frozenset({"B", "D", "F"})


def _check_famitone2(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("famitone2", song, "an NES 2A03 module (.ftm/.0cc/.dnm, Furnace NES, or DMF NES)")
    diags: list[LintDiagnostic] = []

    exp_count, exp_detail = _nes_expansion_summary(song)
    if exp_count > 0:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FT2001",
                target="famitone2",
                message=f"FamiTone2 supports stock 2A03 only; expansion audio ({exp_detail}) is not supported.",
                location=LintLocation(section="header"),
                suggestion="Remove expansion chips or switch to FamiStudio Sound Engine.",
            )
        )

    if len(song.subsongs) > 17:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FT2007",
                target="famitone2",
                message=f"Subsong count ({len(song.subsongs)}) exceeds FamiTone2 text2data limit of 17 (MAX_SUB_SONGS = 17).",
                location=LintLocation(section="header"),
            )
        )

    if len(song.instruments) > 64:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FT2006",
                target="famitone2",
                message=f"Instrument count ({len(song.instruments)}) exceeds FamiTone2 limit of 64.",
                location=LintLocation(section="instruments"),
            )
        )

    diags.extend(_check_nes_dpcm_bank(song, "famitone2", "FT2006"))

    if song.FORMAT_NAME == "ftm":
        for inst in song.instruments:
            inst_idx = int(getattr(inst, "index", 0))
            dpcm_km = getattr(inst, "dpcm_keymap", {}) or {}
            has_vol_env, _ = _ftm_seq_binding(inst, 0)
            # text2data.cpp:969-973: melodic/noise instruments must have a volume envelope
            if not has_vol_env and not dpcm_km:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="FT2006",
                        target="famitone2",
                        message=f"Instrument {inst_idx} ({getattr(inst, 'name', '')!r}) has no volume envelope (required by FamiTone2 text2data).",
                        location=LintLocation(section="instruments", instrument=inst_idx),
                        suggestion="Attach a volume sequence (seq_type=0) to every melodic/noise instrument.",
                    )
                )
            # text2data.cpp:1008,1018: KEYDPCM must be in C-1..D-6 (12..74) and on instrument 0
            if dpcm_km:
                if inst_idx > 0:
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="FT2006",
                            target="famitone2",
                            message=f"Instrument {inst_idx} defines DPCM keymap entries; FamiTone2 text2data only reads KEYDPCM from instrument 0.",
                            location=LintLocation(section="instruments", instrument=inst_idx),
                        )
                    )
                for note_idx in sorted(dpcm_km):
                    if note_idx < 12 or note_idx > 74:
                        diags.append(
                            LintDiagnostic(
                                severity="error",
                                code="FT2004",
                                target="famitone2",
                                message=f"KEYDPCM note index {note_idx} on instrument {inst_idx} is outside FamiTone2 range C-1..D-6 (12..74).",
                                location=LintLocation(section="instruments", instrument=inst_idx),
                            )
                        )

        for seq in getattr(song, "sequences", ()):
            if getattr(seq, "release", -1) >= 0:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="FT2006",
                        target="famitone2",
                        message=f"FTM sequence type={seq.seq_type} idx={seq.index} uses a release point, which FamiTone2 ignores.",
                        location=LintLocation(section="sequences"),
                    )
                )
            if getattr(seq, "seq_type", 0) == 3 and getattr(seq, "data", []):
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="FT2006",
                        target="famitone2",
                        message=f"Hi-Pitch sequence idx={seq.index} is not supported by FamiTone2.",
                        location=LintLocation(section="sequences"),
                    )
                )
            if getattr(seq, "seq_type", 0) == 4 and len(set(getattr(seq, "data", ()))) > 1:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="FT2006",
                        target="famitone2",
                        message=f"Duty sequence idx={seq.index} has multiple steps; FamiTone2 only uses step 0.",
                        location=LintLocation(section="sequences"),
                    )
                )

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if sub.n_rows > 256:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="FT2007",
                    target="famitone2",
                    message=f"Subsong {sub_idx} pattern length ({sub.n_rows} rows) exceeds FamiTone2 MAX_ROWS (256).",
                    location=LintLocation(subsong=sub_idx),
                )
            )

        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            if cell.volume is not None:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="FT2002",
                        target="famitone2",
                        message=f"Volume column ({cell.volume:X}) is ignored by FamiTone2.",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Express volume changes via instrument volume envelopes instead.",
                    )
                )
            if cell.note == "release":
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="FT2003",
                        target="famitone2",
                        message="Note release ('===') is rejected by FamiTone2 text2data.",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Replace with note cut ('---') or envelope fade.",
                    )
                )
            kind = _nes_2a03_channel_kind(song, sub_idx, ch)
            # text2data.cpp:1251,1273: Pulse, Triangle, AND DPCM notes must lie in C-1..D-6 (12..74)
            if kind in ("pulse", "triangle", "dpcm"):
                semi = _parse_semitone_safe(cell.note)
                if semi is not None and (semi < 12 or semi > 74):
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2004",
                            target="famitone2",
                            message=f"Note {cell.note} on {kind} is outside FamiTone2 supported range C-1..D-6.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Transpose note into C-1..D-6.",
                        )
                    )
            for col_idx, fx in enumerate(cell.effects):
                if fx is None:
                    continue
                if col_idx >= 1:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2005",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' in extra column {col_idx} exceeds FamiTone2's 1-effect-column limit.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
                code_u = _normalize_nes_effect_code(song, fx.code)
                param = fx.param or 0
                if code_u not in _FAMITONE2_ALLOWED_EFFECTS:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' is not supported by FamiTone2.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Only backward/self Bxx, D00, and F01..F1F are supported by FamiTone2.",
                        )
                    )
                elif code_u == "B" and param > o:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Forward jump '{fx.raw()}' (target order {param} > current order {o}) is rejected by FamiTone2 text2data.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Reorder patterns so Bxx only jumps backward or to the current order.",
                        )
                    )
                elif code_u == "D" and param != 0:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' uses non-zero skip target ({param}); FamiTone2 only supports D00.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            suggestion="Replace with D00.",
                        )
                    )
                elif code_u == "F" and (param == 0 or param >= 0x20):
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="FT2003",
                            target="famitone2",
                            message=f"Effect '{fx.raw()}' sets tempo or speed 0; FamiTone2 only supports speed F01..F1F.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


# Stock gradualgames/ggsound ft_txt_to_asm.py supports ONLY Bxx (Fxx is silently ignored)
_GGSOUND_ALLOWED_EFFECTS = frozenset({"B"})


def _check_ggsound(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("ggsound", song, "an NES 2A03 module (.ftm/.0cc/.dnm, Furnace NES, or DMF NES)")
    diags: list[LintDiagnostic] = []

    exp_count, exp_detail = _nes_expansion_summary(song)
    if exp_count > 0:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="GGS001",
                target="ggsound",
                message=f"GGSound supports stock NES 2A03 only; expansion audio ({exp_detail}) is not supported.",
                location=LintLocation(section="header"),
            )
        )

    diags.extend(_check_nes_dpcm_bank(song, "ggsound", "GGS004", max_samples=64))

    # ggsound.inc / README: up to 127 user instruments (128 slots total)
    if len(song.instruments) > 127:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="GGS005",
                target="ggsound",
                message=f"Instrument count ({len(song.instruments)}) exceeds GGSound's 127-instrument limit.",
                location=LintLocation(section="instruments"),
            )
        )

    if song.FORMAT_NAME == "ftm":
        # Key by (chip, seq_type, index) so expansion sequences (e.g. N163) never overwrite 2A03 macros
        seq_by_key: dict[tuple[str, int, int], Any] = {
            (str(getattr(s, "chip", "2a03") or "2a03").lower(), int(getattr(s, "seq_type", 0)), int(getattr(s, "index", 0))): s
            for s in getattr(song, "sequences", ())
        }
        for inst in song.instruments:
            if int(getattr(inst, "inst_type", 1)) != 1:
                continue
            inst_idx = int(getattr(inst, "index", 0))
            dpcm_km = getattr(inst, "dpcm_keymap", {}) or {}
            has_vol_env, _ = _ftm_seq_binding(inst, 0)
            if not has_vol_env and not dpcm_km:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS006",
                        target="ggsound",
                        message=f"Instrument {inst_idx} ({getattr(inst, 'name', '')!r}) is missing a mandatory volume envelope for GGSound.",
                        location=LintLocation(section="instruments", instrument=inst_idx),
                        suggestion="Attach a volume sequence (seq_type=0) to every melodic/noise instrument.",
                    )
                )
            # ft_txt_to_asm.py:459-467, 573-616 packs all 4 envelopes (vol, pitch, duty, arp) plus a
            # 5-byte header into a single <= 256-byte compact block. Unattached default_arpeggio has
            # values=[] (1 byte: ENV_STOP), whereas default vol/pitch/duty emit [0, ENV_STOP] (2 bytes).
            compact_bytes = 5
            for seq_type in (0, 2, 4, 1):
                seq_en, seq_idx = _ftm_seq_binding(inst, seq_type)
                if seq_en:
                    seq_obj = seq_by_key.get(("2a03", seq_type, seq_idx))
                    if seq_obj is not None:
                        s_data = getattr(seq_obj, "data", ())
                        s_loop = int(getattr(seq_obj, "loop", -1))
                        compact_bytes += len(s_data) + (2 if s_loop >= 0 else 1)
                        continue
                compact_bytes += 1 if seq_type == 1 else 2
            if compact_bytes > 256:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS006",
                        target="ggsound",
                        message=(
                            f"Instrument {inst_idx} ({getattr(inst, 'name', '')!r}) compact envelope block "
                            f"is {compact_bytes} bytes (> 256-byte GGSound ft_txt_to_asm.py limit)."
                        ),
                        location=LintLocation(section="instruments", instrument=inst_idx),
                        suggestion="Shorten the instrument's combined vol/pitch/duty/arp envelopes or split into two instruments.",
                    )
                )
        for seq in getattr(song, "sequences", ()):
            if getattr(seq, "chip", "2a03") != "2a03":
                continue
            seq_data = getattr(seq, "data", ())
            if getattr(seq, "seq_type", 0) == 3 and seq_data:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS006",
                        target="ggsound",
                        message=f"Hi-Pitch sequence idx={seq.index} crashes GGSound ft_txt_to_asm.py (KeyError: 3).",
                        location=LintLocation(section="sequences"),
                        suggestion="Remove Hi-Pitch macros and use standard Pitch macros (seq_type=2).",
                    )
                )
            if len(seq_data) > 256:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS006",
                        target="ggsound",
                        message=f"FTM sequence type={seq.seq_type} idx={seq.index} length ({len(seq_data)}) exceeds GGSound's 256-byte envelope limit.",
                        location=LintLocation(section="sequences"),
                    )
                )
            if getattr(seq, "release", -1) >= 0:
                diags.append(
                    LintDiagnostic(
                        severity="warning",
                        code="GGS006",
                        target="ggsound",
                        message=f"FTM sequence type={seq.seq_type} idx={seq.index} uses a release point unsupported by GGSound.",
                        location=LintLocation(section="sequences"),
                    )
                )

    for sub_idx in subsongs:
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            if cell.volume is not None:
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS002",
                        target="ggsound",
                        message=f"Volume column ({cell.volume:X}) is not supported by GGSound.",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Use instrument volume envelopes instead.",
                    )
                )
            if cell.note == "release":
                diags.append(
                    LintDiagnostic(
                        severity="error",
                        code="GGS003",
                        target="ggsound",
                        message="Note release ('===') emits invalid assembler syntax in GGSound ft_txt_to_asm.py.",
                        location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        suggestion="Replace with note cut ('---').",
                    )
                )
            kind = _nes_2a03_channel_kind(song, sub_idx, ch)
            if kind in ("pulse", "triangle"):
                semi = _parse_semitone_safe(cell.note)
                if semi is not None and (semi < 0 or semi > 95):
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="GGS005",
                            target="ggsound",
                            message=f"Note {cell.note} is outside GGSound's 96-note table (C-0..B-7).",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
            for fx in cell.effects:
                if fx is None:
                    continue
                code_u = _normalize_nes_effect_code(song, fx.code)
                if code_u not in _GGSOUND_ALLOWED_EFFECTS:
                    diags.append(
                        LintDiagnostic(
                            severity="error",
                            code="GGS003",
                            target="ggsound",
                            message=f"Effect '{fx.raw()}' is not supported by GGSound ft_txt_to_asm.py (only Bxx is supported).",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


# Per official FamiStudio docs: Cxx (Halt) IS supported; 7xy (tremolo), W/X/Y DPCM, and 2A03 Pulse H/I sweep are not
_FAMISTUDIO_WARN_EFFECTS = frozenset({"7", "W", "X", "Y"})


def _check_famistudio(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_nes_song(song):
        return _incompatible_diag("famistudio", song, "an NES module (.ftm/.0cc/.dnm, Furnace NES, or DMF NES)")
    diags: list[LintDiagnostic] = []

    exp_count, exp_detail = _nes_expansion_summary(song)
    if exp_count > 1:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="FST003",
                target="famistudio",
                message=f"Multiple simultaneous NES expansion chips ({exp_detail}) are not supported by FamiStudio Sound Engine.",
                location=LintLocation(section="header"),
                suggestion="Limit the song to at most one expansion chip.",
            )
        )

    diags.extend(
        _check_nes_dpcm_bank(
            song,
            "famistudio",
            "FST002",
            hard_limit=262_144,
            warn_limit=_NES_DPCM_UNBANKED_MAX,
            max_samples=64,
            check_unbanked_start_addr=False,
        )
    )

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        if len(set(sub.speeds)) > 1:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="FST004",
                    target="famistudio",
                    message=f"Subsong {sub_idx} uses multi-step groove speeds ({list(sub.speeds)}); verify FamiStudio groove mode.",
                    location=LintLocation(subsong=sub_idx),
                )
            )
        for o, r, ch, _tid, cell in _iter_order_cells(song, sub_idx):
            ch_kind = _nes_2a03_channel_kind(song, sub_idx, ch)
            for fx in cell.effects:
                if fx is None:
                    continue
                code_u = _normalize_nes_effect_code(song, fx.code)
                if code_u in _FAMISTUDIO_WARN_EFFECTS or (ch_kind == "pulse" and code_u in ("H", "I")):
                    diags.append(
                        LintDiagnostic(
                            severity="warning",
                            code="FST001",
                            target="famistudio",
                            message=f"Effect '{fx.raw()}' is not supported by FamiStudio Sound Engine.",
                            location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                        )
                    )
    return diags


