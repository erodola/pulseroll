# pulseroll

**pulseroll** is a zero-dependency Python library (`>=3.10`) for reading, inspecting, editing, timing, and writing structured chip-synth and hardware-register tracker modules.

It models chip-tracker structures directly — per-channel order matrices, single-channel sparse tracks, variable multi-effect columns, multi-subsong containers, frame/tick/groove playback timing, and format-native synthesis structs — with no mandatory dependencies outside the Python standard library (NumPy is optional).

- [Usage guide](usage.md): coordinates, in-memory I/O, and core editing model.
- [Supported formats](formats.md): format scope, roadmap, and specification notes.
- [Timing model](timing.md): frame-clock, groove, and playback simulation rules.
- [API reference](api/index.rst): public classes and functions.

The source code and issue tracker live on [GitHub](https://github.com/erodola/pulseroll), and release history is tracked in the [changelog](https://github.com/erodola/pulseroll/blob/main/CHANGELOG.md).

```{toctree}
:hidden:
:maxdepth: 2

usage
formats
timing
api/index
```
