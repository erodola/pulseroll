# Usage Guide

`pulseroll` is under active pre-alpha development (`v0.1.0.dev0`).

## Core Conventions

- **Uniform coordinates:** Every reader and writer addresses cells by `(order_idx, row, channel)` (0-based).
- **Per-channel order matrices:** `orders[order_idx][channel]` (and `orders[order_idx, channel]`) maps an order row and channel to a track index.
- **Instrument indices:** 0-based across all formats (`None` means no instrument set in a cell).
- **Variable effect columns:** Cells store 1–8 effect columns (`cell.effects`), with explicit `column` addressing and `if_occupied` placement rules.
- **In-memory binary I/O:** Paths (`str | os.PathLike`), readable/writable binary streams (`BinaryIO`), and raw `bytes` (`*_from_bytes` / `to_bytes`) are supported across loading, probing, and saving.
