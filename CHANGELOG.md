# Changelog

All notable changes to `pulseroll` are documented in this file.

## [Unreleased]

## [0.3.0] - 2026-12-13

First public PyPI release covering milestones `v0.1.0` (core + Furnace), `v0.2.0` (FamiTracker / 0CC / Dn-FamiTracker), and `v0.3.0` (AHX / HivelyTracker).

### Added
- **Core framework (`v0.1.0`)**:
  - Uniform `(order_idx, row, channel)` addressing, variable 1–8 effect columns, multi-subsong containers (`Song`, `Subsong`, `OrderMatrix` with optional per-entry transposes, lazy sparse `Track._from_cells()`, `__slots__` `Cell`, frozen `__slots__` views).
  - Frame/tick/groove-driven playback timing engine (`timing.py`, `Song.iter_playback_rows()`, `Song.get_duration()`, `LoopRules`, `TimingSetup`, `TimingEvent`).
  - Structural diff engine (`Song.diff()`), two-stage format detection & probing (`probe_file`, `probe_bytes`, `detect_format`, `detect_format_from_bytes`), and automatic loader (`load_song`, `load_song_from_bytes`).
  - Lazy `_pending` `SampleBuffer` and `Wavetable` PCM containers with stdlib converters (`as_pcm`, `pcm_to_floats`, `floats_to_pcm`, `decode_dpcm_1bit`, `encode_dpcm_1bit`) and optional lazy-imported NumPy bridge (`to_numpy()`, `from_numpy()`, `pcm_to_numpy()`, `numpy_to_pcm()`).
  - Unified path, binary stream, and in-memory bytes I/O (`_io.py`) with `filename` hint precedence, seekable stream restoration, bounds-checked `BinaryReader`/`BinaryWriter`, guarded zlib decompression, `RawBlock` pass-through integrity cache, and PEP 561 `py.typed` typing annotations.
- **Furnace `.fur` (`v0.1.0`)**:
  - Full read, inspect, edit, timing, probe, and write support (`FurnaceSong`, `FurnaceSubsong`, `FurnaceChip`, `FurnaceInstrument`, `FurnaceWavetable`, `FurnaceSample`).
  - Typed feature dataclasses for major chips (`FM`, `MA`, `O1`–`O4`, `64`, `GB`, `SM`, `LD`, `SN`, `N1`, `FD`, `WS`, `NE`) plus lossless `RawFeatureBlock` and unknown element pass-through; legacy `INFO`/`SONG`/`PATR`/`INST`/`SMPL` (including v<100 `size == 0` blocks) and modern `INF2`/`SNG2`/`PATN`/`INS2`/`SMP2`/`WAVE`/`GROV`/`FLAG`/`CFLG`/`CMNT`/`ADI2` support, `FREQ:` raw frequency notes (v248), and cumulative decoded-payload memory bounds.
- **FamiTracker / 0CC-FamiTracker / Dn-FamiTracker `.ftm`/`.0cc`/`.dnm` (`v0.2.0`)**:
  - Full read, inspect, edit, timing, probe, and write support (`FTMSong`, `FTMSubsong`, chip-native `FTMInstrument` for 2A03/VRC6/VRC7/FDS/MMC5/N163/S5B, `FTMSequence`, lossless lazy `FTMDPCMSample`, `GROOVES`, `BOOKMARKS`, `PARAMS_EXTRA`, and unknown block pass-through).
  - Full `effect_t` (`0..44`) chip-dispatched effect codec, NES noise notation (`0-#..F-#`), 0CC/Dn instrument hold (`FTM_INST_HOLD` / `0x41`), PAL (125 BPM) / NTSC (150 BPM) / custom refresh & `tempo=0` timing, Groove 0 support, and legacy v1–v5 block compatibility.
- **AHX `.ahx` & HivelyTracker `.hvl` (`v0.3.0`)**:
  - Separate `AHXSong` (4 ch, 1 FX col) and `HVLSong` (4–16 ch stereo, 2 FX cols, `mixgain`, `stereo_mode`) sharing a binary codec (`AHXInstrument`, `PListEntry`, shared track pool with immutable empty track 0, per-position signed transposes, multi-subsong start positions, 0-based Python instrument indices).
  - 50 Hz × `speed_multiplier` timing, cross-row BCD `0xx`+`Bxx` and `Dxx`, immediate `F00` halt, and multi-subsong order-end termination cross-checked against `hvl2wav`.
- **Verification, docs & publishing**:
  - Systematic truncation & mutation fuzzing (`tests/test_fuzz_truncation.py`), opt-in real-world corpus verification (`tests/test_local_corpus.py`), scan benchmark (`benchmarks/scan.py`), Sphinx + Furo documentation (`docs/`), and PyPI Trusted Publishing workflow (`.github/workflows/publish.yml`).
