# pulseroll

[![CI](https://github.com/erodola/pulseroll/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/erodola/pulseroll/actions/workflows/ci.yml?query=branch%3Amain)
[![Ruff](https://github.com/erodola/pulseroll/actions/workflows/lint.yml/badge.svg?branch=main)](https://github.com/erodola/pulseroll/actions/workflows/lint.yml?query=branch%3Amain)
[![Docs](https://github.com/erodola/pulseroll/actions/workflows/docs.yml/badge.svg?branch=main&event=push)](https://erodola.github.io/pulseroll/)
[![Release](https://img.shields.io/github/v/release/erodola/pulseroll?sort=semver)](https://github.com/erodola/pulseroll/releases/latest)
[![Python versions](https://img.shields.io/pypi/pyversions/pulseroll)](https://pypi.org/project/pulseroll/)
[![License](https://img.shields.io/pypi/l/pulseroll)](https://pypi.org/project/pulseroll/)
[![Last Commit](https://img.shields.io/github/last-commit/erodola/pulseroll)](https://github.com/erodola/pulseroll/commits/main)
[![Formats](https://img.shields.io/badge/formats-10-4c8bf5)](https://github.com/erodola/pulseroll/blob/main/docs/formats.md)

**pulseroll** is a zero-dependency Python (`>=3.10`) reference library for reading, inspecting, editing, timing, and writing structured chip-synth and hardware-register tracker modules.

Built in the same direct, format-faithful spirit as [nodmod](https://github.com/erodola/nodmod) (its sister library for sample-based tracker formats), `pulseroll` models chip-tracker structures natively:

- **Per-channel order matrices** (`orders[order_idx][channel] -> track_idx`), with optional per-entry transposes for AHX and HivelyTracker.
- **One uniform coordinate order** `(order_idx, row, channel)` across every reader and writer.
- **Variable multi-effect columns** (1–8 per cell) and **multi-subsong containers** from day one.
- **Frame/tick/groove-driven playback timing** (NTSC/PAL/custom tick rates, groove tables, virtual tempo, jumps, breaks, halts, and loops).
- **Honest format-native synthesis structs** (Furnace chip feature blocks, FamiTracker chip instruments & macro sequences, DefleMask FM/STD/C64/GB instruments, Vortex Tracker II AY samples & ornaments, GoatTracker 2 SID instruments & wave/pulse/filter/speed tables, BambooTracker YM2608 OPNA FM/SSG/ADPCM/Drumkit instruments & shared property tables, Reality AdLib Tracker OPL2/OPL3/MIDI instruments & riffs, AdLib Tracker II OPL2/OPL3 4-op instruments & FM/arpeggio/vibrato macro tables, AHX/HVL PList synth scripts) with lossless raw-block pass-through.
- **Pure Python standard library** (zero mandatory runtime dependencies; optional NumPy bridge) with PEP 561 `py.typed` typing annotations.

Compiled CPU-emulated music rips (`.nsf`, `.sid`, `.spc`, `.gbs`, `.sap`, `.hes`, `.kss`) and raw timestamped register-write logs (`.vgm`, `.ym`, `.dro`, `.imf`) are explicitly out of scope.

**Documentation:** <https://erodola.github.io/pulseroll/>

## Supported Formats

| Format | Class | Extensions | Channels | FX Columns | Subsongs |
|---|---|---|---|---|---|
| **Furnace** | `FurnaceSong` | `.fur` | 50+ chips (dynamic) | 1–8 per channel | Yes |
| **FamiTracker / 0CC / Dn-FamiTracker** | `FTMSong` | `.ftm`, `.0cc`, `.dnm` | 2A03 + VRC6/VRC7/FDS/MMC5/N163/S5B | 1–4 per channel | Yes |
| **AHX** | `AHXSong` | `.ahx` | 4 | 1 | Yes |
| **HivelyTracker** | `HVLSong` | `.hvl` | 4–16 (stereo) | 2 | Yes |
| **DefleMask** | `DMFSong` | `.dmf` | 16 systems (3–17 ch) | 1–4 per channel | No |
| **Vortex Tracker II** | `VT2Song` | `.vt2` | 3 (AY) / 6 (TurboSound) | 1 per channel | No |
| **GoatTracker 2** | `GoatTrackerSong` | `.sng` | 3 (SID) / 6 (Dual SID) | 1 per channel | Yes |
| **BambooTracker** | `BambooTrackerSong` | `.btm` | 16 (Standard) / 19 (FM3 Exp.) | 1–4 per channel | Yes |
| **Reality AdLib Tracker** | `RADSong` | `.rad` | 9 (OPL2/OPL3) | 1 per channel | No |
| **AdLib Tracker II** | `A2MSong` | `.a2m` | 1–20 (OPL2/OPL3, 4-op, perc.) | 2 per channel | No |

## Installation

```bash
pip install pulseroll
```

With optional NumPy support for sample and wavetable arrays:

```bash
pip install 'pulseroll[numpy]'
```

## Quick Start

```python
from pulseroll import load_song

song = load_song("track.fur")          # .fur, .ftm, .0cc, .dnm, .ahx, .hvl, .dmf, .vt2, .sng, .btm, .rad, .a2m
print(song.title, song.get_duration())

# Uniform (order_idx, row, channel) coordinates everywhere:
song.set_note(0, 0, 0, "C-4", instrument=0)
song.set_effect(0, 0, 0, "0481", if_occupied="free_column")
song.save("edited.fur")
```

## Verification & Compatibility

`pulseroll` is implemented independently from binary and plain-text format specifications. Round-trip fidelity, structural diff invariance, and byte-stability are verified against real-world module collections across all 10 supported formats (`tests/test_local_corpus.py`). Where external command-line players or validators are available, serialized output and playback durations are additionally cross-checked as black-box interoperability oracles (including `hvl2wav` for AHX/HivelyTracker, Reality's standalone validator/player for RAD, and AdPlug for RAD and A2M).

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
uv run --with mypy==2.4.1 mypy src/pulseroll
uv run --with mypy==2.4.1 mypy tests/typing_smoke.py
uv run --with build --with twine python -m build
uv run --with twine python -m twine check --strict dist/*
python3 .github/scripts/check_dist.py dist --typecheck
uv run --python 3.12 --with-requirements docs/requirements.txt sphinx-build -W --keep-going -b html docs docs/_build/html
```

## License

MIT License. See [LICENSE](https://github.com/erodola/pulseroll/blob/main/LICENSE).
