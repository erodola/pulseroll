"""BambooTracker (``.btm``) NEC PC-98 YM2608 (OPNA) song model."""

from __future__ import annotations

import os
from typing import BinaryIO

from ..._validation import validate_int
from ...effects import Effect, EffectInfo
from ...song import Song
from ...timing import LoopRules, TimingEvent, TimingSetup
from ...types import OrderMatrix
from .codec import load_btm_into, serialize_btm
from .effects import BTM_GLOBAL_EFFECTS, _btm_tempo_tick_hz, decode_btm_effect, extract_btm_timing_events
from .instruments import (
    BTM_FM3_EXPANDED_CHANNEL_NAMES,
    BTM_MIXER_UNSPECIFIED,
    BTM_SONG_STANDARD,
    BTM_STANDARD_CHANNEL_NAMES,
    DEFAULT_BTM_PATTERN_ROWS,
    DEFAULT_BTM_SPEED,
    DEFAULT_BTM_TEMPO,
    DEFAULT_BTM_TICK_HZ,
    MAX_BTM_INSTRUMENTS,
    MAX_BTM_PATTERN_ROWS,
    MAX_BTM_PATTERNS,
    MAX_BTM_SONGS,
    BTMADPCMSample,
    BTMInstrument,
    BTMProperties,
    BTMRawSection,
    BTMSubsong,
)

__all__ = ["BambooTrackerSong"]


class BambooTrackerSong(Song):
    """NEC PC-98 YM2608 (OPNA) BambooTracker (``.btm``) module (v1.0.x–v1.6.1).

    Supports Standard (16-channel: 6 FM + 3 SSG + 6 Rhythm + 1 ADPCM) and
    FM3-expanded (19-channel) multi-subsong modules, groove tables, 1–4 effect
    columns per channel, sparse pattern storage, format-native OPNA FM/SSG/
    ADPCM/Drumkit instruments with shared ``INSTPROP`` tables, lazy YM2608
    ADPCM sample decoding, and canonical v1.6.1 serialization.
    """

    FORMAT_NAME = "btm"
    FILE_EXTENSIONS = (".btm",)
    MIN_SEMITONE = 0   # C-0
    MAX_SEMITONE = 95  # B-7
    ALLOWED_SPECIAL_NOTES = frozenset({"off", "cut", "^0", "^1", "^2", "^3"})
    MAX_INSTRUMENTS = MAX_BTM_INSTRUMENTS
    MIN_VOLUME = 0
    MAX_VOLUME = 255
    EFFECT_CODE_WIDTH = 2
    ALLOW_MISSING_EFFECT_PARAM = True
    GLOBAL_EFFECT_CODES = BTM_GLOBAL_EFFECTS
    IMMUTABLE_SHARED_TRACK_ZERO = False
    MAX_EFFECT_COLUMNS = 4
    _DIFF_PROPERTIES = ("tick_frequency", "highlight_a", "highlight_b")

    def __init__(
        self,
        *,
        song_type: int = BTM_SONG_STANDARD,
        n_rows: int = DEFAULT_BTM_PATTERN_ROWS,
        tick_frequency: int = DEFAULT_BTM_TICK_HZ,
        tempo: int = DEFAULT_BTM_TEMPO,
        speed: int = DEFAULT_BTM_SPEED,
        title: str = "",
        author: str = "",
    ) -> None:
        stype = validate_int(song_type, min_value=0, max_value=1, name="song_type")
        rows = validate_int(n_rows, min_value=1, max_value=MAX_BTM_PATTERN_ROWS, name="n_rows")
        tfreq = validate_int(tick_frequency, min_value=1, max_value=10000, name="tick_frequency")
        tmp = validate_int(tempo, min_value=1, max_value=65535, name="tempo")
        spd = validate_int(speed, min_value=1, max_value=65535, name="speed")
        if not isinstance(title, str):
            raise TypeError(f"Expected str for title, got {type(title).__name__}.")
        if not isinstance(author, str):
            raise TypeError(f"Expected str for author, got {type(author).__name__}.")

        super().__init__()
        self.title = title
        self.author = author
        self.copyright: str = ""
        self.comment: str = ""
        self.system = "NEC PC-98 YM2608 (OPNA)"
        self.tracker = "BambooTracker"
        self._source_version: str = "1.6.1"
        self._tick_frequency: int = tfreq
        self._highlight_a: int = 4
        self._highlight_b: int = 16
        self.mixer_type: int = BTM_MIXER_UNSPECIFIED
        self.custom_fm_level: float = 0.0
        self.custom_ssg_level: float = 0.0

        self.instruments: list[BTMInstrument] = []
        self.properties: BTMProperties = BTMProperties()
        self.samples: list[BTMADPCMSample] = []
        self.grooves: list[list[int]] = [[6, 6]]
        self.extra_sections: list[BTMRawSection] = []

        self.subsongs = [self._make_subsong(name="", song_type=stype, n_rows=rows, tempo=tmp, speed=spd)]
        self.current_subsong = 0

    def _make_subsong(
        self,
        *,
        name: str,
        song_type: int,
        n_rows: int,
        tempo: int,
        speed: int,
    ) -> BTMSubsong:
        n_ch = 16 if song_type == BTM_SONG_STANDARD else 19
        ch_names = list(BTM_STANDARD_CHANNEL_NAMES if song_type == BTM_SONG_STANDARD else BTM_FM3_EXPANDED_CHANNEL_NAMES)
        orders = OrderMatrix(n_ch, [[0] * n_ch], max_track_idx=MAX_BTM_PATTERNS - 1)
        sub = BTMSubsong(
            n_ch,
            song_type=song_type,
            tempo=tempo,
            speed=speed,
            groove_idx=0,
            use_tempo=True,
            n_rows=n_rows,
            name=name,
            orders=orders,
            effect_columns=[1] * n_ch,
            highlight_a=min(255, self._highlight_a),
            highlight_b=min(255, self._highlight_b),
            channel_names=ch_names,
            restart_order=0,
        )
        sub._owner = self
        return sub

    @property
    def source_version(self) -> str:
        """Original BambooTracker module version string loaded from disk (e.g. ``'1.5.0'``)."""
        return self._source_version

    @property
    def tick_frequency(self) -> int:
        """Module base interrupt tick frequency in Hz (default ``60`` Hz NTSC, ``50`` Hz PAL)."""
        return self._tick_frequency

    @tick_frequency.setter
    def tick_frequency(self, value: int) -> None:
        self._tick_frequency = validate_int(value, min_value=1, max_value=10000, name="tick_frequency")

    @property
    def highlight_a(self) -> int:
        """Primary pattern row highlight interval (synchronized with subsong highlights)."""
        return self._highlight_a

    @highlight_a.setter
    def highlight_a(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=0xFFFFFFFF, name="highlight_a")
        self._highlight_a = v
        clamped = min(255, v)
        for sub in self.subsongs:
            if isinstance(sub, BTMSubsong):
                sub._sub_highlight_a = clamped
            else:
                sub.highlight_a = clamped

    @property
    def highlight_b(self) -> int:
        """Secondary pattern row highlight interval (synchronized with subsong highlights)."""
        return self._highlight_b

    @highlight_b.setter
    def highlight_b(self, value: int) -> None:
        v = validate_int(value, min_value=0, max_value=0xFFFFFFFF, name="highlight_b")
        self._highlight_b = v
        clamped = min(255, v)
        for sub in self.subsongs:
            if isinstance(sub, BTMSubsong):
                sub._sub_highlight_b = clamped
            else:
                sub.highlight_b = clamped

    def add_subsong(
        self,
        name: str = "",
        *,
        song_type: int = BTM_SONG_STANDARD,
        n_rows: int = DEFAULT_BTM_PATTERN_ROWS,
    ) -> int:
        """Append a new BambooTracker subsong (Standard 16-ch or FM3-expanded 19-ch)."""
        if not isinstance(name, str):
            raise TypeError(f"Expected str for name, got {type(name).__name__}.")
        if len(self.subsongs) >= MAX_BTM_SONGS:
            raise ValueError(f"BambooTracker supports at most {MAX_BTM_SONGS} subsongs.")
        stype = validate_int(song_type, min_value=0, max_value=1, name="song_type")
        rows = validate_int(n_rows, min_value=1, max_value=MAX_BTM_PATTERN_ROWS, name="n_rows")
        self.subsongs.append(
            self._make_subsong(
                name=name,
                song_type=stype,
                n_rows=rows,
                tempo=DEFAULT_BTM_TEMPO,
                speed=DEFAULT_BTM_SPEED,
            )
        )
        return len(self.subsongs) - 1

    def remove_unused_instruments(self) -> dict[int, int]:
        """Remove unreferenced sparse :class:`BTMInstrument` slots (``0..127``) and renumber cells."""
        used: set[int] = set()
        for idx in range(len(self.subsongs)):
            used.update(self.get_used_instruments(scope="order", order="sorted", subsong=idx))

        existing_ids = {ins.index for ins in self.instruments}
        kept = sorted((ins for ins in self.instruments if ins.index in used), key=lambda x: x.index)
        remap: dict[int, int] = {}
        new_instruments: list[BTMInstrument] = []
        for new_idx, ins in enumerate(kept):
            remap[ins.index] = new_idx
            ins.index = new_idx
            new_instruments.append(ins)
        self.instruments = new_instruments

        seen_tracks: set[int] = set()
        for sub in self.subsongs:
            for _, _, track in sub.iter_unique_tracks():
                if id(track) in seen_tracks:
                    continue
                seen_tracks.add(id(track))
                for r, cell in list(track.iter_nonempty()):
                    if cell.instrument is not None and cell.instrument in existing_ids:
                        updated = cell.copy()
                        updated.instrument = remap.get(cell.instrument)
                        track.set_cell(r, updated)
        return remap

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        code = fx.code.upper()
        if len(code) != 2 or not all(0x21 <= ord(ch) <= 0x7E for ch in code):
            raise ValueError(
                f"BambooTracker effect code must be 2 printable non-space ASCII characters (0x21..0x7E), got {fx.code!r}."
            )
        if code == "--" and fx.param is None:
            return None
        return Effect(code, fx.param)

    def decode_effect(self, effect: Effect | str) -> EffectInfo:
        fx = self._coerce_effect(effect)
        if fx is None:
            raise ValueError("Cannot decode an empty effect.")
        return decode_btm_effect(fx)

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        _, sub = self._resolve_subsong(subsong_idx)
        assert isinstance(sub, BTMSubsong)
        grooves_tuple = tuple(tuple(g) for g in self.grooves)
        use_groove = (not sub.use_tempo) and (0 <= sub.groove_idx < len(grooves_tuple)) and bool(grooves_tuple[sub.groove_idx])
        init_speeds = grooves_tuple[sub.groove_idx] if use_groove else (sub.speed,)
        init_hz = (
            float(self._tick_frequency)
            if use_groove
            else _btm_tempo_tick_hz(sub.tempo, sub.speed, self._tick_frequency)
        )
        state = {"tempo": sub.tempo, "speed": sub.speed, "in_groove": 1 if use_groove else 0}

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            fxs: list[Effect] = []
            for ch in range(sub.n_channels):
                tr = sub.get_track_at(order_idx, ch)
                if tr is None or row >= tr.n_rows:
                    continue
                cell = tr.peek_cell(row)
                for fx in cell.effects:
                    if fx is not None:
                        fxs.append(fx)
            if not fxs:
                return []
            return extract_btm_timing_events(
                fxs,
                tick_frequency=self._tick_frequency,
                grooves=grooves_tuple,
                state=state,
            )

        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=lambda _o: sub.n_rows,
            row_events=_row_events,
            tick_hz=init_hz,
            speeds=init_speeds,
            grooves=grooves_tuple,
            start_order=sub.start_order,
            restart_order=sub.restart_order,
            loop_rules=LoopRules(
                reset_loops_on_order_change=True,
                jump_out_of_range_restarts=True,
                halt_stops_immediately=True,
                stop_at_order_end=False,
            ),
        )

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        del filename
        data = self._read_source_bytes(source)
        load_btm_into(self, data)

    def to_bytes(self) -> bytes:
        return serialize_btm(self)
