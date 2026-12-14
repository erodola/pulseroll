# Usage Guide

`pulseroll` provides format-faithful, zero-dependency Python primitives for inspecting, editing, timing, diffing, and saving chip-tracker modules.

## Probing and Loading

```python
from pulseroll import detect_format, load_song, load_song_from_bytes, probe_file

# Lightweight two-stage format detection & probing (no full parse)
fmt = detect_format("demo.fur")          # "fur"
info = probe_file("demo.fur")            # ProbeResult(supported=True, ...)

# Load from path, PathLike, or binary stream (seekable or non-seekable)
song = load_song("demo.fur")

# Load from in-memory bytes (filename hint wins over stream.name)
raw = song.to_bytes()
song2 = load_song_from_bytes(raw, filename="demo.fur")
```

## Uniform Coordinates & Editing

Every cell accessor uses the same `(order_idx, row, channel)` coordinate order, 0-based instrument indices (`None` = empty), and variable per-channel effect columns:

```python
from pulseroll import FurnaceSong

song = FurnaceSong(n_rows=64, title="Example", author="Composer")
song.subsong.effect_columns[0] = 2
song.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="0481")
song.set_effect(0, 0, 0, "0A0F", column=1)

# Inspect read-only views
view = song.view()
cell = song.get_cell(0, 0, 0)
print(cell.note, cell.instrument, cell.effects)

# Transpose pitch notes atomically across a channel/order slice
song.transpose(+2, channels=[0])

# Clean up unreferenced tracks or instruments
song.remove_unused_tracks()
song.remove_unused_instruments()
```

## Multi-Subsong & Shared Track Pools

- **Per-channel track banks** (Furnace, FamiTracker, DefleMask, Vortex Tracker II, BambooTracker, Reality AdLib Tracker, AdLib Tracker II): Each channel maintains its own `dict[int, Track]` indexed by `orders[order_idx, channel]`.
- **Shared track pools** (AHX, HivelyTracker, GoatTracker 2): All channels and subsongs share a global track pool (`song.track_pool` in AHX/HVL with immutable empty track `0`; shared pattern pool in `GoatTrackerSong` paired with native per-channel `GoatOrderList` repeats and sticky transposes).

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

Samples (`SampleBuffer`, `FurnaceSample`, `FTMDPCMSample`, `DMFSample`, `BTMADPCMSample`) and wavetables (`Wavetable`, `FurnaceWavetable`, `DMFWavetable`) remain undecoded until `.data`, `.to_floats()`, or `.to_numpy()` is accessed. Unedited binary payloads pass through losslessly on `to_bytes()` and `diff()`.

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
other = song.copy()
other.set_note(0, 4, 0, "E-4")

for diff in song.diff(other):
    print(diff)

# Save to file path, stream, or bytes
song.save("output.fur")
payload = song.to_bytes()
```
