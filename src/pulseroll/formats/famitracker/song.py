"""FTMSong: format-faithful FamiTracker / 0CC-FamiTracker / Dn-FamiTracker song handler."""

from __future__ import annotations

import os
from typing import BinaryIO

from ..._binary import RawBlock
from ..._validation import validate_note
from ...effects import Effect, EffectInfo
from ...song import Song
from ...timing import LoopRules, TimingEvent, TimingSetup
from .blocks import (
    CANONICAL_FTM_VERSION,
    FTMSubsong,
    _expansion_system_name,
    expected_channels_for_expansion,
    load_ftm_into,
    serialize_ftm,
)
from .effects import FTM_GLOBAL_EFFECTS, decode_ftm_effect, extract_ftm_timing_events
from .instruments import FTMBookmark, FTMDPCMSample, FTMInstrument, FTMSequence

__all__ = ["FTMSong", "FTMSubsong"]

_HEX_DIGITS = frozenset("0123456789ABCDEF")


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
    _DIFF_SKIP = frozenset({"file_version", "unknown_blocks"})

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
    ) -> None:
        n_channels = expected_channels_for_expansion(expansion, n163_channels)
        self.machine: int = machine
        self.engine_speed: int = engine_speed
        eff_hz = self.effective_engine_hz()
        super().__init__(
            n_channels=n_channels,
            n_rows=n_rows,
            title=title,
            author=author,
            system=_expansion_system_name(expansion),
            tracker="FamiTracker",
            tick_hz=eff_hz * tempo / 150.0,
            speeds=(speed,),
        )
        self.subsongs = [
            FTMSubsong(
                n_channels,
                n_rows=n_rows,
                speed=speed,
                tempo=tempo,
                engine_hz=eff_hz,
            )
        ]
        self.file_version: int = CANONICAL_FTM_VERSION
        self.variant: str = "ftm"
        self.expansion: int = expansion
        self.n163_channels: int = n163_channels
        self.copyright: str = copyright
        self.comment: str = ""
        self.show_comment_on_open: bool = False
        self.vibrato_style: int = 1
        self.speed_split_point: int = 32
        self.linear_pitch: bool = False
        self.global_semitone: int = 0
        self.global_cent: int = 0
        self.channel_ids: list[int] = list(range(n_channels))
        self.instruments: list[FTMInstrument] = []
        self.sequences: list[FTMSequence] = []
        self.samples: list[FTMDPCMSample] = []
        self.grooves: dict[int, list[int]] = {}
        self.bookmarks: list[FTMBookmark] = []
        self.unknown_blocks: list[tuple[bytes, int, RawBlock]] = []

    def effective_engine_hz(self) -> float:
        """Return base engine refresh rate in Hz (NTSC 60 Hz, PAL 50 Hz, or custom)."""
        if self.engine_speed > 0:
            return float(self.engine_speed)
        return 50.0 if self.machine == 1 else 60.0

    def add_subsong(self, name: str = "") -> int:
        if not isinstance(name, str):
            raise TypeError(f"Expected str for subsong name, got {type(name).__name__}.")
        base = self.subsong
        spd = base.speed if isinstance(base, FTMSubsong) else base.speeds[0]
        tmp = base.tempo if isinstance(base, FTMSubsong) else 150
        new_sub = FTMSubsong(
            base.n_channels,
            n_rows=base.n_rows,
            name=name,
            effect_columns=list(base.effect_columns),
            speed=spd,
            tempo=tmp,
            engine_hz=self.effective_engine_hz(),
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

    def decode_effect(self, effect: Effect | str) -> EffectInfo:
        fx = self._coerce_effect(effect)
        if fx is None:
            raise ValueError("Cannot decode an empty effect.")
        return decode_ftm_effect(fx, speed_split_point=self.speed_split_point)

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        sub = self.subsongs[subsong_idx]
        engine_hz = self.effective_engine_hz()
        tempo = sub.tempo if isinstance(sub, FTMSubsong) else 150
        init_hz = engine_hz * max(1, tempo) / 150.0
        split_pt = self.speed_split_point

        max_g = max(self.grooves, default=-1)
        groove_table: tuple[tuple[int, ...], ...] = tuple(
            tuple(self.grooves.get(i, (6,))) for i in range(max_g + 1)
        )
        init_speeds = tuple(sub.speeds)
        if isinstance(sub, FTMSubsong) and sub.use_groove and sub.speed in self.grooves:
            init_speeds = tuple(self.grooves[sub.speed])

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
            return extract_ftm_timing_events(fxs, engine_hz=engine_hz, speed_split_point=split_pt)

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
