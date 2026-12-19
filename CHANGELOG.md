# Changelog

All notable changes to `pulseroll` are documented in this file.

## [Unreleased]

## [1.8.4] - 2026-12-19

Security audit seals for untrusted containers & HTML reports (`#273`, `#274`), SF2 concatenation table-halting fix (`#275`), Furnace authoring & diff ergonomics (`#276`, `#277`, `#279`), linter accuracy improvements (`#278`, `#280`, `#281`), and expanded Furnace/timing guides (`#282`, `#283`).

### Added
- **Furnace macro word-size flag constants (`#276`)**:
  - Exported `FUR_MACRO_WS_U8` (`0x00`), `FUR_MACRO_WS_I8` (`0x40`), `FUR_MACRO_WS_I16` (`0x80`), and `FUR_MACRO_WS_I32` (`0xC0`) from `pulseroll` and `pulseroll.formats.furnace`.
- **ZIP validation limit exports (`#273`)**:
  - Re-exported `DEFAULT_MAX_ZIP_CD_BYTES` and `DEFAULT_MAX_ZIP_ENTRIES` from top-level `pulseroll`.
- **`Song.set_note()` effect column & collision policies (`#279`)**:
  - Added backwards-compatible `effect_column` and `if_occupied` (`"replace"`/`"overwrite"`, `"free_column"`, `"free_channel"`, `"raise"`/`"error"`) keyword parameters to `Song.set_note()` with atomic pre-validation matching `Song.set_effect()`.
- **Mega Drive (`ym2612_psg`) volume ceiling & panning diagnostics (`#281`)**:
  - Added `MD006` warnings when cell volumes exceed hardware ceilings (`0..15` on SN76489 PSG, `0..127` on YM2612 FM) and `MD007` warnings for intermediate `08xy` panning on binary-pan YM2612 channels or any `08xy` panning on mono Mega Drive SN76489 channels.
- **Furnace authoring & sticky-effect timing guides (`#282`, `#283`)**:
  - Added an executable from-scratch multi-chip `FurnaceSong` authoring guide (`YM2612 + SN76489`, `FMFeature`, `FurnaceMacro`, `FurnaceSample`, `SampleMapFeature`, per-chip volumes & SN76489 octave rules) in `docs/usage.md`, and documented sticky vs. row-local channel effects using `iter_playback_rows(include_cells=True)` + `iter_note_events()` in `docs/timing.md`.

### Fixed
- **Container & raw-input security seals (`#273`)**:
  - Hardened `_validate_zip_central_directory()` to inspect only the exact final `PK\x05\x06` EOCD (eliminating comment-decoy parser differentials), validate `cd_start = cd_anchor - cd_size` unconditionally, remove the `PK\x05\x05` early-break differential, support SFX-prepended ZIP64 locators, and tighten multi-disk checks (`entries_disk != entries_total`).
  - Rejected `max_input_bytes=None` unconditionally across all 8 standalone instrument loaders (`_read_instrument_source_bytes()`), `detect_format()`, and `probe_file()`, and aligned `detect_format()` to return `None` when `max_input_bytes` is exceeded.
  - Propagated `max_decompressed_bytes` into format-internal decompression in `FurnaceSong`, `DMFSong`, `A2MSong`, and `LSDJSong` (both loading and `probe_bytes`/`probe_file`).
  - Bounded seekable compressed streams without `SEEK_END` via `_BoundedRawInputStream` and enforced `max_input_bytes` directly on non-seekable ZIP streams; clarified Expat encoding coverage in `docs/security.md`.
- **HTML report budget & UI seals (`#274`)**:
  - Decremented `budget.remaining_notes` in the empty-event fallback piano-roll branch so aggregate `max_total_notes` cannot be bypassed.
  - Charged UTF-8 byte budgets incrementally up front (`title`/`author`/`chips`) and per instrument card, wavetable card, sample card, lint item, and static Order 0 row; truncated oversized card/lint strings and downsampled wavetable sparklines to `<= 256` points to prevent pre-budget RAM amplification.
  - Removed multi-subsong `remaining_steps` starvation (eliminating `RuntimeError: Playback exceeded max_steps=1` on 5+ subsong modules), accounted for JSON escaping overhead (`1.65x`) on embedded SVGs, avoided duplicating subsong 0's SVG in multi-subsong JSON by cloning the SSR `<svg>` in JS, and collapsed empty static Order 0 rows cleanly beyond `max_pattern_cells`.
  - Fixed phantom transpose headers on absent (`tid=None`) channels in both static HTML and interactive JS.
- **SF2 `concatenate_songs()` unterminated Filter/Pulse programs (`#275`)**:
  - Stopped `_relocate_table_slice()` DFS on empty all-zero rows and preserved a single halting `[0, 0, 0]` row after unterminated Filter/Pulse/Wave slices in both destination and relocated source tables so programs neither overflow the 256-row table nor fall through.
- **`FurnaceMacro` signed auto-promotion & validation (`#276`)**:
  - Auto-promoted default `flags=0` (`FUR_MACRO_WS_U8`) macros to `FUR_MACRO_WS_I8`, `FUR_MACRO_WS_I16`, or `FUR_MACRO_WS_I32` when values are negative or exceed `255` (preserving 100% byte-exact round-trips for loaded macros) and rejected out-of-range values for explicit word sizes with `FormatError`.
- **`FurnaceSong.diff(reloaded)` IEEE 754 `float32` precision (`#277`)**:
  - Added float32-aware comparison in `_diff.py` for Furnace's wire-`float32` fields (`tick_hz`, `tuning`, `master_volume`, and `FurnaceChip` `volume`/`panning`/`front_rear`) so non-dyadic tick rates such as `62.4`, `51.2`, and `52.8` round-trip with zero false-positive diffs.
- **General linter fixes (`#278`, `#280`)**:
  - Fixed `GEN005` to warn when cells reference instrument slots on dynamic-bank formats with an empty `song.instruments` list.
  - Fixed `GEN004` to stop treating `FUR_MACRO_FMS` (macro code `10`) as a sample-slot reference.

## [1.8.3] - 2026-12-19

Defensive security & availability hardening across untrusted binary inputs (`#268`) and offline HTML report generation (`#269`).

### Added
- **Configurable raw-input byte limit (`max_input_bytes` / `DEFAULT_MAX_INPUT_BYTES`, `#268`)**:
  - Exposed and enforced a consistent `max_input_bytes` cap (`64 MiB` default, semantically distinct from `max_decompressed_bytes`) across `load_song`, `load_song_from_bytes`, `Song.from_file`, `Song.from_bytes`, `Song._read_source_bytes`, `probe_file`, `probe_bytes`, `detect_format`, `detect_format_from_bytes`, `load_instrument`, `load_instrument_from_bytes`, `probe_instrument`, `probe_instrument_bytes`, `detect_instrument_format`, `detect_instrument_format_from_bytes`, and all standalone patch `from_file`/`from_bytes` loaders, rejecting oversized paths, seekable/non-seekable streams, and in-memory buffers before unbounded reads or copies.
- **Aggregate HTML report resource budgets & offline CSP (`#269`)**:
  - Added configurable aggregate HTML report limits (`max_total_notes`, `max_pattern_cells`, `max_html_bytes`, exported defaults `DEFAULT_HTML_MAX_*`, and CLI flags `--max-total-notes`, `--max-pattern-cells`, `--max-html-bytes`) across `song_to_html()`, `export_html_report()`, `Song.to_html()`, `Song.save_html()`, and `pulseroll html`.
  - Added a strict zero-network `<meta http-equiv="Content-Security-Policy">` header (`default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'`) to every generated HTML report.
- **Security & threat model documentation (`#268`, `#269`)**:
  - Added `docs/security.md` documenting the threat model, host isolation guarantees, raw-input vs. decompression limits, pre-index ZIP validation, HTML report XSS/CSP protections, and operational recommendations.

### Fixed
- **Pre-index ZIP/ZIP64 central-directory validation (`#268`)**:
  - Added `_validate_zip_central_directory()` in `_containers.py` to validate EOCD, ZIP64 EOCD Locator/Record, central-directory byte size (`2 MiB` cap), and actual `PK\x01\x02` record count (`1,024` entry cap, never trusting forged `entries_total`) **before** `zipfile.ZipFile` eagerly indexes the archive.
  - Fixed small-limit enforcement in `_containers.py` and `_io.py` on non-seekable streams and progressive peeks where `max_raw_bytes` / `max_total_bytes` is smaller than the initial peek window.
- **HTML report shared-pattern deduplication & bounded incremental note collection (`#269`)**:
  - Deduplicated shared tracks (`sub.tracks`) and decoded effect descriptors (`sub.effects`) once per subsong in the embedded JSON payload while preserving order-specific transposes, track headers, and interactive effect inspection.
  - Replaced eager `list(song.iter_note_events(...))` materialization with bounded incremental sampling that stops early at the configured note budget and reports unknown totals (`N+`) honestly in truncation banners.
  - Hardened `_esc()` and `_safe_json_for_script()` against unpaired Unicode surrogates and added JS color-regex validation and defense-in-depth SVG sanitization on multi-subsong switching.

## [1.8.2] - 2026-12-19

Post-v1.8.1 live-6510 & SID Factory II (`.sf2`) audit fixes (`#270`).

### Fixed
- **Live-6510 `.prg` template sequence pointers (`#270`)**:
  - `serialize_sf2()` now unconditionally populates `sequence_ptrs_lo/hi` for every allocated sequence slot (`0..highest_seq`), fixing silent channels 1..N when authoring from upstream `.prg` driver templates (where slots `1..127` start zeroed) while preserving 100% byte-for-byte identity on untouched `.sf2`/`.prg` files.
- **`concatenate_songs()` SF2 Pulse/Filter jumps & Driver 14 support (`#270`)**:
  - Fixed `_relocate_table_slice()` to relocate `$7F` jump targets at column `len(row) - 1` (column `1` for 2-column `Wave`, column `2` for 3-column `Pulse`/`Filter`), preventing corrupted pulse-width/filter-cutoff modulation on concatenated songs.
  - Extended `_merge_sf2_assets()` (and `sf2_standard` / `sid_hardware` linting) to support Driver 14 (`The Experiment`) alongside Driver 11 for 6-column `Instruments` and `Commands` pointer relocation.
- **Live derived-view synchronization & compact `table_texts` (`#270`)**:
  - Added table-mutation hooks and `Song._sync_derived_views()` so direct `Tempo`, `Init`, and `Instruments` table edits immediately reflect in `subsong.speeds`, `view()`, `to_ascii()`, `to_dict()`, and `to_html()` without requiring a save/reload round-trip.
  - Trimmed trailing empty strings from `auxiliary.table_texts` in `SF2Song.remove_unused_instruments()` to avoid unnecessary `.sf2` size bloat.
- **`SID003` linting, HTML `"keyon"`, aux clamping, `__all__` & docs (`#270`)**:
  - Stopped `SID003` from walking past blank `[0, 0]` `Wave` rows in empty `.prg` driver templates, and extended `SID003` to inspect Driver 12/13 inline `instrument.raw_bytes[2]` waveforms.
  - Clamped negative `aux.selected_song` to `0` in `_serialize_aux_songs()` and `serialize_sf2()`.
  - Rendered `"keyon"` as `+++` in both static HTML and interactive JS pattern tables in `song_to_html()`.
  - Sorted `pulseroll.__all__` cleanly under Ruff `RUF022` and updated stale `12` -> `13` lint profile counts (`sf2_standard`) plus `.prg` template `orders.set` note in `README.md`, `docs/usage.md`, and `docs/formats.md`.

## [1.8.1] - 2026-12-19

Post-v1.8.0 SID Factory II (`.sf2`) live-6510 & 4-persona audit fixes covering core `SF2Song` editing/hardware parity (`#263`), `concatenate_songs()` table/tempo/Furnace/GT2 fixes (`#264`), fuzz/crash & CLI `--json` security hardening (`#265`), and cross-format parity, `sf2_standard` linting, and 14-format documentation polish (`#266`).

### Added
- **`sf2_standard` hardware/driver lint profile (`#266`)**:
  - Added and registered `sf2_standard` in `pulseroll.lint` checking SID Factory II hard driver limits (256-byte packed sequences & order lists, 128 sequences, 32 instruments, 64 commands, Init subsong capacity, table bounds, and Driver 11.02+ `Td`/`Te` version guards).
- **SF2 order-list helpers, command decoding, top-level exports & authoring guide (`#263`, `#266`)**:
  - Added `SF2Song.get_order_list()` and `SF2Song.set_order_list()` (matching `GoatTrackerSong`).
  - Extended `decode_sf2_effect()` and `SF2Song.decode_effect()` to resolve Driver 11 command opcodes (`slide`, `vibrato`, `portamento`, `arpeggio`, `tempo_program`, etc.) and `Commands` table row descriptions.
  - Re-exported `DEFAULT_SF2_SEQUENCE_ROWS`, `MAX_SF2_*`, `SF2_LAYOUT_*`, `SF2_TABLE_*`, and `decode_sf2_effect` at top-level `pulseroll` and sorted `DEFAULT_SF2_*` alphabetically in `__all__`.
  - Added an SF2 From-Scratch Authoring Guide (starting from an official `.prg` driver binary) to `docs/usage.md` and added `"sf2"` to `benchmarks/micro.py`.

### Fixed
- **`SF2Song` core editing, live-6510 parity & round-trip `diff` (`#263`)**:
  - Set format-native class bounds on `SF2Song` (`MIN_SEMITONE=1`, `MAX_SEMITONE=0x6F`, `MIN_VOLUME=None`, `MAX_VOLUME=None`, `MAX_INSTRUMENTS=32`, `ALLOWED_SPECIAL_NOTES={"off", "keyon"}`) so `set_volume()` raises `NotImplementedError` and `transpose()` respects `C#0..D#9`.
  - Added bidirectional `_SF2OrderMatrix` synchronization (`orders.set`, `orders.set_transpose`, `append_order`, `insert_order`, `remove_order`), CoW shared-sequence cloning in `SF2Song._clone_shared_track()` and `Song.clear_channel_notes()`, and preserved unequal-length `order_lists` in `sync_order_lists_from_orders()`.
  - Pinned implicit Instrument `0` in `SF2Song.remove_unused_instruments()` (preventing live-6510 default-voice corruption), synced `inst_tbl.rows`, and kept `inst_tbl.row_texts` and `auxiliary.table_texts` aligned on blank names.
  - Initialized `Init` table rows (including master volume `0x0F`) in `add_subsong()` and shifted `Init` rows / refreshed `title` & `selected_song` in `remove_subsong()`.
  - Synchronized `title`, `pal`, `sid_model`, `select_subsong()`, `Tempo` table speeds, and `instruments` <-> `Instruments` table edits without mutating `SF2Song` in place on `to_bytes()`; rejected `instrument + L00` and duplicate `Cxx` at edit and save time (normalizing `C` before `L`); canonicalized redundant row-0 `"off"` / gate-on `"keyon"` in `diff()`; preserved `_orig_seq_snapshots` on identity `remove_unused_tracks()`; and gated Driver 11 `Td`/`Te` global checks strictly on `version_major == 11 and version_minor >= 2`.
- **`concatenate_songs()` SF2, Furnace & GoatTracker 2 fixes (`#264`)**:
  - Merged and relocated `Wave`, `Pulse`, `Filter`, `Arp`, `HR`, and `Tempo` table slices in `_merge_sf2_assets()` (remapping instrument and Driver 11 `Commands` pointers before deduplication, and rejecting mismatched driver minor versions or table column widths).
  - Simulated actual ending SF2 tempo state (including mid-song `Td` changes and funktempo phase) in `_concat_sf2()` and raised `ValueError` instead of silently ignoring unsupported/blocked tempo switches when `preserve_tempo=True`.
  - Scaled Furnace header `virtual_tempo_num/den > 255` into `1..255` (`_scale_furnace_vtempo()`) when boundary `FDxx`/`FExx` is injected, eliminating live `Furnace 0.6.8.3` Frame-0 Bresenham `tempoAccum` spikes.
  - Prevented GoatTracker 2 global `F03..F7F` fallback injection to the right of a channel with per-channel `F80..FFF`, fixing `gt2_gts5_mono.sng` self-concat timing (`1.92s`).
- **Fuzz/crash hardening & CLI `--json` security (`#265`)**:
  - Rejected 0-column non-empty SF2 tables with `FormatError` and guarded empty `Tempo` rows in `_simulate_playback_rows()`.
  - Escaped raw DEL (`\x7f`) and C1 terminal control characters (`\x80-\x9f`) as `\u00xx` across all 6 CLI `--json` subcommands in `_dump_json()`.
  - Made 0-order SF2 modules (`0xFE` / `0xFF 0x00`) consistent across `probe_bytes()`, `load_song()`, `to_bytes()`, and `sync_orders_from_order_lists()`.
  - Raised `FormatError` (never raw `struct.error`) when SF2 auxiliary blocks exceed 65,535 bytes or 255 tables, and fixed `_serialize_aux_songs()` on empty `song_names`.
- **Cross-format parity, `sid_hardware` & 14-format sweep (`#266`)**:
  - Excluded duplicate `tables` and `sequences` attributes from `SF2Song._DIFF_SKIP` and `_EXPORT_SKIP`.
  - Made `sid_hardware` `SID002` apply SF2 orderlist transpositions and `C#0` lower bound, and made `SID003` scan only reachable SF2 `Wave` table rows (handling Driver 12 cleanly).
  - Rendered `Cell(note="keyon")` as 3-char `+++` in `repr()` / `to_ascii()`; reused/pruned muted-channel sequences in `_mute_sf2_stem()` (and wrote unpadded final edited sequences) so SF2 stems are smaller than the full song; aligned `probe_sf2()` and `SF2Song` `system`/`chips` labels; trimmed blank trailing SF2 instrument slots in CLI `pulseroll instruments` and HTML reports; and updated all stale `"13 formats"` / `"10 formats"` / missing `"sf2"` references across code, docs, benchmarks, and tests.

## [1.8.0] - 2026-12-18

Native **SID Factory II (`.sf2`)** Commodore 64 SID module support (`#121`) with day-1 parity across probing, timing, MIDI, HTML, linting, optimization, stem splitting, concatenation, and CLI, plus post-v1.7.4 deep-edge fixes (`#261`).

### Added
- **SID Factory II (`.sf2`) Commodore 64 SID format support (`#121`)**:
  - Added `SF2Song` and format-native driver/data models (`SF2DriverDescriptor`, `SF2DriverCommon`, `SF2MusicData`, `SF2TableDefinition`, `SF2Table`, `SF2Instrument`, `SF2OrderStep`, `SF2OrderList`, `SF2AuxiliaryData`) in `pulseroll.formats.sf2` and lazily re-exported them at top-level `pulseroll`.
  - Parses and writes C64 PRG `.sf2` containers (`0x1337` magic word at PRG load address, cleanly disambiguated from SoundFont 2 `RIFF`/`sfbk` `.sf2` files in `probe.py`) across standard and multi-SID drivers (Drivers 11–16, including 3/6/9/12-channel 1SID–4SID layouts) while preserving embedded 6502 C64 driver code, header blocks, IRQ stub, and auxiliary editor metadata untouched on save (100% byte-for-byte save stability on unmodified real `.sf2` modules).
  - Supports multi-subsong modules, per-channel variable-length `SF2OrderList` sequences with signed transpositions (`-32..+93`) and loop (`0xFF`) / stop (`0xFE`) terminators, packed sequences (`C00`–`C3F` command table calls, `L00` per-row tie/legato notes, `"off"`, `"keyon"`), column-major and row-major driver tables, PAL/NTSC + multispeed timing driven by the `Tempo` table (`(val & 0x7F) + 1` frames/row + Driver 11.02+ `Td` tempo programs), and full day-1 parity across `to_midi()`, `to_json()`, `to_html()`, `lint_song(target="sid_hardware")`, `optimize_song()`, `split_stems()` (per-channel and per-SID chip), `concatenate_songs()`, and CLI commands.
  - Added 4 real `.sf2` test fixtures (Drivers 11, 12, 16, and 11.05 2SID) and comprehensive unit/integration tests in `tests/test_sf2.py`.

### Fixed
- **Post-v1.7.4 deep-edge fixes (`#261`)**:
  - **LSDJ `grooves[0]` + `tempo` boundary & gap normalization**: jointly planned global `Txx` and per-channel `Gxx` resets with exact zero-drift bridge grooves around occupied row-0 cells, prevented bridge groove allocation from overwriting newly merged `target_g0` slots, and normalized per-channel grooves on row 0 of `gap_orders` chains.
  - **LSDJ `H00` hop padding & cross-version concat**: padded LSDJ sections to exact per-channel tick lockstep (using `H00`-truncated silent phrases for `< 16`-row remainders) and upgraded/re-canonicalized cross-version (`v22 + v7` / `v7 + v22`) instruments to `max(format_version)` for clean zero-diff round-trips.
  - **GoatTracker 2 funktempo & Ch1/Ch2 `Fxx` fallback**: checked `cur_spd != prev_spd or prev_spd != prev_spd2` so funktempo ending on `cur_spd` does not leak into the next section, and fell back across all channels when Ch0 row 0 holds a non-global effect.
  - **Furnace `0Fxx` after groove `09xx` parity**: updated `FurnaceSong` timing simulation to preserve `sub.speeds` across `09xx` groove activations so subsequent `0Fxx` exits groove mode back to `sub.speeds` (matching live `Furnace 0.6.8.3`), and upgraded post-`09xx` / mismatched-base `0Fxx` commands in `_furnace_upgrade_legacy_09_to_grooves()`.
  - **Furnace `tick_hz > 102 Hz` & `virtual_tempo > 255`**: emitted `C0xx..C3xx` when `tick_hz > 102 Hz` (with `F0`/`C0..C3` shared tick-rate family detection) and GCD-reduced `virtual_tempo_num`/`den > 255` into `1..255` (emitting both `FDxx` and `FExx` on scaled boundaries, or raising `ValueError` if irreducible).
  - **FTM `C00` halt at `row == 0`**: placed `B<next_section_start>` on the exit row of Order `o - 1` when `o > section_start, r == 0`, and dropped 0-row intermediate sections halting at `(0, 0)`.
  - **HTML & CLI terminal sanitization**: stripped/escaped `\r`, `\x7f` (DEL), and C1 controls (`\x80-\x9f`) in `html_report.py` (`_esc()` and `_safe_json_for_script()`), and wrapped fallback CLI errors in `sanitize_terminal_text()`.

## [1.7.4] - 2026-12-18

Live-engine (`liblsdj.dylib`, `gt2reloc`, `Furnace 0.6.8.3`) and 38-fixture stress-test fixes for `concatenate_songs()` (`#258`), plus targeted `optimize_song()`, `to_midi()`, `to_html()`, and CLI/lint fixes (`#259`).

### Fixed
- **`concatenate_songs()` live-engine & stress-test fixes (`#258`)**:
  - Cleared dead LSDJ scratchpad chains below each channel's first `None` terminator before appending sections so dead chains are never resurrected into live playback.
  - Normalized concatenated LSDJ output to single-project `.lsdsng` via `get_subsong_as_lsdsng()` (preventing `.sav` self-concat metadata wipe on reload) and skipped silent-chain padding on channels unused across every section (preventing `H00` 4× polyrhythmic blowup).
  - Merged LSDJ default `grooves[0]` when sections differ, propagated per-channel active groove resets (`Gxx`) across section boundaries and loop wrap, and restricted `Gxx -> Txx` fallback replacement to channels whose previous section actually ended on that exact groove index.
  - Relocated GoatTracker 2 embedded `wave_table` command pointers (`0xF1..0xF4, 0xFE` -> `+s_off`; `0xF8` -> `+w_off`; `0xF9` -> `+p_off`; `0xFA` -> `+f_off`) during both slice deduplication and append, and stopped treating `speed_table` `left == 0xFF` entries as `$FF` jumps.
  - Preserved 0CC-FamiTracker (`Oxx`) and BambooTracker (`0Oxx`) groove mode across `concatenate_songs(..., preserve_tempo=True)` instead of cancelling grooves with flat `Fxx`/`0Fxx`, and merged/remapped FTM & BTM grooves cleanly.
  - Tracked active Furnace speed-slot count in `out` across 3+ concatenated sections and simulated mid-song `FDxx`/`FExx` virtual tempo mutations against base `F0xx`/`C0..C3` clock rate so `FDxx`/`FExx` restores cleanly without injecting spurious `F0xx`.
  - Moved neutralized FTM intermediate `C00` halts to `Bxx` on `row - 1` when `r > 0` (matching FamiTracker's halt-before-ticks semantics) and guarded `speed_split_point` mismatches in `_check_concat_compatible()`.
- **`optimize_song()`, `to_midi()`, `to_html()` & CLI/lint fixes (`#259`)**:
  - Restricted GoatTracker 2 `_prune_gt2_tables()` slot-62 skip strictly to tempo-override sentinels (`idx == 62 and inst.wave_ptr == 0 and inst.ad >= 2`), preserving live tables when slot 62 is used as a regular instrument.
  - Guarded `LSDJSong._extract_midi_velocity()` and `_is_transposable_cell()` against short/empty `proj.instruments`.
  - Honored non-empty custom `sub.channel_names` in `UGESong._midi_channel_name()` and `LSDJSong._midi_channel_name()` before falling back to hardware defaults.
  - Extended `_prune_btm_assets()` to prune orphaned `BTMProperties` (`fm_envelopes`, `fm_lfos`, `sequences`) and report them in `CompactReport.sequences_removed`.
  - Fixed `VT2Song.to_html()` Chip 1 empty-string `sub.channel_names` fallback to read `sub.channel_names[ch]` directly (`AY A/B/C` / `AY1 A/B/C` instead of `Ch 0`).
  - Sanitized missing-path stderr output in `pulseroll probe` and diagnostic messages/suggestions in `LintDiagnostic.format_line()` via `sanitize_terminal_text()`.

## [1.7.3] - 2026-12-18

4-persona v1.7.2 audit fixes across `optimize_song()` (`#252`), `concatenate_songs()` (`#253`), terminal/HTML/round-trip `diff` security & hardening (`#254`), and MIDI/linter/exports/docs polish (`#255`).

### Added
- **Top-level synthesis exports & structural inspection ergonomics (`#255`)**:
  - Added named `FUR_INST_*` instrument type constants and `FUR_MACRO_*` macro code constants in `pulseroll.formats.furnace` and lazily re-exported them (alongside BambooTracker `PROP_*` sequence property constants and all Furnace feature classes) at top-level `pulseroll`.
  - Added `CompactReport.sequences_removed` reporting pruned FTM sequences and GoatTracker 2 unreachable table rows (`#252`).
  - Added `LSDJProjectSlot.subsong_index` mapping `.sav` archived slots directly into `song.subsongs` (`#255`).
  - Added compact from-scratch authoring examples for Arkos Tracker 3, BambooTracker, and Vortex Tracker II plus `sub.channel_names`, `Track.set_note()`, and `strip_redundant_cells=True` NES/GB hardware-skip documentation in `README.md` and `docs/usage.md` (`#255`).

### Fixed
- **`optimize_song()` fixes & GoatTracker 2 table pruning (`#252`)**:
  - Fixed UGE cross-bank instrument corruption in shared pattern pools by computing used pattern IDs per bank from `sub.orders` and copy-on-write cloning any pattern shared across banks before remapping.
  - Fixed VT2 `TypeError: unhashable type: 'VT2SampleLine'` in `_deduplicate_instruments()` and corrected `_vt2_sample_is_blank()` field names (`tone_shift`, `noise_or_env_shift`, `noise_or_env_accum`, `volume_slide`).
  - Remapped Arkos Digidrum `ArkosSubsong.event_tracks` during `deduplicate_instruments=True`.
  - Excluded `UGEInstrument._raw_name` from dataclass equality (`compare=False`) so post-reload `optimize_song()` is strictly idempotent.
  - Normalized BambooTracker exported FM/SSG/ADPCM/drumkit slot indices before instrument deduplication so identical FM envelopes in different `env_idx` slots merge cleanly.
  - Added unreachable table-row pruning for GoatTracker 2 (`wave_table`, `pulse_table`, `filter_table`, `speed_table`), remapping instrument pointers, pattern effects (`1/2/3/4/8/9/A/E`), and embedded wave-table commands (`0xF1..0xFE`).
- **`concatenate_songs()` fixes (`#253`)**:
  - Rewrote `_concat_lsdj()` to track independent per-channel phrase cursors and emit exact silent padding chains on all sections (including final sections), eliminating channel wrap-around bleed and polyrhythmic desync.
  - Added redundant-`G00` fallback for LSDJ `preserve_tempo=True` row-0 `Txx` injection and raised `ValueError` when all 4 channels carry non-redundant row-0 effects instead of silently dropping tempo changes.
  - Added loop-wrap speed/tempo restoration at `(order=0, row=0)` across order-matrix formats (FTM, UGE, Furnace, etc.), LSDJ, and Arkos whenever `preserve_tempo=True` and the final section ends at a different speed/tempo than section 0.
  - Preserved Furnace 1-speed vs 2-speed `0Fxx` semantics across section boundaries by switching `speed_count` via an exact-length groove when a section uses `0Fxx`/`09xx`.
  - Normalized FTM disabled sequence slots `(False, stale_idx) -> (False, 0)` on both sides before `deduplicate_instruments=True` comparison.
- **Security, HTML parity, round-trip `diff` parity & degenerate hardening (`#254`)**:
  - Sanitized 7-bit/8-bit ANSI CSI/OSC/ESC sequences, C0, DEL, C1 (`0x80..0x9F`), and newlines in `Song.to_ascii()` (`title`, `sub.name`, `channel_names`) and CLI text outputs (`pulseroll info`, `tracks`, `probe`, `timing`), while keeping `--json` lossless.
  - Honored custom `sub.channel_names` in `VT2Song.to_html()` (including TurboSound `second_chip`).
  - Fixed save/reload `diff() == []` parity across `UGESong.title` / `subsongs[0].name`, `LSDJSong.set_working_song()` with `active_project=None`, `ArkosInstrument` vs `ArkosSampleData` loop fields & `"sample"` normalization, non-wire `BTMADPCMSample.name`, and display-only non-wire `sub.channel_names` (keeping wire-persisted `FurnaceSong` channel names diffed).
  - Hardened `LSDJSong` against empty/short `proj.instruments`, guarded 0-order `OrderMatrix` in `to_html()`, and validated note syntax in `Track.set_note()`.
- **MIDI export & linter accuracy (`#255`)**:
  - Prevented simultaneous cross-track GM Channel 10 collisions (e.g. NES Noise + DPCM) from silently dropping hits under `to_midi(gm_percussion=True)` via consistent per-track unused GM key reassignment.
  - Honored custom `sub.channel_names` and built-in BambooTracker rhythm names (`BD/SD/TOP/HH/TOM/RIM`) in `to_midi()` track names.
  - Added NR43 LFSR clock shift 14/15 (`DMG002`) warning to `dmg_hardware` and clarified `famistudio` `FST002` rationale (16,369-byte unbanked `$C000-$FFF0` window requiring DPCM bankswitching).

## [1.7.2] - 2026-12-18

Remaining edge-case fixes in `concatenate_songs()` (`#245`), `optimize_song()` / `split_stems()` / `deduplicate_instruments` (`#246`), and `to_ascii()` / UX polish (`#247`).

### Fixed
- **`concatenate_songs()` edge-case fixes (`#245`)**:
  - Treated uniform multi-entry Furnace speeds (e.g. `[6, 6]`, `[8, 8]`) as single speed `0Fxx` rather than appending a groove, avoided mutating `out.grooves` before checking `_row_already_has_family`, and upgraded legacy `09xx` speed1 commands to groove entries whenever groove mode is enabled.
  - Separated FTM `Fxx` speed (`< speed_split_point`) vs tempo (`>= speed_split_point`) and BTM `0Fxx` speed (`< 0x20`) vs BPM (`>= 0x20`) families in `_row_already_has_family()` so row-0 speed commands no longer suppress Section B tempo injection.
  - Iterated `list(src.cell_env_orn.items())` in VT2 `_copy_whole_pattern_side_tables()` (fixing `RuntimeError: dictionary changed size during iteration` when cloning repeated patterns) and checked `orn.values` instead of non-existent `orn.offsets` in `_vt2_ornament_is_blank()`.
  - Reused A2M blank instrument slots by checking zero OPL/macro data (handling AT2 pre-named blank slots such as `' st-021: '`), sorted FTM `sequences` in canonical chip block order (`2a03` → `vrc6` → `n163` → `s5b`), and synced `LSDJSong.project_name` when `title=...` is passed.
- **`optimize_song()`, `split_stems()` & sub-asset instrument deduplication (`#246`)**:
  - Preserved GoatTracker 2 per-channel tempo effects (`E`/`F`, including `F80..FFF`) in `split_stems()` so muted channels never desync global tempo changes.
  - Normalized Arkos per-track `Track.n_rows` to `max(max_ref_pos_height, max_nonempty_row + 1)` across surviving positions in both `optimize_song()` and `split_stems()`, and cleared digidrums on single-PSG Arkos `by="chip"` stems whenever a dedicated `"Digidrum"` stem is emitted.
  - Deduplicated sub-assets (wavetables, samples, grooves, FTM sequences/DPCM samples, GT2 4-table slices, LSDJ tables/grooves/wave synth banks) before instrument comparison under `concatenate_songs(..., deduplicate_instruments=True)` so `[s, copy(s)]` deduplicates `N -> N` cleanly across all 13 formats.
- **UX & `to_ascii()` header polish (`#247`)**:
  - Honored custom `sub.channel_names` in `UGESong`, `LSDJSong`, and `ArkosSong` `_ascii_channel_headers()` (falling back to hardware defaults only when empty).
  - Sanitized control characters (`\n`, `\r`, `\t`, C0/DEL) in `Song.to_ascii()` channel headers so untrusted channel names never split header lines.
  - Clarified `Track.set_note()` overwrite semantics vs `Song.set_note()` (`UNSET`) in docstrings and noted top-level `from pulseroll import FUR_CHIP_*` re-exports in `docs/usage.md`.

## [1.7.1] - 2026-12-18

Live-engine audit fixes for `optimize_song()` (`#239`), `split_stems()` (`#240`), `concatenate_songs()` (`#241`, `#242`), and composer UX QoL polish (`#243`).

### Added
- **Composer UX QoL polish (`#243`)**:
  - Lazily re-exported all `FUR_CHIP_*` constants at top-level `pulseroll` (via PEP 562 `__getattr__`, preserving zero eager submodule imports) and in `pulseroll.formats.furnace`.
  - Added optional `deduplicate_instruments: bool = False` to `compact_song()`, `optimize_song()`, `Song.compact()`, and `concatenate_songs()`, plus `CompactReport.instruments_deduplicated`, safely merging exact-content duplicate instruments while respecting reserved slots (Arkos slot 0, GoatTracker slot 62, A2M initial `voice_table`, UGE per-bank boundaries).
  - Added `Track.set_note(row, note, *, instrument=..., volume=..., effect=..., effects=...)` convenience helper preserving lazy sparse storage.
  - Added channel column headers (`subsong.channel_names`, plus chip-channel labels on `FurnaceSong`) to `Song.to_ascii()` / `pulseroll tracks`.
  - Added read-only `LintReport.error_count`, `LintReport.warning_count`, and `LintReport.info_count` properties.
  - Clarified `strip_redundant_cells=True` semantics and `concatenate_songs()` Part A vs Part B instrument-bank handling in docstrings and `docs/usage.md`.

### Fixed
- **`optimize_song()` / `compact_song()` live-engine & asset pruning fixes (`#239`)**:
  - Fixed Furnace wavetable pruning to inspect macro `code == 3` (Wave) instead of `code == 2` (Duty/Noise), preserved implicit wavetable `0` on wavetable chips/instruments, reused `_collect_referenced_samples` for implicit sample `0` and `code == 10` sample macro remapping, and guarded `legacy_raw` instruments.
  - Hardened `strip_redundant_cells=True` to track continuous volume slides/tremolo across rows until explicitly stopped (`param == 0`), skip row-delayed cells (`EDxx`/`Gxx`), and skip chips with hardware volume side effects (Game Boy, NES, `5E01`, DMF GB/NES).
  - Updated `A2MSong.remove_unused_instruments()` (with `preserve_voice_table: bool = False`) to protect initial `voice_table` slots (`0..n_channels-1`) against OPL3 register shifts on frame 0 and uninstrumented channels.
  - Resynchronized Arkos `sub.n_rows` and `Track.n_rows` after pruning unreachable orders of greater height; fixed accurate `CompactReport.instruments_removed` reporting on UGE, GT2, and A2M; avoided silent RAD sparse-slot renumbering when 0 instruments are removed; and added BTM ADPCM sample pruning.
- **`split_stems()` lockstep & audio fixes (`#240`)**:
  - Excluded sparse order-referenced TIDs from `_alloc_free_track_id()` so sparse tracks are never clobbered.
  - Preserved rightmost-winner row execution precedence per global-effect family when relocating muted global effects.
  - Fixed AHX/HVL non-empty Track 0 preservation (`track0_saved`), GoatTracker 2 multi-length `empty_pid_by_len` caching, and LSDJ `processed_chains` deduplication / in-place unshared phrase stripping (eliminating phrase bank overflow on repeated-chain songs).
  - Relocated Furnace/DMF Genesis YM2612 chip-global `17xx` DAC enable onto stems containing FM6, cleaned Arkos empty `event_tracks` cleanly for round-trip parity, and emitted an automatic `"Digidrum"` stem when splitting Arkos songs with digidrum events.
- **`concatenate_songs()` core, timing, side-table & compatibility fixes (`#241`, `#242`)**:
  - Fixed sparse instrument slot lookups, allocation, and canonical sorting on BTM, RAD, and FTM, plus blank-slot reuse on A2M and GT2 (preserving slot 62 tempo override) and Arkos `event_tracks[0]` protection (`next_ev >= 1`).
  - Skipped row-0 tempo/speed injection for effect families already explicitly set on Section B row 0; cloned shared patterns/chains/phrases before mutating jumps or injecting tempo on whole-pattern formats, GT2, and LSDJ.
  - Synchronized Furnace multi-speed grooves (`09xx`) and `virtual_tempo_num/den`, DMF `09xx` (`speed2`), 3-song ending-speed comparisons on Arkos/GT2/LSDJ, LSDJ intermediate `HFF -> H00`, AHX non-empty Track 0 and `restart_order`, FTM `speed_split_point`, and UGE `(ch, old_t)` pattern caching & 127-order cap.
  - Merged format-native side tables across GoatTracker 2 (`wave`/`pulse`/`filter`/`speed` tables + jump/ptr/FX offsets), BTM (`properties`, `samples`, `grooves` + `0Oxx`), LSDJ (`tables`, `grooves`, `synths`, `wavetables` + `Axx`/`Gxx`), UGE (`wavetables`, `routines` + `6xx`), VT2 (`ornaments` + recursive TurboSound `second_chip`), Arkos (`arpeggios`, `pitch_tables` + `A`/`P`), A2M (`arpeggio_tables`, `vibrato_tables` + `fmreg_table`), and Furnace/DMF (`grooves`, `10xx`, macro `code == 3`).
  - Added clock/playback-rate/mode compatibility `ValueError` guards across Furnace, DMF, FTM, AHX/HVL, VT2, Arkos, RAD, UGE, BTM, and A2M.

## [1.7.0] - 2026-12-18

Song optimization & size compaction (`#90`), sync-safe stem splitting & seamless song concatenation (`#94`), and `v1.6.7` follow-up polish (`#237`).

### Added
- **Automagic song optimizer & size compactor (`#90`)**:
  - Added `CompactReport`, `compact_song()`, `optimize_song()`, and `Song.compact()` (`pulseroll.optimize`, re-exported from `pulseroll`) working across all 13 formats while preserving 100% playback equivalence (duration, note events, and round-trip validity).
  - Deduplicates identical tracks, whole patterns, shared-pool patterns, LSDJ phrases/chains, and Arkos speed/event tracks; prunes timing-verified unreachable orders while remapping `Bxx`/`0Bxx`/`order_jumps`/`restart_order`/`end_position` targets; compacts unused tracks, instruments, wavetables, samples, and FTM sequences; and optionally cleans redundant volume/trailing-`None` cell data (`strip_redundant_cells=True`).
- **Sync-safe stem splitting & seamless song concatenation (`#94`)**:
  - Added `split_stems()` and `Song.split_stems()` (`pulseroll.stems`, re-exported from `pulseroll`) supporting automatic `by="channel"` and `by="chip"` grouping (including multi-chip Furnace, multi-PSG Arkos, and 6-ch VT2 TurboSound) as well as custom channel groups. Relocates or preserves global tempo, speed, groove, jump, and break commands from muted channels onto active or silent timing slots so every exported stem plays in sample-accurate lockstep.
  - Added `concatenate_songs()` (`pulseroll.stems`, re-exported from `pulseroll`) to join compatible songs sequentially across all 13 formats with automatic track/pattern/instrument/wavetable/sample/sequence remapping, intermediate loop/halt neutralization, per-section tempo/speed initialization (`preserve_tempo=True`), optional `gap_orders`, and clear validation on format/chip/row-length mismatch or slot overflow.
- **`pulseroll tracks --rows` & `FurnaceSong(chips=[int])` (`#237`)**:
  - Added `--rows` (`start:stop[:step]` slice or comma-separated row indices) to `pulseroll tracks` for full parity with `Song.to_ascii(rows=...)`.
  - Allowed `FurnaceSong(chips=[...])` to accept integer `FUR_CHIP_*` IDs (resolved via `CHIP_TABLE` / `LEGACY_COMPOUND_CHIPS`) alongside `FurnaceChip` instances.

### Fixed
- **v1.6.7 audit follow-up polish (`#237`)**:
  - Keyed `LSDJSong._clone_shared_track()` step masks by `(song_row, ch, cid)` with pre-mutation chain snapshots so `transpose(..., orders=...)` selecting distinct step subsets on repeated occurrences of the same chain never over-transposes excluded orders.
  - Checked `bool` slice bounds before `step == 0` in `Song._validate_ascii_rows()` (so `rows=slice(0, 4, False)` raises `TypeError`), formatted `rows=[]` cleanly as `Rows: empty`, and filtered shared-pool tracks under `to_ascii(order_only=False, channels=...)` to tracks referenced by the selected channels.
  - Updated `docs/usage.md` with the exact `[FurnaceChip(chip_id=0x06, channels=5)]` default and Furnace/DMF FDS (`A-3 = 440 Hz`, `+12 st`) note alongside FTM FDS.

## [1.6.7] - 2026-12-17

LSDJ `transpose()` safety fix, `Cell.copy()` normalization, `Song.to_ascii()` filtering, and newcomer composer docs polish (`#234`–`#235`).

### Added
- **`Song.to_ascii()` filtering parity (`#235`)**:
  - Added optional backwards-compatible keyword-only filters `orders: int | Sequence[int] | None`, `rows: slice | Sequence[int] | None`, and `channels: int | Sequence[int] | None` to `Song.to_ascii()` (supporting `int`, sequences, `range`, and `slice` with exact original hex row labels, multi-subsong support, and `order_only=False` row/channel filtering), and delegated `pulseroll tracks` rendering in `cli.py` to `song.to_ascii()`.
- **Newcomer composer documentation (`#235`)**:
  - Added a **"Concert A4 (`440 Hz`) & Octave Conventions by Format"** callout in `docs/usage.md` (cross-linking `docs/timing.md#hardware-sounding-pitch--percussion-parity`) and clarified `FurnaceSong()` default hardware, `FUR_CHIP_*` / `DMF_SYSTEM_*` / `EXP_*` constant locations, fixed pre-populated vs empty instrument banks, and `UGESong` bank-local `0..14` instrument indexing.

### Fixed
- **LSDJ `transpose()` & core polish (`#234`)**:
  - Fixed tuple unpacking in `LSDJSong._clone_shared_track()` (`(phrase_idx, transpose, chain_idx, chain_step_idx)`) and mapped cloned shared chains back to their true `proj.song_chains` row indices, eliminating silent `song_chains` corruption when transposing shared phrases across channels.
  - Allowed explicit `LSDJSong.transpose(..., channels=[3])` overrides to transpose CH3 Noise cells intentionally while keeping default `channels=None` skipping CH3 and `kit`/`noise` instruments on CH0–2.
  - Normalized `Cell.copy()` via `_norm_cell_effects(self.effects)` so copying a cell whose `.effects` was directly assigned a `list` produces a detached immutable `tuple`.
  - Cross-referenced `SEQ_VOLUME`–`SEQ_DUTY` (`0..4`) in `FTMSequence.__doc__`.

## [1.6.6] - 2026-12-17

Persona-driven mutation safety, FTM/NES linter fixes, CLI/HTML consistency, and docs accuracy (`#229`–`#232`).

### Fixed
- **Mutation safety across all formats (`#229`)**:
  - Wired `Song._default_transpose_channels()` directly to `not self._is_percussion_channel()` so default `transpose()` automatically skips percussion, noise, DPCM, and rhythm channels across `FTMSong`, `FurnaceSong`, `DMFSong`, `BambooTrackerSong`, `A2MSong`, `UGESong`, and `LSDJSong` (while explicit `channels=[...]` still targets any channel intentionally).
  - Added clone-on-write (`Song._clone_shared_track()` + `LSDJSong._clone_shared_track()`) during `transpose()` when a melodic channel shares a track/phrase object with a skipped channel on shared-pool formats (`UGESong`, `LSDJSong`).
  - Normalized `cell.effects` list/tuple comparisons via `_norm_cell_effects()` in `Cell.__eq__` and `_diff.py`, eliminating false-positive `[] != ()` diffs after assigning a `list` to `cell.effects`.
- **FamiTracker & NES linter (`#230`)**:
  - Validated `FTMSong.expansion` against subsong channel counts and `channel_ids` in `serialize_ftm()`, added `FTMSong.set_expansion(expansion, *, n163_channels=0)` to add/strip expansion channels and refresh `system` cleanly, and updated `_nes_expansion_summary()` to flag non-2A03 `channel_ids` or `n_channels > 5` even when `expansion == 0`.
  - Removed the silent 16-item `FT2002` diagnostic cap in `_check_famitone2` (relying on explicit `max_diagnostics` which properly sets `truncated=True`).
  - Added construction-time validation for `FTMInstrument.sequences` `(enabled, seq_index)` pairs, defensive guards in `lint/nes.py`, and exported `SEQ_VOLUME`, `SEQ_ARPEGGIO`, `SEQ_PITCH`, `SEQ_HIPITCH`, and `SEQ_DUTY` constants.
- **CLI & HTML Report polish (`#231`)**:
  - Aligned `pulseroll info` with `pulseroll instruments` on LSDJ `.sav` banks (reporting active subsong used instruments rather than unioning independent project slots, returning the selected archived project's title under `info --subsong`, and clarifying `instruments --help`).
  - Allowed explicitly passed `/dev/null` and FIFOs/process substitutions in `pulseroll probe` instead of rejecting them with `"path not found"`.
  - Added `"path"`, `"strict"`, and `"passed"` fields to `pulseroll lint --json` output.
  - Emitted all 6 symmetric `AY1 A/B/C` and `AY2 A/B/C` channel labels and piano-roll pills on VT2 TurboSound HTML reports even when Chip 2 is sparse or empty.
- **Docs & README accuracy (`#232`)**:
  - Fixed `docs/timing.md` (`C-3 = MIDI 36`, all 5 VT2 `note_table` offsets `+1/-2/0/0/+2`, Pentagon `48828` mHz vs ZX Spectrum 128K `50000` mHz), updated `README.md` `pulseroll lint` sample output to match real `LintReport.format_text()` verbatim, and standardized 1-based `"GM Channel 10"` wording in `docs/usage.md`.

## [1.6.5] - 2026-12-17

Pre-`v1.7.0` stabilization, `lint/` modularization, pitch/MIDI/codec/HTML polish, and docs/benchmarks refresh (`#224`–`#227`).

### Fixed
- **Pitch & MIDI parity follow-up (`#224`)**:
  - Corrected Furnace FDS (`0x8A`) and DefleMask NES+FDS (`0x86` ch 5) sounding-pitch shift to `+12 st` (only FamiTracker `.ftm` FDS is `-12 st`).
  - Removed Furnace `T6W28` (`0xBF`) from the SN76489 `+24 st` shift (`0 st`, `A-4 = 440.37 Hz = MIDI 69`).
  - Scoped the SN76489 `+24 st` shift strictly to tone channels (`local_ch < 3` on Furnace; `6..8` on DMF Genesis, `9..11` on DMF Genesis Ext., `0..2` on DMF SMS/SMS+OPLL) so Noise triggers are never pushed above MIDI 127 and dropped.
  - Added distinct GM percussion key mapping (`Song._gm_percussion_key()`) under `gm_percussion=True` for YM2608/YM2610/YM2610B rhythm (`BD/SD/TOP/HH/TOM/RIM` -> `36/38/49/42/45/37`) and OPL/OPLL/A2M drums (`BD/SD/TOM/TOP/HH` -> `36/38/45/49/42`), and resolved cross-track same-pitch overlaps on shared GM Channel 10 (`midi_ch=9`).
- **HTML Report, Codec & Mutation fixes (`#225`)**:
  - Fixed `html_report.py` `selectSubsong()` zoom button `.active` state desync by syncing `[data-zoom]` buttons with `activeZoom`.
  - Extended `html_report.py` channel labels, piano-roll channel toggle pills (`piano_roll_channels`), and unpitched fallback SVG lane layout to cover virtual channels (Arkos `event_tracks` `"Digidrum"` and VT2 TurboSound `"AY2 A/B/C"`).
  - Normalized Vortex Tracker II (`VT2Song`) to canonical 15-ornament / 31-sample banks on load and padded cleared slots in `remove_unused_instruments()`, restoring 1st-roundtrip `song.diff(reloaded) == []`.
  - Fixed pre-v11 (`format_version <= 10`) `LSDJInstrument.from_raw_bytes()` ADSR decoding so cleared slots in `LSDJSong.remove_unused_instruments()` no longer pick up bogus `sustain_level=13` on round-trip.
  - Skipped non-melodic channels in default `Song.transpose()` for `UGESong` (CH4 Noise) and `LSDJSong` (CH4 Noise and explicit/inherited `kit`/`noise` instrument cells), preventing out-of-range transpose crashes on Noise/KIT notes.
  - Preserved Furnace `INFO`/`SONG` `time_base` and unfolded `raw_tick_hz` on `FurnaceSubsong` across round-trips while keeping effective `tick_hz` accurate for playback timing.

### Changed & Refactored
- **Modularized `pulseroll.lint` & centralized chip/system IDs (`#226`)**:
  - Split `src/pulseroll/lint.py` into the `src/pulseroll/lint/` subpackage (`__init__.py`, `models.py`, `helpers.py`, `general.py`, `nes.py`, `gameboy.py`, `megadrive.py`, `sid.py`, `psg.py`), preserving 100% SemVer compatibility and PEP 562 lazy import; also scoped `_check_ggsound` sequence checks to `seq.chip == "2a03"`.
  - Centralized Furnace chip IDs/families in `formats/furnace/chips.py` (`FUR_CHIP_*`, `FUR_*_CHIP_IDS`), added `FurnaceSong._resolve_channel_chip()`, and reused canonical `DMF_SYSTEM_*` / `FUR_CHIP_*` constants across `formats/dmf/song.py`, `formats/furnace/song.py`, and `pulseroll/lint/`.
  - Accepted `filename: str | os.PathLike[str] | None = None` across loader, prober, instrument, and format `from_bytes`/`from_file`/`load` APIs (treating `None` as `""`).
  - Consolidated `tests/test_v161_hotfix.py`–`tests/test_v164_hotfix.py` into their domain test modules with `# regression #NNN` annotations.
- **Docs, README & Benchmarks refresh (`#227`)**:
  - Updated `docs/timing.md` (VT2 default `IntFreq=48828`, GT2 `ad == 2` funktempo, hardware sounding-pitch & GM percussion parity summary), `docs/formats.md`, and `docs/usage.md` (`gm_percussion`, `max_notes`/`--max-notes`, CLI description).
  - Updated `benchmarks/micro.py` and `benchmarks/README.md` to cover all 13 formats (`lsdj`, `uge`, `arkos` added) and 20 operations (`to_dict`, `to_midi`, `lint`, `to_html` added).
  - Refreshed `README.md` to highlight the 12-profile Linter and Offline HTML Reports with sample CLI output and streamlined the 13-format capability matrix.

## [1.6.4] - 2026-12-17

Cross-format native-engine, real-browser, and compiler ground-truth parity fixes (`#217`–`#222`).

### Fixed
- **Arkos Tracker (`.aks`) digidrum default pitch (`#217`)**:
  - Updated `ARKOS_DEFAULT_DIGIDRUM_NOTE` from `48` to `72` (`C-6`, matching official AT3 `PsgValues.h:91`) and omitted default `<digiNote>` on canonical AT3 save (`InstrumentSerializer.cpp:148`), preventing 2-octave digidrum pitch shifts on load/save.
- **HTML Report (`html_report.py`) real-browser fixes (`#218`)**:
  - Fixed Piano Roll SVG Zoom (`1.5×`, `2×`, `3×`) by adding `preserveAspectRatio="xMinYMin meet"` and scaling both `width` and `height` proportionally (and preserving zoom across subsong switches) so zoomed notes expand cleanly left-aligned instead of shifting off-screen.
  - Bounded `.lint-list` to `max-height: 420px; overflow-y: auto;` so large lint reports remain scrollable without pushing the piano roll down.
- **Cross-format hardware sounding-pitch parity (`#219`)**:
  - Implemented hardware-accurate `Song._resolve_event_pitch()` overrides for SN76489 / T6W28 (`+24 st` on Furnace & DMF), NES 2A03 Pulse 1/2, VRC6 Pulse/Saw, MMC5 Pulse (`+12 st` on FTM, Furnace, DMF), FDS (`-12 st`), PC Engine HuC6280 (`+12 st`), DMG Wave CH3 (`-12 st` across Furnace, DMF, UGE, and non-KIT LSDJ), AdLib Tracker II (`-12 st`), and Vortex Tracker II (`ChipFreq` + all 5 `NoteTable` period tables).
- **MIDI & playback fidelity (`#220`)**:
  - Advanced Track 0 `End-of-Track (FF 2F 00)` in `song_to_midi()` to the full simulated playback duration so trailing silence before loop wrap is preserved.
  - Fixed GoatTracker 2 initial tempo when `instruments[62].ad == 2` to set `tempo = ad - 1 = 1` (funktempo, matching `gplay.c:220-221`).
  - Removed static pitch-bend emission for LSDJ `Pxx` (continuous portamento speed, not a static detune).
  - Preserved FTM/DNM 2A03 Noise (`0-#`..`F-#`) in `iter_note_events()` / `to_midi()` (MIDI `36..51`), added Arkos `event_tracks` digidrum events on a dedicated `"Digidrum"` channel, and added optional `gm_percussion: bool = False` routing noise/rhythm/DPCM/digidrum tracks to GM Channel 10.
- **Vortex Tracker II (`.vt2`) save compatibility (`#221`)**:
  - Emitted canonical `[Ornament1]..[Ornament15]` and `[Sample1]..[Sample31]` sections (and initialized `VT2Song()` with canonical banks) for Vortex Tracker II and Arkos Tracker 3 import compatibility.
  - Normalized `[Info]...[/Info]` line endings to CRLF.
- **Linter (`lint.py`) compiler boundary polish (`#222`)**:
  - Fixed `ggsound` `GGS006` unattached arpeggio default size (1 byte `ENV_STOP`, not 2 bytes), keyed `seq_by_key` by `(chip, seq_type, index)`, and guarded `inst_type == 1`.
  - Aligned `gt2_standard` with `gt2reloc`: exact 256-byte packed pattern endmark omission (`greloc.c:1875-1879`), unconditional tracing of instrument 0 (`instrused[1] = 1`), downgrading unused `> 256B` patterns to warnings, and checking active pattern `8xx`/`9xx`/`Axx` table-pointer overflows.
  - Updated `nes_hardware` target description (`Pulse/Triangle A-0 floor`) and recognized Furnace ZX Beeper (`0x9F`) pattern `17xx` sample triggers in `GEN004`.

## [1.6.3] - 2026-12-17

Fix `v1.6.2` linter regressions and close remaining compiler/corpus parity gaps (`#213`–`#215`).

### Fixed
- **Critical `v1.6.2` linter regressions (`#213`)**:
  - Reverted `NES004` 2A03 Pulse minimum semitone floor from `A-1` (`semi=21`) back to `A-0` (`semi=9`) in tracker octave notation (`A-3 = 440 Hz`, period `2033 <= 2047`), eliminating +4,605 false positives across `.ftm`, `.fur`, and `.dmf` modules.
  - Fixed Furnace `SID003` wave-macro inspection to scan `DIV_MACRO_WAVE` (`code == 3`) instead of `DIV_MACRO_PITCH` (`code == 4`), and guarded macro scanning strictly to C64 instruments (`c64 is not None` or `inst.type == 3`).
- **Remaining `gt2reloc` & `ggsound` compiler parity gaps (`#214`)**:
  - Downgraded GoatTracker `gt2_standard` broken table-pointer diagnostics (`GT2005`/`GT2001`) on unused instruments to `warning` (matching `greloc.c` `instrused[c]`, fixing false failure on official `sixpack.sng`).
  - Updated `_gt2_table_walks_to_terminator` to follow non-zero `$FF <target>` jumps with cycle detection so indirect jumps into unterminated table tails are caught as `GT2001` overflows.
  - Updated `_gt2_packed_pattern_bytes` to match `greloc.c` `packpattern()` (including consecutive identical `(cmd, data)` deduplication, instrument-change suppression, `no_effects` handling, and 64-row packed-rest RLE).
  - Added combined `<= 256`-byte compact-instrument envelope block validation (`5 + vol + pitch + duty + arp` with `ENV_STOP`/`ENV_LOOP` and 2-byte defaults) to `ggsound` (`GGS006`), matching `ft_txt_to_asm.py`.
- **Furnace/DMF GB `hugedriver`, DMF `MD001` & DualPCM FM6, and Furnace `GEN004` enum IDs (`#215`)**:
  - Replaced blanket leading-`'0'` stripping in `_normalize_gb_effect_code` with semantic 1-to-1 Furnace/DMF effect mapping so `07xx` (Tremolo), `09xx` (Groove), and `0Cxx` (Note Retrigger) are not conflated with hUGEDriver `7`/`9`/`C` quirks; handled 0-based `0Bxx`/`0Dxx` and `0A00` stop-volume-slide without false warnings; scoped all `hugedriver` channel checks through `_gb_local_channel(song, ch)`.
  - Stopped carrying `fm6_last_inst` across bare DAC notes (`cell.instrument is None`) on `.dmf` in `MD001` (fixing +1,666 false positives) and added FM6 channel resolution for Furnace `YM2612 DualPCM` (`0xBE`, ch 5) and `DualPCM Extended` (`0xBD`, ch 8).
  - Aligned `_FUR_SAMPLE_INST_TYPES` with Furnace's `DivInstrumentType` enum (`27=ES5506`, `42=RF5C68`, `35=MSM6258`, `36=MSM6295`, `37=ADPCMA`, `38=ADPCMB`, `41=YMZ280B`, `45=K007232`, `46=GA20`, `50=K053260`, `53=C140`, `54=C219`, `59=NDS`, `60=GBA_DMA`, `61=GBA_MINMOD`; removed `55=ESFM` and shifted non-sample IDs).

## [1.6.2] - 2026-12-17

Real driver-compiler & emulator ground-truth parity release for the hardware/driver linter (`#208`–`#210`) and HTML/CLI polish (`#211`).

### Fixed
- **Linter v1.6.1 regressions & corpus FPs (`#208`)**:
  - Narrowed GoatTracker `SID003` waveform range to `$10..$DF` so `$E0..$EF` (`WAVESILENT`) and `$F0..$FE` (`WAVECMD`) are no longer false-flagged as LFSR noise lockups.
  - Corrected Furnace chip IDs: `SID2` (`0xF0`, not `0xCC` K053260), added `C64 + PCM` (`0xE2`), `SID3` (`0xF5`), `5E01` (`0xF1`), `YM2612 XGM` (`0xDD`), `YM2612 XGM Extended` (`0xDF`), and fixed swapped `YM2612 DualPCM Extended` (`0xBD`) vs `DualPCM` (`0xBE`).
  - Lowered `MD005` SN76489 PSG tone floor from `A-2` to `A-0` (matching Furnace/DefleMask VGM ground truth), scoped `MD001` `17xx` scanning strictly to YM2612 channels, and tracked FM6 continuation notes when `cell.instrument is None`.
  - Fixed `GEN004` on BambooTracker (`.btm`: `inst_type == BTM_INST_ADPCM` -> `adpcm_sample_idx`, `BTM_INST_DRUMKIT` -> `drumkit[].sample_idx`) and Furnace (`.fur`: implicit sample `0` on INS2 sample-based instruments with omitted `SM`, opaque `legacy_raw` skip, removed `NESFeature.dpcm_map` `delta` misread).
  - Fixed `VT2SampleLine` attribute names (`noise_or_env_shift`, `volume_slide`) in `GEN002`.
- **NES driver compiler ground-truth parity (`#209`)**:
  - Aligned `famitone2` against compiled `text2data`: removed false `FT2005` tempo warning, updated `FT2007` row cap to `256` and added `MAX_SUB_SONGS = 17`, caught missing volume envelopes, forward `Bxx` jumps, `===` releases, DPCM channel notes & `KEYDPCM` outside `C-1..D-6`, `KEYDPCM` on `inst > 0`, and multi-step duty warnings.
  - Aligned `ggsound` against `ft_txt_to_asm.py`: expanded note range to `C-0..B-7` and instrument cap to `127`, rejected unsupported `Fxx` effects, `===` releases, Hi-Pitch macros (`KeyError: 3`), `> 256`-byte envelopes, and missing volume envelopes.
  - Aligned `famistudio` & `nes_hardware`: stopped mapping Furnace `0Cxx` (Note Retrigger) to FTM `Cxx` (Halt), allowed FTM `Cxx` halt while warning on `7xy` tremolo and 2A03 Pulse `Hxy`/`Ixy` sweep, fixed DPCM bank filtering (`depth == 1` only, skipped DMF PCM, unpadded final sample, `$C000-$FFF0` 16,369-byte / `$FFC0` start address limits), and split `NES004` Pulse (`A-1`) vs Triangle (`A-0`) floors.
- **Game Boy, GoatTracker & Arkos ground-truth parity (`#210`)**:
  - Updated `hugedriver` (`D01`/`B00` suggestion, 2-char Furnace/DMF GB effect normalization, `D00` no-op, `Dxx > 64`, `Bxx > n_orders`, Wave `Axy` Wave-RAM corruption, Wave `9xx >= 16` ROM OOB error, `7xx >= speed` skip, CH4 `NR43` clock shift 14 silence & `note_code >= 64` underflow).
  - Aligned `gt2_standard` against `gt2reloc` (illegal `$F0`/`$F8`/`$FE` wavecmds, pointers targeting `$FF` jumps, missing `$FF` table terminators, upgraded `GT2005` OOB pointers to `error`, `> 256`-byte packed patterns, and `MAX_INSTR`/`MAX_PATTROWS`/`MAX_SONGLEN`/`MAX_SONGS` caps) and `sid_hardware` (multi-chip SID channel scoping, PAL `B-7` 16-bit overflow, Furnace `C64Feature` & DMF `DMFC64Params` `SID003` checks).
  - Aligned `arkos_psg` against `AkgExporter`/`AkmExporter` (checked both `"digi"` and `"sample"`, `> 65,535`-byte single-sample error, `> 255` total + inline arpeggios error `PSG004`, and same-PSG shared R6 noise / R11-R13 hardware envelope conflict warnings `PSG005`).
- **HTML Report & CLI polish (`#211`)**:
  - Skipped the full-song row-activity fallback when `max_seconds=0.0` in `song_to_html()`, rendering an empty 0-second timeline.
  - Updated `pulseroll html --help` `--lint` wording to `(repeatable or comma-separated)`.

## [1.6.1] - 2026-12-17

Post-`v1.6.0` hardware/driver linter accuracy fixes (verified across 891 real compositions) and interactive HTML report functional, lazy-storage, and scalability fixes (`#201`–`#206`).

### Fixed
- **Linter false positives & dead checks (`#201`)**:
  - Fixed `LSDJ003` chain detection (`phrase is not None and phrase != 0xFF`), wired live phrase counting against `proj.phrases`, and isolated multi-subsong `.sav` chain/phrase/table/instrument checks per project.
  - Fixed `GEN004` unused-sample detection to inspect `FTMInstrument.dpcm_keymap`, `FurnaceInstrument.sample_map` (`SampleMapFeature`), `FurnaceInstrument.nes_dpcm` (`NESFeature`), Furnace sample macros, and BambooTracker ADPCM/drumkit bindings.
  - Cleared `Subsong.__init__`'s placeholder track `0` in `arkos/codec.py` and `arkos/song.py` to eliminate phantom `GEN003` unused-track warnings on valid `.aks` files.
  - Added blank fixed-slot filtering for `vt2` and `a2m` in `GEN002` and scanned all subsongs on song-wide instrument formats when linting a single subsong.
- **NES & Mega Drive / YM2612 linter accuracy (`#202`)**:
  - Replaced substring chip detection (`"nes" in c`, which matched `"genesis"` and `"snes"`) with exact Furnace chip-ID and DMF system-ID matching.
  - Normalized Furnace/DMF 2-char effects (`0B`, `0D`, `0F`), extended DPCM bank & multi-expansion checks to `.fur`/`.dmf`, added NES `$4013` 4,081-byte single-sample DPCM validation, and restricted 2A03 period checks to actual 2A03 Pulse/Triangle channels.
  - Switched `MD001` (FM6/DAC conflict) to chronological row-by-row iteration with exact FM6 channel resolution and restricted `MD005` (SN76489 `A-2` floor) strictly to SN76489 tone channels.
- **Game Boy `hugedriver` & `dmg_hardware` linter parity (`#203`)**:
  - Fixed `HUGE003` Wave CH3 `Cxx` nibble-swap decoding to match `hUGEDriver.asm` (flagging non-zero high nibbles with hardware-accurate `C00..C0F` guidance).
  - Removed the inverted `HUGE004` `length=0` "instant silence" warning (`(64 - 0)/256 s = 0.25s` is the longest DMG length) and fixed `UGESubpatternRow` attribute names (`jump`, `effect`).
  - Fixed `DMG001` octave conventions (`C-3`/`C-2` on UGE/LSDJ vs `C-2`/`C-1` on Furnace/DMF), Wave CH3 32.7 Hz floor, and multi-chip Furnace channel scoping.
  - Tightened `HUGE006` order count limit to an error at `>= 128` (8-bit `order_cnt = 2 * n_orders` wraps at 128).
- **Linter & CLI fixes (`#204`)**:
  - Fixed comma-separated `--target` / `--lint` CLI arguments in `_normalize_targets()`.
  - Updated `GT2003` to detect `$80`/`$40` no-hard-restart `gate_timer` flags and `SID003` to catch `$90..$FE` SID LFSR noise-lockup waveform combinations.
  - Fixed `FST004` to ignore constant repeated speeds (`[6, 6]`), extended `PSG001` multi-PSG detection to Furnace and VT2 TurboSound, added `LintReport.__str__()`, hardened `lint_song()` / `register_lint_target()` input validation, and updated `docs/index.md`.
- **HTML report functional & lazy-storage fixes (`#205`)**:
  - Added `xmlns="http://www.w3.org/2000/svg"` to all inline SVGs so multi-subsong `DOMParser` switching renders properly and zoom controls no longer throw `TypeError`, resetting tooltip/effect/zoom state on subsong switch.
  - Scoped LSDJ `.sav` instrument and wavetable cards to the selected subsong (and switched project asset blocks dynamically on multi-subsong `.sav` reports).
  - Read wavetable sparklines via non-mutating `_decoded_view()` so `to_html()` preserves lazy `UGEWave` / `LSDJWave` storage.
- **HTML report scalability & polish (`#206`)**:
  - Fixed piano-roll time-axis tick formatting (`0:00` instead of `0:00.`, clean `>= 100`-minute labels) and dynamic tick spacing on `> 14`-minute songs.
  - Honored `max_seconds` when sizing the piano-roll x-axis duration and SVG width.
  - Eliminated multi-megabyte HTML bloat by omitting duplicated `piano_roll_svg` from JSON on single-subsong reports and removing redundant per-rect `data-tip` copies alongside `<title>`.
  - Added configurable `max_notes` kwarg (`--max-notes` in CLI) with a visible truncation notice banner, styled `.badge.sev-err`/`.sev-warn`/`.sev-info`, stripped XML non-characters `\ufffe`/`\uffff`, validated `title`, and fixed `theme="auto"` first-click toggling.

## [1.6.0] - 2026-12-16

Hardware & sound-driver constraint linting (`#123`), self-contained offline interactive HTML song reports (`#124`), and `v1.5.1` follow-up polish (`#199`).

### Added
- **Hardware & sound-driver constraint linter (`#123`)**:
  - Added pure-Python `pulseroll.lint` (`lint_song()`, `check_driver()`, `Song.lint()`, `list_lint_targets()`, `register_lint_target()`, `LintReport`, `LintDiagnostic`, `LintLocation`, `LintTargetInfo`, `LintSeverity`) with deterministic sorting, JSON/text formatting, diagnostic caps, and runtime custom target registration.
  - Shipped **12 built-in constraint profiles** covering universal structural hygiene (`general`), NES drivers & hardware (`famitone2`, `ggsound`, `famistudio`, `nes_hardware`), Game Boy (`hugedriver`, `lsdj_sram`, `dmg_hardware`), Mega Drive / Genesis (`ym2612_psg`), C64 SID (`gt2_standard`, `sid_hardware`), and multi-PSG (`arkos_psg`).
  - Added `pulseroll lint` CLI subcommand (`--target`, `--include-general`, `--strict`, `--subsong`, `--max-diagnostics`, `--list-targets`, `--json`) returning exit code `0` on pass, `1` on errors (or warnings with `--strict`), and `2` on CLI/load errors for CI and Makefile pipelines.
- **Self-contained offline interactive HTML song report exporter (`#124`)**:
  - Added `pulseroll.html_report` (`song_to_html()`, `export_html_report()`, `Song.to_html()`, `Song.save_html()`) generating a single portable, strictly XSS-safe, zero-external-asset `.html` report across all 13 chip-tracker formats.
  - Includes song overview & exact timing/loop summary cards, interactive subsong switching, inline SVG piano roll timeline (with channel toggles, zoom controls, hover tooltips, loop marker, and automatic row-activity fallback for unpitched songs), annotated pattern & order-list inspector with hover/click `decode_effect()` popovers, searchable instrument/wavetable/sample cards with inline SVG wavetable sparklines, light/dark/auto themes, and optional embedded lint report panels (`include_lint`).
  - Added `pulseroll html` CLI subcommand (`-o`, `--subsong`, `--title`, `--theme`, `--lint`, `--max-loops`, `--max-seconds`, `--no-piano-roll`, `--no-patterns`, `--no-instruments`).

### Fixed
- **v1.5.1 follow-up polish (`#199`)**:
  - Switched Arkos AT2 negative arpeggio splitting (`_split_signed_arpeggio`) to Euclidean floor division (`divmod(value, 12)`) so `primaryArpeggioNoteInOctave` / `secondaryArpeggioNoteInOctave` stay strictly in `0..11` when saving to AT3 XML (matching official Arkos Tracker 3 `InstrumentDeserializerAt2.cpp`).
  - Added defense-in-depth per-bank `instrument_type` validation inside `serialize_uge_bytes()` to reject in-place bank mutations before writing `.uge` binary files.

## [1.5.1] - 2026-12-16

Post-`v1.5.0` ground-truth parity, API consistency, security hardening, and documentation hotfix release for **Arkos Tracker (`.aks`)**, **hUGETracker (`.uge`)**, and **LSDJ** (`#190`–`#197`).

### Fixed
- **Arkos Tracker 3 XML serialization compliance (`#190`)**: Emitted official AT3 `<trackIndexes><trackIndex>…</trackIndex></trackIndexes>` wrappers, structured `<transpositions><transposition><channel>…</channel><value>…</value></transposition></transpositions>`, `<type>sample</type>` for digi instruments, and epoch-millisecond `<creationDateMs>` / `<modificationDateMs>` timestamps while keeping legacy/tolerant parsing for both layouts.
- **Arkos Tracker 2 legacy XML import (`#191`)**: Decoded `<aks:sampleData8bitsUnsignedBase64>` and `<aks:volumeRatio>` on AT2 sample instruments, preserved 1-based `<aks:number>` instrument slots (remapping sparse gaps and `event_tracks`), swapped primary/secondary pitch on `hardOnly`/`hardToSoft` PSG cells, and cleared instruments on AT2 `pitchGlide` cells carrying both note and instrument.
- **Arkos Tracker playback, MIDI & note-event parity (`#192`)**: Normalized RST note-off to lowercase `"off"`, aligned MIDI pitch directly to AT3 semitone numbering (`C-4 = 48`, `A-5 = 69`) without dropping high notes `116..127`, detected bare-note AT3 legato transitions in `iter_note_events()`, applied `R0` inverted volume (`15 - param`) in MIDI velocity, and resolved AT3 `<linkedTrackIndex>` references on channel, speed, and event tracks.
- **Arkos Tracker API, mutators & export (`#193`)**: Preserved slot `0` (`Empty`/RST sentinel) and remapped `event_tracks` in `remove_unused_instruments()`, aligned `Song` class attributes (`FILE_EXTENSIONS`, `MIN_VOLUME=None`, `MAX_VOLUME=None`, `MAX_INSTRUMENTS=1024`, `MAX_SEMITONE=127`, `ALLOWED_SPECIAL_NOTES`, `_EFFECT_DECODER`), grew `sub.n_rows` and tracks in `insert_order(..., height=...)`, synchronized Arkos track pools and patterns in `remove_unused_tracks()`, accepted `"left"`/`"center"`/`"right"` PSG mixing outputs, exported `ArkosAutoSpread`, preserved cell `extra_fields` and track metadata, deduplicated `ArkosSubsong` fields in `to_dict()`, and omitted `pcm_u8` when `include_buffers=False`.
- **hUGETracker Wave CH3 MIDI velocity & damage detection (`#194`)**: Implemented hardware-faithful Wave CH3 `Cxx` nibble-swap quantization (`>=0xA0 -> 127`, `>=0x50 -> 64`, `>0 -> 32`, `0 -> 1`) and fixed `is_damaged_uge()` v6 instrument stride (`1385` bytes) plus v0–v2 mixed-bank size checks.
- **hUGETracker instrument banks, legacy migration & playback parity (`#195`)**: Mapped `get_used_instruments()` across all 45 channel-typed slots (`0..14` Duty, `15..29` Wave, `30..44` Noise), converted v0–v3 CH4 noise notes to v4+ indices (cloning shared patterns safely), skipped `format_version` in `diff()` and cleared migrated `noise_macro`, remapped `_raw_cell_volumes`/`_pattern_key_order` in `remove_unused_tracks()`, replaced `is_valid_uge()` double-parse with fast structural validation, and aligned `hUGEDriver.asm` edge cases (`700` suppresses note, `F00` = 256 ticks, `Dxx`+`B00` preserves `Dxx` target row, `300` tone-porta legato, `decode_uge_effect` `B00`/`D00`, Duty/Noise length `<= 63`, `UGESubpatternRow` hex validation).
- **Security & fuzzing hardening (`#196`)**: Blocked XML DTD/ENTITY/ExternalEntityRef declarations at the Expat parser level across UTF-8 and UTF-16 encodings, propagated `max_decompressed_bytes` through `loader.py` and `probe.py` (`probe_bounded`) including double-wrapped `.aks.gz`, caught `LookupError`/`OverflowError` in XML/int parsing, clamped highlight spacing to `<= 255`, and rejected out-of-range `<trackIndex>65536</trackIndex>`.
- **Docs & `#188` follow-up polish (`#197`)**: Updated `docs/usage.md` and `README.md` for all 13 formats (`UGESong`, `ArkosSong`, `UGEWave`), renamed `all_11_formats` to `all_13_formats` in `tests/test_oracle.py`, updated `pyproject.toml` `liblsdj` marker description, unconditionally cleared `LSDJSong._active_project` on `remove_subsong(0)`, and corrected the `0x0FF0` bookmark offset in `tests/test_v150_polish.py`.

## [1.5.0] - 2026-12-16

Modern retro & multi-PSG expansion adding full native **hUGETracker (`.uge`)** v0–v6 Game Boy / GB Studio support (`#118`) and **Arkos Tracker 2/3 (`.aks`)** multi-PSG AY-3-8912 / YM2149F support (`#120`), bringing `pulseroll` to **13 supported chip-tracker formats**, alongside `v1.4.1` follow-up polish (`#188`).

### Added
- **hUGETracker (`.uge`) format support (`#118`)**:
  - Added `UGESong` supporting all historical format revisions `v0`–`v6` with automatic legacy migration (v0–v2 15-instrument banks and 33-byte waveforms, v3–v5 45-instrument banks, v4–v5 6-byte noise macros to v6 subpatterns, v0–v1 missing routines) and canonical `v6` serialization with bit-for-bit save stability.
  - Preserved all 4 Game Boy DMG channels (`Duty 1`, `Duty 2`, `Wave`, `Noise`), 3 × 15 channel-typed `UGEInstrument` banks with v6 64-row `UGESubpatternRow` tables, 16 × 32-nibble 4-bit `UGEWave` wavetables, 16 custom assembly/GBDK routine strings, and DMG VBlank (`59.73 Hz`) vs hardware timer-divider (`4096 / ((0xFF - divider) + 1) Hz`) playback clocks.
  - Wired Game Boy effects `0xy`–`Fxy` (`B00` next-order break, 1-based `Bxx` order jump, 1-based `Dxx` row break, `Fxx` speed, `7xx` note delay, `Exx` note cut, `3xx` tone portamento, `Cxx` duty/noise/NR32 wave volume) across timing simulation, `get_loop_info()`, `iter_note_events()`, `to_midi()`, `to_dict()`/`to_json()`, `diff()`, and all 6 CLI subcommands.
- **Arkos Tracker 2/3 (`.aks`) multi-PSG format support (`#120`)**:
  - Added `ArkosSong` and `ArkosSubsong` supporting both Arkos Tracker 2 legacy (`formatVersion 1.x`, `<aks:song>`) and Arkos Tracker 3 modern (`formatVersion 3.0`, `<song>`) XML schemas in either plain UTF-8 XML or ZIP-compressed `.aks` containers, writing canonical AT3 `3.0` XML (or deterministic ZIP via `compressed=True`) with strict anti-XXE / DTD / ENTITY rejection.
  - Supported arbitrary multi-PSG configurations (`ArkosPSGConfig`, `3 * N` channels with AY-3-8912 / YM2149F clock/reference/mixing metadata), multi-subsong management (`add_subsong()`, `remove_subsong()`), variable per-position heights (`1..256`), per-channel linker transpositions (`OrderMatrix` native transposes), sparse `speed_tracks` and `event_tracks`, PSG and base64 8-bit PCM digi `ArkosInstrument` / `ArkosSampleData` (with `SampleBuffer` bridge), and song-global `ArkosArpeggio` and `ArkosPitchTable` expressions.
  - Encoded all 17 Arkos Tracker effects losslessly up to full 12-bit (`0x000..0xFFF`) logical values via 2-character codes (`arkos_effect()` / `decode_arkos_effect()`), honoring `speed_tracks` swing/tempo changes, `pitchGlide`/`legato` transitions, `volume` MIDI velocity, and linker transposes across timing, timeline, MIDI, JSON, diff, and CLI inspection.

### Fixed
- **v1.4.1 follow-up polish (`#188`)**:
  - Fixed `liblsdj` C oracle ctypes signature in `tests/test_oracle.py` (passing `NULL` allocator as 3rd argument and setting `uint16` tempo return type).
  - Scoped default `pulseroll instruments <multi-project.sav>` usage reporting (without `--subsong`) to `song.current_subsong` (working RAM) instead of unioning independent archived banks.
  - Cleared dangling `LSDJSong._active_project` references in `remove_subsong(0)`, fixed 3-character ASCII alignment for high KIT/NOISE octaves, and folded extreme high-octave melodic/WAVE kick notes (`> MIDI 127`) down by octaves into `116..127`.
  - Hardened `_might_be_lsdj_head()` against plain ASCII/JSON/SQLite/ZIP/XML false positives at 4 KiB while still accepting `.sav` streams with zeroed bookmarks or high KIT/NOISE notes.
  - Strengthened `VT2Song._supports_single_pass_export()` subclass guard to check `iter_note_events` and `_combine_loop_outcome` overrides.
  - Updated `README.md` and `docs/timing.md` for Furnace `v232` `INFO`, `v139+` 1-slot vs pre-`v139` 2-slot `09xx`/`0Fxx`, `FFxx` row duration, and `LIBLSDJ` oracle invocation.

## [1.4.1] - 2026-12-16

Post-`v1.4.0` LSDJ binary parity, MIDI/musical fidelity, asynchronous timing, flashcart ergonomics, CLI/JSON multi-project `.sav` export, and non-LSDJ follow-up fixes (`#177`–`#184`).

### Added
- **LSDJ `.sav` flashcart ergonomics (`#182`)**: Added `LSDJSong.load_project_to_working_memory(slot)` and `LSDJSong.set_working_song(source, *, subsong=None, active_project=None)` for live Game Boy SRAM working-memory management.
- **CLI inspection enhancements (`#183`)**: Added `--subsong` to `pulseroll info`, displayed `(working RAM)`, SRAM block usage (`used/191`), active slot, and per-slot version/block diagnostics on LSDJ `.sav` banks, and rendered `PU1 | PU2 | WAV | NOI` channel headers without a dead `--` volume column in `pulseroll tracks` / `LSDJSong.to_ascii()`.

### Fixed
- **LSDJ MIDI & musical fidelity (`#177`)**: Fixed the +1 octave MIDI pitch offset (`C-3 = MIDI 36`, `C-5 = MIDI 60`, `A-5 = MIDI 69`); honored `inst.transpose == False`, KIT non-transposition, and signed global `song.transposition`; folded high KIT/NOISE note bytes into playable MIDI `36..83` instead of dropping hits; wired `LSDJSong._extract_midi_velocity()` into `midi.py` with hardware-faithful Game Boy NR32 wave/kit volume mapping (`0x20`/`0xA8` = 100%, `0x40` = 50%, `0x60` = 25%, `0x00` = mute); defaulted LSDJ SMF tempo to `song.tempo` with Track 0 `0x51` tempo-map changes on `Txx`; named MIDI tracks `PU1`/`PU2`/`WAV`/`NOI`; and reset pitchwheel to center (`8192`) on non-slide notes following `Pxx`.
- **LSDJ binary parity vs `liblsdj` (`#178`)**: Fixed swapped L/R panning bits (`1=left`, `2=right`), prevented v16+ wave/synth nibble clobber, added `"fold"` synth distortion and `"drum"` PLV speed, restored KIT vibrato encoding and `kit_length2` (byte 11), enforced v11–v12 3-bit ADSR speeds vs v13+ 4-bit speeds, preserved `0x3EA1` bit 7 phrase sentinel, preserved `< v5` synth `raw[2]` upper nibble, rejected `< v6` `wave_speed > 16`, rejected `bool` in 4-bit wavetable encoding, and preserved unknown future command bytes `>= 24` losslessly via `#XX`.
- **LSDJ empty song memory & fresh editing (`#179`)**: Corrected `make_empty_song_bytes()` default wave (`LSDJ_DEFAULT_WAVE`, shrinking empty `.lsdsng` files to 2 blocks / 1,033 B), canonical default instruments, 64-byte `0xFF` bookmarks (`0x0FF0..0x1030`), and 42 × 4-byte speech word names (`C 2 `..`F 5 `); made `LSDJSong().get_cell(0, 0, 0)` and `LSDJSong().set_cell(0, 0, 0, ...)` work on fresh empty songs with automatic chain/phrase wiring.
- **LSDJ asynchronous channel timing guard (`#180`)**: Guarded `LSDJSong._simulate_playback_rows()` against multi-hour LCM blowups on slightly-asynchronous real LSDJ songs while preserving exact cycle detection on synchronous songs and small intentional polyrhythms (and supporting `max_loops > 1`).
- **LSDJ probing, `.sav` dispatch, and compression hardening (`#181`)**: Eliminated the 64 MiB stream-buffering regression on non-LSDJ files (`_might_be_lsdj_head` now short-circuits at <= 4 KiB while detecting even full non-zero `.sav` banks); moved `.sav` to `ambiguous_extensions` so non-LSDJ `.sav` files (Pokemon/Zelda) return `None` from `detect_format()` and raise clear `.sav` errors on `LSDJSong.load()`; rejected ASCII control characters in project names; rejected invalid `0xE0` opcodes and trailing garbage blocks after EOF; and switched `probe_lsdj()` to lightweight `.sav` header/BAT/block-chain validation.
- **LSDJ mutators, `save()`, `_coerce_effect()`, and `bank_info()` (`#182`)**: Overrode `remove_unused_tracks()`, `remove_unused_instruments()`, `add_subsong()`, and `remove_subsong()` on `LSDJSong` to keep chains/phrases/64-slot banks/projects synchronized; inferred `container_format` from `.sav`/`.lsdsng` destination suffixes in `save()`; validated `_coerce_effect()` against the target `subsong`'s `format_version`; prevented `bank_info()` from crashing on over-capacity (`> 191`/`> 240` block) banks; honored `start_row > 0` in `set_order()`; and validated `instruments`/`wavetables` setter lengths and types.
- **Multi-project `.sav` CLI & `to_dict()` export (`#183`)**: Switched `pulseroll instruments --subsong N` and `song_to_dict(subsong=N)` to the target subsong's assets/metadata, exposed `LSDJInstrument.instrument_type` as `kind`, and emitted per-subsong project assets/metadata under `subsongs[i]` on full `.sav` `to_dict()` exports.
- **Non-LSDJ polish & 11-format docs (`#184`)**: Decoupled DMF v17 Game Boy `_legacy_gb_snapshot` via `dataclasses.replace(gb_params)`; aligned Furnace `v139+` 1-slot `09xx`/`0Fxx` writes to slot `0` without expanding to 2 slots while preserving pre-`v139` 2-slot `[speed1, speed2]` wire speeds; fixed the `export.py` single-pass guard (`or` -> `and` via `Song._supports_single_pass_export()`); updated `docs/usage.md`, `docs/index.md`, and `docs/timing.md` for all 11 formats and Furnace `FFxx` duration; and extended `tests/test_oracle.py` with LSDJ fixtures and optional `liblsdj` C oracle parity.

## [1.4.0] - 2026-12-16

Game Boy flagship format release adding full native Little Sound DJ (LSDJ) `.lsdsng` and 128 KiB `.sav` flashcart bank support (`#117`), alongside `v1.3.1` and `v1.3.3` follow-up polish (`#157`, `#175`).

### Added
- **Little Sound DJ (`.lsdsng` & `.sav`) format support (`#117`)**:
  - Added `LSDJSong` supporting both single compressed `.lsdsng` project files and full 128 KiB `.sav` Game Boy SRAM flashcart banks (working memory as `subsongs[0]` plus up to 32 archived compressed projects as `subsongs[1:]`) with automatic detection, two-stage probing, and lossless round-trip serialization across format versions `v0`–`v22+`.
  - Implemented pure-Python LSDJ 512-byte RLE / special-action block compression & decompression (`0xC0`, `0xE0`, `0xF0` default wave, `0xF1` default instrument, block switching, `0xFF` EOF) hardened against truncated tokens, output overflows, out-of-range jumps, cross-slot ownership violations, and cyclic `.sav` block chains.
  - Preserved LSDJ's native Song (256 × 4) → Chain (`LSDJChain`, 128 × 16 phrase+transpose) → Phrase (255 × 16 shared pool) hierarchy alongside projected `OrderMatrix` access, 64 format-native `LSDJInstrument` definitions (Pulse, Wave, Kit, Noise across v3–v22+ bit layouts), 16 `LSDJSynth` wave-channel softsynths, 256 lazy 4-bit `LSDJWave` wavetables, 32 16-step `LSDJTable` macro tables, and 32 16-step grooves.
  - Added Game Boy DMG timing & playback simulation (`bpm * 0.4` Hz across `40..295` BPM, `Txx` tempo, per-channel `Gxx` grooves, `H0y` next-phrase hop, `Hxy` phrase loop, `HFF` halt, `Dxx` delay, `Kxx` kill, `Lxx` legato/slide, and `Pxx` pitch bend) integrated with `get_loop_info()`, `iter_note_events()`, `to_midi()`, `to_dict()`/`to_json()`, `diff()`, and all 6 CLI subcommands.
  - Added `.sav` flashcart bank diagnostics & project management (`bank_info()` returning `LSDJBankInfo`/`LSDJProjectSlot` with 191-block used/free counts, `get_project()`, `get_subsong_as_lsdsng()`, `import_project()`, `remove_project()`, `to_lsdsng_bytes()`, `to_sav_bytes()`) plus standalone portable patch export/import (`export_instrument()`/`import_instrument()`, `export_table()`/`import_table()`, `export_wavetable()`/`import_wavetable()`).

### Fixed
- **v1.3.1 follow-up polish (`#157`)**: Deduplicated shared-matrix `pulseroll timing --discover` hidden subsongs per subsong on AHX/HVL; replaced unpicklable local closures in `DMFWavetable` with a picklable `_DMFWaveDecoder` dataclass and added `__getstate__`/`__setstate__` on `BTMADPCMSample` so all bundled fixtures pickle cleanly; added Atari Lynx and Y8950/Y8950-Drums MIDI volume ceilings on `FurnaceSong` and rightmost-wins pitch-bend extraction across `FTMSong`, `FurnaceSong`, `DMFSong`, and `BambooTrackerSong` (plus clarified continuation-row behavior in `song_to_midi()`); handled `BrokenPipeError` cleanly on `pulseroll --help`/`--version`; enabled single-pass export on single-chip `VT2Song`; and documented `pulseroll tracks --second-chip` in `docs/usage.md`.
- **v1.3.3 follow-up polish (`#175`)**: Repaired `< 4`-byte `ADIR` payloads in Furnace `INFO` serialization; allowed editing legacy DMF v17 Game Boy `vol_macro.values` without false `FormatError` while rejecting v17 `vol_macro` + v24+ feature conflicts; guarded Furnace `_can_init_two_slot_from()` against odd-step slot-parity inversion and aligned 3+ slot `0Fxx` writes to slot `0` (matching Furnace 0.6.8.3); and bumped edited legacy Furnace `< 119` songs to the minimum compatible milestone version (checking `< 51` pattern names and `< 96` `virtual_tempo` across all subsongs).

## [1.3.3] - 2026-12-16

Ground-truth follow-up fixes for `v1.3.2`: 100% bit-exact Furnace `.fur`/`.ftm` WAV parity, live oracle suite fixes, remaining `steady_state_loops=True` timing edge cases, and Furnace `INFO` / DMF v17 writer hardening (`#169`–`#173`).

### Fixed
- **Furnace (`.fur`) `INFO` version preservation & compatibility guards (`#169`, `#172`, `#173`)**: Preserved loaded `INFO` `format_version` (`37..238`) across default `save()`/`to_bytes()` whenever all song features fit losslessly (fixing bit-exact WAV parity across `v55` and `v127–v231` Furnace modules while keeping `232` for fresh and `INF2`-downgraded songs); padded `_encode_patr()` to `sub.n_rows` when `track.n_rows < sub.n_rows`; restricted `_chip_to_legacy_u8()` to official Furnace `0.6.8.3` single-system chip IDs so compound legacy IDs (`0x02`, `0x08`, `0x42`, `0x43`, `0x46`) and all 12 post-`0.6.8.3` chip IDs upgrade to `INF2`; prevented `_cflg_to_legacy_compat()` from clamping out-of-range integer `CFLG` values; and enforced strict `FormatError` validation on explicit legacy `to_bytes(format_version=...)` calls (including multi-subsong `< v95` and version-gated `INFO` fields).
- **FamiTracker empty `DPCM SAMPLES` preservation & oracle suite (`#170`)**: Tracked `_had_dpcm_samples_block` on `FTMSong` load so untouched round-trips preserve empty `DPCM SAMPLES` presence (achieving bit-exact WAV parity on both `ftm_0440_classic.ftm` and `.dnm` modules without `DPCM SAMPLES`); fixed constructors, fixture paths, `-noreport -nostatus` CLI flags, and null-slot `ADIR` handling in `tests/test_oracle.py`, plus added an always-on builder/fixture smoke check.
- **Timing `steady_state_loops=True` edge cases (`#171`)**: Promoted 1-speed non-groove Furnace songs that merge into 2-slot mode via paired `09xx+0Fyy` before any diverging unpaired `09`/`0F` (eliminating the `fursuits_for_the_suspiciously_rich_MSM5232.fur` phantom intro), and marked 3+ slot constant Furnace speeds as `slot_parity_sensitive=True` when `09`/`0F` modifies slots 0–1 (preserving exact `groove_step % N` cycle periods).
- **DMF v17 mixed Game Boy instrument guard (`#173`)**: Rejected Game Boy DMF modules mixing legacy v17 `vol_macro` instruments with custom v18+ `DMFGBParams` with `FormatError` instead of silently resetting `DMFGBParams` on save.

## [1.3.2] - 2026-12-16

External ground-truth compatibility, round-trip audio parity, timing accuracy, concurrency, and oracle-testing release (`#158`–`#167`).

### Fixed
- **Furnace (`.fur`) stable `v232` `INFO` serializer (`#158`)**: `FurnaceSong.to_bytes()` / `save()` now defaults to stable Furnace 0.6.8.3 `INFO` (`format_version=232`, `INFO` + `SONG` + `FLAG` + 3 valid `ADIR` blocks + `INS2` + `WAVE` + `SMP2` + `PATN`), preserves `< 127` versions with `PATR` when legacy `INST` blocks are present, fixes `chanShow` bit polarity, preserves full historical compatibility-flag defaults in `CFLG` <-> `INFO`, and automatically upgrades to `INF2` (`v245`/`v246`/`v248`) only when `INF2`-only features are present (or when `FurnaceSong.to_bytes(format_version=...)` explicitly requests `>= 241`).
- **FamiTracker / 0CC / Dn-FamiTracker (`.ftm`/`.0cc`/`.dnm`) codec parity (`#159`, `#160`, `#161`)**: Corrected effect wire IDs `33..44` (`L=33`, `O=34`, `T=35`, N163 `Z=36`, FDS `E=37`/`Z=38`, S5B `W=39`, VRC7 `H=40`/`I=41`, `==42`, `K=43`, `N=44`) with vanilla 0.5.0b (`0x0450`) remapping and chip-aware decode/encode preserving colliding IDs via `#XX`; preserved upper octave bits of NES 2A03 Noise notes across all 96 linear `(note_val, octave_val)` values using bank-qualified `"<P>-#<bank>"` notation (`0-#..F-#` and `0-#1..F-#5`); omitted empty `DPCM SAMPLES` blocks when `song.samples` is empty; preserved `dpcm_keymap` entries with `smp == 0` and non-default `pitch`/`delta`; and preserved vanilla 0.5.0b (`variant="ftm"`, `PARAMS` v8 + `HEADER` v4) across round-trips without mutating to `0cc`.
- **Furnace `FFxx` halt duration (`#162`)**: Changed Furnace `FFxx` halt event from `arg=1` (0 ticks) to `arg=0` so the halting row plays its full row duration before stopping at the end of the row (matching Furnace 0.6.8.3; FamiTracker `C00` remains `arg=1`).
- **Timing steady-state canonicalization (`#163`)**: Canonicalized constant speed tuples `(s, s)` to `(s,)` and groove phase to `0` when slot parity cannot be observed (`TimingSetup.slot_parity_sensitive`), eliminating phantom intros and spurious 2× loop doubling on odd-length constant-speed songs while preserving exact phase parity for asymmetric swing and unpaired `09xx`/`0Fxx` mutations; clarified `Song.get_duration()` vs `get_loop_info()` docstring semantics.
- **AdLib Tracker II (`.a2m`) trailing `0x80` order-table wrap (`#164`)**: Restored AdLib Tracker II / AdPlug order-table wrap semantics so reaching the end of the order table (or jumping into trailing `0x80` slots) wraps cleanly to order `0` with `loops=True`, `termination_reason="order_wrap"`, and accurate `max_loops > 1` rollout.
- **BambooTracker, Vortex Tracker II, and DefleMask replayer parity (`#165`)**: Fixed BambooTracker `0F 00` (`speed=1`, groove disabled), ignored out-of-range `0Bxx` and `0Dxx`, and matched sequential same-row `0B`/`0C`/`0D` override order; corrected Vortex Tracker II omitted `IntFreq=` default (`DEFAULT_VT2_INT_FREQ`) to Pentagon 128K `48_828` mHz (`48.828 Hz`); and preserved legacy DefleMask `< v18` Game Boy software volume macros (`vol_macro`) across load and v17 save round-trips.
- **Thread-safe startup registration (`#166`)**: Guarded `_ensure_builtins_registered()` in `pulseroll.probe` and `pulseroll.instruments` with re-entrant locks (`threading.RLock`) and post-registration visibility so concurrent first-call `load_song()` / `probe_file()` calls never race.

### Added
- **External ground-truth oracle test tier (`#167`)**: Added `tests/test_oracle.py` (`@pytest.mark.oracle`) verifying Furnace CLI bit-exact PCM WAV SHA-256 and timing parity (`.fur`, `.ftm`/`.0cc`/`.dnm`, `.dmf`), expanded `hvl2wav` oracle checks in `tests/test_golden_fixtures.py` to assert bit-exact PCM WAV SHA-256 parity, and added independent `mido` SMF Type 1 validity and duration checks across all 10 formats.

## [1.3.1] - 2026-12-15

Audit fixes and performance improvements for `v1.3.0` SMF MIDI export, structured dict/JSON export, inspection CLI, and docs/packaging hygiene (`#152`, `#153`, `#154`, `#155`).

### Fixed
- **SMF MIDI export (`#152`)**: Added chip-accurate `_normalize_midi_volume()` ceilings on `FurnaceSong` and `DMFSong` (preventing quiet FM channels from being auto-gained to 100%), replaced global `"P"`/`"E5"` effect matching with format-aware persistent `_extract_midi_pitch_bend()` hooks (`FTMSong` `Pxx`, `FurnaceSong`/`DMFSong` `E5xx`, `BambooTrackerSong` `0Pxx`), enforced the SMF 1.0 4-byte VLQ limit (`<= 0x0FFFFFFF`) and 65,535 track-count limit with `ValueError`, emitted `FF 21 01 <port>` MIDI Port meta-events when exporting `> 15` channels, and removed the unreachable `us_per_beat` dead guard.
- **Structured dict/JSON export (`#153`)**: Removed internal lazy-cache fields (`is_decoded` and `_pending`-dependent branching) from `SampleBuffer` / `Wavetable` export so read-only `.data` access never alters `to_dict()`/`to_json()` output; sanitized float `array.array` `NaN`/`inf` elements and coerced `IntEnum`/`StrEnum` values & keys to plain `int`/`str`; fixed VT2 TurboSound `"AY-3-8910 #2"` chip labels, stopped duplicating timing/note events inside auxiliary `format_metadata["second_chip"]`, and shared a single `_LoopTracker` pass when both `include_timing` and `include_note_events` are enabled; skipped AHX/HVL `track_pool` hollow stubs.
- **Inspection CLI (`#154`)**: Resolved 0-based cell slots via polymorphic `_instrument_slot()` / `_sample_slot()` on sparse/1-based formats (`FTMSong`, `BambooTrackerSong`, `RADSong`, `VT2Song`) and added `FurnaceInstrument.type` to `instruments` kind output; hardened `probe -r` to skip broken symlinks/FIFOs and record per-file `OSError` entries without aborting directory batches; flushed `sys.stdout` and redirected fd 1 to `os.devnull` on `BrokenPipeError` for clean exit `0` with empty stderr; eliminated O(M²) redundant simulations in `pulseroll timing` on shared-`OrderMatrix` formats (AHX/HVL); and unified VT2 TurboSound chip labels plus `--second-chip` / dual-chip rendering in `pulseroll tracks`.

### Changed
- **Performance, architecture & docs (`#152`, `#155`)**: Switched `midi.py` channel grouping to compact tuples with channel popping, inline VLQ encoding, and `operator.itemgetter` sorting; replaced scattered `getattr(song, "second_chip", ...)` checks and `cli.py`'s duplicated filtered ASCII renderer with polymorphic `Song` hooks (`_song_chips`, `_auxiliary_song`, `_midi_stream_source`, `_render_ascii_orders`); switched `pulseroll/__init__.py` to PEP 562 lazy `__getattr__` exports (~3× faster CLI cold-start); switched `song_to_midi`/`save_song_midi` signature defaults to clean literals for Sphinx; and closed `v1.3.0` test & typing coverage gaps.

## [1.3.0] - 2026-12-15

Structured dict/JSON export, pure-Python Standard MIDI File (SMF Type 1) export, and a lightweight zero-dependency read-only inspection CLI (`#86`, `#89`).

### Added
- **Structured dict & JSON export (`#86`)**: Added `Song.to_dict()`, `Song.to_json()`, `song_to_dict()`, `song_to_json()`, and `DICT_SCHEMA_VERSION` (`"1.0"`) in `pulseroll.export`, exporting schema-versioned, deterministic, RFC 8259 JSON-compatible representations of song metadata, chips, subsongs, order matrices, tracks, instruments, wavetables, samples, and optional simulated timing (`LoopInfo`) and note events (`NoteEvent`) across all 10 formats (including recursive `VT2Song.second_chip` export) while preserving sparse `Track` storage and lazy `_pending` sample/wavetable buffers.
- **Standard MIDI File (SMF Type 1) export (`#86`)**: Added `Song.to_midi()`, `Song.save_midi()`, `song_to_midi()`, and `save_song_midi()` in `pulseroll.midi` (plus `include_second_chip` support on `VT2Song`), implemented in pure Python stdlib on top of `Song.iter_note_events()` so tempo changes, grooves, virtual tempo, transposes, note cuts/delays, and loop horizons translate faithfully to MIDI ticks. Emits one named MIDI track per chip channel (avoiding GM percussion channel 9), optional Program Change (`0xCn`), Volume CC7 (`0xBn 07`, including YM2608 FM attenuation normalization on BambooTracker) or Note-On velocity fallback, and optional fine-pitch Pitch Bend (`0xEn`).
- **Lightweight read-only inspection CLI (`#89`)**: Added `pulseroll.cli` (`python -m pulseroll` and `[project.scripts]` console script `pulseroll`) with six stdlib-only subcommands — `probe`, `info`, `timing`, `instruments`, `tracks`, and `diff` — supporting machine-readable `--json` output, recursive directory probing, order/channel ASCII filtering, and clean exit codes (`0` ok, `1` diff/unmatched, `2` error).

## [1.2.4] - 2026-12-15

Surgical follow-up fixes for `v1.2.3` skip-parsers, Furnace 2-slot timing `state_key`, VT2 TurboSound dual-chip edge cases, stream-sniffing edge cases, and docs/shim polish (`#148`, `#149`).

### Fixed
- **GoatTracker & RAD skip-parser parity (`#148`)**: Truncated GoatTracker `_scan_gt2_variant` header strings at the first embedded NUL byte (matching `read_fixed_str(strip_nul=True)`) and dropped dead `GTS2` speed-table interning; validated RLE-expanded RAD descriptions against `_MAX_DESC_BYTES` in `_scan_rad_raw` and aligned duplicate empty riff ID rejection across `_scan_rad_raw` and `_parse_rad_raw`.
- **Furnace 2-slot `state_key` (`#148`)**: Keyed steady-state cycle detection on effective two-slot mode (`speed_count >= 2 or seen_09`) and pre-scanned `09xx` before updating `speed_count`, eliminating phantom intros on 2-slot swing songs and same-row `0F`+`09` rows.
- **VT2 TurboSound dual-chip edge cases (`#148`)**: Checked `sub1.start_order == sub2.start_order` in `_chips_share_identical_timing()`, set `clamp_song_end` whenever `max_seconds` did not actually cap the horizon, checked `second_chip` for `has_notes` on hidden subsongs while forwarding `max_steps`, and replaced `round()` merge keys with exact integer-tick / epsilon-aware streaming merge to eliminate float tie-breaking drift at `48828 mHz`.
- **Stream sniffing & oversized non-seekable streams (`#149`)**: Handled `[Module]` split across the 4096-byte peek boundary in `_might_be_vt2_head()`, propagated `item_label` in oversized stream error messages (`"Instrument file..."` vs `"Module file..."`), and retained already-read prefix bytes on oversized non-seekable streams so `detected_format`/`loader` match seekable streams.

### Changed
- **Docs & dead-code cleanup (`#149`)**: Fixed 2 Sphinx cross-references on `VT2Song`, updated benchmark operation counts in `README.md` and `benchmarks/README.md`, removed dead `_LoopTracker` methods and the legacy `outcome_out` parameter from `timing.py`, and added unit coverage for dense `Track._peek_fast()`.

## [1.2.3] - 2026-12-15

Bug fixes, architectural unification, and substantial performance & memory optimizations across the simulation, timeline, analysis, and probing layers (`#141`, `#142`, `#143`, `#144`, `#145`, `#146`).

### Fixed
- **VT2 TurboSound dual-chip discovery & synchronization (`#141`)**: Preserved Chip 1's `visited_orders` namespace in `_combine_loop_outcome()` (preventing `discover_subsongs()` crashes and false unreachable orders when Chip 2 differs in length or speed), checked `second_chip` for `has_notes`, returned immediately on `iter_note_events(max_seconds=0.0)` before pre-passes, normalized horizon-clamped notes to `end_reason="song_end"` when `max_seconds=None`, harmonized multi-loop `get_loop_info()` and `iter_note_events(max_loops=k)` horizons, eliminated IEEE-754 merge-key ordering drift, added an identical-timing fast path skipping redundant pre-passes, and blocked bottom-up 3-chip `second_chip` chaining.
- **Simulation & timeline edge cases (`#142`)**: Sampled AHX/HVL `pos_jump_hi_state` pre-consumption and clamped out-of-range `restart_order` before computing `stop_at_order_end`, wired `TimingSetup.state_key` for `FurnaceSong`'s mutable `speed_count`/`seen_09` state, aligned `GoatTrackerSong` `start_order=sub.start_order` with `start_order=None` and preserved non-primary channel steps during hidden-subsong discovery, and resolved 0CC/Dn-FTM echo-buffer `cut`/`release` entries before onset-kill suppression in `timeline.py`.

### Changed
- **Architecture & cleanliness (`#143`, `#146`)**: Extracted shared `_LoopTracker` and `_resolve_order_jump_chain` in `timing.py`, collapsed `RADSong` simulation into `TimingSetup.order_resolver`, removed redundant `iter_playback_rows` / `_AHXBaseSong._simulate_playback_rows` overrides and `outcome_out` list boilerplate via `Song._simulate_outcome()`, made `GoatTrackerSong._timing_setup` raise `NotImplementedError`, decomposed `_simulate_with_outcome`, `_iter_song_note_events`, and `_io.peek_progressive`, moved format head-sniffing metadata onto `_FormatSpec`, deduplicated `probe.py`/`instruments.py` stream helpers, centralized canonical note sets in `_validation.py`, and updated `README.md`, `docs/timing.md`, and `VT2Song` docstrings.
- **Performance & memory (`#144`, `#145`)**: Eliminated validation and empty-cell `CellView`/`_CellNoteControls` churn in simulation and timeline hot loops, added direct outcome simulation for `get_duration()`/`get_loop_info()`, packed GoatTracker `state_key` into compact binary `bytes` via `struct.pack`, cleared `visited_pass1` on `loop_iter=1`, made `entry_legato` lazy, cached `timing_sig` and `_resolve_note_pitch`, eliminated full-song pattern/instrument decoding in `probe_a2m`/`probe_rad`/`probe_goattracker` and double-parsing in `load_song_from_bytes()`, and added `get_loop_info` and `iter_note_events` scenarios to `benchmarks/micro.py`.

## [1.2.2] - 2026-12-15

Follow-up audit fixes for `v1.2.1` timeline legato/echo semantics, steady-state loop cycle detection, VT2 TurboSound dual-chip synchronization, hidden-subsong discovery, GoatTracker edge cases, and docs/CI alignment (`#135`, `#136`, `#137`, `#138`, `#139`).

### Fixed
- **Timeline legato & 0CC/Dn-FTM echo buffer (`#135`)**: Prevented loop-boundary `entry_legato` restoration from resurrecting intro-only sticky legato explicitly disabled in the loop body (`cur and ent`), and pushed/recalled `"cut"` and `"release"` entries in 0CC/Dn-FamiTracker's 4-slot echo buffer (keeping BambooTracker pitch-only).
- **Timing cycle detection & AHX/HVL (`#136`)**: Stopped non-wrapping sequential `order_idx += 1` advances from overwriting `termination_reason="backward_jump"` with `"order_wrap"` in `timing.py` and `RADSong`; included `loop_start` in steady-state `state_key` (`timing.py` & `A2MSong`); added optional `TimingSetup.state_key` callback so BambooTracker closure timing state and AHX `pos_jump_hi_state` participate in steady-state cycle detection; fixed AHX/HVL `jump_out_of_range_restarts=not stop_at_end`, `start_order` override recomputing `stop_at_end`, and same-order wrap resetting `pos_jump_hi_state`.
- **VT2 TurboSound dual-chip sync (`#137`)**: Validated `start_order` eagerly in `VT2Song.iter_note_events()`, omitted `second_chip` instead of silently rewinding to order `0` when `start_order >= chip2.n_orders`, synchronized dual-chip `max_loops`/`max_seconds` horizons across differing chip lengths, and reconciled `VT2Song.get_duration()` and `get_loop_info()` across both chips.
- **Discovery & GoatTracker edge cases (`#138`)**: Stopped `discover_subsongs(include_empty=False)` from marking skipped blank orders as `covered` (preserving hidden tracks that loop back into blank rest bars), excluded empty-buffer echo tokens from `has_notes`, avoided clamping shorter/halted GoatTracker channels on `start_order` (selecting `primary_ch` with exact `start_order` so non-primary hidden subsongs are preserved), and selected polyrhythmic GoatTracker `loop_target` from due channels to match `loop_iteration == 1`.
- **Docs, hygiene & CI (`#139`)**: Aligned all 5 doc/docstring descriptions of first-pass `get_duration()` vs steady-state `get_loop_info()`/`iter_note_events()`, documented `start_order` and fixed ``:class:`~pulseroll.views.PlaybackRowView` `` xref, deduplicated `_validate_start_order` in `timeline.py`, and upgraded `.github/workflows/lint.yml` to `mypy --strict src/pulseroll`.

## [1.2.1] - 2026-12-15

Audit fixes for `v1.2.0` note-event timeline, steady-state loop simulation, custom format simulators (GoatTracker 2, RAD, A2M, AHX/HVL, VT2 TurboSound), hidden-subsong discovery, and documentation/CI hygiene (`#128`, `#129`, `#130`, `#131`, `#132`, `#133`).

### Added
- Exposed keyword-only `start_order: int | None = None` across `Song.iter_note_events()`, `Song.iter_playback_rows()`, `Song.get_duration()`, and `get_loop_info()` so hidden subsongs discovered by `discover_subsongs()` can be simulated and timed directly (`#132`).
- Added `LegatoMode` (`"merge"` | `"split"`), `legato_mode` keyword argument on `Song.iter_note_events()`, `"legato"` in `NoteEndReason`, and `NoteEvent.is_legato` so melody-preserving consumers can emit slurred target pitches while preserving default `"merge"` behavior (`#129`).
- Added `include_second_chip: bool = True` on `VT2Song.iter_note_events()` to stream TurboSound dual-chip modules cleanly across Chip 1 (channels `0..2`, `"AY-3-8910 #1"`) and Chip 2 (channels `3..5`, `"AY-3-8910 #2"`) (`#132`).

### Fixed
- **Core timing & loop cycle detection (`#128`)**: Included active timing state (`active_speeds`, `groove_step`, `tick_hz`, `virtual_tempo`, and RAD/A2M speed/tempo) in steady-state cycle detection (evaluated after row timing updates), cleared `loop_start`/`loop_count` on same-order `JUMP_ORDER`, enabled `ht_Restart` wrapping on AHX/HVL subsong 0 and prioritized `jump_out_of_range_restarts` on explicit `JUMP_ORDER`, and fixed stale `termination_reason="backward_jump"` on sequential order closure.
- **Note timeline & format controls (`#129`)**: Deferred same-row cuts/releases by note delay on row-deferring formats (`delay_defers_cut_release`), suppressed 0-tick phantom notes on same-tick `EC00`/`FC00`/`S00`/`L00`, prevented sticky `legato_on` from leaking across loop boundaries, resolved 4-slot echo-buffer notes (`echo`, `^0`..`^3`) in 0CC/Dn-FamiTracker and BambooTracker, and fixed GT2 `300`, FTM `Qxy`/`Rxy`, Furnace `E7xx`, and AHX/HVL `EC0`.
- **GoatTracker 2 simulator (`#130`)**: Replaced per-channel pass heuristics with exact multi-channel state-machine cycle detection handling halting+looping channel mixes, asymmetric intros, and coprime LCM loops; enabled 1-/2-channel SFX subtunes with empty channel order lists; honored `subsong.start_order`; and guarded negative `loop_step`.
- **RAD & A2M simulators (`#131`)**: Guarded negative `order_jumps` targets and `n_rows == 0` in `A2MSong`, removed dead `"order_wrap"` branch in `A2MSong`, added multi-hop jump-chain resolution in `RADSong`, and honored `subsong.start_order` in both formats.
- **Subsong discovery (`#132`)**: Always unioned sibling declared subsongs sharing an `OrderMatrix` (AHX/HVL) even when `subsong=k` is passed explicitly, stopped hidden-candidate simulation before absorbing already-covered orders, and skipped blank leading separator orders when `include_empty=False`.
- **Docs, hygiene & CI (`#133`)**: Renamed internal `iter_song_note_events` to `_iter_song_note_events`, fixed all 8 dead Sphinx cross-references and stale export count, documented `subsong=None` and `max_steps` semantics in `docs/timing.md`, and upgraded `.github/workflows/lint.yml` to `mypy --strict tests/typing_smoke.py`.

## [1.2.0] - 2026-12-15

Full-simulation note-event timeline (`Song.iter_note_events()` / `NoteEvent`) and exact loop-point timing / unreachable-order / hidden-subsong discovery (`get_loop_info()`, `find_unreachable_orders()`, `discover_subsongs()`) across all 10 chip-tracker formats (`#85`, `#92`).

### Added
- **Full-simulation note-event timeline (`#85`)**:
  - Added frozen `NoteEvent` dataclass (`start_seconds`, `duration_seconds`, `end_seconds`, `start_tick`, `duration_ticks`, `order_idx`, `row`, `channel`, `note`, `midi_note`, `instrument`, `volume`, `effects`, `chip`, `subsong`, `loop_iteration`, `end_reason`), `NoteEndReason`, and `Song.iter_note_events(subsong=None, *, max_loops=1, max_seconds=None, max_steps=250_000)`.
  - Streams events in exact chronological `(start_seconds, channel)` order using the same timing engine as `get_duration()`, handling sub-row note delays (`EDxx`, `Gxx`, `0Gxx`, `EDx`, `&2x`), note cuts (`ECxx`, `Sxx`, `ESxx`, `ECx`, `&3x`), delayed releases (`FCxx`, `Lxx`, `0Sxx`), legato/tone-portamento continuations (`03xx`/`05xx`/`3xx`/`5xx`/`Gxx`/`EAxx`, including FamiTracker sticky `3xx` and VT2 `3xxx`), FTM instrument hold (`FTM_INST_HOLD`), AHX/HVL order transposes, GoatTracker 2 sticky per-channel transposes, multi-loop rollouts, and `max_seconds` truncation across all 10 formats.
- **Exact loop-point timing & unreachable-pattern / subsong discovery (`#92`)**:
  - Added `LoopInfo`, `TerminationReason`, and `get_loop_info(song, subsong=None, *, max_steps=250_000)` reporting `intro_seconds`, `loop_seconds`, `total_seconds`, `loops`, `loop_target`, `termination_reason` (`"backward_jump"`, `"order_wrap"`, `"halt"`, `"order_end"`, `"empty"`), visited rows/orders, and tick counts across all 10 formats.
  - Added `UnreachableOrderSpan`, `DiscoveredSubsong`, `find_unreachable_orders(song, subsong=None)`, and `discover_subsongs(song, subsong=None, *, include_empty=False)` to locate unreachable order spans (excluding RAD/A2M jump-marker slots and grouping shared AHX/HVL order matrices) and hidden disconnected subsongs with their exact playback durations.

## [1.1.0] - 2026-12-15

Standalone chip instrument & patch file I/O (`.fui`, `.fti`, `.dmp`, `.bti`, `.ins`, `.a2i`, `.sbi`, `.ibk`) and transparent compressed-container loading (`.gz`, `.bz2`, `.xz`/`.lzma`, single-module `.zip`) (`#84`, `#87`, `#114`, `#115`, `#116`).

### Added
- **Transparent compressed-container loading (`#84`, `#114`)**:
  - Added stdlib-only container detection and bounded streaming extraction for `.gz`, `.bz2`, `.xz`/`.lzma`, and single-module `.zip` archives in `detect_format()`, `probe_file()`, `load_song()`, `detect_format_from_bytes()`, `probe_bytes()`, `load_song_from_bytes()`, and direct `Song.from_file()` / `Song.load()` / `Song.from_bytes()` calls across all 10 module formats.
  - Magic-byte detection runs first (respecting inner archive member names, RFC 1952 gzip `FNAME` metadata, and stripped container suffixes for extension fallback), seekable stream positions are preserved on `detect_format()` / `probe_file()`, non-seekable streams and POSIX FIFOs stream in a single open without double-opening or seeking, `ProbeResult.metadata` reports `"container"` (and `"archive_member"` for `.zip`), non-module metadata files (`.txt`, `.nfo`, `file_id.diz`, `__MACOSX`, etc.) are skipped inside `.zip`, and multi-module `.zip` archives raise `UnsupportedFormatError`.
  - Configurable `max_decompressed_bytes` (64 MiB default) bounds both decompressed output and C-heap LZMA/Zstd decoder dictionary/window allocations (`LZMADecompressor(..., memlimit=...)` plus pre-checks for `ZIP_LZMA` and `ZIP_ZSTANDARD` frame headers), normalizing all malformed archive errors cleanly to `FormatError`.
- **Standalone chip instrument & patch file I/O (`#87`, `#115`, `#116`)**:
  - Added top-level auto-detecting APIs: `InstrumentProbeResult`, `detect_instrument_format()`, `detect_instrument_format_from_bytes()`, `probe_instrument()`, `probe_instrument_bytes()`, `load_instrument()`, and `load_instrument_from_bytes()` (also supporting compressed single-patch containers).
  - Added format-native `from_bytes()`, `from_file()`, `to_bytes()`, and `save()` across `.fui` (`FurnaceInstrument`, raw and zlib-compressed modern `FINS` & legacy `-Furnace instr.-`), `.fti` (`FTMInstrument`, v2.0–v2.5 across 2A03/VRC6/VRC7/FDS/N163/S5B with embedded sequences & DPCM samples), `.dmp` (`DMFInstrument`, v1–v11 FM/STD/C64/GB), `.bti` (`BTMInstrument`, `BambooTrackerIst` FM/SSG/ADPCM/Drumkit with embedded properties & ADPCM samples), `.ins` (`GoatInstrument`, `GTI5` + legacy `GTI4`/`GTI3`/`GTI2`/`GTI!` with control-flow-preserving table slice jump relocation), `.a2i` (`A2MInstrument`, `_A2ins_` v1–v10 2-op & 4-op with CRC-16), `.sbi` (`SBIInstrument`, 2-op `SBI\x1a`/`2OP\x1a` & 4-op `4OP\x1a`), and `.ibk` (`IBKBank`, iterable/indexable 128-patch OPL2 bank).
  - Added `export_instrument(index)` and `import_instrument(inst, *, index=None)` helpers on `FurnaceSong`, `FTMSong`, `DMFSong`, `BambooTrackerSong`, `GoatTrackerSong`, `A2MSong`, and `RADSong` (including direct `SBIInstrument` import into `A2MSong` and `RADSong`).

## [1.0.0] - 2026-12-15

First stable production release of `pulseroll`, freezing the `v1.x` Semantic Versioning public API across all 10 supported chip-tracker formats (`#83`, `#102`, `#112`).

### Documentation & Package Metadata (`#83`, `#102`)
- **Reference-grade `README.md` overhaul**: added a comprehensive 10-format capability matrix, copy-pasteable Quick Start examples (probe/load/inspect/ASCII, edit/transpose/diff/save, in-memory bytes & binary streams), a Performance/Memory/Laziness guide, Verification & Compatibility summary, `v1.x` SemVer stability policy, and 100% PyPI-safe absolute URLs.
- **Usage, format, and timing docs overhaul (`docs/`)**:
  - Documented `song.to_ascii()`, `SongView` fields, top-level inspection attributes, `if_occupied` collision modes and global-effect overwrite protection, `transpose(..., orders=..., subsong=...)`, native-format `save()` semantics, and a complete 10-format Creation & Editing Quick Reference table in `docs/usage.md`.
  - Updated `docs/formats.md` (GoatTracker 2 repeat range `1..17`, FamiTracker `TUNING` block) and `docs/timing.md` (`iter_playback_rows()` overrides for `GoatTrackerSong`/`RADSong`/`A2MSong`, GoatTracker 2 instrument-63 `ad == 2` edge case, BambooTracker 1-interrupt-tick floor and end-of-row `0Cxx` halt semantics).
  - Normalized dataclass `<factory>` sentinels in `docs/conf.py` so Sphinx renders clean clickable cross-references with zero literal `~pulseroll.*` tilde leaks and 100% coverage of all 171 exports in `pulseroll.__all__`.
- **Production classifiers & repository metadata**: added `Development Status :: 5 - Production/Stable` in `pyproject.toml` and refreshed GitHub repository About description, docs homepage, and topics.

### Security & Pre-`v1.0.0` Polish (`#112`)
- **Furnace `INS2` `NE`/`SM`/`GB` budget enforcement**: charged decoded `NE` DPCM map, `SM` sample map, and `GB` hardware sequence entries against the cumulative memory budget inside `_parse_ne_feature()`, `_parse_sm_feature()`, and `_parse_gb_feature()`.
- **Legacy `FurnaceInstrument` `dataclasses.replace()` fix**: ensured `serialize_instrument_block()` patches `legacy_raw` whenever `_legacy_snapshot` is `None` (such as after `dataclasses.replace(inst, name=...)`), rather than silently keeping stale raw bytes.
- **Strict `mypy` & SemVer cleanup**: switched `_binary.py` to an explicit PEP 484 `RawBlock as RawBlock` re-export, updated internal Furnace/FamiTracker imports to `...types`, removed internal `"register"` bootstrap hooks from all 9 `pulseroll.formats.<fmt>.__all__` lists, removed unused `PathOrStream` in `_io.py`, and enforced `DEFAULT_MAX_DECOMPRESSED_BYTES` on uncompressed `.fur` inputs in `_peek_fur_info_tag()` / `probe_bytes()`.

## [0.9.9] - 2026-12-15

Pre-`v1.0.0` public API freeze, cross-format consistency audit, Sphinx leak cleanup, and final `v0.9.8` red-team & I/O memory hardening (`#82`, `#101`, `#109`, `#110`).

### Public API Freeze & Documentation (`#82`, `#101`)
- **Promoted `RawBlock` to `pulseroll.types` and `pulseroll.__all__`** (171 top-level exports, zero leaks of private `pulseroll._*` modules in signatures or Sphinx HTML output).
- **Removed `_legacy_snapshot` from `FurnaceInstrument.__init__`** (`init=False`) and added docstrings to all 6 `pulseroll.formats.ahx.codec` public probe/validation functions (`is_valid_ahx`, `is_damaged_ahx`, `is_valid_hvl`, `is_damaged_hvl`, `probe_ahx`, `probe_hvl`) so they render in `api/ahx.html`.
- **Standardized `FILE_EXTENSIONS: tuple[str, ...]`** on `Song` and all 10 format subclasses (`FurnaceSong`, `FTMSong`, `AHXSong`, `HVLSong`, `DMFSong`, `VT2Song`, `GoatTrackerSong`, `BambooTrackerSong`, `RADSong`, `A2MSong`).
- **Actionable raw-`bytes` path guard**: passing raw module `bytes` containing NUL bytes to path-based entry points (`load_song`, `probe_file`, `detect_format`) now raises a clear `ValueError` directing callers to `load_song_from_bytes()`, `probe_bytes()`, `detect_format_from_bytes()`, or `io.BytesIO()`.
- **Documented `v1.x` API Stability & Versioning Policy** in `docs/api/index.rst` and signed off the pre-`v1.0.0` API freeze checklist on `#82`.

### Security & Hardening (`#109`)
- **Furnace `INS2` `MA` macro amplification & staggered block-overlap bypasses**: capped decoded macros per feature (`_MAX_INS2_MACROS_PER_FEATURE = 64`), charged incremental per-macro budgets (`256 + 32 * length`), bumped per-`INS2`-feature cost to `feat_len + 256`, and added an `O(log N)` `_BlockRangeTracker` rejecting overlapping `[ptr, end)` byte intervals across all Furnace pointer tables (`FLAG`, `SNG2`/`SONG`, `INS2`/`INST`, `WAVE`, `SMP2`/`SMPL`, `PATN`/`PATR`, `CFLG`, `CMNT`, `GROV`, `ADI2`/`ADIR`, and `unknown_elements`).
- **Furnace `PATN`/`PATR` 8-effect incremental budget**: charged `256 + 128 * n_effects` per non-empty cell directly inside `_decode_patn()` / `_decode_patr()` so over-budget 8-effect patterns abort immediately.
- **A2M LZH `dist >= 64` CPU cliff**: removed the `period <= 64` restriction on slice replication (`elif take > period:`) in `a2m.compression.decompress_lzh()`.

### Fixed (`#110`)
- **`_io.peek_progressive()` probing memory regressions**: avoided CPython `FileIO.read(262_144)` pre-allocation on small/medium regular files (`4 KiB < st_size <= 256 KiB`) by reading exact remaining bytes + 1-byte EOF probe (`ftm.probe_path` back to `0.042 ms / 18.9 KiB`), and added `seek(0, os.SEEK_END)` size checking on seekable streams so oversized `BytesIO` inputs return in O(1) RAM.
- **`_A2MOrderMatrix` & `_RADOrderMatrix` jump-sync edge cases**: preserved out-of-range stop-jumps (`target >= old_len`, up to `127`) in `remove_order()`, prevented `127 -> 128` overflow in `insert_order()`, and cloned jump entries in `duplicate_order()`.
- **Legacy Furnace `INST` save validation**: validated `inst.type` (`validate_format_int`, rejecting `str`/`bool`) and `inst.name` before the `legacy_raw` snapshot fast path in `serialize_instrument_block()` and `_patch_legacy_inst_bytes()`.
- **Minor nits**: enforced `DEFAULT_MAX_DECOMPRESSED_BYTES` on uncompressed `.fur` files in both `probe_file()` and `_decompress_container()`, eliminated duplicate `"FamiTracker FamiTracker "` prefixes in `_check_save_int()`, and rejected duplicate `GROOVE  ` sections in BambooTracker `probe_btm()` and `load_btm_into()`.

## [0.9.8] - 2026-12-14

Red-team resource-amplification hardening, `v0.9.7` probe/load parity polish, 785-module real-world corpus & external oracle verification, and 6-persona adversarial QA release across all 10 supported formats (`#80`, `#81`, `#106`, `#107`).

### Security & Hardening
- **Six red-team resource-amplification bypasses closed (`#106`)**:
  - Rejected duplicate non-zero block pointers across Furnace `SNG2`/`SONG`, `ADI2`/`ADIR`, `INS2`/`INST`, `WAVE`, `SMP2`/`SMPL`, `PATN`/`PATR`, and `GROV` pointer tables; capped `INS2` feature blocks at 256 per instrument; and charged decoded-object budgets for `SNG2`/`SONG` orders, `INS2` features, `SMP2`/`SMPL` samples, and `PATN`/`PATR` sparse cells.
  - Bounded `probe_file()` and `detect_format()` against arbitrary multi-GB files via `_might_be_known_format()` 4 KiB early exit and a 64 MiB read cap in `_io.peek_progressive()`.
  - Replaced Furnace and DefleMask compressed probe decompression with 64 KiB streaming zlib verification (`_stream_zlib_fur_info_tag()`, `_stream_verify_dmf_zlib_bound()`), capping peak probe RAM at ~64 KiB and rejecting >64 MiB zlib bombs in both `probe_bytes()` and `probe_file()`.
  - Added fast slice-replication and non-overlapping ring copy paths in `a2m.compression.decompress_lzh()` (eliminating the `dist=1` CPU bomb) and enforced cumulative non-empty cell caps (`262,144`) on A2M and DMF loads.
  - Added per-block sequence count (`1,024`) and total step (`131,072`) caps in FamiTracker `_parse_sequences_block()` (including v1/v2 RLE blocks).
  - Bounded VT2 comma splitting in `PlayOrder=`, `Colors=`, and ornaments; enforced a 1 MiB decoded output cap in RAD `decode_rad_description()`; and rejected duplicate `SONG    ` sections and `n_songs > 128` in BambooTracker `probe_btm()` and `load_btm_into()`.

### Fixed
- **`v0.9.7` probe/load parity & edge-case polish (`#107`)**:
  - Rejected empty 16-zero FamiTracker block tags in `_read_blocks()` (matching `_scan_ftm_block_headers()`) and validated mutated save-time fields in FamiTracker (`n_rows`, `n_orders`, `effect_columns`, `dpcm_keymap`) and Furnace (`inst.format_version`, `inst.type`, `sub.n_rows`, `sub.n_orders`).
  - Aligned BambooTracker `probe_btm()` with `load_btm_into()` by defaulting `grooves_count = 1` when `GROOVE  ` is omitted and validating `fx_w <= 3` on tracks (`version >= 0x010201`).
  - Prevented VT2 `is_valid_vt2()` from short-circuiting on the 64 KiB preview for >64 KiB files (rejecting a 3rd `[Module]` past 64 KiB).
  - Clamped binary open buffering to `max(2, ...)` in `_io.peek()` and `_io.peek_progressive()` to avoid Python's `RuntimeWarning` for `buffering=1`, and skipped `__dict__`/`__weakref__` slots in subclass copy loops across `BTMADPCMSample`, `SampleBuffer`, `Wavetable`, and `OrderMatrix` (plus subclass-preserving `OrderMatrix.__copy__()`).
- **Multi-persona QA & corpus profiling fixes (`#80`, `#81`)**:
  - Converted `Song.current_subsong` into a bounds- and type-validated property (raising `ValueError`/`TypeError` on invalid assignment instead of deferring to `IndexError`).
  - Added `_A2MOrderMatrix` (mirroring `_RADOrderMatrix`) so `A2MSong.order_jumps` stays synchronized across `insert_order()`, `remove_order()`, `duplicate_order()`, and `copy()`.
  - Enforced save-time `FormatError` validation in `serialize_ahx_or_hvl()` so excess effect columns on AHX (`>1`) or HVL (`>2`) are never silently dropped.
  - Chunked `_io._read_exact()` (`<= 256 KiB` with `st_size` hint) to eliminate CPython `BufferedReader`'s 64 MiB buffer pre-allocation on >4 KiB files during `probe_file()`.
  - Clarified `parse_effect_text()` error messages to state the expected effect code width and 2 hex parameter digits.

### Verification
- **Real-world corpus & external oracle sweep (`#81`)**: Verified **785 / 785** wild modules across all 10 formats (865 subsongs timed) with 100% probe/load parity, 0 crashes, 100% untouched & edited round-trip `diff() == []`, 100% byte-for-byte save stability, and 100% external oracle agreement (`hvl2wav` on 51 AHX + 55 HVL, AdPlug RAD on 13 RAD, AdPlug A2M on 30 A2M — original, re-saved, and edited re-saved).
- **Multi-persona adversarial QA (`#80`)**: Exercised all 170 `__all__` exports, 33 golden fixtures, and 860 truncation/bit-flip mutations across all 6 personas, with regression tests committed in `tests/test_v098_hardening.py` and API/docs follow-ups queued to `v0.9.9` (`#82`) and `v1.0.0` (`#83`).

## [0.9.7] - 2026-12-14

Cross-format security, decompression-bomb, pointer-amplification, exception-contract, and `probe_file()`/`load_song()` parity hardening release across all 10 supported formats (`#79`, `#100`, `#104`).

### Fixed
- **Bounded-probing I/O regressions & minor polish (`#104`)**:
  - Guarded `os.fstat()` size checks with `stat.S_ISREG()` in `_io.peek()` and `_io.peek_progressive()` so non-regular paths (FIFOs, `/dev/fd/N`, `/proc`) do not read 0 bytes.
  - Added `_io._read_exact()` chunked-read loop so seekable `io.RawIOBase` streams returning short reads are never silently truncated during `probe_file()` / `detect_format()`.
  - Passed `buffering=initial_bytes` on head-peeking file opens to keep peak heap bounded on Python 3.14, overrode `GoatTrackerSong._same_global_effect_family()` so per-channel `F80..FFF` cannot overwrite global `F00..F7F`, walked subclass `__slots__`/`__dict__` in `BTMADPCMSample.__copy__`/`__deepcopy__`, and removed unreachable branches in `goattracker/codec.py` and `probe.py`.
- **Probe-parity & exception-contract leaks (`#100`)**:
  - Fixed `probe_vt2()` / `is_valid_vt2()` false positives when `[Info]` immediately follows `[Module]` without `PlayOrder` and contains a literal `[PatternN]` line.
  - Validated FamiTracker `PARAMS.engine_speed <= 800` on load (raising `FormatError` instead of raw `ValueError`) and validated mutated non-int fields across FamiTracker and Furnace serializers.
  - Caught `OverflowError` on oversized integers in `validate_float()`, checked IEEE-754 float32 range in Furnace `_check_finite_float()`, replaced the remaining 11 raw `write_cstr()` calls in `furnace/blocks.py` with `_write_fur_cstr()`, and hardened `peek_magic_prefix()` and `decompress_if_zlib()` in `_binary.py`.
- **Cross-format bombs, pointer amplification, CPU hangs & probe/load parity (`#79`)**:
  - Capped Furnace `INS2`/`WAVE`/`SMP2`/`PATN`/`ADI2`/unknown pointer table counts and charged fixed per-block overhead in `_consume_budget()`, preventing zero-byte/tiny-block pointer amplification; added bounded incremental fallback in `_peek_fur_info_tag()` so compressed `.fur` files with `info_ptr > 65536` pass both `probe_file()` and `load_song()`.
  - Replaced `probe_ftm()` / `is_valid_ftm()` 64-block preview cap with full block-chain validation to `END` requiring `PARAMS` without rejecting valid leading blocks (`COMMENTS`, `SEQUENCES`, etc.).
  - Eliminated quadratic `O(N^2)` `cell_env_orn` scanning on repeated VT2 `[PatternN]` sections by indexing per-pattern, enforced `[Info]...[/Info]` closure in `_split_vt2_modules()`, and fixed `probe_vt2()` for valid `[Module]` headers > 64 KiB.
  - Guarded BambooTracker legacy `PROP_SSG_TONE_NOISE` inversion overflow (`65505 -> 65536`) with `FormatError` and extended `probe_btm()` to validate `INSTRMNT`, `INSTPROP`, `GROOVE  `, all subsongs, and groove-index references.
  - Extended `probe_a2m()` to validate compressed pattern blocks `active_blocks[1:]` for full `probe_file()`/`load_song()` parity.

## [0.9.6] - 2026-12-14

Audit bug fixes, reproducible micro-benchmark suite, and end-to-end performance and memory efficiency pass across all 10 supported formats (`#77`, `#78`, `#99`).

### Fixed
- **Audit functional, copy & order-matrix fixes (`#99`)**:
  - Guarded `Song.set_cell()` with `_same_global_effect_family()` so non-global A2M `Z0x..ZBx` and `&2x..&Fx` subcommands cannot overwrite global `ZCx`/`ZDx` or `&0x`/`&1x` commands.
  - Preserved halt (`loop_step >= len(steps)`) and `loop_prefix_skip` invariants across `_GoatOrderMatrix._ensure_step()`, `append_order()`, and `remove_order()`.
  - Added explicit `BTMADPCMSample.__copy__` and `__deepcopy__` copying slots directly without re-running `sample_rate.setter`, fixing `root_delta_n` rounding drift across `song.copy()`.
  - Snapshotted source `VT2Song.cell_env_orn` entries before clearing destination keys in `VT2Song.copy_track_from()` so self-copy preserves envelope/ornament annotations.
  - Pruned empty cells and empty global/instrument riffs in `RADSong.remove_unused_instruments()` and excluded `note == "off"` from retrigger propagation in `RADSong.copy_track_from()`.
  - Cleared `removed._owner = None` in `BambooTrackerSong.remove_subsong()` and validated `BTMSequence.prop_id` / `index` via `validate_format_int` in `serialize_btm()`.
  - Finished `#75` consolidation polish across `HEX_DIGITS_UPPER`, `_AHXBaseSong._EFFECT_DECODER`, `_snapshot_row_cells()`, `_remap_track_instruments()`, and private `timing.py` helpers.

### Added
- **Reproducible micro-benchmark suite (`#77`)**:
  - Added stdlib-only `benchmarks/micro.py` and `benchmarks/README.md` measuring median/p95 latency, `tracemalloc` peak KiB, and deterministic SHA-256 output digests across all 10 formats and 14 core operations, with `--format`, `--op`, `--repeats`, `--json`, and `--compare` regression gating.

### Performance
- **End-to-end efficiency pass (`#78`)**:
  - Added single-open progressive head peeking (`_io.peek(..., max_bytes=...)`, `_io.peek_progressive()`) and RFC 1950 zlib header pre-filtering so `detect_format()` and `probe_file()` read `<= 4 KiB` on multi-MB `.fur` and `.dmf` modules (cutting peak probe heap on a 2 MiB `.fur` from ~2 MiB to ~9 KiB) and eliminated redundant double-parsing in `probe_file()` across `rad`, `sng`, `a2m`, and `btm`.
  - Implemented fast `__copy__` / `__deepcopy__` on `Effect`, `Cell`, `Track`, `OrderMatrix`, `RawBlock`, `SampleBuffer`, and `Wavetable`, delivering 12x–39x faster `Song.copy()` and 6x–15x lower peak heap across all 10 formats.
  - Added sparse fast paths and cached class field metadata in `Song.diff()` (2.3x–4.6x faster), direct sparse iteration and cached decoding in `iter_cells()`, `iter_rows()`, `iter_effects()`, `to_ascii()`, and bounded `@functools.lru_cache` on `parse_effect_text()` and all 9 format `decode_*_effect()` decoders (1.6x–4.5x faster).
  - Optimized pure-Python AdLib Tracker II LZH compression (`compress_lzh()`) and songdata/pattern zero-table skipping (`_parse_a2m_songdata()`, `_parse_a2m_patterns()`), delivering 4.3x faster `A2MSong` saves and 1.25x–1.54x faster loads/probes with bit-for-bit identical output.

## [0.9.5] - 2026-12-14

Behavior-neutral architecture, code-reuse, error-handling coherence, and independent-specification spirit audit across all 10 supported formats (`#75`, `#76`).

### Changed
- **Independent-specification voice & reference audit (`#76`)**:
  - Removed all third-party player/tracker source filenames, C/C++/Pascal internal symbol names, and `"matching X"` / `"ported from"` phrasing across all 63 files in `src/pulseroll/`, `docs/`, and test comments; rewrote every rule directly in independent format-specification terms.
  - Consolidated empirical black-box interoperability verification notes into a single `Verification & Compatibility` section in `README.md`.
- **Architecture, code-reuse & cross-format coherence (`#75`)**:
  - Added shared save-time validation helpers (`validate_format_int`, `validate_format_optional_int`, `validate_format_bool`, `validate_format_float`) and shared `HEX_DIGITS_UPPER` / `HEX_DIGITS` / `I32_MIN` / `I32_MAX` constants in `pulseroll._validation`.
  - Added `BinaryWriter.patch_u16be()`, `peek_magic_prefix()`, and `decompress_if_zlib()` in `pulseroll._binary`, hardened `BinaryWriter.write_f64le()` against raw `OverflowError`, adopted `patch_u16be()` in AHX/HVL, `read_fixed_str()`/`write_fixed_str()` in GoatTracker 2, and shared zlib container helpers in Furnace and DefleMask.
  - Consolidated repeated `Song` and timing boilerplate (`_EFFECT_DECODER`, `_remap_track_instruments()`, `_compact_whole_pattern_tracks()`, `_collect_row_effects()`, `_snapshot_row_cells()`, `validate_playback_options()`, and `check_step_limit()`) and extracted `_load_song_assets_and_patterns()` in Furnace and `_write_btm_section()` in BambooTracker.
  - Tightened remaining save-time exception leaks (lone-surrogate UTF-8 and mutated non-int fields in DMF, VT2, Furnace, FamiTracker, and AHX/HVL) so malformed state raises `FormatError` consistently.
  - Standardized explicit `__all__` declarations across all format submodules (`a2m`, `bambootracker`, `goattracker`, `rad`) and removed two unused internal helpers.

## [0.9.4] - 2026-12-14

Wave 3 audit hardening release for AdLib Tracker II (`.a2m`) and Sphinx API documentation, timing docs, and golden fixtures (`#71`, `#72`).

### Fixed
- **AdLib Tracker II `.a2m` codec, compression & timing (`#71`)**:
  - Enforced minimum unpacked songdata length (`11,716` bytes for v1–v4, `11,717` bytes for v5–v8) instead of zero-padding truncated buffers, and tightened `decompress_sixpack()` to raise `TruncatedDataError` on odd-byte blocks, EOF before terminate (`256`), and EOF mid-distance-code.
  - Hardened `decompress_lzw()` to require an initial `0x100` CLEAR code and raise `TruncatedDataError` when `bitpos + bitshift > len(data) * 8` instead of zero-padding trailing bit reads.
  - Fixed four `A2MSong.iter_playback_rows()` timing bugs: combined `Bxx` + `Dyy` on the same row to jump to `(order=xx, row=yy)`, allowed backward `Bxx` and `order_jumps` to unvisited orders (relying on state cycle detection), defaulted `ZCx`/`ZDx` loop start to row `0` per pattern with `_no_loop()` priority across simultaneous cross-channel loops, and wrapped `Dxx` with `val >= n_rows` to row `0`.
  - Fixed legacy v1–v4 ADSR operator toggle (`F5`/`F6`) migration to follow `0x80 | target` order jumps and preserve toggle sentinels across revisited patterns.
  - Protected global `ZCx`/`ZDx` and `&0x`/`&1x` effects from being overwritten by non-global `Z0x..ZBx` or `&2x..&Fx` subcommands under `if_occupied="replace"`.
  - Preserved trailing empty 4-op partner instruments referenced by `ins_4op_flags` during load trimming and `remove_unused_instruments()`, fixed `_decode_a2m_note()` for `0x80` (`"off"`) and `0x90` (empty), added `validate_int` parity to `A2MFMRegEntry.to_bytes()`, mapped v5–v8 legacy `M00` to no-op, and documented A2M's trailing `0x80` order-table padding behavior.
- **Docs, Sphinx API Reference & Fixtures (`#72`)**:
  - Eliminated private `TSong` TypeVar and `_AHXBaseSong` leaks in built Sphinx API HTML (`api/index.html` and `api/ahx.html`) and exposed `AHXSong`/`HVLSong` inherited public methods (`add_subsong`, `remove_subsong`, `decode_effect`, `speed_multiplier`) cleanly.
  - Added `#:` doc-comments for all 52 exported constants in `pulseroll.__all__` (100% API HTML coverage) and added `.codec` automodules to `docs/api/ahx.rst` and `docs/api/dmf.rst`.
  - Updated `docs/timing.md` for FamiTracker custom `engine_speed` and AdLib Tracker II timing semantics, added `docs/timing.md` snippet execution to `tests/test_doc_snippets.py`, and updated `tests/test_golden_fixtures.py` fixture provenance documentation across all 10 formats.

## [0.9.3] - 2026-12-14

Wave 2 cross-format audit hardening release for GoatTracker 2 (`.sng`), BambooTracker (`.btm`), and Reality AdLib Tracker (`.rad`) (`#68`, `#69`, `#70`).

### Fixed
- **GoatTracker 2 `.sng` order lists, `OrderMatrix` sync & timing (`#68`)**:
  - Fixed order-list `0xD0` (`R0` = 16 extra repeats / 17 plays) decoding, timing, and serialization across `GoatOrderStep.repeat` (`1..17`), `_decode_order_list()`, and `_encode_order_list()`.
  - Supported general GoatTracker 2 order-list modifier streams: trailing transpose before `0xFF` (`trailing_transpose`), `REPEAT`-before-`TRANSPOSE` (`repeat_before_transpose`), consecutive transposes/repeats, and mid-group `loop_offset` targets (`loop_prefix_skip`).
  - Synchronized `GoatTrackerSong.orders` (`_GoatOrderMatrix`) bidirectionally with native `order_lists` so `orders[o, ch] = ...`, `set_transpose()`, `append_order()`, `insert_order()`, and `remove_order()` propagate cleanly to reads, playback, and `to_bytes()`.
  - Fixed instrument 63 initial-tempo override for `ad == 2` to match `Fxx` (`>= 3` decrement guard -> 3 ticks/row) without triggering funktempo, raised `TruncatedDataError` on truncated headers, and surfaced deeper 6-channel stereo errors over early 3-channel errors.
- **BambooTracker `.btm` effect validation, timing & sequences (`#69`)**:
  - Enforced printable non-space ASCII (`0x21..0x7E`) for effect IDs in both `BambooTrackerSong._coerce_effect()` and `serialize_btm()`.
  - Handled `Effect("0C", None)` (`Song End` with missing parameter) as an immediate halt in `extract_btm_timing_events()`.
  - Decoded pre-v1.2.0 `PROP_SSG_ENVELOPE` legacy 16-bit subdata as signed `i16le` (`0xFFFF -> -1`).
  - Hardened `BTMSequence` validation (`release_pos < len(data)` when `release_type != 0`, default `[-1]` subdata for SSG waveform/envelope, dict-key `(prop_id, index)` parity, and matching `PROP_ADPCM_PAN` bounds), wrapped `BTMADPCMSample._raw_adpcm` failures as `FormatError`, synchronized direct `BTMSubsong.highlight_a`/`highlight_b` edits back to `BambooTrackerSong`, rejected cell effects beyond `subsong.effect_columns[ch]` on save, and aligned `MAX_BTM_GROOVES = 128` with 7-bit `groove_idx`.
- **Reality AdLib Tracker `.rad` v2.1 riffs, v1.0 parser & reachability (`#70`)**:
  - Updated `_parse_v2_pattern(..., single_cell_per_row=True)` for RAD v2.1 channel riffs so spec-literal `bit 7 = 0` cells parse cleanly and duplicate rows on the same row index are rejected symmetrically with `serialize_rad()`.
  - Accepted non-ascending unique instrument numbers in RAD v1.0 (`0x10`), rejected backwards v1.0 pattern pointers (`< pat_data_start`), enforced strictly ascending unique rows/channels in `_parse_v1_pattern()`, and memoized aliased v1.0 pattern pointers to eliminate CPU DoS.
  - Followed both `Rxy` and `Txy` and transitive riff/instrument-riff chains in `RADSong.get_used_instruments(scope="reachable")`.
  - Supported empty 0-order RAD v2.1 modules (`order_size == 0`), synchronized `song.orders` insert/remove mutations with `song.order_jumps`, prevented dangling instrument collisions in `remove_unused_instruments()`, converted mutated container errors to `FormatError`, rejected `bool` in `rad_effect_code_from_int()`, clamped `RADInstrument.volume` to `0..64`, disallowed retrigger on `note="off"`, and normalized empty `retrigger_cells` sets in `diff()`.

## [0.9.2] - 2026-12-14

Wave 1 cross-format audit hardening release for DefleMask (`.dmf`), Vortex Tracker II (`.vt2`), FamiTracker (`.ftm`/`.0cc`/`.dnm`), and core `Song.transpose()` (`#65`, `#66`, `#67`).

### Fixed
- **DefleMask `.dmf` codec, instruments & timing (`#65`)**:
  - Normalized legacy `(0, oct != 0)` C-notes into canonical `(12, oct - 1)` before applying `< v14` SMS/Genesis PSG, `< v18` Game Boy noise, and YMU759 octave shifts so `C-1`/`C-2` notes are never erased or pitch-inverted.
  - Enforced load/save bounds symmetry in `load_dmf_into()`: instrument count `<= 128`, wavetable count `<= 64`, macro length `<= 127`, system-compatible FM/STD modes, and valid C64 SID parameters.
  - Hardened `serialize_dmf()` against mutated/corrupt containers (`orders`, `tracks`, `effect_columns`, `bool` order entries, non-`Cell` sparse entries, corrupted wavetable/sample buffers) so save-time failures always raise `FormatError`.
  - Ignored `Effect("0B", None)` (missing parameter) in `extract_dmf_timing_events()` instead of jumping to Order 0.
  - Added `DMFSample.effective_cut_start` / `effective_cut_end` for mixed v24/v27 round-trip `diff()` parity, validated `pattern_names` order keys against `orders_len - 1`, and validated `cut_start`/`cut_end <= scaled_len` in `DMFSample.__init__()`.
- **Vortex Tracker II `.vt2` codec, probe & editing (`#66`)**:
  - Aligned `serialize_vt2()` `[Info]` validation with loader semantics so inline `[/Info]` text round-trips cleanly while standalone `[/Info]` lines are rejected.
  - Distinguished explicit pattern ornament `0` (`..0.` / `1F0F`) from unset `.` (`None`) in `VT2Song.cell_env_orn`, `get_cell_ornament()`, `set_cell_ornament()`, and `serialize_vt2()`.
  - Emitted canonical lowercase-off sample flags (`Tne`/`tne`) in `_fmt_sample_line()`, tightened pattern delimiter/spacing and sample-line parsing, rejected non-canonical `E#`/`B#` notes and direct `Effect("00", 0)` mutations, preserved leading/trailing whitespace in `Title`/`Author`/`extra_metadata`, tightened `probe_vt2()` parity for `> 2` chips, second-chip validation, and missing `PlayOrder`/patterns, and enforced equal channel track lengths within a pattern in `VT2Song.copy_track_from()`.
- **FamiTracker & Core (`#67`)**:
  - Validated `FTMSubsong.tick_hz.setter` with `validate_float(value, min_value=0.001)` before mutating `_tick_hz` so `bool`, `<= 0`, `NaN`, and `Inf` raise without corrupting state.
  - Preserved `variant="dn"` / `tracker="Dn-FamiTracker"` identity on canonical `0x0440` saves via `TUNING` v1 blocks (without requiring a `.dnm` filename hint) and enabled `diff()` checks on FTM 0.5.0b and Dn-FamiTracker golden fixtures.
  - Fixed `Song.transpose(..., orders=[...])` to raise `ValueError("Subsong has no order entries.")` when explicit order indices are passed on a 0-order subsong.

## [0.9.1] - 2026-12-14

Post-release audit hardening release addressing AdLib Tracker II (`.a2m`) LZH Huffman validation, legacy ADSR migration, songdata truncation bounds, serializer validation parity, playback timing, 4-op instrument cleanup, global effects, and `A2MFMOPLData` equality (`#62`, `#63`).

### Fixed
- **AdLib Tracker II `.a2m` compression, parser, serializer & timing (`#62`)**:
  - Rejected all-zero and 16-bit-wrapping over-subscribed Huffman code-length distributions in `_lzh_make_decode_table()` by checking exact `start[17] == 0x10000`.
  - Migrated legacy v1–v4 ADSR operator switches (`F5`/`F6`) in playback order across `pattern_order` with per-pattern `Bxx`/`Dxx` break tracking (matching AT2 `replace_old_adsr`).
  - Enforced exact per-version minimum decompressed songdata sizes (`v9`–`v14`) in `_parse_a2m_songdata()` so truncated v10–v14 songdata raises `TruncatedDataError`.
  - Hardened `serialize_a2m()` to validate `OrderMatrix` before reading `n_channels`/`n_orders`, validate every row index from `Track.iter_nonempty()` (catching `AssertionError` and rejecting `bool`/negative/out-of-range row keys), and reject invalid `fixed_note_cells` entries pointing to empty/note-less cells with `FormatError`.
  - Refined `A2MSong.iter_playback_rows()`: process effect column 0 across all channels before column 1, compute `&1x` row delay against final row `speed`, apply 1 extra delay tick for `&00`/`&10`, fix cross-channel `no_loop` and simultaneous `ZCx`/`ZDx` loop countdowns, set `looped_back=True` on 128-order wraparound, and apply `speed_update` (`common_flag & 0x01`) tempo/speed resets at `(first_order, row=0)`.
- **`A2MSong` `Song`-contract parity, 4-op pairs, global effects & `A2MFMOPLData` (`#63`)**:
  - Overrode `A2MSong.get_used_instruments()` and `remove_unused_instruments()` to retain active 4-op partner instruments declared in `ins_4op_flags`, preserve pair adjacency, and remap `ins_4op_flags` to new 1-based indices.
  - Overrode `A2MSong._is_global_effect()` to protect `ZCx`/`ZDx` (pattern loop) and `&0x`/`&1x` (pattern delay) alongside `B`/`D`/`E`/`F`.
  - Fixed `A2MFMOPLData.__eq__()` to compare attributes directly without crashing `==` or `Song.diff()` on mutated out-of-range registers, and rejected `bool` in `A2MFMOPLData.to_bytes()`.
  - Fixed `A2MSong.set_cell()` and `clear_cell()` to discard `fixed_note_cells` directly without raising post-mutation `ValueError` when `track.n_rows > subsong.n_rows`.

## [0.9.0] - 2026-12-14

Adds full AdLib Tracker II (`.a2m` v1–v14) DOS OPL2/OPL3 format support (`#37`).

### Added
- **AdLib Tracker II `.a2m` (`#37`)**:
  - Pure-Python, strictly bounded decompression codecs for all 14 historical `.a2m` revisions (`v1`–`v14`): Sixpack (`v1`/`v5`), LZW (`v2`/`v6`), LZSS (`v3`/`v7`), uncompressed (`v4`/`v8`), aPLib v0.26b (`v9`–`v11`), and LZH (`v12`–`v14`), plus a deterministic pure-Python LZH compressor for canonical `v14` serialization.
  - Exact AdLib Tracker II header CRC32 verification and recomputation (`compute_a2m_crc32`), two-stage structural probe (`is_valid_a2m`, `is_damaged_a2m`, `probe_a2m`, cleanly rejecting unsupported versions with `UnsupportedFormatError`), and automatic legacy `v1`–`v4` and `v5`–`v8` effect/flag migration.
  - Format-native OPL2/OPL3 synthesis and macro types (`A2MInstrument`, `A2MFMOPLData`, `A2MFMRegTable`, `A2MFMRegEntry`, `A2MArpeggioTable`, `A2MVibratoTable`) supporting 1–20 channels, 4-op channel pairing (`flag_4op`), 5-voice percussion mode (`percussion_mode`), 1–256 pattern rows, dual effect columns per cell, fixed-note flags (`fixed_note_cells`), order-list jump markers (`order_jumps`), pattern names, channel lock flags, disabled FM register columns, and v14 BPM metadata.
  - Full 48-command A2M effect codec and decoder (`A2M_FX_DIGITS`, `decode_a2m_effect`, including `Zxx`/`&xx`/`#xx` sub-commands) and playback timing simulator in `A2MSong.iter_playback_rows()` (`Exx` IRQ Hz tempo including `18 -> 18.2` Hz, `Fxx` speed, `Bxx` position jump, `Dxx` pattern break, `ZCx`/`ZDx` pattern loops, `&0x`/`&1x` pattern delays, and order-list jump chains).
  - Sphinx API reference (`docs/api/a2m.rst`), three non-circular spec-built golden `.a2m` fixtures (`tests/fixtures/`), truncation/mutation fuzzing, and 30-module real-world `.a2m` corpus (v1/v5/v9/v11/v12/v14) + AdPlug C++ `Ca2mv2Player` oracle verification.

## [0.8.1] - 2026-12-14

Post-release audit hardening release addressing Reality AdLib Tracker (`.rad`) codec, riff framing, probe ordering, serializer validation parity, `Song` contract parity, and decimal effect display (`#58`, `#59`).

### Fixed
- **Reality AdLib Tracker `.rad` codec, riff framing, probe, serializer & `diff()` (`#58`)**:
  - Normalized parsed v2.1 instrument and channel riffs with zero non-empty cells (`0x80 0x80` or `fx_cmd=0`) to `None` / omitted on load so valid v2.1 modules always round-trip cleanly through `to_bytes()`.
  - Aligned `_parse_v2_pattern()` and `_parse_v1_pattern()` with `RADValidate` / `UnpackNote`: ignore `fx_cmd == 0` for any parameter `0..99`, record retrigger flags only when `instrument is None`, and clamp legacy v1.0 effect parameters `> 99` to `99`.
  - Checked RAD magic and version byte before `len(data) < 18` in `_parse_rad_raw()` so 17-byte unsupported-version headers report `UnsupportedFormatError` with `version_byte` metadata in `probe_rad()`.
  - Enforced single-cell-per-row framing for global channel riffs in `serialize_rad()`.
  - Hardened `serialize_rad()` and `_serialize_v2_pattern_cells()` against mutated `OrderMatrix` entries (rejecting `bool` across all 9 channels), mutated `Track`/`Cell`/`Effect` fields, effectively empty cells (`effects=(None,)`), and invalid `retrigger_cells` keys/coordinates (including `bool` key collisions), raising only `FormatError`.
  - Narrowed `_diff.py` `buffers=False` filtering so `RADInstrument.midi_data` is diffed rather than skipped as an audio buffer.
- **`RADSong` `Song`-contract parity, decimal effect formatting, bulk operations & invariants (`#59`)**:
  - Changed `RADSong.iter_playback_rows()` default from `include_cells=True` to `include_cells=False` to match `Song.iter_playback_rows()`.
  - Overrode `RADSong.add_subsong()` to raise `NotImplementedError`.
  - Added `_format_effect()`, `_effect_xy()`, and `_format_cell_ascii()` hooks on `Song` and overrode them on `RADSong` so `iter_effects(decoded=False)`, `to_ascii()`, and global-effect overwrite errors display RAD effects in decimal (`D12`, `R23`, `C64`) instead of hex.
  - Overrode `RADSong.remove_unused_tracks()` (skipping `order_jumps` placeholders and remapping/pruning `retrigger_cells`), `RADSong.get_used_instruments()` (including global riffs and transitively kept instrument riffs), and `RADSong.copy_track_from()` (padding copied tracks to 64 rows, propagating source retrigger flags, and clearing stale destination flags).
  - Respected `_channel_order_track()` in `Song.get_track_at()` and skipped all-`None` order-jump rows in `Song.iter_rows()` and `Song.to_ascii()`.
  - Enforced that `RADSong.set_retrigger(..., True)` and `RADRiff.set_cell(..., retrigger=True)` require a non-empty note and `instrument is None`, restricted `_coerce_effect()` to ASCII digits `0..9`, and validated `0..99` in `decode_rad_effect()`.

## [0.8.0] - 2026-12-14

Adds full Reality AdLib Tracker (`.rad` v1.0 & v2.1) DOS OPL2/OPL3 format support (`#36`).

### Added
- **Reality AdLib Tracker `.rad` (`#36`)**:
  - Binary parser, two-stage structural probe (`is_valid_rad`, `is_damaged_rad`, `probe_rad`, cleanly rejecting unsupported RAD version bytes with `UnsupportedFormatError`), and canonical v2.1 (`0x21`) writer via `RADSong` supporting both classic v1.0 (`0x10`, including 18.2 Hz slow-timer mode and RLE-compressed descriptions) and modern v2.1 (`0x21`) with bit-for-bit v2.1 round-trip parity.
  - Format-native OPL2/OPL3 & MIDI synthesis structs (`RADInstrument`, `RADOPLOperator`, `RADRiff`) supporting 2-op/4-op algorithms (`0..6`), MIDI instruments (`7`), stereo panning, dual feedback, detune, attached instrument riffs, and global 10×9 channel riffs.
  - Lossless order-list jump markers (`order_jumps`), v2.1 retrigger-last-instrument note flags (`retrigger_cells`), sparse 1-based instrument cleanup across patterns and riffs, and decimal effect parsing/decoding (`1`/`2`/`3`/`5`/`A`/`C`/`D`/`F`/`I`/`M`/`R`/`T`/`U`/`V`).
  - Playback timing simulator in `RADSong.iter_playback_rows()` supporting 50 Hz default, custom v2.1 BPM (`bpm * 2 / 5` Hz), 18.2 Hz slow-timer mode, order-list jump markers, `Fxx` speed changes, and `Dxx` pattern breaks.
  - Sphinx API reference (`docs/api/rad.rst`), three non-circular spec-built golden `.rad` fixtures (`tests/fixtures/`), truncation/mutation fuzzing, and 13-module real-world `.rad` corpus + external C++ `RADValidate`/`RADPlayer` oracle verification (12/12 bit-exact v2.1 round-trips and 0.0000s timing error).

## [0.7.1] - 2026-12-14

Post-release audit hardening release addressing BambooTracker (`.btm`) codec, migration, probe, serializer parity, timing, and `BTMSubsong`/`BTMADPCMSample` invariants (`#54`, `#55`).

### Fixed
- **BambooTracker `.btm` codec, migrations, probe, serializer & timing (`#54`)**:
  - Corrected `MAX_BTM_SONGS` from `256` to `255` to match the `.btm` `uint8` subsong count.
  - Validated 2-byte ASCII effect IDs strictly on load (raising `FormatError` instead of leaking `ValueError` on whitespace or accepting unserializable non-ASCII bytes).
  - Capped ADPCM sample size at 2 MiB (`_MAX_SAMPLE_BYTES`) on both load and save so pre-v1.6.1 `repeat_end` never overflows `uint16`.
  - Migrated pre-v1.2.0 `PROP_SSG_WAVEFORM` (`0x30`) `subdata` to YM2608 SSG tone periods for SQM waveforms (and `-1` for non-SQM) and extended pre-v1.0.2 FM octave migration to FM4–FM6 (`trk_idx < 9`) in FM3-expanded mode.
  - Overwrote duplicate `INSTRMNT`/`PROP_ADPCM_SAMPLE` slot indices on load, rejected drumkit `k_cnt > 96`, enforced trailing `seq_type` via `_need(1)`, refreshed highlights after all sections (handling `SONG` before `MODULE`), and accepted `tr.n_rows <= n_rows` on save (matching `Song.copy_track_from()`).
  - Hardened `_write_utf8_len_str`, `_serialize_sequence_entry`, and `serialize_btm` to reject invalid `release_type` on non-envelope sequences, oversized sequence/loop counts (`> 65535`), mixed dict keys before `sorted()`, lone UTF-8 surrogates, and oversized strings/samples with `FormatError`.
  - Tightened `probe_btm()` header validation on `MODULE`, `INSTRMNT`, and `SONG` sections to match `load_btm_into()`.
  - Applied BambooTracker's 1-interrupt-tick minimum row floor in tempo mode and guarded `0Oxx` against mutated empty grooves.
- **`BTMSubsong`, `BambooTrackerSong`, and `BTMADPCMSample` invariants & `diff()` synchronization (`#55`)**:
  - Enforced `n_channels` / `song_type` matching, `bookmarks`/`key_signatures` type validation, and explicit typed `Subsong` kwargs in `BTMSubsong.__init__`, with bidirectional `tempo` <-> `tick_hz` and `speed` <-> `speeds` synchronization.
  - Synchronized `BambooTrackerSong.highlight_a` / `highlight_b` with subsong highlights via properties.
  - Normalized 8-bit PCM inputs to signed 16-bit in `BTMADPCMSample` and `encode_ym2608_adpcm()`, validated integer/sample_rate inputs, defaulted loaded sample `name=""`, and synchronized `root_delta_n` <-> `sample_rate` and `repeat*` <-> `loop_*` via properties.

## [0.7.0] - 2026-12-14

Adds full BambooTracker (`.btm`) NEC PC-98 YM2608 (OPNA) format support (`#35`).

### Added
- **BambooTracker `.btm` (`#35`)**:
  - Binary parser, two-stage structural probe (`is_valid_btm`, `is_damaged_btm`, `probe_btm`, cleanly rejecting unsupported future BCD versions `> 1.6.1` with `UnsupportedFormatError`), and canonical v1.6.1 (`0x010601`) writer via `BambooTrackerSong` supporting module versions `1.0.0`–`1.6.1` with automatic legacy migration (15-channel pre-v1.3 ADPCM synthesis, pre-v1.3.1 SSG noise pitch inversion, legacy instrument and sequence wire formats) and lossless unknown-section pass-through (`BTMRawSection`).
  - Multi-subsong (`BTMSubsong`) support for both Standard 16-channel (6 FM + 3 SSG + 6 Rhythm + 1 ADPCM) and FM3-expanded 19-channel layouts, 1–4 effect columns per channel, groove tables, custom mixer levels, invisible channels, bookmarks (`BTMBookmark`), and key signatures (`BTMKeySignature`).
  - Format-native OPNA synthesis structs (`BTMInstrument` for FM, SSG, ADPCM, and ADPCM Drumkit; `BTMProperties` with `BTMFMEnvelope`, `BTMFMOperator`, `BTMFMLFO`, `BTMSequence`, `BTMSequenceLoop`, `BTMDrumkitEntry`) and lazy YM2608 4-bit Delta-T ADPCM sample decoding/encoding (`BTMADPCMSample`, `decode_ym2608_adpcm`, `encode_ym2608_adpcm`) with raw wire pass-through and optional NumPy `from_numpy()`/`to_numpy()`.
  - Playback timing engine integration covering tempo mode (`tempo / 2.5` Hz), groove mode (`tick_frequency` Hz), `0Fxx` speed/tempo transitions, `0Oxx` groove switching, `0Bxx` order jumps, `0Dxx` pattern breaks, and `0Cxx` song end, plus full 40-effect decoding (`decode_btm_effect`, `BTM_EFFECT_NAMES`).
  - Sphinx API reference (`docs/api/bambootracker.rst`), three non-circular spec-built golden `.btm` fixtures (`tests/fixtures/`), truncation/mutation fuzzing, and 13-module official BambooTracker demo corpus verification (v1.0.2–v1.6.1, including bit-for-bit v1.6.1 parity).

## [0.6.1] - 2026-12-14

Post-release audit hardening release addressing GoatTracker 2 codec, timing, order-list/`Song` integration, and bulk-editing fixes (`#50`, `#51`).

### Fixed
- **GoatTracker 2 codec, serializer & timing (`#50`)**:
  - Accepted any order-list restart offset `>= len(body)` (such as `RST FF`) as a halt marker in `_decode_order_list()`, matching GoatTracker 2's playroutine.
  - Validated `Subsong` and `OrderMatrix` instances before inspecting `subsongs[0].n_channels` in `serialize_goattracker()` so corrupted structures always raise `FormatError`.
  - Reset `wavetables` and `samples` when reusing a `GoatTrackerSong` instance via `.load()`.
  - Fixed `iter_playback_rows()` to span `target_end - tick` when all channels halt asymmetrically, stop immediately when any channel has an empty order list, use `sub.n_rows` consistently for unallocated patterns, and reflect instrument 63 initial-tempo overrides in `sub.speeds`.
  - Clarified `E00` funktempo behavior in `docs/timing.md`.
- **`GoatTrackerSong` `Song`-contract, order-list & bulk editing (`#51`)**:
  - Overrode `remove_unused_instruments()` to read referenced patterns from `order_lists` and preserve GoatTracker 2's instrument 63 (slot 62) initial-tempo override in place when active.
  - Copied passed `GoatOrderList` instances in `set_order_list()` and deduplicated shared `GoatOrderStep` objects by `id()` in `remove_unused_tracks()`.
  - Aligned `remove_subsong(self, idx: int)` with `Song.remove_subsong()` (including shifting `current_subsong` when `idx < current_subsong`) and rejected non-empty subsong names in `add_subsong()`.
  - Added `_effective_n_orders()` / `_channel_order_track()` hooks on `Song` so empty channels and shorter per-channel order lists in `GoatTrackerSong` never leak or mutate phantom padded patterns across editing and inspection methods.
  - Synced `sub.n_rows` in `sync_orders_from_order_lists()` and aligned shared-pool empty-track diffing in `_diff.py`.

## [0.6.0] - 2026-12-14

Adds full GoatTracker 2 (`.sng`) Commodore 64 SID format support (`#34`).

### Added
- **GoatTracker 2 `.sng` (`#34`)**:
  - Binary parser, two-stage structural probe (distinguishing 3-channel mono and 6-channel stereo modules while rejecting GoatTracker 1.x `GTS!` and GoatTracker Ultra extended chunks cleanly with `UnsupportedFormatError`), and canonical `GTS5` writer via `GoatTrackerSong` supporting `GTS2`–`GTS5` with faithful version upgrades (inline speed-table extraction for `GTS2`, pulse-modulation speed doubling for `<GTS4`, and `first_wave` to `gate_timer` no-HR/legato migration for `<GTS5`).
  - Format-native SID synthesis structs (`GoatInstrument`, `GoatTableEntry` for `wave_table`, `pulse_table`, `filter_table`, `speed_table`) and native per-channel order lists (`GoatOrderList`, `GoatOrderStep`) preserving pattern repeats (`1..16`), sticky semitone transposes (`-16..+14`), and loop/halt markers alongside projected `OrderMatrix` access and multi-subsong (`1..32`) shared-pool pattern editing.
  - Frame-accurate two-phase per-channel GoatTracker 2 timing simulator in `iter_playback_rows()` supporting PAL (50 Hz), NTSC (60 Hz), multi-speed multipliers (`1..16`), global tempo (`F00`–`F7F`), per-channel tuplet tempo (`F80`–`FFF`), speed-table funktempo (`Exx`), instrument 63 initial tempo override, pattern repeats, variable pattern lengths (`1..128`), and halting order lists.
  - Effect decoding (`decode_goattracker_effect`, `GOATTRACKER_EFFECT_NAMES`), Sphinx API reference (`docs/api/goattracker.rst`), non-circular golden `.sng` fixtures (`tests/fixtures/`), truncation/mutation fuzzing, and 14-module real-world GoatTracker 2 corpus verification.

## [0.5.1] - 2026-12-14

Post-release audit hardening release addressing Vortex Tracker II codec/probe/spec parity, `VT2Song` bulk editing, and nested-`Song` diff formatting (`#45`, `#46`, `#47`).

### Fixed
- **Vortex Tracker II codec, probe & spec parity (`#45`)**:
  - Replaced non-ASCII `str.isdigit()` and unbounded `int()` conversions with strict ASCII bounded integer parsing (plus `re.ASCII` on section headers) so Unicode superscripts and huge digit strings always raise `FormatError`.
  - Embedded all 5 exact 96-entry AY period tables (`NoteTable` 0–4) for `EnvelopeAsNote` decoding, stripped leading/trailing whitespace on pattern rows (supporting 49-char `" C-2|..."` rows), and accepted `"---"`/`"..."` as empty envelope in 48-char rows.
  - Allocated empty 64-row (`DefPatLen`) tracks for omitted patterns referenced in `PlayOrder` so timing and saving match Vortex Tracker II.
  - Hardened `probe_vt2()` / `_parse_header_preview()` for UTF-8 BOM, multi-byte UTF-8 across the 8 KiB boundary, >8 KiB `[Module]` headers, late NUL bytes, and line-aware TurboSound `[Module]` counting skipping `[Info]...[/Info]`.
  - Aligned load/save limits and spec bounds (`Colors=` 32-bit signed integers up to 256 entries, `IntFreq` 100..10_000_000, `ChipFreq` 1..100_000_000, `MAX_VT2_ORNAMENT_LEN = 255` with `-128..127` offsets, empty key & `extra_metadata` header injection guards, duplicate `[PatternN]` cleanup, strict `Noise=DEC` sample shift parsing, and preserving `second_chip.show_info`/`info`).
  - Added full edit-time (`VT2SampleLine`, `VT2Sample`, `VT2Ornament`) and save-time (`FormatError` across `orders`, `tracks`, `Cell`, `note`, `pattern_env_noise`, `cell_env_orn`, rejecting `bool`) validation parity.
- **`VT2Song` bulk editing & variable pattern lengths (`#46`)**:
  - Overrode `remove_unused_instruments()` (sparse 1-based `VT2Sample.index` vs 0-based `cell.instrument`), `remove_unused_tracks()` (remapping/pruning `pattern_env_noise` and `cell_env_orn`), `copy_track_from()` (supporting variable-length patterns `1..256` and copying `cell_env_orn`), `clear_cell()`, `clear_channel_notes()`, and `_track_n_rows()` / channel track allocation using `_pattern_len()`.
- **Nested-`Song` diffing (`#47`)**:
  - Preserved index coordinate labels for nested dotted sections (such as `second_chip.cell`) in `SongDifference.__str__()` and forwarded remaining `max_differences` budget into recursive `diff_songs()` calls.

## [0.5.0] - 2026-12-14

Adds full Vortex Tracker II (`.vt2`) AY-3-8910 / YM2149 and TurboSound dual-chip format support (`#33`).

### Added
- **Vortex Tracker II `.vt2` (`#33`)**:
  - Plain-text `.vt2` parser, two-stage probe (rejecting generic `.ini` files and binary NUL data), and canonical writer via `VT2Song`, supporting CRLF/LF line endings, UTF-8 and Windows-1251 (`cp1251`) Cyrillic text, `Noise=HEX`/`DEC`, 48-char envelope-as-note rows, `[Info]...[/Info]` blocks, `Colors=`, unknown `[Module]` keys, variable per-pattern lengths (`1..256`), and TurboSound dual-chip (`second_chip`) modules.
  - Format-native AY synthesis dataclasses (`VT2Sample`, `VT2SampleLine`, `VT2Ornament`), row-level hardware envelope/noise (`get_row_envelope`/`set_row_envelope`, `get_row_noise`/`set_row_noise`) and per-channel envelope/ornament (`get_cell_envelope`/`set_cell_envelope`, `get_cell_ornament`/`set_cell_ornament`) helpers.
  - Effect decoding (`decode_vt2_effect`, `VT2_EFFECT_NAMES`), dot-notation effect coercion (`"B..3"` -> `Effect("B0", 3)`), and millihertz interrupt-rate timing (`int_freq / 1000.0` Hz, `speed`, `Bxxx`, `PlayOrder` loop marker `L`, and variable pattern lengths).
  - Recursive nested-`Song` diffing in `_diff.py` for TurboSound `second_chip`, Sphinx API reference (`docs/api/vt2.rst`), non-circular golden `.vt2` fixtures (`tests/fixtures/`), truncation/mutation fuzzing, and 13-module real-world Vortex Tracker II corpus verification.

## [0.4.1] - 2026-12-13

Post-release audit hardening release addressing DefleMask codec edge cases, core PCM/probe parity, and documentation (`#40`, `#41`, `#42`).

### Fixed
- **DefleMask (`.dmf`) (`#40`)**:
  - Delegated `DMFSong._coerce_effect()` to `super()._coerce_effect()` so empty strings `""` clear effect slots consistently with `Song` and all other format classes.
  - Normalized v27 zero-length sample cut points (`raw_len == 0`) to `(0, 0)` on load (matching Furnace and eliminating load-succeeds/save-fails contradictions).
  - Masked `DMFWavetable` wire values by `max_val` on decode (both legacy `< v14` 8-bit and `>= v14` 32-bit) and verified bit bounds on the raw pass-through save fast path.
  - Guarded `song.subsongs`, `sub.n_rows` (rejecting `bool`/`str`), and `cell.effects` in `serialize_dmf()` so corrupted fields always raise `FormatError`.
  - Synchronized `DMFSample.sample_rate` bidirectionally with `rate_idx` so mutating `sample_rate` persists on save and preserves `diff()` invariance.
- **Core PCM & Probing (`#41`)**:
  - Materialized lazy `_pending` data inside `Wavetable.width.setter` before resizing so `.width` changes persist across `.data`, `.to_numpy()`, and `.diff()`.
  - Implemented `FurnaceSample.from_numpy()` and `FTMDPCMSample.from_numpy()` overrides.
  - Initialized `_decoded_snapshot` in `SampleBuffer.__init__` when constructed with `data=` (and refreshed it in `declared_length.setter`) so explicit `declared_length` is honored on `DMFSample` and `FurnaceSample`.
  - Enforced exact class equality in `SampleBuffer.__eq__` and `Wavetable.__eq__` to preserve transitivity across subclasses.
  - Passed `filename` hints through `_probe_data()` while preserving `display_path` on returned `ProbeResult`, fixing FTM `.0cc`/`.dnm` dialect detection via `probe_file(path, filename=...)`.
- **Documentation (`#42`)**:
  - Added DefleMask (`.dmf`) timing rules to `docs/timing.md`, updated `docs/usage.md` and `docs/formats.md`, and updated `tests/test_golden_fixtures.py` docstring.

## [0.4.0] - 2026-12-13

Adds full DefleMask (`.dmf`) format support (`#32`).

### Added
- **DefleMask `.dmf` (`#32`)**:
  - Full read, inspect, edit, timing, probe, and write support via `DMFSong` across compressed and uncompressed `.dmf` containers (`v9`–`v27` / `0x09`–`0x1B`), writing canonical `v24` and auto-upgrading to `v25`/`v26`/`v27` when v25+ systems or pattern names, 6-bit NES+FDS wavetables, or v27 sample cut points are used.
  - All 16 DefleMask target systems (`DMF_SYSTEM_*`, `DMF_SYSTEMS`, `DMFSystemInfo`): Genesis, Genesis Ext. Ch3, SMS, SMS+OPLL, Game Boy, PC Engine, NES, NES+VRC7, NES+FDS, C64 SID 8580/6581, Arcade (YM2151+SegaPCM), Neo Geo / Ext. Ch2, MSX2 (AY+SCC), plus read-only legacy YMU759 (including 13-string metadata and 2-operator FM).
  - Format-native synthesis structs (`DMFInstrument`, `DMFFMParams`, `DMFFMOperator`, `DMFMacro`, `DMFC64Params`, `DMFGBParams`), lazy `DMFWavetable`, and lazy 8-bit/16-bit `DMFSample` with lossless wire pass-through and in-place mutation cache invalidation.
  - Effect decoding (`decode_dmf_effect`, `DMF_EFFECT_NAMES`) and frame/time-base playback timing (`time_base`, `tick_time_1`, `tick_time_2`, PAL/NTSC `frames_mode`, custom Hz, `09xx`, `0Fxx`, `0Bxx`, `0Dxx`).
  - Integrated into two-stage format detection (`probe_file`, `probe_bytes`, `detect_format`, `load_song`), Sphinx API reference (`docs/api/dmf.rst`), non-circular golden `.dmf` fixtures (`tests/fixtures/`), truncation/mutation fuzzing, and real-world DefleMask corpus verification.

## [0.3.1] - 2026-12-13

Audit hardening release addressing binary compatibility, edit-time/save-time parity, timing accuracy, DoS bounds, non-circular golden binary tests, documentation snippets, and release packaging checks.

### Fixed
- **Core (`#26`)**:
  - Detected in-place `SampleBuffer.data` mutations (`sample.data[i] = ...`, `.append(...)`) so cached raw payloads (`FTMDPCMSample._raw_dpcm`, `FurnaceSample._raw_payload`) are invalidated on save while read-only `.data`/`.to_floats()`/`.to_numpy()` keep lazy decoding and lossless pass-through intact; kept `Track.n_rows`, `Wavetable.width`, and `FurnaceSample.declared_length` live on container resize.
  - Enforced edit-time validation parity in `Song.copy_track_from()`, `Subsong.set_track()`, `Subsong.ensure_track()`, `Song.set_cell()` (rejecting raw `str`/`bytes` for `effects`, honoring global-effect overwrite protection), `Song.set_effect(..., if_occupied="free_channel")` on immutable Track 0, `Song`/`Subsong` string/pool checks, `pcm.py` finiteness/typecode validation, and `peek_zlib_prefix()` byte slicing on non-byte memoryviews.
  - Fixed `_diff.py` `<missing>` sentinel display and `NaN == NaN` comparison, `probe_file()` path preservation with `filename` hints, `Song.to_ascii()` column bar alignment, and `timing.py` `halt_stops_immediately=False`, dual-channel `LOOP_END`, single-order `BREAK_ROW` wrap, and bounded `SET_SPEED` slots.
- **Furnace (`#27`)**:
  - Fixed legacy `< 95` `PATR` header offset (always 8 bytes), preserved legacy `INFO` compatibility flags mapped to `CFLG` and `< 119` 32-bit chip flags, preserved trailing synthesis bytes when renaming legacy `< 127` `INST` blocks, normalized `< 58` `SMPL` `depth=0` to 16-bit PCM, fixed `FurnaceSample` DPCM (`depth=1`) and unsigned `'B'` 8-bit saving, preserved positional 3-slot `ADIR`/`ADI2` null entries, emitted spec-exact 120/180-entry `SM`/`NE` sample maps, and preserved `MA` macro header extension bytes.
  - Enforced decode memory budget on `FLAG`/`GROV` pointer tables in `_load_inf2()` (eliminating pointer-aliasing DoS), capped `SNG2`/`GROV` counts on load, fixed compressed `.fur` probe verification when `info_ptr > 60`, rejected `NaN` floats on load/save, fixed dynamic `09xx`/`0Fxx` speed-slot tracking, made `FFxx` halt on tick 0, and added missing standard `FURNACE_EFFECT_NAMES`.
  - Verified against upstream `tildearrow/furnace` (`fur.cpp`) and real v245/v251 modules that `PATN.channel` is unconditionally 1 byte (`u8`) across all versions and removed the unused `version >= 252` branch.
- **FamiTracker / 0CC / Dn-FamiTracker (`#28`)**:
  - Replaced fabricated 18-byte `DN_FTM_MAGIC` with support for both standard 18-byte `b"FamiTracker Module"` and Dn-FamiTracker 0.5.0+ 21-byte `b"Dn-FamiTracker Module"`, with canonical `0x0440` saves always emitting `b"FamiTracker Module"` and dialect (`ftm`/`0cc`/`dn`) detected from real blocks and filename hints.
  - Preserved 0CC/Dn echo notes `^0`..`^3`, unknown effect IDs (`#XX`), and `EF_PORTAOFF` (`#07`) without mutation; fixed custom `engine_speed` tempo calculation (`tick_hz = 0.4 * tempo`), immediate `C00` halt, same-row `Bxx`+`Dyy` precedence, legacy/0.5.0 beta block versions (`PARAMS` v1/v2/v7–v9, `HEADER` v4, `FRAMES` v1/v2, `PATTERNS` v6, `SEQUENCES` v1/v2, `INST_FDS` v2, non-NUL `COMMENTS`), `DPCM SAMPLES` `sidx >= 64` raising `FormatError`, `FTMSubsong` speed/tempo/tick_hz/highlight synchronization, channel-aware noise vs pitch note validation, and top-level `FTM_INST_HOLD` export.
- **AHX & HivelyTracker (`#29`)**:
  - Enabled editing, `transpose()`, and `clear_channel_notes()` on real modules with non-empty Track 0 (`b6 & 0x80 == 0`), enforced `THX\x00` `speed_multiplier = 1` (auto-upgrading to `THX\x01` on save when v1 features are used), re-validated all header/instrument/PList fields on save (`FormatError`, never bitmasking or raw `TypeError`), enforced `name_ptr >= min_offset` and payload length bounds in probes/loader, aligned AHX (`63`) vs HVL (`64`) instrument limits, fixed same-row `Dyy`+`Bxx`, `F00`+`F06`, multi-subsong `get_used_instruments(scope="order")`, HVL raw `Effect("0", 0)` normalization, and load warnings.
- **Testing, Docs & CI (`#30`, `#31`)**:
  - Added 15 non-circular spec-verified golden binary fixtures under `tests/fixtures/` (`tests/test_golden_fixtures.py`), hardened `tests/test_local_corpus.py` (strict probe accounting + `hvl2wav` saved-file & edited-file oracle checks), expanded fuzzing with surviving-load re-serialization and DoS regressions (`tests/test_fuzz_truncation.py`), and fixed `benchmarks/scan.py` `--limit`, empty-args exit code, and median `total_ms`.
  - Fixed `docs/usage.md` quickstart, added automated `tests/test_doc_snippets.py` for `README.md` and `docs/usage.md`, added release-tag match and full `pytest` verification to `.github/workflows/publish.yml`, and verified `LICENSE` presence + zero mandatory `Requires-Dist` in `.github/scripts/check_dist.py`.

## [0.3.0] - 2026-12-13

First public PyPI release covering milestones `v0.1.0` (core + Furnace), `v0.2.0` (FamiTracker / 0CC / Dn-FamiTracker), and `v0.3.0` (AHX / HivelyTracker).

### Added
- **Core framework (`v0.1.0`)**:
  - Uniform `(order_idx, row, channel)` addressing, variable 1–8 effect columns, multi-subsong containers (`Song`, `Subsong`, `OrderMatrix` with optional per-entry transposes, lazy sparse `Track._from_cells()`, `__slots__` `Cell`, frozen `__slots__` views).
  - Frame/tick/groove-driven playback timing engine (`timing.py`, `Song.iter_playback_rows()`, `Song.get_duration()`, `LoopRules`, `TimingSetup`, `TimingEvent`).
  - Structural diff engine (`Song.diff()`), two-stage format detection & probing (`probe_file`, `probe_bytes`, `detect_format`, `detect_format_from_bytes`), and automatic loader (`load_song`, `load_song_from_bytes`).
  - Lazy `_pending` `SampleBuffer` and `Wavetable` PCM containers with stdlib converters (`as_pcm`, `pcm_to_floats`, `floats_to_pcm`, `decode_dpcm_1bit`, `encode_dpcm_1bit`) and optional lazy-imported NumPy bridge (`to_numpy()`, `from_numpy()`, `pcm_to_numpy()`, `numpy_to_pcm()`).
  - Unified path, binary stream, and in-memory bytes I/O (`_io.py`) with `filename` hint precedence, seekable stream restoration, bounds-checked `BinaryReader`/`BinaryWriter`, guarded zlib decompression, `RawBlock` pass-through integrity cache, and PEP 561 `py.typed` typing annotations.
- **Furnace `.fur` (`v0.1.0`)**:
  - Full read, inspect, edit, timing, probe, and write support (`FurnaceSong`, `FurnaceSubsong`, `FurnaceChip`, `FurnaceInstrument`, `FurnaceWavetable`, `FurnaceSample`).
  - Typed feature dataclasses for major chips (`FM`, `MA`, `O1`–`O4`, `64`, `GB`, `SM`, `LD`, `SN`, `N1`, `FD`, `WS`, `NE`) plus lossless `RawFeatureBlock` and unknown element pass-through; legacy `INFO`/`SONG`/`PATR`/`INST`/`SMPL` (including v<100 `size == 0` blocks) and modern `INF2`/`SNG2`/`PATN`/`INS2`/`SMP2`/`WAVE`/`GROV`/`FLAG`/`CFLG`/`CMNT`/`ADI2` support, `FREQ:` raw frequency notes (v248), and cumulative decoded-payload memory bounds.
- **FamiTracker / 0CC-FamiTracker / Dn-FamiTracker `.ftm`/`.0cc`/`.dnm` (`v0.2.0`)**:
  - Full read, inspect, edit, timing, probe, and write support (`FTMSong`, `FTMSubsong`, chip-native `FTMInstrument` for 2A03/VRC6/VRC7/FDS/MMC5/N163/S5B, `FTMSequence`, lossless lazy `FTMDPCMSample`, `GROOVES`, `BOOKMARKS`, `PARAMS_EXTRA`, and unknown block pass-through).
  - Full `effect_t` (`0..44`) chip-dispatched effect codec, NES noise notation (`0-#..F-#`), 0CC/Dn instrument hold (`FTM_INST_HOLD` / `0x41`), PAL (125 BPM) / NTSC (150 BPM) / custom refresh & `tempo=0` timing, Groove 0 support, and legacy v1–v5 block compatibility.
- **AHX `.ahx` & HivelyTracker `.hvl` (`v0.3.0`)**:
  - Separate `AHXSong` (4 ch, 1 FX col) and `HVLSong` (4–16 ch stereo, 2 FX cols, `mixgain`, `stereo_mode`) sharing a binary codec (`AHXInstrument`, `PListEntry`, shared track pool with immutable empty track 0, per-position signed transposes, multi-subsong start positions, 0-based Python instrument indices).
  - 50 Hz × `speed_multiplier` timing, cross-row BCD `0xx`+`Bxx` and `Dxx`, immediate `F00` halt, and multi-subsong order-end termination cross-checked against `hvl2wav`.
- **Verification, docs & publishing**:
  - Systematic truncation & mutation fuzzing (`tests/test_fuzz_truncation.py`), opt-in real-world corpus verification (`tests/test_local_corpus.py`), scan benchmark (`benchmarks/scan.py`), Sphinx + Furo documentation (`docs/`), and PyPI Trusted Publishing workflow (`.github/workflows/publish.yml`).
