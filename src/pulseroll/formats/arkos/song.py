"""Arkos Tracker 2/3 (``.aks``) multi-PSG chip-tracker module implementation."""

from __future__ import annotations

import copy
import os
from collections.abc import Sequence
from typing import Any, BinaryIO

from ..._validation import note_to_semitone, parse_note, validate_int
from ...effects import Effect
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls
from ...timing import EventKind, TimingEvent, TimingSetup
from ...types import Cell, OrderMatrix, Subsong, Track
from ...views import CellView
from .codec import AKS_CANONICAL_VERSION, dump_aks_bytes, load_aks_into
from .effects import ARKOS_MAX_EFFECT_COLUMNS, decode_arkos_effect
from .instruments import (
    ARKOS_DEFAULT_REPLAY_HZ,
    ArkosArpeggio,
    ArkosInstrument,
    ArkosPattern,
    ArkosPitchTable,
    ArkosPosition,
    ArkosPSGConfig,
    ArkosSpecialTrack,
    ArkosSubsong,
)

__all__ = ["ArkosSong"]


def _check_str(value: object, *, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"Expected str for {name}, got {type(value).__name__}.")
    return value


class ArkosSong(Song):
    """Arkos Tracker 2/3 (``.aks``) multi-PSG (AY-3-8912 / YM2149F) module.

    Supports loading both Arkos Tracker 2 legacy (``formatVersion 1.x``) and
    Arkos Tracker 3 modern (``formatVersion 3.x``) ``.aks`` files, whether plain
    UTF-8 XML or ZIP-compressed archives, and writes canonical Arkos Tracker 3.0
    XML (or deterministic ZIP-compressed ``.aks`` when ``compressed=True``).
    """

    FORMAT_NAME = "arkos"
    DEFAULT_EXTENSION = ".aks"
    EFFECT_CODE_WIDTH = 2
    SUPPORTS_VOLUME_COLUMN = False
    SUPPORTS_PANNING_COLUMN = False
    MAX_INSTRUMENT_INDEX = 1023
    MAX_EFFECT_COLUMNS = ARKOS_MAX_EFFECT_COLUMNS
    _DIFF_PROPERTIES: tuple[str, ...] = ("composer", "comment", "arpeggios", "pitch_tables")

    def __init__(
        self,
        *,
        title: str = "",
        author: str = "",
        composer: str = "",
        comment: str = "",
        psgs: list[ArkosPSGConfig] | None = None,
        initial_speed: int = 6,
        replay_frequency_hz: float = ARKOS_DEFAULT_REPLAY_HZ,
        n_rows: int = 64,
    ) -> None:
        psg_list = list(psgs) if psgs else [ArkosPSGConfig.atari_st()]
        n_channels = 3 * len(psg_list)
        init_pat = ArkosPattern(track_indexes=list(range(n_channels)))
        init_pos = ArkosPosition(pattern_index=0, height=n_rows, transpositions=[0] * n_channels)
        sub = ArkosSubsong(
            name="Main",
            psgs=psg_list,
            initial_speed=initial_speed,
            replay_frequency_hz=replay_frequency_hz,
            loop_start_position=0,
            end_position=0,
            n_rows=n_rows,
            positions=[init_pos],
            patterns=[init_pat],
        )
        sub.orders = OrderMatrix(
            n_channels,
            [list(range(n_channels))],
            transposes=[[0] * n_channels],
            supports_transposes=True,
        )
        for ch in range(n_channels):
            sub.tracks[ch][ch] = Track(n_rows)

        super().__init__(title=title, author=author, system="YM2149F")
        self.subsongs = [sub]
        self._current_subsong = 0
        self._composer: str = _check_str(composer, name="composer")
        self._comment: str = _check_str(comment, name="comment")
        self._creation_date: str = ""
        self._modification_date: str = ""
        self._source_format_version: str = AKS_CANONICAL_VERSION
        self.instruments: list[ArkosInstrument] = [ArkosInstrument.empty()]
        self._arpeggios: list[ArkosArpeggio] = [ArkosArpeggio.empty()]
        self._pitch_tables: list[ArkosPitchTable] = [ArkosPitchTable.empty()]
        self._refresh_system_label()

    def _refresh_system_label(self) -> None:
        chips: list[str] = []
        seen: set[str] = set()
        for sub in self.subsongs:
            if isinstance(sub, ArkosSubsong):
                for psg in sub.psgs:
                    label = "YM2149F" if psg.psg_type == "ym" else "AY-3-8912"
                    if label not in seen:
                        seen.add(label)
                        chips.append(label)
        self.system = " + ".join(chips) if chips else "YM2149F"

    # ------------------------------------------------------------------
    # Arkos-specific metadata and resource properties
    # ------------------------------------------------------------------

    @property
    def composer(self) -> str:
        """Original composer credit (used for covers in Arkos Tracker)."""
        return self._composer

    @composer.setter
    def composer(self, value: str) -> None:
        self._composer = _check_str(value, name="composer")

    @property
    def comment(self) -> str:
        """Free-form song comment."""
        return self._comment

    @comment.setter
    def comment(self, value: str) -> None:
        self._comment = _check_str(value, name="comment")

    @property
    def creation_date(self) -> str:
        """Creation timestamp string from the loaded ``.aks`` file (empty if unset)."""
        return self._creation_date

    @creation_date.setter
    def creation_date(self, value: str) -> None:
        self._creation_date = _check_str(value, name="creation_date")

    @property
    def modification_date(self) -> str:
        """Modification timestamp string from the loaded ``.aks`` file (empty if unset)."""
        return self._modification_date

    @modification_date.setter
    def modification_date(self, value: str) -> None:
        self._modification_date = _check_str(value, name="modification_date")

    @property
    def source_format_version(self) -> str:
        """Format version string detected on load (e.g. ``"1.0"`` for AT2 or ``"3.0"`` for AT3)."""
        return self._source_format_version

    @property
    def arpeggios(self) -> list[ArkosArpeggio]:
        """Song-global arpeggio expression tables (index ``0`` is the empty default)."""
        return self._arpeggios

    @property
    def pitch_tables(self) -> list[ArkosPitchTable]:
        """Song-global pitch expression tables (index ``0`` is the empty default)."""
        return self._pitch_tables

    @property
    def psgs(self) -> list[ArkosPSGConfig]:
        """PSG chip configurations of the active subsong."""
        sub = self.subsongs[self._current_subsong]
        assert isinstance(sub, ArkosSubsong)
        return sub.psgs

    @property
    def speed_tracks(self) -> dict[int, ArkosSpecialTrack]:
        """Speed special tracks of the active subsong."""
        sub = self.subsongs[self._current_subsong]
        assert isinstance(sub, ArkosSubsong)
        return sub.speed_tracks

    @property
    def event_tracks(self) -> dict[int, ArkosSpecialTrack]:
        """Event special tracks of the active subsong."""
        sub = self.subsongs[self._current_subsong]
        assert isinstance(sub, ArkosSubsong)
        return sub.event_tracks

    @property
    def positions(self) -> list[ArkosPosition]:
        """Linker positions of the active subsong."""
        sub = self.subsongs[self._current_subsong]
        assert isinstance(sub, ArkosSubsong)
        return sub.positions

    @property
    def patterns(self) -> list[ArkosPattern]:
        """Pattern definitions of the active subsong."""
        sub = self.subsongs[self._current_subsong]
        assert isinstance(sub, ArkosSubsong)
        return sub.patterns

    # ------------------------------------------------------------------
    # Validation hooks
    # ------------------------------------------------------------------

    def _validate_note_value(self, note: object) -> str:
        if not isinstance(note, str):
            raise TypeError(f"note must be a string, got {type(note).__name__}.")
        if note == "" or note == "OFF":
            return note
        if parse_note(note) is None:
            raise ValueError(f"Invalid Arkos note {note!r}.")
        semi = note_to_semitone(note)
        if not (0 <= semi <= 127):
            raise ValueError(f"Arkos note {note!r} out of valid range C-0..G-A (0..127), got {semi}.")
        return note

    def _validate_instrument_value(self, instrument: object) -> int | None:
        if instrument is None:
            return None
        val = validate_int(instrument, min_value=0, max_value=self.MAX_INSTRUMENT_INDEX, name="instrument")
        if val == 0:
            raise ValueError(
                "Arkos instrument slot 0 is reserved for RST (note-off); use note='OFF' or instrument >= 1."
            )
        return val

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        decode_arkos_effect(fx)
        return fx

    # ------------------------------------------------------------------
    # Order & Subsong management
    # ------------------------------------------------------------------

    def _effective_n_orders(self, sub: Subsong) -> int:
        n = len(sub.orders)
        if isinstance(sub, ArkosSubsong) and n > 0:
            return min(n, sub.end_position + 1)
        return n

    def insert_order(
        self,
        order_idx: int,
        row: Sequence[int] | None = None,
        *,
        subsong: int | None = None,
        height: int | None = None,
        transposes: Sequence[int] | None = None,
    ) -> None:
        """Insert an order position, keeping Arkos linker positions and ``end_position`` in sync."""
        _, sub = self._resolve_subsong(subsong)
        assert isinstance(sub, ArkosSubsong)
        n_before = len(sub.orders)
        idx = validate_int(order_idx, min_value=0, max_value=n_before, name="order_idx")
        row_vals = list(row) if row is not None else [0] * sub.n_channels
        tr_vals = list(transposes) if transposes is not None else [0] * sub.n_channels
        sub.orders.insert_order(idx, row_vals, transposes=tr_vals)
        for ch, tidx in enumerate(row_vals):
            self._ensure_track(sub, ch, tidx)
        pos_h = validate_int(height, min_value=1, max_value=256, name="height") if height is not None else sub.n_rows
        new_pat = ArkosPattern(track_indexes=list(sub.orders[idx]))
        pat_idx = len(sub.patterns)
        sub.patterns.append(new_pat)
        new_pos = ArkosPosition(pattern_index=pat_idx, height=pos_h, transpositions=list(tr_vals))
        if idx <= len(sub.positions):
            sub.positions.insert(idx, new_pos)
        else:
            sub.positions.append(new_pos)
        if n_before == 0 or sub.end_position >= n_before - 1:
            sub.end_position = len(sub.orders) - 1
        elif idx <= sub.end_position:
            sub.end_position += 1
        if idx <= sub.loop_start_position and n_before > 0:
            sub.loop_start_position = min(sub.loop_start_position + 1, sub.end_position)
        sub.restart_order = sub.loop_start_position

    def delete_order(self, order_idx: int, *, subsong: int | None = None) -> None:
        """Delete an order position, keeping Arkos linker positions and ``end_position`` in sync."""
        _, sub = self._resolve_subsong(subsong)
        assert isinstance(sub, ArkosSubsong)
        idx = validate_int(order_idx, min_value=0, max_value=len(sub.orders) - 1, name="order_idx")
        sub.orders.remove_order(idx)
        if idx < len(sub.positions):
            del sub.positions[idx]
        n_after = len(sub.orders)
        if n_after == 0:
            sub.end_position = 0
            sub.loop_start_position = 0
        else:
            if idx <= sub.end_position:
                sub.end_position = max(0, min(sub.end_position - 1, n_after - 1))
            else:
                sub.end_position = min(sub.end_position, n_after - 1)
            sub.loop_start_position = min(sub.loop_start_position, sub.end_position)
        sub.restart_order = sub.loop_start_position

    def add_subsong(
        self,
        name: str = "Subsong",
        *,
        psgs: list[ArkosPSGConfig] | None = None,
        initial_speed: int = 6,
        replay_frequency_hz: float = ARKOS_DEFAULT_REPLAY_HZ,
        n_rows: int = 64,
    ) -> int:
        """Append a new :class:`ArkosSubsong` and return its 0-based index."""
        psg_list = list(psgs) if psgs else [ArkosPSGConfig.atari_st()]
        n_ch = 3 * len(psg_list)
        pat = ArkosPattern(track_indexes=list(range(n_ch)))
        pos = ArkosPosition(pattern_index=0, height=n_rows, transpositions=[0] * n_ch)
        sub = ArkosSubsong(
            name=name,
            psgs=psg_list,
            initial_speed=initial_speed,
            replay_frequency_hz=replay_frequency_hz,
            loop_start_position=0,
            end_position=0,
            n_rows=n_rows,
            positions=[pos],
            patterns=[pat],
        )
        sub.orders = OrderMatrix(
            n_ch,
            [list(range(n_ch))],
            transposes=[[0] * n_ch],
            supports_transposes=True,
        )
        for ch in range(n_ch):
            sub.tracks[ch][ch] = Track(n_rows)
        self.subsongs.append(sub)
        self._refresh_system_label()
        return len(self.subsongs) - 1

    def remove_subsong(self, index: int) -> None:
        """Remove a subsong by index (at least one subsong must remain)."""
        if len(self.subsongs) <= 1:
            raise ValueError("Cannot remove the last remaining subsong.")
        idx = validate_int(index, min_value=0, max_value=len(self.subsongs) - 1, name="index")
        del self.subsongs[idx]
        if self._current_subsong >= len(self.subsongs):
            self._current_subsong = len(self.subsongs) - 1
        self._refresh_system_label()

    # ------------------------------------------------------------------
    # Timing, chip labels, MIDI, and timeline hooks
    # ------------------------------------------------------------------

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        sub = self.subsongs[subsong_idx]
        assert isinstance(sub, ArkosSubsong)
        n_orders = self._effective_n_orders(sub)

        def _rows_for(order_idx: int) -> int:
            if 0 <= order_idx < len(sub.positions):
                return sub.positions[order_idx].height
            return sub.n_rows

        def _row_events(order_idx: int, row: int) -> tuple[TimingEvent, ...]:
            if 0 <= order_idx < len(sub.positions):
                pat_idx = sub.positions[order_idx].pattern_index
                if 0 <= pat_idx < len(sub.patterns):
                    st_idx = sub.patterns[pat_idx].speed_track_index
                    st = sub.speed_tracks.get(st_idx)
                    if st is not None:
                        val = st.value_at(row)
                        if val is not None and val > 0:
                            return (TimingEvent(EventKind.SET_SPEED, arg=val),)
            return ()

        restart = min(sub.loop_start_position, n_orders - 1) if n_orders > 0 else 0
        return TimingSetup(
            n_orders=n_orders,
            n_rows_for_order=_rows_for,
            row_events=_row_events,
            tick_hz=sub.replay_frequency_hz,
            speeds=(sub.initial_speed,),
            start_order=0,
            restart_order=restart,
        )

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        sub = self.subsongs[subsong_idx]
        if not isinstance(sub, ArkosSubsong) or not sub.psgs:
            return self.system or "YM2149F"
        psg_idx = channel // 3
        if psg_idx >= len(sub.psgs):
            psg_idx = len(sub.psgs) - 1
        psg = sub.psgs[psg_idx]
        base = "YM2149F" if psg.psg_type == "ym" else "AY-3-8912"
        if len(sub.psgs) > 1:
            return f"{base} #{psg_idx + 1}"
        return base

    def _ascii_channel_headers(self, sub: Subsong, channels: Sequence[int]) -> list[str] | None:
        if not isinstance(sub, ArkosSubsong):
            return None
        letters = ("A", "B", "C")
        multi = len(sub.psgs) > 1
        out: list[str] = []
        for ch in channels:
            psg_num = (ch // 3) + 1
            letter = letters[ch % 3]
            out.append(f"P{psg_num}{letter}" if multi else letter)
        return out

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        porta = any(fx is not None and fx.code.upper().startswith(("G", "L")) for fx in cell.effects)
        return _CellNoteControls(tone_portamento=porta)

    def _extract_midi_velocity(
        self,
        ev: NoteEvent,
        subsong_idx: int,
        channel: int,
        default_velocity: int = 100,
    ) -> int:
        del subsong_idx, channel
        for fx in reversed(ev.effects):
            if fx is not None and fx.code.upper() == "V0" and fx.param is not None:
                vol = min(15, fx.param & 0x0F)
                return max(1, round(vol * 127 / 15)) if vol > 0 else 1
        if ev.instrument is not None and 0 < ev.instrument < len(self.instruments):
            inst = self.instruments[ev.instrument]
            if inst.instrument_type == "psg" and inst.cells:
                c0 = inst.cells[0]
                if c0.link in ("hardwareOnly", "softwareAndHardware", "softwareToHardware", "hardwareToSoftware"):
                    return 127
                vol = c0.volume
                return max(1, round(vol * 127 / 15)) if vol > 0 else 1
        return default_velocity

    def _extra_subsong_dict(self, subsong_idx: int, serializer: Any) -> dict[str, Any]:
        sub = self.subsongs[subsong_idx]
        if not isinstance(sub, ArkosSubsong):
            return {}
        return {
            "psgs": serializer.serialize_value(sub.psgs, field_name="psgs"),
            "loop_start_position": sub.loop_start_position,
            "end_position": sub.end_position,
            "digi_channel": sub.digi_channel,
            "highlight_spacing": sub.highlight_spacing,
            "secondary_highlight": sub.secondary_highlight,
            "positions": serializer.serialize_value(sub.positions, field_name="positions"),
            "patterns": serializer.serialize_value(sub.patterns, field_name="patterns"),
            "speed_tracks": {
                str(k): serializer.serialize_value(v, field_name="speed_track")
                for k, v in sorted(sub.speed_tracks.items())
            },
            "event_tracks": {
                str(k): serializer.serialize_value(v, field_name="event_track")
                for k, v in sorted(sub.event_tracks.items())
            },
        }

    # ------------------------------------------------------------------
    # I/O, copy, diff
    # ------------------------------------------------------------------

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        raw = self._read_source_bytes(source, filename=filename)
        load_aks_into(self, raw, max_decompressed_bytes=self._max_decompressed_bytes)

    def to_bytes(self, *, compressed: bool = False) -> bytes:
        """Serialize this song to canonical Arkos Tracker 3.0 XML bytes (or ZIP if ``compressed=True``)."""
        return dump_aks_bytes(self, compressed=compressed)

    def save(
        self,
        destination: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        compressed: bool = False,
    ) -> None:
        """Write this song to a path or binary stream (plain XML or ZIP-compressed ``.aks``)."""
        payload = self.to_bytes(compressed=compressed)
        if hasattr(destination, "write"):
            destination.write(payload)
            return
        with open(os.fspath(destination), "wb") as handle:
            handle.write(payload)

    def copy(self) -> ArkosSong:
        """Return a deep independent copy of this song."""
        return copy.deepcopy(self)
