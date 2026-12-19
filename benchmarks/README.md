# Benchmarks

`pulseroll` ships two stdlib-only benchmark scripts under `benchmarks/`:

## 1. Reproducible Micro-Benchmark Suite (`benchmarks/micro.py`)

Benchmarks every core operation (`probe_path`, `probe_stream`, `load`, `save_untouched`, `save_edited`, `copy`, `diff_same`, `diff_edit`, `iter_cells`, `iter_effects`, `decode_effect`, `to_ascii`, `duration`, `get_loop_info`, `iter_note_events`, `bulk_edit`, `to_dict`, `to_midi`, `lint`, `to_html`) across all 14 supported formats (`fur`, `ftm`, `ahx`, `hvl`, `dmf`, `vt2`, `sng`, `btm`, `rad`, `a2m`, `lsdj`, `uge`, `arkos`, `sf2`) using deterministic synthetic stress modules.

Each case records median and p95 latency (`time.perf_counter`), peak Python heap allocation (`tracemalloc`), and a deterministic SHA-256 output digest so optimizations can be verified for exact behavioral equivalence.

```bash
# Run the full suite across all 14 formats
python benchmarks/micro.py

# Filter by format and/or operation
python benchmarks/micro.py --format fur,lsdj,arkos --op probe_path,load,to_midi,lint,to_html

# Save a baseline before an optimization PR and compare after
python benchmarks/micro.py --json /tmp/baseline.json
python benchmarks/micro.py --compare /tmp/baseline.json
```

`--compare` exits non-zero if any output digest changes unless `--allow-digest-diff` is passed.

## 2. Real-World Corpus Scanner (`benchmarks/scan.py`)

Measures median load time, duration simulation, and used-instrument scanning over a local directory of tracker modules:

```bash
python benchmarks/scan.py /path/to/corpus --limit 200
python benchmarks/scan.py /path/to/corpus --profile fur
```
