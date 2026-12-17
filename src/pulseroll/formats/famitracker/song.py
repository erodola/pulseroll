"""FTMSong: format-faithful FamiTracker / 0CC-FamiTracker / Dn-FamiTracker song handler."""

from __future__ import annotations

import os
from typing import Any, BinaryIO, Literal

from ... import _io
from ..._validation import HEX_DIGITS_UPPER, parse_note, semitone_to_note, validate_int, validate_note
from ...effects import Effect, EffectInfo
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls
from ...timing import LoopRules, TimingEvent, TimingSetup
from ...types import Cell, OrderMatrix, RawBlock, Subsong, Track
from ...views import CellView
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

_VALID_FTM_EFFECT_CODES = frozenset(FTM_EFFECT_CODE_TO_ID)


class FTMSong(Song):
    """FamiTracker / 0CC-FamiTracker / Dn-FamiTracker (``.ftm``, ``.0cc``, ``.dnm``) module."""

    FORMAT_NAME = "ftm"
    FILE_EXTENSIONS = (".ftm", ".0cc", ".dnm")
    MAX_EFFECT_COLUMNS = 4
    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    MIN_SEMITONE = 0    # C-0
    MAX_SEMITONE = 95   # B-7
    ALLOWED_SPECIAL_NOTES = frozenset({"cut", "release", "echo", "^1", "^2", "^3"})
    MIN_VOLUME = 0
    MAX_VOLUME = 15
    GLOBAL_EFFECT_CODES = FTM_GLOBAL_EFFECTS
    MAX_INSTRUMENTS = 64
    _DIFF_SKIP = frozenset({"file_version", "_had_dpcm_samples_block"})
    _DIFF_PROPERTIES = ("variant", "machine", "engine_speed")
    _HOLD_INSTRUMENT_VALUE = FTM_INST_HOLD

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
        if not isinstance(copyright, str):
            raise TypeError(f"Expected str for copyright, got {type(copyright).__name__}.")
        exp_val = validate_int(expansion, min_value=0, max_value=0x3F, name="expansion")
        rows = validate_int(n_rows, min_value=1, max_value=256, name="n_rows")
        spd = validate_int(speed, min_value=1, max_value=255, name="speed")
        tmp = validate_int(tempo, min_value=0, max_value=255, name="tempo")
        norm_n163 = (
            max(1, min(8, validate_int(n163_channels, min_value=0, max_value=8, name="n163_channels")))
            if (exp_val & EXP_N163)
            else 0
        )
        ch_ids = canonical_channel_ids(exp_val, norm_n163)
        n_channels = len(ch_ids)
        ch_names = [channel_name_for_id(cid) for cid in ch_ids]

        self._machine: int = validate_int(machine, min_value=0, max_value=1, name="machine")
        self._engine_speed: int = validate_int(engine_speed, min_value=0, max_value=800, name="engine_speed")
        eff_hz = self.effective_engine_hz()
        init_hz = eff_hz if tmp == 0 else (0.4 * tmp)
        super().__init__(
            n_channels=n_channels,
            n_rows=rows,
            title=title,
            author=author,
            system=_expansion_system_name(exp_val),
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
            )
        ]
        self.file_version: int = CANONICAL_FTM_VERSION
        self._variant: str = "ftm"
        self.variant = variant
        self.expansion: int = exp_val
        self.n163_channels: int = norm_n163
        self.copyright: str = copyright
        self.comment: str = ""
        self.show_comment_on_open: bool = False
        self.vibrato_style: int = 1
        self.speed_split_point: int = 32
        self.linear_pitch: bool = False
        self.global_semitone: int = 0
        self.global_cent: int = 0
        self._had_dpcm_samples_block: bool = False
        self.channel_ids: list[int] = ch_ids
        self.instruments: list[FTMInstrument] = []
        self.sequences: list[FTMSequence] = []
        self.samples: list[FTMDPCMSample] = []
        self.grooves: dict[int, list[int]] = {}
        self.bookmarks: list[FTMBookmark] = []
        self.unknown_blocks: list[tuple[bytes, int, RawBlock]] = []

    @property
    def machine(self) -> int:
        """NES machine region (``0`` = NTSC 60 Hz, ``1`` = PAL 50 Hz)."""
        return self._machine

    @machine.setter
    def machine(self, value: int) -> None:
        self._machine = validate_int(value, min_value=0, max_value=1, name="machine")
        eff_hz = self.effective_engine_hz()
        for sub in self.subsongs:
            if isinstance(sub, FTMSubsong):
                sub._sync_engine_hz(eff_hz)

    @property
    def engine_speed(self) -> int:
        """Custom engine refresh rate in Hz (``0`` uses region default)."""
        return self._engine_speed

    @engine_speed.setter
    def engine_speed(self, value: int) -> None:
        self._engine_speed = validate_int(value, min_value=0, max_value=800, name="engine_speed")
        eff_hz = self.effective_engine_hz()
        for sub in self.subsongs:
            if isinstance(sub, FTMSubsong):
                sub._sync_engine_hz(eff_hz)

    @property
    def variant(self) -> str:
        """Module dialect (``'ftm'``, ``'0cc'``, or ``'dn'``)."""
        return self._variant

    @variant.setter
    def variant(self, value: str) -> None:
        if value not in ("ftm", "0cc", "dn"):
            raise ValueError(f"FTMSong variant must be 'ftm', '0cc', or 'dn', got {value!r}.")
        self._variant = value
        if self.tracker in ("FamiTracker", "0CC-FamiTracker", "Dn-FamiTracker"):
            self.tracker = {"ftm": "FamiTracker", "0cc": "0CC-FamiTracker", "dn": "Dn-FamiTracker"}[value]

    def set_expansion(self, expansion: int, *, n163_channels: int = 0) -> None:
        """Change the NES expansion chip mask, adding/stripping expansion channels cleanly across all subsongs.

        Preserves existing orders, tracks, effect column counts, and channel metadata
        for every channel ID retained in the new expansion layout, initializes empty
        channels for newly enabled chips, and updates :attr:`expansion`,
        :attr:`n163_channels`, :attr:`channel_ids`, and :attr:`system`.
        """
        exp_val = validate_int(expansion, min_value=0, max_value=0x3F, name="expansion")
        norm_n163 = (
            max(1, min(8, validate_int(n163_channels, min_value=0, max_value=8, name="n163_channels")))
            if (exp_val & EXP_N163)
            else 0
        )
        new_ids = canonical_channel_ids(exp_val, norm_n163)
        old_id_to_ch = {cid: idx for idx, cid in enumerate(self.channel_ids)}

        for sub in self.subsongs:
            new_orders = OrderMatrix(len(new_ids), max_track_idx=255, supports_transposes=False)
            new_orders._rows.clear()
            for o in range(sub.n_orders):
                row: list[int] = []
                for cid in new_ids:
                    old_ch = old_id_to_ch.get(cid)
                    if old_ch is not None and old_ch < sub.n_channels:
                        row.append(sub.orders.get(o, old_ch))
                    else:
                        row.append(0)
                new_orders.append_order(row)

            new_tracks: list[dict[int, Track]] = []
            new_fx: list[int] = []
            new_names: list[str] = []
            new_enabled: list[bool] = []
            for cid in new_ids:
                old_ch = old_id_to_ch.get(cid)
                if old_ch is not None and old_ch < len(sub.tracks):
                    new_tracks.append(sub.tracks[old_ch])
                    new_fx.append(sub.effect_columns[old_ch] if old_ch < len(sub.effect_columns) else 1)
                    new_names.append(
                        sub.channel_names[old_ch] if old_ch < len(sub.channel_names) else channel_name_for_id(cid)
                    )
                    new_enabled.append(sub.channel_enabled[old_ch] if old_ch < len(sub.channel_enabled) else True)
                else:
                    new_tracks.append({0: Track(sub.n_rows)})
                    new_fx.append(1)
                    new_names.append(channel_name_for_id(cid))
                    new_enabled.append(True)

            sub.orders = new_orders
            sub.tracks = new_tracks
            sub.effect_columns = new_fx
            sub.channel_names = new_names
            sub.channel_enabled = new_enabled

        self.expansion = exp_val
        self.n163_channels = norm_n163
        self.channel_ids = new_ids
        self.system = _expansion_system_name(exp_val)

    def effective_engine_hz(self) -> float:
        """Return base engine refresh rate in Hz (NTSC 60 Hz, PAL 50 Hz, or custom)."""
        if self._engine_speed > 0:
            return float(self._engine_speed)
        return 50.0 if self._machine == 1 else 60.0

    def base_tempo(self) -> float:
        """Return the reference BPM corresponding to 1x engine rate (``2.5 * effective_engine_hz()``)."""
        return 2.5 * self.effective_engine_hz()

    def add_subsong(self, name: str = "") -> int:
        if not isinstance(name, str):
            raise TypeError(f"Expected str for subsong name, got {type(name).__name__}.")
        if len(self.subsongs) >= 64:
            raise ValueError("FamiTracker supports at most 64 subsongs.")
        base = self.subsong
        spd = base.speed if isinstance(base, FTMSubsong) else base.speeds[0]
        tmp = base.tempo if isinstance(base, FTMSubsong) else (125 if self._machine == 1 else 150)
        new_sub = FTMSubsong(
            base.n_channels,
            n_rows=base.n_rows,
            name=name,
            effect_columns=list(base.effect_columns),
            channel_names=list(base.channel_names),
            speed=spd,
            tempo=tmp,
            engine_hz=self.effective_engine_hz(),
            highlight_a=base.highlight_a,
            highlight_b=base.highlight_b,
        )
        self.subsongs.append(new_sub)
        return len(self.subsongs) - 1

    def _validate_note_value(self, note: object) -> str:
        if isinstance(note, str):
            if note == "^0":
                return "echo"
            if len(note) == 3 and note[1:] == "-#" and note[0].upper() in HEX_DIGITS_UPPER:
                return f"{note[0].upper()}-#"
            if (
                len(note) == 4
                and note[1:3] == "-#"
                and note[0].upper() in HEX_DIGITS_UPPER
                and note[3] in "012345"
            ):
                return f"{note[0].upper()}-#" if note[3] == "0" else f"{note[0].upper()}-#{note[3]}"
        return validate_note(
            note,
            min_semitone=self.MIN_SEMITONE,
            max_semitone=self.MAX_SEMITONE,
            allowed_special=self.ALLOWED_SPECIAL_NOTES,
            allow_empty=True,
        )

    def _validate_note_for_channel(self, note: object, sub: Subsong, channel: int) -> str:
        del sub
        validated = self._validate_note_value(note)
        if not validated or validated in self.ALLOWED_SPECIAL_NOTES:
            return validated
        is_noise = channel < len(self.channel_ids) and self.channel_ids[channel] == 3
        is_noise_note = len(validated) in (3, 4) and validated[1:3] == "-#"
        if is_noise and not is_noise_note:
            raise ValueError(
                f"Channel {channel} is the 2A03 Noise channel and requires noise notes ('0-#'..'F-#' or '0-#1'..'F-#5') or special notes, got {validated!r}."
            )
        if not is_noise and is_noise_note:
            raise ValueError(
                f"Noise note {validated!r} is only valid on the 2A03 Noise channel (channel_id=3), not channel {channel}."
            )
        return validated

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
        if isinstance(effect, Effect) and len(effect.code) == 3 and effect.code[0] == "#":
            if (
                all(ch in HEX_DIGITS_UPPER for ch in effect.code[1:])
                and int(effect.code[1:], 16) >= 1
                and effect.param is not None
            ):
                return effect
            raise ValueError(f"Invalid raw FamiTracker effect token {effect!r}.")
        if isinstance(effect, str):
            cleaned = effect.strip().upper()
            if len(cleaned) == 5 and cleaned[0] == "#" and all(ch in HEX_DIGITS_UPPER for ch in cleaned[1:]):
                raw_id = int(cleaned[1:3], 16)
                if raw_id >= 1:
                    return Effect(cleaned[:3], int(cleaned[3:5], 16))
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
        self._remap_track_instruments(
            lambda ins: remap.get(ins) if (ins != FTM_INST_HOLD and ins in existing_indices) else ins
        )
        return remap

    def decode_effect(self, effect: Effect | str, *, channel_id: int | None = None) -> EffectInfo:
        fx = self._coerce_effect(effect)
        if fx is None:
            raise ValueError("Cannot decode an empty effect.")
        return decode_ftm_effect(fx, speed_split_point=self.speed_split_point, channel_id=channel_id)

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx
        if 0 <= channel < len(self.channel_ids):
            cid = self.channel_ids[channel]
            if cid <= 4:
                return "2A03"
            if 5 <= cid <= 7:
                return "VRC6"
            if 8 <= cid <= 9:
                return "MMC5"
            if cid == 19:
                return "FDS"
            if 11 <= cid <= 18:
                return "N163"
            if 20 <= cid <= 25:
                return "VRC7"
            if 26 <= cid <= 28:
                return "S5B"
        return "2A03"

    def _echo_buffer_includes_cut_release(self) -> bool:
        return True

    def _instrument_slot(self, list_idx: int, inst: Any) -> int:
        return inst.index if isinstance(inst, FTMInstrument) else list_idx

    def _sample_slot(self, list_idx: int, sample: Any) -> int:
        return sample.index if isinstance(sample, FTMDPCMSample) else list_idx

    def _resolve_event_pitch(
        self,
        subsong_idx: int,
        channel: int,
        raw_note: str,
        transpose: int,
        instrument: int | None,
    ) -> tuple[str, int | None]:
        del subsong_idx, instrument
        # 2A03 Noise channel ('0-#'..'F-#' or '0-#1'..'F-#5'): preserve all 16 LFSR periods in MIDI 36..51
        if len(raw_note) in (3, 4) and raw_note[1:3] == "-#" and raw_note[0].upper() in HEX_DIGITS_UPPER:
            period = int(raw_note[0], 16)
            return raw_note, 36 + period
        parsed = parse_note(raw_note)
        if parsed is None:
            return raw_note, None
        semi, octave = parsed
        abs_semi = octave * 12 + semi + transpose
        eff_note = semitone_to_note(abs_semi)
        cid = self.channel_ids[channel] if 0 <= channel < len(self.channel_ids) else channel
        if cid in (0, 1, 5, 6, 7, 8, 9):
            # 2A03 Pulse 1/2, VRC6 Pulse 1/2/Saw, MMC5 Pulse 1/2 sound +1 octave above tracker octave label
            shift = 12
        elif cid == 19:
            # FDS sounds -1 octave below tracker octave label (A-4 = 219.7 Hz = MIDI 57)
            shift = -12
        else:
            shift = 0
        midi = abs_semi + 12 + shift
        return eff_note, midi if 0 <= midi <= 127 else None

    def _is_percussion_channel(self, subsong_idx: int, channel: int) -> bool:
        del subsong_idx
        cid = self.channel_ids[channel] if 0 <= channel < len(self.channel_ids) else channel
        return cid in (3, 4)  # 2A03 Noise, DPCM

    def _extract_midi_pitch_bend(self, ev: NoteEvent) -> int | None:
        for fx in reversed(ev.effects):
            if fx.code.upper() == "P" and fx.param is not None and 0 <= fx.param <= 0xFF:
                return self._fine_pitch_param_to_bend(fx.param)
        return None

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        delay: int | None = None
        cut: int | None = None
        release: int | None = None
        legato_set: bool | None = None
        for fx in cell.effects:
            if fx is None or fx.param is None:
                continue
            code = fx.code.upper()
            if code == "G":
                delay = fx.param
            elif code == "S":
                cut = fx.param
            elif code == "L":
                release = fx.param
            elif code == "3":
                # FamiTracker 3xx automatic portamento is sticky until 300 / #07 / 1xx / 2xx / Qxy / Rxy.
                legato_set = fx.param > 0
            elif code in ("#07", "1", "2", "Q", "R"):
                legato_set = False
        return _CellNoteControls(
            note_delay=delay,
            note_cut=cut,
            note_release=release,
            legato_set=legato_set,
            hold_instrument=(cell.instrument == FTM_INST_HOLD),
        )

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        sub = self.subsongs[subsong_idx]
        engine_hz = self.effective_engine_hz()
        base_tmp = self.base_tempo()
        tempo = sub.tempo if isinstance(sub, FTMSubsong) else (125 if self._machine == 1 else 150)
        init_hz = engine_hz if tempo == 0 else (0.4 * tempo)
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
            fxs = self._collect_row_effects(sub, order_idx, row)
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

    def export_instrument(self, index: int) -> FTMInstrument:
        """Return a self-contained :class:`FTMInstrument` copy for slot ``index`` (``0..63``).

        Populates :attr:`~FTMInstrument.embedded_sequences` and
        :attr:`~FTMInstrument.embedded_samples` from this song's pools so the
        returned instrument can be serialized directly via ``.to_bytes()`` / ``.save()``.
        """
        import copy

        idx = validate_int(index, min_value=0, max_value=self.MAX_INSTRUMENTS - 1, name="index")
        target = next((ins for ins in self.instruments if ins.index == idx), None)
        if target is None:
            raise IndexError(f"FTMSong has no instrument at slot index {idx}.")
        cloned = copy.deepcopy(target)
        chip_by_type = {1: "2a03", 2: "vrc6", 3: "vrc7", 4: "fds", 5: "n163", 6: "s5b"}
        chip = chip_by_type.get(cloned.inst_type, "2a03")
        seq_lookup = {(s.chip, s.seq_type, s.index): s for s in self.sequences}
        embedded_seqs: dict[int, FTMSequence] = {}
        if cloned.inst_type in (1, 2, 5, 6):
            for seq_type, (enabled, seq_idx) in enumerate(cloned.sequences[:5]):
                if enabled and (chip, seq_type, seq_idx) in seq_lookup:
                    embedded_seqs[seq_type] = copy.deepcopy(seq_lookup[(chip, seq_type, seq_idx)])
        cloned.embedded_sequences = embedded_seqs
        if cloned.inst_type == 1:
            used_samples = {smp_1based - 1 for smp_1based, _, _ in cloned.dpcm_keymap.values() if smp_1based > 0}
            smp_lookup = {s.index: s for s in self.samples}
            cloned.embedded_samples = [
                copy.deepcopy(smp_lookup[s_idx]) for s_idx in sorted(used_samples) if s_idx in smp_lookup
            ]
        return cloned

    def import_instrument(self, inst: FTMInstrument, *, index: int | None = None) -> int:
        """Import an :class:`FTMInstrument` (and its embedded sequences/DPCM samples) into this song.

        Allocates or deduplicates sequence and DPCM sample pool slots automatically,
        updates the imported instrument's references, and returns its 0-based slot index.
        """
        import copy

        if not isinstance(inst, FTMInstrument):
            raise TypeError(f"Expected FTMInstrument, got {type(inst).__name__}.")
        existing_slots = {ins.index for ins in self.instruments}
        if index is None:
            free = next((i for i in range(self.MAX_INSTRUMENTS) if i not in existing_slots), None)
            if free is None:
                raise ValueError(f"FTMSong has no free instrument slots (max {self.MAX_INSTRUMENTS}).")
            slot = free
        else:
            slot = validate_int(index, min_value=0, max_value=self.MAX_INSTRUMENTS - 1, name="index")

        cloned = copy.deepcopy(inst)
        cloned.index = slot
        chip_by_type = {1: "2a03", 2: "vrc6", 3: "vrc7", 4: "fds", 5: "n163", 6: "s5b"}
        chip = chip_by_type.get(cloned.inst_type, "2a03")

        # Stage new sequences and samples before mutating song pools (atomic on capacity failure)
        pending_seqs: list[FTMSequence] = []
        if cloned.embedded_sequences:
            new_bindings = list(cloned.sequences)
            while len(new_bindings) < 5:
                new_bindings.append((False, 0))
            for seq_type, seq in sorted(cloned.embedded_sequences.items()):
                if not (0 <= seq_type < 5):
                    continue
                match = next(
                    (
                        s
                        for s in (*self.sequences, *pending_seqs)
                        if s.chip == chip
                        and s.seq_type == seq_type
                        and s.loop == seq.loop
                        and s.release == seq.release
                        and s.setting == seq.setting
                        and s.data == seq.data
                    ),
                    None,
                )
                if match is not None:
                    new_bindings[seq_type] = (True, match.index)
                else:
                    used_seq_ids = {
                        s.index for s in (*self.sequences, *pending_seqs) if s.chip == chip and s.seq_type == seq_type
                    }
                    free_seq = next((i for i in range(128) if i not in used_seq_ids), None)
                    if free_seq is None:
                        raise ValueError(f"FTMSong has no free {chip} sequence slot for seq_type={seq_type}.")
                    new_seq = copy.deepcopy(seq)
                    new_seq.index = free_seq
                    new_seq.seq_type = seq_type
                    new_seq.chip = chip
                    pending_seqs.append(new_seq)
                    new_bindings[seq_type] = (True, free_seq)
            cloned.sequences = new_bindings

        pending_samples: list[FTMDPCMSample] = []
        if cloned.inst_type == 1 and cloned.embedded_samples:
            old_to_new_1based: dict[int, int] = {}
            for smp in cloned.embedded_samples:
                raw_b = smp.encoded_dpcm_bytes()
                existing = next(
                    (s for s in (*self.samples, *pending_samples) if s.name == smp.name and s.encoded_dpcm_bytes() == raw_b),
                    None,
                )
                if existing is not None:
                    old_to_new_1based[smp.index + 1] = existing.index + 1
                else:
                    used_smp_ids = {s.index for s in (*self.samples, *pending_samples)}
                    free_smp = next((i for i in range(64) if i not in used_smp_ids), None)
                    if free_smp is None:
                        raise ValueError("FTMSong has no free DPCM sample slots (max 64).")
                    new_smp = copy.deepcopy(smp)
                    new_smp.index = free_smp
                    pending_samples.append(new_smp)
                    old_to_new_1based[smp.index + 1] = free_smp + 1
            if old_to_new_1based:
                cloned.dpcm_keymap = {
                    note: (old_to_new_1based.get(s1, s1), pitch, delta)
                    for note, (s1, pitch, delta) in cloned.dpcm_keymap.items()
                }

        # Commit atomically
        self.sequences.extend(pending_seqs)
        self.samples.extend(pending_samples)
        if chip == "s5b" and (pending_seqs or any(s.chip == "s5b" for s in self.sequences)) and self.variant == "ftm":
            self.variant = "0cc"
            self.tracker = "0CC-FamiTracker"
        cloned.embedded_sequences = {}
        cloned.embedded_samples = []
        self.instruments = [ins for ins in self.instruments if ins.index != slot]
        self.instruments.append(cloned)
        self.instruments.sort(key=lambda ins: ins.index)
        return slot

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
    ) -> None:
        raw = self._read_source_bytes(source, filename=filename)
        hint = _io.detection_name(source, filename)
        load_ftm_into(self, raw, filename=hint)

    def to_bytes(self) -> bytes:
        return serialize_ftm(self)
