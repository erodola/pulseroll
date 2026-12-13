# pulseroll

[![CI](https://github.com/erodola/pulseroll/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/erodola/pulseroll/actions/workflows/ci.yml?query=branch%3Amain)
[![Ruff](https://github.com/erodola/pulseroll/actions/workflows/lint.yml/badge.svg?branch=main)](https://github.com/erodola/pulseroll/actions/workflows/lint.yml?query=branch%3Amain)
[![Docs](https://github.com/erodola/pulseroll/actions/workflows/docs.yml/badge.svg?branch=main&event=push)](https://erodola.github.io/pulseroll/)
[![License](https://img.shields.io/github/license/erodola/pulseroll)](https://github.com/erodola/pulseroll/blob/main/LICENSE)

**pulseroll** is a zero-dependency Python (`>=3.10`) reference library for reading, inspecting, editing, timing, and writing structured chip-synth and hardware-register tracker modules.

Built in the same direct, format-faithful spirit as [nodmod](https://github.com/erodola/nodmod) (its sister library for sample-based tracker formats), `pulseroll` models chip-tracker structures natively:

- **Per-channel order matrices** (`orders[order_idx][channel] -> track_idx`), with optional per-entry transposes for formats such as AHX/HivelyTracker.
- **One uniform coordinate order** `(order_idx, row, channel)` across every reader and writer.
- **Variable multi-effect columns** (1–8 per cell) and **multi-subsong containers** from day one.
- **Frame/tick/groove-driven playback timing** (NTSC/PAL/custom tick rates, groove tables, virtual tempo, jumps, breaks, halts, and loops).
- **Honest format-native synthesis structs** (chip feature blocks, macro sequences, wavetables, DPCM/PCM samples, PList scripts) with lossless raw-block pass-through.
- **Pure Python standard library** (zero mandatory runtime dependencies; optional NumPy bridge) with PEP 561 `py.typed` typing annotations.

Compiled CPU-emulated music rips (`.nsf`, `.sid`, `.spc`, `.gbs`, `.sap`, `.hes`, `.kss`) and raw timestamped register-write logs (`.vgm`, `.ym`, `.dro`, `.imf`) are explicitly out of scope.

**Documentation:** <https://erodola.github.io/pulseroll/>

## Format Roadmap

- **v0.1.0:** Phase 0 core framework + **Furnace** (`.fur`)
- **v0.2.0:** **FamiTracker / 0CC-FamiTracker / Dn-FamiTracker** (`.ftm`, `.0cc`, `.dnm`)
- **v0.3.0:** **AHX / HivelyTracker** (`.ahx`, `.hvl`)
- **Phase 2:** DefleMask (`.dmf`), Vortex Tracker II (`.vt2`), GoatTracker (`.sng`), BambooTracker (`.btm`), AdLib Tracker II / RAD (`.a2m`, `.rad`)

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

MIT License. See [LICENSE](LICENSE).
