# Changelog

All notable changes to `pulseroll` are documented in this file.

## [Unreleased]

### Added
- AHX (`.ahx`) and HivelyTracker (`.hvl`) full read, edit, timing, probe, and write support (`AHXSong`, `HVLSong`, `AHXInstrument`, `PListEntry`, shared track pool, per-order transposes, multi-subsong start positions, 50 Hz × speed multiplier timing, BCD `Bxx`/`Dxx`, and `hvl2wav` oracle verification).
- FamiTracker / 0CC-FamiTracker / Dn-FamiTracker (`.ftm`, `.0cc`, `.dnm`) full read, edit, timing, probe, and write support (`FTMSong`, `FTMSubsong`, chip-native `FTMInstrument` for 2A03/VRC6/VRC7/FDS/N163/S5B, `FTMSequence`, lazy `FTMDPCMSample`, `GROOVES`, `BOOKMARKS`, `PARAMS_EXTRA`, and unknown block pass-through).
- Furnace (`.fur`) full read, edit, timing, probe, and write support (`FurnaceSong`, `FurnaceSubsong`, `FurnaceChip`, `FurnaceInstrument` with typed feature blocks and lossless `RawFeatureBlock` pass-through, lazy `FurnaceWavetable` / `FurnaceSample`, `INFO`/`INF2`, `SONG`/`SNG2`, `PATR`/`PATN`, `INST`/`INS2`, `SMPL`/`SMP2`, `WAVE`, `GROV`, `FLAG`, `CFLG`, `CMNT`, `ADI2`).
- Fuzz/truncation test suite (`tests/test_fuzz_truncation.py`), opt-in local corpus verification (`tests/test_local_corpus.py`), and corpus scan benchmark (`benchmarks/scan.py`).
- Structural diff engine (`Song.diff()`), two-stage format detection & probing (`probe_file`, `probe_bytes`, `detect_format`, `detect_format_from_bytes`), automatic loader (`load_song`, `load_song_from_bytes`), and lazy `_pending` `SampleBuffer` / `Wavetable` PCM helpers with optional NumPy bridge (`pcm.py`).
- Frame/tick/groove-driven playback timing engine (`timing.py`, `Song.iter_playback_rows()`, `Song.get_duration()`).
- Core chip-tracker data model (`Effect`, `__slots__` `Cell`, lazy sparse `Track._from_cells()`, `OrderMatrix` with optional per-entry transposes, `Subsong`, `Song` ABC with uniform `(order_idx, row, channel)` addressing and variable 1–8 effect columns, frozen `__slots__` views).
- Public error hierarchy (`PulserollError`, `FormatError`, `TruncatedDataError`, `UnsupportedFormatError`).
- Unified path, binary stream, and in-memory bytes I/O layer (`_io.py`) with `filename` hint precedence, seekable stream restoration, and partial-write handling.
- Bounds-checked `BinaryReader` / `BinaryWriter`, guarded zlib decompression & bounded prefix peeking, RLE/OOM guards, `RawBlock` pass-through integrity cache (`_binary.py`), and `bool`-rejecting validators with single-warning text encoding (`_validation.py`).
- Initial repository scaffolding, packaging metadata (`pyproject.toml`, `py.typed`), CI/Lint/Docs GitHub Actions workflows, wheel/sdist verification script, and Sphinx documentation skeleton.
