# Usage Guide

`pulseroll` provides format-faithful, zero-dependency Python primitives for inspecting, editing, timing, diffing, and saving chip-tracker modules.

## Probing, Loading & Streams

Every path-based function accepts `str`, `bytes` (filesystem path), `os.PathLike`, or a readable binary stream (`BinaryIO`, seekable or non-seekable). For raw in-memory `bytes` / `bytearray` / `memoryview` payloads, use `load_song_from_bytes()`, `probe_bytes()`, and `detect_format_from_bytes()`.

```python
import io
from pulseroll import detect_format, load_song, load_song_from_bytes, probe_file

# Lightweight two-stage format detection & probing (no full parse)
fmt = detect_format("demo.fur")          # "fur"
info = probe_file("demo.fur")            # ProbeResult(supported=True, ...)

# Load from path, PathLike, or binary stream (explicit filename wins over stream.name)
song = load_song("demo.fur")
raw = song.to_bytes()
from_stream = load_song(io.BytesIO(raw), filename="demo.fur")

# Load directly from in-memory bytes/bytearray/memoryview
from_bytes = load_song_from_bytes(raw, filename="demo.fur")
```

Note that `song.save(target)` and `song.to_bytes()` always serialize in the song's native format (changing the output filename extension does not convert between formats).

## Inspecting Metadata, Views & ASCII Pattern Dumps

Every `Song` exposes uniform top-level metadata (`title`, `author`, `system`, `tracker`, `n_channels`, `n_orders`, `n_rows`, `n_subsongs`, `instruments`, `subsongs`, `orders`), a read-only `SongView` snapshot via `song.view()`, and tracker-style ASCII rendering via `song.to_ascii()`:

```python
from pulseroll import load_song

song = load_song("demo.fur")
view = song.view()
print(
    view.format,
    view.title,
    view.author,
    view.n_channels,
    view.n_subsongs,
    view.n_instruments,
    view.n_samples,
)
print("Orders:", len(song.orders), "Subsongs:", len(song.subsongs))

# Render the active (or specified) subsong as compact tracker-style ASCII
ascii_text = song.to_ascii(subsong=0, order_only=True, include_headers=True)

# Filter to specific orders, row slices, and channels
excerpt = song.to_ascii(orders=0, rows=slice(0, 16), channels=[0, 1])
```

`SongView` provides `format`, `title`, `author`, `system`, `tracker`, `n_subsongs`, `n_channels`, `n_instruments`, `n_used_instruments`, `n_wavetables`, `n_samples`, and `subsongs` (a tuple of `SubsongView` objects).

## Uniform Coordinates, Effects & Editing

Every cell accessor uses the same `(order_idx, row, channel)` coordinate order, 0-based instrument indices (`None` = empty), and variable per-channel effect columns. Pass `""` to clear a note or `None` to clear an instrument, volume, or effect slot.

```python
from pulseroll import FurnaceSong

song = FurnaceSong(n_rows=64, title="Example", author="Composer")
song.subsong.effect_columns[0] = 2
song.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="0481")
song.set_effect(0, 0, 0, "0A0F", column=1)

# Inspect a cell
cell = song.get_cell(0, 0, 0)
print(cell.note, cell.instrument, cell.volume, cell.effects)

# Populate a standalone Track directly with Track.set_note() (validates note & effect syntax)
track = song.subsong.ensure_track(0, 0)
track.set_note(4, "E-4", instrument=0, volume=12, effect="0481")

# Label channels for ASCII dumps, HTML reports, MIDI tracks, and stem filenames
song.subsong.channel_names[0] = "Pulse Lead"

# Transpose pitch notes atomically across channel, order, and subsong slices
song.transpose(+2, channels=[0], orders=[0], subsong=0)

# Clean up unreferenced tracks or instruments
song.remove_unused_tracks()
song.remove_unused_instruments()
```

### `if_occupied` Modes & Global-Effect Overwrite Protection

`Song.set_effect(order_idx, row, channel, effect, *, column=0, if_occupied="replace", subsong=None)` and `Song.set_note(..., effect=..., effect_column=None, if_occupied="replace")` support four collision policies when the target effect column is already occupied:

- `"replace"` (or `"overwrite"` in `set_note`, default): overwrites the target column, **unless** it holds a global timing/flow-control effect (such as `0Bxx`/`0Dxx`/`0Fxx`/`FFxx` in Furnace or `Bxx`/`Cxx`/`Dxx`/`Fxx` in FamiTracker) and the replacement is from a different effect family — in which case `ValueError` is raised to prevent accidental timing corruption.
- `"free_column"`: searches for the next empty effect column on the same channel (within `subsong.effect_columns[channel]`) and raises `ValueError` if none is free.
- `"free_channel"`: searches across channels on the same row for a free effect column (useful when placing global speed/jump commands).
- `"raise"` (or `"error"` in `set_note`): always raises `ValueError` if the target column is occupied.

## Per-Format Creation & Editing Quick Reference

All 14 `Song` subclasses can be constructed directly from scratch with format-native defaults. Because `pulseroll` stays faithful to each tracker's wire model, note syntax, effect widths, volume columns, and order rules vary by format:

| Class | Key `__init__` kwargs | Effect Width & Example | Allowed Special Notes | Cell Volume | Key Format Constraints |
|---|---|---|---|---|---|
| `FurnaceSong` | `chips` (default: `[FurnaceChip(chip_id=0x06, channels=5)]`; also accepts `FUR_CHIP_*` int IDs), `n_rows`, `title`, `author`, `tick_hz`, `speeds`, `compressed` | 4 chars (`"0481"`, `"0B00"`) | `"off"`, `"release"`, `"macro_release"` | `0..255` | `1..8` FX cols; supports `FREQ:<u32>` notes; `FUR_CHIP_*` constants are re-exported directly from top-level `pulseroll` (e.g., `from pulseroll import FUR_CHIP_NES`) as well as `pulseroll.formats.furnace.chips` (`CHIP_TABLE`); starts with `instruments=[]` |
| `FTMSong` | `expansion` (`EXP_*` bitmask from `pulseroll`), `n163_channels`, `n_rows`, `title`, `author`, `machine`, `speed`, `tempo`, `variant` | 3 chars (`"F06"`, `"442"`) | `"cut"`, `"release"`, `"echo"`, `"^1"`–`"^3"` | `0..15` | `1..4` FX cols; noise ch uses `"0-#"`..`"F-#"`; starts with `instruments=[]` |
| `AHXSong` | `n_rows`, `title`, `speed_multiplier` | 3 chars (`"C40"`, `"F06"`) | *(none)* | `None` (unsupported) | Shared `track_pool`; track `0` is immutable empty track; assign non-zero track first; no wire `author`; starts with `instruments=[]` |
| `HVLSong` | `n_channels` (`4..16`), `n_rows`, `title`, `speed_multiplier`, `mixgain`, `stereo_mode` | 3 chars (`"C40"`, `"F06"`) | *(none)* | `None` (unsupported) | Same shared-pool & track-`0` rules as `AHXSong`; 2 FX cols; starts with `instruments=[]` |
| `DMFSong` | `system_id` (`DMF_SYSTEM_*` from `pulseroll`), `n_rows`, `title`, `author`, `time_base`, `tick_time_1`, `tick_time_2`, `compressed` | 4 chars (`"0481"`, `"0906"`) | `"off"`, `"release"`, `"macro_release"` | `0..255` | `1..4` FX cols; single subsong; starts with `instruments=[]` |
| `VT2Song` | `n_rows`, `title`, `author`, `note_table`, `chip_freq`, `int_freq`, `speed` | 4 chars (`"1020"`, `"B006"`) | `"off"` | `1..15` | Whole-pattern orders (`[p, p, p]`); pre-populates 31 fixed `VT2Sample` slots; attach `second_chip` for 6-ch TurboSound |
| `GoatTrackerSong` | `n_channels` (`3` or `6`), `n_rows`, `pal`, `speed_multiplier` | 3 chars (`"110"`, `"F06"`) | `"off"`, `"keyon"` | `None` (unsupported) | Shared pattern pool + native `GoatOrderList` (`order_lists`) repeats (`1..17`) & sticky transposes; starts with `instruments=[]` |
| `BambooTrackerSong` | `song_type`, `n_rows`, `tick_frequency`, `tempo`, `speed`, `title`, `author` | 4 chars (`"0037"`, `"0F06"`) | `"off"`, `"cut"`, `"^0"`–`"^3"` | `0..255` | `1..4` FX cols; 16 (Standard) or 19 (FM3 Exp.) ch; starts with `instruments=[]` |
| `RADSong` | `speed`, `bpm`, `slow_timer`, `description` | 3 chars (`"F06"`, `"D00"`) | `"off"` | `None` (unsupported) | Whole-pattern orders (`[p]*9`); `order_jumps` for `0x80\|target` jumps; no wire `title`/`author`; starts with `instruments=[]` |
| `A2MSong` | `n_channels` (`1..20`), `n_rows`, `tempo`, `speed`, `flag_4op`, `title`, `author` | 3 chars (`"F06"`, `"ZC2"`) | `"off"` | `None` (unsupported) | Whole-pattern orders (`[p]*n_ch`); 2 FX cols; `order_jumps` synced across order edits; starts with `instruments=[]` |
| `LSDJSong` | `name`, `tempo`, `format_version`, `container_format` (`"lsdsng"` / `"sav"`) | 3 chars (`"G01"`, `"H00"`) | *(none)* | `None` (unsupported) | 4 DMG ch (`PU1`/`PU2`/`WAV`/`NOI`); Song -> Chain -> Phrase hierarchy; pre-populates 64 fixed instruments, 256 4-bit waves, 32 tables/grooves; `.sav` banks hold working RAM (`subsongs[0]`) + up to 32 archived slots |
| `UGESong` | `title`, `author`, `comment`, `ticks_per_row`, `timer_enabled`, `timer_divider` | 3 chars (`"C0F"`, `"B01"`) | *(none)* | `None` (unsupported) | 4 DMG ch (`Duty 1`, `Duty 2`, `Wave`, `Noise`); shared 64-row pattern pool; pre-populates 45 fixed `UGEInstrument` slots (3×15 banks) — **`set_note(..., instrument=...)` expects bank-local `0..14`** (not flat `0..44` across `song.instruments`); 16×32-nibble `UGEWave` wavetables; 16 routines |
| `ArkosSong` | `title`, `author`, `composer`, `comment`, `psgs`, `initial_speed`, `replay_frequency_hz`, `n_rows` | 4 chars (`"V00F"`, `"G240"`) | `"off"` | `None` (unsupported) | Multi-PSG (`3×N` AY-3-8912 / YM2149F ch); 1–4 FX cols (lossless 12-bit via `arkos_effect()`); pre-populates 1 reserved RST slot at index `0` (`"off"`), playable instruments `>= 1`; per-position variable heights, transposes, and `speed_tracks` / `event_tracks` |
| `SF2Song` | `n_channels` (`3`, `6`, `9`, `12`), `n_rows`, `pal`, `sid_model`, `speed_multiplier`, `tempo_ticks` | 3 chars (`"C00"`–`"C3F"`, `"L00"`) | `"off"`, `"keyon"` | `None` (unsupported) | C64 PRG (`0x1337`) preserving embedded 6502 driver & IRQ stub; shared sequence pool + per-channel `SF2OrderList` transposes & loop/stop markers; pre-populates 32 driver-native `SF2Instrument` slots |

> **Pre-populated vs empty instrument banks:** `VT2Song` (31 fixed slots), `LSDJSong` (64 fixed slots), `UGESong` (45 fixed slots: 3 banks × 15, indexed bank-locally `0..14` in `set_note()`), `ArkosSong` (1 reserved RST slot at index `0`), and `SF2Song` (32 fixed driver-table slots) pre-populate `song.instruments` on construction. All other formats start with `instruments=[]` and expect you to append instruments before referencing them.

### From-Scratch Authoring Examples (Furnace, Arkos Tracker 3, BambooTracker, Vortex Tracker II, SID Factory II)

**Furnace (`.fur`)** — build a multi-chip Sega Mega Drive (`YM2612 + SN76489`) song with 4-op FM (`FMFeature` / `FMOperator`), signed PSG macros (`FUR_MACRO_WS_I8`), PCM drum samples (`FurnaceSample` / `SampleMapFeature`), per-chip volume ceilings (`0..127` on YM2612, `0..15` on SN76489), and SN76489's `+24` semitone octave convention:

```python
from pulseroll import (
    FUR_CHIP_SN76489,
    FUR_CHIP_YM2612,
    FUR_INST_AMIGA,
    FUR_INST_FM,
    FUR_INST_STD,
    FUR_MACRO_ARP,
    FUR_MACRO_VOL,
    FUR_MACRO_WS_I8,
    FMFeature,
    FMOperator,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    SampleMapFeature,
    as_pcm,
    lint_song,
)

# Mega Drive layout: channels 0..5 = YM2612 (CH6 doubles as DAC via 1701), channels 6..9 = SN76489
fur = FurnaceSong(
    chips=[FUR_CHIP_YM2612, FUR_CHIP_SN76489],
    n_rows=16,
    tick_hz=60.0,
    speeds=[6],
    title="MD Synth Demo",
)

# 0: YM2612 4-op FM Bass (tl is attenuation: 0 = loudest, 127 = silent)
fur.instruments.append(
    FurnaceInstrument(
        name="FM Bass",
        type=FUR_INST_FM,
        fm=FMFeature(
            alg=4,
            fb=5,
            operators=[
                FMOperator(mult=1, tl=22, ar=31, dr=10, sl=3, rr=7),
                FMOperator(mult=2, tl=0, ar=31, dr=8, sl=2, rr=7),
                FMOperator(mult=1, tl=28, ar=31, dr=12, sl=4, rr=7),
                FMOperator(mult=1, tl=0, ar=31, dr=6, sl=2, rr=7),
            ],
        ),
    )
)

# 1: SN76489 PSG Arp (use FUR_MACRO_WS_I8 for signed/negative macro values;
# default flags=0 also auto-promotes when values fall outside 0..255)
fur.instruments.append(
    FurnaceInstrument(
        name="PSG Arp",
        type=FUR_INST_STD,
        macros=[
            FurnaceMacro(code=FUR_MACRO_VOL, data=[15, 13, 10, 7, 4, 0]),
            FurnaceMacro(code=FUR_MACRO_ARP, flags=FUR_MACRO_WS_I8, loop=0, data=[0, -12, 7]),
        ],
    )
)

# 2: PCM Kick sample on YM2612 CH6 DAC (NumPy users can also call FurnaceSample.from_numpy(...))
fur.samples.append(
    FurnaceSample(
        name="Kick",
        c4_rate=22050,
        compat_rate=22050,
        depth=16,
        data=as_pcm([0, 26000, 18000, -14000, 8000, -4000, 0]),
    )
)
fur.instruments.append(
    FurnaceInstrument(
        name="PCM Kick",
        type=FUR_INST_AMIGA,
        sample_map=SampleMapFeature(init_sample=0),
    )
)

# YM2612 FM volume is 0..127; hard panning uses 08F0 / 080F / 08FF
fur.set_note(0, 0, 0, "C-2", instrument=0, volume=120, effect="08FF")
# YM2612 CH6 (channel 5): enable DAC mode with 1701 before triggering PCM kick
fur.set_note(0, 0, 5, "C-4", instrument=2, volume=127, effect="1701")
# SN76489 PSG volume is 0..15; tone channels sound +24 semitones above tracker notation (C-3 -> MIDI 72)
fur.set_note(0, 0, 6, "C-3", instrument=1, volume=15)

assert lint_song(fur, ["general", "ym2612_psg"]).ok
```

**Arkos Tracker 3 (`.aks`)** — configure `ArkosPSGConfig`, PSG cells with `link="softwareOnly"`, and Digidrum `event_tracks`:

```python
from pulseroll import (
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPSGConfig,
    ArkosSampleData,
    ArkosSong,
    ArkosSpecialTrack,
)

aks = ArkosSong(title="CPC Groove", psgs=[ArkosPSGConfig.cpc()], n_rows=16, initial_speed=6)
aks.instruments.append(
    ArkosInstrument(
        name="Lead",
        instrument_type="psg",
        is_looping=True,
        cells=[ArkosInstrumentCell(volume=15, link="softwareOnly")],
    )
)
aks.instruments.append(
    ArkosInstrument(
        name="Kick",
        instrument_type="digi",
        sample=ArkosSampleData(frequency_hz=11025, pcm_u8=bytes([128, 220, 40, 128] * 8)),
    )
)
aks.subsongs[0].channel_names = ["Lead", "Chord", "Bass"]
aks.set_note(0, 0, 0, "C-5", instrument=1)
aks.subsongs[0].event_tracks[1] = ArkosSpecialTrack(index=1, cells={0: 2, 8: 2})
aks.subsongs[0].patterns[0].event_track_index = 1
```

**BambooTracker (`.btm`)** — define `BTMFMEnvelope` / `BTM_INST_*` patches and allocate tracks with `sub.ensure_track()`:

```python
from pulseroll import (
    BTM_INST_FM,
    BTMFMEnvelope,
    BTMFMOperator,
    BTMInstrument,
    BambooTrackerSong,
)

btm = BambooTrackerSong(title="PC-98 Lead", n_rows=16, tempo=140, speed=6)
btm.properties.fm_envelopes[0] = BTMFMEnvelope(
    index=0,
    al=4,
    fb=5,
    operators=[BTMFMOperator(ar=31, dr=8, sr=4, rr=7, tl=24, ml=1) for _ in range(4)],
)
btm.instruments.append(BTMInstrument(index=0, name="FM Brass", inst_type=BTM_INST_FM, env_idx=0))
tr = btm.subsongs[0].ensure_track(0, 0)
tr.set_note(0, "C-4", instrument=0, volume=0)
tr.set_note(4, "G-4", instrument=0, volume=0)
```

**Vortex Tracker II (`.vt2`)** — author `VT2SampleLine` envelopes, `VT2Ornament` arpeggios, and optional 6-channel TurboSound `second_chip`:

```python
from pulseroll import VT2Ornament, VT2SampleLine, VT2Song

vt2 = VT2Song(title="AY Dual", n_rows=16, speed=6)
vt2.instruments[0].lines = [
    VT2SampleLine(tone=True, volume=15),
    VT2SampleLine(tone=True, volume=12, tone_shift=-2),
]
vt2.instruments[0].loop = 1
vt2.ornaments[0] = VT2Ornament(index=1, loop=0, values=[0, 4, 7])
vt2.subsongs[0].channel_names = ["Lead", "Arp", "Bass"]
vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15)

chip2 = VT2Song(title="AY Dual Chip 2", n_rows=16, speed=6)
chip2.set_note(0, 0, 0, "G-4", instrument=0, volume=14)
vt2.second_chip = chip2
```

**SID Factory II (`.sf2`)** — author from an official C64 driver binary for real hardware playback:

> **Important:** `SF2Song()` constructs a self-contained structural container with a minimal silent `RTS` 6502 stub (for offline analysis, editing, MIDI/HTML export, and unit tests). To author a `.sf2` file that actually produces sound on a Commodore 64 or emulator, start from an official SID Factory II driver binary (for example `sf2driver11_05.prg` shipped with SID Factory II) so the embedded 6502 playroutine is preserved intact:

```python
from pulseroll import SF2OrderList, SF2OrderStep, SF2Song, load_song

# For real C64 audio, start from an official driver binary:
# sf2 = load_song("sf2driver11_05.prg")
# Driver .prg templates initially map all 3 channels to sequence 0; assign distinct sequences
# per channel (e.g. sf2.orders.set(0, ch, ch)) before authoring independent channel tracks.
sf2 = SF2Song(n_rows=32, tempo_ticks=6)
sf2.title = "C64 Arp"

# Configure Tempo table: each byte v != 0x7F lasts (v & 0x7F) + 1 frames per row; 0x7F loops
tempo = sf2.get_table("Tempo")
tempo.set_row(0, [5])     # 6 frames/row
tempo.set_row(1, [0x7F])  # loop to start_idx

# Configure Commands table (Driver 11: [opcode, param1, param2]) and per-channel sequences
cmds = sf2.get_table("Commands")
cmds.set_row(0, [0x01, 0x03, 0x04])  # vibrato
sf2.set_note(0, 0, 0, "C-4", instrument=0, effect="C00")
sf2.set_note(0, 4, 0, "E-4", effect="L00")  # per-row tie/legato (cannot combine with instrument)
sf2.set_note(0, 8, 0, "off")                # gate off (---)
sf2.set_note(0, 12, 0, "keyon")             # gate on (+++)

# Inspect or replace native per-channel order lists (signed transposes -32..+93, loop or stop)
sf2.set_order_list(0, SF2OrderList(steps=[SF2OrderStep(0, transpose=0), SF2OrderStep(0, transpose=+12)], loop_step=0))
# Note: speed_multiplier is a runtime playback setting and is not persisted in .sf2 PRG wire headers.
sf2.save("c64_arp.sf2")
```

### Concert A4 (`440 Hz`) & Octave Conventions by Format

Because `pulseroll` preserves each tracker's native note labels on cells while resolving **true acoustic sounding pitch** in `NoteEvent.midi_note` and `to_midi()`, concert `A4 = 440 Hz` (`MIDI 69`) maps to different tracker octaves across formats (see [Hardware Sounding-Pitch & Percussion Parity](timing.md#hardware-sounding-pitch--percussion-parity) for the full chip table):

- **FamiTracker (`.ftm`/`.0cc`/`.dnm`) & Furnace (`.fur`) / DefleMask (`.dmf`) NES / VRC6 / MMC5 / HuC6280:** `A-3` = `440 Hz` (`MIDI 69`), `A-4` = `880 Hz` (`MIDI 81`) on 2A03 Pulse 1–2, VRC6 Pulse/Saw, MMC5 Pulse 1–2, and PC Engine HuC6280. 2A03 Triangle sounds one octave lower (`A-4` = `440 Hz`, `MIDI 69`), FamiTracker FDS sounds two octaves lower (`A-5` = `440 Hz`, `MIDI 69`), and Furnace/DMF FDS follows `A-3` = `440 Hz` (`+12 st`).
- **Furnace (`.fur`) / DefleMask (`.dmf`) SN76489 (Sega PSG):** `A-2` = `440 Hz` (`MIDI 69`), `A-0` = `110 Hz` on tone channels (`+24` semitones relative to tracker notation; Noise and Neo Geo Pocket `T6W28` use `0` offset).
- **hUGETracker (`.uge`), Little Sound DJ (`.lsdsng`/`.sav`), Arkos Tracker (`.aks`), and AdLib Tracker II (`.a2m`):** `A-5` = `440 Hz` (`MIDI 69`), `C-5` = Middle C (`MIDI 60`). On Game Boy DMG (`uge`, `lsdj`, `fur`, `dmf`), the Wave channel (`CH3`) additionally sounds 1 octave below the Pulse channels (`-12` semitones relative to tracker notation).
- **Standard (`A-4 = 440 Hz`, `MIDI 69`):** AHX/HVL, GoatTracker 2, SID Factory II, BambooTracker, RAD, and most non-SN76489/non-NES-Pulse Furnace/DMF chips (`YM2612`, `AY-3-8910`, `SID`, etc.). `VT2Song` depends on `note_table` and `chip_freq`.

## Multi-Subsong & Shared Track Pools

- **Per-channel track banks** (Furnace, FamiTracker, DefleMask, BambooTracker): Each channel maintains its own `dict[int, Track]` indexed by `orders[order_idx, channel]` (read via `orders[order_idx, channel]` or `orders.get(order_idx, channel)` and written via `orders[order_idx, channel] = idx` or `orders.set(order_idx, channel, idx)`). Whole-pattern formats (Vortex Tracker II, RAD, AdLib Tracker II) project onto the same `OrderMatrix` interface with uniform per-row pattern indices (`[p] * n_channels`).
- **Shared track pools** (AHX, HivelyTracker, GoatTracker 2, SID Factory II, hUGETracker): All channels and subsongs share a global track pool (`song.track_pool` in AHX/HVL with immutable empty track `0`; shared pattern/sequence pools in `GoatTrackerSong` and `SF2Song` paired with native per-channel `GoatOrderList`/`SF2OrderList` transposes and loop points; shared 64-row pattern pool in `UGESong`). In AHX/HVL, additional subsongs are `start_order` entry points into the shared `OrderMatrix`.

```python
from pulseroll import HVLSong, Track

hvl = HVLSong(n_channels=6, n_rows=32, title="HVL Demo")
hvl.track_pool[1] = Track(32)
hvl.orders.set(0, 0, 1)
hvl.orders.set_transpose(0, 0, +12)
hvl.set_note(0, 0, 0, "C-3", instrument=0, effect="C40")

# Add a second subsong starting at order 1
hvl.orders.append_order([1, 0, 0, 0, 0, 0])
sub1 = hvl.add_subsong(start_order=1)
print(hvl.get_duration(subsong=0), hvl.get_duration(subsong=sub1))
```

## Lazy PCM, Wavetables & Optional NumPy

Samples (`SampleBuffer`, `FurnaceSample`, `FTMDPCMSample`, `DMFSample`, `BTMADPCMSample`) and wavetables (`Wavetable`, `FurnaceWavetable`, `DMFWavetable`, `LSDJWave`, `UGEWave`) remain undecoded until `.data`, `.to_floats()`, or `.to_numpy()` is accessed. Unedited binary payloads pass through losslessly on `to_bytes()` and `diff()`.

```python
from pulseroll import SampleBuffer, Wavetable, as_pcm

smp = SampleBuffer(name="Lead", sample_rate=16000, depth=16, data=as_pcm([0, 12000, -12000]))
floats = smp.to_floats()

# Optional NumPy bridge (install with `pip install 'pulseroll[numpy]'`)
# arr = smp.to_numpy(normalized=True)
# smp2 = SampleBuffer.from_numpy(arr, name="Lead", sample_rate=16000)
# wt = Wavetable.from_numpy(arr, max_val=31)
```

## Structural Diffing & Saving

```python
from pulseroll import FurnaceSong

song = FurnaceSong(n_rows=16, title="Diff Demo")
song.set_note(0, 0, 0, "C-4", instrument=0)

other = song.copy()
other.set_note(0, 4, 0, "E-4")

for diff in song.diff(other):
    print(diff)

# Save to file path, stream, or bytes
song.save("output.fur")
payload = song.to_bytes()
```

## Compressed Single-Module Containers

`detect_format()`, `probe_file()`, `load_song()`, their `*_from_bytes()` / `probe_bytes()`
counterparts, and format-specific `Song.from_file()` / `Song.from_bytes()` / `Song.load()`
methods transparently read modules wrapped in `.gz`, `.bz2`, `.xz`, `.lzma`, or
single-module `.zip` containers (using Python's standard library only, with magic-byte
detection first and a configurable `max_decompressed_bytes` outer-container safety cap
defaulting to 64 MiB on `detect_format*()`, `probe_*()`, `load_song*()`, `Song.from_file()`,
and `Song.from_bytes()`). `save()` always writes the native uncompressed module format.

```python
import gzip
from pulseroll import FurnaceSong, detect_format_from_bytes, load_song_from_bytes, probe_bytes

song = FurnaceSong(n_rows=8, title="Archive Demo")
gz_payload = gzip.compress(song.to_bytes())

assert detect_format_from_bytes(gz_payload) == "fur"
info = probe_bytes(gz_payload)
assert info.supported and info.metadata["container"] == "gzip"
loaded = load_song_from_bytes(gz_payload)
assert loaded.title == "Archive Demo"
```

## Standalone Chip Instruments & Patches

Load, probe, edit, and save standalone patch files (`.fui`, `.fti`, `.dmp`, `.bti`, `.ins`,
`.a2i`, `.sbi`, and 128-patch `.ibk` banks) with `probe_instrument()`, `load_instrument()`,
and per-class `from_file()` / `from_bytes()` / `to_bytes()` / `save()` (which also unwrap
compressed single-patch containers). Every supported `Song` subclass also provides
`export_instrument(index)` and `import_instrument(inst)` to extract or attach patches cleanly
(automatically wiring up FTM sequences/DPCM samples, BambooTracker `INSTPROP`/ADPCM samples,
GoatTracker table slices with jump relocation, and 4-op AdLib pairs).

> **Slot-indexing & format notes:**
> - All `export_instrument(index)` and `import_instrument(inst, *, index=...)` methods accept
>   0-based cell instrument slots (`Cell.instrument`). For sparse-slot formats (`FTMSong`,
>   `BambooTrackerSong`, and `RADSong`, where `RADInstrument.index` is 1-based `slot + 1`),
>   use `song.export_instrument(slot)` or match by `inst.index` rather than indexing
>   `song.instruments[slot]` directly.
> - DefleMask `.dmp` files have no wire instrument-name field, so `DMFInstrument.from_bytes()`
>   reloads with `name == ""`.
> - Furnace `.fui` supports both raw and zlib-compressed `FINS` / legacy `-Furnace instr.-`
>   payloads. `FurnaceSong.export_instrument()` and `import_instrument()` copy the standalone
>   `FurnaceInstrument` record (features, macros, raw features) without bundling or remapping
>   song-level `wavetables` or `samples`.
> - AdLib Tracker II `.a2i` covers pure `_A2ins_` 2-op/4-op OPL patches without `fmreg_table`
>   register-macro blocks (separate `.a2f` files are not currently parsed).
> - In `A2MSong`, unused trailing order-table slots are padded with `0x80` (implicit loop to
>   order 0), so a trailing `append_order_jump(0)` is normalized on reload unless followed by
>   additional order entries. Use `append_order_jump()` / `set_order_jump()` on `RADSong` and
>   `A2MSong` to keep order jumps aligned with `orders`.

```python
from pulseroll import (
    A2MFMOPLData,
    A2MSong,
    FurnaceInstrument,
    FurnaceSong,
    SBIInstrument,
    load_instrument_from_bytes,
    probe_instrument_bytes,
)

# Round-trip a standalone Furnace .fui patch and attach it to a FurnaceSong
patch = FurnaceInstrument(name="Square Lead", type=0)
fui_bytes = patch.to_bytes()
assert probe_instrument_bytes(fui_bytes).detected_format == "fui"
loaded_patch = load_instrument_from_bytes(fui_bytes)

fur = FurnaceSong(n_rows=8)
slot = fur.import_instrument(loaded_patch)
re_exported = fur.export_instrument(slot)
assert re_exported.name == "Square Lead"

# Import a Sound Blaster .sbi patch directly into an A2MSong (or RADSong)
sbi = SBIInstrument(name="OPL Piano", fm_data=A2MFMOPLData(am_vib_eg_car=0x21))
a2m = A2MSong(n_rows=8)
a2m_slot = a2m.import_instrument(load_instrument_from_bytes(sbi.to_bytes()))
assert a2m.instruments[a2m_slot].name == "OPL Piano"
```

## Structured Dict / JSON Export

Every `Song` exposes `to_dict()` and `to_json()` (also available as top-level `song_to_dict()` /
`song_to_json()`), producing a deterministic, schema-versioned (`DICT_SCHEMA_VERSION == "1.0"`),
strictly RFC 8259 JSON-compatible snapshot of metadata, chips, subsongs, order matrices, tracks,
instruments, wavetables, samples, and optional simulated timing/note events.

By default, sparse tracks remain unmaterialized and lazy `SampleBuffer` / `Wavetable` payloads stay
undecoded (`include_buffers=False`, emitting metadata and raw byte lengths only). Pass
`include_buffers=True` to include decoded PCM/wavetable sample lists and base64 raw blocks (still
without mutating lazy `_pending` state).

```python
from pulseroll import DICT_SCHEMA_VERSION, load_song

song = load_song("demo.fur")
snapshot = song.to_dict(include_timing=True, include_note_events=True)
assert snapshot["schema_version"] == DICT_SCHEMA_VERSION

json_text = song.to_json(indent=2, sort_keys=True, include_timing=True)
```

## Standard MIDI File (SMF Type 1) Export

Export any song across all 14 formats to Standard MIDI File (Type 1) bytes or directly to a file or
writable binary stream via `Song.to_midi()` / `Song.save_midi()` (or `song_to_midi()` /
`save_song_midi()`), using pure Python stdlib with zero external dependencies.

MIDI output is built directly on `Song.iter_note_events()`, preserving tempo changes, grooves,
virtual tempo, transposes, note cuts/delays, trailing silence in Track 0 EOT, and loop horizons.
Each chip channel is exported on its own named MIDI track (avoiding GM Channel 10 by default),
with optional Program Change (`0xCn`), Volume CC7 (`0xBn 07`), fine-pitch Pitch Bend (`0xEn`), and
`gm_percussion=True` (routing Noise, DPCM, YM2608/YM2610 Rhythm, OPL/OPLL/A2M Percussion, and Arkos
Digidrums to GM Channel 10 with distinct GM drum keys and cross-track overlap resolution). Dual-chip
`VT2Song` TurboSound modules export both Chip 1 and Chip 2 by default (`include_second_chip=True`).

```python
from pulseroll import load_song

song = load_song("demo.fur")
midi_bytes = song.to_midi(max_loops=2, include_pitch_bend=True, gm_percussion=True)
song.save_midi("demo.mid", max_loops=2, gm_percussion=True)
```

## Hardware & Sound-Driver Constraint Linting

Check any module against built-in hardware and homebrew sound-driver constraint profiles via
`Song.lint()` / `lint_song()` / `check_driver()`, returning a deterministic `LintReport` of
structured `LintDiagnostic` items (`severity`, `code`, `target`, `location`, `message`, `suggestion`).

Built-in targets (discoverable via `list_lint_targets()`):

- **Universal:** `general` (unreachable orders, unused instruments/tracks/samples, OOB instrument references, speed-0 / max-step hazards, loader warnings)
- **NES:** `famitone2`, `ggsound`, `famistudio`, `nes_hardware`
- **Game Boy:** `hugedriver`, `lsdj_sram`, `dmg_hardware`
- **Mega Drive / Genesis:** `ym2612_psg`
- **C64 SID:** `gt2_standard`, `sf2_standard`, `sid_hardware`
- **Multi-PSG:** `arkos_psg`

Custom driver profiles can be registered at runtime with `register_lint_target()`.

```python
from pulseroll import check_driver, lint_song, load_song

song = load_song("demo.fur")
report = lint_song(song, "general")
driver_report = check_driver(song, "nes_hardware")
if not driver_report.ok:
    print(driver_report.format_text())
```

## Optimization, Sync-Safe Stems & Song Concatenation

Compact any module across all 14 formats without changing playback duration or note events via
`song.compact()` (in-place) or `optimize_song(song)` (returns a compacted copy plus a structured
`CompactReport`), split multi-channel/multi-chip songs into sample-locked playable stems with
`split_stems()` / `song.split_stems()`, and join compatible songs sequentially with
`concatenate_songs()`:

```python
from pulseroll import concatenate_songs, load_song, optimize_song, split_stems

song = load_song("demo.fur")

# 1. Playback-equivalent optimization & compaction
#    - deduplicate_instruments=True merges exact-content duplicate instruments before pruning
#    - strip_redundant_cells=True clears redundant same-volume continuation cells (note-trigger
#      instrument numbers are preserved because note triggers reload the instrument envelope).
#      Hardware caveat: on NES 2A03 and Game Boy DMG channels (where volume writes can re-trigger
#      hardware envelopes/length counters or be skipped by drivers), redundant volume-cell stripping
#      is intentionally conservative / skipped on channels where stripping could alter hardware output.
optimized, report = optimize_song(song, deduplicate_instruments=True)
print(report.format_text())  # bytes saved, deduplicated tracks/instruments, pruned orders/assets

# 2. Sync-safe stem splitting (preserves global tempo/speed/jumps/breaks from muted channels)
ch_stems = split_stems(song, by="channel")
chip_stems = song.split_stems(by="chip")
custom = split_stems(song, groups={"melody": [0, 1], "rhythm": [2, 3, 4]})

# 3. Seamless song concatenation (remaps tracks/instruments/side-tables, neutralizes intermediate
#    loops, preserves tempo; songs[0]'s existing bank is preserved while only referenced instruments
#    from songs[1:] are imported — pass deduplicate_instruments=True to reuse identical instruments)
medley = concatenate_songs([song, song.copy()], gap_orders=0, deduplicate_instruments=True)
medley.save("medley.fur")
```

## Self-Contained Interactive HTML Reports

Export any module across all 14 formats to a single portable, offline, XSS-safe `.html` file via
`Song.to_html()` / `Song.save_html()` (or `song_to_html()` / `export_html_report()`). The generated
report embeds all CSS, inline zoomable SVG piano roll (capped at `max_notes=8000` by default, or
`--max-notes` on the CLI, including virtual channels such as Arkos Digidrums and VT2 TurboSound
Chip 2) & wavetable sparklines, interactive order/subsong navigation, hover/click `decode_effect()`
annotations, optional bounded lint diagnostics panel, and instrument/patch cards with zero external
network requests:

```python
from pulseroll import export_html_report, load_song

song = load_song("demo.fur")
song.save_html("demo_report.html", include_lint="general", max_notes=8000, theme="dark")
```

## Inspection, Linting & Reporting CLI

`pulseroll` ships a lightweight zero-dependency CLI invokable either as `pulseroll` (installed
console script) or `python -m pulseroll` for non-destructive inspection, structural diffing,
hardware/driver linting, and offline HTML report export:

```bash
# Fast bounded format/chip/header probe across files or directories (-r for recursive)
pulseroll probe path/to/modules/ -r --json

# Full song summary (format, metadata, chips, subsongs, instruments, load warnings)
pulseroll info track.fur --json

# Exact per-subsong timing, loop points, reachability, and hidden subsong discovery
pulseroll timing track.fur --discover --json

# List instruments, wavetables, and samples with usage summary
pulseroll instruments track.fur --scope reachable --json

# Render pattern/track rows as readable ASCII (full, filtered, or VT2 TurboSound Chip 2)
pulseroll tracks track.fur --order 0 --channel 0 --rows 0:16
pulseroll tracks dual.vt2 --second-chip

# Structural diff between two modules (exit 0 identical, 1 different, 2 error)
pulseroll diff original.fur edited.fur --json

# Hardware & sound-driver constraint linter (exit 0 pass, 1 errors/strict-warnings, 2 error)
pulseroll lint --list-targets
pulseroll lint stage1.ftm --target famitone2 --strict --json

# Self-contained offline interactive HTML song report
pulseroll html track.fur -o track_report.html --lint general --max-notes 8000
```
