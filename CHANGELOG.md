# Changelog

All notable changes to `pulseroll` are documented in this file.

## [Unreleased]

### Added
- Core chip-tracker data model (`Effect`, `__slots__` `Cell`, lazy sparse `Track._from_cells()`, `OrderMatrix` with optional per-entry transposes, `Subsong`, `Song` ABC with uniform `(order_idx, row, channel)` addressing and variable 1–8 effect columns, frozen `__slots__` views).
- Public error hierarchy (`PulserollError`, `FormatError`, `TruncatedDataError`, `UnsupportedFormatError`).
- Unified path, binary stream, and in-memory bytes I/O layer (`_io.py`) with `filename` hint precedence, seekable stream restoration, and partial-write handling.
- Bounds-checked `BinaryReader` / `BinaryWriter`, guarded zlib decompression & bounded prefix peeking, RLE/OOM guards, `RawBlock` pass-through integrity cache (`_binary.py`), and `bool`-rejecting validators with single-warning text encoding (`_validation.py`).
- Initial repository scaffolding, packaging metadata (`pyproject.toml`, `py.typed`), CI/Lint/Docs GitHub Actions workflows, wheel/sdist verification script, and Sphinx documentation skeleton.
