"""FTMSong: format-faithful FamiTracker / 0CC-FamiTracker / Dn-FamiTracker song handler."""

from __future__ import annotations

import os
from typing import BinaryIO, Literal

from ..._binary import RawBlock
from ..._validation import validate_int, validate_note
from ...effects import Effect, EffectInfo
from ...song import Song
from ...timing import LoopRules, TimingEvent, TimingSetup
from .blocks import (
    CANONICAL_FTM_VERSION,
    EXP_N163,
    FTM_INST_HOLD,
    FTMSubsong,
    _expansion_system_name,
    canonical_channel_ids,
    channel_name_for_id,
    load_ftm_into,
    serialize_ftm,
)
from .effects import FTM_EFFECT_CODE_TO_ID, FTM_GLOBAL_EFFECTS, decode_ftm_effect, extract_ftm_timing_events
from .instruments import FTMBookmark, FTMDPCMSample, FTMInstrument, FTMSequence

__all__ = ["FTMSong", "FTMSubsong"]

_HEX_DIGITS = frozenset("0123456789ABCDEF")
_VALID_FTM_EFFECT_CODES = frozenset(FTM_EFFECT_CODE_TO_ID)


class FTMSong(Song):
    """FamiTracker / 0CC-FamiTracker / Dn-FamiTracker (``.ftm``, ``.0cc``, ``.dnm``) module."""

    FORMAT_NAME = "ftm"
    MAX_EFFECT_COLUMNS = 4
    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    MIN_SEMITONE = 0    # C-0
    MAX_SEMITONE = 95   # B-7
    ALLOWED_SPECIAL_NOTES = frozenset({"cut", "release", "echo"})
    MIN_VOLUME = 0
    MAX_VOLUME = 15
    GLOBAL_EFFECT_CODES = FTM_GLOBAL_EFFECTS
    MAX_INSTRUMENTS = 64
    _DIFF_SKIP = frozenset({"file_version"})

    def __init__(
        self,
        *,
        expansion: int = 0,
        n163_channels: int = 0,
        n_rows: int = 64,
        title: str = "",
        author: str = "",
        copyright: str = "",
        machine: int = 0,
        engine_speed: int = 0,
        speed: int = 6,
        tempo: int = 150,
        variant: str = "ftm",
    ) -> None:
        rows = validate_int(n_rows, min_value=1, max_value=256, name="n_rows")
        spd = validate_int(speed, min_value=1, max_value=255, name="speed")
        tmp = validate_int(tempo, min_value=0, max_value=255, name="tempo")
        norm_n163 = max(1, min(8, validate_int(n163_channels, min_value=0, max_value=8, name="n163_channels"))) if (expansion & EXP_N163) else 0
        ch_ids = canonical_channel_ids(expansion, norm_n163)
        n_channels = len(ch_ids)
        ch_names = [channel_name_for_id(cid) for cid in ch_ids]

        self.machine: int = validate_int(machine, min_value=0, max_value=1, name="machine")
        self.engine_speed: int = validate_int(engine_speed, min_value=0, max_value=800, name="engine_speed")
        eff_hz = self.effective_engine_hz()
        base_tmp = self.base_tempo()
        init_hz = eff_hz if tmp == 0 else (eff_hz * tmp / base_tmp)
        super().__init__(
            n_channels=n_channels,
            n_rows=rows,
            title=title,
            author=author,
            system=_expansion_system_name(expansion),
            tracker="FamiTracker",
            tick_hz=init_hz,
            speeds=(spd,),
        )
        self.subsongs = [
            FTMSubsong(
                n_channels,
                n_rows=rows,
                channel_names=ch_names,
                speed=spd,
                tempo=tmp,
                engine_hz=eff_hz,
                base_tempo=base_tmp,
            )
        ]
        self.file_version: int = CANONICAL_FTM_VERSION
        self._variant: str = "ftm"
        self.variant = variant
        self.expansion: int = expansion
        self.n163_channels: int = norm_n163
        self.copyright: str = copyright
        self.comment: str = ""
        self.show_comment_on_open: bool = False
        self.vibrato_style: int = 1
        self.speed_split_point: int = 32
        self.linear_pitch: bool = False
        self.global_semitone: int = 0
        self.global_cent: int = 0
        self.channel_ids: list[int] = ch_ids
        self.instruments: list[FTMInstrument] = []
        self.sequences: list[FTMSequence] = []
        self.samples: list[FTMDPCMSample] = []
        self.grooves: dict[int, list[int]] = {}
        self.bookmarks: list[FTMBookmark] = []
        self.unknown_blocks: list[tuple[bytes, int, RawBlock]] = []

    @property
    def variant(self) -> str:
        """File header variant (``'ftm'`` or ``'dn'``)."""
        return self._variant

    @variant.setter
    def variant(self, value: str) -> None:
        if value not in ("ftm", "dn"):
            raise ValueError(f"FTMSong variant must be 'ftm' or 'dn', got {value!r}.")
        self._variant = value
        if self.tracker in ("FamiTracker", "Dn-FamiTracker"):
            self.tracker = "Dn-FamiTracker" if value == "dn" else "FamiTracker"

    def effective_engine_hz(self) -> float:
        """Return base engine refresh rate in Hz (NTSC 60 Hz, PAL 50 Hz, or custom)."""
        if self.engine_speed > 0:
            return float(self.engine_speed)
        return 50.0 if self.machine == 1 else 60.0

    def base_tempo(self) -> float:
        """Return the reference BPM corresponding to 1x engine rate (150 NTSC, 125 PAL)."""
        return 125.0 if self.machine == 1 else 150.0

    def add_subsong(self, name: str = "") -> int:
        if not isinstance(name, str):
            raise TypeError(f"Expected str for subsong name, got {type(name).__name__}.")
        if len(self.subsongs) >= 64:
            raise ValueError("FamiTracker supports at most 64 subsongs.")
        base = self.subsong
        spd = base.speed if isinstance(base, FTMSubsong) else base.speeds[0]
        tmp = base.tempo if isinstance(base, FTMSubsong) else int(self.base_tempo())
        new_sub = FTMSubsong(
            base.n_channels,
            n_rows=base.n_rows,
            name=name,
            effect_columns=list(base.effect_columns),
            channel_names=list(base.channel_names),
            speed=spd,
            tempo=tmp,
            engine_hz=self.effective_engine_hz(),
            base_tempo=self.base_tempo(),
        )
        self.subsongs.append(new_sub)
        return len(self.subsongs) - 1

    def _validate_note_value(self, note: object) -> str:
        if isinstance(note, str) and len(note) == 3 and note[1:] == "-#" and note[0].upper() in _HEX_DIGITS:
            return f"{note[0].upper()}-#"
        return validate_note(
            note,
            min_semitone=self.MIN_SEMITONE,
            max_semitone=self.MAX_SEMITONE,
            allowed_special=self.ALLOWED_SPECIAL_NOTES,
            allow_empty=True,
        )

    def _validate_instrument_value(self, instrument: object) -> int | None:
        if instrument is None:
            return None
        val = validate_int(instrument, min_value=0, name="instrument")
        if val == FTM_INST_HOLD or val < self.MAX_INSTRUMENTS:
            return val
        raise ValueError(
            f"instrument must be 0..{self.MAX_INSTRUMENTS - 1} or FTM_INST_HOLD ({FTM_INST_HOLD}), got {val}."
        )

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        if fx.code not in _VALID_FTM_EFFECT_CODES:
            raise ValueError(f"Unsupported FamiTracker effect code {fx.code!r}.")
        return fx

    def get_used_instruments(
        self,
        *,
        scope: Literal["order", "reachable", "all"] = "order",
        order: Literal["sorted", "first_use"] = "sorted",
        subsong: int | None = None,
    ) -> list[int]:
        """Return 0-based instrument indices referenced in ``scope`` (excluding ``FTM_INST_HOLD``)."""
        return [
            idx
            for idx in super().get_used_instruments(scope=scope, order=order, subsong=subsong)
            if idx != FTM_INST_HOLD
        ]

    def remove_unused_instruments(self) -> dict[int, int]:
        """Remove unreferenced sparse :class:`FTMInstrument` slots and compact ``inst.index``."""
        used: set[int] = set()
        for idx in range(len(self.subsongs)):
            used.update(self.get_used_instruments(scope="order", order="sorted", subsong=idx))
        used.discard(FTM_INST_HOLD)

        existing_indices = {inst.index for inst in self.instruments}
        kept = [inst for inst in self.instruments if inst.index in used]
        remap: dict[int, int] = {}
        for new_idx, inst in enumerate(kept):
            remap[inst.index] = new_idx
            inst.index = new_idx
        self.instruments = kept

        seen_tracks: set[int] = set()
        for sub in self.subsongs:
            for _, _, track in sub.iter_unique_tracks():
                if id(track) in seen_tracks:
                    continue
                seen_tracks.add(id(track))
                for r, cell in list(track.iter_nonempty()):
                    if cell.instrument is not None and cell.instrument != FTM_INST_HOLD and cell.instrument in existing_indices:
                        updated = cell.copy()
                        updated.instrument = remap.get(cell.instrument)
                        track.set_cell(r, updated)
        return remap

    def decode_effect(self, effect: Effect | str) -> EffectInfo:
        fx = self._coerce_effect(effect)
        if fx is None:
            raise ValueError("Cannot decode an empty effect.")
        return decode_ftm_effect(fx, speed_split_point=self.speed_split_point)

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        sub = self.subsongs[subsong_idx]
        engine_hz = self.effective_engine_hz()
        base_tmp = self.base_tempo()
        tempo = sub.tempo if isinstance(sub, FTMSubsong) else int(base_tmp)
        init_hz = engine_hz if tempo == 0 else (engine_hz * tempo / base_tmp)
        split_pt = self.speed_split_point

        valid_grooves = {k: v for k, v in self.grooves.items() if 0 <= k <= 31 and v}
        max_g = max(valid_grooves, default=-1)
        groove_table: tuple[tuple[int, ...], ...] = tuple(
            tuple(valid_grooves.get(i, ())) for i in range(max_g + 1)
        )
        if isinstance(sub, FTMSubsong):
            if sub.use_groove and sub.speed in valid_grooves:
                init_speeds: tuple[int, ...] = tuple(max(1, s) for s in valid_grooves[sub.speed])
            else:
                init_speeds = (max(1, sub.speed),)
        else:
            init_speeds = tuple(sub.speeds)

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            fxs: list[Effect] = []
            for ch in range(sub.n_channels):
                tr = sub.get_track_at(order_idx, ch)
                if tr is None or row >= tr.n_rows:
                    continue
                for fx in tr.peek_cell(row).effects:
                    if fx is not None:
                        fxs.append(fx)
            if not fxs:
                return []
            return extract_ftm_timing_events(
                fxs,
                engine_hz=engine_hz,
                speed_split_point=split_pt,
                base_tempo=base_tmp,
            )

        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=lambda _o: sub.n_rows,
            row_events=_row_events,
            tick_hz=init_hz,
            speeds=init_speeds,
            grooves=groove_table,
            start_order=sub.start_order,
            restart_order=sub.restart_order,
            loop_rules=LoopRules(reset_loops_on_order_change=True),
        )

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        raw = self._read_source_bytes(source)
        load_ftm_into(self, raw)

    def to_bytes(self) -> bytes:
        return serialize_ftm(self)
