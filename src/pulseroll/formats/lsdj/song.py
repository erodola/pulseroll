"""Little Sound DJ (LSDJ) Game Boy song model supporting ``.lsdsng`` projects and 128 KiB ``.sav`` banks."""

from __future__ import annotations

import math
import os
import struct
from collections.abc import Iterator, Sequence
from typing import Any, BinaryIO, Literal

from ... import _io
from ..._validation import parse_note, semitone_to_note, validate_int, validate_optional_int
from ...effects import Effect
from ...song import UNSET, Song
from ...timeline import NoteEvent, _CellNoteControls, _SimulatedStep
from ...timing import TimingSetup, _check_step_limit, _LoopTracker, _PlaybackOutcome
from ...types import _EMPTY_CELL, Cell, Subsong, Track
from ...views import CellView, PlaybackRowView, SongDifference
from .codec import (
    DEFAULT_LSDJ_FORMAT_VERSION,
    DEFAULT_LSDJ_TEMPO,
    LSDJ_MAX_SEMITONE,
    LSDJ_MIN_SEMITONE,
    LSDJProjectData,
    _validate_lsdj_name_str,
    build_lsdj_order_matrix,
    is_valid_sav,
    lsdj_bpm_to_tick_hz,
    make_empty_song_bytes,
    parse_lsdsng_bytes,
    parse_project_memory,
    parse_sav_bytes,
    serialize_lsdsng_bytes,
    serialize_project_memory,
    serialize_sav_bytes,
)
from .compression import (
    LSDJ_MAX_LSDSNG_BLOCKS,
    LSDJ_SAV_BLOCK_COUNT,
    LSDJ_SAV_MAX_PROJECTS,
    LSDJ_SAV_SIZE,
    compress_song_blocks,
)
from .effects import (
    LSDJ_COMMANDS_PRE_V8,
    LSDJ_COMMANDS_V8,
    LSDJ_GLOBAL_EFFECTS,
    decode_lsdj_effect,
    encode_lsdj_command_code,
)
from .instruments import (
    LSDJ_CHAIN_COUNT,
    LSDJ_CHAIN_LENGTH,
    LSDJ_CHANNEL_NAMES,
    LSDJ_INSTRUMENT_COUNT,
    LSDJ_PHRASE_COUNT,
    LSDJ_PHRASE_LENGTH,
    LSDJ_SONG_ROW_COUNT,
    LSDJ_TABLE_COUNT,
    LSDJ_WAVE_COUNT,
    LSDJBankInfo,
    LSDJChain,
    LSDJChainStep,
    LSDJInstrument,
    LSDJProjectSlot,
    LSDJSynth,
    LSDJTable,
    LSDJWave,
)

__all__ = ["LSDJSong"]

_VALID_CMDS_PRE_V8: frozenset[str] = frozenset(c for c in LSDJ_COMMANDS_PRE_V8 if c)
_VALID_CMDS_V8: frozenset[str] = frozenset(c for c in LSDJ_COMMANDS_V8 if c)
_STEP_KEY_STRUCT = struct.Struct("<" + "BHHBBbBH" * 4 + "H")


def _active_groove_ticks(groove: list[int]) -> tuple[int, ...]:
    ticks: list[int] = []
    for v in groove:
        if v <= 0:
            break
        ticks.append(v)
    return tuple(ticks) if ticks else (6,)


def _build_subsong_from_project(
    proj: LSDJProjectData,
) -> tuple[Subsong, list[list[tuple[int, int, int, int]]]]:
    matrix, ch_steps = build_lsdj_order_matrix(proj)
    groove_tuples = [_active_groove_ticks(g) for g in proj.grooves]
    init_speeds = list(groove_tuples[0]) if groove_tuples else [6]
    sub = Subsong(
        4,
        n_rows=LSDJ_PHRASE_LENGTH,
        orders=matrix,
        tracks=[proj.phrases] * 4,
        shared_track_pool=True,
        effect_columns=[1, 1, 1, 1],
        tick_hz=lsdj_bpm_to_tick_hz(proj.tempo),
        speeds=init_speeds,
        highlight_a=4,
        highlight_b=16,
        name=proj.name,
        channel_names=list(LSDJ_CHANNEL_NAMES),
        supports_transposes=True,
        restart_order=0,
        max_track_idx=LSDJ_PHRASE_COUNT - 1,
    )
    return sub, ch_steps


class LSDJSong(Song):
    """Little Sound DJ (LSDJ) Game Boy song (``.lsdsng``) or 128 KiB flashcart SRAM bank (``.sav``).

    Supports both single compressed ``.lsdsng`` projects (1 subsong) and multi-project
    128 KiB ``.sav`` Game Boy SRAM banks (working memory as ``subsongs[0]`` followed by
    up to 32 archived compressed projects as ``subsongs[1:]``).

    Preserves LSDJ's native Song -> Chain (16 phrases + transpose) -> Phrase (16 steps)
    hierarchy, 64 Pulse/Wave/Kit/Noise instruments, 16 wave-channel softsynths, 256 custom
    4-bit wavetables, 32 16-step macro tables, and 32 16-step grooves while exposing
    ``pulseroll``'s standard editing, timing, timeline, MIDI, export, and diff APIs across
    all 4 Game Boy DMG channels (``PU1``, ``PU2``, ``WAV``, ``NOI``).
    """

    FORMAT_NAME = "lsdj"
    FILE_EXTENSIONS = (".lsdsng", ".sav")
    MIN_SEMITONE = LSDJ_MIN_SEMITONE
    MAX_SEMITONE = LSDJ_MAX_SEMITONE
    ALLOWED_SPECIAL_NOTES = frozenset()
    MAX_INSTRUMENTS = LSDJ_INSTRUMENT_COUNT
    MIN_VOLUME = None
    MAX_VOLUME = None
    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    GLOBAL_EFFECT_CODES = LSDJ_GLOBAL_EFFECTS
    _EFFECT_DECODER = staticmethod(decode_lsdj_effect)
    IMMUTABLE_SHARED_TRACK_ZERO = False
    MAX_EFFECT_COLUMNS = 1
    _MIDI_PITCH_BEND_RESETS_ON_NOTE = True
    _DIFF_PROPERTIES = ("container_format", "active_project", "format_version", "tempo", "project_version")

    def __init__(
        self,
        *,
        name: str = "",
        tempo: int = DEFAULT_LSDJ_TEMPO,
        format_version: int = DEFAULT_LSDJ_FORMAT_VERSION,
        container_format: str = "lsdsng",
    ) -> None:
        _validate_lsdj_name_str(name, field_name="name")
        if container_format not in ("lsdsng", "sav"):
            raise ValueError(f"container_format must be 'lsdsng' or 'sav', got {container_format!r}.")
        bpm = validate_int(tempo, min_value=40, max_value=295, name="tempo")
        fmt_ver = validate_int(format_version, min_value=0, max_value=255, name="format_version")

        super().__init__()
        self.system = "Game Boy DMG"
        self.tracker = "Little Sound DJ"
        self.title = name
        self._container_format: str = container_format
        self._active_project: int | None = None
        self._sav_reserved_30: bytes = b"\x00" * 30
        self._coercing_subsong: int | None = None

        raw_empty = make_empty_song_bytes(fmt_ver)
        proj = parse_project_memory(raw_empty, name=name, project_version=0, slot=None)
        proj.tempo = bpm
        sub, ch_steps = _build_subsong_from_project(proj)

        self._projects: list[LSDJProjectData] = [proj]
        self._channel_steps: list[list[list[tuple[int, int, int, int]]]] = [ch_steps]
        self.subsongs = [sub]
        self.current_subsong = 0

    def _active_proj(self, subsong: int | None = None) -> tuple[int, LSDJProjectData]:
        idx, _ = self._resolve_subsong(subsong)
        return idx, self._projects[idx]

    @property
    def container_format(self) -> str:
        """Serialization container format: ``'lsdsng'`` (single project) or ``'sav'`` (128 KiB SRAM bank)."""
        return self._container_format

    @container_format.setter
    def container_format(self, value: str) -> None:
        if value not in ("lsdsng", "sav"):
            raise ValueError(f"container_format must be 'lsdsng' or 'sav', got {value!r}.")
        if value == "lsdsng" and len(self._projects) > 1:
            raise ValueError(
                "Cannot switch a multi-project .sav bank to 'lsdsng' directly; "
                "use get_project() or to_lsdsng_bytes(subsong=...) to extract a single project."
            )
        self._container_format = value

    @property
    def active_project(self) -> int | None:
        """Active project slot index (``0..31``) recorded in a ``.sav`` header, or ``None``."""
        return self._active_project

    @active_project.setter
    def active_project(self, value: int | None) -> None:
        self._active_project = validate_optional_int(
            value, min_value=0, max_value=LSDJ_SAV_MAX_PROJECTS - 1, name="active_project"
        )

    @property
    def format_version(self) -> int:
        """LSDJ binary song format version byte (at ``0x7FFF``) of the active subsong."""
        return self._projects[self.current_subsong].format_version

    @format_version.setter
    def format_version(self, value: int) -> None:
        self._projects[self.current_subsong].format_version = validate_int(
            value, min_value=0, max_value=255, name="format_version"
        )

    @property
    def tempo(self) -> int:
        """Initial song tempo in BPM (``40..295``) of the active subsong."""
        return self._projects[self.current_subsong].tempo

    @tempo.setter
    def tempo(self, value: int) -> None:
        bpm = validate_int(value, min_value=40, max_value=295, name="tempo")
        self._projects[self.current_subsong].tempo = bpm
        self.subsongs[self.current_subsong].tick_hz = lsdj_bpm_to_tick_hz(bpm)

    @property
    def project_name(self) -> str:
        """8-character LSDJ project name of the active subsong."""
        return self._projects[self.current_subsong].name

    @project_name.setter
    def project_name(self, value: str) -> None:
        _validate_lsdj_name_str(value, field_name="project_name")
        proj = self._projects[self.current_subsong]
        proj.name = value
        proj._raw_name = None
        self.subsongs[self.current_subsong].name = value
        if self._container_format == "lsdsng":
            self.title = value

    @property
    def project_version(self) -> int:
        """Save counter version byte (``0..255``) of the active project."""
        return self._projects[self.current_subsong].project_version

    @project_version.setter
    def project_version(self, value: int) -> None:
        self._projects[self.current_subsong].project_version = validate_int(
            value, min_value=0, max_value=255, name="project_version"
        )

    @property
    def transposition(self) -> int:
        """Global song transposition byte (``0..255``) of the active subsong."""
        return self._projects[self.current_subsong].transposition

    @transposition.setter
    def transposition(self, value: int) -> None:
        self._projects[self.current_subsong].transposition = validate_int(
            value, min_value=0, max_value=255, name="transposition"
        )

    @property
    def song_chains(self) -> list[list[int | None]]:
        """256 × 4 Song-screen chain grid of the active subsong."""
        return self._projects[self.current_subsong].song_chains

    @property
    def chains(self) -> list[LSDJChain]:
        """128 :class:`LSDJChain` definitions of the active subsong."""
        return self._projects[self.current_subsong].chains

    @property
    def instruments(self) -> list[LSDJInstrument]:
        """64 :class:`LSDJInstrument` definitions of the active subsong."""
        return self._projects[self.current_subsong].instruments

    @instruments.setter
    def instruments(self, value: list[LSDJInstrument]) -> None:
        if not hasattr(self, "_projects"):
            return
        if not isinstance(value, list):
            raise TypeError(f"Expected list[LSDJInstrument] for instruments, got {type(value).__name__}.")
        if len(value) != LSDJ_INSTRUMENT_COUNT:
            raise ValueError(f"LSDJ instruments must contain exactly {LSDJ_INSTRUMENT_COUNT} entries, got {len(value)}.")
        for i, item in enumerate(value):
            if not isinstance(item, LSDJInstrument):
                raise TypeError(f"Expected LSDJInstrument at instruments[{i}], got {type(item).__name__}.")
        self._projects[self.current_subsong].instruments = value

    @property
    def synths(self) -> list[LSDJSynth]:
        """16 :class:`LSDJSynth` softsynth patches of the active subsong."""
        return self._projects[self.current_subsong].synths

    @property
    def wavetables(self) -> list[LSDJWave]:
        """256 custom 4-bit :class:`LSDJWave` wavetables of the active subsong."""
        return self._projects[self.current_subsong].wavetables

    @wavetables.setter
    def wavetables(self, value: list[LSDJWave]) -> None:
        if not hasattr(self, "_projects"):
            return
        if not isinstance(value, list):
            raise TypeError(f"Expected list[LSDJWave] for wavetables, got {type(value).__name__}.")
        if len(value) != LSDJ_WAVE_COUNT:
            raise ValueError(f"LSDJ wavetables must contain exactly {LSDJ_WAVE_COUNT} entries, got {len(value)}.")
        for i, item in enumerate(value):
            if not isinstance(item, LSDJWave):
                raise TypeError(f"Expected LSDJWave at wavetables[{i}], got {type(item).__name__}.")
        self._projects[self.current_subsong].wavetables = value

    @property
    def tables(self) -> list[LSDJTable]:
        """32 16-step :class:`LSDJTable` macro tables of the active subsong."""
        return self._projects[self.current_subsong].tables

    @property
    def grooves(self) -> list[list[int]]:
        """32 16-step groove tick tables of the active subsong."""
        return self._projects[self.current_subsong].grooves

    def add_subsong(self, name: str = "") -> int:
        """Append a new archived LSDJ project to this ``.sav`` bank and return its subsong index."""
        _validate_lsdj_name_str(name, field_name="name")
        base_proj = self._projects[self.current_subsong]
        used_slots = {p.slot for p in self._projects[1:] if p.slot is not None}
        free_slot = next((s for s in range(LSDJ_SAV_MAX_PROJECTS) if s not in used_slots), None)
        if free_slot is None:
            raise ValueError(f"LSDJ .sav bank already contains the maximum {LSDJ_SAV_MAX_PROJECTS} archived projects.")
        if self._container_format != "sav":
            self._container_format = "sav"
        raw_empty = make_empty_song_bytes(base_proj.format_version)
        new_proj = parse_project_memory(raw_empty, name=name, project_version=0, slot=free_slot)
        new_proj.tempo = base_proj.tempo
        new_sub, new_steps = _build_subsong_from_project(new_proj)

        insert_at = len(self._projects)
        for idx in range(1, len(self._projects)):
            existing_slot = self._projects[idx].slot
            if existing_slot is not None and existing_slot > free_slot:
                insert_at = idx
                break
        self._projects.insert(insert_at, new_proj)
        self.subsongs.insert(insert_at, new_sub)
        self._channel_steps.insert(insert_at, new_steps)
        if self.current_subsong >= insert_at:
            self.current_subsong += 1
        return insert_at

    def remove_subsong(self, idx: int) -> None:
        """Remove subsong ``idx`` while keeping ``.sav`` projects and subsong arrays synchronized.

        Note: When removing working RAM (``idx == 0``), the first archived project is promoted
        into working RAM and ``active_project`` is cleared to ``None`` (working RAM without a
        matching archived slot carries no wire project name in ``.sav``).
        """
        if len(self._projects) <= 1:
            raise ValueError("Cannot remove the last remaining subsong.")
        target = validate_int(idx, min_value=0, max_value=len(self._projects) - 1, name="subsong")
        self._projects.pop(target)
        self.subsongs.pop(target)
        self._channel_steps.pop(target)
        if target == 0:
            # Promote the first remaining archived project into working RAM (slot=None)
            # and always clear active_project so a different surviving slot's name never overwrites it.
            self._projects[0].slot = None
            self.title = self._projects[0].name
            self._active_project = None
        elif self._active_project is not None and not any(
            p.slot == self._active_project for p in self._projects[1:]
        ):
            self._active_project = None
        if target < self._current_subsong:
            self._current_subsong -= 1
        if self._current_subsong >= len(self.subsongs):
            self._current_subsong = len(self.subsongs) - 1

    def _first_song_chain_row(self, proj: LSDJProjectData) -> int:
        for r, row in enumerate(proj.song_chains):
            if any(v is not None for v in row):
                return r
        return 0

    def _ensure_channel_order0(self, subsong_idx: int, channel: int) -> None:
        """Auto-allocate a chain and phrase on an empty channel at order 0 so generic edits persist."""
        if self._channel_steps[subsong_idx][channel]:
            return
        proj = self._projects[subsong_idx]
        start_row = self._first_song_chain_row(proj)
        c_id = channel
        if proj.chains[c_id].allocated:
            for cand in range(LSDJ_CHAIN_COUNT):
                if not proj.chains[cand].allocated:
                    c_id = cand
                    break
        ph = channel
        if proj.phrase_allocated[ph]:
            for cand in range(LSDJ_PHRASE_COUNT):
                if not proj.phrase_allocated[cand]:
                    ph = cand
                    break
        proj.song_chains[start_row][channel] = c_id
        proj.chains[c_id].allocated = True
        proj.chains[c_id].steps[0].phrase = ph
        if ph not in proj.phrases:
            proj.phrases[ph] = Track(LSDJ_PHRASE_LENGTH)
        proj.phrase_allocated[ph] = True
        self.sync_orders(subsong=subsong_idx)

    def get_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        subsong: int | None = None,
    ) -> CellView:
        idx, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=3, name="channel")
        if not isinstance(order_idx, bool) and order_idx == 0 and not self._channel_steps[idx][ch]:
            r = validate_int(row, min_value=0, max_value=LSDJ_PHRASE_LENGTH - 1, name="row")
            return CellView(0, r, ch, 0, "", None, None, ())
        return super().get_cell(order_idx, row, ch, subsong=idx)

    def get_cell_raw(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        subsong: int | None = None,
    ) -> Cell:
        idx, _ = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=3, name="channel")
        if not isinstance(order_idx, bool) and order_idx == 0 and not self._channel_steps[idx][ch]:
            self._ensure_channel_order0(idx, ch)
        return super().get_cell_raw(order_idx, row, ch, subsong=idx)

    def set_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        note: str | Any = UNSET,
        instrument: int | None | Any = UNSET,
        volume: int | None | Any = UNSET,
        effects: Sequence[Effect | str | None] | Any = UNSET,
        subsong: int | None = None,
    ) -> None:
        idx, _ = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=3, name="channel")
        if not isinstance(order_idx, bool) and order_idx == 0 and not self._channel_steps[idx][ch]:
            self._ensure_channel_order0(idx, ch)
        prev = self._coercing_subsong
        self._coercing_subsong = idx
        try:
            super().set_cell(
                order_idx,
                row,
                ch,
                note=note,
                instrument=instrument,
                volume=volume,
                effects=effects,
                subsong=idx,
            )
        finally:
            self._coercing_subsong = prev

    def set_note(
        self,
        order_idx: int,
        row: int,
        channel: int,
        note: str = "",
        *,
        instrument: int | None | Any = UNSET,
        volume: int | None | Any = UNSET,
        effect: Effect | str | None | Any = UNSET,
        column: int = 0,
        effect_column: int | None = None,
        if_occupied: Literal["replace", "overwrite", "free_column", "free_channel", "raise", "error"] = "replace",
        subsong: int | None = None,
    ) -> None:
        idx, _ = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=3, name="channel")
        if not isinstance(order_idx, bool) and order_idx == 0 and not self._channel_steps[idx][ch]:
            self._ensure_channel_order0(idx, ch)
        prev = self._coercing_subsong
        self._coercing_subsong = idx
        try:
            super().set_note(
                order_idx,
                row,
                ch,
                note=note,
                instrument=instrument,
                volume=volume,
                effect=effect,
                column=column,
                effect_column=effect_column,
                if_occupied=if_occupied,
                subsong=idx,
            )
        finally:
            self._coercing_subsong = prev

    def set_effect(
        self,
        order_idx: int,
        row: int,
        channel: int,
        effect: Effect | str | None,
        *,
        column: int = 0,
        if_occupied: Literal["replace", "free_column", "free_channel", "raise"] = "replace",
        subsong: int | None = None,
    ) -> tuple[int, int]:
        idx, _ = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=3, name="channel")
        if not isinstance(order_idx, bool) and order_idx == 0 and not self._channel_steps[idx][ch]:
            self._ensure_channel_order0(idx, ch)
        prev = self._coercing_subsong
        self._coercing_subsong = idx
        try:
            return super().set_effect(
                order_idx,
                row,
                ch,
                effect,
                column=column,
                if_occupied=if_occupied,
                subsong=idx,
            )
        finally:
            self._coercing_subsong = prev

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
        idx, proj = self._active_proj(dst_subsong)
        prev = self._coercing_subsong
        self._coercing_subsong = idx
        try:
            super().copy_track_from(
                other,
                src_channel,
                src_track_idx,
                dst_channel,
                dst_track_idx,
                src_subsong=src_subsong,
                dst_subsong=idx,
            )
        finally:
            self._coercing_subsong = prev
        if 0 <= dst_track_idx < LSDJ_PHRASE_COUNT:
            proj.phrase_allocated[dst_track_idx] = True

    def remove_unused_tracks(self, *, subsong: int | None = None) -> dict[tuple[int | None, int], int]:
        """Remove phrases not referenced by active Song-screen chains, compact indices, and update chains."""
        idx, proj = self._active_proj(subsong)
        active_chains: set[int] = set()
        for row in proj.song_chains:
            for cid in row:
                if cid is not None and 0 <= cid < LSDJ_CHAIN_COUNT:
                    active_chains.add(cid)

        used_phrases: set[int] = set()
        for cid in active_chains:
            for st in proj.chains[cid].active_steps():
                if st.phrase is not None:
                    used_phrases.add(st.phrase)

        ordered = sorted(used_phrases)
        remap = {old: new for new, old in enumerate(ordered)}
        new_phrases: dict[int, Track] = {}
        mapping: dict[tuple[int | None, int], int] = {}
        for old, new in remap.items():
            if old in proj.phrases:
                new_phrases[new] = proj.phrases[old]
            mapping[(None, old)] = new

        proj.phrases.clear()
        proj.phrases.update(new_phrases)
        proj.phrase_allocated = [i in new_phrases for i in range(LSDJ_PHRASE_COUNT)]

        for cid, chain in enumerate(proj.chains):
            if cid in active_chains:
                for st in chain.steps:
                    if st.phrase is not None:
                        st.phrase = remap.get(st.phrase)
            else:
                for st in chain.steps:
                    st.phrase = None
                    st.transpose = 0
                chain.allocated = False

        self.sync_orders(subsong=idx)
        return mapping

    def remove_unused_instruments(self) -> dict[int, int]:
        """Compact used instruments in the active LSDJ subsong while preserving the fixed 64-slot bank."""
        idx = self.current_subsong
        proj = self._projects[idx]
        used = set(self.get_used_instruments(scope="order", order="sorted", subsong=idx))
        n_inst = min(LSDJ_INSTRUMENT_COUNT, len(proj.instruments))
        kept = [i for i in range(n_inst) if i in used]
        remap = {old: new for new, old in enumerate(kept)}

        new_insts = [proj.instruments[i] for i in kept]
        while len(new_insts) < LSDJ_INSTRUMENT_COUNT:
            new_insts.append(LSDJInstrument(allocated=False))
        proj.instruments = new_insts

        old_raw = proj._raw_instrument_names
        new_raw = [old_raw[i] if i < len(old_raw) else b"" for i in kept]
        while len(new_raw) < LSDJ_INSTRUMENT_COUNT:
            new_raw.append(b"")
        proj._raw_instrument_names = new_raw

        for tr in proj.phrases.values():
            for r, cell in list(tr.iter_nonempty()):
                if cell.instrument is not None:
                    new_ins = remap.get(cell.instrument)
                    if new_ins != cell.instrument:
                        updated = cell.copy()
                        updated.instrument = new_ins
                        tr.set_cell(r, updated)
        return remap

    def _is_transposable_cell(
        self,
        subsong_idx: int,
        channel: int,
        cell: Cell | CellView,
        running_inst: int | None,
    ) -> bool:
        # CH3 (NOI) is already excluded by _default_transpose_channels(); reaching here
        # with channel == 3 means the caller explicitly passed channels=[..., 3].
        if channel == 3:
            return True
        inst_idx = cell.instrument if cell.instrument is not None else running_inst
        if inst_idx is not None and 0 <= inst_idx < LSDJ_INSTRUMENT_COUNT:
            proj = self._projects[subsong_idx]
            if inst_idx < len(proj.instruments) and proj.instruments[inst_idx].instrument_type in ("kit", "noise"):
                return False
        return True

    def _clone_shared_track(
        self,
        subsong_idx: int,
        old_tid: int,
        target_refs: Sequence[tuple[int, int]],
    ) -> Track | None:
        proj = self._projects[subsong_idx]
        src = proj.phrases.get(old_tid)
        if src is None:
            return None
        new_pid = next((pid for pid in range(LSDJ_PHRASE_COUNT) if pid not in proj.phrases), None)
        if new_pid is None:
            return None

        # Reconstruct song_chains row index corresponding to each entry of _channel_steps[subsong_idx][ch]
        # (build_lsdj_order_matrix stores 4-tuples (phrase_idx, transpose, chain_idx, chain_step_idx)).
        start_row = 0
        if all(proj.song_chains[0][ch] is None for ch in range(4)):
            for r in range(1, LSDJ_SONG_ROW_COUNT):
                if any(proj.song_chains[r][ch] is not None for ch in range(4)):
                    start_row = r
                    break
        step_song_rows: list[list[int]] = [[], [], [], []]
        for ch in range(4):
            for r in range(start_row, LSDJ_SONG_ROW_COUNT):
                c_id = proj.song_chains[r][ch]
                if c_id is None:
                    break
                for c_step in proj.chains[c_id].steps:
                    if c_step.phrase is None:
                        break
                    step_song_rows[ch].append(r)

        target_set = set(target_refs)
        ch_steps = self._channel_steps[subsong_idx]
        loc_steps: dict[tuple[int, int, int], set[int]] = {}  # (song_row, ch, cid) -> {step_idx}
        targeted_cids: set[int] = set()
        for ch in range(4):
            rows_for_ch = step_song_rows[ch]
            for o, (pid, _tr, cid, step_idx) in enumerate(ch_steps[ch]):
                if pid != old_tid or (o, ch) not in target_set:
                    continue
                if o >= len(rows_for_ch):
                    continue
                targeted_cids.add(cid)
                loc_steps.setdefault((rows_for_ch[o], ch, cid), set()).add(step_idx)
        if not targeted_cids:
            return None

        # Group every song_chains occurrence of each targeted chain by its exact targeted step mask.
        # If all occurrences share one non-empty mask, mutate in place; otherwise preserve untouched
        # occurrences on the original chain ID and clone once per distinct (old_cid, step_mask).
        occ_by_cid_mask: dict[tuple[int, frozenset[int]], list[tuple[int, int]]] = {}
        has_untouched: set[int] = set()
        for r in range(LSDJ_SONG_ROW_COUNT):
            for ch in range(4):
                c_id = proj.song_chains[r][ch]
                if c_id is None or c_id not in targeted_cids:
                    continue
                mask = frozenset(loc_steps.get((r, ch, c_id), ()))
                if not mask:
                    has_untouched.add(c_id)
                else:
                    occ_by_cid_mask.setdefault((c_id, mask), []).append((r, ch))

        # Determine which (old_cid, mask) variants need fresh cloned chain IDs.
        free_cids = [
            cid
            for cid, chain in enumerate(proj.chains)
            if not chain.allocated and all(st.phrase is None for st in chain.steps)
        ]
        variant_targets: dict[tuple[int, frozenset[int]], int] = {}
        clones_needed: list[tuple[int, frozenset[int]]] = []
        for old_cid in sorted(targeted_cids):
            masks = sorted(
                (m for (c, m) in occ_by_cid_mask if c == old_cid),
                key=lambda s: tuple(sorted(s)),
            )
            if old_cid in has_untouched:
                clones_needed.extend((old_cid, m) for m in masks)
            else:
                # First distinct mask can reuse old_cid in place; remaining distinct masks clone.
                variant_targets[(old_cid, masks[0])] = old_cid
                clones_needed.extend((old_cid, m) for m in masks[1:])

        if len(free_cids) < len(clones_needed):
            return None
        for key, new_cid in zip(clones_needed, free_cids):
            variant_targets[key] = new_cid

        cloned = src.copy()
        proj.phrases[new_pid] = cloned
        proj.phrase_allocated[new_pid] = True
        orig_chains = {cid: proj.chains[cid].copy() for cid in targeted_cids}
        for (old_cid, mask), eff_cid in variant_targets.items():
            if eff_cid != old_cid:
                proj.chains[eff_cid] = orig_chains[old_cid].copy()
                proj.chains[eff_cid].allocated = True
                for song_row, ch in occ_by_cid_mask[(old_cid, mask)]:
                    proj.song_chains[song_row][ch] = eff_cid
            for s_idx in mask:
                st = proj.chains[eff_cid].steps[s_idx]
                if st.phrase == old_tid:
                    st.phrase = new_pid
        self.sync_orders(subsong=subsong_idx)
        return cloned

    def sync_orders(self, *, subsong: int | None = None) -> None:
        """Rebuild ``subsong.orders``, timing metadata, and groove table from ``song_chains``/``chains``."""
        idx, proj = self._active_proj(subsong)
        sub = self.subsongs[idx]
        matrix, ch_steps = build_lsdj_order_matrix(proj)
        sub.orders = matrix
        sub.tracks = [proj.phrases] * 4
        sub.tick_hz = lsdj_bpm_to_tick_hz(proj.tempo)
        groove_tuples = [_active_groove_ticks(g) for g in proj.grooves]
        sub.speeds = list(groove_tuples[0]) if groove_tuples else [6]
        sub.name = proj.name
        self._channel_steps[idx] = ch_steps

    def set_order(
        self,
        order_idx: int,
        channel: int,
        track_idx: int,
        *,
        subsong: int | None = None,
    ) -> None:
        """Assign phrase ``track_idx`` at flattened order ``order_idx`` on ``channel`` and update the backing chain."""
        idx, proj = self._active_proj(subsong)
        sub = self.subsongs[idx]
        ch = validate_int(channel, min_value=0, max_value=3, name="channel")
        ph = validate_int(track_idx, min_value=0, max_value=LSDJ_PHRASE_COUNT - 1, name="track_idx")
        o_idx = validate_int(order_idx, min_value=0, max_value=sub.n_orders - 1, name="order_idx")

        ch_steps = self._channel_steps[idx][ch]
        if not ch_steps:
            # Allocate a default chain on the song's first active row for this channel so edits persist on save.
            start_row = self._first_song_chain_row(proj)
            c_id = ch
            if proj.chains[c_id].allocated:
                for cand in range(LSDJ_CHAIN_COUNT):
                    if not proj.chains[cand].allocated:
                        c_id = cand
                        break
            proj.song_chains[start_row][ch] = c_id
            proj.chains[c_id].allocated = True
            proj.chains[c_id].steps[0].phrase = ph
        else:
            _, _, c_id, s_idx = ch_steps[o_idx % len(ch_steps)]
            proj.chains[c_id].steps[s_idx].phrase = ph
            proj.chains[c_id].allocated = True

        if ph not in proj.phrases:
            proj.phrases[ph] = Track(LSDJ_PHRASE_LENGTH)
        proj.phrase_allocated[ph] = True
        self.sync_orders(subsong=idx)

    def set_transpose(
        self,
        order_idx: int,
        channel: int,
        transpose: int,
        *,
        subsong: int | None = None,
    ) -> None:
        """Set chain-step semitone transposition (``-128..127``) at ``(order_idx, channel)``."""
        idx, proj = self._active_proj(subsong)
        sub = self.subsongs[idx]
        ch = validate_int(channel, min_value=0, max_value=3, name="channel")
        o_idx = validate_int(order_idx, min_value=0, max_value=sub.n_orders - 1, name="order_idx")
        tr = validate_int(transpose, min_value=-128, max_value=127, name="transpose")

        ch_steps = self._channel_steps[idx][ch]
        if not ch_steps:
            raise ValueError(f"Channel {ch} has no active chain step at order {o_idx}; assign a chain first.")
        _, _, c_id, s_idx = ch_steps[o_idx % len(ch_steps)]
        proj.chains[c_id].steps[s_idx].transpose = tr
        self.sync_orders(subsong=idx)

    def set_song_chain(
        self,
        song_row: int,
        channel: int,
        chain_idx: int | None,
        *,
        subsong: int | None = None,
    ) -> None:
        """Assign or clear a chain (``0..127`` or ``None``) on the native 256 × 4 Song screen and sync orders."""
        idx, proj = self._active_proj(subsong)
        r = validate_int(song_row, min_value=0, max_value=LSDJ_SONG_ROW_COUNT - 1, name="song_row")
        ch = validate_int(channel, min_value=0, max_value=3, name="channel")
        c_id = validate_optional_int(chain_idx, min_value=0, max_value=LSDJ_CHAIN_COUNT - 1, name="chain_idx")
        proj.song_chains[r][ch] = c_id
        if c_id is not None:
            proj.chains[c_id].allocated = True
        self.sync_orders(subsong=idx)

    def set_chain_step(
        self,
        chain_idx: int,
        step_idx: int,
        phrase_idx: int | None,
        *,
        transpose: int = 0,
        subsong: int | None = None,
    ) -> None:
        """Set a phrase (``0..254`` or ``None``) and signed transpose on ``chain_idx`` and sync orders."""
        idx, proj = self._active_proj(subsong)
        c_id = validate_int(chain_idx, min_value=0, max_value=LSDJ_CHAIN_COUNT - 1, name="chain_idx")
        s_id = validate_int(step_idx, min_value=0, max_value=LSDJ_CHAIN_LENGTH - 1, name="step_idx")
        ph = validate_optional_int(phrase_idx, min_value=0, max_value=LSDJ_PHRASE_COUNT - 1, name="phrase_idx")
        tr = validate_int(transpose, min_value=-128, max_value=127, name="transpose")

        proj.chains[c_id].steps[s_id] = LSDJChainStep(phrase=ph, transpose=tr)
        if ph is not None:
            proj.chains[c_id].allocated = True
            if ph not in proj.phrases:
                proj.phrases[ph] = Track(LSDJ_PHRASE_LENGTH)
            proj.phrase_allocated[ph] = True
        self.sync_orders(subsong=idx)

    # --- Flashcart .sav bank inspection & management ---

    def bank_info(self) -> LSDJBankInfo:
        """Return Game Boy SRAM flashcart block usage and project-slot diagnostics.

        For ``.sav`` banks, reports live compressed block counts across all archived
        project slots (``0..31``) and remaining free blocks out of the 191-block SRAM
        filesystem capacity. For single ``.lsdsng`` songs, reports the compressed block
        count of the single project against the 191-block SRAM capacity.
        """
        slots: list[LSDJProjectSlot] = []
        used = 0
        if self._container_format == "sav":
            cur_block = 1
            for sub_i, proj in enumerate(self._projects[1:], start=1):
                slot_id = 0 if proj.slot is None else proj.slot
                mem = serialize_project_memory(proj)
                blocks = compress_song_blocks(mem, start_block=1, max_blocks=LSDJ_MAX_LSDSNG_BLOCKS)
                b_ids = tuple(range(cur_block, cur_block + len(blocks)))
                cur_block += len(blocks)
                used += len(blocks)
                slots.append(
                    LSDJProjectSlot(
                        slot=slot_id,
                        name=proj.name,
                        version=proj.project_version,
                        block_count=len(blocks),
                        blocks=b_ids,
                        format_version=proj.format_version,
                        subsong_index=sub_i,
                    )
                )
        else:
            proj = self._projects[0]
            mem = serialize_project_memory(proj)
            blocks = compress_song_blocks(mem, start_block=1, max_blocks=LSDJ_MAX_LSDSNG_BLOCKS)
            used = len(blocks)
            slots.append(
                LSDJProjectSlot(
                    slot=0,
                    name=proj.name,
                    version=proj.project_version,
                    block_count=len(blocks),
                    blocks=tuple(range(1, len(blocks) + 1)),
                    format_version=proj.format_version,
                    subsong_index=0,
                )
            )
        return LSDJBankInfo(
            total_blocks=LSDJ_SAV_BLOCK_COUNT,
            used_blocks=used,
            free_blocks=LSDJ_SAV_BLOCK_COUNT - used,
            active_project=self._active_project,
            projects=tuple(slots),
        )

    def get_subsong_as_lsdsng(self, subsong: int | None = None) -> LSDJSong:
        """Extract any subsong (working memory or archived ``.sav`` project) as a standalone ``.lsdsng`` song."""
        _, proj = self._active_proj(subsong)
        clone_proj = proj.copy()
        clone_proj.slot = None
        out = LSDJSong.__new__(LSDJSong)
        Song.__init__(out)
        out.system = "Game Boy DMG"
        out.tracker = "Little Sound DJ"
        out.title = clone_proj.name
        out._container_format = "lsdsng"
        out._active_project = None
        out._sav_reserved_30 = b"\x00" * 30
        out._coercing_subsong = None
        sub, ch_steps = _build_subsong_from_project(clone_proj)
        out._projects = [clone_proj]
        out._channel_steps = [ch_steps]
        out.subsongs = [sub]
        out.current_subsong = 0
        return out

    def get_project(self, slot: int) -> LSDJSong:
        """Extract archived ``.sav`` project ``slot`` (``0..31``) as a standalone ``.lsdsng`` :class:`LSDJSong`."""
        s_id = validate_int(slot, min_value=0, max_value=LSDJ_SAV_MAX_PROJECTS - 1, name="slot")
        if self._container_format != "sav":
            raise ValueError("get_project(slot) is only available on .sav flashcart bank instances.")
        for idx in range(1, len(self._projects)):
            if self._projects[idx].slot == s_id:
                return self.get_subsong_as_lsdsng(idx)
        raise KeyError(f"No archived LSDJ project found in .sav slot {s_id}.")

    def import_project(
        self,
        slot: int,
        source: LSDJSong,
        *,
        name: str | None = None,
        version: int | None = None,
        subsong: int | None = None,
    ) -> int:
        """Insert or replace an archived project in ``.sav`` slot ``0..31``, returning its subsong index."""
        s_id = validate_int(slot, min_value=0, max_value=LSDJ_SAV_MAX_PROJECTS - 1, name="slot")
        if not isinstance(source, LSDJSong):
            raise TypeError(f"Expected LSDJSong for source, got {type(source).__name__}.")
        if self._container_format != "sav":
            self._container_format = "sav"

        _, src_proj = source._active_proj(subsong)
        new_proj = src_proj.copy()
        new_proj.slot = s_id
        if name is not None:
            _validate_lsdj_name_str(name, field_name="name")
            new_proj.name = name
            new_proj._raw_name = None
        if version is not None:
            new_proj.project_version = validate_int(version, min_value=0, max_value=255, name="version")

        new_sub, new_steps = _build_subsong_from_project(new_proj)

        # Replace existing slot if present, otherwise insert sorted by slot index
        for idx in range(1, len(self._projects)):
            if self._projects[idx].slot == s_id:
                self._projects[idx] = new_proj
                self.subsongs[idx] = new_sub
                self._channel_steps[idx] = new_steps
                return idx

        insert_at = len(self._projects)
        for idx in range(1, len(self._projects)):
            existing_slot = self._projects[idx].slot
            if existing_slot is not None and existing_slot > s_id:
                insert_at = idx
                break
        self._projects.insert(insert_at, new_proj)
        self.subsongs.insert(insert_at, new_sub)
        self._channel_steps.insert(insert_at, new_steps)
        if self.current_subsong >= insert_at:
            self.current_subsong += 1
        return insert_at

    def remove_project(self, slot: int) -> None:
        """Remove an archived project from ``.sav`` slot ``0..31``."""
        s_id = validate_int(slot, min_value=0, max_value=LSDJ_SAV_MAX_PROJECTS - 1, name="slot")
        if self._container_format != "sav":
            raise ValueError("remove_project(slot) is only available on .sav flashcart bank instances.")
        for idx in range(1, len(self._projects)):
            if self._projects[idx].slot == s_id:
                del self._projects[idx]
                del self.subsongs[idx]
                del self._channel_steps[idx]
                if self._active_project == s_id:
                    self._active_project = None
                if self.current_subsong == idx:
                    self.current_subsong = 0
                elif self.current_subsong > idx:
                    self.current_subsong -= 1
                return
        raise KeyError(f"No archived LSDJ project found in .sav slot {s_id}.")

    def load_project_to_working_memory(self, slot: int) -> None:
        """Load archived ``.sav`` project ``slot`` (``0..31``) into working memory (``subsongs[0]``) and mark it active."""
        s_id = validate_int(slot, min_value=0, max_value=LSDJ_SAV_MAX_PROJECTS - 1, name="slot")
        if self._container_format != "sav":
            raise ValueError("load_project_to_working_memory(slot) is only available on .sav flashcart bank instances.")
        for idx in range(1, len(self._projects)):
            if self._projects[idx].slot == s_id:
                working = self._projects[idx].copy()
                working.slot = None
                sub, ch_steps = _build_subsong_from_project(working)
                self._projects[0] = working
                self.subsongs[0] = sub
                self._channel_steps[0] = ch_steps
                self._active_project = s_id
                self.title = working.name
                return
        raise KeyError(f"No archived LSDJ project found in .sav slot {s_id}.")

    def set_working_song(
        self,
        source: LSDJSong,
        *,
        subsong: int | None = None,
        active_project: int | None = None,
    ) -> None:
        """Replace working memory (``subsongs[0]``) with a copy of ``source`` (optionally updating ``active_project``)."""
        if not isinstance(source, LSDJSong):
            raise TypeError(f"Expected LSDJSong for source, got {type(source).__name__}.")
        _, src_proj = source._active_proj(subsong)
        working = src_proj.copy()
        working.slot = None
        if active_project is not None:
            self.active_project = active_project
        if self._container_format == "sav" and self._active_project is None:
            # In .sav banks with active_project=None, working memory carries no on-wire title
            # or version byte and reloads with name="" and project_version=0.
            working.name = ""
            working.project_version = 0
        sub, ch_steps = _build_subsong_from_project(working)
        self._projects[0] = working
        self.subsongs[0] = sub
        self._channel_steps[0] = ch_steps
        self.title = working.name

    # --- Standalone Instrument / Table / Wavetable Transfer Helpers ---

    def export_instrument(self, index: int, *, subsong: int | None = None) -> bytes:
        """Export LSDJ instrument ``index`` (``0..63``) as portable standalone binary bytes."""
        _, proj = self._active_proj(subsong)
        i_idx = validate_int(index, min_value=0, max_value=LSDJ_INSTRUMENT_COUNT - 1, name="index")
        return proj.instruments[i_idx].to_bytes(format_version=proj.format_version)

    def import_instrument(
        self,
        index: int,
        data: bytes | bytearray | memoryview,
        *,
        subsong: int | None = None,
    ) -> LSDJInstrument:
        """Import standalone LSDJ instrument patch bytes into slot ``index`` (``0..63``)."""
        _, proj = self._active_proj(subsong)
        i_idx = validate_int(index, min_value=0, max_value=LSDJ_INSTRUMENT_COUNT - 1, name="index")
        inst = LSDJInstrument.from_bytes(data)
        proj.instruments[i_idx] = inst
        if i_idx < len(proj._raw_instrument_names):
            proj._raw_instrument_names[i_idx] = b""
        return inst

    def export_table(self, index: int, *, subsong: int | None = None) -> bytes:
        """Export LSDJ macro table ``index`` (``0..31``) as portable standalone binary bytes."""
        _, proj = self._active_proj(subsong)
        t_idx = validate_int(index, min_value=0, max_value=LSDJ_TABLE_COUNT - 1, name="index")
        return proj.tables[t_idx].to_bytes(format_version=proj.format_version)

    def import_table(
        self,
        index: int,
        data: bytes | bytearray | memoryview,
        *,
        subsong: int | None = None,
    ) -> LSDJTable:
        """Import standalone LSDJ table patch bytes into slot ``index`` (``0..31``)."""
        _, proj = self._active_proj(subsong)
        t_idx = validate_int(index, min_value=0, max_value=LSDJ_TABLE_COUNT - 1, name="index")
        tbl = LSDJTable.from_bytes(data)
        proj.tables[t_idx] = tbl
        return tbl

    def export_wavetable(self, index: int, *, subsong: int | None = None) -> bytes:
        """Export custom 4-bit wavetable ``index`` (``0..255``) as portable standalone binary bytes."""
        _, proj = self._active_proj(subsong)
        w_idx = validate_int(index, min_value=0, max_value=LSDJ_WAVE_COUNT - 1, name="index")
        return proj.wavetables[w_idx].to_bytes()

    def import_wavetable(
        self,
        index: int,
        data: bytes | bytearray | memoryview,
        *,
        subsong: int | None = None,
    ) -> LSDJWave:
        """Import standalone LSDJ wavetable patch (or raw 16-byte wave RAM) into slot ``index`` (``0..255``)."""
        _, proj = self._active_proj(subsong)
        w_idx = validate_int(index, min_value=0, max_value=LSDJ_WAVE_COUNT - 1, name="index")
        wave = LSDJWave.from_bytes(data)
        proj.wavetables[w_idx] = wave
        proj.synths[w_idx // 16].wave_overwritten = True
        return wave

    # --- Container Serialization Helpers ---

    def to_lsdsng_bytes(self, *, subsong: int | None = None) -> bytes:
        """Serialize one subsong (default: active subsong) as a standalone compressed ``.lsdsng`` file."""
        _, proj = self._active_proj(subsong)
        return serialize_lsdsng_bytes(proj)

    def to_sav_bytes(self) -> bytes:
        """Serialize this song/bank as a 128 KiB Game Boy SRAM ``.sav`` file."""
        if self._container_format == "sav":
            working = self._projects[0]
            archived = self._projects[1:]
            return serialize_sav_bytes(
                working,
                archived,
                active_project=self._active_project,
                reserved_30=self._sav_reserved_30,
            )
        # Packing a single .lsdsng into a fresh .sav: put it in working memory and slot 0
        working = self._projects[0]
        slot0 = working.copy()
        slot0.slot = 0
        return serialize_sav_bytes(
            working,
            [slot0],
            active_project=0,
            reserved_30=self._sav_reserved_30,
        )

    def to_bytes(self) -> bytes:
        """Serialize this LSDJ song or ``.sav`` bank to raw binary bytes."""
        if self._container_format == "sav":
            return self.to_sav_bytes()
        return self.to_lsdsng_bytes(subsong=0)

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
    ) -> None:
        """Load an LSDJ ``.lsdsng`` project or 128 KiB ``.sav`` flashcart bank into this instance."""
        eff_name = _io.detection_name(source, filename)
        data = self._read_source_bytes(source, filename=filename)
        self._coercing_subsong = None
        is_sav_candidate = (
            is_valid_sav(data)
            or eff_name.lower().endswith(".sav")
            or len(data) == LSDJ_SAV_SIZE
            or (len(data) >= 0x8140 and data[0x813E:0x8140] == b"jk")
        )
        if is_sav_candidate:
            working, archived, active_slot, reserved_30 = parse_sav_bytes(
                data, max_decompressed_bytes=self._max_decompressed_bytes
            )
            self._container_format = "sav"
            self._active_project = active_slot
            self._sav_reserved_30 = reserved_30
            self.title = working.name
            all_projs = [working, *archived]
            self._projects = all_projs
            self.subsongs = []
            self._channel_steps = []
            for p in all_projs:
                sub, ch_steps = _build_subsong_from_project(p)
                self.subsongs.append(sub)
                self._channel_steps.append(ch_steps)
            self.current_subsong = 0
            return

        proj = parse_lsdsng_bytes(data, max_decompressed_bytes=self._max_decompressed_bytes)
        self._container_format = "lsdsng"
        self._active_project = None
        self._sav_reserved_30 = b"\x00" * 30
        self.title = proj.name
        sub, ch_steps = _build_subsong_from_project(proj)
        self._projects = [proj]
        self._channel_steps = [ch_steps]
        self.subsongs = [sub]
        self.current_subsong = 0

    def save(
        self,
        destination: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        container_format: str | None = None,
    ) -> None:
        """Write this LSDJ song or bank to ``destination`` (path or writable binary stream).

        When ``container_format`` is omitted, infers ``'sav'`` or ``'lsdsng'`` from the
        destination filename suffix if present, falling back to :attr:`container_format`.
        """
        fmt = container_format
        if fmt is None:
            dest_name = _io.detection_name(destination, "").lower()
            if dest_name.endswith(".sav"):
                fmt = "sav"
            elif dest_name.endswith(".lsdsng"):
                fmt = "lsdsng"
        if fmt is not None:
            if fmt not in ("lsdsng", "sav"):
                raise ValueError(f"container_format must be 'lsdsng' or 'sav', got {fmt!r}.")
            payload = self.to_sav_bytes() if fmt == "sav" else self.to_lsdsng_bytes()
            _io.write(destination, payload)
            return
        super().save(destination)

    # --- Effect Coercion & Validation ---

    def _coerce_effect(self, effect: object) -> Effect | None:
        sub_idx = self.current_subsong if self._coercing_subsong is None else self._coercing_subsong
        fmt_ver = self._projects[sub_idx].format_version
        if isinstance(effect, Effect) and effect.code.startswith("#") and len(effect.code) == 3:
            if effect.param is None:
                raise ValueError(f"{self.FORMAT_NAME} requires an explicit effect parameter (got {effect!r}).")
            try:
                encode_lsdj_command_code(effect.code, fmt_ver)
            except Exception as exc:
                raise ValueError(str(exc)) from exc
            return effect
        if isinstance(effect, str):
            stripped = effect.strip().upper()
            if stripped.startswith("#") and len(stripped) == 5:
                code_part = stripped[:3]
                param_part = stripped[3:]
                try:
                    encode_lsdj_command_code(code_part, fmt_ver)
                    param_val = int(param_part, 16)
                except Exception as exc:
                    raise ValueError(f"Invalid raw LSDJ effect {effect!r}: {exc}") from exc
                return Effect(code_part, param_val)
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        code = fx.code.upper()
        valid_cmds = _VALID_CMDS_V8 if fmt_ver >= 8 else _VALID_CMDS_PRE_V8
        if code not in valid_cmds:
            if code == "B" and fmt_ver < 8:
                raise ValueError(
                    f"LSDJ command 'B' requires format_version >= 8 (target subsong has format_version={fmt_ver})."
                )
            raise ValueError(f"Unsupported LSDJ effect code {fx.code!r}.")
        return Effect(code, fx.param)

    def _format_cell_ascii(self, cell: Cell) -> str:
        note_s = cell.note if cell.note else "..."
        if len(note_s) > 3:
            parsed = parse_note(note_s)
            if parsed is not None:
                semi, octave = parsed
                if 10 <= octave <= 15:
                    # LSDJ native 3-char hex-octave notation (C-A .. B-F)
                    note_s = f"{note_s[:2]}{octave:X}"
                else:
                    # High KIT/NOISE trigger byte (0x9D..0xFF) as 3-char hex token
                    raw_b = (octave * 12 + semi) - LSDJ_MIN_SEMITONE + 1
                    note_s = f"x{raw_b & 0xFF:02X}"
        inst_s = "--" if cell.instrument is None else f"{cell.instrument:02X}"
        if cell.effects:
            fx_parts = [fx.raw() if fx is not None else "..." for fx in cell.effects]
            return f"{note_s} {inst_s} {' '.join(fx_parts)}"
        return f"{note_s} {inst_s} ..."

    def _ascii_channel_headers(self, sub: Subsong, channels: Sequence[int]) -> list[str] | None:
        names = sub.channel_names
        return [
            names[ch].strip()
            if 0 <= ch < len(names) and names[ch].strip()
            else (LSDJ_CHANNEL_NAMES[ch] if 0 <= ch < len(LSDJ_CHANNEL_NAMES) else f"CH{ch}")
            for ch in channels
        ]

    def _extra_subsong_dict(self, subsong_idx: int, serializer: Any) -> dict[str, Any]:
        if len(self._projects) <= 1 and self._container_format != "sav":
            return {}
        proj = self._projects[subsong_idx]
        return {
            "project_slot": proj.slot,
            "project_version": proj.project_version,
            "format_version": proj.format_version,
            "tempo": proj.tempo,
            "transposition": proj.transposition,
            "instruments": [serializer.serialize_item(i, inst) for i, inst in enumerate(proj.instruments)],
            "wavetables": [serializer.serialize_item(i, wt) for i, wt in enumerate(proj.wavetables)],
            "synths": serializer.serialize_value(proj.synths, field_name="synths"),
            "tables": serializer.serialize_value(proj.tables, field_name="tables"),
            "grooves": serializer.serialize_value(proj.grooves, field_name="grooves"),
        }

    # --- Diff / Copy ---

    def copy(self) -> LSDJSong:
        """Return an independent deep copy of this :class:`LSDJSong`."""
        clone = LSDJSong.__new__(LSDJSong)
        Song.__init__(clone)
        clone.title = self.title
        clone.author = self.author
        clone.system = self.system
        clone.tracker = self.tracker
        clone._container_format = self._container_format
        clone._active_project = self._active_project
        clone._sav_reserved_30 = self._sav_reserved_30
        clone._coercing_subsong = None
        clone._projects = [p.copy() for p in self._projects]
        clone.subsongs = []
        clone._channel_steps = []
        for p in clone._projects:
            sub, ch_steps = _build_subsong_from_project(p)
            clone.subsongs.append(sub)
            clone._channel_steps.append(ch_steps)
        clone.current_subsong = self.current_subsong
        return clone

    def __copy__(self) -> LSDJSong:
        return self.copy()

    def __deepcopy__(self, memo: dict[int, object]) -> LSDJSong:
        clone = self.copy()
        memo[id(self)] = clone
        return clone

    def diff(
        self,
        other: Song,
        *,
        buffers: bool = True,
        max_differences: int | None = None,
    ) -> list[SongDifference]:
        """Compare this song against ``other``, including all LSDJ projects, chains, tables, synths, and grooves."""
        for i in range(len(self.subsongs)):
            self.sync_orders(subsong=i)
        if isinstance(other, LSDJSong):
            for i in range(len(other.subsongs)):
                other.sync_orders(subsong=i)
        prev_self = self.current_subsong
        prev_other = other.current_subsong if isinstance(other, LSDJSong) else None
        try:
            self.current_subsong = 0
            if isinstance(other, LSDJSong):
                other.current_subsong = 0
            diffs = super().diff(other, buffers=buffers, max_differences=max_differences)
        finally:
            self.current_subsong = prev_self
            if isinstance(other, LSDJSong) and prev_other is not None:
                other.current_subsong = prev_other
        if not isinstance(other, LSDJSong):
            return diffs
        if max_differences is not None and len(diffs) >= max_differences:
            return diffs[:max_differences]

        from ..._diff import _DiffCollector, _DiffLimitReached

        remaining = None if max_differences is None else max_differences - len(diffs)
        collector = _DiffCollector(remaining, buffers)
        try:
            n_shared = min(len(self._projects), len(other._projects))
            for p_idx in range(n_shared):
                pa = self._projects[p_idx]
                pb = other._projects[p_idx]
                idx = (p_idx,)
                collector.compare_value("project", idx, "slot", pa.slot, pb.slot)
                collector.compare_value("project", idx, "name", pa.name, pb.name)
                collector.compare_value("project", idx, "project_version", pa.project_version, pb.project_version)
                collector.compare_value("project", idx, "format_version", pa.format_version, pb.format_version)
                collector.compare_value("project", idx, "tempo", pa.tempo, pb.tempo)
                collector.compare_value("project", idx, "transposition", pa.transposition, pb.transposition)
                collector.compare_value("project", idx, "song_chains", pa.song_chains, pb.song_chains)
                collector.compare_value("project", idx, "chains", pa.chains, pb.chains)
                collector.compare_value("project", idx, "synths", pa.synths, pb.synths)
                collector.compare_value("project", idx, "tables", pa.tables, pb.tables)
                collector.compare_value("project", idx, "grooves", pa.grooves, pb.grooves)
                if p_idx != 0:
                    collector.compare_value("project", idx, "instruments", pa.instruments, pb.instruments)
                    collector.compare_value("project", idx, "wavetables", pa.wavetables, pb.wavetables)
        except _DiffLimitReached:
            pass
        diffs.extend(collector.items)
        return diffs

    # --- Native Game Boy DMG Timing, Timeline, and MIDI Integration ---

    def _timing_setup(self, subsong: int) -> TimingSetup:
        raise NotImplementedError(
            "LSDJSong overrides _simulate_playback_rows() directly for per-channel chains, grooves, and hops."
        )

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx, channel
        return "Game Boy DMG"

    def _midi_volume_max(self, subsong_idx: int, channel: int) -> int | None:
        del subsong_idx, channel
        return 15

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        note_delay: int | None = None
        note_cut: int | None = None
        tone_porta = False
        for fx in cell.effects:
            if fx is None:
                continue
            code = fx.code.upper()
            p = 0 if fx.param is None else fx.param
            if code == "D":
                note_delay = p
            elif code == "K":
                note_cut = p
            elif code == "L":
                tone_porta = True
        return _CellNoteControls(
            note_delay=note_delay,
            note_cut=note_cut,
            tone_portamento=tone_porta,
        )

    def _midi_channel_name(self, subsong_idx: int, channel: int, chip_hint: str | None) -> str:
        del chip_hint
        sub = self.subsongs[subsong_idx]
        if 0 <= channel < len(sub.channel_names) and sub.channel_names[channel].strip():
            return sub.channel_names[channel].strip()
        if 0 <= channel < len(LSDJ_CHANNEL_NAMES):
            return LSDJ_CHANNEL_NAMES[channel]
        return f"Ch {channel}"

    def _default_midi_bpm(self, subsong_idx: int) -> float:
        return float(self._projects[subsong_idx].tempo)

    def _midi_tempo_map(
        self,
        subsong_idx: int,
        *,
        max_loops: int,
        max_seconds: float | None,
        max_steps: int,
        start_order: int | None,
    ) -> list[tuple[float, float]] | None:
        proj = self._projects[subsong_idx]
        init_bpm = float(proj.tempo)
        changes: list[tuple[float, float]] = [(0.0, init_bpm)]
        last_bpm = init_bpm
        for step in self._simulate_playback_rows(
            subsong_idx,
            start_order=start_order,
            max_loops=max_loops,
            max_steps=max_steps,
            include_cells=False,
            include_raw_cells=False,
            steady_state_loops=True,
        ):
            rv = step.row_view
            if max_seconds is not None and rv.start_sec >= max_seconds:
                break
            cur_bpm = round(rv.tick_hz / 0.4, 6)
            if abs(cur_bpm - last_bpm) > 1e-6:
                if rv.start_sec <= 0.0:
                    changes[0] = (0.0, cur_bpm)
                else:
                    changes.append((rv.start_sec, cur_bpm))
                last_bpm = cur_bpm
        return changes

    def _resolve_event_pitch(
        self,
        subsong_idx: int,
        channel: int,
        raw_note: str,
        transpose: int,
        instrument: int | None,
    ) -> tuple[str, int | None]:
        parsed = parse_note(raw_note)
        if parsed is None:
            return raw_note, None
        semi, octave = parsed
        proj = self._projects[subsong_idx]
        inst = (
            proj.instruments[instrument]
            if instrument is not None and 0 <= instrument < len(proj.instruments)
            else None
        )
        is_kit = inst is not None and inst.instrument_type == "kit"
        is_noise = channel == 3 or (inst is not None and inst.instrument_type == "noise")

        # LSDJ skips chain + global transposition on KIT instruments and when inst.transpose is False.
        if is_kit or (inst is not None and not inst.transpose):
            eff_tr = 0
        else:
            global_tr = proj.transposition - 256 if proj.transposition >= 0x80 else proj.transposition
            eff_tr = transpose + global_tr

        abs_semi = octave * 12 + semi + eff_tr
        eff_note = semitone_to_note(abs_semi)

        # LSDJ note numbering: C-3 (0x01) = 65.41 Hz = MIDI 36, C-5 = MIDI 60, A-5 = MIDI 69.
        # DMG Wave CH3 (non-KIT) divides by 65,536 instead of Pulse's 131,072 (-1 octave on 1-cycle waves).
        midi_base = (abs_semi - 12) if (channel == 2 and not is_kit) else abs_semi
        if 0 <= midi_base <= 127:
            midi: int | None = midi_base
        elif is_kit or is_noise:
            # Fold high KIT sample triggers / NOISE LFSR pitches into MIDI 36..83 so no hits are dropped.
            midi = 36 + ((midi_base - 36) % 48)
        elif midi_base > 127:
            # Fold extreme high-octave melodic/WAVE kick notes (e.g. F-B / MIDI 137) down by octaves
            # into 116..127 preserving pitch class so hits are not silently dropped from MIDI export.
            midi = midi_base - 12 * ((midi_base - 127 + 11) // 12)
        else:
            midi = None
        return eff_note, midi

    def _extract_midi_velocity(
        self,
        ev: NoteEvent,
        subsong_idx: int,
        channel: int,
        default_velocity: int = 100,
    ) -> int:
        # Game Boy DMG NR32 wave/kit volume bits (6..5): 0=0%, 1=100%, 2=50%, 3=25%.
        nr32_vel = (1, 127, 64, 32)
        # Check cell-level Exy envelope/volume override first
        for fx in reversed(ev.effects):
            if fx.code.upper() == "E" and fx.param is not None:
                if channel == 2:
                    wvol = fx.param
                    if wvol <= 3:
                        return (1, 32, 64, 127)[wvol]
                    return nr32_vel[(wvol >> 5) & 0x03]
                level = (fx.param >> 4) & 0x0F
                return max(1, round(level * 127 / 15)) if level > 0 else 1

        # Otherwise derive initial loudness from instrument envelope/volume
        if ev.instrument is not None:
            proj = self._projects[subsong_idx]
            if 0 <= ev.instrument < min(LSDJ_INSTRUMENT_COUNT, len(proj.instruments)):
                inst = proj.instruments[ev.instrument]
                if inst.instrument_type in ("wave", "kit"):
                    return nr32_vel[(inst.wave_volume >> 5) & 0x03]
                level = inst.initial_level
                if level == 0 and inst.attack_level > 0:
                    level = inst.attack_level
                return max(1, round(level * 127 / 15)) if level > 0 else 1
        return default_velocity

    def _is_percussion_channel(self, subsong_idx: int, channel: int) -> bool:
        del subsong_idx
        return channel == 3

    def _effective_n_orders(self, sub: Subsong) -> int:
        for i, cand in enumerate(self.subsongs):
            if cand is sub:
                return max((len(s) for s in self._channel_steps[i]), default=0)
        return sub.n_orders

    def _channel_order_track(self, sub: Subsong, order_idx: int, channel: int) -> int | None:
        for i, cand in enumerate(self.subsongs):
            if cand is sub:
                steps = self._channel_steps[i][channel]
                if 0 <= order_idx < len(steps):
                    return steps[order_idx][0]
                return None
        return super()._channel_order_track(sub, order_idx, channel)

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
        self.sync_orders(subsong=subsong_idx)
        proj = self._projects[subsong_idx]
        sub = self.subsongs[subsong_idx]
        ch_steps = self._channel_steps[subsong_idx]
        pool = proj.phrases
        trk = tracker if tracker is not None else _LoopTracker(max_loops=max_loops)
        trk.max_loops = max_loops

        active = [bool(ch_steps[c]) for c in range(4)]
        if not any(active):
            trk.record_empty()
            return

        raw_start = max(0, sub.start_order if start_order is None else start_order)
        is_explicit_override = start_order is not None and start_order != sub.start_order
        has_exact_start_ch = any(active[c] and raw_start < len(ch_steps[c]) for c in range(4))

        step_idx = [0, 0, 0, 0]
        for ch in range(4):
            if not active[ch]:
                continue
            n_st = len(ch_steps[ch])
            if raw_start < n_st:
                step_idx[ch] = raw_start
            elif is_explicit_override and has_exact_start_ch:
                active[ch] = False
            else:
                step_idx[ch] = raw_start % n_st

        if not any(active):
            trk.record_empty()
            return

        row_pos = [0, 0, 0, 0]
        groove_idx = [0, 0, 0, 0]
        groove_pos = [0, 0, 0, 0]
        hop_rem = [0, 0, 0, 0]
        hop_src_row = [-1, -1, -1, -1]
        tick_rem = [0, 0, 0, 0]
        halted_ch = [False, False, False, False]
        pass1_done_at: list[int | None] = [None if active[c] else 0 for c in range(4)]

        groove_tables: tuple[tuple[int, ...], ...] = tuple(_active_groove_ticks(g) for g in proj.grooves)
        bpm = proj.tempo
        tick_hz = lsdj_bpm_to_tick_hz(bpm)
        primary_ch = next(
            (ch for ch in range(4) if active[ch] and raw_start < len(ch_steps[ch])),
            next(ch for ch in range(4) if active[ch]),
        )

        tick = 0
        elapsed_sec = 0.0
        visit_idx = 0
        async_period_ticks: int | None = None
        next_async_end: int | None = None
        pack_key = _STEP_KEY_STRUCT.pack
        key_args = [0] * (4 * 8 + 1)
        ch_range = range(4)

        while True:
            if not steady_state_loops and all(done is not None for done in pass1_done_at):
                target_end_1 = max(done for done in pass1_done_at if done is not None)
                if tick >= target_end_1:
                    break
            due = [ch for ch in ch_range if active[ch] and tick_rem[ch] == 0]
            if not due:
                break

            _check_step_limit(visit_idx, max_steps)

            # Resolve immediate 0-tick LSDJ phrase Hxx commands (HFF = stop, H0y = hop to next phrase row y,
            # Hxy with 1 <= x <= F and H != FF = loop to row y of current phrase x times) before playing the row.
            resolved_due: list[int] = []
            for ch in due:
                hops_this_tick = 0
                max_zero_hops = max(16, len(ch_steps[ch]) * 2 + 16)
                while active[ch] and hops_this_tick < max_zero_hops:
                    ph_id = ch_steps[ch][step_idx[ch]][0]
                    tr_obj = pool.get(ph_id)
                    c_peek = None if tr_obj is None else tr_obj._peek_fast(row_pos[ch])
                    hop_param: int | None = None
                    if c_peek is not None and c_peek.effects:
                        for fx in c_peek.effects:
                            if fx is not None and fx.code.upper() == "H" and fx.param is not None:
                                hop_param = fx.param
                    if hop_param is None:
                        break
                    if hop_param == 0xFF:
                        # HFF stops playback on this channel immediately.
                        active[ch] = False
                        halted_ch[ch] = True
                        if pass1_done_at[ch] is None:
                            pass1_done_at[ch] = tick
                        break
                    hi = (hop_param >> 4) & 0x0F
                    lo = hop_param & 0x0F
                    if hi == 0:
                        # H0y: jump immediately (0 ticks on the H0y step) to row y of the next phrase.
                        row_pos[ch] = lo
                        hop_rem[ch] = 0
                        hop_src_row[ch] = -1
                        step_idx[ch] += 1
                        if step_idx[ch] >= len(ch_steps[ch]):
                            if pass1_done_at[ch] is None:
                                pass1_done_at[ch] = tick
                            step_idx[ch] = 0
                        hops_this_tick += 1
                        continue
                    # Hxy (0x10..0xFE): loop back to row y of current phrase x times (0 ticks on Hxy step).
                    if hop_src_row[ch] != row_pos[ch]:
                        hop_src_row[ch] = row_pos[ch]
                        hop_rem[ch] = hi
                    if hop_rem[ch] > 0:
                        hop_rem[ch] -= 1
                        row_pos[ch] = lo
                        hops_this_tick += 1
                        continue
                    # Loop count exhausted: consume Hxy step normally and continue.
                    hop_src_row[ch] = -1
                    break
                if active[ch]:
                    resolved_due.append(ch)

            if not steady_state_loops and all(done is not None for done in pass1_done_at):
                target_end_1 = max(done for done in pass1_done_at if done is not None)
                if tick >= target_end_1:
                    break

            due = resolved_due
            if not due:
                # If other channels are still ticking down, advance to their next wake; otherwise halt.
                active_rems = [tick_rem[ch] for ch in ch_range if active[ch]]
                if active_rems:
                    delta_ticks = min(active_rems)
                    for ch in ch_range:
                        if active[ch]:
                            tick_rem[ch] -= delta_ticks
                    tick += delta_ticks
                    elapsed_sec += delta_ticks / tick_hz
                    continue
                break

            snap_step = step_idx[:]
            snap_row = row_pos[:]
            snap_phrase = [
                ch_steps[ch][snap_step[ch]][0] if active[ch] else 0
                for ch in ch_range
            ]
            snap_tr = tuple(
                ch_steps[ch][snap_step[ch]][1] if active[ch] else 0
                for ch in ch_range
            )

            due_cells: dict[int, Cell] = {}
            for ch in due:
                tr_obj = pool.get(snap_phrase[ch])
                cell = None if tr_obj is None else tr_obj._peek_fast(snap_row[ch])
                due_cells[ch] = _EMPTY_CELL if cell is None else cell

            # Phase 1: Execute tick-0 global tempo (Txx) and per-channel groove (Gxx) commands
            for ch in due:
                fxs = due_cells[ch].effects
                if not fxs:
                    continue
                for fx in fxs:
                    if fx is None or fx.param is None:
                        continue
                    code = fx.code.upper()
                    val = fx.param
                    if code == "T":
                        bpm = val + 256 if val < 40 else val
                        tick_hz = lsdj_bpm_to_tick_hz(bpm)
                    elif code == "G":
                        g_new = val & 0x1F
                        if g_new != groove_idx[ch]:
                            groove_idx[ch] = g_new
                            groove_pos[ch] = 0

            # Cycle detection on steady-state loops (with asynchronous channel-LCM guard)
            if steady_state_loops:
                ref_ch = primary_ch if primary_ch in due else due[0]
                if next_async_end is not None:
                    if tick >= next_async_end:
                        trk.loop_iter += 1
                        if trk.loop_iter >= max_loops:
                            break
                        assert async_period_ticks is not None
                        next_async_end = tick + async_period_ticks
                    for ch in due:
                        trk.visited_orders.add(snap_step[ch])
                else:
                    base = 0
                    for c in ch_range:
                        if active[c]:
                            key_args[base] = 1
                            key_args[base + 1] = snap_step[c]
                            key_args[base + 2] = snap_row[c]
                            key_args[base + 3] = groove_idx[c]
                            key_args[base + 4] = groove_pos[c]
                            key_args[base + 5] = hop_src_row[c]
                            key_args[base + 6] = hop_rem[c]
                            key_args[base + 7] = tick_rem[c]
                        else:
                            key_args[base] = 0
                            key_args[base + 1] = 0
                            key_args[base + 2] = 0
                            key_args[base + 3] = 0
                            key_args[base + 4] = 0
                            key_args[base + 5] = -1
                            key_args[base + 6] = 0
                            key_args[base + 7] = 0
                        base += 8
                    key_args[base] = bpm
                    state_key = pack_key(*key_args)

                    if not trk.check_state(
                        state_key,
                        elapsed=elapsed_sec,
                        total_ticks=tick,
                        visit_idx=visit_idx,
                        loop_target=(snap_step[ref_ch], snap_row[ref_ch]),
                        reason="order_wrap",
                        orders_for_visited=(snap_step[ch] for ch in due),
                        first_order_candidate=snap_step[ref_ch],
                    ):
                        break

                    # Guard against multi-hour LCM blowup when independent LSDJ channels have
                    # slightly mismatched lengths (e.g. 82 vs 83 phrases) or drifting grooves.
                    if trk.outcome is None and all(done is not None for done in pass1_done_at):
                        t_pass1 = max(done for done in pass1_done_at if done is not None)
                        if t_pass1 > 0 and tick >= t_pass1:
                            active_periods: list[int] = [
                                done
                                for c in ch_range
                                if active[c] and (done := pass1_done_at[c]) is not None and done > 0
                            ]
                            trigger_async = False
                            if len(active_periods) >= 2 and len(set(active_periods)) > 1:
                                est_lcm = math.lcm(*active_periods)
                                if est_lcm > 4 * t_pass1 or (est_lcm > t_pass1 and est_lcm > 6144):
                                    trigger_async = True
                            if not trigger_async and tick >= max(12288, 4 * t_pass1):
                                trigger_async = True
                            if trigger_async:
                                trk.outcome = _PlaybackOutcome(
                                    loops=True,
                                    intro_seconds=0.0,
                                    loop_seconds=elapsed_sec,
                                    total_seconds=elapsed_sec,
                                    loop_target=(snap_step[ref_ch], snap_row[ref_ch]),
                                    termination_reason="order_wrap",
                                    visited_rows=visit_idx,
                                    visited_orders=tuple(sorted(trk.visited_orders)),
                                    intro_ticks=0,
                                    loop_ticks=tick,
                                    total_ticks=tick,
                                )
                                trk.loop_iter = 1
                                if max_loops <= 1:
                                    break
                                async_period_ticks = tick
                                next_async_end = tick + async_period_ticks
            else:
                ref_ch = primary_ch if primary_ch in due else due[0]
                if trk.first_order is None:
                    trk.first_order = snap_step[ref_ch]
                for ch in due:
                    trk.visited_orders.add(snap_step[ch])

            # Phase 2: Reload groove ticks and advance each due channel sequentially
            for ch in due:
                gt = groove_tables[groove_idx[ch]]
                r_ticks = gt[groove_pos[ch] % len(gt)]
                groove_pos[ch] = (groove_pos[ch] + 1) % len(gt)
                tick_rem[ch] = r_ticks

                row_pos[ch] += 1
                if row_pos[ch] >= LSDJ_PHRASE_LENGTH:
                    row_pos[ch] = 0
                    hop_rem[ch] = 0
                    hop_src_row[ch] = -1
                    step_idx[ch] += 1
                    if step_idx[ch] >= len(ch_steps[ch]):
                        if pass1_done_at[ch] is None:
                            pass1_done_at[ch] = tick + r_ticks
                        step_idx[ch] = 0

            delta_ticks = min(tick_rem[ch] for ch in ch_range if active[ch])
            step_end_sec = elapsed_sec + delta_ticks / tick_hz

            if yield_steps:
                ref_ch = primary_ch if primary_ch in due else due[0]
                ref_ord = snap_step[ref_ch]
                ref_row = snap_row[ref_ch]
                cells_tuple: tuple[CellView, ...] = ()
                if include_cells:
                    cell_views: list[CellView] = []
                    for ch in ch_range:
                        if ch in due_cells:
                            c_obj = due_cells[ch]
                            cell_views.append(
                                CellView(
                                    snap_step[ch],
                                    snap_row[ch],
                                    ch,
                                    snap_phrase[ch],
                                    c_obj.note,
                                    c_obj.instrument,
                                    None,
                                    c_obj.effects,
                                )
                            )
                        else:
                            cell_views.append(
                                CellView(snap_step[ch], snap_row[ch], ch, snap_phrase[ch], "", None, None, ())
                            )
                    cells_tuple = tuple(cell_views)

                raw_tuple: tuple[tuple[int, int, int, Cell], ...] | None = None
                if include_raw_cells:
                    raw_tuple = tuple(
                        (ch, snap_step[ch], snap_row[ch], due_cells[ch])
                        for ch in due
                        if due_cells[ch] is not _EMPTY_CELL
                    )

                rv = PlaybackRowView(
                    visit_idx=visit_idx,
                    subsong_idx=subsong_idx,
                    order_idx=ref_ord,
                    row=ref_row,
                    start_sec=elapsed_sec,
                    end_sec=step_end_sec,
                    ticks=delta_ticks,
                    tick_hz=tick_hz,
                    cells=cells_tuple,
                )
                yield _SimulatedStep(
                    row_view=rv,
                    loop_iteration=trk.loop_iter,
                    transposes=snap_tr,
                    raw_cells=raw_tuple,
                    step_orders=tuple(snap_step[ch] for ch in due),
                )

            for ch in ch_range:
                if active[ch]:
                    tick_rem[ch] -= delta_ticks
            tick += delta_ticks
            elapsed_sec = step_end_sec
            visit_idx += 1

        if trk.outcome is None:
            trk.finish_non_loop(
                "halt" if any(halted_ch) else "order_end",
                elapsed=elapsed_sec,
                total_ticks=tick,
                visit_idx=visit_idx,
            )
