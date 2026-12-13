# Timing Model

Chip-tracker playback is driven by **frame tick clocks** (such as NTSC 60 Hz, PAL 50 Hz, custom rates, or VBI multipliers) combined with **speed / groove tables** and flow-control commands (order jumps, row breaks, halts, pattern loops, and row delays).

`pulseroll` models playback simulation directly around `(tick_hz, speeds/grooves, virtual_tempo, loop_rules)` rather than legacy BPM-only formulas. Full documentation for `pulseroll.timing` will be added as Phase 0 lands.
