"""AdLib Tracker II (``.a2m`` v1–v14) DOS OPL2/OPL3 song model."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any, BinaryIO, Literal

if TYPE_CHECKING:
    from ..opl import SBIInstrument

from ..._validation import HEX_DIGITS_UPPER, parse_note, semitone_to_note, validate_bool, validate_int
from ...effects import Effect
from ...song import UNSET, Song
from ...timeline import _CellNoteControls, _SimulatedStep
from ...timing import (
    TimingSetup,
    _check_step_limit,
    _LoopTracker,
    _resolve_order_jump_chain,
)
from ...types import _EMPTY_CELL, Cell, Subsong, Track
from ...views import CellView, PlaybackRowView
from .codec import _INS_4OP_FLAGS_SIZE, _RESERVED_DATA_SIZE, _A2MOrderMatrix, load_a2m_into, serialize_a2m
from .effects import A2M_GLOBAL_EFFECTS, a2m_effect_int_from_code, decode_a2m_effect, validate_a2m_effect
from .instruments import (
    A2M_CANONICAL_VERSION,
    A2M_CHANNEL_NAMES,
    A2M_DEFAULT_CHANNELS,
    A2M_DEFAULT_PATT_LEN,
    A2M_DEFAULT_SPEED,
    A2M_DEFAULT_TEMPO,
    A2M_MAX_CHANNELS,
    A2M_MAX_INSTRUMENTS,
    A2M_MAX_ORDERS,
    A2M_MAX_PATTERNS,
    A2M_MAX_ROWS,
    A2M_PERCUSSION_CHANNEL_NAMES,
    A2MArpeggioTable,
    A2MInstrument,
    A2MVibratoTable,
)

__all__ = ["A2MSong"]


class A2MSong(Song):
    """DOS OPL2/OPL3 AdLib Tracker II (``.a2m``) module supporting versions 1–14.

    Supports 1–20 OPL2/OPL3 channels (including 4-op paired channels and
    5-voice percussion mode), 1–256 rows per pattern, up to 128 whole-pattern
    orders with ``0x80 | target`` jump markers, dual effect columns per cell,
    up to 255 OPL2/OPL3 instruments with FM register macro tables, shared
    arpeggio and vibrato macro tables, fixed-note flags, and canonical v14
    LZH-compressed serialization with verified CRC32 checksums.
    """

    FORMAT_NAME = "a2m"
    FILE_EXTENSIONS = (".a2m",)
    MIN_SEMITONE = 12   # C-1
    MAX_SEMITONE = 108  # C-9
    ALLOWED_SPECIAL_NOTES = frozenset({"off"})
    MAX_INSTRUMENTS = A2M_MAX_INSTRUMENTS
    MIN_VOLUME = None
    MAX_VOLUME = None
    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    GLOBAL_EFFECT_CODES = A2M_GLOBAL_EFFECTS
    _EFFECT_DECODER = staticmethod(decode_a2m_effect)
    IMMUTABLE_SHARED_TRACK_ZERO = False
    MAX_EFFECT_COLUMNS = 2
    _DIFF_PROPERTIES = (
        "tempo",
        "speed",
        "macro_speedup",
        "common_flag",
        "flag_4op",
        "bpm_rows_per_beat",
        "bpm_tempo_finetune",
    )

    def __init__(
        self,
        *,
        n_channels: int = A2M_DEFAULT_CHANNELS,
        n_rows: int = A2M_DEFAULT_PATT_LEN,
        tempo: int = A2M_DEFAULT_TEMPO,
        speed: int = A2M_DEFAULT_SPEED,
        macro_speedup: int = 1,
        common_flag: int = 0,
        flag_4op: int = 0,
        title: str = "",
        author: str = "",
    ) -> None:
        nch = validate_int(n_channels, min_value=1, max_value=A2M_MAX_CHANNELS, name="n_channels")
        nrows = validate_int(n_rows, min_value=1, max_value=A2M_MAX_ROWS, name="n_rows")
        tmp = validate_int(tempo, min_value=1, max_value=255, name="tempo")
        spd = validate_int(speed, min_value=1, max_value=255, name="speed")
        msp = validate_int(macro_speedup, min_value=1, max_value=65535, name="macro_speedup")
        cflag = validate_int(common_flag, min_value=0, max_value=255, name="common_flag")
        f4op = validate_int(flag_4op, min_value=0, max_value=255, name="flag_4op")
        if not isinstance(title, str):
            raise TypeError(f"Expected str for title, got {type(title).__name__}.")
        if not isinstance(author, str):
            raise TypeError(f"Expected str for author, got {type(author).__name__}.")

        super().__init__()
        self.title = title
        self.author = author
        self.system = "DOS OPL2/OPL3 (YM3812/YMF262)"
        self.tracker = "AdLib Tracker II"

        self._source_version: int = A2M_CANONICAL_VERSION
        self._tempo: int = tmp
        self._speed: int = spd
        self._common_flag: int = cflag
        self._macro_speedup: int = msp
        self._flag_4op: int = f4op
        self._bpm_rows_per_beat: int = 4
        self._bpm_tempo_finetune: int = 0

        self.instruments: list[A2MInstrument] = []
        self.arpeggio_tables: dict[int, A2MArpeggioTable] = {}
        self.vibrato_tables: dict[int, A2MVibratoTable] = {}
        self.lock_flags: list[int] = [0] * A2M_MAX_CHANNELS
        self.pattern_names: dict[int, str] = {}
        self.ins_4op_flags: bytes = bytes(_INS_4OP_FLAGS_SIZE)
        self.reserved_data: bytes = bytes(_RESERVED_DATA_SIZE)
        self.order_jumps: dict[int, int] = {}
        self.fixed_note_cells: dict[int, set[tuple[int, int]]] = {}

        perc = bool(cflag & 0x40)
        ch_names = list((A2M_PERCUSSION_CHANNEL_NAMES if perc else A2M_CHANNEL_NAMES)[:nch])
        orders = _A2MOrderMatrix(self.order_jumps, nch, [[0] * nch], max_track_idx=A2M_MAX_PATTERNS - 1)
        sub = Subsong(
            nch,
            n_rows=nrows,
            name="",
            orders=orders,
            shared_track_pool=False,
            effect_columns=[2] * nch,
            tick_hz=18.2 if tmp == 18 else float(tmp),
            speeds=[spd],
            highlight_a=4,
            highlight_b=16,
            channel_names=ch_names,
            supports_transposes=False,
            restart_order=0,
            max_track_idx=A2M_MAX_PATTERNS - 1,
        )
        self.subsongs = [sub]
        self.current_subsong = 0

    def _sync_subsong_timing(self) -> None:
        if self.subsongs:
            self.subsongs[0].tick_hz = 18.2 if self._tempo == 18 else float(self._tempo)
            self.subsongs[0].speeds = [self._speed]

    def _sync_channel_names(self) -> None:
        if self.subsongs:
            sub = self.subsongs[0]
            names = A2M_PERCUSSION_CHANNEL_NAMES if (self._common_flag & 0x40) else A2M_CHANNEL_NAMES
            sub.channel_names = list(names[: sub.n_channels])

    @property
    def source_version(self) -> int:
        """Original ``.a2m`` file format version loaded from disk (``1..14``)."""
        return self._source_version

    @property
    def tempo(self) -> int:
        """Initial IRQ timer tempo in Hz (``1..255``; ``18`` maps to ``18.2`` Hz)."""
        return self._tempo

    @tempo.setter
    def tempo(self, value: int) -> None:
        self._tempo = validate_int(value, min_value=1, max_value=255, name="tempo")
        self._sync_subsong_timing()

    @property
    def speed(self) -> int:
        """Initial ticks per row (``1..255``, synchronized with ``subsong.speeds``)."""
        return self._speed

    @speed.setter
    def speed(self, value: int) -> None:
        self._speed = validate_int(value, min_value=1, max_value=255, name="speed")
        self._sync_subsong_timing()

    @property
    def macro_speedup(self) -> int:
        """FM/arpeggio/vibrato macro timer multiplier (``1..65535``)."""
        return self._macro_speedup

    @macro_speedup.setter
    def macro_speedup(self, value: int) -> None:
        self._macro_speedup = validate_int(value, min_value=1, max_value=65535, name="macro_speedup")

    @property
    def common_flag(self) -> int:
        """AdLib Tracker II ``common_flag`` bitmask (``0..255``)."""
        return self._common_flag

    @common_flag.setter
    def common_flag(self, value: int) -> None:
        self._common_flag = validate_int(value, min_value=0, max_value=255, name="common_flag")
        self._sync_channel_names()

    @property
    def flag_4op(self) -> int:
        """OPL3 4-operator channel-pair connection bitmask (``0..255``, low 6 bits active)."""
        return self._flag_4op

    @flag_4op.setter
    def flag_4op(self, value: int) -> None:
        self._flag_4op = validate_int(value, min_value=0, max_value=255, name="flag_4op")

    @property
    def percussion_mode(self) -> bool:
        """True if OPL3 rhythm/percussion mode (bit 6 of :attr:`common_flag`) is enabled."""
        return bool(self._common_flag & 0x40)

    @percussion_mode.setter
    def percussion_mode(self, value: bool) -> None:
        flag = validate_bool(value, name="percussion_mode")
        if flag:
            self._common_flag |= 0x40
        else:
            self._common_flag &= ~0x40
        self._sync_channel_names()

    @property
    def speed_update(self) -> bool:
        """True if tempo/speed reset on song loop (bit 0 of :attr:`common_flag`)."""
        return bool(self._common_flag & 0x01)

    @speed_update.setter
    def speed_update(self, value: bool) -> None:
        flag = validate_bool(value, name="speed_update")
        if flag:
            self._common_flag |= 0x01
        else:
            self._common_flag &= ~0x01

    @property
    def bpm_rows_per_beat(self) -> int:
        """v14 BPM metadata: rows per beat (``0..255``)."""
        return self._bpm_rows_per_beat

    @bpm_rows_per_beat.setter
    def bpm_rows_per_beat(self, value: int) -> None:
        self._bpm_rows_per_beat = validate_int(value, min_value=0, max_value=255, name="bpm_rows_per_beat")

    @property
    def bpm_tempo_finetune(self) -> int:
        """v14 BPM metadata: signed tempo fine-tune offset (``-32768..32767``)."""
        return self._bpm_tempo_finetune

    @bpm_tempo_finetune.setter
    def bpm_tempo_finetune(self, value: int) -> None:
        self._bpm_tempo_finetune = validate_int(value, min_value=-32768, max_value=32767, name="bpm_tempo_finetune")

    def add_subsong(self, name: str = "", *, n_rows: int | None = None) -> int:
        raise NotImplementedError("AdLib Tracker II (.a2m) modules do not support multiple subsongs.")

    def _is_global_effect(self, effect: Effect) -> bool:
        code = effect.code.upper() if (effect.code.isascii() and effect.code.isalpha()) else effect.code
        if code in self.GLOBAL_EFFECT_CODES:
            return True
        if effect.param is None:
            return False
        hi = (effect.param >> 4) & 0x0F
        if code == "Z" and hi in (0xC, 0xD):
            return True
        if code == "&" and hi in (0x0, 0x1):
            return True
        return False

    def _same_global_effect_family(self, existing: Effect, replacement: Effect) -> bool:
        e_code = existing.code.upper() if (existing.code.isascii() and existing.code.isalpha()) else existing.code
        r_code = (
            replacement.code.upper() if (replacement.code.isascii() and replacement.code.isalpha()) else replacement.code
        )
        if e_code != r_code:
            return False
        if e_code in ("Z", "&"):
            # Only allow replacing global ZCx/ZDx with another ZCx/ZDx and global &0x/&1x with another &0x/&1x.
            return self._is_global_effect(replacement)
        return True

    def _discard_fixed_note(self, pat_idx: int, row: int, channel: int) -> None:
        s = self.fixed_note_cells.get(pat_idx)
        if s is not None:
            s.discard((row, channel))
            if not s:
                del self.fixed_note_cells[pat_idx]

    def _active_4op_pairs(self) -> list[int]:
        """Return 0-based primary indices ``p0`` of active 4-op pairs ``(p0, p0 + 1)`` from :attr:`ins_4op_flags`."""
        if not isinstance(self.ins_4op_flags, bytes) or len(self.ins_4op_flags) < 2:
            return []
        count = min(self.ins_4op_flags[0], len(self.ins_4op_flags) - 1, 128)
        pairs: list[int] = []
        for i in range(count):
            idx1 = self.ins_4op_flags[1 + i]
            if 1 <= idx1 <= A2M_MAX_INSTRUMENTS - 1:
                pairs.append(idx1 - 1)
        return pairs

    def get_used_instruments(
        self,
        *,
        scope: Literal["order", "reachable", "all"] = "order",
        order: Literal["sorted", "first_use"] = "sorted",
        subsong: int | None = None,
    ) -> list[int]:
        """Return 0-based instrument indices referenced in ``scope``, including active 4-op partner slots."""
        base_used = super().get_used_instruments(scope=scope, order=order, subsong=subsong)
        pairs = set(self._active_4op_pairs())
        if not pairs:
            return base_used
        seen: list[int] = []
        seen_set: set[int] = set()
        n_inst = len(self.instruments)
        for idx0 in base_used:
            if idx0 not in seen_set:
                seen_set.add(idx0)
                seen.append(idx0)
            if idx0 in pairs and (idx0 + 1) < n_inst and (idx0 + 1) not in seen_set:
                seen_set.add(idx0 + 1)
                seen.append(idx0 + 1)
        return sorted(seen) if order == "sorted" else seen

    def _channels_using_initial_voice_table(self) -> set[int]:
        """Return 0-based channel indices that trigger notes/effects before any explicit instrument."""
        sub = self.subsongs[0]
        n_ch = min(sub.n_channels, len(self.instruments))
        if n_ch <= 0:
            return set()
        used_init: set[int] = set()
        decided: set[int] = set()
        for o in range(self._effective_n_orders(sub)):
            if o in self.order_jumps:
                continue
            for r in range(sub.n_rows):
                for ch in range(n_ch):
                    if ch in decided:
                        continue
                    tid = self._channel_order_track(sub, o, ch)
                    if tid is None:
                        continue
                    tr = sub.tracks[ch].get(tid)
                    if tr is None or r >= tr.n_rows:
                        continue
                    cell = tr._peek_fast(r)
                    if cell is None or cell.is_empty():
                        continue
                    if cell.instrument is not None:
                        decided.add(ch)
                    elif cell.note or any(fx is not None for fx in cell.effects):
                        used_init.add(ch)
                        decided.add(ch)
                if len(decided) == n_ch:
                    return used_init
        return used_init

    def remove_unused_instruments(self, *, preserve_voice_table: bool = False) -> dict[int, int]:
        """Remove unreferenced instruments while keeping 4-op pairs and initial ``voice_table`` slots safe.

        In AdLib Tracker II, channel ``i`` initializes with ``voice_table[i] = i + 1``
        (0-based instrument slot ``i``). Any channel that executes notes/effects before
        an explicit instrument change (or all ``0..n_channels - 1`` when
        ``preserve_voice_table=True``) is kept pinned at its original 0-based slot so
        earlier unused slots never shift unrelated FM patches into active channels.
        """
        old_pairs = self._active_4op_pairs()
        old_count = len(self.instruments)
        used_explicit: set[int] = set()
        for idx in range(len(self.subsongs)):
            used_explicit.update(self.get_used_instruments(scope="order", order="sorted", subsong=idx))

        n_ch_pin = min(self.n_channels, old_count)
        pinned: set[int] = set(range(n_ch_pin)) if preserve_voice_table else self._channels_using_initial_voice_table()
        # Keep 4-op partners of pinned slots intact too.
        for p in list(pinned):
            if p in old_pairs and (p + 1) < old_count:
                pinned.add(p + 1)

        if not pinned:
            remap = super().remove_unused_instruments()
        else:
            max_pinned = max(pinned)
            kept_set = set(used_explicit) | pinned
            # Preserve exact indices 0..max_pinned (blanking unreferenced slots < max_pinned)
            # so no channel's initial voice_table[i] slot shifts!
            new_instruments: list[A2MInstrument] = []
            remap = {}
            for i in range(max_pinned + 1):
                if i in kept_set and i < old_count:
                    new_instruments.append(self.instruments[i])
                    remap[i] = i
                else:
                    new_instruments.append(A2MInstrument())
            for i in range(max_pinned + 1, old_count):
                if i in kept_set:
                    new_idx = len(new_instruments)
                    new_instruments.append(self.instruments[i])
                    remap[i] = new_idx
            self.instruments = new_instruments
            self._remap_track_instruments(lambda ins: remap.get(ins) if ins < old_count else ins)

        if old_pairs:
            new_indices: list[int] = []
            seen_new: set[int] = set()
            for p0 in old_pairs:
                if p0 in remap and (p0 + 1) in remap and remap[p0 + 1] == remap[p0] + 1:
                    new_1 = remap[p0] + 1
                    if new_1 not in seen_new and len(new_indices) < 128:
                        seen_new.add(new_1)
                        new_indices.append(new_1)
            buf = bytearray(_INS_4OP_FLAGS_SIZE)
            buf[0] = len(new_indices)
            for i, idx1 in enumerate(new_indices):
                buf[1 + i] = idx1
            self.ins_4op_flags = bytes(buf)
        return remap

    def _channel_order_track(self, sub: Subsong, order_idx: int, channel: int) -> int | None:
        if order_idx in self.order_jumps:
            return None
        return sub.orders.get(order_idx, channel)

    def set_order_pattern(self, order_idx: int, pattern_idx: int) -> None:
        """Assign whole-pattern ``pattern_idx`` (``0..127``) across all channels at ``order_idx``."""
        o = validate_int(order_idx, min_value=0, max_value=self.n_orders - 1, name="order_idx")
        p = validate_int(pattern_idx, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="pattern_idx")
        self.order_jumps.pop(o, None)
        for ch in range(self.n_channels):
            self.orders.set(o, ch, p)

    def set_order_jump(self, order_idx: int, target_order: int) -> None:
        """Mark ``order_idx`` as an A2M order-list jump marker (``0x80 | target_order``).

        Note: In the A2M binary format the 128-byte order table has no separate
        length field and pads unused trailing slots with ``0x80`` (jump to order 0).
        A trailing jump to ``target_order=0`` is therefore indistinguishable on the
        wire from end-of-song padding and is trimmed on reload.
        """
        o = validate_int(order_idx, min_value=0, max_value=self.n_orders - 1, name="order_idx")
        t = validate_int(target_order, min_value=0, max_value=A2M_MAX_ORDERS - 1, name="target_order")
        self.order_jumps[o] = t
        for ch in range(self.n_channels):
            self.orders.set(o, ch, 0)

    def append_order_pattern(self, pattern_idx: int) -> int:
        """Append a whole-pattern entry ``pattern_idx`` (``0..127``) to the order list."""
        if self.n_orders >= A2M_MAX_ORDERS:
            raise ValueError(f"A2M supports at most {A2M_MAX_ORDERS} order list entries.")
        p = validate_int(pattern_idx, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="pattern_idx")
        self.orders.append_order([p] * self.n_channels)
        return self.n_orders - 1

    def append_order_jump(self, target_order: int) -> int:
        """Append a jump marker entry (``0x80 | target_order``) to the order list.

        Note: A trailing jump to ``target_order=0`` encodes identically to A2M's
        ``0x80`` trailing order-table padding and is stripped on reload unless
        followed by another order entry.
        """
        if self.n_orders >= A2M_MAX_ORDERS:
            raise ValueError(f"A2M supports at most {A2M_MAX_ORDERS} order list entries.")
        t = validate_int(target_order, min_value=0, max_value=A2M_MAX_ORDERS - 1, name="target_order")
        self.orders.append_order([0] * self.n_channels)
        idx = self.n_orders - 1
        self.order_jumps[idx] = t
        return idx

    def is_fixed_note(self, pattern_idx: int, row: int, channel: int) -> bool:
        """Return True if ``(row, channel)`` in ``pattern_idx`` carries A2M's fixed-note flag (``0x90``)."""
        p = validate_int(pattern_idx, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="pattern_idx")
        r = validate_int(row, min_value=0, max_value=self.subsong.n_rows - 1, name="row")
        c = validate_int(channel, min_value=0, max_value=self.n_channels - 1, name="channel")
        return (r, c) in self.fixed_note_cells.get(p, set())

    def set_fixed_note(self, pattern_idx: int, row: int, channel: int, enabled: bool) -> None:
        """Set or clear A2M's fixed-note flag (``0x90``) at ``(pattern_idx, row, channel)``."""
        p = validate_int(pattern_idx, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="pattern_idx")
        r = validate_int(row, min_value=0, max_value=self.subsong.n_rows - 1, name="row")
        c = validate_int(channel, min_value=0, max_value=self.n_channels - 1, name="channel")
        flag = validate_bool(enabled, name="enabled")
        if flag:
            tr = self.subsong.get_track(c, p)
            if tr is None or r >= tr.n_rows:
                raise ValueError(
                    f"Cannot enable fixed-note flag on empty cell (pattern={p}, row={r}, ch={c}); set a note first."
                )
            cell = tr.peek_cell(r)
            if not cell.note or cell.note == "off":
                raise ValueError(
                    f"A2M fixed-note flag requires a pitch note (not empty or 'off') at (pattern={p}, row={r}, ch={c})."
                )
            self.fixed_note_cells.setdefault(p, set()).add((r, c))
        else:
            s = self.fixed_note_cells.get(p)
            if s is not None:
                s.discard((r, c))
                if not s:
                    del self.fixed_note_cells[p]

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
        super().set_cell(
            order_idx,
            row,
            channel,
            note=note,
            instrument=instrument,
            volume=volume,
            effects=effects,
            subsong=subsong,
        )
        _, sub = self._resolve_subsong(subsong)
        pat_idx = self._channel_order_track(sub, order_idx, channel)
        if pat_idx is not None:
            tr = sub.get_track(channel, pat_idx)
            if tr is not None and row < tr.n_rows:
                updated = tr.peek_cell(row)
                if not updated.note or updated.note == "off":
                    self._discard_fixed_note(pat_idx, row, channel)

    def clear_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        preserve_global_effects: bool = False,
        subsong: int | None = None,
    ) -> None:
        super().clear_cell(
            order_idx,
            row,
            channel,
            preserve_global_effects=preserve_global_effects,
            subsong=subsong,
        )
        _, sub = self._resolve_subsong(subsong)
        pat_idx = self._channel_order_track(sub, order_idx, channel)
        if pat_idx is not None:
            self._discard_fixed_note(pat_idx, row, channel)

    def clear_channel_notes(
        self,
        channel: int,
        *,
        preserve_global_effects: bool = True,
        subsong: int | None = None,
    ) -> None:
        super().clear_channel_notes(
            channel,
            preserve_global_effects=preserve_global_effects,
            subsong=subsong,
        )
        _, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        for o in range(sub.n_orders):
            pat_idx = self._channel_order_track(sub, o, ch)
            if pat_idx is None:
                continue
            fset = self.fixed_note_cells.get(pat_idx)
            if fset is not None:
                for r in [r for r, c in fset if c == ch]:
                    fset.discard((r, ch))
                if not fset:
                    del self.fixed_note_cells[pat_idx]

    def _coerce_effect(self, effect: object) -> Effect | None:
        if effect is None:
            return None
        if isinstance(effect, str):
            text = effect.strip()
            if not text:
                return None
            if len(text) != 3:
                raise ValueError(f"A2M effect string must be 3 characters (e.g. 'F06', 'B02', '&14'), got {effect!r}.")
            code = text[0].upper() if (text[0].isascii() and text[0].isalpha()) else text[0]
            cmd_i = a2m_effect_int_from_code(code)
            if text[1].upper() not in HEX_DIGITS_UPPER or text[2].upper() not in HEX_DIGITS_UPPER:
                raise ValueError(f"A2M effect parameter must be 2 ASCII hex digits (00..FF), got {effect!r}.")
            param = int(text[1:], 16)
            if cmd_i == 0 and param == 0:
                raise ValueError("A2M arpeggio '000' denotes an empty effect; pass None to clear.")
            return Effect(code, param)
        if isinstance(effect, Effect):
            cmd_i, param = validate_a2m_effect(effect)
            code = effect.code.upper() if (effect.code.isascii() and effect.code.isalpha()) else effect.code
            return Effect(code, param)
        raise TypeError(f"Expected Effect, str, or None, got {type(effect).__name__}.")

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
        super().copy_track_from(
            other,
            src_channel,
            src_track_idx,
            dst_channel,
            dst_track_idx,
            src_subsong=src_subsong,
            dst_subsong=dst_subsong,
        )
        _, dst_sub = self._resolve_subsong(dst_subsong)
        dst_ch = validate_int(dst_channel, min_value=0, max_value=dst_sub.n_channels - 1, name="dst_channel")
        dst_pat = validate_int(dst_track_idx, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="dst_track_idx")
        copied_tr = dst_sub.get_track(dst_ch, dst_pat)
        if copied_tr is not None and copied_tr.n_rows < dst_sub.n_rows:
            copied_tr = Track._from_cells(dst_sub.n_rows, dict(copied_tr.iter_nonempty()), name=copied_tr.name)
            dst_sub.set_track(dst_ch, dst_pat, copied_tr)

        src_fixed_rows: list[int] = []
        if isinstance(other, A2MSong):
            src_ch = validate_int(src_channel, min_value=0, max_value=other.n_channels - 1, name="src_channel")
            src_pat = validate_int(src_track_idx, min_value=0, max_value=A2M_MAX_PATTERNS - 1, name="src_track_idx")
            sf = other.fixed_note_cells.get(src_pat)
            if sf:
                src_fixed_rows = [r for r, c in sf if c == src_ch]

        dst_fset = self.fixed_note_cells.get(dst_pat)
        if dst_fset is not None:
            for r in [r for r, c in dst_fset if c == dst_ch]:
                dst_fset.discard((r, dst_ch))
            if not dst_fset:
                del self.fixed_note_cells[dst_pat]

        for r in src_fixed_rows:
            if copied_tr is not None and r < copied_tr.n_rows:
                cell = copied_tr.peek_cell(r)
                if cell.note and cell.note != "off":
                    self.fixed_note_cells.setdefault(dst_pat, set()).add((r, dst_ch))

    def remove_unused_tracks(self, *, subsong: int | None = None) -> dict[tuple[int | None, int], int]:
        """Remove unreferenced whole-patterns (ignoring order-jump placeholders) and remap metadata."""
        _, sub = self._resolve_subsong(subsong)
        pat_remap, mapping = self._compact_whole_pattern_tracks(sub, skip_orders=self.order_jumps)
        self.fixed_note_cells = {
            pat_remap[old_p]: set(coords)
            for old_p, coords in self.fixed_note_cells.items()
            if old_p in pat_remap and coords
        }
        self.pattern_names = {
            pat_remap[old_p]: pname
            for old_p, pname in self.pattern_names.items()
            if old_p in pat_remap
        }
        return mapping

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx, channel
        return "OPL3"

    def _resolve_event_pitch(
        self,
        subsong_idx: int,
        channel: int,
        raw_note: str,
        transpose: int,
        instrument: int | None,
    ) -> tuple[str, int | None]:
        """Resolve AdLib Tracker II pitch (``adt2unit.pas``: ``C-1 = MIDI 12``, ``C-5 = 60``, ``A-5 = 69``)."""
        del subsong_idx, channel, instrument
        parsed = parse_note(raw_note)
        if parsed is None:
            return raw_note, None
        semi, octave = parsed
        abs_semi = octave * 12 + semi + transpose
        eff_note = semitone_to_note(abs_semi)
        return eff_note, abs_semi if 0 <= abs_semi <= 127 else None

    def _is_percussion_channel(self, subsong_idx: int, channel: int) -> bool:
        del subsong_idx
        return self.percussion_mode and channel >= 15

    def _gm_percussion_key(self, subsong_idx: int, channel: int, pitch: int) -> int:
        del subsong_idx
        if self.percussion_mode and 15 <= channel <= 19:
            return (36, 38, 45, 49, 42)[channel - 15]  # BD, SD, TT, TC, HH
        return pitch

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        delay: int | None = None
        cut: int | None = None
        tone_porta = False
        for fx in cell.effects:
            if fx is None or fx.param is None:
                continue
            code = fx.code.upper() if (fx.code.isascii() and fx.code.isalpha()) else fx.code
            if code == "&":
                hi = (fx.param >> 4) & 0x0F
                lo = fx.param & 0x0F
                if hi == 0x2:
                    delay = lo
                elif hi == 0x3:
                    cut = lo
            elif code in ("3", "5", "G"):
                tone_porta = True
        return _CellNoteControls(
            note_delay=delay,
            note_cut=cut,
            tone_portamento=tone_porta,
            delay_defers_cut_release=False,
        )

    def _order_jump_slots(self, subsong_idx: int) -> frozenset[int]:
        del subsong_idx
        return frozenset(self.order_jumps.keys())

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        raise NotImplementedError("A2MSong overrides _simulate_playback_rows() directly for A2M order jumps and loops.")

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
        n_orders = sub.n_orders
        trk = tracker if tracker is not None else _LoopTracker(max_loops=max_loops)
        trk.max_loops = max_loops

        if n_orders == 0 or sub.n_rows <= 0:
            trk.record_empty()
            return

        patt_len = sub.n_rows
        n_ch = sub.n_channels
        order_jumps = self.order_jumps
        orders_rows = sub.orders._rows
        tracks_banks = sub.tracks

        raw_start = sub.start_order if start_order is None else start_order
        init_ord = raw_start if 0 <= raw_start < n_orders else 0
        first_order_opt, _ = _resolve_order_jump_chain(order_jumps, n_orders, init_ord, max_orders=A2M_MAX_ORDERS)
        if first_order_opt is None:
            trk.record_empty()
            return

        first_order = first_order_opt
        order = first_order
        row = 0
        tempo = self._tempo
        speed = self._speed
        speed_update = bool(self._common_flag & 0x01)
        time_sec = 0.0
        total_ticks = 0
        visit_idx = 0

        # Per-channel ZCx / ZDx pattern loop state (defaults to row 0 per pattern, reset on order change)
        loop_start: list[int] = [0] * n_ch
        loop_rem: list[dict[int, int]] = [{} for _ in range(n_ch)]
        has_active_loop = False
        last_cycle_cause: Literal["order_wrap", "backward_jump"] = "backward_jump"
        cached_order = -1
        cached_order_tids: list[int] = []
        cached_order_tracks: list[Track | None] = []

        def _no_loop(ch_idx: int, row_idx: int) -> bool:
            """Return True if no earlier channel ``c < ch_idx`` has an active loop at ``row_idx``."""
            if not has_active_loop:
                return True
            for c_prev in range(ch_idx):
                if loop_rem[c_prev].get(row_idx, 0) > 0:
                    return False
            return True

        while True:
            _check_step_limit(visit_idx, max_steps)

            if order != cached_order:
                cached_order = order
                cached_order_tids = orders_rows[order]
                cached_order_tracks = [tracks_banks[ch].get(cached_order_tids[ch]) for ch in range(n_ch)]

            loop_sig = (
                tuple(
                    (ch_i, r_i, cnt)
                    for ch_i, d in enumerate(loop_rem)
                    if d
                    for r_i, cnt in sorted(d.items())
                )
                if has_active_loop
                else ()
            )

            # Fetch row cells once across all channels (zero validation, zero empty Cell() allocation)
            row_raw_cells: list[Cell] = [_EMPTY_CELL] * n_ch
            fx_ch_indices: list[int] = []
            for ch in range(n_ch):
                tr = cached_order_tracks[ch]
                if tr is None:
                    continue
                cell = tr._peek_fast(row)
                if cell is not None:
                    row_raw_cells[ch] = cell
                    if cell.effects:
                        fx_ch_indices.append(ch)

            # Apply row speed/tempo changes (Fxx/Exx) before cycle detection so row-0 init does not double-pass
            if fx_ch_indices:
                for col in range(2):
                    for ch in fx_ch_indices:
                        fxs = row_raw_cells[ch].effects
                        if col >= len(fxs):
                            continue
                        fx = fxs[col]
                        if fx is None or fx.param is None:
                            continue
                        code = fx.code
                        if code in ("F", "f") and fx.param > 0:
                            speed = fx.param
                        elif code in ("E", "e") and fx.param > 0:
                            tempo = fx.param

            state_key = (
                order,
                row,
                loop_sig,
                (speed, tempo, tuple(loop_start)) if steady_state_loops else None,
            )
            if not trk.check_state(
                state_key,
                elapsed=time_sec,
                total_ticks=total_ticks,
                visit_idx=visit_idx,
                loop_target=(order, row),
                reason=last_cycle_cause,
                order_for_visited=order,
            ):
                break

            # Process flow-control & delay effects (column 0 across all channels before column 1)
            pos_jump: int | None = None
            pat_break: int | None = None
            loop_back_ch: int | None = None
            delay_kind: str | None = None
            delay_val = 0

            if fx_ch_indices:
                for col in range(2):
                    for ch in fx_ch_indices:
                        fxs = row_raw_cells[ch].effects
                        if col >= len(fxs):
                            continue
                        fx = fxs[col]
                        if fx is None or fx.param is None:
                            continue
                        code = fx.code.upper() if (fx.code.isascii() and fx.code.isalpha()) else fx.code
                        val = fx.param
                        if code == "B":
                            if _no_loop(ch, row) and loop_back_ch is None:
                                pos_jump = val
                        elif code == "D":
                            if _no_loop(ch, row) and loop_back_ch is None:
                                pat_break = val if val < patt_len else 0
                        elif code == "Z":
                            hi = (val >> 4) & 0x0F
                            lo = val & 0x0F
                            if hi in (0xC, 0xD):
                                if lo == 0:
                                    loop_start[ch] = row
                                elif _no_loop(ch, row):
                                    if row not in loop_rem[ch]:
                                        loop_rem[ch][row] = lo
                                        has_active_loop = True
                                    if loop_rem[ch][row] > 0:
                                        if loop_back_ch is None or ch < loop_back_ch:
                                            loop_back_ch = ch
                                        pos_jump = None
                                        pat_break = None
                                    elif hi == 0xD:
                                        del loop_rem[ch][row]
                        elif code == "&":
                            hi = (val >> 4) & 0x0F
                            lo = val & 0x0F
                            if hi == 0x0:
                                delay_kind = "frame"
                                delay_val = lo
                            elif hi == 0x1:
                                delay_kind = "row"
                                delay_val = lo

            if delay_kind == "frame":
                extra_delay_ticks = max(1, delay_val)
            elif delay_kind == "row":
                extra_delay_ticks = max(1, speed * delay_val)
            else:
                extra_delay_ticks = 0

            hz = 18.2 if tempo == 18 else float(tempo)
            row_ticks = speed + extra_delay_ticks
            row_dur = row_ticks / hz
            end_sec = time_sec + row_dur

            if yield_steps:
                cells_tuple: tuple[CellView, ...] = ()
                if include_cells:
                    cells_tuple = tuple(
                        CellView(
                            order,
                            row,
                            ch,
                            cached_order_tids[ch],
                            c.note,
                            c.instrument,
                            c.volume,
                            c.effects,
                        )
                        for ch, c in enumerate(row_raw_cells)
                    )
                raw_cells: tuple[tuple[int, int, int, Cell], ...] | None = None
                if include_raw_cells:
                    raw_cells = tuple(
                        (ch, order, row, c)
                        for ch, c in enumerate(row_raw_cells)
                        if c is not _EMPTY_CELL
                    )
                yield _SimulatedStep(
                    row_view=PlaybackRowView(
                        visit_idx=visit_idx,
                        subsong_idx=subsong_idx,
                        order_idx=order,
                        row=row,
                        start_sec=time_sec,
                        end_sec=end_sec,
                        ticks=row_ticks,
                        tick_hz=hz,
                        cells=cells_tuple,
                    ),
                    loop_iteration=trk.loop_iter,
                    raw_cells=raw_cells,
                )
            time_sec = end_sec
            total_ticks += row_ticks
            visit_idx += 1

            # Advance playback cursor
            if loop_back_ch is not None:
                target_row = loop_start[loop_back_ch]
                if loop_rem[loop_back_ch].get(row, 0) > 0:
                    loop_rem[loop_back_ch][row] -= 1
                row = target_row
                last_cycle_cause = "backward_jump"
            elif pos_jump is not None:
                loop_start = [0] * n_ch
                loop_rem = [{} for _ in range(n_ch)]
                has_active_loop = False
                nxt_row = pat_break if pat_break is not None else 0
                jump_idx = 0 if (n_orders <= pos_jump < A2M_MAX_ORDERS) else pos_jump
                nxt_opt, _ = _resolve_order_jump_chain(order_jumps, n_orders, jump_idx, max_orders=A2M_MAX_ORDERS)
                if nxt_opt is None:
                    trk.finish_non_loop("order_end", elapsed=time_sec, total_ticks=total_ticks, visit_idx=visit_idx)
                    break
                order = nxt_opt
                row = nxt_row
                last_cycle_cause = "backward_jump"
            elif pat_break is not None or row + 1 >= patt_len:
                loop_start = [0] * n_ch
                loop_rem = [{} for _ in range(n_ch)]
                has_active_loop = False
                nxt_row = pat_break if pat_break is not None else 0
                wrapped_end = order + 1 >= n_orders
                next_idx = 0 if wrapped_end else (order + 1)
                nxt_opt, used_jump = _resolve_order_jump_chain(
                    order_jumps, n_orders, next_idx, max_orders=A2M_MAX_ORDERS
                )
                if nxt_opt is None:
                    trk.finish_non_loop("order_end", elapsed=time_sec, total_ticks=total_ticks, visit_idx=visit_idx)
                    break
                order = nxt_opt
                row = nxt_row
                if wrapped_end:
                    last_cycle_cause = "order_wrap"
                elif used_jump:
                    last_cycle_cause = "backward_jump"
            else:
                row += 1

            if speed_update and order == first_order and row == 0:
                tempo = self._tempo
                speed = self._speed

    def export_instrument(self, index: int) -> A2MInstrument:
        """Return a standalone deep copy of the instrument at 0-based slot ``index``.

        If ``index`` is the primary slot of an active 4-op pair ``(index, index + 1)``,
        the companion voice is attached to :attr:`~A2MInstrument.second_voice` so
        ``.to_bytes()`` / ``.save()`` emits a complete 4-op ``.a2i`` file.
        """
        import copy

        if not self.instruments:
            raise IndexError("A2MSong has no instruments.")
        idx = validate_int(index, min_value=0, name="index")
        if idx >= len(self.instruments):
            raise IndexError(f"A2MSong instrument index {idx} out of range (0..{len(self.instruments) - 1}).")
        cloned = copy.deepcopy(self.instruments[idx])
        if idx in self._active_4op_pairs() and idx + 1 < len(self.instruments):
            cloned.second_voice = copy.deepcopy(self.instruments[idx + 1])
            cloned.second_voice.second_voice = None
        return cloned

    def import_instrument(self, inst: A2MInstrument | SBIInstrument, *, index: int | None = None) -> int:
        """Import an :class:`A2MInstrument` (or :class:`~pulseroll.SBIInstrument`) into this song.

        If ``inst.second_voice`` is set (4-op ``.a2i`` or ``4OP\\x1a`` ``.sbi``),
        inserts both consecutive slots ``(slot, slot + 1)`` and registers the pair
        in :attr:`ins_4op_flags`, clearing any conflicting prior 4-op pairings.
        Returns the 0-based primary slot index.
        """
        import copy

        from ..opl import SBIInstrument

        if isinstance(inst, SBIInstrument):
            inst = inst.to_a2m_instrument()
        elif not isinstance(inst, A2MInstrument):
            raise TypeError(f"Expected A2MInstrument or SBIInstrument, got {type(inst).__name__}.")

        cloned = copy.deepcopy(inst)
        second = cloned.second_voice
        cloned.second_voice = None
        needed = 2 if second is not None else 1

        if index is None:
            if len(self.instruments) + needed > A2M_MAX_INSTRUMENTS:
                raise ValueError(f"A2MSong instrument count cannot exceed {A2M_MAX_INSTRUMENTS}.")
            slot = len(self.instruments)
        else:
            max_slot = A2M_MAX_INSTRUMENTS - needed
            slot = validate_int(index, min_value=0, max_value=min(len(self.instruments), max_slot), name="index")

        def _write_4op_pairs(pairs: set[int]) -> None:
            ordered = sorted(pairs)
            buf = bytearray(_INS_4OP_FLAGS_SIZE)
            capped = ordered[: min(len(ordered), _INS_4OP_FLAGS_SIZE - 1, 128)]
            buf[0] = len(capped)
            for k, p0 in enumerate(capped):
                buf[1 + k] = p0 + 1
            self.ins_4op_flags = bytes(buf)

        existing_pairs = set(self._active_4op_pairs())
        if second is None:
            if slot == len(self.instruments):
                self.instruments.append(cloned)
            else:
                self.instruments[slot] = cloned
            # Clear any existing 4-op pairing that involved `slot` (either as primary or partner)
            cleaned = {p0 for p0 in existing_pairs if p0 != slot and p0 + 1 != slot}
            if cleaned != existing_pairs:
                _write_4op_pairs(cleaned)
            return slot

        second.second_voice = None
        while len(self.instruments) <= slot + 1:
            self.instruments.append(A2MInstrument())
        self.instruments[slot] = cloned
        self.instruments[slot + 1] = second

        # Remove any prior pair overlapping either `slot` or `slot + 1`, then register `slot`
        cleaned = {p0 for p0 in existing_pairs if p0 not in (slot - 1, slot, slot + 1)}
        cleaned.add(slot)
        _write_4op_pairs(cleaned)
        return slot

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
    ) -> None:
        data = self._read_source_bytes(source, filename=filename)
        load_a2m_into(self, data, max_decompressed_bytes=self._max_decompressed_bytes)

    def to_bytes(self) -> bytes:
        return serialize_a2m(self)
