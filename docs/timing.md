# Playback Timing

`pulseroll.timing` provides a deterministic, frame/tick/groove-driven playback simulator shared across every chip-tracker format.

## Architecture

Most formats translate their native row effects into canonical `TimingEvent` records inside `Song._timing_setup(subsong_idx)` and delegate to `simulate()`, while formats with specialized per-channel or order-jump sequencers (`GoatTrackerSong`, `SF2Song`, `A2MSong`, and `LSDJSong`) override internal simulation hooks while exposing the exact same `PlaybackRowView` and `get_duration()` interface (all accepting keyword-only `start_order: int | None = None` to override `subsong.start_order`):

```python
from pulseroll import load_song

song = load_song("module.fur")
duration = song.get_duration(subsong=0, start_order=None)

for row in song.iter_playback_rows(subsong=0, include_cells=False, start_order=None):
    print(
        f"visit={row.visit_idx} ord={row.order_idx} row={row.row} "
        f"t={row.start_sec:.3f}..{row.end_sec:.3f}s ticks={row.ticks} hz={row.tick_hz:.2f}"
    )
```

### Core Primitives

- **`TimingSetup`**: Encapsulates `n_orders`, `n_rows_for_order(order_idx)`, `row_events(order_idx, row)`, initial `tick_hz`, `speeds` tuple (single speed or multi-step groove), `grooves` table, `virtual_tempo=(num, den)`, `start_order`, `restart_order`, `LoopRules`, and optional `state_key` (hashable format-specific timing state for steady-state loop detection) and `order_resolver` (order-list jump-marker resolver used by RAD).
- **`LoopRules`**: Controls format-specific playback boundaries:
  - `reset_loops_on_order_change`: Clears per-channel loop state when advancing or jumping across orders.
  - `jump_out_of_range_restarts`: Wraps out-of-range order jumps to `restart_order` instead of stopping.
  - `halt_stops_immediately`: Terminates simulation on a `HALT` event.
  - `stop_at_order_end`: Stops when natural progression or pattern break reaches `n_orders` instead of wrapping to an unvisited `restart_order` (used by AHX and HivelyTracker).
- **`EventKind`**: `SET_SPEED`, `SET_GROOVE`, `SET_TICK_HZ`, `SET_VIRTUAL_TEMPO`, `JUMP_ORDER`, `BREAK_ROW`, `HALT`, `ROW_DELAY`, `FINE_ROW_DELAY`, `LOOP_START`, and `LOOP_END`.
- **Cycle termination**: `simulate()`, `iter_playback_rows()`, and `get_duration()` compute first-pass playback up to the first revisit of `(order_idx, row, active_loop_counters)` (preserving `v1.x` compatibility), while `get_loop_info()` and `iter_note_events()` additionally track steady-state timing state (`active_speeds`, `groove_step`, `tick_hz`, `virtual_tempo`, optional `TimingSetup.state_key()`, and A2M speed/tempo) so `intro_seconds` captures any transient pre-steady-state prefix and `loop_seconds` matches the exact repeating loop period across `max_loops > 1` (with a `max_steps` runaway guard, default `250_000`).

---

## Note-Event Timeline (`Song.iter_note_events()`)

`Song.iter_note_events(subsong=None, *, max_loops=1, max_seconds=None, max_steps=250_000, start_order=None, legato_mode="merge")` builds directly on the format's playback simulator and yields frozen `NoteEvent` objects in chronological `(start_seconds, channel)` order:

- Captures `start_seconds`, `duration_seconds` (`end_seconds`), `start_tick`, `duration_ticks`, coordinates `(order_idx, row, channel)`, `chip`, transposed `note` and `midi_note`, resolved `instrument`/`volume` memory, triggering `effects`, `subsong`, `loop_iteration`, `is_legato`, and `end_reason` (`"next_note"`, `"legato"`, `"key_off"`, `"note_cut"`, `"release"`, `"song_end"`, or `"max_seconds"`).
- Handles sub-row note delays (`EDxx`, `Gxx`, `0Gxx`, `EDx`, `&2x`), note cuts (`ECxx`, `Sxx`, `ESxx`, `ECx`, `&3x`), delayed releases (`FCxx`, `E7xx`, `Lxx`, `0Sxx`), legato/tone-portamento continuations (`03xx`/`05xx`/`3xx`/`5xx`/`Gxx`/`3xxx`/`EAxx`, including FamiTracker sticky `3xx`, GoatTracker 2 `300`, and SID Factory II per-row `L00`), 4-slot echo-buffer notes (`echo`/`^0..^3`), FTM instrument hold (`FTM_INST_HOLD`), AHX/HVL order transposes, GoatTracker 2 sticky per-channel transposes, and SID Factory II per-step orderlist transposes.
- `subsong=None` defaults to `song.current_subsong`; pass `start_order` to render any hidden subsong discovered by `discover_subsongs()`.
- `legato_mode="merge"` (default) keeps legato/tone-portamento continuations merged into the sounding note; `legato_mode="split"` closes the preceding note with `end_reason="legato"` and emits each slurred target pitch with `is_legato=True`.
- On TurboSound dual-chip `VT2Song` modules, `VT2Song.iter_note_events(include_second_chip=True)` merges Chip 1 (channels `0..2`, `"AY-3-8910 #1"`) and Chip 2 (channels `3..5`, `"AY-3-8910 #2"`) chronologically; pass `include_second_chip=False` for Chip 1 alone.
- Supports multi-loop rollout (`max_loops > 1`) and exact duration clamping (`max_seconds`), matching `get_loop_info().total_seconds` at `max_loops=1` (and `get_duration()` whenever timing state does not change mid-loop).

```python
from pulseroll import FurnaceSong

song = FurnaceSong(n_rows=8)
song.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
song.set_note(0, 4, 0, "off")

events = list(song.iter_note_events(max_loops=1))
assert len(events) == 1
assert events[0].note == "C-4" and events[0].midi_note == 72  # NES 2A03 Pulse sounds +1 octave above tracker label
assert events[0].end_reason == "key_off"
```

### Sticky vs. Row-Local Effects During Playback

`NoteEvent.effects` records the effects written on the **note-triggering row** only. Many tracker effects, however, are either **sticky channel state** (such as panning `08xy`, YM2612 DAC mode `17xx`, or continuous vibrato `04xy` / portamento `03xx` that persist across subsequent notes until reset) or **row-local modulations** placed on continuation rows without a new note trigger (such as volume slides `0Axy` or mid-note pitch bends).

To reconstruct complete per-row automation alongside resolved note lifetimes (for custom synthesizers, visualizations, or hardware register analysis), combine `song.iter_playback_rows(include_cells=True)` with `song.iter_note_events()` in a two-pass workflow:

```python
from pulseroll import FUR_CHIP_YM2612, FurnaceSong

md = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, tick_hz=60.0, speeds=[6])
md.set_note(0, 0, 0, "C-4", instrument=0, volume=120, effect="08F0")  # sticky hard-left pan
md.set_effect(0, 2, 0, "0482")                                       # continuation-row vibrato
md.set_note(0, 4, 0, "E-4", instrument=0, volume=120)                # inherits 08F0 pan

# Pass 1: walk every simulated row with cells to track sticky channel state & mid-note effects
sticky_pan: dict[int, int] = {}
row_automation: list[tuple[float, int, str]] = []
for pb in md.iter_playback_rows(include_cells=True):
    assert pb.cells is not None
    for ch, cell in enumerate(pb.cells):
        for fx in cell.effects:
            if fx is None:
                continue
            if fx.code == "08" and fx.param is not None:
                sticky_pan[ch] = fx.param
            row_automation.append((pb.start_sec, ch, fx.raw()))

# Pass 2: resolve sounding notes with durations & acoustic MIDI pitches
notes = list(md.iter_note_events(max_loops=1))
assert sticky_pan[0] == 0xF0
assert any(raw == "0482" for _, _, raw in row_automation)
assert len(notes) == 2
```

---

## Exact Loop Timing & Hidden Subsong Discovery

`pulseroll` provides three analysis helpers built on the exact same timing simulator:

- **`get_loop_info(song, subsong=None, *, max_steps=250_000, start_order=None)`** analyzes one subsong (`subsong=None` defaults to `song.current_subsong`) and returns a `LoopInfo` with `intro_seconds`, `loop_seconds`, `total_seconds` (`intro_seconds + loop_seconds`, matching `get_duration()` whenever timing state is periodic across pass 1), `loops`, `loop_target` (`(order_idx, row)` or `None`), `termination_reason` (`"backward_jump"`, `"order_wrap"`, `"halt"`, `"order_end"`, or `"empty"`), and tick/order counts.
- **`find_unreachable_orders(song, subsong=None, *, max_steps=250_000)`** scans **all** subsongs when `subsong=None` (or the specified subsong when an integer is given, always unioning sibling declared subsongs on shared `OrderMatrix` formats such as AHX/HVL) and returns contiguous `UnreachableOrderSpan` entries for playable order indices never visited from declared entry points (excluding RAD/A2M order-jump marker slots).
- **`discover_subsongs(song, subsong=None, *, include_empty=False, max_steps=250_000)`** scans **all** subsongs when `subsong=None` (or the specified subsong when given), tracing declared entry points (`is_declared=True`) plus every uncovered hidden unreachable order component (`is_declared=False`) without absorbing already-covered orders, along with its `LoopInfo` and `duration_seconds`.

```python
from pulseroll import FurnaceSong, discover_subsongs, find_unreachable_orders, get_loop_info

song = FurnaceSong(n_rows=8)
song.subsong.orders.append_order([1] * song.n_channels)
song.subsong.orders.append_order([2] * song.n_channels)
song.set_note(0, 0, 0, "C-4", instrument=0)
song.set_effect(1, 7, 0, "0B01")  # intro on order 0, loop on order 1
song.set_note(2, 0, 0, "G-4", instrument=0)  # unreachable hidden track on order 2

loop_info = get_loop_info(song)
assert loop_info.loops and loop_info.loop_target == (1, 0)
assert find_unreachable_orders(song)[0].orders == (2,)
discovered = discover_subsongs(song)
assert [(d.is_declared, d.start_order) for d in discovered] == [(True, 0), (False, 2)]
```

---

## Format-Specific Timing Rules

### Furnace (`.fur`)

- **Clock & speeds**: Each `SNG2` / legacy `SONG` subsong defines an explicit `tick_hz` (Hz), a 1–16 entry speed pattern (`1..65535` ticks per row in v240+), and optional virtual tempo `(virtual_tempo_num, virtual_tempo_den)` scaling tick duration by `(den / num) / tick_hz`.
- **Effects**:
  - `09xx`: Selects groove `xx` when the module defines grooves; otherwise updates speed slot `0` (on `v139+` 1-slot modules, writes the sole speed slot without expanding to 2 slots).
  - `0Fxx`: Updates speed slot `1` on 2-slot modules (including pre-`v139` files whose wire format always stores `[speed1, speed2]`), or speed slot `0` on `v139+` 1-slot and 3+-slot modules.
  - `F0xx`: Sets tick rate to `xx / 2.5` Hz (classic ProTracker BPM mapping).
  - `C0xx`–`C3xx`: Sets exact tick rate `((hi << 8) | xx)` Hz (`1..1023` Hz).
  - `FDxx` / `FExx`: Updates virtual tempo numerator / denominator.
  - `0Bxx`: Jumps to order `xx`.
  - `0Dxx`: Breaks to row `xx` of the next order.
  - `FFxx`: Halts song playback after playing the current row's full tick duration (`arg=0`).

### FamiTracker / 0CC / Dn-FamiTracker (`.ftm`, `.0cc`, `.dnm`)

- **Clock & tempo scaling**:
  - Base engine rate is `60.0` Hz on NTSC (`machine == 0`), `50.0` Hz on PAL (`machine == 1`), or `float(engine_speed)` when a custom refresh rate (`engine_speed > 0`) is set.
  - Reference BPM (`base_tempo`) is `150.0` for NTSC, `125.0` for PAL, or `2.5 * engine_speed` when a custom `engine_speed` is set. Effective tick rate is `engine_hz * tempo / base_tempo` (which simplifies to `0.4 * tempo` Hz whenever `tempo > 0`), or `engine_hz` directly when `tempo == 0`.
- **Effects**:
  - `Fxx`: Values `1 <= xx < speed_split_point` (default `32`, `21` in older files) set scalar speed; values `>= speed_split_point` set BPM tempo (`engine_hz * xx / base_tempo`).
  - `Oxx`: Selects groove `xx` (`0..31`) if defined; undefined groove indices are ignored.
  - Subsongs with `use_groove=True` use `subsong.speed` (`0..31`, including Groove 0) as the initial groove index.
  - `Bxx`: Jumps to frame `xx`.
  - `Dxx`: Skips to row `xx` of the next frame.
  - `Cxx`: Halts playback.

### AHX & HivelyTracker (`.ahx`, `.hvl`)

- **Clock**: Base tick rate is `50.0 * speed_multiplier` Hz (`speed_multiplier` in `1..4`, giving 50 / 100 / 150 / 200 Hz). Initial speed is 6 ticks per row.
- **BCD flow control & effects**:
  - `0xx` (`1 <= (xx & 0x0F) <= 9`): Sets the hundreds digit for a subsequent `Bxx` jump (persists across rows in the same order until consumed by `Bxx` or `Dxx`).
  - `Bxx`: Position jump to `hundreds * 100 + BCD(xx)`. Backward or self jumps to already-visited orders loop cleanly in `get_loop_info()` and `iter_note_events(max_loops=...)` while stopping pass-1 playback at the cycle revisit.
  - `Dxx`: Pattern break to `BCD(xx)` of the next order (clamped to row 0 if `> track_length`), overriding any earlier `Bxx` on the same row.
  - `Fxx`: Sets row speed (`1..255`). `F00` halts playback immediately (`0` row ticks).
- **Restart & multi-subsong end**: Subsong 0 (or any subsong whose `restart_order >= start_order`) wraps to `restart_order` (`ht_Restart`) at the end of the position list; non-zero subsongs whose `restart_order < start_order` terminate cleanly at `n_orders` (`stop_at_order_end=True`) without spilling into subsong 0.

### DefleMask (`.dmf`)

- **Clock & time base**:
  - Base region clock is `60.0` Hz on NTSC (`frames_mode == 1`), `50.0` Hz on PAL (`frames_mode == 0`), or `float(custom_hz)` (`1..999` Hz) when `custom_hz_enabled=True`.
  - Effective alternating row speeds are `(tick_time_1 * (time_base + 1), tick_time_2 * (time_base + 1))`. Legacy YMU759 modules map `time_base` (`0..5`) directly to `[248, 200, 100, 50, 25, 20]` Hz without scaling speeds.
- **Effects**:
  - `09xx` (`xx >= 1`): Updates speed slot 0 to `xx * (time_base + 1)`.
  - `0Fxx` (`xx >= 1`): Updates speed slot 1 to `xx * (time_base + 1)`.
  - `0Bxx`: Jumps to order `xx`.
  - `0Dxx`: Breaks to row `xx` of the next order.

### Vortex Tracker II (`.vt2`)

- **Clock & interrupt rate**: Playback runs at `int_freq / 1000.0` Hz (`int_freq` in millihertz, defaulting to `48828` -> `48.828` Hz on Pentagon 128K `3.5 MHz / 71,680` when `IntFreq=` is omitted, and commonly `50000` -> `50.0` Hz on ZX Spectrum 128K / PAL). Initial speed is `speed` (`1..255` ticks per row).
- **Variable pattern lengths & loop order**: Each `[PatternN]` may have its own row count (`1..256`), and `PlayOrder` marks the loop restart position via `L` (`restart_order`).
- **Effects**:
  - `Bxxx` (`param >= 1`): Updates playback speed to `param` ticks per row.
  - TurboSound dual-chip modules synchronize `song` and `song.second_chip` across `iter_note_events(include_second_chip=True)`, `get_duration()`, and `get_loop_info()`, while still allowing per-chip inspection via `song.second_chip` or `include_second_chip=False`.

### GoatTracker 2 (`.sng`)

- **Per-channel frame sequencer**: `GoatTrackerSong.iter_playback_rows()` runs GoatTracker 2's two-phase per-channel frame/tick sequencer directly, modeling independent per-channel order lists, pattern repeats (`0xD0..0xDF`), variable pattern lengths (`1..128`), and per-channel vs global tempo synchronization.
- **Clock & multi-speed**: Base frame rate is `50.0` Hz PAL (`pal=True`) or `60.0` Hz NTSC (`pal=False`), multiplied by `speed_multiplier` (`1..16`, e.g. `2` for 2x-speed 100 Hz SID tunes). Default tempo is `6 * speed_multiplier` ticks per row; when instrument 63 (`instruments[62]`) has `wave_ptr == 0` and `ad >= 2`, GoatTracker sets internal `tempo = ad - 1` (so `ad == 2` selects **funktempo** alternating `(9, 6) * speed_multiplier` ticks/row, while `ad >= 3` sets `ad` ticks/row).
- **Effects**:
  - `F00`–`F7F`: Global tempo across all channels (`F03`–`F7F` set `val` ticks/row; `F02` sets 3 ticks/row; `F00`/`F01` enable funktempo).
  - `F80`–`FFF`: Per-channel tempo for the issuing channel only (enabling exact tuplet/polyrhythm synchronization).
  - `Exx`: Funktempo selecting alternating `(left, right)` tick counts from `speed_table[xx - 1]` (or reusing the current funktempo speeds, initially `(9, 6) * speed_multiplier`, when `xx == 0`) across all channels.

### SID Factory II (`.sf2`)

- **Global Tempo table + per-channel variable sequences**: `SF2Song.iter_playback_rows()` steps all active voices in lockstep against the driver's global `Tempo` table while each channel advances independently through its own `SF2OrderList` (with per-step signed transpositions `-32..+93`, variable sequence lengths `1..1024`, and `0xFF` loop vs `0xFE` stop terminators).
- **Clock & groove formula**: Base frame rate is `50.0` Hz PAL (`pal=True`) or `60.0` Hz NTSC (`pal=False`), multiplied by `speed_multiplier` (`1..16`). Starting from `Init[subsong][0]` (or `0` when no `Init` table is present), each byte `v != 0x7F` in the `Tempo` table consumes `(v & 0x7F) + 1` frames per row and wraps back to the current tempo program's start index upon encountering `0x7F`.
- **Effects**:
  - `C00`–`C3F`: Invokes row `0..63` of the driver's `Commands` table. On Driver 11.02+, command type `0x0D` (`Td -- XX`) switches the global tempo program to index `XX`, `0x02` enables portamento, and Driver 11.04+ high-nibble `T` applies sub-row note delay (`1..15` ticks).
  - `L00`: Per-row tie/legato note (`**`), suppressing hard restart / note retrigger on that row.

### BambooTracker (`.btm`)

- **Tempo vs groove modes**:
  - In tempo mode (`use_tempo=True`), row duration is governed by `tempo` (BPM) and `speed` (ticks per row) with effective tick rate `min(tempo / 2.5, tick_frequency * speed)` Hz (`150 BPM -> 60.0 Hz`, `125 BPM -> 50.0 Hz`, respecting the hardware 1-interrupt-tick floor at high tempos).
  - In groove mode (`use_tempo=False` or after `0Oxx`), tempo is bypassed and ticks advance directly at the module's interrupt `tick_frequency` (default `60` Hz NTSC or `50` Hz PAL) using the selected groove's per-row tick counts.
- **Effects**:
  - `0F01`–`0F1F`: Exits groove mode, sets scalar speed to `xx`, and restores tick rate `min(tempo / 2.5, tick_frequency * speed)` Hz.
  - `0F20`–`0FFF`: Exits groove mode, sets BPM tempo to `xx`, and updates tick rate to `min(xx / 2.5, tick_frequency * speed)` Hz.
  - `0Oxx`: Enters groove mode using `grooves[xx]` (when `xx < len(grooves)`) at `tick_frequency` Hz.
  - `0Bxx`: Jumps to order `xx`.
  - `0Dxx`: Breaks to row `xx` of the next order.
  - `0Cxx`: Halts playback after executing the current row's full tick duration (`arg=0`), matching Furnace `FFxx` (unlike FamiTracker `Cxx` and AHX `F00` which halt immediately with `0` row ticks).

### Reality AdLib Tracker (`.rad`)

- **Clock & BPM**:
  - Default playback rate is `50.0` Hz (`bpm=None`, `slow_timer=False`).
  - Custom RAD v2.1 BPM (`46..300`) runs at `bpm * 2 / 5` Hz (`125 BPM -> 50.0 Hz`, `100 BPM -> 40.0 Hz`, `200 BPM -> 80.0 Hz`).
  - Legacy slow-timer mode (`slow_timer=True`) runs at `18.2` Hz (overriding custom BPM).
- **Order-list jump markers & decimal effects**:
  - Order entries with bit 7 set (`order_jumps[order_idx] = target`) redirect immediately to `target` without consuming ticks.
  - `Fxx` (`01..99` decimal): Updates row speed immediately on the current row.
  - `Dxx` (`00..63` decimal): Breaks to row `xx` of the next order (resolving any jump marker at the next order position).

### AdLib Tracker II (`.a2m`)

- **Clock & IRQ tempo**:
  - `tempo` (`1..255`) specifies the playback IRQ tick rate directly in Hz (default `50` Hz; `18` maps to the DOS `18.2` Hz PIT rate).
  - `speed` (`1..255`) specifies ticks per row (default `6`).
- **Order-list jump markers & dual-column effects**:
  - Order entries with bit 7 set (`order_jumps[order_idx] = target`) follow jump chains (`0x80 | target`) with circular-jump protection; jumps to unvisited orders (including backward jumps) continue playback until cycle detection hits a visited state or the cursor runs past the order list into implicit `0x80` end-of-song padding.
  - `Exx` (`01..FF`): Updates IRQ tempo in Hz (`18 -> 18.2` Hz).
  - `Fxx` (`01..FF`): Updates row speed in ticks per row.
  - `Bxx`: Jumps to order `xx` (suppressed while a `ZCx`/`ZDx` pattern loop is pending on the same channel/row). When combined with `Dyy` on the same row, jumps to `(order=xx, row=yy)`.
  - `Dxx`: Breaks to row `xx` of the next order when `xx < n_rows`, wrapping to row `0` when `xx >= n_rows`.
  - `ZCx` / `ZDx`: Per-channel pattern loop (`x = 0` marks loop start, defaulting to row `0` per pattern when no `ZC0`/`ZD0` precedes it; `x = 1..F` repeats `x` times; simultaneous cross-channel loops respect earlier-channel priority).
  - `&0x` / `&1x`: Pattern delay adding `max(1, x)` ticks (`&0x`, so `&00` adds 1 tick) or `max(1, x * speed)` ticks (`&1x`, so `&10` adds 1 tick) to the current row.

### Little Sound DJ (`.lsdsng`, `.sav`)

- **Clock & BPM**:
  - Song tempo spans `40..295` BPM (raw byte `< 40` wraps to `byte + 256`, default `128` BPM).
  - Tick rate follows LSDJ's 24-ticks-per-quarter-note clock (`tick_hz = bpm * 0.4` Hz, corresponding to 4 steps/beat × 6 ticks/step on the default `[6, 6]` groove).
- **Per-channel chains, grooves, hops, and note controls**:
  - Each of the 4 DMG channels (`PU1`, `PU2`, `WAV`, `NOI`) sequences its own contiguous chain block independently, applying per-chain-step signed semitone transpositions and wrapping at its own block end.
  - `Txx`: Sets global tempo (`40..295` BPM, updating `tick_hz = bpm * 0.4` Hz).
  - `Gxx` (`00..1F`): Selects one of the 32 16-step grooves for the current channel (active steps are leading non-zero tick values; falls back to `[6]`).
  - `H0y` (`00..0F`): Jumps immediately (0 ticks on the hop row) to row `y` of the channel's next phrase (used e.g. on step `C` for 3/4 waltz phrases).
  - `Hxy` (`10..FE`): Loops immediately back to row `y` of the current phrase `x` times.
  - `HFF`: Halts playback on the current channel (`termination_reason="halt"` when all active channels halt).
  - `Dxx` / `Kxx` / `Lxx`: Sub-row note delay (`Dxx` ticks), note kill (`Kxx` ticks), and pitch slide / legato (`Lxx`) honored by `iter_note_events()` and `to_midi()`.

### hUGETracker (`.uge`)

- **Clock & hardware timer tempo**:
  - When `timer_enabled=False`, playback runs at the Game Boy DMG VBlank rate (`59.727500569606` Hz).
  - When `timer_enabled=True`, playback runs at `4096.0 / ((0xFF - timer_divider) + 1)` Hz (matching hUGETracker's DMG TAC 4096 Hz timer formula).
  - Initial row speed is `ticks_per_row` (`1..255`).
- **Effects**:
  - `Fxx` (`xx >= 1`): Updates row speed (`ticks_per_row`) immediately.
  - `B00`: Breaks to row `0` of the next order.
  - `Bxx` (`xx >= 1`): Jumps to 0-based order `xx - 1` (1-based in hUGEDriver).
  - `Dxx` (`xx >= 1`): Pattern break to 0-based row `xx - 1` of the next order.
  - `7xx` / `Exx` / `3xx`: Sub-row note delay (`7xx`), note cut (`Exx`), and tone portamento (`3xx`) honored by `iter_note_events()` and `to_midi()`.

### Arkos Tracker 2/3 (`.aks`)

- **Clock & replay frequency**:
  - Each `ArkosSubsong` defines an explicit `replay_frequency_hz` (typically `50.0` Hz for PAL CPC/Atari ST/Spectrum or `60.0` Hz for NTSC) and `initial_speed` (`1..255` ticks per row).
- **Linker positions & speed tracks**:
  - Playback traverses linker positions `0..end_position` inclusive, where each position specifies its own pattern `height` (`1..256` rows) and per-channel signed semitone transpositions (`OrderMatrix.get_transpose()`), wrapping to `loop_start_position` at `end_position`.
  - Every pattern references a sparse `speed_tracks` index; any row with a non-zero speed-track value updates the active row speed immediately (enabling arbitrary swing/groove tempos).
  - Track effects `Gxxx` (`pitchGlide`) and `L0xx` (`legato`) are honored as tone-portamento/legato transitions in `iter_note_events()` and `to_midi()`, while `V00x` (`volume`) scales MIDI Note-On velocity.
  - Sparse `event_tracks` digidrum triggers are emitted as `NoteEvent` records on virtual channel `sub.n_channels` (`chip="Digidrum"`) using the sample's `digidrum_note` (default `72` / `C-6`, matching Arkos Tracker 3).

## Hardware Sounding-Pitch & Percussion Parity

`NoteEvent.midi_note` (and `to_midi()`) reports **true acoustic sounding pitch** (ISO concert `A4 = 440 Hz = MIDI 69`) calibrated against hardware divider tables and reference renders across all 14 formats, while keeping `NoteEvent.note` as the unmodified tracker notation:

- **SN76489 / Sega PSG (`fur`, `dmf`)**: Tone channels (`0..2` on SMS, `6..8` on Genesis, `9..11` on Genesis Ext.) apply `+24` semitones (`A-4` -> MIDI `93`); Noise channels and Neo Geo Pocket `T6W28` (`0xBF`) apply `0` semitones.
- **NES 2A03 & expansions (`ftm`, `fur`, `dmf`)**: 2A03 Pulse 1–2, VRC6 Pulse/Saw, MMC5 Pulse 1–2, and PC Engine HuC6280 apply `+12` semitones (`A-4 = 880 Hz` -> MIDI `81`); 2A03 Triangle stays `0` semitones (`A-4 = 440 Hz` -> MIDI `69`). FDS applies `-12` semitones in FamiTracker (`.ftm`) and `+12` semitones in Furnace (`.fur`) / DefleMask (`.dmf`), matching each tracker's native octave convention. FamiTracker 2A03 Noise (`0-#`..`F-#`) maps to MIDI `36..51`.
- **Game Boy DMG (`uge`, `lsdj`, `fur`, `dmf`)**: Wave channel (`CH3`) sounds one octave below Pulse (`-12` semitones relative to tracker notation); `UGESong` and `LSDJSong` also account for their native `C-3` = MIDI `36` (`65.41 Hz` = C2) / `A-5` = `440 Hz` (`MIDI 69`) octave conventions.
- **AdLib Tracker II (`.a2m`)**: OPL2/OPL3 pitch table sounds one octave below standard tracker octave labels (`-12` semitones: `C-5` -> MIDI `60`, `A-5` -> MIDI `69`).
- **Vortex Tracker II (`.vt2`)**: Incorporates both `note_table` (Table 0 `ProTracker 3.3/3.4` `+1` st, Table 1 `Sound Tracker` `-2` st, Table 2 `ASM/PSC` `0` st, Table 3 `Real/PT 3.5+` `0` st, Table 4 `Natural` `+2` st) and `chip_freq` scaling (`12 * log2(chip_freq / 1_750_000)`).
- **General MIDI percussion (`to_midi(gm_percussion=True)`)**: Routes Noise, DPCM, YM2608/YM2610 Rhythm (`BD/SD/TOP/HH/TOM/RIM` -> GM `36/38/49/42/45/37`), OPL/OPLL/A2M Percussion (`BD/SD/TOM/TOP/HH` -> GM `36/38/45/49/42`), and Arkos Digidrums to GM Channel 10 (`midi_ch=9`, omitting Program Change) with cross-track same-pitch overlap resolution.
