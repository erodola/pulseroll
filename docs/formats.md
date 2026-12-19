# Supported Formats

`pulseroll` targets **structured chip-synth and hardware-register tracker song files**. Compiled CPU-emulated music rips (`.nsf`, `.sid`, `.spc`, `.gbs`, `.sap`, `.hes`, `.kss`) and raw timestamped register-write logs (`.vgm`, `.ym`, `.dro`, `.imf`) are explicitly out of scope.

## Formats

| Format | Class | Extensions | Channels | FX Columns | Subsongs | Status |
|---|---|---|---|---|---|---|
| Furnace | `FurnaceSong` | `.fur` | 50+ chips (dynamic) | 1–8 per channel | Yes | Supported (`v0.1.0`) |
| FamiTracker / 0CC / Dn-FamiTracker | `FTMSong` | `.ftm`, `.0cc`, `.dnm` | 2A03 + 6 expansion chips | 1–4 per channel | Yes | Supported (`v0.2.0`) |
| AHX / HivelyTracker | `AHXSong`, `HVLSong` | `.ahx`, `.hvl` | 4 (AHX) / 4–16 (HVL) | 1 (AHX) / 2 (HVL) | Yes | Supported (`v0.3.0`) |
| DefleMask | `DMFSong` | `.dmf` | 16 systems (3–17 ch) | 1–4 per channel | No | Supported (`v0.4.0`) |
| Vortex Tracker II | `VT2Song` | `.vt2` | 3 (AY) / 6 (TurboSound) | 1 per channel | No | Supported (`v0.5.0`) |
| GoatTracker 2 | `GoatTrackerSong` | `.sng` | 3 (SID) / 6 (Dual SID) | 1 per channel | Yes | Supported (`v0.6.0`) |
| BambooTracker | `BambooTrackerSong` | `.btm` | 16 (Standard) / 19 (FM3 Exp.) | 1–4 per channel | Yes | Supported (`v0.7.0`) |
| Reality AdLib Tracker | `RADSong` | `.rad` | 9 (OPL2/OPL3) | 1 per channel | No | Supported (`v0.8.0`) |
| AdLib Tracker II | `A2MSong` | `.a2m` | 1–20 (OPL2/OPL3, 4-op, perc.) | 2 per channel | No | Supported (`v0.9.0`) |
| Little Sound DJ | `LSDJSong` | `.lsdsng`, `.sav` | 4 (Game Boy DMG) | 1 per channel | Yes (`.sav` banks) | Supported (`v1.4.0`) |
| hUGETracker | `UGESong` | `.uge` | 4 (Game Boy DMG) | 1 per channel | No | Supported (`v1.5.0`) |
| Arkos Tracker 2/3 | `ArkosSong` | `.aks` | 3×N (Multi-PSG AY/YM) | 1–4 per channel | Yes | Supported (`v1.5.0`) |
| SID Factory II | `SF2Song` | `.sf2` | 3 (SID) / 6–12 (Multi-SID) | 1–2 per channel (`Cxx`, `L00`) | Yes | Supported (`v1.8.0`) |

### FamiTracker / 0CC / Dn-FamiTracker (`.ftm`, `.0cc`, `.dnm`)
- Supports versioned FTM, 0CC-FamiTracker, and Dn-FamiTracker blocks (`PARAMS` v1–v9, `INFO`, `HEADER` v1–v4, `INSTRUMENTS` v1–v6, `SEQUENCES` v1–v6 + `VRC6`/`N163`/`S5B`, `FRAMES` v1–v3, lazy sparse `PATTERNS` v1–v6, lazy `DPCM SAMPLES`, `COMMENTS`, `GROOVES`, `BOOKMARKS`, `PARAMS_EXTRA`, `TUNING`, `PARAMS_EMU`) plus raw pass-through of unknown blocks.
- Honest chip-native `FTMInstrument` definitions for 2A03, VRC6, VRC7, FDS, N163, and S5B.

### AHX / HivelyTracker (`.ahx`, `.hvl`)
- Separate `AHXSong` (4 channels, 1 FX column) and `HVLSong` (4–16 channels, 2 FX columns, stereo panning, mixgain) classes sharing the binary codec.
- First-class shared track pool (`track_pool`), per-order-entry signed semitone transposes (`orders.get_transpose()`), multi-subsong start positions, 50 Hz × speed multiplier timing, BCD `Bxx`/`Dxx` commands, and native `AHXInstrument` / `PListEntry` synth scripts.

### DefleMask (`.dmf`)
- Supports zlib-compressed and uncompressed `.dmf` modules across format versions 9–27 (`0x09`–`0x1B`), writing canonical `v24` (auto-upgrading to `v25`/`v26`/`v27` for v25+ systems or pattern names, 6-bit NES+FDS wavetables, or v27 sample cut points).
- Covers all 16 DefleMask sound systems (Genesis, Genesis Ext. Ch3, SMS, SMS+OPLL, Game Boy, PC Engine, NES, NES+VRC7, NES+FDS, C64 SID 8580/6581, Arcade YM2151+SegaPCM, Neo Geo / Ext. Ch2, MSX2 AY+SCC, plus read-only legacy YMU759).
- Honest format-native `DMFInstrument` structs (`DMFFMParams`/`DMFFMOperator`, `DMFMacro`, `DMFC64Params`, `DMFGBParams`), lazy `DMFWavetable` and 8-bit/16-bit `DMFSample` decoding with raw wire pass-through, and frame/time-base playback timing (`09xx`, `0Fxx`, `0Bxx`, `0Dxx`).

### Vortex Tracker II (`.vt2`)
- Plain-text INI-style AY-3-8910 / YM2149 tracker format supporting CRLF/LF line endings, UTF-8 and Windows-1251 (`cp1251`) Cyrillic text, `Noise=HEX` and `Noise=DEC`, 48-char envelope-as-note syntax, `[Info]...[/Info]` blocks, `Colors=`, unknown `[Module]` keys, variable per-pattern row lengths (`1..256`), and TurboSound dual-chip (`second_chip`) modules.
- Format-native `VT2Sample` (`VT2SampleLine` tone/noise/envelope flags, shifts, accumulation, volume slides, loop point) and `VT2Ornament` semitone arpeggio sequences normalized to canonical 31-sample / 15-ornament banks for VT2 and Arkos Tracker 3 compatibility, plus row-level AY hardware envelope/noise and per-channel envelope/ornament helpers.

### GoatTracker 2 (`.sng`)
- Binary Commodore 64 SID format supporting GoatTracker 2 versions `GTS2`–`GTS5` (both 3-channel mono SID and 6-channel stereo dual-SID modules, canonical `GTS5` serialization), while rejecting GoatTracker 1.x (`GTS!`) and GoatTracker Ultra extended chunks cleanly with `UnsupportedFormatError`.
- Multi-subsong subtunes (up to 32), native per-channel `GoatOrderList` / `GoatOrderStep` sequences preserving pattern repeats (`1..17`, where `0xD0`/`R0` plays 17 times), sticky semitone transposes (`-16..+14`), and loop/halt markers alongside projected `OrderMatrix` access, variable-length shared-pool patterns (`1..128` rows, up to 208 patterns), 63 `GoatInstrument` definitions, and the four global 255-entry two-column synthesis tables (`wave_table`, `pulse_table`, `filter_table`, `speed_table`).

### BambooTracker (`.btm`)
- Binary NEC PC-98 YM2608 (OPNA) tracker format supporting module versions `1.0.0`–`1.6.1` with automatic legacy migration (15-channel pre-v1.3 ADPCM synthesis, pre-v1.3.1 SSG noise pitch inversion, legacy instrument and sequence layouts) and canonical `v1.6.1` serialization, plus lossless pass-through of unknown 8-byte-tagged sections (`BTMRawSection`).
- Supports multi-subsong modules mixing Standard 16-channel (6 FM + 3 SSG + 6 Rhythm + 1 ADPCM) and FM3-expanded 19-channel layouts, 1–4 effect columns per channel, groove tables, custom mixer dB levels, invisible channels, bookmarks, key signatures, shared `INSTPROP` tables (`BTMFMEnvelope`, `BTMFMLFO`, `BTMSequence`), all four instrument types (FM, SSG, ADPCM, ADPCM Drumkit), and lazy YM2608 4-bit Delta-T ADPCM sample decoding (`BTMADPCMSample`).

### Reality AdLib Tracker (`.rad`)
- Binary DOS OPL2/OPL3 tracker format supporting both classic v1.0 (`0x10`, including 18.2 Hz slow-timer mode and RLE-compressed descriptions) and modern v2.1 (`0x21`, adding OPL3 4-operator/stereo instruments, MIDI instruments, instrument riffs, global 10×9 channel riffs, custom 46–300 BPM, and up to 100 patterns / 127 instruments) with canonical v2.1 serialization.
- Format-native `RADInstrument` (`RADOPLOperator` register blocks, panning, feedback, detune, riff speed, MIDI payload, attached `RADRiff`), lossless order-list jump markers (`order_jumps`), v2.1 retrigger-last-instrument note flags (`retrigger_cells`), and decimal RAD effect decoding (`1`/`2`/`3`/`5`/`A`/`C`/`D`/`F`/`I`/`M`/`R`/`T`/`U`/`V`).

### AdLib Tracker II (`.a2m`)
- Binary DOS OPL2/OPL3 tracker format supporting all 14 historical format revisions (`v1`–`v14`) with pure-Python, strictly bounded decompression codecs (Sixpack `v1`/`v5`, LZW `v2`/`v6`, LZSS `v3`/`v7`, uncompressed `v4`/`v8`, aPLib v0.26b `v9`–`v11`, and LZH `v12`–`v14`), verified/recomputed header CRC32 checksums, automatic legacy effect migration (`v1`–`v4` and `v5`–`v8`), and canonical `v14` LZH serialization.
- Supports 1–20 OPL2/OPL3 channels (including 4-op paired channels via `flag_4op` and 5-voice percussion mode), 1–256 rows per pattern, dual effect columns per cell, fixed-note flags (`fixed_note_cells`), order-list jump markers (`order_jumps`), 255 `A2MInstrument` definitions (`A2MFMOPLData`, `A2MFMRegTable`, `A2MFMRegEntry`, `disabled_fmreg_cols`), and shared 255-slot `A2MArpeggioTable` / `A2MVibratoTable` macro tables.

### Little Sound DJ (`.lsdsng`, `.sav`)
- Binary Nintendo Game Boy DMG tracker format supporting both single compressed `.lsdsng` project files and full 128 KiB `.sav` SRAM flashcart banks (active uncompressed working memory as `subsongs[0]` plus up to 32 archived compressed projects as `subsongs[1:]`) across LSDJ format versions `v0`–`v22+` (including v4 vibrato/PLV, v5 synth resonance, v6–v10/v16 wave params, v8+ `B` command shift, and v11+ ADSR envelopes).
- Preserves LSDJ's native Song (256 × 4) → Chain (`LSDJChain`, 128 × 16 phrase+transpose) → Phrase (255 × 16 shared pool) hierarchy alongside projected `OrderMatrix` access, 64 format-native `LSDJInstrument` definitions (Pulse, Wave, Kit, Noise), 16 `LSDJSynth` softsynths, 256 lazy 4-bit `LSDJWave` wavetables, 32 16-step `LSDJTable` macro tables, 32 16-step grooves, SRAM `bank_info()` diagnostics (191-block capacity), `.sav` project extraction/insertion (`get_project()`, `import_project()`, `remove_project()`, `to_lsdsng_bytes()`, `to_sav_bytes()`), and portable standalone instrument/table/wavetable patch export/import.

### hUGETracker (`.uge`)
- Binary Game Boy DMG / GB Studio tracker format supporting all historical revisions `v0`–`v6` with automatic legacy migration (v1–v5 wave/noise instrument formats, v3–v5 6-byte noise macros to v6 subpatterns, v0–v2 16-byte packed wavetables, v0–v1 missing routines) and canonical `v6` serialization with byte-exact round-trips.
- Preserves the 4 DMG channels (`Duty 1`, `Duty 2`, `Wave`, `Noise`), 3 × 15 channel-typed `UGEInstrument` banks with v6 64-row `UGESubpatternRow` tables, 16 × 32-nibble 4-bit `UGEWave` wavetables, 16 custom assembly/GBDK routine strings, VBlank (`59.73 Hz`) and hardware timer-divider tempo (`4096 / ((0xFF - divider) + 1) Hz`), per-channel `OrderMatrix` with 64-row patterns, and Game Boy effects `0xy`–`Fxy` (`Bxx`, `Dxx`, `Fxx`, `7xx`, `Exx`, `3xx`, `Cxx`).

### Arkos Tracker 2/3 (`.aks`)
- Multi-PSG (AY-3-8912 / YM2149F) XML tracker format supporting both Arkos Tracker 2 legacy (`formatVersion 1.x`, `<aks:song>`) and Arkos Tracker 3 modern (`formatVersion 3.0`, `<song>`) schemas in either plain UTF-8 XML or ZIP-compressed `.aks` containers, writing canonical AT3 `3.0` XML (or deterministic ZIP when `compressed=True`) with strict DTD/ENTITY anti-XXE rejection.
- Supports multi-subsong modules, arbitrary multi-PSG configurations (`3 * N` channels with per-PSG clock/reference/mixing settings), variable per-position heights (`1..256`), per-channel linker transpositions (`OrderMatrix.get_transpose()`), sparse `speed_tracks` and `event_tracks` (with canonical AT3 default `digidrum_note == 72`), PSG and base64 8-bit PCM digi `ArkosInstrument` definitions, `ArkosArpeggio` and `ArkosPitchTable` expressions, and lossless 12-bit encoding of all 17 Arkos effects via 2-character codes (`<letter><hi_nibble>` + `param`).

### SID Factory II (`.sf2`)
- Binary Commodore 64 PRG container format (`0x1337` magic word at PRG load address, cleanly disambiguated from SoundFont 2 `RIFF`/`sfbk` `.sf2` containers) supporting standard and multi-SID SF2 drivers (Drivers 11–16, including 1SID/2SID/3SID/4SID layouts).
- Preserves the embedded 6502 C64 player driver binary, self-describing driver header blocks (`SF2DriverDescriptor`, `SF2DriverCommon`, `SF2TableDefinition`, `SF2MusicData`), C64 IRQ stub, and auxiliary editor metadata (`SF2AuxiliaryData`: hardware preferences, song names, table text descriptions, play markers, editing preferences) untouched on save.
- Exposes per-channel variable-length `SF2OrderList` / `SF2OrderStep` sequences with signed semitone transpositions (`-32..+93`) and loop (`0xFF`) / stop (`0xFE`) markers, packed shared-pool sequences (`Cxx` command calls, `L00` tie/legato notes, `"off"`, `"keyon"`), driver-defined 2D `SF2Table` views (Instruments, Commands, Wave, Pulse, Filter, HR, Arp, Tempo, Init), PAL/NTSC + multispeed timing driven by the `Tempo` table (`(val & 0x7F) + 1` frames per row + Driver 11.02+ `Td` tempo programs), and full parity across `to_midi()`, `to_html()`, `lint_song(target=["sf2_standard", "sid_hardware"])`, `optimize_song()`, `split_stems()`, and `concatenate_songs()`.

### Furnace (`.fur`)
- Supports both zlib-compressed and uncompressed containers, legacy `INFO` (`<240`, `SONG`, `PATR`, `INST`, `SMPL`, preserving `time_base` and unfolded `raw_tick_hz` across round-trips) and modern `INF2` (`>=240`, `SNG2`, `PATN`, `INS2`, `SMP2`, `WAVE`, `GROV`, `FLAG`, `CFLG`, `CMNT`, `ADI2`).
- Typed feature dataclasses for `FM` (OPN2/OPM/OPL/OPLL/OPZ), `MA`/`O1`–`O4` macros, `64` (C64/SID), `GB` (Game Boy), `SM` (Amiga/sample map), `LD` (OPL drums), `SN` (SNES), `N1` (Namco 163), `FD` (FDS/Virtual Boy), `WS` (wavetable synth), and `NE` (NES DPCM map), plus lossless `RawFeatureBlock` pass-through for all other chip features.
- Lazy sparse `Track._from_cells()` patterns and lazy `_pending` sample/wavetable decoding.

## Compressed Single-Module Containers

All 14 module formats can be probed and loaded transparently when wrapped in `.gz`, `.bz2`,
`.xz`, `.lzma`, or single-module `.zip` containers (skipping non-module metadata files such
as `.txt`, `.nfo`, `file_id.diz`, and `__MACOSX`, rejecting multi-module `.zip` archives with
`UnsupportedFormatError`, and enforcing bounded `max_decompressed_bytes` decompression limits).

## Standalone Instrument & Patch Formats

| Extension | Format | Class | Song Integration |
|---|---|---|---|
| `.fui` | Furnace (`FINS` modern & `-Furnace instr.-` legacy, raw or zlib-compressed) | `FurnaceInstrument` | `FurnaceSong.export_instrument()` / `import_instrument()` (instrument record only; song wavetable/sample pools are not remapped) |
| `.fti` | FamiTracker / 0CC / Dn-FTM (`FTI` v2.0–v2.5; 2A03, VRC6, VRC7, FDS, N163, S5B) | `FTMInstrument` | `FTMSong.export_instrument()` / `import_instrument()` |
| `.dmp` | DefleMask preset (v1–v11; FM, STD, C64, Game Boy; no wire name field) | `DMFInstrument` | `DMFSong.export_instrument()` / `import_instrument()` |
| `.bti` | BambooTracker (`BambooTrackerIst`; FM, SSG, ADPCM, Drumkit) | `BTMInstrument` | `BambooTrackerSong.export_instrument()` / `import_instrument()` |
| `.ins` | GoatTracker 2 (`GTI5`, legacy `GTI4`/`GTI3`/`GTI2`/`GTI!`) | `GoatInstrument` | `GoatTrackerSong.export_instrument()` / `import_instrument()` |
| `.a2i` | AdLib Tracker II (`_A2ins_` v1–v10; 2-op & 4-op; pure `.a2i` without `fmreg_table`/`.a2f` macro blocks) | `A2MInstrument` | `A2MSong.export_instrument()` / `import_instrument()` |
| `.sbi` | Sound Blaster OPL2/OPL3 (`SBI\x1a`, `2OP\x1a`, `4OP\x1a`) | `SBIInstrument` | `A2MSong` & `RADSong` `import_instrument()` + converter methods |
| `.ibk` | Sound Blaster 128-patch OPL2 bank (`IBK\x1a`, 3204 bytes) | `IBKBank` | Iterable, indexable 128-slot bank of 2-op `SBIInstrument` patches |

Canonical `detect_format()` / `ProbeResult.detected_format` identifiers are: `"fur"`, `"ftm"`,
`"ahx"`, `"hvl"`, `"dmf"`, `"vt2"`, `"goattracker"`, `"btm"`, `"rad"`, `"a2m"`, `"lsdj"`,
`"uge"`, `"arkos"`, and `"sf2"`.
For `FTMSong`, valid `variant` values are `"ftm"`, `"0cc"`, and `"dn"`.
