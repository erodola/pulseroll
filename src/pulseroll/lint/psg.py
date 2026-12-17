"""AY-3-8912 / YM2149F / Arkos Tracker multi-PSG lint profile (``arkos_psg``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..formats.furnace.chips import FUR_PSG_CHIP_IDS
from .helpers import (
    _NON_TRIGGER,
    _fur_chips,
    _incompatible_diag,
    _is_psg_song,
    _iter_order_cells,
    _iter_order_rows,
)
from .models import LintDiagnostic, LintLocation

if TYPE_CHECKING:
    from ..song import Song


# ---------------------------------------------------------------------------
# 6. Multi-PSG / Arkos (`arkos_psg`)
# ---------------------------------------------------------------------------


_ARKOS_HW_ENV_LINKS = frozenset({
    "hardwareOnly",
    "softwareAndHardware",
    "softwareToHardware",
    "hardwareToSoftware",
})


def _check_arkos_psg(song: Song, subsongs: Sequence[int]) -> list[LintDiagnostic]:
    if not _is_psg_song(song):
        return _incompatible_diag("arkos_psg", song, "an AY-3-8912 / YM2149F PSG module (.aks, .vt2, or Furnace/DMF AY/YM)")
    diags: list[LintDiagnostic] = []

    if song.FORMAT_NAME == "arkos":
        digi_bytes = 0
        for idx, inst in enumerate(song.instruments):
            if getattr(inst, "instrument_type", "") in ("digi", "sample"):
                smp = getattr(inst, "sample", None)
                if smp is not None:
                    sz = len(getattr(smp, "pcm_u8", b""))
                    digi_bytes += sz
                    # AkgExporter.cpp:544-548 / SampleCodeGenerator.cpp:20: 16-bit end-address cap
                    if sz > 65_535:
                        diags.append(
                            LintDiagnostic(
                                severity="error",
                                code="PSG002",
                                target="arkos_psg",
                                message=(
                                    f"Sample instrument {idx} ({getattr(inst, 'name', '')!r}) size "
                                    f"({sz} bytes) exceeds Arkos 16-bit sample limit of 65,535 bytes."
                                ),
                                location=LintLocation(section="instruments", instrument=idx),
                                suggestion="Trim or downsample the sample to <= 65,535 bytes.",
                            )
                        )
        if digi_bytes > 32 * 1024:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="PSG002",
                    target="arkos_psg",
                    message=f"Total sample/digidrum data ({digi_bytes // 1024} KiB) exceeds typical 32 KiB 8-bit RAM budget (CPC/ZX/MSX).",
                    location=LintLocation(section="instruments"),
                )
            )

        # InlineArpeggioConverter.cpp:94 / AkgExporter.cpp:51: > 255 total (named + inline) arpeggios hard-fails
        named_arps = max(0, len(getattr(song, "arpeggios", ())) - 1)
        inline_arps: set[tuple[str, int]] = set()
        for all_sub_idx in range(len(song.subsongs)):
            for _o, _r, _ch, _tid, cell in _iter_order_cells(song, all_sub_idx):
                for fx in cell.effects:
                    if fx is None:
                        continue
                    letter = fx.code[:1].upper()
                    if letter in ("B", "C"):  # arpeggio3Notes / arpeggio4Notes
                        hi = int(fx.code[1], 16) if len(fx.code) >= 2 else 0
                        lval = (hi << 8) | (fx.param or 0)
                        if lval != 0:
                            inline_arps.add((letter, lval))
        total_arps = named_arps + len(inline_arps)
        if total_arps > 255:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    code="PSG004",
                    target="arkos_psg",
                    message=(
                        f"Total arpeggios ({total_arps}: {named_arps} named + {len(inline_arps)} unique inline) "
                        "exceed Arkos AKG/AKM exporter limit of 255."
                    ),
                    location=LintLocation(section="arpeggios"),
                    suggestion="Consolidate inline arpeggio effects into shared arpeggio tables.",
                )
            )

    if song.FORMAT_NAME == "vt2" and song._auxiliary_song() is not None:
        diags.append(
            LintDiagnostic(
                severity="info",
                code="PSG001",
                target="arkos_psg",
                message="Dual-chip VT2 TurboSound module uses 2 PSG chips (6 channels); requires TurboSound hardware expansion.",
                location=LintLocation(section="header"),
            )
        )
    elif song.FORMAT_NAME == "fur":
        n_psg_chips = sum(1 for c in _fur_chips(song) if int(c.chip_id) in FUR_PSG_CHIP_IDS)
        if n_psg_chips > 1:
            diags.append(
                LintDiagnostic(
                    severity="info",
                    code="PSG001",
                    target="arkos_psg",
                    message=f"Module uses {n_psg_chips} AY/YM PSG chips ({n_psg_chips * 3} channels); requires multi-PSG expansion (e.g. TurboSound/PlayCity).",
                    location=LintLocation(section="header"),
                )
            )

    for sub_idx in subsongs:
        sub = song.subsongs[sub_idx]
        psgs = getattr(sub, "psgs", None)
        if psgs is not None and len(psgs) > 1:
            diags.append(
                LintDiagnostic(
                    severity="info",
                    code="PSG001",
                    target="arkos_psg",
                    message=f"Subsong {sub_idx} uses {len(psgs)} PSG chips ({sub.n_channels} channels); requires multi-PSG expansion (e.g. PlayCity/TurboSound).",
                    location=LintLocation(subsong=sub_idx),
                )
            )
        if sub.tick_hz > 60.5:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    code="PSG003",
                    target="arkos_psg",
                    message=f"Subsong {sub_idx} replay frequency ({sub.tick_hz:.1f} Hz) exceeds 50/60 Hz VBlank; requires multi-IRQ raster playback.",
                    location=LintLocation(subsong=sub_idx),
                )
            )

        # Shared AY-3-8910 / YM2149 hardware register conflicts per 3-channel PSG (R6 noise, R11-R13 hw env)
        if song.FORMAT_NAME == "arkos":
            noise_conflicts = 0
            env_conflicts = 0
            for o, r, row_cells in _iter_order_rows(song, sub_idx):
                psg_noise: dict[int, set[int]] = {}
                psg_env: dict[int, set[int]] = {}
                for ch, cell in row_cells:
                    if not cell.note or cell.note in _NON_TRIGGER or cell.instrument is None:
                        continue
                    if not (0 < cell.instrument < len(song.instruments)):
                        continue
                    inst = song.instruments[cell.instrument]
                    if getattr(inst, "instrument_type", "") != "psg":
                        continue
                    cells = getattr(inst, "cells", ())
                    if not cells:
                        continue
                    c0 = cells[0]
                    psg_idx = ch // 3
                    n_val = int(getattr(c0, "noise", 0) or 0)
                    if n_val > 0:
                        psg_noise.setdefault(psg_idx, set()).add(n_val)
                    if getattr(c0, "link", "") in _ARKOS_HW_ENV_LINKS:
                        psg_env.setdefault(psg_idx, set()).add(int(getattr(c0, "hardware_envelope", 8)))
                for psg_idx, vals in psg_noise.items():
                    if len(vals) > 1 and noise_conflicts < 8:
                        noise_conflicts += 1
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="PSG005",
                                target="arkos_psg",
                                message=(
                                    f"PSG {psg_idx} triggers conflicting shared noise periods ({sorted(vals)}) "
                                    "on the same row (AY/YM has one shared R6 noise generator per chip)."
                                ),
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=psg_idx * 3),
                            )
                        )
                for psg_idx, vals in psg_env.items():
                    if len(vals) > 1 and env_conflicts < 8:
                        env_conflicts += 1
                        diags.append(
                            LintDiagnostic(
                                severity="warning",
                                code="PSG005",
                                target="arkos_psg",
                                message=(
                                    f"PSG {psg_idx} triggers conflicting shared hardware envelopes ({sorted(vals)}) "
                                    "on the same row (AY/YM has one shared R11-R13 envelope generator per chip)."
                                ),
                                location=LintLocation(subsong=sub_idx, order_idx=o, row=r, channel=psg_idx * 3),
                            )
                        )
    return diags


