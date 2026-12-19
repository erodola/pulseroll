"""SID Factory II (.sf2) Song implementation with driver-faithful timing, editing, and serialization."""

from __future__ import annotations

import os
import struct
import weakref
from collections.abc import Iterator, Sequence
from typing import BinaryIO

from ..._validation import note_to_semitone, validate_bool, validate_int
from ...effects import Effect, EffectInfo
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls, _SimulatedStep
from ...timing import TimingSetup, _check_step_limit, _LoopTracker
from ...types import _EMPTY_CELL, Cell, OrderMatrix, Subsong, Track
from ...views import CellView, PlaybackRowView, SongDifference
from .codec import (
    _ParsedSF2,
    _resolve_sf2_instruments,
    _sf2_chips,
    _sf2_sid_label,
    _sf2_system_name,
    _validate_sf2_cell,
    build_minimal_sf2_image,
    parse_sf2_bytes,
    serialize_sf2,
)
from .effects import decode_sf2_effect
from .instruments import (
    DEFAULT_SF2_NTSC_HZ,
    DEFAULT_SF2_PAL_HZ,
    DEFAULT_SF2_SEQUENCE_ROWS,
    MAX_SF2_COMMANDS,
    MAX_SF2_INSTRUMENTS,
    MAX_SF2_SEQUENCE_EVENTS,
    MAX_SF2_SEQUENCES,
    SF2_REGION_NTSC,
    SF2_REGION_PAL,
    SF2_SID_8580,
    SF2AuxiliaryData,
    SF2DriverCommon,
    SF2DriverDescriptor,
    SF2Instrument,
    SF2MusicData,
    SF2OrderList,
    SF2OrderStep,
    SF2Table,
)

__all__ = ["SF2Song"]


def _default_channel_names(n_channels: int) -> list[str]:
    if n_channels == 3:
        return ["SID 1", "SID 2", "SID 3"]
    if n_channels % 3 == 0:
        out: list[str] = []
        for sid_idx in range(n_channels // 3):
            for v in range(1, 4):
                out.append(f"SID{sid_idx + 1} V{v}")
        return out
    return [f"SID {i + 1}" for i in range(n_channels)]


class _SF2OrderMatrix(OrderMatrix):
    """OrderMatrix view synchronized bidirectionally with a subsong's native :class:`SF2OrderList`s."""

    __slots__ = ("_channel_orders",)

    def __init__(
        self,
        channel_orders: list[SF2OrderList],
        n_channels: int,
        rows: Sequence[Sequence[int]],
        *,
        transposes: Sequence[Sequence[int]] | None = None,
        max_track_idx: int = MAX_SF2_SEQUENCES - 1,
    ) -> None:
        self._channel_orders: list[SF2OrderList] | None = None
        super().__init__(
            n_channels,
            rows,
            transposes=transposes,
            supports_transposes=True,
            max_track_idx=max_track_idx,
        )
        self._channel_orders = channel_orders

    def _ensure_step(self, ch: int, target_idx: int) -> None:
        assert self._channel_orders is not None
        ol = self._channel_orders[ch]
        if target_idx >= len(ol.steps):
            for k in range(len(ol.steps), target_idx + 1):
                tr_v = 0 if self._transposes is None else self._transposes[k][ch]
                ol.steps.append(SF2OrderStep(sequence=self._rows[k][ch], transpose=tr_v))

    def set(self, order_idx: int, channel: int, track_idx: int) -> None:
        super().set(order_idx, channel, track_idx)
        if self._channel_orders is not None:
            o, ch = self._validate_coords(order_idx, channel)
            self._ensure_step(ch, o)
            self._channel_orders[ch].steps[o].sequence = self._rows[o][ch]

    def set_transpose(self, order_idx: int, channel: int, semitones: int) -> None:
        if self._channel_orders is not None:
            validate_int(semitones, min_value=-32, max_value=93, name="semitones")
        super().set_transpose(order_idx, channel, semitones)
        if self._channel_orders is not None:
            o, ch = self._validate_coords(order_idx, channel)
            self._ensure_step(ch, o)
            self._channel_orders[ch].steps[o].transpose = int(semitones)

    def append_order(
        self,
        row: Sequence[int],
        *,
        transposes: Sequence[int] | None = None,
    ) -> int:
        if self._channel_orders is not None and transposes is not None:
            if len(transposes) != self._n_channels:
                raise ValueError(f"Expected {self._n_channels} transpose values, got {len(transposes)}.")
            for v in transposes:
                validate_int(v, min_value=-32, max_value=93, name="semitones")
        prev_len = len(self._rows)
        new_idx = super().append_order(row, transposes=transposes)
        if self._channel_orders is not None:
            for ch in range(self._n_channels):
                ol = self._channel_orders[ch]
                for k in range(len(ol.steps), prev_len):
                    tr_prev = 0 if self._transposes is None else self._transposes[k][ch]
                    ol.steps.append(SF2OrderStep(sequence=self._rows[k][ch], transpose=tr_prev))
                tr_val = 0 if transposes is None else int(transposes[ch])
                ol.steps.append(SF2OrderStep(sequence=self._rows[new_idx][ch], transpose=tr_val))
        return new_idx

    def insert_order(
        self,
        order_idx: int,
        row: Sequence[int],
        *,
        transposes: Sequence[int] | None = None,
    ) -> None:
        if self._channel_orders is not None and transposes is not None:
            if len(transposes) != self._n_channels:
                raise ValueError(f"Expected {self._n_channels} transpose values, got {len(transposes)}.")
            for v in transposes:
                validate_int(v, min_value=-32, max_value=93, name="semitones")
        prev_len = len(self._rows)
        super().insert_order(order_idx, row, transposes=transposes)
        if self._channel_orders is not None:
            for ch in range(self._n_channels):
                ol = self._channel_orders[ch]
                for k in range(len(ol.steps), prev_len):
                    row_src = k if k < order_idx else k + 1
                    tr_prev = 0 if self._transposes is None else self._transposes[row_src][ch]
                    ol.steps.append(SF2OrderStep(sequence=self._rows[row_src][ch], transpose=tr_prev))
                tr_val = 0 if transposes is None else int(transposes[ch])
                ol.steps.insert(order_idx, SF2OrderStep(sequence=self._rows[order_idx][ch], transpose=tr_val))
                if ol.loop_step is not None and ol.loop_step >= order_idx:
                    ol.loop_step += 1

    def remove_order(self, order_idx: int) -> None:
        super().remove_order(order_idx)
        if self._channel_orders is not None:
            for ch in range(self._n_channels):
                ol = self._channel_orders[ch]
                if order_idx < len(ol.steps):
                    ol.steps.pop(order_idx)
                    if ol.loop_step is not None:
                        if ol.loop_step > order_idx:
                            ol.loop_step -= 1
                        elif ol.loop_step >= len(ol.steps):
                            ol.loop_step = max(0, len(ol.steps) - 1)


def _build_sf2_order_matrix(
    ch_orders: list[SF2OrderList],
    n_channels: int,
) -> tuple[OrderMatrix, int]:
    max_len = max((len(ol.steps) for ol in ch_orders), default=0)
    n_orders = max(1, max_len)
    rows: list[list[int]] = []
    transposes: list[list[int]] = []
    for o in range(n_orders):
        r_seq: list[int] = []
        r_tr: list[int] = []
        for ch in range(n_channels):
            ol = ch_orders[ch]
            if o < len(ol.steps):
                r_seq.append(ol.steps[o].sequence)
                r_tr.append(ol.steps[o].transpose)
            elif ol.steps:
                r_seq.append(ol.steps[-1].sequence)
                r_tr.append(ol.steps[-1].transpose)
            else:
                r_seq.append(0)
                r_tr.append(0)
        rows.append(r_seq)
        transposes.append(r_tr)
    restart = 0
    if ch_orders and ch_orders[0].loop_step is not None and ch_orders[0].steps:
        restart = min(ch_orders[0].loop_step, max(0, n_orders - 1))
    matrix = _SF2OrderMatrix(
        ch_orders,
        n_channels,
        rows,
        transposes=transposes,
        max_track_idx=MAX_SF2_SEQUENCES - 1,
    )
    return matrix, restart


def _canonicalize_sf2_track_gates(track: Track) -> Track:
    """Return a copy of ``track`` with redundant wire-invisible gate-state notes cleared (for diff parity)."""
    gate_on = False
    changed = False
    cells: dict[int, Cell] = {}
    for r, cell in track.iter_nonempty():
        note = cell.note
        low = note.lower() if note else ""
        if low == "off":
            if gate_on:
                gate_on = False
                cells[r] = cell
            else:
                changed = True
                if cell.instrument is not None or cell.effects:
                    cells[r] = Cell("", cell.instrument, None, cell.effects)
        elif low == "keyon":
            if not gate_on:
                gate_on = True
                cells[r] = cell
            else:
                changed = True
                if cell.instrument is not None or cell.effects:
                    cells[r] = Cell("", cell.instrument, None, cell.effects)
        elif note:
            gate_on = True
            cells[r] = cell
        else:
            cells[r] = cell
    if not changed:
        return track
    return Track._from_cells(track.n_rows, cells, name=track.name)


class SF2Song(Song):
    """SID Factory II (``.sf2``) Commodore 64 SID tracker module.

    Preserves the embedded 6502 C64 player driver binary, driver header blocks,
    IRQ stub, and auxiliary editor metadata untouched while exposing full read,
    inspect, edit, timing, MIDI, HTML, lint, optimization, stem-splitting,
    concatenation, and round-trip save support across single- and multi-SID
    (3/6/9/12-channel) SF2 drivers.
    """

    FORMAT_NAME = "sf2"
    FILE_EXTENSIONS = (".sf2",)
    MIN_SEMITONE = 1
    MAX_SEMITONE = 0x6F
    MIN_VOLUME = None
    MAX_VOLUME = None
    MAX_INSTRUMENTS = MAX_SF2_INSTRUMENTS
    ALLOWED_SPECIAL_NOTES = frozenset({"off", "keyon"})
    ALLOW_MISSING_EFFECT_PARAM = False
    GLOBAL_EFFECT_CODES = frozenset()
    _EFFECT_DECODER = staticmethod(decode_sf2_effect)
    IMMUTABLE_SHARED_TRACK_ZERO = False
    MAX_EFFECT_COLUMNS = 2
    _DIFF_PROPERTIES = ("title", "pal", "sid_model", "speed_multiplier", "driver_name", "driver_version")
    _DIFF_SKIP = frozenset({"tables", "sequences"})
    _EXPORT_SKIP = frozenset({"tables", "sequences"})

    def __init__(
        self,
        *,
        n_channels: int = 3,
        n_rows: int = DEFAULT_SF2_SEQUENCE_ROWS,
        pal: bool = True,
        sid_model: int = SF2_SID_8580,
        speed_multiplier: int = 1,
        tempo_ticks: int = 6,
    ) -> None:
        ch_count = validate_int(n_channels, min_value=1, max_value=12, name="n_channels")
        rows = validate_int(n_rows, min_value=1, max_value=MAX_SF2_SEQUENCE_EVENTS, name="n_rows")
        pal_flag = validate_bool(pal, name="pal")
        sid_m = validate_int(sid_model, min_value=0, max_value=1, name="sid_model")
        mult = validate_int(speed_multiplier, min_value=1, max_value=16, name="speed_multiplier")
        t_ticks = validate_int(tempo_ticks, min_value=1, max_value=127, name="tempo_ticks")

        self._title: str = ""
        super().__init__()
        self._pal: bool = pal_flag
        self._sid_model: int = sid_m
        self._speed_multiplier: int = mult
        self._top_address: int = 0x0E00
        self._raw_mem: bytearray = bytearray(0x10000)
        self._orig_music_end: int = 0
        self._orig_irq_addr: int = 0
        self._irq_stub: bytes = b""
        self._orig_ol_snapshots: dict[tuple[int, int], tuple[SF2OrderList, bytes]] = {}
        self._orig_seq_snapshots: dict[int, tuple[Track, bytes]] = {}
        self._orig_aux_bytes: bytes = b""
        self._orig_aux_snapshot: SF2AuxiliaryData | None = None
        self._orig_inst_rows: list[list[int]] = []
        self._orig_inst_names: list[str] = []

        self.driver_descriptor: SF2DriverDescriptor = SF2DriverDescriptor()
        self.driver_common: SF2DriverCommon = SF2DriverCommon()
        self.music_data: SF2MusicData = SF2MusicData(track_count=ch_count)
        self.instrument_descriptions: list[str] = []
        self.table_list: list[SF2Table] = []
        self.tables: dict[str, SF2Table] = {}
        self.instruments: list[SF2Instrument] = []
        self.order_lists: list[list[SF2OrderList]] = []
        self.sequences: dict[int, Track] = {}
        self.auxiliary: SF2AuxiliaryData = SF2AuxiliaryData()

        raw_img = build_minimal_sf2_image(
            n_channels=ch_count,
            n_rows=rows,
            pal=pal_flag,
            sid_model=sid_m,
            tempo_ticks=t_ticks,
        )
        self._apply_parsed(parse_sf2_bytes(raw_img), speed_multiplier=mult)

    def _apply_parsed(self, parsed: _ParsedSF2, *, speed_multiplier: int = 1) -> None:
        self._top_address = parsed.top_address
        self._raw_mem = parsed.raw_mem
        self._orig_music_end = parsed.orig_music_end
        self._orig_irq_addr = parsed.orig_irq_addr
        self._irq_stub = parsed.irq_stub
        self._orig_ol_snapshots = parsed.orig_ol_snapshots
        self._orig_seq_snapshots = parsed.orig_seq_snapshots
        self._orig_aux_bytes = parsed.orig_aux_bytes
        self._orig_aux_snapshot = parsed.orig_aux_snapshot
        self._orig_inst_rows = [r[:] for r in parsed.orig_inst_rows]
        self._orig_inst_names = list(parsed.orig_inst_names)

        self.driver_descriptor = parsed.descriptor
        self.driver_common = parsed.driver_common
        self.music_data = parsed.music_data
        self.instrument_descriptions = list(parsed.instrument_descriptions)
        self.table_list = parsed.tables
        self.tables = {tbl.definition.name: tbl for tbl in parsed.tables}
        self.instruments = parsed.instruments
        self.order_lists = parsed.order_lists
        self.sequences = parsed.sequences
        self.auxiliary = parsed.auxiliary

        self._pal = parsed.auxiliary.region == SF2_REGION_PAL
        self._sid_model = parsed.auxiliary.sid_model
        self._speed_multiplier = speed_multiplier

        n_ch = parsed.music_data.track_count
        self.system = _sf2_system_name(n_ch, self._sid_model)
        self.tracker = f"SID Factory II ({parsed.descriptor.driver_name})"
        self._title = parsed.auxiliary.song_names[0] if parsed.auxiliary.song_names else ""
        self.author = ""

        base_hz = DEFAULT_SF2_PAL_HZ if self._pal else DEFAULT_SF2_NTSC_HZ
        tick_hz = base_hz * self._speed_multiplier
        ch_names = _default_channel_names(n_ch)

        subs: list[Subsong] = []
        for s_idx, sub_ols in enumerate(self.order_lists):
            matrix, restart = _build_sf2_order_matrix(sub_ols, n_ch)
            # Determine representative row count from first referenced sequence (or slot 0 if order lists are empty)
            rep_rows = self.sequences[0].n_rows if 0 in self.sequences else DEFAULT_SF2_SEQUENCE_ROWS
            for ol in sub_ols:
                if ol.steps and ol.steps[0].sequence in self.sequences:
                    rep_rows = self.sequences[ol.steps[0].sequence].n_rows
                    break
            speeds = list(self.get_tempo_groove(subsong=s_idx))
            s_name = parsed.auxiliary.song_names[s_idx] if s_idx < len(parsed.auxiliary.song_names) else ""
            sub = Subsong(
                n_ch,
                n_rows=rep_rows,
                name=s_name,
                orders=matrix,
                tracks=[self.sequences] * n_ch,
                shared_track_pool=True,
                effect_columns=[2] * n_ch,
                tick_hz=tick_hz,
                speeds=speeds,
                highlight_a=4,
                highlight_b=16,
                channel_names=list(ch_names),
                supports_transposes=True,
                restart_order=restart,
                max_track_idx=MAX_SF2_SEQUENCES - 1,
            )
            subs.append(sub)

        self.subsongs = subs
        self.current_subsong = min(parsed.auxiliary.selected_song, max(0, len(subs) - 1))
        self._bind_table_hooks()

    def _bind_table_hooks(self) -> None:
        song_ref = weakref.ref(self)

        def _on_table_mutated() -> None:
            owner = song_ref()
            if owner is not None:
                owner._sync_derived_views()

        for tbl in self.table_list:
            low = tbl.definition.name.lower()
            if tbl.definition.is_instruments or low in ("tempo", "init"):
                tbl._on_change = _on_table_mutated

    @property
    def subsong(self) -> Subsong:
        """Currently active subsong (with derived ``speeds`` synced from driver tables)."""
        self._sync_subsong_timing()
        return super().subsong

    @property
    def title(self) -> str:
        """Song title (synchronized with subsong 0's name in SF2 auxiliary metadata)."""
        subs: list[Subsong] | None = getattr(self, "subsongs", None)
        if subs:
            return subs[0].name
        return str(getattr(self, "_title", ""))

    @title.setter
    def title(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError(f"Expected str for title, got {type(value).__name__}.")
        self._title = value
        subs = getattr(self, "subsongs", None)
        if subs:
            subs[0].name = value
        aux = getattr(self, "auxiliary", None)
        if aux is not None:
            if aux.song_names:
                aux.song_names[0] = value
            elif value:
                aux.song_names = [value]

    @property
    def driver_name(self) -> str:
        """Embedded SF2 C64 driver name (from header block 1)."""
        return self.driver_descriptor.driver_name

    @property
    def driver_version(self) -> tuple[int, int, int]:
        """Embedded SF2 C64 driver version ``(major, minor, revision)``."""
        return self.driver_descriptor.version_tuple

    @property
    def pal(self) -> bool:
        """True for PAL 50 Hz C64 timing, False for NTSC 60 Hz."""
        return self._pal

    @pal.setter
    def pal(self, value: bool) -> None:
        self._pal = validate_bool(value, name="pal")
        self.auxiliary.region = SF2_REGION_PAL if self._pal else SF2_REGION_NTSC
        self._sync_subsong_timing()

    @property
    def sid_model(self) -> int:
        """Target SID chip model (``0`` = MOS 6581, ``1`` = MOS 8580)."""
        return self._sid_model

    @sid_model.setter
    def sid_model(self, value: int) -> None:
        self._sid_model = validate_int(value, min_value=0, max_value=1, name="sid_model")
        self.auxiliary.sid_model = self._sid_model
        self.system = _sf2_system_name(self.music_data.track_count, self._sid_model)

    def select_subsong(self, idx: int) -> Subsong:
        """Switch active subsong and keep :attr:`auxiliary` ``selected_song`` synchronized."""
        sub = super().select_subsong(idx)
        self.auxiliary.selected_song = self.current_subsong
        return sub

    @property
    def speed_multiplier(self) -> int:
        """Multi-speed playback call rate multiplier (``1..16``; ``1`` = 1x, ``2`` = 2x)."""
        return self._speed_multiplier

    @speed_multiplier.setter
    def speed_multiplier(self, value: int) -> None:
        self._speed_multiplier = validate_int(value, min_value=1, max_value=16, name="speed_multiplier")
        self._sync_subsong_timing()

    def _get_instrument_table(self) -> SF2Table | None:
        for tbl in self.table_list:
            if tbl.definition.is_instruments:
                return tbl
        return None

    def _get_commands_table(self) -> SF2Table | None:
        for tbl in self.table_list:
            if tbl.definition.is_commands:
                return tbl
        return None

    def get_table(self, name_or_id: str | int) -> SF2Table | None:
        """Look up a driver-defined :class:`SF2Table` by case-insensitive name or numeric ``table_id``."""
        if isinstance(name_or_id, int) and not isinstance(name_or_id, bool):
            for tbl in self.table_list:
                if tbl.definition.table_id == name_or_id:
                    return tbl
            return None
        if isinstance(name_or_id, str):
            low = name_or_id.lower()
            for tbl in self.table_list:
                if tbl.definition.name.lower() == low:
                    return tbl
            return None
        raise TypeError(f"Expected str or int for name_or_id, got {type(name_or_id).__name__}.")

    def _initial_tempo_index(self, subsong_idx: int) -> int:
        init_tbl = self.get_table("Init")
        if init_tbl is not None and 0 <= subsong_idx < len(init_tbl.rows) and init_tbl.rows[subsong_idx]:
            return init_tbl.rows[subsong_idx][0] & 0xFF
        return 0

    def get_tempo_groove(
        self,
        *,
        start_idx: int | None = None,
        subsong: int | None = None,
    ) -> tuple[int, ...]:
        """Return the tick-per-row groove tuple from the driver's ``Tempo`` table.

        Each byte ``v`` (``v != 0x7F``) executes ``(v & 0x7F) + 1`` C64 frames per row,
        looping back to ``start_idx`` upon hitting ``0x7F``.
        """
        if start_idx is None:
            s_idx = self.current_subsong if subsong is None else validate_int(subsong, min_value=0, name="subsong")
            idx = self._initial_tempo_index(s_idx)
        else:
            idx = validate_int(start_idx, min_value=0, max_value=255, name="start_idx")

        tempo_tbl = self.get_table("Tempo")
        if tempo_tbl is None or not tempo_tbl.rows:
            return (6,)
        n_rows = len(tempo_tbl.rows)
        ticks: list[int] = []
        pos = idx % n_rows
        for _ in range(min(256, n_rows)):
            v = tempo_tbl.rows[pos][0] if tempo_tbl.rows[pos] else 0x7F
            if v == 0x7F:
                break
            ticks.append((v & 0x7F) + 1)
            pos = (pos + 1) % n_rows
            if pos == idx % n_rows:
                break
        return tuple(ticks) if ticks else (6,)

    def _sync_subsong_timing(self) -> None:
        base_hz = DEFAULT_SF2_PAL_HZ if self._pal else DEFAULT_SF2_NTSC_HZ
        tick_hz = base_hz * self._speed_multiplier
        for s_idx, sub in enumerate(self.subsongs):
            sub.tick_hz = tick_hz
            sub.speeds = list(self.get_tempo_groove(subsong=s_idx))

    def _shared_pool(self) -> dict[int, Track]:
        return self.sequences

    def get_order_list(self, channel: int, *, subsong: int | None = None) -> SF2OrderList:
        """Return the native :class:`SF2OrderList` for ``channel`` in ``subsong``."""
        idx, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        return self.order_lists[idx][ch]

    def set_order_list(
        self,
        channel: int,
        order_list: SF2OrderList,
        *,
        subsong: int | None = None,
    ) -> None:
        """Replace the native :class:`SF2OrderList` for ``channel`` and sync ``subsong.orders``."""
        idx, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        if not isinstance(order_list, SF2OrderList):
            raise TypeError(f"Expected SF2OrderList, got {type(order_list).__name__}.")
        self.order_lists[idx][ch] = order_list.copy()
        self.sync_orders_from_order_lists(subsong=idx)

    def sync_orders_from_order_lists(self, *, subsong: int | None = None) -> None:
        """Rebuild ``sub.orders`` and ``sub.restart_order`` from :attr:`order_lists`."""
        indices = range(len(self.subsongs)) if subsong is None else [self._resolve_subsong(subsong)[0]]
        for idx in indices:
            sub = self.subsongs[idx]
            ch_orders = self.order_lists[idx]
            matrix, restart = _build_sf2_order_matrix(ch_orders, sub.n_channels)
            sub.orders = matrix
            sub.restart_order = restart

    def sync_order_lists_from_orders(self, *, subsong: int | None = None) -> None:
        """Rebuild :attr:`order_lists` from ``sub.orders`` when ``sub.orders`` was replaced externally.

        When ``sub.orders`` is already the live synchronized matrix bound to
        :attr:`order_lists`, unequal per-channel order list lengths are preserved
        intact rather than padded to the longest channel.
        """
        indices = range(len(self.subsongs)) if subsong is None else [self._resolve_subsong(subsong)[0]]
        for idx in indices:
            sub = self.subsongs[idx]
            if isinstance(sub.orders, _SF2OrderMatrix) and sub.orders._channel_orders is self.order_lists[idx]:
                continue
            new_ols: list[SF2OrderList] = []
            for ch in range(sub.n_channels):
                steps: list[SF2OrderStep] = []
                for o in range(sub.n_orders):
                    seq = sub.orders.get(o, ch)
                    tr_val = sub.orders.get_transpose(o, ch) if sub.orders._transposes is not None else 0
                    steps.append(SF2OrderStep(sequence=seq, transpose=tr_val))
                old_ol = self.order_lists[idx][ch] if ch < len(self.order_lists[idx]) else None
                if old_ol is not None and old_ol.loop_step is None:
                    loop_s: int | None = None
                else:
                    loop_s = min(sub.restart_order, max(0, len(steps) - 1)) if steps else 0
                new_ols.append(SF2OrderList(steps=steps, loop_step=loop_s))
            self.order_lists[idx] = new_ols
            self.sync_orders_from_order_lists(subsong=idx)

    def _clone_shared_track(
        self,
        subsong_idx: int,
        old_tid: int,
        target_refs: Sequence[tuple[int, int]],
    ) -> Track | None:
        """Clone a shared sequence for ``target_refs`` and update both :attr:`order_lists` and ``sub.orders``."""
        src = self.sequences.get(old_tid)
        if src is None:
            return None
        used: set[int] = set(self.sequences.keys())
        for sub_ols in self.order_lists:
            for ol in sub_ols:
                for st in ol.steps:
                    used.add(st.sequence)
        new_tid: int | None = None
        for cand in range(self.music_data.sequence_count):
            if cand not in used:
                new_tid = cand
                break
        if new_tid is None:
            return None
        cloned = src.copy()
        self.sequences[new_tid] = cloned
        sub_ols = self.order_lists[subsong_idx]
        for o, ch in target_refs:
            if 0 <= ch < len(sub_ols) and 0 <= o < len(sub_ols[ch].steps):
                sub_ols[ch].steps[o].sequence = new_tid
        self.sync_orders_from_order_lists(subsong=subsong_idx)
        return cloned

    def _channel_order_track(self, sub: Subsong, order_idx: int, channel: int) -> int | None:
        s_idx = next((i for i, s in enumerate(self.subsongs) if s is sub), self.current_subsong)
        ol = self.order_lists[s_idx][channel]
        if 0 <= order_idx < len(ol.steps):
            return ol.steps[order_idx].sequence
        return None

    def _effective_n_orders(self, sub: Subsong) -> int:
        s_idx = next((i for i, s in enumerate(self.subsongs) if s is sub), self.current_subsong)
        return max((len(ol.steps) for ol in self.order_lists[s_idx]), default=0)

    def _sync_derived_views(self) -> None:
        """Synchronize derived ``subsong.speeds`` and ``instruments`` <-> ``Instruments`` table views."""
        self._sync_subsong_timing()
        inst_tbl = self._get_instrument_table()
        if inst_tbl is not None:
            res_rows, res_texts = _resolve_sf2_instruments(self)
            for i in range(min(len(res_rows), len(inst_tbl.rows))):
                inst_tbl.rows[i][:] = res_rows[i]
                if i < len(self.instruments):
                    self.instruments[i].raw_bytes = inst_tbl.rows[i]
            inst_tbl.row_texts = list(res_texts)
            for i, inst in enumerate(self.instruments):
                inst.name = res_texts[i] if i < len(res_texts) else ""
            self._orig_inst_rows = [r[:] for r in res_rows]
            self._orig_inst_names = [inst.name for inst in self.instruments]

    def _sync_for_diff(self) -> None:
        for i in range(len(self.subsongs)):
            self.sync_orders_from_order_lists(subsong=i)
        self._sync_derived_views()

    def diff(
        self,
        other: Song,
        *,
        buffers: bool = True,
        max_differences: int | None = None,
    ) -> list[SongDifference]:
        """Compare this song against ``other``, syncing derived views and canonicalizing gate states."""
        self._sync_for_diff()
        if isinstance(other, SF2Song):
            other._sync_for_diff()
            # Temporarily compare gate-canonicalized tracks if any sequence holds redundant row-0 'off' / gate-on 'keyon'
            a_canon = {k: _canonicalize_sf2_track_gates(v) for k, v in self.sequences.items()}
            b_canon = {k: _canonicalize_sf2_track_gates(v) for k, v in other.sequences.items()}
            a_changed = any(a_canon[k] is not self.sequences[k] for k in a_canon)
            b_changed = any(b_canon[k] is not other.sequences[k] for k in b_canon)
            if a_changed or b_changed:
                orig_a = dict(self.sequences)
                orig_b = dict(other.sequences)
                try:
                    if a_changed:
                        self.sequences.clear()
                        self.sequences.update(a_canon)
                    if b_changed:
                        other.sequences.clear()
                        other.sequences.update(b_canon)
                    return super().diff(other, buffers=buffers, max_differences=max_differences)
                finally:
                    if a_changed:
                        self.sequences.clear()
                        self.sequences.update(orig_a)
                    if b_changed:
                        other.sequences.clear()
                        other.sequences.update(orig_b)
        return super().diff(other, buffers=buffers, max_differences=max_differences)

    @property
    def n_orders(self) -> int:
        """Number of order steps in the active subsong (synchronized with :attr:`order_lists`)."""
        return self._effective_n_orders(self.subsong)

    def _validate_note_for_channel(self, note: object, sub: Subsong, channel: int) -> str:
        del sub, channel
        if not isinstance(note, str):
            raise TypeError(f"Expected str for note, got {type(note).__name__}.")
        if note == "":
            return ""
        low = note.lower()
        if low in ("off", "keyon"):
            return low
        semi = note_to_semitone(note)
        if not (0x01 <= semi <= 0x6F):
            raise ValueError(f"SF2 note {note!r} is outside allowed range C#0..D#9.")
        return note

    def _validate_instrument_value(self, instrument: object) -> int | None:
        if instrument is None:
            return None
        return validate_int(instrument, min_value=0, max_value=MAX_SF2_INSTRUMENTS - 1, name="instrument")

    def _validate_cell_before_store(self, cell: Cell) -> Cell:
        norm_fxs = _validate_sf2_cell(cell.instrument, cell.effects, error_cls=ValueError)
        if norm_fxs != cell.effects:
            return Cell(cell.note, cell.instrument, None, norm_fxs)
        return cell

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        code = fx.code.upper()
        if code == "C":
            p = 0 if fx.param is None else fx.param
            validate_int(p, min_value=0, max_value=MAX_SF2_COMMANDS - 1, name="command")
            return Effect("C", p)
        if code == "L":
            p = 0 if fx.param is None else fx.param
            validate_int(p, min_value=0, max_value=0, name="tie_note param")
            return Effect("L", 0)
        raise ValueError(f"SID Factory II supports effect codes 'C' (C00..C3F) and 'L' (L00), got {fx.code!r}.")

    def decode_effect(self, effect: Effect | str) -> EffectInfo:
        """Decode an SF2 effect, resolving Driver 11 command opcodes and descriptions from the ``Commands`` table."""
        fx = self._coerce_effect(effect)
        if fx is None:
            return EffectInfo(raw="", code="", param=None, x=None, y=None, name=None, value=None)
        return decode_sf2_effect(
            fx,
            commands_table=self._get_commands_table(),
            driver_version=self.driver_version,
        )

    def _is_global_effect(self, effect: Effect) -> bool:
        if effect.code.upper() != "C" or effect.param is None:
            return False
        cmd_tbl = self._get_commands_table()
        if cmd_tbl is None or cmd_tbl.definition.column_count < 3:
            return False
        if not (self.driver_descriptor.version_major == 11 and self.driver_descriptor.version_minor >= 2):
            return False
        if 0 <= effect.param < len(cmd_tbl.rows):
            cmd_type = cmd_tbl.rows[effect.param][0] & 0x0F
            return cmd_type in (0x0D, 0x0E)
        return False

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        sub = self.subsongs[subsong_idx]
        sid_str = _sf2_sid_label(self._sid_model)
        if sub.n_channels > 3:
            return f"{sid_str} #{(channel // 3) + 1}"
        return sid_str

    def _song_chips(self, subsong_indices: Sequence[int] | None = None) -> list[str]:
        del subsong_indices
        return _sf2_chips(self.music_data.track_count, self._sid_model)

    def _midi_channel_name(self, subsong_idx: int, ch: int, chip: str | None = None) -> str:
        del chip
        sub = self.subsongs[subsong_idx]
        if ch < len(sub.channel_names) and sub.channel_names[ch].strip():
            return sub.channel_names[ch]
        defaults = _default_channel_names(sub.n_channels)
        return defaults[ch] if ch < len(defaults) else f"SID {ch + 1}"

    def _extract_midi_velocity(
        self,
        ev: NoteEvent,
        subsong_idx: int,
        channel: int,
        default_velocity: int = 100,
    ) -> int:
        del subsong_idx, channel
        if ev.instrument is not None and 0 <= ev.instrument < len(self.instruments):
            sustain = self.instruments[ev.instrument].sustain
            if sustain > 0:
                return max(40, min(127, 48 + sustain * 5))
        return default_velocity

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        tone_porta = False
        note_delay: int | None = None
        cmd_tbl = self._get_commands_table()
        ver = self.driver_descriptor.version_tuple
        is_d11 = ver[0] == 11 and cmd_tbl is not None and cmd_tbl.definition.column_count >= 3
        for fx in cell.effects:
            if fx is None:
                continue
            code = fx.code.upper()
            if code == "L":
                # SF2 tie note (**) is per-row legato (no hard restart / retrigger on this row only)
                tone_porta = True
            elif code == "C" and is_d11 and cmd_tbl is not None and fx.param is not None:
                if 0 <= fx.param < len(cmd_tbl.rows):
                    row = cmd_tbl.rows[fx.param]
                    if (row[0] & 0x0F) == 0x02 and not (row[1] == 0x80 and row[2] == 0x00):
                        tone_porta = True
                    if ver >= (11, 4, 0) and (row[0] >> 4) > 0:
                        note_delay = (row[0] >> 4) & 0x0F
        return _CellNoteControls(note_delay=note_delay, tone_portamento=tone_porta)

    def _timing_setup(self, subsong: int) -> TimingSetup:
        raise NotImplementedError(
            "SF2Song overrides _simulate_playback_rows() directly for its per-channel variable-length sequencer."
        )

    def _simulate_playback_rows(
        self,
        subsong_idx: int,
        *,
        start_order: int | None = None,
        max_loops: int = 1,
        max_steps: int = 250_000,
        include_cells: bool = False,
        include_raw_cells: bool = False,
        steady_state_loops: bool = False,
        tracker: _LoopTracker | None = None,
        yield_steps: bool = True,
    ) -> Iterator[_SimulatedStep]:
        sub = self.subsongs[subsong_idx]
        ch_orders = self.order_lists[subsong_idx]
        n_ch = sub.n_channels
        pool = self.sequences
        tick_hz = sub.tick_hz
        trk = tracker if tracker is not None else _LoopTracker(max_loops=max_loops)
        trk.max_loops = max_loops

        active = [bool(ol.steps) for ol in ch_orders]
        if not any(active):
            trk.record_empty()
            return

        raw_start = max(0, sub.start_order if start_order is None else start_order)
        is_explicit_override = start_order is not None and start_order != sub.start_order
        has_exact_start_ch = any(active[c] and raw_start < len(ch_orders[c].steps) for c in range(n_ch))

        step_idx = [0] * n_ch
        for ch in range(n_ch):
            if not active[ch]:
                continue
            ol = ch_orders[ch]
            n_steps = len(ol.steps)
            if raw_start < n_steps:
                step_idx[ch] = raw_start
            else:
                is_looping = ol.loop_step is not None and 0 <= ol.loop_step < n_steps
                if (not is_looping) or (is_explicit_override and has_exact_start_ch):
                    active[ch] = False
                    continue
                assert ol.loop_step is not None
                loop_len = n_steps - ol.loop_step
                step_idx[ch] = ol.loop_step + ((raw_start - ol.loop_step) % loop_len)

        if not any(active):
            trk.record_empty()
            return

        row_pos = [0] * n_ch
        pass1_done: list[bool] = [not active[c] for c in range(n_ch)]
        looping_chs = {
            ch
            for ch in range(n_ch)
            if active[ch]
            and (ls := ch_orders[ch].loop_step) is not None
            and 0 <= ls < len(ch_orders[ch].steps)
        }
        primary_ch = next(
            (ch for ch in range(n_ch) if active[ch] and raw_start < len(ch_orders[ch].steps)),
            next(ch for ch in range(n_ch) if active[ch]),
        )

        # Global SF2 Tempo table state
        tempo_tbl = self.get_table("Tempo")
        tempo_rows = (
            [r[0] if r else 0x7F for r in tempo_tbl.rows]
            if (tempo_tbl is not None and tempo_tbl.rows)
            else [5, 0x7F]
        )
        n_tempo_rows = len(tempo_rows)
        tempo_start = self._initial_tempo_index(subsong_idx) % n_tempo_rows
        tempo_pos = tempo_start

        # Driver 11.02+ tempo-program command lookup (Td -- XX -> cmd_type 0x0D, param2 = tempo index)
        cmd_tbl = self._get_commands_table()
        can_tempo_cmd = (
            self.driver_descriptor.version_major == 11
            and self.driver_descriptor.version_minor >= 2
            and cmd_tbl is not None
            and cmd_tbl.definition.column_count >= 3
        )
        cmd_rows = cmd_tbl.rows if (can_tempo_cmd and cmd_tbl is not None) else []

        tick = 0
        visit_idx = 0
        ch_range = range(n_ch)
        pack_key = struct.Struct("<" + "BHH" * n_ch + "HH").pack
        key_args = [0] * (n_ch * 3 + 2)

        while any(active):
            if not steady_state_loops and all(pass1_done):
                break

            _check_step_limit(visit_idx, max_steps)

            snap_step = step_idx[:]
            snap_row = row_pos[:]
            snap_seq = [
                ch_orders[ch].steps[snap_step[ch]].sequence if active[ch] else 0
                for ch in ch_range
            ]
            snap_tr = tuple(
                ch_orders[ch].steps[snap_step[ch]].transpose if active[ch] else 0
                for ch in ch_range
            )

            row_cells: list[Cell] = []
            row_tracks: list[Track | None] = []
            for ch in ch_range:
                if active[ch]:
                    tr_obj = pool.get(snap_seq[ch])
                    row_tracks.append(tr_obj)
                    c = None if tr_obj is None else tr_obj._peek_fast(snap_row[ch])
                    row_cells.append(_EMPTY_CELL if c is None else c)
                else:
                    row_tracks.append(None)
                    row_cells.append(_EMPTY_CELL)

            # Execute Driver 11.02+ Td -- XX tempo-program command if present on this row
            if can_tempo_cmd:
                for ch in ch_range:
                    if not active[ch]:
                        continue
                    fxs = row_cells[ch].effects
                    if not fxs:
                        continue
                    for fx in fxs:
                        if fx is not None and fx.code.upper() == "C" and fx.param is not None:
                            if 0 <= fx.param < len(cmd_rows):
                                crow = cmd_rows[fx.param]
                                if (crow[0] & 0x0F) == 0x0D:
                                    new_t = crow[2] % n_tempo_rows
                                    tempo_start = new_t
                                    tempo_pos = new_t

            # Exact multi-channel cycle detection when steady_state_loops=True
            active_chs = [ch for ch in ch_range if active[ch]]
            if steady_state_loops:
                base = 0
                for ch_k in ch_range:
                    if active[ch_k]:
                        key_args[base] = 1
                        key_args[base + 1] = snap_step[ch_k]
                        key_args[base + 2] = snap_row[ch_k]
                    else:
                        key_args[base] = 0
                        key_args[base + 1] = 0
                        key_args[base + 2] = 0
                    base += 3
                key_args[base] = tempo_start
                key_args[base + 1] = tempo_pos
                state_key = pack_key(*key_args)

                ref_loop_ch = (
                    primary_ch
                    if (primary_ch in active_chs and primary_ch in looping_chs)
                    else next((c for c in active_chs if c in looping_chs), active_chs[0])
                )
                ref_step_ch = primary_ch if primary_ch in active_chs else active_chs[0]
                if not trk.check_state(
                    state_key,
                    elapsed=tick / tick_hz,
                    total_ticks=tick,
                    visit_idx=visit_idx,
                    loop_target=(snap_step[ref_loop_ch], snap_row[ref_loop_ch]),
                    reason="order_wrap",
                    orders_for_visited=(snap_step[ch] for ch in active_chs),
                    first_order_candidate=snap_step[ref_step_ch],
                ):
                    break
            else:
                if trk.first_order is None:
                    ref_step_ch = primary_ch if primary_ch in active_chs else active_chs[0]
                    trk.first_order = snap_step[ref_step_ch]
                for ch in active_chs:
                    trk.visited_orders.add(snap_step[ch])

            # Read current tempo byte and advance global tempo index (0x7F loops back to tempo_start)
            t_byte = tempo_rows[tempo_pos]
            if t_byte == 0x7F:
                tempo_pos = tempo_start
                t_byte = tempo_rows[tempo_pos]
            r_ticks = 6 if t_byte == 0x7F else ((t_byte & 0x7F) + 1)
            nxt_tpos = (tempo_pos + 1) % n_tempo_rows
            if tempo_rows[nxt_tpos] == 0x7F:
                tempo_pos = tempo_start
            else:
                tempo_pos = nxt_tpos

            if yield_steps:
                start_sec = tick / tick_hz
                end_sec = (tick + r_ticks) / tick_hz

                cells_tuple: tuple[CellView, ...] = ()
                if include_cells:
                    cells_tuple = tuple(
                        CellView(
                            snap_step[ch],
                            snap_row[ch],
                            ch,
                            snap_seq[ch],
                            row_cells[ch].note,
                            row_cells[ch].instrument,
                            row_cells[ch].volume,
                            row_cells[ch].effects,
                        )
                        if active[ch]
                        else CellView(0, 0, ch, 0, "", None, None, ())
                        for ch in ch_range
                    )

                raw_cells: tuple[tuple[int, int, int, Cell], ...] | None = None
                if include_raw_cells:
                    raw_cells = tuple(
                        (ch, snap_step[ch], snap_row[ch], row_cells[ch])
                        for ch in active_chs
                        if row_cells[ch] is not _EMPTY_CELL
                    )

                ref_ch = primary_ch if active[primary_ch] else active_chs[0]
                yield _SimulatedStep(
                    row_view=PlaybackRowView(
                        visit_idx=visit_idx,
                        subsong_idx=subsong_idx,
                        order_idx=snap_step[ref_ch],
                        row=snap_row[ref_ch],
                        start_sec=start_sec,
                        end_sec=end_sec,
                        ticks=r_ticks,
                        tick_hz=tick_hz,
                        cells=cells_tuple,
                    ),
                    loop_iteration=trk.loop_iter,
                    transposes=snap_tr,
                    raw_cells=raw_cells,
                    step_orders=tuple(snap_step[ch] for ch in active_chs),
                )

            visit_idx += 1
            tick += r_ticks

            # Advance every active channel by 1 row
            for ch in active_chs:
                tr_obj = row_tracks[ch]
                seq_rows = tr_obj.n_rows if tr_obj is not None else sub.n_rows
                row_pos[ch] += 1
                if row_pos[ch] >= seq_rows:
                    row_pos[ch] = 0
                    step_idx[ch] += 1
                    ol = ch_orders[ch]
                    if step_idx[ch] >= len(ol.steps):
                        pass1_done[ch] = True
                        if ol.loop_step is None or not (0 <= ol.loop_step < len(ol.steps)):
                            active[ch] = False
                        else:
                            step_idx[ch] = ol.loop_step

        if trk.outcome is None:
            trk.finish_non_loop(
                "order_end",
                elapsed=tick / tick_hz,
                total_ticks=tick,
                visit_idx=visit_idx,
            )

    def add_subsong(self, name: str = "") -> int:
        """Append a new SF2 subsong sharing the driver's sequence and table pools."""
        if not isinstance(name, str):
            raise TypeError(f"Expected str for name, got {type(name).__name__}.")
        init_tbl = self.get_table("Init")
        max_subs = init_tbl.definition.row_count if init_tbl is not None else 32
        if len(self.subsongs) >= max_subs:
            raise ValueError(f"SF2 driver supports at most {max_subs} subsongs.")
        base = self.subsongs[0]
        n_ch = base.n_channels
        used_seqs: set[int] = set(self.sequences.keys())
        for sub_ols in self.order_lists:
            for ol in sub_ols:
                for st in ol.steps:
                    used_seqs.add(st.sequence)
        fresh: list[int] = []
        for cand in range(self.music_data.sequence_count):
            if cand not in used_seqs:
                fresh.append(cand)
                self.sequences[cand] = Track(base.n_rows)
                if len(fresh) == n_ch:
                    break
        while len(fresh) < n_ch:
            fresh.append(0)
        ch_orders = [SF2OrderList(steps=[SF2OrderStep(s)], loop_step=0) for s in fresh]
        self.order_lists.append(ch_orders)
        new_idx = len(self.subsongs)
        # Initialize the new subsong's Init table row (tempo index + master volume) matching upstream SIDFactoryII
        if init_tbl is not None and 0 <= new_idx < len(init_tbl.rows):
            n_init_cols = init_tbl.definition.column_count
            if new_idx > 0 and len(init_tbl.rows[new_idx - 1]) == n_init_cols:
                copied_init = list(init_tbl.rows[new_idx - 1])
                if n_init_cols >= 2 and copied_init[1] == 0:
                    copied_init[1] = 0x0F
                init_tbl.rows[new_idx] = copied_init
            else:
                row_init = [0] * n_init_cols
                if n_init_cols >= 2:
                    row_init[1] = 0x0F
                init_tbl.rows[new_idx] = row_init
        self.auxiliary.song_names = [s.name for s in self.subsongs] + [name]
        self.auxiliary.has_songs_block = True
        matrix, restart = _build_sf2_order_matrix(ch_orders, n_ch)
        new_sub = Subsong(
            n_ch,
            n_rows=base.n_rows,
            name=name,
            orders=matrix,
            tracks=[self.sequences] * n_ch,
            shared_track_pool=True,
            effect_columns=[2] * n_ch,
            tick_hz=base.tick_hz,
            speeds=list(self.get_tempo_groove(subsong=new_idx)),
            highlight_a=base.highlight_a,
            highlight_b=base.highlight_b,
            channel_names=list(base.channel_names),
            supports_transposes=True,
            restart_order=restart,
            max_track_idx=MAX_SF2_SEQUENCES - 1,
        )
        self.subsongs.append(new_sub)
        return new_idx

    def remove_subsong(self, idx: int) -> None:
        """Remove subsong ``idx``, shift ``Init`` table rows down, and refresh active metadata."""
        if len(self.subsongs) <= 1:
            raise ValueError("Cannot remove the last remaining subsong.")
        target = validate_int(idx, min_value=0, max_value=len(self.subsongs) - 1, name="idx")
        self.subsongs.pop(target)
        self.order_lists.pop(target)
        init_tbl = self.get_table("Init")
        if init_tbl is not None and target < len(init_tbl.rows):
            n_after = len(self.subsongs)
            for r_i in range(target, min(n_after, len(init_tbl.rows) - 1)):
                init_tbl.rows[r_i] = list(init_tbl.rows[r_i + 1])
            if n_after < len(init_tbl.rows):
                init_tbl.rows[n_after] = [0] * init_tbl.definition.column_count
        self.auxiliary.song_names = [s.name for s in self.subsongs]
        self._title = self.subsongs[0].name
        if target < self.current_subsong:
            self.current_subsong -= 1
        elif self.current_subsong >= len(self.subsongs):
            self.current_subsong = len(self.subsongs) - 1
        self.auxiliary.selected_song = self.current_subsong
        self._orig_ol_snapshots = {
            k: v for k, v in self._orig_ol_snapshots.items() if k[0] < target
        }
        self._sync_subsong_timing()

    def copy_track_from(
        self,
        other: Song,
        src_channel: int,
        src_track_idx: int,
        dst_channel: int,
        dst_track_idx: int,
        *,
        src_subsong: int | None = None,
        dst_subsong: int | None = None,
    ) -> None:
        """Copy one track into this :class:`SF2Song` supporting variable sequence lengths."""
        if not isinstance(other, Song):
            raise TypeError(f"Expected Song for other, got {type(other).__name__}.")
        _, src_sub = other._resolve_subsong(src_subsong)
        _, dst_sub = self._resolve_subsong(dst_subsong)
        src_ch = validate_int(src_channel, min_value=0, max_value=src_sub.n_channels - 1, name="src_channel")
        src_idx = validate_int(src_track_idx, min_value=0, name="src_track_idx")
        src_track = src_sub.get_track(src_ch, src_idx)
        if src_track is None:
            raise KeyError(f"Source track (channel={src_channel}, track={src_track_idx}) does not exist.")
        dst_ch = validate_int(dst_channel, min_value=0, max_value=dst_sub.n_channels - 1, name="dst_channel")
        dst_idx = validate_int(
            dst_track_idx, min_value=0, max_value=self.music_data.sequence_count - 1, name="dst_track_idx"
        )
        if src_track.n_rows > MAX_SF2_SEQUENCE_EVENTS:
            raise ValueError(
                f"Source track has {src_track.n_rows} rows, exceeding SF2 maximum {MAX_SF2_SEQUENCE_EVENTS}."
            )
        copied: dict[int, Cell] = {}
        for r, cell in src_track.iter_nonempty():
            note = self._validate_note_for_channel(cell.note, dst_sub, dst_ch)
            inst = self._validate_instrument_value(cell.instrument)
            fx_list = [self._coerce_effect(fx) for fx in cell.effects[:2]]
            norm_fx = _validate_sf2_cell(inst, fx_list, error_cls=ValueError)
            copied[r] = Cell(note, inst, None, norm_fx)
        dst_sub.set_track(dst_ch, dst_idx, Track._from_cells(src_track.n_rows, copied, name=src_track.name))

    def remove_unused_tracks(self, *, subsong: int | None = None) -> dict[tuple[int | None, int], int]:
        """Compact unreferenced shared-pool sequences across all subsongs and remap :attr:`order_lists`."""
        if subsong is not None:
            self._resolve_subsong(subsong)
        used: set[int] = set()
        for sub_ols in self.order_lists:
            for ol in sub_ols:
                for step in ol.steps:
                    used.add(step.sequence)

        ordered = sorted(used)
        remap: dict[int, int] = {old: new for new, old in enumerate(ordered)}
        is_identity = all(old == new for old, new in remap.items())
        new_pool: dict[int, Track] = {}
        for old, new in remap.items():
            if old in self.sequences:
                new_pool[new] = self.sequences[old]
        self.sequences.clear()
        self.sequences.update(new_pool)
        self._orig_seq_snapshots = {
            new: self._orig_seq_snapshots[old]
            for old, new in remap.items()
            if old in self._orig_seq_snapshots
        }

        if not is_identity:
            seen_steps: set[int] = set()
            for s_idx, sub_ols in enumerate(self.order_lists):
                for ol in sub_ols:
                    for step in ol.steps:
                        sid = id(step)
                        if sid not in seen_steps:
                            seen_steps.add(sid)
                            step.sequence = remap[step.sequence]
                self.sync_orders_from_order_lists(subsong=s_idx)

        return {(None, old): new for old, new in remap.items()}

    def remove_unused_instruments(self) -> dict[int, int]:
        """Compact unreferenced instruments across all subsongs, keeping implicit slot 0 pinned."""
        used: set[int] = set()
        for s_idx in range(len(self.subsongs)):
            used.update(self.get_used_instruments(scope="order", order="sorted", subsong=s_idx))

        n_slots = len(self.instruments)
        inst_tbl = self._get_instrument_table()
        n_cols = inst_tbl.definition.column_count if inst_tbl is not None else 6

        # Real 6510 SF2 drivers initialize every voice to Instrument 0 at init;
        # keep slot 0 pinned so another instrument is never shifted into slot 0.
        if n_slots > 0:
            used_nonzero = sorted(i for i in used if 1 <= i < n_slots)
            remap: dict[int, int] = {}
            if 0 in used:
                remap[0] = 0
            for idx_nz, old in enumerate(used_nonzero, start=1):
                remap[old] = idx_nz
            new_insts: list[SF2Instrument] = [self.instruments[0].copy()] + [
                self.instruments[old].copy() for old in used_nonzero
            ]
        else:
            remap = {}
            new_insts = []

        while len(new_insts) < n_slots:
            new_insts.append(SF2Instrument(raw_bytes=[0] * n_cols, name=""))

        self.instruments = new_insts
        if inst_tbl is not None:
            for i in range(min(inst_tbl.definition.row_count, len(self.instruments))):
                row_vals = self.instruments[i].raw_bytes[:n_cols]
                if len(row_vals) < n_cols:
                    row_vals = row_vals + [0] * (n_cols - len(row_vals))
                inst_tbl.rows[i] = list(row_vals)
                self.instruments[i].raw_bytes = inst_tbl.rows[i]
            new_texts = [inst.name for inst in self.instruments]
            while new_texts and not new_texts[-1]:
                new_texts.pop()
            inst_tbl.row_texts = list(new_texts)
            tid = inst_tbl.definition.table_id
            if tid in self.auxiliary.table_texts and self.auxiliary.table_texts[tid]:
                self.auxiliary.table_texts[tid][0] = list(new_texts)
            elif new_texts:
                self.auxiliary.table_texts[tid] = [list(new_texts)]
            self._orig_inst_rows = [r[:] for r in inst_tbl.rows]
            self._orig_inst_names = [inst.name for inst in self.instruments]

        if any(old != new for old, new in remap.items()):
            self._remap_track_instruments(lambda ins: remap.get(ins))
            self._orig_seq_snapshots.clear()
        return remap

    def copy(self) -> SF2Song:
        """Return a deep independent copy of this :class:`SF2Song`."""
        clone = SF2Song.__new__(SF2Song)
        clone._title = self.title
        Song.__init__(clone)
        clone._title = self.title
        clone.author = self.author
        clone.system = self.system
        clone.tracker = self.tracker
        clone._pal = self._pal
        clone._sid_model = self._sid_model
        clone._speed_multiplier = self._speed_multiplier
        clone._top_address = self._top_address
        clone._raw_mem = bytearray(self._raw_mem)
        clone._orig_music_end = self._orig_music_end
        clone._orig_irq_addr = self._orig_irq_addr
        clone._irq_stub = self._irq_stub
        clone._orig_ol_snapshots = {k: (v[0].copy(), v[1]) for k, v in self._orig_ol_snapshots.items()}
        clone._orig_seq_snapshots = {k: (v[0].copy(), v[1]) for k, v in self._orig_seq_snapshots.items()}
        clone._orig_aux_bytes = self._orig_aux_bytes
        clone._orig_aux_snapshot = None if self._orig_aux_snapshot is None else self._orig_aux_snapshot.copy()
        clone._orig_inst_rows = [r[:] for r in self._orig_inst_rows]
        clone._orig_inst_names = list(self._orig_inst_names)

        clone.driver_descriptor = self.driver_descriptor.copy()
        clone.driver_common = self.driver_common.copy()
        clone.music_data = self.music_data.copy()
        clone.instrument_descriptions = self.instrument_descriptions[:]
        clone.table_list = [t.copy() for t in self.table_list]
        clone.tables = {t.definition.name: t for t in clone.table_list}
        clone.instruments = [i.copy() for i in self.instruments]
        # Preserve shared list identity between clone.instruments[i].raw_bytes and clone's Instruments table
        src_inst_tbl = self._get_instrument_table()
        dst_inst_tbl = clone._get_instrument_table()
        if src_inst_tbl is not None and dst_inst_tbl is not None:
            for i in range(min(len(self.instruments), len(src_inst_tbl.rows), len(dst_inst_tbl.rows))):
                if self.instruments[i].raw_bytes is src_inst_tbl.rows[i]:
                    clone.instruments[i].raw_bytes = dst_inst_tbl.rows[i]
        clone.order_lists = [[ol.copy() for ol in sub_ols] for sub_ols in self.order_lists]
        clone.sequences = {k: v.copy() for k, v in self.sequences.items()}
        clone.auxiliary = self.auxiliary.copy()

        clone.subsongs = []
        for s_idx, sub in enumerate(self.subsongs):
            sub_copy = sub.copy()
            sub_copy.tracks = [clone.sequences] * sub_copy.n_channels
            if s_idx < len(clone.order_lists):
                sub_copy.orders, _ = _build_sf2_order_matrix(clone.order_lists[s_idx], sub_copy.n_channels)
            clone.subsongs.append(sub_copy)
        clone.current_subsong = self.current_subsong
        clone._bind_table_hooks()
        return clone

    def __setstate__(self, state: dict[str, object]) -> None:
        self.__dict__.update(state)
        self._bind_table_hooks()

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
    ) -> None:
        data = self._read_source_bytes(source, filename=filename)
        parsed = parse_sf2_bytes(data)
        self._apply_parsed(parsed)

    def to_bytes(self) -> bytes:
        return serialize_sf2(self)
