# Security Model & Resource Limits

`pulseroll` treats every module file, standalone instrument/patch file, and compressed
container as **untrusted binary or text data**. This document states the library's threat
model, defensive boundaries, configurable resource caps, and remaining operational
considerations.

## Threat Model & Host Isolation

- **Strict data-only parsing:** `pulseroll` is implemented in pure Python using the
  standard library only (optional NumPy is strictly for numeric PCM arrays). It never
  calls `eval`, `exec`, `subprocess`, `ctypes`/`cffi`, `pickle.loads`, or network client
  APIs when probing, loading, inspecting, timing, linting, or exporting files.
- **Embedded target machine code (`.sf2` 6502/6510 drivers):** SID Factory II modules
  embed a Commodore 64 6502/6510 playroutine inside a 64 KiB C64 memory image. `pulseroll`
  parses the structured header blocks and music tables purely as data and preserves the
  driver bytes verbatim for round-tripping. It **never** executes 6502/6510 instructions on
  the host CPU or grants target code access to the Python runtime.
- **Filesystem isolation:** File-controlled strings (song titles, instrument names,
  archive member paths, gzip `FNAME` headers) are never used to construct write paths or
  resolve additional files on disk. ZIP extraction operates purely in memory via
  `ZipFile.open()` and never extracts archive members to the filesystem (eliminating
  ZipSlip path traversal).
- **XML hardening (`.aks`):** Arkos Tracker XML parsing uses Expat directly with
  `StartDoctypeDeclHandler`, `EntityDeclHandler`, `UnparsedEntityDeclHandler`, and
  `ExternalEntityRefHandler` disabled, rejecting `<!DOCTYPE>` and `<!ENTITY>` declarations
  across all XML encodings supported by Expat (UTF-8, UTF-16, US-ASCII, and ISO-8859-1;
  unsupported encodings such as UTF-32 are rejected outright) and forbidding external entity
  or network resolution.
- **CLI terminal sanitization:** Text and `--json` outputs from the `pulseroll` CLI escape
  or strip ANSI/C0/DEL/C1 terminal control sequences so untrusted module metadata cannot
  inject terminal escape sequences.

## Input & Decompression Resource Limits

All public loading, probing, and format-detection APIs (`load_song`, `load_song_from_bytes`,
`Song.from_file`, `Song.from_bytes`, `probe_file`, `probe_bytes`, `detect_format`,
`detect_format_from_bytes`, `load_instrument`, `load_instrument_from_bytes`,
`probe_instrument`, `probe_instrument_bytes`, `detect_instrument_format`,
`detect_instrument_format_from_bytes`, and standalone patch `from_file` / `from_bytes`
methods) enforce two **semantically distinct** configurable limits:

| Parameter | Default | Scope |
|---|---|---|
| `max_input_bytes` (`DEFAULT_MAX_INPUT_BYTES`) | `64 MiB` | Maximum raw input bytes accepted from a file path, seekable/non-seekable stream, or in-memory buffer (whether uncompressed or compressed) **before** unbounded reads, buffer copies, or decompression. |
| `max_decompressed_bytes` (`DEFAULT_MAX_DECOMPRESSED_BYTES`) | `64 MiB` | Maximum decompressed payload bytes produced by transparent `.gz`, `.bz2`, `.xz`/`.lzma`, `.zip` containers or format-internal zlib/LZSS/RLE decompression. |

### Pre-Index ZIP Metadata Validation

Before passing any `.zip` container (path, seekable stream, non-seekable stream, or bytes)
to `zipfile.ZipFile`, `pulseroll` parses the End of Central Directory (including ZIP64 EOCD
Locator and Record) and walks the raw central-directory `PK\x01\x02` records directly:

- Rejects archives whose central directory exceeds `2 MiB` (`DEFAULT_MAX_ZIP_CD_BYTES`)
  before reading it.
- Rejects archives declaring or actually containing more than `1,024` entries
  (`DEFAULT_MAX_ZIP_ENTRIES`) — without trusting a forged EOCD `entries_total` field —
  before `zipfile.ZipFile` allocates `ZipInfo` objects.
- Rejects encrypted members, multi-disk archives, and oversized LZMA/Zstandard/Deflate
  streams within `max_decompressed_bytes`.

### Playback Simulation & Binary Parser Bounds

- Every binary reader (`BinaryReader`) enforces explicit offset/length bounds and raises
  `TruncatedDataError` or `FormatError` (never raw `struct.error`, `IndexError`, or
  `zlib.error`).
- Playback timing, loop detection, reachability analysis, MIDI export, and note-event
  timelines enforce `max_steps` (default `250_000` simulated rows) and `max_loops` to
  guarantee termination on malformed jump loops or recursive pattern-loop effects.
- Lazy sample and wavetable buffers defer decoding until explicitly accessed and never
  cache truncated raw pass-through blocks.

## Interactive HTML Report Security (`to_html` / `save_html`)

Generated `.html` dossiers cross a browser trust boundary and enforce defense-in-depth:

- **Context-appropriate escaping:** All file-controlled strings (titles, authors, channel
  names, instrument/sample/wavetable metadata, effect descriptions, lint diagnostics) are
  stripped of XML-invalid control characters and unpaired Unicode surrogates and HTML-escaped
  with `html.escape(..., quote=True)`. Embedded `<script type="application/json">` payloads
  additionally escape `<`, `>`, `&`, `\u2028`, `\u2029`, `\ufffe`, `\uffff`, and C1 controls
  so `</script>` or `<!--` sequences cannot break out of the script element.
- **Safe DOM construction:** Embedded JavaScript never calls `innerHTML`, `outerHTML`,
  `insertAdjacentHTML`, `document.write`, `eval`, or `Function`. Metadata is inserted via
  `textContent`, `document.createTextNode()`, and explicit attributes, with hex color
  validation and SVG sanitization on subsong switching.
- **Zero-network isolation & CSP:** Reports emit zero external URLs (`<link>`, `<script src>`,
  `@import`, remote fonts/CDNs) and embed a strict Content-Security-Policy header:
  `default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'`.
- **Resource budgets & pattern deduplication:** Shared tracks and decoded effect
  descriptors are stored once per subsong and referenced by ID rather than duplicated per
  order. Note events are collected incrementally up to the configured cap without eagerly
  materializing unbounded event lists. Aggregate budgets are configurable via:
  - `max_notes` (default `8_000` per subsong)
  - `max_total_notes` (`DEFAULT_HTML_MAX_TOTAL_NOTES`, default `32_000` across subsongs)
  - `max_pattern_cells` (`DEFAULT_HTML_MAX_PATTERN_CELLS`, default `50_000` unique cells across subsongs)
  - `max_html_bytes` (`DEFAULT_HTML_MAX_HTML_BYTES`, default `16 MiB` UTF-8 output; raises `FormatError` if exceeded)
  - Disabling sections (`include_piano_roll=False`, `include_patterns=False`, `include_instruments=False`) skips generation work for those sections entirely.

## Remaining Operational Considerations

- **Application-level limits:** The `64 MiB` input/decompression and `16 MiB` HTML defaults
  accommodate large legitimate multi-sample Furnace and FamiTracker modules. Web services
  or multi-tenant pipelines handling untrusted uploads should pass tighter per-request caps
  (`max_input_bytes`, `max_decompressed_bytes`, `max_total_notes`, `max_pattern_cells`,
  `max_html_bytes`) and enforce OS-level CPU/memory timeouts around worker processes.
- **Python `pickle`:** `pulseroll` never unpickles untrusted input itself, though `Song`
  objects support Python `pickle` for trusted IPC/caching. Never pass untrusted bytes to
  `pickle.loads()`.
- **Browser CSP note:** Inline `<style>` and `<script>` remain enabled in standalone HTML
  reports so the offline interactive inspector works from `file://` without a web server.
  Applications embedding reports in a web origin should serve them on an isolated sandbox
  origin or with `Content-Disposition: attachment`.
