# Supported Formats

`pulseroll` targets **structured chip-synth and hardware-register tracker song files**. Compiled CPU-emulated music rips (`.nsf`, `.sid`, `.spc`, `.gbs`, `.sap`, `.hes`, `.kss`) and raw timestamped register-write logs (`.vgm`, `.ym`, `.dro`, `.imf`) are explicitly out of scope.

## Formats

| Format | Class | Extensions | Channels | FX Columns | Subsongs | Status |
|---|---|---|---|---|---|---|
| Furnace | `FurnaceSong` | `.fur` | 50+ chips (dynamic) | 1–8 per channel | Yes | Supported (`v0.1.0`) |
| FamiTracker / 0CC / Dn-FamiTracker | `FTMSong` | `.ftm`, `.0cc`, `.dnm` | 2A03 + 6 expansion chips | 1–4 per channel | Yes | Supported (`v0.2.0`) |
| AHX / HivelyTracker | `AHXSong`, `HVLSong` | `.ahx`, `.hvl` | 4 (AHX) / 4–16 (HVL) | 1 (AHX) / 2 (HVL) | Yes | Planned (`v0.3.0`) |

### Furnace (`.fur`)
- Supports both zlib-compressed and uncompressed containers, legacy `INFO` (`<240`, `SONG`, `PATR`, `INST`, `SMPL`) and modern `INF2` (`>=240`, `SNG2`, `PATN`, `INS2`, `SMP2`, `WAVE`, `GROV`, `FLAG`, `CFLG`, `CMNT`, `ADI2`).
- Typed feature dataclasses for `FM` (OPN2/OPM/OPL/OPLL/OPZ), `MA`/`O1`–`O4` macros, `64` (C64/SID), `GB` (Game Boy), `SM` (Amiga/sample map), `LD` (OPL drums), `SN` (SNES), `N1` (Namco 163), `FD` (FDS/Virtual Boy), `WS` (wavetable synth), and `NE` (NES DPCM map), plus lossless `RawFeatureBlock` pass-through for all other chip features.
- Lazy sparse `Track._from_cells()` patterns and lazy `_pending` sample/wavetable decoding.
