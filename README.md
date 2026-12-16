# pulseroll

[![CI](https://github.com/erodola/pulseroll/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/erodola/pulseroll/actions/workflows/ci.yml?query=branch%3Amain)
[![Ruff](https://github.com/erodola/pulseroll/actions/workflows/lint.yml/badge.svg?branch=main)](https://github.com/erodola/pulseroll/actions/workflows/lint.yml?query=branch%3Amain)
[![Docs](https://github.com/erodola/pulseroll/actions/workflows/docs.yml/badge.svg?branch=main&event=push)](https://erodola.github.io/pulseroll/)
[![Release](https://img.shields.io/github/v/release/erodola/pulseroll?sort=semver)](https://github.com/erodola/pulseroll/releases/latest)
[![Python versions](https://img.shields.io/pypi/pyversions/pulseroll)](https://pypi.org/project/pulseroll/)
[![License](https://img.shields.io/pypi/l/pulseroll)](https://pypi.org/project/pulseroll/)
[![Last Commit](https://img.shields.io/github/last-commit/erodola/pulseroll)](https://github.com/erodola/pulseroll/commits/main)
[![Formats](https://img.shields.io/badge/formats-13-4c8bf5)](https://erodola.github.io/pulseroll/formats.html)

**pulseroll** is a zero-dependency Python (`>=3.10`) reference library for reading, inspecting, editing, timing, diffing, and writing structured chip-synth and hardware-register tracker modules across **13 classic and modern chiptune formats**.

Built in the same direct, format-faithful spirit as [nodmod](https://github.com/erodola/nodmod) (its sister library for sample-based tracker formats), `pulseroll` models chip-tracker structures natively without forcing leaky abstractions:

- **Per-channel order matrices** (`orders[order_idx, channel] -> track_idx`), with native per-entry transposes, repeats, and jump markers where supported.
- **One uniform coordinate order** `(order_idx, row, channel)` across every reader, editor, view, and ASCII dump.
- **Variable multi-effect columns** (1–8 per cell) and **multi-subsong containers** from day one.
- **Frame/tick/groove playback timing & analysis** (NTSC/PAL/custom clocks, groove tables, virtual tempo, per-channel polyrhythmic tempos, jumps, breaks, halts, pattern loops, full-simulation `iter_note_events()` timeline, `get_loop_info()`, `find_unreachable_orders()`, and `discover_subsongs()`).
- **Structured export & zero-dependency CLI** (schema-versioned `to_dict()` / `to_json()`, pure-Python SMF Type 1 `to_midi()` / `save_midi()` built on `iter_note_events()`, and the read-only `pulseroll` / `python -m pulseroll` inspection CLI).
- **Honest format-native synthesis structs** for every format, paired with lossless raw-block pass-through, standalone patch I/O (`.fui`, `.fti`, `.dmp`, `.bti`, `.ins`, `.a2i`, `.sbi`, `.ibk`), transparent compressed-container loading (`.gz`, `.bz2`, `.xz`, `.lzma`, single-module `.zip`), and 100% byte-for-byte save stability.
- **Pure Python standard library** (zero mandatory runtime dependencies; optional NumPy bridge), strict bounds/anti-DoS hardening, PEP 561 `py.typed` typing annotations, and a frozen `v1.x` SemVer API.

Compiled CPU-emulated music rips (`.nsf`, `.sid`, `.spc`, `.gbs`, `.sap`, `.hes`, `.kss`) and raw timestamped register-write logs (`.vgm`, `.ym`, `.dro`, `.imf`) are explicitly out of scope.

**Documentation:** <https://erodola.github.io/pulseroll/> · **Changelog:** <https://github.com/erodola/pulseroll/blob/main/CHANGELOG.md>

## 13-Format Capability Matrix

| Format | Class | Extensions | Versions | Target Hardware / Chips | Channels & FX Cols | Assets & Synthesis | Subsongs / Grooves / Transposes | Compression & Preservation |
|---|---|---|---|---|---|---|---|---|
| **Furnace** | `FurnaceSong` | `.fur` | `<240` (`INFO`) & `>=240` (`INF2`, writes v232/v245/v248) | 50+ chips (dynamic multi-chip) | Dynamic, 1–8 FX | Typed `FM`/`MA`/`O1`–`O4`/`64`/`GB`/`SM`/`LD`/`SN`/`N1`/`FD`/`WS`/`NE` + `RawFeatureBlock`, lazy `SMP2`/`WAVE` | Subsongs, grooves, virtual tempo | Zlib or raw; lossless `RawBlock` pass-through |
| **FamiTracker / 0CC / Dn-FamiTracker** | `FTMSong` | `.ftm`, `.0cc`, `.dnm` | `0x0100`–`0x0600` (`PARAMS` v1–v9, `PATTERNS` v1–v6) | NES 2A03 + VRC6, VRC7, FDS, MMC5, N163, S5B | 5–28 ch, 1–4 FX | `FTMInstrument`, `FTMSequence`, lazy 1-bit `FTMDPCMSample` | Subsongs, 0CC/Dn grooves | Binary blocks; lossless unknown block pass-through |
| **AHX** | `AHXSong` | `.ahx` | `THX\x00` & `THX\x01` | Amiga 4-voice chip synth | 4 ch, 1 FX | `AHXInstrument` + `PListEntry` scripts, shared `track_pool` | Subsongs (`start_order`), per-entry transposes | Compact binary; exact track-0 immutability |
| **HivelyTracker** | `HVLSong` | `.hvl` | `HVL\x00` & `HVL\x01` | Amiga 4–16 ch stereo chip synth | 4–16 ch, 2 FX | `AHXInstrument` + `PListEntry`, stereo mixgain, shared `track_pool` | Subsongs (`start_order`), per-entry transposes | Compact binary; exact track-0 immutability |
| **DefleMask** | `DMFSong` | `.dmf` | v9–v27 (`0x09`–`0x1B`, writes v24–v27) | 16 systems (Genesis, SMS, GB, PCE, NES, C64, Arcade, Neo Geo, MSX2, YMU759) | 3–17 ch, 1–4 FX | `DMFInstrument` (`FM`/`C64`/`GB`/`DMFMacro`), lazy `DMFWavetable`/`DMFSample` | Alternating tick times + time base | Zlib or raw; lazy untouched sample pass-through |
| **Vortex Tracker II** | `VT2Song` | `.vt2` | Plain-text VT2 (`3.5`–`3.7+`, TurboSound) | AY-3-8910 / YM2149 (3 ch or 6 ch dual-AY) | 3 ch (+ `second_chip`), 1 FX | `VT2Sample` (`VT2SampleLine`), `VT2Ornament`, row env/noise | Variable pattern lengths (`1..256`), `second_chip` | UTF-8 / `cp1251` text; preserves `[Info]`, `Colors=`, unknown keys |
| **GoatTracker 2** | `GoatTrackerSong` | `.sng` | `GTS2`–`GTS5` (writes `GTS5`) | Commodore 64 SID (3 ch mono / 6 ch dual-SID) | 3 or 6 ch, 1 FX | `GoatInstrument` + 4 global 255-entry synthesis tables | Subtunes (up to 32), `GoatOrderList` repeats (`1..17`) & sticky transposes | Binary; exact per-channel order-list preservation |
| **BambooTracker** | `BambooTrackerSong` | `.btm` | v1.0.0–v1.6.1 (writes v1.6.1) | NEC PC-98 YM2608 (OPNA) | 16 (Std) / 19 (FM3 Exp.), 1–4 FX | FM/SSG/ADPCM/Drumkit instruments, shared `INSTPROP`, lazy `BTMADPCMSample` | Subsongs, grooves, custom mixer dB | Binary sections; lossless `BTMRawSection` pass-through |
| **Reality AdLib Tracker** | `RADSong` | `.rad` | v1.0 (`0x10`) & v2.1 (`0x21`, writes v2.1) | DOS OPL2 / OPL3 (YM3812 / YMF262) | 9 ch, 1 FX | `RADInstrument` (`RADOPLOperator`, MIDI, instrument/global `RADRiff`) | Order-list `order_jumps`, custom BPM & 18.2 Hz slow timer | Sparse binary + RLE descriptions; exact retrigger flags |
| **AdLib Tracker II** | `A2MSong` | `.a2m` | v1–v14 (writes v14) | DOS OPL2 / OPL3 (2-op, 4-op, 5-voice perc.) | 1–20 ch, 2 FX | `A2MInstrument` (`A2MFMOPLData`, `A2MFMRegTable`), shared arp/vib tables | Order-list `order_jumps`, `flag_4op`, fixed-note flags | Pure-Python Sixpack/LZW/LZSS/aPLib/LZH + CRC32 |
| **Little Sound DJ** | `LSDJSong` | `.lsdsng`, `.sav` | v0–v22+ (LSDJ 3.x–9.x) | Game Boy DMG (PU1, PU2, WAV, NOI) | 4 ch, 1 FX | `LSDJInstrument` (Pulse/Wave/Kit/Noise), `LSDJSynth`, lazy 4-bit `LSDJWave`, 16-step `LSDJTable` | `.sav` multi-project banks (up to 32 + working RAM), 32 grooves, `LSDJChain` transposes | RLE / special-action 512-byte blocks; 191-block SRAM bank diagnostics |
| **hUGETracker** | `UGESong` | `.uge` | v0–v6 (writes v6) | Game Boy DMG / GB Studio (Duty1, Duty2, Wave, Noise) | 4 ch, 1 FX | `UGEInstrument` (3×15 Duty/Wave/Noise + v6 `UGESubpatternRow` tables), 16×32-nibble `UGEWave`, 16 routines | VBlank 59.73 Hz or programmable timer divider | Little-endian binary; byte-exact v6 round-trips |
| **Arkos Tracker 2/3** | `ArkosSong` | `.aks` | AT2 `1.x` & AT3 `3.0` (writes AT3 `3.0`) | Multi-PSG AY-3-8912 / YM2149F (Amstrad CPC, Atari ST, ZX Spectrum, MSX) | 3×N ch (multi-PSG), 1–4 FX | `ArkosInstrument` (PSG cells + digi PCM), `ArkosArpeggio`, `ArkosPitchTable`, `ArkosSpecialTrack` | Multi-subsong, variable position heights, per-channel transposes, speed/event tracks | Plain UTF-8 XML or deterministic ZIP-wrapped `.aks`; XXE/DTD-safe |

See the full [Supported Formats](https://erodola.github.io/pulseroll/formats.html) and [Timing Model](https://erodola.github.io/pulseroll/timing.html) guides for format-level details.

## Installation

```bash
pip install pulseroll
```

With optional NumPy support for sample and wavetable arrays:

```bash
pip install 'pulseroll[numpy]'
```

## Quick Start

### 1. Probe, Load, Inspect, Time, and Dump ASCII

```python
from pulseroll import detect_format, load_song, probe_file

# Lightweight two-stage detection & probing (no full parse)
fmt = detect_format("track.fur")
info = probe_file("track.fur")

# Auto-detect and load any of the 16 supported extensions
song = load_song("track.fur")
view = song.view()
print(view.format, view.title, view.n_channels, song.get_duration())

# Inspect cells and render a compact tracker-style ASCII table
cell = song.get_cell(0, 0, 0)
print(cell.note, cell.instrument, cell.effects)
ascii_dump = song.to_ascii(subsong=0)
```

### 2. Edit, Transpose, Diff, and Save

```python
from pulseroll import load_song

song = load_song("track.fur")
original = song.copy()

# Uniform (order_idx, row, channel) coordinates everywhere.
# Note: effect widths are format-native — 4 chars ("CCxx") for fur/dmf/vt2/btm/aks,
# 3 chars ("Cxx") for ftm/ahx/hvl/sng/rad/a2m/lsdj/uge.
song.set_note(0, 0, 0, "C-4", instrument=0)
song.set_effect(0, 0, 0, "0481", if_occupied="free_column")
song.transpose(+2, channels=[0], orders=[0])

for diff in original.diff(song):
    print(diff)

# save() writes in the song's native format
song.save("edited.fur")
```

### 3. In-Memory Bytes & Binary Streams

```python
import io
from pulseroll import load_song, load_song_from_bytes

song = load_song("track.fur")
raw = song.to_bytes()

# Load directly from bytes/bytearray/memoryview or any binary stream
from_mem = load_song_from_bytes(raw, filename="track.fur")
from_stream = load_song(io.BytesIO(raw), filename="track.fur")
assert from_mem.diff(from_stream) == []
```

### 4. Compressed Containers & Standalone Instrument Patches

```python
from pulseroll import load_instrument, load_song, probe_instrument

# Transparently load single-module .gz, .bz2, .xz/.lzma, or .zip archives
song = load_song("track.fur.zip")

# Probe, load, edit, save, and attach standalone patches (.fui/.fti/.dmp/.bti/.ins/.a2i/.sbi/.ibk)
info = probe_instrument("lead.fui")
patch = load_instrument("lead.fui")
slot = song.import_instrument(patch)
song.export_instrument(slot).save("exported.fui")
```

### 5. Structured JSON Export, Standard MIDI Export & Inspection CLI

```python
from pulseroll import load_song

song = load_song("track.fur")

# Schema-versioned, lazy-preserving dict / JSON export
json_text = song.to_json(indent=2, include_timing=True, include_note_events=True)

# Pure-Python Standard MIDI File (SMF Type 1) export built on iter_note_events()
song.save_midi("track.mid", max_loops=2)

# Hardware & sound-driver constraint linting (12 built-in profiles + custom targets)
report = song.lint("famitone2")

# Self-contained offline interactive HTML song report (zero external assets)
song.save_html("track_report.html", include_lint="general")
```

```bash
# Zero-dependency read-only CLI (`pulseroll` or `python -m pulseroll`)
pulseroll probe modules/ -r
pulseroll info track.fur --json
pulseroll timing track.fur --discover
pulseroll instruments track.fur --scope reachable
pulseroll tracks track.fur --order 0 --channel 0
pulseroll diff before.fur after.fur
pulseroll lint stage1.ftm --target famitone2
pulseroll html track.fur -o track_report.html
```

## Performance, Memory & Laziness

`pulseroll` is engineered for high-throughput batch scanning and low peak heap usage in pure Python:

- **Bounded progressive probing**: `detect_format()` and `probe_file()` peek `<= 4 KiB` on uncompressed `.fur`/`.dmf` and unrecognized files, stream compressed `.fur`/`.dmf` headers in 64 KiB chunks, and enforce strict 64 MiB read/decompression limits in O(1) RAM on regular files and seekable streams.
- **Lazy sparse patterns & assets**: Patterns store only non-empty rows (`Track._from_cells()`), and PCM samples / wavetables remain undecoded (`_pending`) until `.data`, `.to_floats()`, or `.to_numpy()` is accessed — untouched modules round-trip raw binary payloads directly.
- **Slotted models & fast copies**: Core cells, effects, tracks, order matrices, and views use `__slots__` with dedicated `__copy__` / `__deepcopy__` fast paths and sparse `diff()` traversal.
- **Reproducible benchmarks**: Run `python benchmarks/micro.py` to measure median/p95 latency, `tracemalloc` peak KiB, and deterministic SHA-256 output digests across all 13 formats and 16 core operations (see [benchmarks/README.md](https://github.com/erodola/pulseroll/blob/main/benchmarks/README.md)).

## Verification & Compatibility

`pulseroll` is implemented independently from binary and plain-text format specifications. Round-trip fidelity, structural diff invariance, edited round-trips, and 100% byte-for-byte save stability are continuously verified across real-world wild modules spanning all 13 supported formats (`tests/test_local_corpus.py`), alongside synthetic fuzzing, truncation, and red-team resource-amplification regression suites. Where external command-line players or validators are available, serialized output (both untouched and edited) and playback durations are additionally cross-checked as black-box interoperability oracles (including Furnace CLI, `hvl2wav`, `liblsdj`, Reality's validator/player, AdPlug, and `mido` SMF validation).

## API Stability

Starting with `v1.0.0`, `pulseroll` follows [Semantic Versioning](https://semver.org/): all symbols in `pulseroll.__all__`, each format subpackage's `__all__`, documented `Song` / dataclass / view attributes and methods, and the `PulserollError` exception hierarchy are covered by the `v1.x` compatibility contract. `_`-prefixed modules and attributes are internal. See the [API Stability & Versioning Policy](https://erodola.github.io/pulseroll/api/index.html#api-stability-versioning-policy) for details.

## Development

```bash
git clone https://github.com/erodola/pulseroll.git
cd pulseroll
uv venv
uv pip install -e .
```

Run tests, linter, type checker, distribution checks, and documentation build:

```bash
uv run --with pytest python -m pytest -q tests
uvx ruff check src tests benchmarks
uv run --with mypy==2.4.1 mypy --strict src/pulseroll
uv run --with mypy==2.4.1 mypy --strict tests/typing_smoke.py
uv run --with build --with twine python -m build
uv run --with twine python -m twine check --strict dist/*
python3 .github/scripts/check_dist.py dist --typecheck
uv run --python 3.12 --with-requirements docs/requirements.txt sphinx-build -W --keep-going -b html docs docs/_build/html
```

To run the optional external ground-truth oracle test tier (`Furnace CLI`, `hvl2wav`, `liblsdj`, and `mido` SMF validation; tests auto-skip when tools are absent):

```bash
FURNACE=/path/to/furnace HVL2WAV=/path/to/hvl2wav LIBLSDJ=/path/to/liblsdj.dylib uv run --with pytest --with mido python -m pytest -m oracle -v tests
```

## License

MIT License. See [LICENSE](https://github.com/erodola/pulseroll/blob/main/LICENSE).
