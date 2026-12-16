"""Little Sound DJ (LSDJ) Game Boy song model supporting ``.lsdsng`` projects and 128 KiB ``.sav`` banks."""

from __future__ import annotations

import os
import struct
from collections.abc import Iterator
from typing import BinaryIO

from ..._validation import validate_int, validate_optional_int
from ...effects import Effect
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls, _SimulatedStep
from ...timing import TimingSetup, _check_step_limit, _LoopTracker
from ...types import _EMPTY_CELL, Cell, Subsong, Track
from ...views import CellView, PlaybackRowView, SongDifference
from .codec import (
    DEFAULT_LSDJ_FORMAT_VERSION,
    DEFAULT_LSDJ_TEMPO,
    LSDJ_MAX_SEMITONE,
    LSDJ_MIN_SEMITONE,
    LSDJProjectData,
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
    LSDJ_SAV_BLOCK_COUNT,
    LSDJ_SAV_MAX_PROJECTS,
    compress_song_blocks,
)
from .effects import LSDJ_COMMANDS_PRE_V8, LSDJ_COMMANDS_V8, LSDJ_GLOBAL_EFFECTS, decode_lsdj_effect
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
    _DIFF_PROPERTIES = ("container_format", "active_project", "format_version", "tempo", "project_version")

    def __init__(
        self,
        *,
        name: str = "",
        tempo: int = DEFAULT_LSDJ_TEMPO,
        format_version: int = DEFAULT_LSDJ_FORMAT_VERSION,
        container_format: str = "lsdsng",
    ) -> None:
        if not isinstance(name, str):
            raise TypeError(f"Expected str for name, got {type(name).__name__}.")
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
        if not isinstance(value, str):
            raise TypeError(f"Expected str for project_name, got {type(value).__name__}.")
        self._projects[self.current_subsong].name = value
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
        self._projects[self.current_subsong].wavetables = value

    @property
    def tables(self) -> list[LSDJTable]:
        """32 16-step :class:`LSDJTable` macro tables of the active subsong."""
        return self._projects[self.current_subsong].tables

    @property
    def grooves(self) -> list[list[int]]:
        """32 16-step groove tick tables of the active subsong."""
        return self._projects[self.current_subsong].grooves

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
            # Allocate a default chain on song row 0 for this channel so the edit persists on save.
            c_id = ch
            proj.song_chains[0][ch] = c_id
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
            for proj in self._projects[1:]:
                slot_id = 0 if proj.slot is None else proj.slot
                mem = serialize_project_memory(proj)
                blocks = compress_song_blocks(mem, start_block=cur_block, max_blocks=LSDJ_SAV_BLOCK_COUNT)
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
                    )
                )
        else:
            proj = self._projects[0]
            mem = serialize_project_memory(proj)
            blocks = compress_song_blocks(mem, start_block=1, max_blocks=LSDJ_SAV_BLOCK_COUNT)
            used = len(blocks)
            slots.append(
                LSDJProjectSlot(
                    slot=0,
                    name=proj.name,
                    version=proj.project_version,
                    block_count=len(blocks),
                    blocks=tuple(range(1, len(blocks) + 1)),
                    format_version=proj.format_version,
                )
            )
        return LSDJBankInfo(
            total_blocks=LSDJ_SAV_BLOCK_COUNT,
            used_blocks=used,
            free_blocks=max(0, LSDJ_SAV_BLOCK_COUNT - used),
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
            if not isinstance(name, str):
                raise TypeError(f"Expected str for name, got {type(name).__name__}.")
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
        filename: str = "",
    ) -> None:
        """Load an LSDJ ``.lsdsng`` project or 128 KiB ``.sav`` flashcart bank into this instance."""
        data = self._read_source_bytes(source, filename=filename)
        if is_valid_sav(data):
            working, archived, active_slot, reserved_30 = parse_sav_bytes(data)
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

        proj = parse_lsdsng_bytes(data)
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
        """Write this LSDJ song or bank to ``destination`` (path or writable binary stream)."""
        if container_format is not None:
            if container_format not in ("lsdsng", "sav"):
                raise ValueError(f"container_format must be 'lsdsng' or 'sav', got {container_format!r}.")
            payload = self.to_sav_bytes() if container_format == "sav" else self.to_lsdsng_bytes()
            from ... import _io

            _io.write(destination, payload)
            return
        super().save(destination)

    # --- Effect Coercion & Validation ---

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        code = fx.code.upper()
        fmt_ver = self._projects[self.current_subsong].format_version
        valid_cmds = _VALID_CMDS_V8 if fmt_ver >= 8 else _VALID_CMDS_PRE_V8
        if code not in valid_cmds:
            if code == "B" and fmt_ver < 8:
                raise ValueError(
                    f"LSDJ command 'B' requires format_version >= 8 (active song has format_version={fmt_ver})."
                )
            raise ValueError(f"Unsupported LSDJ effect code {fx.code!r}.")
        return Effect(code, fx.param)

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

    def _extract_midi_velocity(
        self,
        ev: NoteEvent,
        subsong_idx: int,
        channel: int,
    ) -> int:
        # Check cell-level Exy envelope/volume override first
        for fx in reversed(ev.effects):
            if fx.code.upper() == "E" and fx.param is not None:
                if channel == 2:
                    # Wave channel volume byte (00=mute, 20=25%, 40=50%, 60/A8=100%)
                    wvol = fx.param
                    if wvol == 0:
                        return 1
                    if wvol <= 0x20:
                        return 32
                    if wvol <= 0x40:
                        return 64
                    if wvol <= 0x60:
                        return 96
                    return 127
                level = (fx.param >> 4) & 0x0F
                return max(1, round(level * 127 / 15)) if level > 0 else 1

        # Otherwise derive initial loudness from instrument envelope/volume
        if ev.instrument is not None:
            proj = self._projects[subsong_idx]
            if 0 <= ev.instrument < LSDJ_INSTRUMENT_COUNT:
                inst = proj.instruments[ev.instrument]
                if inst.instrument_type in ("wave", "kit"):
                    wvol = inst.wave_volume
                    if wvol == 0:
                        return 1
                    if wvol <= 0x20:
                        return 32
                    if wvol <= 0x40:
                        return 64
                    if wvol <= 0x60:
                        return 96
                    return 127
                level = inst.initial_level
                if level > 0:
                    return max(1, round(level * 127 / 15))
        return 100

    def _extract_midi_pitch_bend(self, ev: NoteEvent) -> int | None:
        for fx in reversed(ev.effects):
            if fx.code.upper() == "P" and fx.param is not None and fx.param != 0:
                signed = fx.param - 256 if fx.param >= 0x80 else fx.param
                return max(0, min(16383, 8192 + round((signed / 128.0) * 8191)))
        return None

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

            # Cycle detection on steady-state loops
            if steady_state_loops:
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

                ref_ch = primary_ch if primary_ch in due else due[0]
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
