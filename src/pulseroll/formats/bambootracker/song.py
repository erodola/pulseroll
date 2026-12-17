"""BambooTracker (``.btm``) NEC PC-98 YM2608 (OPNA) song model."""

from __future__ import annotations

import os
from typing import Any, BinaryIO

from ..._validation import validate_int
from ...effects import Effect
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls
from ...timing import LoopRules, TimingEvent, TimingSetup
from ...types import Cell, OrderMatrix
from ...views import CellView
from .codec import load_btm_into, serialize_btm
from .effects import BTM_GLOBAL_EFFECTS, _btm_tempo_tick_hz, decode_btm_effect, extract_btm_timing_events
from .instruments import (
    BTM_FM3_EXPANDED_CHANNEL_NAMES,
    BTM_MIXER_UNSPECIFIED,
    BTM_SONG_FM3_EXPANDED,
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
    _EFFECT_DECODER = staticmethod(decode_btm_effect)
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

    def remove_subsong(self, idx: int) -> None:
        """Remove subsong ``idx`` and detach it from this song's highlight synchronization."""
        if len(self.subsongs) <= 1:
            raise ValueError("Cannot remove the last remaining subsong.")
        target = validate_int(idx, min_value=0, max_value=len(self.subsongs) - 1, name="subsong")
        removed = self.subsongs[target]
        super().remove_subsong(target)
        if isinstance(removed, BTMSubsong):
            removed._owner = None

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
        self._remap_track_instruments(lambda ins: remap.get(ins) if ins in existing_ids else ins)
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

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx, channel
        return "YM2608"

    def _instrument_slot(self, list_idx: int, inst: Any) -> int:
        return inst.index if isinstance(inst, BTMInstrument) else list_idx

    def _sample_slot(self, list_idx: int, sample: Any) -> int:
        return sample.index if isinstance(sample, BTMADPCMSample) else list_idx

    def _is_percussion_channel(self, subsong_idx: int, channel: int) -> bool:
        sub = self.subsongs[subsong_idx]
        n_fm = 9 if (isinstance(sub, BTMSubsong) and sub.song_type == BTM_SONG_FM3_EXPANDED) else 6
        return n_fm + 3 <= channel < n_fm + 9

    def _gm_percussion_key(self, subsong_idx: int, channel: int, pitch: int) -> int:
        sub = self.subsongs[subsong_idx]
        n_fm = 9 if (isinstance(sub, BTMSubsong) and sub.song_type == BTM_SONG_FM3_EXPANDED) else 6
        idx = channel - (n_fm + 3)
        if 0 <= idx < 6:
            return (36, 38, 49, 42, 45, 37)[idx]  # BD, SD, TOP, HH, TOM, RIM
        return pitch

    def _extract_midi_pitch_bend(self, ev: NoteEvent) -> int | None:
        for fx in reversed(ev.effects):
            if fx.code.upper() == "0P" and fx.param is not None and 0 <= fx.param <= 0xFF:
                return self._fine_pitch_param_to_bend(fx.param)
        return None

    def _normalize_midi_volume(self, subsong_idx: int, channel: int, volume: int, scale: int) -> int:
        del scale
        sub = self.subsongs[subsong_idx]
        n_fm = 9 if (isinstance(sub, BTMSubsong) and sub.song_type == BTM_SONG_FM3_EXPANDED) else 6
        if channel < n_fm:
            # YM2608 FM channel volume is attenuation (0x00 loudest .. 0x7F silent).
            return max(0, min(127, 127 - min(127, max(0, volume))))
        if channel < n_fm + 3:
            # SSG channels use 0..15 amplitude.
            return max(0, min(127, round((min(15, max(0, volume)) / 15.0) * 127.0)))
        if channel < n_fm + 9:
            # Rhythm channels use 0..31 amplitude.
            return max(0, min(127, round((min(31, max(0, volume)) / 31.0) * 127.0)))
        # ADPCM channel uses 0..255 amplitude.
        return max(0, min(127, round((min(255, max(0, volume)) / 255.0) * 127.0)))

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        delay: int | None = None
        cut: int | None = None
        release: int | None = None
        tone_porta = False
        for fx in cell.effects:
            if fx is None or fx.param is None:
                continue
            code = fx.code.upper()
            if code == "0G":
                delay = fx.param
            elif code == "ES":
                cut = fx.param
            elif code == "0S":
                release = fx.param
            elif code == "03":
                tone_porta = fx.param > 0
        return _CellNoteControls(
            note_delay=delay,
            note_cut=cut,
            note_release=release,
            tone_portamento=tone_porta,
        )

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
            fxs = self._collect_row_effects(sub, order_idx, row)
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
                jump_out_of_range_restarts=False,
                halt_stops_immediately=True,
                stop_at_order_end=False,
                ignore_out_of_range_jump=True,
                ignore_out_of_range_break=True,
                sequential_flow_override=True,
            ),
            state_key=lambda: (state["tempo"], state["speed"], state["in_groove"]),
        )

    def export_instrument(self, index: int) -> BTMInstrument:
        """Return a self-contained :class:`BTMInstrument` copy for slot ``index`` (``0..127``).

        Populates :attr:`~BTMInstrument.embedded_properties` and
        :attr:`~BTMInstrument.embedded_samples` from this song's ``properties``
        and ``samples`` pools so the returned instrument can be saved directly as ``.bti``.
        """
        import copy

        from .instruments import (
            BTM_INST_ADPCM,
            BTM_INST_DRUMKIT,
            BTM_INST_FM,
            BTM_INST_SSG,
            PROP_ADPCM_ARPEGGIO,
            PROP_ADPCM_ENVELOPE,
            PROP_ADPCM_PAN,
            PROP_ADPCM_PITCH,
            PROP_FM_ARPEGGIO,
            PROP_FM_OPSEQ_START,
            PROP_FM_PAN,
            PROP_FM_PITCH,
            PROP_SSG_ARPEGGIO,
            PROP_SSG_ENVELOPE,
            PROP_SSG_PITCH,
            PROP_SSG_TONE_NOISE,
            PROP_SSG_WAVEFORM,
        )

        idx = validate_int(index, min_value=0, max_value=MAX_BTM_INSTRUMENTS - 1, name="index")
        target = next((ins for ins in self.instruments if ins.index == idx), None)
        if target is None:
            raise IndexError(f"BambooTrackerSong has no instrument at slot index {idx}.")
        cloned = copy.deepcopy(target)
        props = BTMProperties()
        embedded_samples: list[BTMADPCMSample] = []
        smp_lookup = {s.index: s for s in self.samples}

        if cloned.inst_type == BTM_INST_FM:
            if cloned.env_idx in self.properties.fm_envelopes:
                props.fm_envelopes[cloned.env_idx] = copy.deepcopy(self.properties.fm_envelopes[cloned.env_idx])
            if cloned.lfo_enabled and cloned.lfo_idx in self.properties.fm_lfos:
                props.fm_lfos[cloned.lfo_idx] = copy.deepcopy(self.properties.fm_lfos[cloned.lfo_idx])
            for op_i in range(38):
                if cloned.opseq_enabled[op_i]:
                    key = (PROP_FM_OPSEQ_START + op_i, cloned.opseq_idx[op_i])
                    if key in self.properties.sequences:
                        props.sequences[key] = copy.deepcopy(self.properties.sequences[key])
            for slot in range(5):
                if cloned.arp_enabled[slot]:
                    key = (PROP_FM_ARPEGGIO, cloned.arp_idx[slot])
                    if key in self.properties.sequences:
                        props.sequences[key] = copy.deepcopy(self.properties.sequences[key])
                if cloned.pitch_enabled[slot]:
                    key = (PROP_FM_PITCH, cloned.pitch_idx[slot])
                    if key in self.properties.sequences:
                        props.sequences[key] = copy.deepcopy(self.properties.sequences[key])
            if cloned.pan_enabled:
                key = (PROP_FM_PAN, cloned.pan_idx)
                if key in self.properties.sequences:
                    props.sequences[key] = copy.deepcopy(self.properties.sequences[key])
        elif cloned.inst_type == BTM_INST_SSG:
            for enabled, pid, s_idx in (
                (cloned.ssg_wave_enabled, PROP_SSG_WAVEFORM, cloned.ssg_wave_idx),
                (cloned.ssg_tn_enabled, PROP_SSG_TONE_NOISE, cloned.ssg_tn_idx),
                (cloned.ssg_env_enabled, PROP_SSG_ENVELOPE, cloned.ssg_env_idx),
                (cloned.ssg_arp_enabled, PROP_SSG_ARPEGGIO, cloned.ssg_arp_idx),
                (cloned.ssg_pitch_enabled, PROP_SSG_PITCH, cloned.ssg_pitch_idx),
            ):
                if enabled and (pid, s_idx) in self.properties.sequences:
                    props.sequences[(pid, s_idx)] = copy.deepcopy(self.properties.sequences[(pid, s_idx)])
        elif cloned.inst_type == BTM_INST_ADPCM:
            if cloned.adpcm_sample_idx in smp_lookup:
                embedded_samples.append(copy.deepcopy(smp_lookup[cloned.adpcm_sample_idx]))
            for enabled, pid, s_idx in (
                (cloned.adpcm_env_enabled, PROP_ADPCM_ENVELOPE, cloned.adpcm_env_idx),
                (cloned.adpcm_arp_enabled, PROP_ADPCM_ARPEGGIO, cloned.adpcm_arp_idx),
                (cloned.adpcm_pitch_enabled, PROP_ADPCM_PITCH, cloned.adpcm_pitch_idx),
                (cloned.adpcm_pan_enabled, PROP_ADPCM_PAN, cloned.adpcm_pan_idx),
            ):
                if enabled and (pid, s_idx) in self.properties.sequences:
                    props.sequences[(pid, s_idx)] = copy.deepcopy(self.properties.sequences[(pid, s_idx)])
        elif cloned.inst_type == BTM_INST_DRUMKIT:
            seen_smps: set[int] = set()
            for entry in cloned.drumkit:
                if entry.sample_idx not in seen_smps and entry.sample_idx in smp_lookup:
                    seen_smps.add(entry.sample_idx)
                    embedded_samples.append(copy.deepcopy(smp_lookup[entry.sample_idx]))

        cloned.embedded_properties = props
        cloned.embedded_samples = embedded_samples
        return cloned

    def import_instrument(self, inst: BTMInstrument, *, index: int | None = None) -> int:
        """Import a :class:`BTMInstrument` (and any embedded properties/samples) into this song.

        Allocates free ``INSTPROP`` and ADPCM sample indices automatically,
        remaps the imported instrument's references, and returns its 0-based slot index.
        """
        import copy

        from .instruments import (
            BTM_INST_ADPCM,
            BTM_INST_DRUMKIT,
            BTM_INST_FM,
            BTM_INST_SSG,
            PROP_ADPCM_ARPEGGIO,
            PROP_ADPCM_ENVELOPE,
            PROP_ADPCM_PAN,
            PROP_ADPCM_PITCH,
            PROP_FM_ARPEGGIO,
            PROP_FM_OPSEQ_START,
            PROP_FM_PAN,
            PROP_FM_PITCH,
            PROP_SSG_ARPEGGIO,
            PROP_SSG_ENVELOPE,
            PROP_SSG_PITCH,
            PROP_SSG_TONE_NOISE,
            PROP_SSG_WAVEFORM,
            BTMFMEnvelope,
            BTMFMLFO,
            BTMSequence,
        )

        if not isinstance(inst, BTMInstrument):
            raise TypeError(f"Expected BTMInstrument, got {type(inst).__name__}.")
        existing_slots = {ins.index for ins in self.instruments}
        if index is None:
            free = next((i for i in range(MAX_BTM_INSTRUMENTS) if i not in existing_slots), None)
            if free is None:
                raise ValueError(f"BambooTrackerSong has no free instrument slots (max {MAX_BTM_INSTRUMENTS}).")
            slot = free
        else:
            slot = validate_int(index, min_value=0, max_value=MAX_BTM_INSTRUMENTS - 1, name="index")

        cloned = copy.deepcopy(inst)
        cloned.index = slot
        props = cloned.embedded_properties
        # Stage all pool additions so capacity errors never leak orphaned entries (atomic import)
        pending_envs: dict[int, BTMFMEnvelope] = {}
        pending_lfos: dict[int, BTMFMLFO] = {}
        pending_seqs: dict[tuple[int, int], BTMSequence] = {}
        pending_samples: list[BTMADPCMSample] = []
        seq_remap: dict[tuple[int, int], int] = {}

        def _alloc_seq(pid: int, old_idx: int) -> int:
            if (pid, old_idx) in seq_remap:
                return seq_remap[(pid, old_idx)]
            if props is None or (pid, old_idx) not in props.sequences:
                return old_idx
            used = {k[1] for k in self.properties.sequences if k[0] == pid} | {
                k[1] for k in pending_seqs if k[0] == pid
            }
            free_i = next((i for i in range(128) if i not in used), None)
            if free_i is None:
                raise ValueError(f"BambooTrackerSong has no free INSTPROP 0x{pid:02X} slots (max 128).")
            seq = copy.deepcopy(props.sequences[(pid, old_idx)])
            seq.index = free_i
            pending_seqs[(pid, free_i)] = seq
            seq_remap[(pid, old_idx)] = free_i
            return free_i

        if props is not None:
            if cloned.inst_type == BTM_INST_FM:
                if cloned.env_idx in props.fm_envelopes:
                    used_envs = set(self.properties.fm_envelopes) | set(pending_envs)
                    free_env = next((i for i in range(128) if i not in used_envs), None)
                    if free_env is None:
                        raise ValueError("BambooTrackerSong has no free FM envelope slots (max 128).")
                    env = copy.deepcopy(props.fm_envelopes[cloned.env_idx])
                    env.index = free_env
                    pending_envs[free_env] = env
                    cloned.env_idx = free_env
                if cloned.lfo_enabled and cloned.lfo_idx in props.fm_lfos:
                    used_lfos = set(self.properties.fm_lfos) | set(pending_lfos)
                    free_lfo = next((i for i in range(128) if i not in used_lfos), None)
                    if free_lfo is None:
                        raise ValueError("BambooTrackerSong has no free FM LFO slots (max 128).")
                    lfo = copy.deepcopy(props.fm_lfos[cloned.lfo_idx])
                    lfo.index = free_lfo
                    pending_lfos[free_lfo] = lfo
                    cloned.lfo_idx = free_lfo
                for op_i in range(38):
                    if cloned.opseq_enabled[op_i]:
                        cloned.opseq_idx[op_i] = _alloc_seq(PROP_FM_OPSEQ_START + op_i, cloned.opseq_idx[op_i])
                for s_i in range(5):
                    if cloned.arp_enabled[s_i]:
                        cloned.arp_idx[s_i] = _alloc_seq(PROP_FM_ARPEGGIO, cloned.arp_idx[s_i])
                    if cloned.pitch_enabled[s_i]:
                        cloned.pitch_idx[s_i] = _alloc_seq(PROP_FM_PITCH, cloned.pitch_idx[s_i])
                if cloned.pan_enabled:
                    cloned.pan_idx = _alloc_seq(PROP_FM_PAN, cloned.pan_idx)
            elif cloned.inst_type == BTM_INST_SSG:
                if cloned.ssg_wave_enabled:
                    cloned.ssg_wave_idx = _alloc_seq(PROP_SSG_WAVEFORM, cloned.ssg_wave_idx)
                if cloned.ssg_tn_enabled:
                    cloned.ssg_tn_idx = _alloc_seq(PROP_SSG_TONE_NOISE, cloned.ssg_tn_idx)
                if cloned.ssg_env_enabled:
                    cloned.ssg_env_idx = _alloc_seq(PROP_SSG_ENVELOPE, cloned.ssg_env_idx)
                if cloned.ssg_arp_enabled:
                    cloned.ssg_arp_idx = _alloc_seq(PROP_SSG_ARPEGGIO, cloned.ssg_arp_idx)
                if cloned.ssg_pitch_enabled:
                    cloned.ssg_pitch_idx = _alloc_seq(PROP_SSG_PITCH, cloned.ssg_pitch_idx)
            elif cloned.inst_type == BTM_INST_ADPCM:
                if cloned.adpcm_env_enabled:
                    cloned.adpcm_env_idx = _alloc_seq(PROP_ADPCM_ENVELOPE, cloned.adpcm_env_idx)
                if cloned.adpcm_arp_enabled:
                    cloned.adpcm_arp_idx = _alloc_seq(PROP_ADPCM_ARPEGGIO, cloned.adpcm_arp_idx)
                if cloned.adpcm_pitch_enabled:
                    cloned.adpcm_pitch_idx = _alloc_seq(PROP_ADPCM_PITCH, cloned.adpcm_pitch_idx)
                if cloned.adpcm_pan_enabled:
                    cloned.adpcm_pan_idx = _alloc_seq(PROP_ADPCM_PAN, cloned.adpcm_pan_idx)
        elif cloned.inst_type == BTM_INST_FM and cloned.env_idx not in self.properties.fm_envelopes:
            # Ensure freshly constructed FM instruments without embedded_properties don't leave a dangling env_idx
            free_env = next((i for i in range(128) if i not in self.properties.fm_envelopes), None)
            if free_env is None:
                raise ValueError("BambooTrackerSong has no free FM envelope slots (max 128).")
            pending_envs[free_env] = BTMFMEnvelope(index=free_env)
            cloned.env_idx = free_env

        if cloned.embedded_samples:
            smp_remap: dict[int, int] = {}
            for smp in cloned.embedded_samples:
                raw_b = smp.raw_adpcm_bytes()
                existing = next(
                    (
                        s
                        for s in (*self.samples, *pending_samples)
                        if s.root_key == smp.root_key
                        and s.root_delta_n == smp.root_delta_n
                        and s.repeat == smp.repeat
                        and s.repeat_begin == smp.repeat_begin
                        and s.repeat_end == smp.repeat_end
                        and s.raw_adpcm_bytes() == raw_b
                    ),
                    None,
                )
                if existing is not None:
                    smp_remap[smp.index] = existing.index
                else:
                    used_s = {s.index for s in (*self.samples, *pending_samples)}
                    free_s = next((i for i in range(128) if i not in used_s), None)
                    if free_s is None:
                        raise ValueError("BambooTrackerSong has no free ADPCM sample slots (max 128).")
                    new_smp = copy.deepcopy(smp)
                    new_smp.index = free_s
                    pending_samples.append(new_smp)
                    smp_remap[smp.index] = free_s
            if cloned.inst_type == BTM_INST_ADPCM and cloned.adpcm_sample_idx in smp_remap:
                cloned.adpcm_sample_idx = smp_remap[cloned.adpcm_sample_idx]
            elif cloned.inst_type == BTM_INST_DRUMKIT:
                for entry in cloned.drumkit:
                    if entry.sample_idx in smp_remap:
                        entry.sample_idx = smp_remap[entry.sample_idx]

        # Commit atomically
        self.properties.fm_envelopes.update(pending_envs)
        self.properties.fm_lfos.update(pending_lfos)
        self.properties.sequences.update(pending_seqs)
        self.samples.extend(pending_samples)
        cloned.embedded_properties = None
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
        data = self._read_source_bytes(source, filename=filename)
        load_btm_into(self, data)

    def to_bytes(self) -> bytes:
        return serialize_btm(self)
