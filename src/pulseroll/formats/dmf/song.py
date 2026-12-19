"""DMFSong: format-faithful DefleMask (.dmf) chip-tracker song handler."""

from __future__ import annotations

import os
from typing import BinaryIO

from ..._validation import HEX_DIGITS_UPPER, parse_note, semitone_to_note, validate_bool, validate_int
from ...effects import Effect
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls
from ...timing import LoopRules, TimingEvent, TimingSetup
from ...types import Cell, Subsong
from ...views import CellView
from .codec import (
    CANONICAL_DMF_VERSION,
    _compute_dmf_timing,
    load_dmf_into,
    serialize_dmf,
)
from .effects import DMF_GLOBAL_EFFECTS, decode_dmf_effect, extract_dmf_timing_events
from .instruments import DMFInstrument, DMFSample, DMFWavetable
from .systems import (
    DMF_SYSTEM_ARCADE,
    DMF_SYSTEM_C64_6581,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_GENESIS_EXT,
    DMF_SYSTEM_MSX2,
    DMF_SYSTEM_NEOGEO,
    DMF_SYSTEM_NEOGEO_EXT,
    DMF_SYSTEM_NES,
    DMF_SYSTEM_NES_FDS,
    DMF_SYSTEM_NES_VRC7,
    DMF_SYSTEM_PCE,
    DMF_SYSTEM_SMS,
    DMF_SYSTEM_SMS_OPLL,
    DMF_SYSTEM_YMU759,
    DMF_SYSTEMS,
    get_dmf_system,
)

__all__ = ["DMFSong"]


class DMFSong(Song):
    """DefleMask (``.dmf``) multi-system tracker module."""

    FORMAT_NAME = "dmf"
    FILE_EXTENSIONS = (".dmf",)
    MAX_EFFECT_COLUMNS = 4
    EFFECT_CODE_WIDTH = 2
    ALLOW_MISSING_EFFECT_PARAM = True
    MIN_SEMITONE = -60   # C--5
    MAX_SEMITONE = 119   # B-9
    ALLOWED_SPECIAL_NOTES = frozenset({"off", "release", "macro_release"})
    MIN_VOLUME = 0
    MAX_VOLUME = 255
    GLOBAL_EFFECT_CODES = DMF_GLOBAL_EFFECTS
    _EFFECT_DECODER = staticmethod(decode_dmf_effect)
    MAX_INSTRUMENTS = 128
    _DIFF_SKIP = frozenset({"format_version", "compressed", "arp_len"})
    _DIFF_PROPERTIES = (
        "time_base",
        "tick_time_1",
        "tick_time_2",
        "frames_mode",
        "custom_hz_enabled",
        "custom_hz",
    )

    def __init__(
        self,
        *,
        system_id: int = DMF_SYSTEM_GENESIS,
        n_rows: int = 64,
        title: str = "",
        author: str = "",
        time_base: int = 0,
        tick_time_1: int = 6,
        tick_time_2: int = 6,
        frames_mode: int = 1,
        custom_hz_enabled: bool = False,
        custom_hz: int = 60,
        compressed: bool = True,
    ) -> None:
        sys_id = validate_int(system_id, min_value=0, max_value=255, name="system_id")
        sys_info = get_dmf_system(sys_id)
        if sys_info is None:
            valid = ", ".join(f"0x{k:02X}" for k in sorted(DMF_SYSTEMS))
            raise ValueError(f"Unknown DefleMask system_id 0x{sys_id:02X} (known: {valid}).")
        rows = validate_int(n_rows, min_value=1, max_value=256, name="n_rows")
        tb = validate_int(time_base, min_value=0, max_value=255, name="time_base")
        t1 = validate_int(tick_time_1, min_value=1, max_value=255, name="tick_time_1")
        t2 = validate_int(tick_time_2, min_value=1, max_value=255, name="tick_time_2")
        fm = validate_int(frames_mode, min_value=0, max_value=1, name="frames_mode")
        chz_en = validate_bool(custom_hz_enabled, name="custom_hz_enabled")
        chz = validate_int(custom_hz, min_value=1, max_value=999, name="custom_hz")
        comp = validate_bool(compressed, name="compressed")

        tick_hz, speeds = _compute_dmf_timing(sys_id, tb, t1, t2, fm, chz_en, chz)

        super().__init__(
            n_channels=sys_info.n_channels,
            n_rows=rows,
            title=title,
            author=author,
            system=sys_info.name,
            tracker="DefleMask",
            tick_hz=tick_hz,
            speeds=speeds,
        )
        self.subsongs = [
            Subsong(
                sys_info.n_channels,
                n_rows=rows,
                tick_hz=tick_hz,
                speeds=speeds,
                channel_names=list(sys_info.channel_names),
                max_track_idx=127,
            )
        ]
        self.format_version: int = max(CANONICAL_DMF_VERSION, sys_info.min_save_version)
        self.compressed: bool = comp
        self.system_id: int = sys_id
        self._time_base: int = tb
        self._tick_time_1: int = t1
        self._tick_time_2: int = t2
        self._frames_mode: int = fm
        self._custom_hz_enabled: bool = chz_en
        self._custom_hz: int = chz
        self.arp_len: int = 1
        self.ymu_metadata: dict[str, str] = {}
        self.pattern_names: dict[tuple[int, int], str] = {}
        self.instruments: list[DMFInstrument] = []
        self.wavetables: list[DMFWavetable] = []
        self.samples: list[DMFSample] = []

    def _sync_subsong_timing(self) -> None:
        if not self.subsongs:
            return
        hz, speeds = _compute_dmf_timing(
            self.system_id,
            self._time_base,
            self._tick_time_1,
            self._tick_time_2,
            self._frames_mode,
            self._custom_hz_enabled,
            self._custom_hz,
        )
        self.subsongs[0].tick_hz = hz
        self.subsongs[0].speeds = speeds

    @property
    def time_base(self) -> int:
        """DefleMask speed multiplier base (effective ticks per row = ``tick_time * (time_base + 1)``)."""
        return self._time_base

    @time_base.setter
    def time_base(self, value: int) -> None:
        self._time_base = validate_int(value, min_value=0, max_value=255, name="time_base")
        self._sync_subsong_timing()

    @property
    def tick_time_1(self) -> int:
        """Even-row tick speed before ``(time_base + 1)`` scaling."""
        return self._tick_time_1

    @tick_time_1.setter
    def tick_time_1(self, value: int) -> None:
        self._tick_time_1 = validate_int(value, min_value=1, max_value=255, name="tick_time_1")
        self._sync_subsong_timing()

    @property
    def tick_time_2(self) -> int:
        """Odd-row tick speed before ``(time_base + 1)`` scaling."""
        return self._tick_time_2

    @tick_time_2.setter
    def tick_time_2(self, value: int) -> None:
        self._tick_time_2 = validate_int(value, min_value=1, max_value=255, name="tick_time_2")
        self._sync_subsong_timing()

    @property
    def frames_mode(self) -> int:
        """Base region clock mode (``0`` = PAL 50 Hz, ``1`` = NTSC 60 Hz)."""
        return self._frames_mode

    @frames_mode.setter
    def frames_mode(self, value: int) -> None:
        self._frames_mode = validate_int(value, min_value=0, max_value=1, name="frames_mode")
        self._sync_subsong_timing()

    @property
    def custom_hz_enabled(self) -> bool:
        """Whether :attr:`custom_hz` overrides :attr:`frames_mode`."""
        return self._custom_hz_enabled

    @custom_hz_enabled.setter
    def custom_hz_enabled(self, value: bool) -> None:
        self._custom_hz_enabled = validate_bool(value, name="custom_hz_enabled")
        self._sync_subsong_timing()

    @property
    def custom_hz(self) -> int:
        """Custom playback tick rate in Hz (1..999) used when :attr:`custom_hz_enabled` is ``True``."""
        return self._custom_hz

    @custom_hz.setter
    def custom_hz(self, value: int) -> None:
        self._custom_hz = validate_int(value, min_value=1, max_value=999, name="custom_hz")
        self._sync_subsong_timing()

    def add_subsong(self, name: str = "") -> int:
        raise NotImplementedError("DefleMask (.dmf) supports only one subsong.")

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        if fx.code == "..":
            if fx.param is None:
                raise ValueError("DefleMask effect cannot have both empty code ('..') and empty parameter.")
            return fx
        if len(fx.code) != 2 or not all(ch in HEX_DIGITS_UPPER for ch in fx.code):
            raise ValueError(f"DefleMask effect code must be 2 uppercase hex digits or '..', got {fx.code!r}.")
        return fx

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx
        sid = self.system_id
        if sid == DMF_SYSTEM_GENESIS:  # Genesis: FM 1..6, PSG 1..3 + Noise
            return "SN76489" if channel >= 6 else "YM2612"
        if sid == DMF_SYSTEM_GENESIS_EXT:  # Genesis Ext. Ch3: 9 FM ch, PSG 1..3 + Noise
            return "SN76489" if channel >= 9 else "YM2612"
        if sid == DMF_SYSTEM_SMS:
            return "SN76489"
        if sid == DMF_SYSTEM_SMS_OPLL:  # SMS + OPLL: PSG 1..3 + Noise (0..3), YM2413 FM 1..9 (4..12)
            return "YM2413" if channel >= 4 else "SN76489"
        if sid == DMF_SYSTEM_GB:
            return "Game Boy"
        if sid == DMF_SYSTEM_PCE:
            return "HuC6280"
        if sid == DMF_SYSTEM_NES:
            return "2A03"
        if sid == DMF_SYSTEM_NES_VRC7:  # NES + VRC7: 2A03 (0..4), VRC7 FM 1..6 (5..10)
            return "VRC7" if channel >= 5 else "2A03"
        if sid == DMF_SYSTEM_NES_FDS:  # NES + FDS: 2A03 (0..4), FDS (5)
            return "FDS" if channel >= 5 else "2A03"
        if sid in (DMF_SYSTEM_C64_8580, DMF_SYSTEM_C64_6581):
            return "SID"
        if sid == DMF_SYSTEM_ARCADE:  # Arcade: YM2151 FM 1..8 (0..7), SegaPCM 1..5 (8..12)
            return "SegaPCM" if channel >= 8 else "YM2151"
        if sid in (DMF_SYSTEM_NEOGEO, DMF_SYSTEM_NEOGEO_EXT):
            return "YM2610"
        if sid == DMF_SYSTEM_MSX2:  # MSX2: AY-3-8910 PSG 1..3 (0..2), Konami SCC 1..5 (3..7)
            return "SCC" if channel >= 3 else "AY-3-8910"
        if sid == DMF_SYSTEM_YMU759:
            return "YMU759"
        return self.system or None

    def _normalize_midi_volume(self, subsong_idx: int, channel: int, volume: int, scale: int) -> int:
        del subsong_idx
        sid = self.system_id
        ceiling: int | None = None
        if sid == DMF_SYSTEM_GENESIS:
            ceiling = 15 if channel >= 6 else 127
        elif sid == DMF_SYSTEM_GENESIS_EXT:
            ceiling = 15 if channel >= 9 else 127
        elif sid in (
            DMF_SYSTEM_SMS,
            DMF_SYSTEM_SMS_OPLL,
            DMF_SYSTEM_GB,
            DMF_SYSTEM_NES,
            DMF_SYSTEM_NES_VRC7,
            DMF_SYSTEM_C64_8580,
            DMF_SYSTEM_C64_6581,
            DMF_SYSTEM_MSX2,
        ):
            ceiling = 15
        elif sid == DMF_SYSTEM_PCE:
            ceiling = 31
        elif sid == DMF_SYSTEM_NES_FDS:
            ceiling = 32 if channel >= 5 else 15
        elif sid in (DMF_SYSTEM_YMU759, DMF_SYSTEM_ARCADE):
            ceiling = 127
        elif sid == DMF_SYSTEM_NEOGEO:
            ceiling = 127 if channel < 4 else (15 if channel < 7 else 31)
        elif sid == DMF_SYSTEM_NEOGEO_EXT:
            ceiling = 127 if channel < 7 else (15 if channel < 10 else 31)
        eff_scale = scale if ceiling is None else ceiling
        return super()._normalize_midi_volume(0, channel, volume, eff_scale)

    def _resolve_event_pitch(
        self,
        subsong_idx: int,
        channel: int,
        raw_note: str,
        transpose: int,
        instrument: int | None,
    ) -> tuple[str, int | None]:
        del subsong_idx, instrument
        parsed = parse_note(raw_note)
        if parsed is None:
            return raw_note, None
        semi, octave = parsed
        abs_semi = octave * 12 + semi + transpose
        eff_note = semitone_to_note(abs_semi)
        sid = self.system_id
        shift = 0
        if (
            (sid == DMF_SYSTEM_GENESIS and 6 <= channel <= 8)
            or (sid == DMF_SYSTEM_GENESIS_EXT and 9 <= channel <= 11)
            or (sid in (DMF_SYSTEM_SMS, DMF_SYSTEM_SMS_OPLL) and channel < 3)
        ):
            shift = 24  # SN76489 tone channels only (never Noise)
        elif (
            (sid in (DMF_SYSTEM_NES, DMF_SYSTEM_NES_VRC7, DMF_SYSTEM_NES_FDS) and channel in (0, 1))
            or (sid == DMF_SYSTEM_NES_FDS and channel == 5)
            or sid == DMF_SYSTEM_PCE
        ):
            shift = 12  # NES 2A03 Pulse 1 & 2, DMF FDS (+12 st), or PC Engine HuC6280
        elif sid == DMF_SYSTEM_GB and channel == 2:
            shift = -12  # Game Boy Wave CH3
        midi = abs_semi + 12 + shift
        return eff_note, midi if 0 <= midi <= 127 else None

    def _is_percussion_channel(self, subsong_idx: int, channel: int) -> bool:
        del subsong_idx
        sid = self.system_id
        if sid == DMF_SYSTEM_GENESIS:
            return channel == 9
        if sid == DMF_SYSTEM_GENESIS_EXT:
            return channel == 12
        if sid in (DMF_SYSTEM_SMS, DMF_SYSTEM_SMS_OPLL, DMF_SYSTEM_GB):
            return channel == 3
        if sid in (DMF_SYSTEM_NES, DMF_SYSTEM_NES_VRC7, DMF_SYSTEM_NES_FDS):
            return channel in (3, 4)
        return False

    def _extract_midi_pitch_bend(self, ev: NoteEvent) -> int | None:
        for fx in reversed(ev.effects):
            if fx.code.upper() == "E5" and fx.param is not None and 0 <= fx.param <= 0xFF:
                return self._fine_pitch_param_to_bend(fx.param)
        return None

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        delay: int | None = None
        cut: int | None = None
        tone_porta = False
        legato_set: bool | None = None
        for fx in cell.effects:
            if fx is None or fx.code == "..":
                continue
            code = fx.code.upper()
            val = 0 if fx.param is None else fx.param
            if code == "ED":
                delay = val
            elif code == "EC":
                cut = val
            elif code == "EA":
                legato_set = val != 0
            elif code == "03":
                tone_porta = val > 0
            elif code == "05":
                tone_porta = True
        return _CellNoteControls(
            note_delay=delay,
            note_cut=cut,
            tone_portamento=tone_porta,
            legato_set=legato_set,
        )

    def _timing_setup(self, subsong: int) -> TimingSetup:
        _, sub = self._resolve_subsong(subsong)
        n_rows = sub.n_rows
        tick_hz, _ = _compute_dmf_timing(
            self.system_id,
            self._time_base,
            self._tick_time_1,
            self._tick_time_2,
            self._frames_mode,
            self._custom_hz_enabled,
            self._custom_hz,
        )
        scale = 1 if self.system_id == 0x01 else (self._time_base + 1)
        spd1 = max(1, self._tick_time_1 * scale)
        spd2 = max(1, self._tick_time_2 * scale)

        slot_parity = spd1 != spd2
        if not slot_parity:
            all_vals: set[int] = {spd1}
            unpaired_or_mismatch = False
            n_ch = sub.n_channels
            tracks_banks = sub.tracks
            for o in range(sub.n_orders):
                row_speed_fx: dict[int, list[tuple[str, int]]] = {}
                for ch in range(n_ch):
                    tid = sub.orders[o, ch]
                    tr = tracks_banks[ch].get(tid)
                    if tr is None:
                        continue
                    for r, cell in tr.iter_nonempty():
                        if not cell.effects:
                            continue
                        for fx in cell.effects:
                            if fx is None or fx.param is None or fx.param < 1:
                                continue
                            if fx.code in ("09", "0F"):
                                scaled = min(65535, fx.param * scale)
                                all_vals.add(scaled)
                                row_speed_fx.setdefault(r, []).append((fx.code, scaled))
                for items in row_speed_fx.values():
                    v09: int | None = None
                    v0f: int | None = None
                    for code, val in items:
                        if code == "09":
                            v09 = val
                        else:
                            v0f = val
                    if v09 is None or v0f is None or v09 != v0f:
                        unpaired_or_mismatch = True
            slot_parity = len(all_vals) > 1 and unpaired_or_mismatch

        def _rows_for(order_idx: int) -> int:
            del order_idx
            return n_rows

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            fxs = self._collect_row_effects(sub, order_idx, row)
            if not fxs:
                return []
            return extract_dmf_timing_events(
                fxs,
                time_base=0 if self.system_id == 0x01 else self._time_base,
            )

        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=_rows_for,
            row_events=_row_events,
            tick_hz=tick_hz,
            speeds=(spd1, spd2),
            start_order=sub.start_order,
            restart_order=sub.restart_order,
            loop_rules=LoopRules(reset_loops_on_order_change=True),
            slot_parity_sensitive=slot_parity,
        )

    def export_instrument(self, index: int) -> DMFInstrument:
        """Return a standalone deep copy of the instrument at 0-based ``index`` with ``dmp_system`` set."""
        import copy

        from .patch import dmf_system_id_to_dmp_system

        if not self.instruments:
            raise IndexError("DMFSong has no instruments.")
        idx = validate_int(index, min_value=0, name="index")
        if idx >= len(self.instruments):
            raise IndexError(f"DMFSong instrument index {idx} out of range (0..{len(self.instruments) - 1}).")
        cloned = copy.deepcopy(self.instruments[idx])
        if cloned.dmp_system is None:
            cloned.dmp_system = dmf_system_id_to_dmp_system(self.system_id)
        return cloned

    def import_instrument(self, inst: DMFInstrument, *, index: int | None = None) -> int:
        """Import a :class:`DMFInstrument` into this song and return its 0-based slot index."""
        import copy

        if not isinstance(inst, DMFInstrument):
            raise TypeError(f"Expected DMFInstrument, got {type(inst).__name__}.")
        cloned = copy.deepcopy(inst)
        cloned.dmp_system = None
        if index is None:
            if len(self.instruments) >= self.MAX_INSTRUMENTS:
                raise ValueError(f"DMFSong instrument count cannot exceed {self.MAX_INSTRUMENTS}.")
            self.instruments.append(cloned)
            return len(self.instruments) - 1
        idx = validate_int(index, min_value=0, max_value=min(len(self.instruments), self.MAX_INSTRUMENTS - 1), name="index")
        if idx == len(self.instruments):
            self.instruments.append(cloned)
        else:
            self.instruments[idx] = cloned
        return idx

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
    ) -> None:
        raw = self._read_source_bytes(source, filename=filename)
        load_dmf_into(self, raw, max_decompressed_bytes=self._max_decompressed_bytes)

    def to_bytes(self) -> bytes:
        return serialize_dmf(self)
