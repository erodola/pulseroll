# pulseroll

**pulseroll** is a zero-dependency Python (`>=3.10`) reference library for reading, inspecting, editing, timing, diffing, and writing structured chip-synth and hardware-register tracker modules across **14 formats** (`.fur`, `.ftm`/`.0cc`/`.dnm`, `.ahx`, `.hvl`, `.dmf`, `.vt2`, `.sng`, `.btm`, `.rad`, `.a2m`, `.lsdsng`/`.sav`, `.uge`, `.aks`, `.sf2`).

It models chip-tracker structures natively — per-channel order matrices, lazy sparse tracks, variable multi-effect columns, multi-subsong containers, frame/tick/groove playback timing, and format-native synthesis structs — with zero mandatory dependencies outside the Python standard library (NumPy is optional) and PEP 561 `py.typed` typing annotations.

- [Usage guide](usage.md): probing, loading, inspection, ASCII dumps, uniform editing, per-format quick reference, lazy PCM, diffing, hardware/driver linting, and interactive HTML reports.
- [Supported formats](formats.md): format scope, 14-format summary table, and specification notes.
- [Timing model](timing.md): frame-clock, groove, polyrhythmic tempo, and playback simulation rules.
- [Security & resource limits](security.md): threat model, input/decompression caps, ZIP pre-index validation, and HTML report isolation.
- [API reference](api/index.rst): all public exports, format subpackages, and the `v1.x` SemVer stability policy.

The source code and issue tracker live on [GitHub](https://github.com/erodola/pulseroll), and release history is tracked in the [changelog](https://github.com/erodola/pulseroll/blob/main/CHANGELOG.md).

```{toctree}
:hidden:
:maxdepth: 2

usage
formats
timing
security
api/index
```
