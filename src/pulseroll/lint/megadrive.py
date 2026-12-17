"""Mega Drive / Genesis YM2612 + SN76489 lint profile (``ym2612_psg``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..formats.dmf.systems import DMF_SYSTEM_GENESIS, DMF_SYSTEM_GENESIS_EXT
from ..formats.furnace.chips import (
    FUR_CHIP_SN76489,
    FUR_CHIP_YM2612,
    FUR_CHIP_YM2612_CSM,
    FUR_CHIP_YM2612_DUALPCM,
    FUR_CHIP_YM2612_DUALPCM_EXT,
    FUR_CHIP_YM2612_EXT,
    FUR_YM2612_CHIP_IDS,
    FUR_YM2612_EXT_CHIP_IDS,
)
from .helpers import (
    _NON_TRIGGER,
    _fur_chips,
    _incompatible_diag,
    _is_md_song,
    _iter_order_rows,
    _parse_semitone_safe,
    _sample_byte_size,
)
from .models import LintDiagnostic, LintLocation

if TYPE_CHECKING:
    from ..song import Song


# ---------------------------------------------------------------------------
# 4. Mega Drive / Genesis (`ym2612_psg`)
# ---------------------------------------------------------------------------


def _md_channel_roles(song: Song) -> tuple[set[int], set[int], set[int]]:
    """Return ``(ym2612_all_channels, fm6_channels, sn76489_tone_channels)`` for a Mega Drive song."""
    ym_all: set[int] = set()
    fm6: set[int] = set()
    psg_tone: set[int] = set()
    if song.FORMAT_NAME == "dmf":
        sid = int(getattr(song, "system_id", 0))
        if sid == DMF_SYSTEM_GENESIS:
            ym_all.update(range(6))
            fm6.add(5)
            psg_tone.update((6, 7, 8))
        elif sid == DMF_SYSTEM_GENESIS_EXT:
            ym_all.update(range(9))
            fm6.add(8)
            psg_tone.update((9, 10, 11))
        return ym_all, fm6, psg_tone

    if song.FORMAT_NAME == "fur":
        offset = 0
        for chip in _fur_chips(song):
            cid = int(getattr(chip, "chip_id", 0))
            ch_count = int(getattr(chip, "channels", 0) or 0)
            if cid in FUR_YM2612_CHIP_IDS:
                ym_all.update(range(offset, offset + ch_count))
                if cid in (FUR_CHIP_YM2612, FUR_CHIP_YM2612_DUALPCM):
                    fm6.add(offset + 5)
                elif cid in (FUR_CHIP_YM2612_EXT, FUR_CHIP_YM2612_CSM, FUR_CHIP_YM2612_DUALPCM_EXT):
                    fm6.add(offset + 8)
                # XGM variants dedicate separate PCM channels instead of sharing FM6
            elif cid == FUR_CHIP_SN76489:
                psg_tone.update((offset, offset + 1, offset + 2))
            offset += ch_count
    return ym_all, fm6, psg_tone


def _check_ym2612_psg(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_md_song(song):
        return _incompatible_diag("ym2612_psg", song, "a Mega Drive / Genesis module (Furnace YM2612 or DMF Genesis)")
    diags: list[LintDiagnostic] = []

    is_ext_ch3 = (
        (song.FORMAT_NAME == "dmf" and int(getattr(song, "system_id", 0)) == DMF_SYSTEM_GENESIS_EXT)
        or (
            song.FORMAT_NAME == "fur"
            and any(int(c.chip_id) in FUR_YM2612_EXT_CHIP_IDS for c in _fur_chips(song))
        )
    )
    if is_ext_ch3:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="MD002",
                target="ym2612_psg",
                message="YM2612 Channel 3 Extended / CSM mode is enabled; unsupported on some Genesis drivers (e.g. XGM1/Echo).",
                location=LintLocation(section="header"),
            )
        )

    for idx, inst in enumerate(song.instruments):
        ops: list[Any] = []
        fm_p = getattr(inst, "fm", None)
        if fm_p is not None:
            ops = list(getattr(fm_p, "operators", ()))
        if any(int(getattr(op, "ssg", 0) or getattr(op, "ssg_eg", 0) or 0) & 0x08 for op in ops):
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="MD003",
                    target="ym2612_psg",
                    message=f"Instrument {idx} uses YM2612 SSG-EG mode, which has hardware revision/emulator quirks and limited driver support.",
                    location=LintLocation(section="instruments", instrument=idx),
                )
            )

    total_pcm = sum(_sample_byte_size(s) for s in song.samples)
    if len(song.samples) > 63:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="MD004",
                target="ym2612_psg",
                message=f"Sample count ({len(song.samples)}) exceeds XGM1's 63-sample limit.",
                location=LintLocation(section="samples"),
            )
        )
    if total_pcm > 4 * 1024 * 1024:
        diags.append(
            LintDiagnostic(
                severity="error",
                code="MD004",
                target="ym2612_psg",
                message=f"Total PCM sample data ({total_pcm // 1024} KiB) exceeds standard 4 MiB Mega Drive cartridge ROM.",
                location=LintLocation(section="samples"),
            )
        )
    elif total_pcm > 256 * 1024:
        diags.append(
            LintDiagnostic(
                severity="warning",
                code="MD004",
                target="ym2612_psg",
                message=f"Total PCM sample data ({total_pcm // 1024} KiB) exceeds 256 KiB budget.",
                location=LintLocation(section="samples"),
            )
        )

    ym_all_channels, fm6_channels, psg_tone_channels = _md_channel_roles(song)

    def _inst_is_fm(inst_idx: int) -> bool:
        if not (0 <= inst_idx < len(song.instruments)):
            return False
        inst_obj = song.instruments[inst_idx]
        mode = getattr(inst_obj, "mode", None)
        fm_feat = getattr(inst_obj, "fm", None)
        inst_type = getattr(inst_obj, "type", None)
        return bool(
            mode == 1
            or (song.FORMAT_NAME == "fur" and (inst_type == 1 or (fm_feat is not None and inst_type != 4)))
        )

    for sub_idx in subsongs:
        dac_active = False
        dac_toggled = False
        csm_warned = False
        psg_low_count = 0
        fm6_last_inst: dict[int, int | None] = {}
        for o, r, row_cells in _iter_order_rows(song, sub_idx):
            # Pass 1 on row: apply YM2612 17xx (DAC toggle) and 18xx (Ch3 ext) effects ONLY on YM2612 channels
            for ch, cell in row_cells:
                if ch not in ym_all_channels:
                    continue
                for fx in cell.effects:
                    if fx is None:
                        continue
                    code_u = fx.code.upper()
                    param = fx.param or 0
                    if code_u == "17":
                        dac_active = param != 0
                        dac_toggled = True
                    elif code_u == "18" and param != 0 and not csm_warned:
                        csm_warned = True
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="MD002",
                                target="ym2612_psg",
                                message="Effect 18xx enables YM2612 Extended Ch3 / CSM mode; check target sound driver compatibility.",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            )
                        )
            # Pass 2 on row: check FM6/DAC conflict (including continuation notes) and SN76489 tone floor
            for ch, cell in row_cells:
                if ch in fm6_channels:
                    if cell.instrument is not None:
                        fm6_last_inst[ch] = cell.instrument
                    # DefleMask Genesis has no sample instrument type: once 1701 enables DAC mode,
                    # bare notes (cell.instrument is None) are DAC sample triggers, not FM6 continuations.
                    eff_inst = (
                        cell.instrument
                        if song.FORMAT_NAME == "dmf"
                        else (cell.instrument if cell.instrument is not None else fm6_last_inst.get(ch))
                    )
                    if dac_toggled and dac_active and cell.note and cell.note not in _NON_TRIGGER:
                        if eff_inst is not None and _inst_is_fm(eff_inst):
                            diags.append(
                                LintDiagnostic(
                                    severity="warning",
                                    code="MD001",
                                    target="ym2612_psg",
                                    message="FM instrument triggered on Channel 6 while DAC mode (17xx) is enabled.",
                                    location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch, instrument=eff_inst),
                                    suggestion="Disable DAC mode with 1700 before playing FM notes on Channel 6.",
                                )
                            )
                if ch in psg_tone_channels:
                    # Verified against exception.dmf vs exception.vgm: in Furnace and DefleMask (v14+),
                    # SN76489 10-bit divider 1017 (~110 Hz) maps to A-0 (semi=9).
                    semi = _parse_semitone_safe(cell.note)
                    if semi is not None and semi < 9 and psg_low_count < 16:
                        psg_low_count += 1
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="MD005",
                                target="ym2612_psg",
                                message=f"PSG note {cell.note} is below SN76489 hardware floor A-0 (~110 Hz on NTSC).",
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=ch),
                            )
                        )
    return diags


