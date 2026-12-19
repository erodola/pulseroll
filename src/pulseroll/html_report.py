"""Self-contained, offline, XSS-safe interactive HTML song report exporter.

Generates a single portable ``.html`` file with embedded CSS, inline SVG piano
roll & wavetable previews, annotated pattern/order inspector with human-readable
:meth:`~pulseroll.song.Song.decode_effect` popovers, and instrument/patch cards
across all 14 chip-tracker formats — with zero external network requests.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import IO, TYPE_CHECKING, Any, BinaryIO, Literal, TextIO

from ._validation import validate_bool, validate_float, validate_int
from .analysis import find_unreachable_orders, get_loop_info
from .errors import FormatError
from .export import song_to_dict
from .lint import LintReport, lint_song
from .timeline import NoteEvent

if TYPE_CHECKING:
    from .song import Song

__all__ = [
    "DEFAULT_HTML_MAX_HTML_BYTES",
    "DEFAULT_HTML_MAX_PATTERN_CELLS",
    "DEFAULT_HTML_MAX_TOTAL_NOTES",
    "export_html_report",
    "song_to_html",
]

HTMLTheme = Literal["dark", "light", "auto"]

DEFAULT_HTML_MAX_TOTAL_NOTES = 32_000
DEFAULT_HTML_MAX_PATTERN_CELLS = 50_000
DEFAULT_HTML_MAX_HTML_BYTES = 16 * 1024 * 1024  # 16 MiB serialized UTF-8 cap
_MAX_INSTRUMENT_CARDS = 512
_MAX_ASSET_NAME_LEN = 256
_MAX_ASSET_KIND_LEN = 96
_MAX_LINT_TEXT_LEN = 1024
_MAX_WAVETABLE_SPARKLINE_POINTS = 256

_SVG_NS = "http://www.w3.org/2000/svg"
_OFFLINE_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'"
)


@dataclass(slots=True)
class _ReportBudget:
    """Aggregate resource budget shared across all subsongs in a single HTML report."""

    remaining_notes: int
    remaining_cells: int
    max_html_bytes: int
    estimated_bytes: int = 0

    def consume_bytes(self, n: int) -> None:
        self.estimated_bytes += n
        if self.estimated_bytes > self.max_html_bytes:
            raise FormatError(
                f"HTML report exceeds max_html_bytes limit ({self.max_html_bytes} bytes)."
            )

_CHANNEL_PALETTE: tuple[str, ...] = (
    "#58a6ff",
    "#f78166",
    "#3fb950",
    "#d2a8ff",
    "#f2cc60",
    "#56d4dd",
    "#ff7b72",
    "#a5d6ff",
    "#7ee787",
    "#ffa657",
    "#e3b341",
    "#bc8cff",
)


_XML_INVALID_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]")
_JSON_CTRL_ESCAPE_RE = re.compile(r"[\x7f-\x9f]")
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def _esc(val: Any) -> str:
    cleaned = _XML_INVALID_CTRL_RE.sub("", str(val))
    return html.escape(cleaned, quote=True)


def _trunc_str(val: Any, max_len: int) -> str:
    s = str(val)
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


def _utf8_len(val: str) -> int:
    return len(val.encode("utf-8", errors="replace"))


def _safe_json_for_script(obj: Any) -> str:
    """Serialize ``obj`` to JSON safe for embedding inside an HTML ``<script>`` tag."""
    raw = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    raw = _SURROGATE_RE.sub("\ufffd", raw)
    escaped = (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .replace("\ufffe", "\\ufffe")
        .replace("\uffff", "\\uffff")
    )
    return _JSON_CTRL_ESCAPE_RE.sub(lambda m: f"\\u{ord(m.group(0)):04x}", escaped)


def _fmt_dur(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds < 0.0:
        return "0:00.00"
    total_ms = round(seconds * 1000.0)
    mins, rem_ms = divmod(total_ms, 60_000)
    secs = rem_ms / 1000.0
    return f"{mins}:{secs:05.2f}"


def _fmt_tick_label(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds < 0.0:
        return "0:00"
    mins, secs = divmod(round(seconds), 60)
    return f"{mins}:{secs:02d}"


def _choose_time_tick_step(duration: float) -> float:
    for cand in (1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0, 900.0, 1800.0, 3600.0):
        if duration / cand <= 14.0:
            return cand
    return max(3600.0, math.ceil((duration / 12.0) / 600.0) * 600.0)


def _channel_color(ch: int) -> str:
    return _CHANNEL_PALETTE[ch % len(_CHANNEL_PALETTE)]


def _channel_labels(
    song: Song,
    sub_idx: int,
    extra_chips: dict[int, str | None] | None = None,
) -> list[str]:
    sub = song.subsongs[sub_idx]
    headers = song._ascii_channel_headers(sub, range(sub.n_channels))
    is_vt2 = song.FORMAT_NAME == "vt2"
    has_aux = song._auxiliary_song() is not None
    labels: list[str] = []
    for ch in range(sub.n_channels):
        if is_vt2 and 0 <= ch < 3:
            default_vt2 = ("A", "B", "C")[ch]
            custom_hdr = sub.channel_names[ch].strip() if ch < len(sub.channel_names) else ""
            if custom_hdr and custom_hdr != default_vt2:
                labels.append(custom_hdr)
            else:
                prefix = "AY1" if has_aux else "AY"
                labels.append(f"{prefix} {default_vt2}")
        elif headers and ch < len(headers) and headers[ch].strip():
            labels.append(headers[ch].strip())
        else:
            chip = song._channel_chip(sub_idx, ch)
            if chip:
                labels.append(f"{chip} {ch}")
            else:
                labels.append(f"CH{ch}")
    if extra_chips:
        max_extra = max(extra_chips)
        aux_song = song._auxiliary_song()
        for ch in range(sub.n_channels, max_extra + 1):
            ev_chip = extra_chips.get(ch)
            if (is_vt2 and has_aux or ev_chip == "AY-3-8910 #2") and 0 <= ch - sub.n_channels < 3:
                aux_ch = ch - sub.n_channels
                default_vt2 = ("A", "B", "C")[aux_ch]
                aux_hdr = ""
                if aux_song is not None and aux_song.subsongs:
                    aux_sub = aux_song.subsongs[0]
                    if aux_ch < len(aux_sub.channel_names):
                        aux_hdr = aux_sub.channel_names[aux_ch].strip()
                if aux_hdr and aux_hdr != default_vt2:
                    labels.append(aux_hdr)
                else:
                    labels.append(f"AY2 {default_vt2}")
            else:
                name = song._midi_channel_name(sub_idx, ch, ev_chip)
                labels.append(name.strip() if name and name.strip() else f"CH{ch}")
    return labels


def _build_piano_roll_svg(
    song: Song,
    sub_idx: int,
    events: Sequence[NoteEvent],
    *,
    total_seconds: float,
    max_seconds: float | None,
    loop_intro_seconds: float | None,
    labels: Sequence[str],
    max_notes: int = 8000,
    max_end_seconds: float | None = None,
) -> tuple[str, bool, int, int]:
    """Render an inline SVG piano roll (or row-grid fallback).

    Returns ``(svg_html, is_fallback, rendered_count, total_count)``.
    """
    sub = song.subsongs[sub_idx]
    all_pitched = [ev for ev in events if ev.midi_note is not None]
    pitched = all_pitched[:max_notes]

    ev_end = max_end_seconds if max_end_seconds is not None else max((ev.end_seconds for ev in events), default=0.0)
    base_dur = max(total_seconds, ev_end)
    if max_seconds is not None:
        if max_seconds > 0.0:
            duration = min(base_dur, max_seconds) if base_dur > 0.0 else max_seconds
        else:
            duration = 0.1
    else:
        duration = base_dur
    duration = max(duration, 0.1)

    svg_w = max(720, min(2800, int(duration * 42.0) + 96))
    left_pad = 54
    right_pad = 18
    top_pad = 24
    bot_pad = 26
    plot_w = svg_w - left_pad - right_pad

    if pitched:
        min_midi = max(0, min(ev.midi_note for ev in pitched if ev.midi_note is not None) - 2)
        max_midi = min(127, max(ev.midi_note for ev in pitched if ev.midi_note is not None) + 2)
        if max_midi - min_midi < 12:
            mid = (min_midi + max_midi) // 2
            min_midi = max(0, mid - 6)
            max_midi = min(127, mid + 6)
        pitch_span = max(1, max_midi - min_midi + 1)
        row_h = max(4.0, min(11.0, 260.0 / pitch_span))
        plot_h = pitch_span * row_h
        svg_h = int(top_pad + plot_h + bot_pad)

        parts: list[str] = [
            f'<svg xmlns="{_SVG_NS}" class="pr-svg" viewBox="0 0 {svg_w} {svg_h}" '
            f'preserveAspectRatio="xMinYMin meet" '
            f'width="{svg_w}" height="{svg_h}" role="img" aria-label="Piano roll timeline">'
        ]
        parts.append(
            f'<rect x="{left_pad}" y="{top_pad}" width="{plot_w}" height="{plot_h:.1f}" '
            f'class="pr-bg" rx="4"/>'
        )
        for m in range(min_midi, max_midi + 1):
            if m % 12 == 0:
                y = top_pad + (max_midi - m) * row_h
                oct_num = (m // 12) - 1
                parts.append(
                    f'<line x1="{left_pad}" y1="{y:.1f}" x2="{left_pad + plot_w}" y2="{y:.1f}" class="pr-grid"/>'
                )
                parts.append(
                    f'<text x="{left_pad - 6}" y="{y + row_h * 0.7:.1f}" class="pr-axis-label" '
                    f'text-anchor="end">C-{oct_num}</text>'
                )

        tick_step = _choose_time_tick_step(duration)
        t = 0.0
        while t <= duration + 1e-6:
            x = left_pad + (t / duration) * plot_w
            parts.append(
                f'<line x1="{x:.1f}" y1="{top_pad}" x2="{x:.1f}" y2="{top_pad + plot_h:.1f}" class="pr-grid-v"/>'
            )
            parts.append(
                f'<text x="{x:.1f}" y="{top_pad + plot_h + 15:.1f}" class="pr-axis-label" '
                f'text-anchor="middle">{_esc(_fmt_tick_label(t))}</text>'
            )
            t += tick_step

        if loop_intro_seconds is not None and 0.0 < loop_intro_seconds < duration:
            lx = left_pad + (loop_intro_seconds / duration) * plot_w
            parts.append(
                f'<line x1="{lx:.1f}" y1="{top_pad}" x2="{lx:.1f}" y2="{top_pad + plot_h:.1f}" class="pr-loop-line"/>'
            )
            parts.append(
                f'<text x="{lx + 4:.1f}" y="{top_pad - 6}" class="pr-loop-label">LOOP</text>'
            )

        for ev in pitched:
            assert ev.midi_note is not None
            x = left_pad + (min(ev.start_seconds, duration) / duration) * plot_w
            eff_dur = max(0.0, min(ev.end_seconds, duration) - min(ev.start_seconds, duration))
            w = max(2.0, (eff_dur / duration) * plot_w)
            y = top_pad + (max_midi - ev.midi_note) * row_h
            h = max(2.2, row_h - 1.0)
            color = _channel_color(ev.channel)
            ch_lbl = labels[ev.channel] if 0 <= ev.channel < len(labels) else f"CH{ev.channel}"
            inst_str = f"inst={ev.instrument}" if ev.instrument is not None else "inst=-"
            tip = (
                f"{ev.note} (MIDI {ev.midi_note}) | {ch_lbl} | {inst_str} | "
                f"t={ev.start_seconds:.2f}s dur={ev.duration_seconds:.2f}s | "
                f"ord={ev.order_idx} row={ev.row} ({ev.end_reason})"
            )
            parts.append(
                f'<rect class="pr-note" data-ch="{ev.channel}" '
                f'x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="1.5" '
                f'fill="{color}"><title>{_esc(tip)}</title></rect>'
            )
        parts.append("</svg>")
        return "".join(parts), False, len(pitched), len(all_pitched)

    # Fallback: Row-activity / channel strip timeline SVG (for unpitched/percussion/empty songs)
    n_ch = max(1, sub.n_channels, len(labels), max((ev.channel + 1 for ev in events), default=0))
    lane_h = 22.0
    plot_h = n_ch * lane_h
    svg_h = int(top_pad + plot_h + bot_pad)
    parts = [
        f'<svg xmlns="{_SVG_NS}" class="pr-svg" viewBox="0 0 {svg_w} {svg_h}" '
        f'preserveAspectRatio="xMinYMin meet" '
        f'width="{svg_w}" height="{svg_h}" role="img" aria-label="Channel activity timeline">'
    ]
    parts.append(
        f'<rect x="{left_pad}" y="{top_pad}" width="{plot_w}" height="{plot_h:.1f}" class="pr-bg" rx="4"/>'
    )
    for ch in range(n_ch):
        y = top_pad + ch * lane_h
        ch_lbl = labels[ch] if ch < len(labels) else f"CH{ch}"
        parts.append(
            f'<line x1="{left_pad}" y1="{y:.1f}" x2="{left_pad + plot_w}" y2="{y:.1f}" class="pr-grid"/>'
        )
        parts.append(
            f'<text x="{left_pad - 6}" y="{y + lane_h * 0.65:.1f}" class="pr-axis-label" '
            f'text-anchor="end">{_esc(ch_lbl[:8])}</text>'
        )

    rendered = 0
    total_count = 0
    if events:
        total_count = len(events)
        for ev in events[:max_notes]:
            rendered += 1
            x = left_pad + (min(ev.start_seconds, duration) / duration) * plot_w
            eff_dur = max(0.0, min(ev.end_seconds, duration) - min(ev.start_seconds, duration))
            w = max(3.0, (eff_dur / duration) * plot_w)
            y = top_pad + ev.channel * lane_h + 3.0
            h = lane_h - 6.0
            ch_lbl = labels[ev.channel] if 0 <= ev.channel < len(labels) else f"CH{ev.channel}"
            tip = f"{ev.note or 'event'} | {ch_lbl} | t={ev.start_seconds:.2f}s | ord={ev.order_idx} row={ev.row}"
            parts.append(
                f'<rect class="pr-note" data-ch="{ev.channel}" '
                f'x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="2" '
                f'fill="{_channel_color(ev.channel)}"><title>{_esc(tip)}</title></rect>'
            )
    elif max_seconds is None or max_seconds > 0.0:
        n_ord = song._effective_n_orders(sub)
        if n_ord > 0:
            total_slots = max(1, n_ord * max(1, sub.n_rows))
            stop_scan = False
            for o in range(n_ord):
                if stop_scan:
                    break
                for ch in range(sub.n_channels):
                    if stop_scan:
                        break
                    tid = song._channel_order_track(sub, o, ch)
                    if tid is None:
                        continue
                    tr = sub.get_track(ch, tid)
                    if tr is None:
                        continue
                    for r, cell in tr.iter_nonempty():
                        total_count += 1
                        if rendered >= max_notes:
                            stop_scan = True
                            break
                        rendered += 1
                        pos = o * max(1, sub.n_rows) + r
                        x = left_pad + (pos / total_slots) * plot_w
                        y = top_pad + ch * lane_h + 4.0
                        tip = f"{cell.note or 'cell'} | ch={ch} | ord={o} row={r}"
                        parts.append(
                            f'<rect class="pr-note" data-ch="{ch}" '
                            f'x="{x:.1f}" y="{y:.1f}" width="3.5" height="{lane_h - 8.0:.1f}" rx="1.5" '
                            f'fill="{_channel_color(ch)}"><title>{_esc(tip)}</title></rect>'
                        )
    parts.append("</svg>")
    return "".join(parts), True, rendered, total_count


def _downsample_int_sequence(seq: Sequence[Any], max_points: int = _MAX_WAVETABLE_SPARKLINE_POINTS) -> list[int]:
    n = len(seq)
    if n <= max_points:
        return [int(x) for x in seq]
    if max_points <= 1:
        return [int(seq[0])]
    step = (n - 1) / (max_points - 1)
    return [int(seq[round(i * step)]) for i in range(max_points)]


def _build_wavetable_sparkline(
    values: Sequence[int],
    *,
    max_points: int = _MAX_WAVETABLE_SPARKLINE_POINTS,
) -> str:
    if not values:
        return ""
    sampled = _downsample_int_sequence(values, max_points=max_points)
    lo = min(sampled)
    hi = max(sampled)
    span = max(1, hi - lo)
    w = 96.0
    h = 28.0
    n = len(sampled)
    pts: list[str] = []
    for i, v in enumerate(sampled):
        x = (i / max(1, n - 1)) * (w - 4.0) + 2.0
        y = h - 3.0 - ((v - lo) / span) * (h - 6.0)
        pts.append(f"{x:.1f},{y:.1f}")
    return (
        f'<svg xmlns="{_SVG_NS}" class="wt-spark" viewBox="0 0 {int(w)} {int(h)}" '
        f'width="{int(w)}" height="{int(h)}" aria-label="Wavetable preview">'
        f'<polyline fill="none" stroke="currentColor" stroke-width="1.5" points="{" ".join(pts)}"/></svg>'
    )


def _read_wavetable_samples_non_mutating(
    wt_obj: Any,
    *,
    max_points: int = _MAX_WAVETABLE_SPARKLINE_POINTS,
) -> list[int]:
    """Read wavetable samples without triggering lazy ``_pending`` mutation."""
    dec_view = getattr(wt_obj, "_decoded_view", None)
    if callable(dec_view):
        try:
            vals = dec_view()
            return _downsample_int_sequence(vals, max_points=max_points)
        except Exception:
            pass
    to_list = getattr(wt_obj, "to_list", None)
    if callable(to_list):
        try:
            return _downsample_int_sequence(to_list(), max_points=max_points)
        except Exception:
            pass
    data = getattr(wt_obj, "data", None)
    if data is not None:
        return _downsample_int_sequence(data, max_points=max_points)
    return []


def _summarize_value(val: Any, *, max_len: int = 80) -> str:
    if val is None:
        return "—"
    if isinstance(val, bool):
        return "yes" if val else "no"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, (bytes, bytearray, memoryview)):
        return f"<{len(val)} bytes>"
    if isinstance(val, str):
        return val if len(val) <= max_len else val[: max_len - 1] + "…"
    if isinstance(val, list):
        if not val:
            return "[]"
        head = val[:10]
        if all(isinstance(x, (int, float)) for x in head):
            preview = ",".join(str(x) for x in head)
            return f"[{preview}{', …' if len(val) > 10 else ''}] ({len(val)})"
        return f"[{len(val)} items]"
    if isinstance(val, dict):
        if val.get("encoding") == "omitted":
            return f"<{val.get('byte_length', 0)} bytes>"
        parts = [f"{_trunc_str(k, 24)}={_summarize_value(v, max_len=24)}" for k, v in list(val.items())[:4]]
        more = ", …" if len(val) > 4 else ""
        return "{" + ", ".join(parts) + more + "}"
    return _trunc_str(val, max_len)


def _extract_subsong_payload(
    song: Song,
    sub_idx: int,
    *,
    is_first_subsong: bool,
    max_loops: int,
    max_seconds: float | None,
    max_steps: int,
    max_notes: int,
    include_piano_roll: bool,
    include_patterns: bool,
    budget: _ReportBudget,
    effect_cache: dict[tuple[str, int | None], dict[str, Any]],
) -> dict[str, Any]:
    sub = song.subsongs[sub_idx]
    loop_info = get_loop_info(song, subsong=sub_idx, max_steps=max_steps)
    unreachable_spans = find_unreachable_orders(song, subsong=sub_idx, max_steps=max_steps)
    unreachable_set: set[int] = set()
    for sp in unreachable_spans:
        unreachable_set.update(sp.orders)

    pr_svg = ""
    pr_fallback = False
    n_note_events = 0
    rendered_notes = 0
    total_notes: int | None = 0
    notes_truncated = False
    extra_chips: dict[int, str | None] = {}
    sampled_events: list[NoteEvent] = []
    max_end_sec = 0.0

    if include_piano_roll:
        note_cap = min(max_notes, budget.remaining_notes)
        if note_cap <= 0:
            # Aggregate note budget exhausted by earlier subsongs: skip event simulation.
            notes_truncated = song._effective_n_orders(sub) > 0
            total_notes = None if notes_truncated else 0
        else:
            pitched_sample: list[NoteEvent] = []
            fallback_sample: list[NoteEvent] = []
            unpitched_seen = 0
            unpitched_scan_cap = max(note_cap * 4, 256)
            for ev in song.iter_note_events(
                subsong=sub_idx,
                max_loops=max_loops,
                max_seconds=max_seconds,
                max_steps=max_steps,
                legato_mode="split",
            ):
                if ev.channel >= sub.n_channels and ev.channel not in extra_chips:
                    extra_chips[ev.channel] = ev.chip
                if ev.end_seconds > max_end_sec:
                    max_end_sec = ev.end_seconds
                if ev.midi_note is not None:
                    if fallback_sample:
                        fallback_sample.clear()
                    if len(pitched_sample) < note_cap:
                        pitched_sample.append(ev)
                    else:
                        notes_truncated = True
                        break
                else:
                    unpitched_seen += 1
                    if not pitched_sample:
                        if len(fallback_sample) < note_cap:
                            fallback_sample.append(ev)
                        elif unpitched_seen > unpitched_scan_cap:
                            notes_truncated = True
                            break
            if pitched_sample:
                sampled_events = pitched_sample
            else:
                sampled_events = fallback_sample
                if unpitched_seen > len(fallback_sample):
                    notes_truncated = True
            n_note_events = len(sampled_events)
            budget.remaining_notes = max(0, budget.remaining_notes - len(sampled_events))

    aux = song._auxiliary_song()
    if aux is not None and aux.subsongs:
        aux_n = aux.subsongs[0].n_channels
        for aux_ch in range(aux_n):
            ch_idx = sub.n_channels + aux_ch
            extra_chips.setdefault(
                ch_idx,
                "AY-3-8910 #2" if song.FORMAT_NAME == "vt2" else aux._channel_chip(0, aux_ch),
            )
    labels = _channel_labels(song, sub_idx, extra_chips=extra_chips or None)
    if include_piano_roll:
        svg_note_cap = min(max_notes, len(sampled_events)) if sampled_events else min(max_notes, max(0, budget.remaining_notes))
        if sampled_events:
            pr_svg, pr_fallback, rendered_notes, svg_total = _build_piano_roll_svg(
                song,
                sub_idx,
                sampled_events,
                total_seconds=loop_info.total_seconds,
                max_seconds=max_seconds,
                loop_intro_seconds=loop_info.intro_seconds if loop_info.loops else None,
                labels=labels,
                max_notes=max(1, svg_note_cap),
                max_end_seconds=max_end_sec,
            )
            if notes_truncated or svg_total > rendered_notes:
                notes_truncated = True
                total_notes = None
            else:
                total_notes = svg_total
        else:
            pr_svg, pr_fallback, rendered_notes, svg_total = _build_piano_roll_svg(
                song,
                sub_idx,
                (),
                total_seconds=loop_info.total_seconds,
                max_seconds=max_seconds,
                loop_intro_seconds=loop_info.intro_seconds if loop_info.loops else None,
                labels=labels,
                max_notes=svg_note_cap,
            )
            budget.remaining_notes = max(0, budget.remaining_notes - rendered_notes)
            if notes_truncated or svg_total > rendered_notes:
                notes_truncated = True
                total_notes = None
            else:
                total_notes = svg_total
        svg_utf8_len = _utf8_len(pr_svg)
        # Subsongs 1..N-1 are embedded inside <script type="application/json">, where
        # <, >, &, and " expand via JSON/HTML-safe escaping (~1.65x).
        budget.consume_bytes(svg_utf8_len if is_first_subsong else int(svg_utf8_len * 1.65))

    orders_data: list[dict[str, Any]] = []
    tracks_data: dict[str, dict[str, Any]] = {}
    effects_catalog: list[dict[str, Any]] = []
    effect_id_map: dict[tuple[str, int | None], int] = {}
    patterns_truncated = False
    extracted_cells = 0

    if include_patterns:
        n_ord = song._effective_n_orders(sub)
        supports_tr = getattr(sub.orders, "_transposes", None) is not None
        shared_pool = bool(sub.shared_track_pool)
        for o in range(n_ord):
            tids: list[int | None] = []
            tkeys: list[str | None] = []
            transposes: list[int] = []
            row_count = sub.n_rows
            for ch in range(sub.n_channels):
                tid = song._channel_order_track(sub, o, ch)
                tids.append(tid)
                if supports_tr and o < len(sub.orders):
                    transposes.append(sub.orders.get_transpose(o, ch) if tid is not None else 0)
                if tid is None:
                    tkeys.append(None)
                    continue
                tr = sub.get_track(ch, tid)
                if tr is None:
                    tkeys.append(None)
                    continue
                if tr.n_rows > row_count:
                    row_count = tr.n_rows
                tkey = f"t:{tid}" if shared_pool else f"{ch}:{tid}"
                tkeys.append(tkey)
                if tkey in tracks_data:
                    continue
                if budget.remaining_cells <= 0:
                    patterns_truncated = True
                    continue
                cells_out: list[list[Any]] = []
                for r, cell in tr.iter_nonempty():
                    if budget.remaining_cells <= 0:
                        patterns_truncated = True
                        break
                    budget.remaining_cells -= 1
                    extracted_cells += 1
                    fx_ids: list[int] = []
                    for fx in cell.effects:
                        if fx is None:
                            continue
                        fx_key = (fx.code, fx.param)
                        fx_id = effect_id_map.get(fx_key)
                        if fx_id is None:
                            fx_dict = effect_cache.get(fx_key)
                            if fx_dict is None:
                                raw_fx = fx.raw()
                                info = song.decode_effect(fx)
                                eff_name = info.name or f"effect_{info.code}"
                                eff_cat = "global" if info.code in song.GLOBAL_EFFECT_CODES else "channel"
                                desc_bits: list[str] = []
                                if info.value is not None:
                                    desc_bits.append(f"value={info.value}")
                                if info.param is not None:
                                    desc_bits.append(f"param=0x{info.param:02X}")
                                    if info.x is not None and info.y is not None:
                                        desc_bits.append(f"x={info.x}, y={info.y}")
                                eff_desc = f"{eff_name} ({', '.join(desc_bits)})" if desc_bits else eff_name
                                fx_dict = {
                                    "raw": raw_fx,
                                    "name": eff_name,
                                    "category": eff_cat,
                                    "description": eff_desc,
                                    "value": info.value,
                                }
                                effect_cache[fx_key] = fx_dict
                            fx_id = len(effects_catalog)
                            effect_id_map[fx_key] = fx_id
                            effects_catalog.append(fx_dict)
                            budget.consume_bytes(_utf8_len(fx_dict["description"]) + 48)
                        fx_ids.append(fx_id)
                    cells_out.append(
                        [
                            r,
                            {
                                "n": cell.note,
                                "i": cell.instrument,
                                "v": cell.volume,
                                "e": fx_ids,
                            },
                        ]
                    )
                    budget.consume_bytes(28 + len(fx_ids) * 4)
                tracks_data[tkey] = {"n_rows": tr.n_rows, "cells": cells_out}
            orders_data.append(
                {
                    "order": o,
                    "n_rows": row_count,
                    "tracks": tids,
                    "track_keys": tkeys,
                    "transposes": transposes if supports_tr else [],
                    "unreachable": o in unreachable_set,
                    "is_loop_target": (
                        loop_info.loop_target is not None and loop_info.loop_target[0] == o
                    ),
                }
            )
            budget.consume_bytes(48 + sub.n_channels * 8)

    sub_name = _trunc_str(sub.name or f"Subsong {sub_idx}", _MAX_ASSET_NAME_LEN)
    budget.consume_bytes(_utf8_len(sub_name) * 2 + 128)
    return {
        "index": sub_idx,
        "name": sub_name,
        "n_channels": sub.n_channels,
        "n_orders": song._effective_n_orders(sub),
        "n_rows": sub.n_rows,
        "tick_hz": round(sub.tick_hz, 3) if math.isfinite(sub.tick_hz) else None,
        "speeds": list(sub.speeds),
        "restart_order": sub.restart_order,
        "channels": [
            {"index": ch, "label": labels[ch], "color": _channel_color(ch)}
            for ch in range(sub.n_channels)
        ],
        "piano_roll_channels": [
            {"index": ch, "label": labels[ch], "color": _channel_color(ch)}
            for ch in range(len(labels))
        ],
        "timing": {
            "loops": loop_info.loops,
            "intro_seconds": round(loop_info.intro_seconds, 3),
            "loop_seconds": round(loop_info.loop_seconds, 3),
            "total_seconds": round(loop_info.total_seconds, 3),
            "intro_text": _fmt_dur(loop_info.intro_seconds),
            "loop_text": _fmt_dur(loop_info.loop_seconds),
            "total_text": _fmt_dur(loop_info.total_seconds),
            "loop_target": list(loop_info.loop_target) if loop_info.loop_target else None,
            "termination_reason": loop_info.termination_reason,
            "visited_rows": loop_info.visited_rows,
            "unreachable_orders": len(unreachable_set),
            "note_events": n_note_events,
            "note_events_truncated": notes_truncated,
        },
        "piano_roll_svg": pr_svg,
        "piano_roll_fallback": pr_fallback,
        "piano_roll_rendered": rendered_notes,
        "piano_roll_total": total_notes,
        "piano_roll_truncated": notes_truncated,
        "patterns_truncated": patterns_truncated,
        "pattern_cells_included": extracted_cells,
        "effects": effects_catalog,
        "tracks": tracks_data,
        "orders": orders_data,
    }


def _render_static_order_table(
    sub_payload: dict[str, Any],
    *,
    budget: _ReportBudget,
    max_pattern_cells: int,
) -> str:
    """Render static HTML for Order 0 so the pattern grid works even without JS."""
    orders = sub_payload["orders"]
    if not orders:
        return '<p class="muted">No playable orders in this subsong.</p>'
    ord0 = orders[0]
    channels = sub_payload["channels"]
    n_ch = len(channels)
    tracks_map: dict[str, dict[str, Any]] = sub_payload.get("tracks", {})
    effects_catalog: Sequence[dict[str, Any]] = sub_payload.get("effects", ())
    tkeys: Sequence[str | None] = ord0.get("track_keys", ())
    rows_map: dict[int, list[dict[str, Any] | None]] = {}
    for ch_i in range(n_ch):
        tkey = tkeys[ch_i] if ch_i < len(tkeys) else None
        if not tkey:
            continue
        tdata = tracks_map.get(tkey)
        if tdata is None:
            continue
        for r, cell_obj in tdata.get("cells", ()):
            row_arr = rows_map.get(r)
            if row_arr is None:
                row_arr = [None] * n_ch
                rows_map[r] = row_arr
            row_arr[ch_i] = cell_obj
    n_rows: int = ord0["n_rows"]

    head_parts: list[str] = ['<table class="pat-table"><thead><tr><th class="row-col">ROW</th>']
    for ch in channels:
        ch_i = ch["index"]
        tid = ord0["tracks"][ch_i] if ch_i < len(ord0["tracks"]) else None
        tid_s = f" #{tid:02X}" if isinstance(tid, int) else ""
        tr_s = ""
        if (
            isinstance(tid, int)
            and ord0["transposes"]
            and ch_i < len(ord0["transposes"])
            and ord0["transposes"][ch_i] != 0
        ):
            tr_s = f" ({ord0['transposes'][ch_i]:+d})"
        head_parts.append(
            f'<th><span class="ch-dot" style="background:{_esc(ch["color"])}"></span>'
            f'{_esc(ch["label"])}<span class="muted">{_esc(tid_s + tr_s)}</span></th>'
        )
    head_parts.append("</tr></thead><tbody>")
    head_html = "".join(head_parts)
    budget.consume_bytes(len(head_html.encode("utf-8")))
    parts: list[str] = [head_html]

    empty_cells_rendered = 0
    skipped_empty_rows = 0
    empty_row_cells_html = '<td class="cell-empty">··· ·· ··</td>' * n_ch

    def _flush_skipped() -> None:
        nonlocal skipped_empty_rows
        if skipped_empty_rows <= 0:
            return
        span_attr = f' colspan="{max(1, n_ch)}"'
        note_row = (
            f'<tr class="beat-row"><td class="row-col">…</td>'
            f'<td{span_attr} class="muted">{skipped_empty_rows} empty row(s) omitted '
            f"(capped by max_pattern_cells).</td></tr>"
        )
        budget.consume_bytes(len(note_row.encode("utf-8")))
        parts.append(note_row)
        skipped_empty_rows = 0

    for r in range(n_rows):
        row_cells = rows_map.get(r)
        if row_cells is None:
            if empty_cells_rendered + max(1, n_ch) > max_pattern_cells:
                skipped_empty_rows += 1
                continue
            empty_cells_rendered += max(1, n_ch)
            row_cls = ' class="beat-row"' if r % 4 == 0 else ""
            row_html = f'<tr{row_cls}><td class="row-col">{r:02X}</td>{empty_row_cells_html}</tr>'
            budget.consume_bytes(len(row_html.encode("utf-8")))
            parts.append(row_html)
            continue

        _flush_skipped()
        row_cls = ' class="beat-row"' if r % 4 == 0 else ""
        row_parts: list[str] = [f'<tr{row_cls}><td class="row-col">{r:02X}</td>']
        for ch_i in range(n_ch):
            c = row_cells[ch_i]
            if c is None:
                row_parts.append('<td class="cell-empty">··· ·· ··</td>')
                continue
            note_s = "+++" if c["n"] == "keyon" else (c["n"] or "···")
            inst_s = f"{c['i']:02X}" if isinstance(c["i"], int) else "··"
            vol_s = f"{c['v']:02X}" if isinstance(c["v"], int) else "··"
            fx_html_parts: list[str] = []
            for fx_ref in c["e"]:
                fx = effects_catalog[fx_ref] if isinstance(fx_ref, int) else fx_ref
                tip = f"{fx['raw']} — {fx['name']} ({fx['category']}): {fx['description']}"
                fx_html_parts.append(
                    f'<span class="fx-chip" tabindex="0" '
                    f'data-fx-raw="{_esc(fx["raw"])}" '
                    f'data-fx-name="{_esc(fx["name"])}" '
                    f'data-fx-cat="{_esc(fx["category"])}" '
                    f'data-fx-desc="{_esc(fx["description"])}" '
                    f'title="{_esc(tip)}">{_esc(fx["raw"])}</span>'
                )
            fx_html = " ".join(fx_html_parts)
            note_cls = "c-note-off" if note_s in ("off", "cut", "release", "OFF", "===", "---") else "c-note"
            row_parts.append(
                f'<td><span class="{note_cls}">{_esc(note_s)}</span> '
                f'<span class="c-inst">{_esc(inst_s)}</span> '
                f'<span class="c-vol">{_esc(vol_s)}</span>'
                f'{" " + fx_html if fx_html else ""}</td>'
            )
        row_parts.append("</tr>")
        row_html = "".join(row_parts)
        budget.consume_bytes(len(row_html.encode("utf-8")))
        parts.append(row_html)
    _flush_skipped()
    tail_html = "</tbody></table>"
    budget.consume_bytes(len(tail_html))
    parts.append(tail_html)
    return "".join(parts)


def _render_asset_block(
    song: Song,
    inst_dicts: Sequence[dict[str, Any]],
    wave_dicts: Sequence[dict[str, Any]],
    wave_objs: Sequence[Any],
    sample_dicts: Sequence[dict[str, Any]],
    used_set: set[int],
    *,
    budget: _ReportBudget,
    inst_objs: Sequence[Any] | None = None,
) -> str:
    parts: list[str] = []
    if inst_dicts:
        if len(inst_dicts) > _MAX_INSTRUMENT_CARDS:
            banner = (
                f'<div class="notice-banner">Showing first {_MAX_INSTRUMENT_CARDS} of '
                f'{len(inst_dicts)} instruments.</div>'
            )
            budget.consume_bytes(len(banner))
            parts.append(banner)
        parts.append('<div class="card-grid inst-grid">')
        for idx, idict in enumerate(inst_dicts[:_MAX_INSTRUMENT_CARDS]):
            if "_slot" in idict:
                slot = int(idict["_slot"])
            elif inst_objs is not None and idx < len(inst_objs):
                slot = song._instrument_slot(idx, inst_objs[idx])
            else:
                slot = idx
            name = _trunc_str(idict.get("name") or f"Instrument {slot}", _MAX_ASSET_NAME_LEN)
            kind = _trunc_str(
                idict.get("instrument_type")
                or idict.get("kind")
                or idict.get("type")
                or idict.get("mode")
                or song.FORMAT_NAME,
                _MAX_ASSET_KIND_LEN,
            )
            is_used = slot in used_set
            badge_cls = "badge-used" if is_used else "badge-unused"
            badge_txt = "USED" if is_used else "UNUSED"

            kv_rows: list[str] = []
            skip_keys = {"_slot", "name", "index", "instrument_type", "kind", "type"}
            for k, v in idict.items():
                if k in skip_keys or k.startswith("_"):
                    continue
                if len(kv_rows) >= 12:
                    break
                kv_rows.append(
                    f'<tr><th>{_esc(_trunc_str(k, 64))}</th><td>{_esc(_summarize_value(v))}</td></tr>'
                )
            kv_html = f'<table class="kv-table">{"".join(kv_rows)}</table>' if kv_rows else ""
            search_blob = _trunc_str(f"{slot} {name} {kind}".lower(), _MAX_ASSET_NAME_LEN + _MAX_ASSET_KIND_LEN)
            card_html = (
                f'<article class="asset-card" data-used="{"1" if is_used else "0"}" '
                f'data-search="{_esc(search_blob)}">'
                f'<header class="asset-head">'
                f'<span class="asset-idx">#{slot:02X}</span>'
                f'<strong class="asset-name">{_esc(name)}</strong>'
                f'<span class="badge badge-kind">{_esc(kind)}</span>'
                f'<span class="badge {badge_cls}">{badge_txt}</span>'
                f"</header>{kv_html}</article>"
            )
            budget.consume_bytes(len(card_html.encode("utf-8")))
            parts.append(card_html)
        parts.append("</div>")
    else:
        empty_html = '<p class="muted">No instruments defined in this module.</p>'
        budget.consume_bytes(len(empty_html))
        parts.append(empty_html)

    # Wavetables section (non-mutating lazy reads for inline SVG sparklines)
    if wave_dicts or wave_objs:
        parts.append('<h3 class="sub-heading">Wavetables</h3><div class="card-grid">')
        count = max(len(wave_dicts), len(wave_objs))
        for i in range(min(count, 128)):
            spark = ""
            if i < len(wave_objs):
                raw_vals = _read_wavetable_samples_non_mutating(wave_objs[i])
                if raw_vals:
                    spark = _build_wavetable_sparkline(raw_vals)
            wdict = wave_dicts[i] if i < len(wave_dicts) else {}
            wname = _trunc_str(wdict.get("name") or f"Wave {i:02X}", _MAX_ASSET_NAME_LEN)
            wlen = wdict.get("length") or wdict.get("width") or ""
            wmax = wdict.get("max_value") or wdict.get("height") or ""
            meta_txt = f"len={wlen} max={wmax}".strip() if (wlen or wmax) else ""
            card_html = (
                f'<article class="asset-card asset-compact">'
                f'<header class="asset-head"><span class="asset-idx">W{i:02X}</span>'
                f'<strong class="asset-name">{_esc(wname)}</strong></header>'
                f'<div class="wt-row">{spark}<span class="muted">{_esc(meta_txt)}</span></div>'
                f"</article>"
            )
            budget.consume_bytes(len(card_html.encode("utf-8")))
            parts.append(card_html)
        parts.append("</div>")

    # Samples section
    if sample_dicts:
        parts.append('<h3 class="sub-heading">Samples</h3><div class="card-grid">')
        for i, sdict in enumerate(sample_dicts[:128]):
            sname = _trunc_str(sdict.get("name") or f"Sample {i:02X}", _MAX_ASSET_NAME_LEN)
            kv_rows = []
            for k in ("sample_rate", "depth", "loop_start", "loop_end", "loop_mode", "byte_length", "data"):
                if k in sdict and sdict[k] is not None:
                    kv_rows.append(f'<tr><th>{_esc(k)}</th><td>{_esc(_summarize_value(sdict[k]))}</td></tr>')
            card_html = (
                f'<article class="asset-card asset-compact">'
                f'<header class="asset-head"><span class="asset-idx">S{i:02X}</span>'
                f'<strong class="asset-name">{_esc(sname)}</strong></header>'
                f'<table class="kv-table">{"".join(kv_rows)}</table></article>'
            )
            budget.consume_bytes(len(card_html.encode("utf-8")))
            parts.append(card_html)
        parts.append("</div>")

    return "".join(parts)


def _render_instrument_cards(
    song: Song,
    sub_indices: Sequence[int],
    *,
    single_subsong: int | None,
    budget: _ReportBudget,
) -> str:
    # Multi-project LSDJ (.sav): each subsong owns its own independent instruments & wavetables.
    projects: Sequence[Any] | None = getattr(song, "_projects", None) if song.FORMAT_NAME == "lsdj" else None
    if projects is not None and len(projects) > 1:
        blocks: list[str] = []
        for pos, s_idx in enumerate(sub_indices):
            sub_dict = song_to_dict(
                song,
                subsong=s_idx,
                include_tracks=False,
                include_timing=False,
                include_buffers=False,
            )
            proj = projects[s_idx] if s_idx < len(projects) else None
            used_sub = set(song.get_used_instruments(scope="order", order="sorted", subsong=s_idx))
            inst_dicts = list(sub_dict.get("instruments", ()))
            wave_dicts = list(sub_dict.get("wavetables", ()))
            wave_objs = list(getattr(proj, "wavetables", ())) if proj is not None else []
            inst_objs = list(getattr(proj, "instruments", ())) if proj is not None else None
            inner = _render_asset_block(
                song,
                inst_dicts,
                wave_dicts,
                wave_objs,
                [],
                used_sub,
                budget=budget,
                inst_objs=inst_objs,
            )
            hidden_cls = " hidden" if pos > 0 else ""
            blocks.append(f'<div class="sub-assets{hidden_cls}" data-sub-pos="{pos}">{inner}</div>')
        return "".join(blocks)

    used_set: set[int] = set()
    for s_idx in sub_indices:
        used_set.update(song.get_used_instruments(scope="order", order="sorted", subsong=s_idx))

    meta_dict = song_to_dict(
        song,
        subsong=single_subsong,
        include_tracks=False,
        include_timing=False,
        include_buffers=False,
    )
    inst_dicts = list(meta_dict.get("instruments", ()))
    wave_dicts = list(meta_dict.get("wavetables", ()))
    sample_dicts = list(meta_dict.get("samples", ()))

    if not inst_dicts and song.FORMAT_NAME == "uge":
        fm = meta_dict.get("format_metadata", {})
        slot = 0
        for bank_key in ("duty_instruments", "wave_instruments", "noise_instruments"):
            for item in fm.get(bank_key, ()):
                if isinstance(item, dict):
                    copy_item = dict(item)
                    copy_item.setdefault("_slot", slot)
                    inst_dicts.append(copy_item)
                slot += 1

    inst_objs_eff: Sequence[Any] = song.instruments
    if song.FORMAT_NAME == "sf2" and inst_dicts and song.instruments:
        trim_len = min(len(inst_dicts), len(song.instruments))
        while trim_len > 0:
            last_inst = song.instruments[trim_len - 1]
            last_slot = song._instrument_slot(trim_len - 1, last_inst)
            is_empty_fn = getattr(last_inst, "is_empty", None)
            if callable(is_empty_fn) and is_empty_fn() and last_slot not in used_set:
                trim_len -= 1
            else:
                break
        inst_dicts = inst_dicts[:trim_len]
        inst_objs_eff = list(song.instruments[:trim_len])

    return _render_asset_block(
        song,
        inst_dicts,
        wave_dicts,
        song.wavetables,
        sample_dicts,
        used_set,
        budget=budget,
        inst_objs=inst_objs_eff,
    )


def _render_lint_panel(report: LintReport, *, budget: _ReportBudget) -> str:
    status_cls = "badge-used" if report.ok else "badge-err"
    status_txt = "PASS" if report.ok else f"{len(report.errors)} ERROR(S)"
    head_html = (
        f'<section class="panel" id="lint-panel">'
        f'<div class="panel-head"><h2>Driver &amp; Hardware Lint ({_esc(report.target)})</h2>'
        f'<span class="badge {status_cls}">{_esc(status_txt)}</span></div>'
    )
    budget.consume_bytes(len(head_html.encode("utf-8")) + 64)
    rows: list[str] = []
    for d in report.diagnostics:
        sev_cls = {"error": "sev-err", "warning": "sev-warn", "info": "sev-info"}[d.severity]
        loc_txt = d.location.format() if d.location is not None else ""
        sugg_txt = _trunc_str(d.suggestion, _MAX_LINT_TEXT_LEN) if d.suggestion else ""
        sugg_html = f'<div class="lint-sugg">Suggestion: {_esc(sugg_txt)}</div>' if sugg_txt else ""
        msg_txt = _trunc_str(d.message, _MAX_LINT_TEXT_LEN)
        item_html = (
            f'<li class="lint-item {sev_cls}">'
            f'<span class="badge {sev_cls}">{_esc(d.severity.upper())}</span> '
            f'<code>{_esc(d.code)}</code> '
            f'<span class="muted">({_esc(d.target)}{", " + _esc(loc_txt) if loc_txt else ""})</span> '
            f'{_esc(msg_txt)}{sugg_html}</li>'
        )
        budget.consume_bytes(len(item_html.encode("utf-8")))
        rows.append(item_html)
    body = f'<ul class="lint-list">{"".join(rows)}</ul>' if rows else '<p class="muted">No diagnostics reported.</p>'
    return f"{head_html}{body}</section>"


_EMBEDDED_CSS = """
:root {
  --bg: #0d1117; --surface: #161b22; --surface-2: #1f2630; --border: #30363d;
  --text: #e6edf3; --muted: #8b949e; --accent: #58a6ff; --ok: #3fb950;
  --warn: #d29922; --err: #f85149; --note: #79c0ff; --inst: #d2a8ff;
  --vol: #7ee787; --fx-bg: #21262d; --fx-border: #388bfd66; --beat: #161f2c;
}
[data-theme="light"] {
  --bg: #f6f8fa; --surface: #ffffff; --surface-2: #f0f3f6; --border: #d0d7de;
  --text: #1f2328; --muted: #57606a; --accent: #0969da; --ok: #1a7f37;
  --warn: #9a6700; --err: #cf222e; --note: #0550ae; --inst: #8250df;
  --vol: #116329; --fx-bg: #eef2f7; --fx-border: #0969da55; --beat: #f3f7fc;
}
@media (prefers-color-scheme: light) {
  [data-theme="auto"] {
    --bg: #f6f8fa; --surface: #ffffff; --surface-2: #f0f3f6; --border: #d0d7de;
    --text: #1f2328; --muted: #57606a; --accent: #0969da; --ok: #1a7f37;
    --warn: #9a6700; --err: #cf222e; --note: #0550ae; --inst: #8250df;
    --vol: #116329; --fx-bg: #eef2f7; --fx-border: #0969da55; --beat: #f3f7fc;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 20px; background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  line-height: 1.45;
}
.wrap { max-width: 1440px; margin: 0 auto; display: flex; flex-direction: column; gap: 18px; }
.hero {
  background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
  padding: 18px 22px; display: flex; flex-wrap: wrap; justify-content: space-between; gap: 14px;
}
.hero h1 { margin: 0 0 4px 0; font-size: 1.5rem; }
.hero-meta { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 6px; }
.badge {
  display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem;
  font-weight: 600; border: 1px solid var(--border); background: var(--surface-2);
}
.badge-fmt { background: var(--accent); color: #fff; border-color: transparent; text-transform: uppercase; }
.badge-used { background: #23863633; color: var(--ok); border-color: var(--ok); }
.badge-unused { color: var(--muted); }
.badge-err, .badge.sev-err { background: #f8514933; color: var(--err); border-color: var(--err); }
.badge-warn, .badge.sev-warn { background: #d2992233; color: var(--warn); border-color: var(--warn); }
.badge.sev-info { background: #388bfd22; color: var(--accent); border-color: var(--accent); }
.badge-kind { color: var(--accent); }
.stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; }
.stat {
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  padding: 10px 12px;
}
.stat-label { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }
.stat-val { font-size: 1.05rem; font-weight: 600; margin-top: 2px; }
.panel {
  background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 16px 18px;
}
.panel-head {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
  margin-bottom: 12px;
}
.panel h2 { margin: 0; font-size: 1.1rem; }
.sub-heading { margin: 18px 0 10px 0; font-size: 0.98rem; color: var(--muted); }
.muted { color: var(--muted); font-size: 0.85rem; }
.notice-banner {
  margin-bottom: 10px; padding: 7px 12px; border-radius: 6px; font-size: 0.82rem;
  background: #d2992222; border: 1px solid var(--warn); color: var(--warn);
}
.controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
select, input[type="search"], button {
  background: var(--surface-2); color: var(--text); border: 1px solid var(--border);
  border-radius: 6px; padding: 5px 10px; font-size: 0.85rem; cursor: pointer;
}
button.active { border-color: var(--accent); color: var(--accent); font-weight: 600; }
.ch-toggles { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.ch-pill {
  display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px;
  border-radius: 999px; font-size: 0.78rem; border: 1px solid var(--border);
  background: var(--surface-2); cursor: pointer; user-select: none;
}
.ch-pill.off { opacity: 0.4; }
.ch-dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 4px; }
.pr-scroll { overflow: auto; border: 1px solid var(--border); border-radius: 8px; padding: 6px; background: var(--bg); }
.pr-svg { display: block; }
.pr-bg { fill: var(--surface); }
.pr-grid { stroke: var(--border); stroke-width: 1; opacity: 0.55; }
.pr-grid-v { stroke: var(--border); stroke-width: 1; stroke-dasharray: 2 3; opacity: 0.45; }
.pr-axis-label { fill: var(--muted); font-size: 10px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.pr-loop-line { stroke: var(--warn); stroke-width: 1.5; stroke-dasharray: 4 3; }
.pr-loop-label { fill: var(--warn); font-size: 10px; font-weight: 700; }
.pr-note { cursor: pointer; opacity: 0.9; }
.pr-note:hover { opacity: 1; stroke: var(--text); stroke-width: 1; }
.pr-note.hidden { display: none; }
.pr-tip-bar {
  margin-top: 8px; min-height: 22px; font-size: 0.82rem; color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.order-strip { display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 10px; }
.ord-btn {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; padding: 4px 8px;
  font-size: 0.78rem; border-radius: 5px;
}
.ord-btn.unreach { border-style: dashed; opacity: 0.65; }
.ord-btn.loop-tgt { border-color: var(--warn); }
.fx-bar {
  background: var(--surface-2); border: 1px solid var(--border); border-radius: 6px;
  padding: 8px 12px; margin-bottom: 10px; font-size: 0.85rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.pat-scroll { overflow: auto; max-height: 540px; border: 1px solid var(--border); border-radius: 8px; }
.pat-table {
  width: 100%; border-collapse: collapse;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.8rem;
}
.pat-table th, .pat-table td {
  padding: 3px 8px; border-bottom: 1px solid var(--border); border-right: 1px solid var(--border);
  white-space: nowrap; text-align: left;
}
.pat-table thead th { position: sticky; top: 0; background: var(--surface-2); z-index: 2; }
.row-col { color: var(--muted); width: 42px; text-align: right; background: var(--surface-2); position: sticky; left: 0; z-index: 1; }
.beat-row { background: var(--beat); }
.cell-empty { color: var(--muted); opacity: 0.45; }
.c-note { color: var(--note); font-weight: 600; }
.c-note-off { color: var(--err); font-weight: 600; }
.c-inst { color: var(--inst); }
.c-vol { color: var(--vol); }
.fx-chip {
  display: inline-block; padding: 0 5px; border-radius: 4px; cursor: pointer;
  background: var(--fx-bg); border: 1px solid var(--fx-border); color: var(--accent);
}
.fx-chip:hover, .fx-chip:focus { outline: 1px solid var(--accent); }
.card-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; }
.asset-card {
  background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
}
.asset-card.hidden, .sub-assets.hidden, .notice-banner.hidden { display: none; }
.asset-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 6px; }
.asset-idx { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.78rem; color: var(--muted); }
.asset-name { flex: 1; min-width: 80px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.9rem; }
.kv-table { width: 100%; border-collapse: collapse; font-size: 0.76rem; }
.kv-table th { text-align: left; color: var(--muted); font-weight: 500; padding: 1px 6px 1px 0; width: 42%; }
.kv-table td { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; word-break: break-word; padding: 1px 0; }
.wt-row { display: flex; align-items: center; gap: 10px; color: var(--accent); }
.lint-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 6px; max-height: 420px; overflow-y: auto; padding-right: 4px; }
.lint-item { padding: 7px 10px; border-radius: 6px; background: var(--surface-2); border-left: 3px solid var(--border); font-size: 0.84rem; }
.lint-item.sev-err { border-left-color: var(--err); }
.lint-item.sev-warn { border-left-color: var(--warn); }
.lint-item.sev-info { border-left-color: var(--accent); }
.lint-sugg { color: var(--muted); font-size: 0.78rem; margin-top: 2px; }
footer { text-align: center; color: var(--muted); font-size: 0.78rem; padding: 6px 0 12px 0; }
"""

_EMBEDDED_JS = """
(function () {
  "use strict";
  const dataEl = document.getElementById("pulseroll-report-data");
  if (!dataEl) return;
  const DATA = JSON.parse(dataEl.textContent || "{}");
  const subsongs = DATA.subsongs || [];
  let activeSub = 0;
  let activeOrder = 0;
  let hiddenCh = new Set();

  const subSel = document.getElementById("subsong-select");
  const themeBtn = document.getElementById("theme-toggle");
  const prTip = document.getElementById("pr-tip");
  const prWarn = document.getElementById("pr-warn");
  const patWarn = document.getElementById("pat-warn");
  const prHost = document.getElementById("pr-host");
  const initialSvg0 = prHost ? (function () {
    const s = prHost.querySelector("svg");
    return s ? s.cloneNode(true) : null;
  })() : null;
  const chToggles = document.getElementById("ch-toggles");
  const ordStrip = document.getElementById("order-strip");
  const patHost = document.getElementById("pat-host");
  const fxBar = document.getElementById("fx-bar");
  const statsHost = document.getElementById("stats-grid");
  const safeHexRe = /^#[0-9a-fA-F]{6}$/;

  function safeColor(c) {
    return (typeof c === "string" && safeHexRe.test(c)) ? c : "#58a6ff";
  }

  function effectiveTheme() {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    if (cur === "auto") {
      return (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) ? "light" : "dark";
    }
    return cur;
  }

  if (themeBtn) {
    themeBtn.textContent = effectiveTheme() === "light" ? "Dark theme" : "Light theme";
    themeBtn.addEventListener("click", function () {
      const next = effectiveTheme() === "light" ? "dark" : "light";
      document.documentElement.setAttribute("data-theme", next);
      themeBtn.textContent = next === "light" ? "Dark theme" : "Light theme";
    });
  }

  function clearNode(el) {
    while (el && el.firstChild) el.removeChild(el.firstChild);
  }

  function showFx(raw, name, cat, desc) {
    if (!fxBar) return;
    fxBar.textContent = raw + " -> " + name + " [" + cat + "]: " + desc;
  }

  function bindFxEvents(root) {
    if (!root) return;
    root.querySelectorAll(".fx-chip").forEach(function (chip) {
      const fire = function () {
        showFx(
          chip.getAttribute("data-fx-raw") || "",
          chip.getAttribute("data-fx-name") || "",
          chip.getAttribute("data-fx-cat") || "",
          chip.getAttribute("data-fx-desc") || ""
        );
      };
      chip.addEventListener("mouseenter", fire);
      chip.addEventListener("focus", fire);
      chip.addEventListener("click", fire);
    });
  }

  function rectTipText(rect) {
    const t = rect.querySelector("title");
    return t ? (t.textContent || "") : "";
  }

  function bindPianoRoll() {
    if (!prHost) return;
    prHost.querySelectorAll(".pr-note").forEach(function (rect) {
      rect.addEventListener("mouseenter", function () {
        if (prTip) prTip.textContent = rectTipText(rect);
      });
      rect.addEventListener("click", function () {
        if (prTip) prTip.textContent = rectTipText(rect);
      });
    });
    applyChannelFilter();
  }

  function applyChannelFilter() {
    if (!prHost) return;
    prHost.querySelectorAll(".pr-note").forEach(function (rect) {
      const ch = Number(rect.getAttribute("data-ch"));
      rect.classList.toggle("hidden", hiddenCh.has(ch));
    });
  }

  let activeZoom = 1;

  function syncZoomButtons(z) {
    document.querySelectorAll("[data-zoom]").forEach(function (b) {
      b.classList.toggle("active", Number(b.getAttribute("data-zoom")) === z);
    });
  }

  function renderStats(sub) {
    if (!statsHost) return;
    clearNode(statsHost);
    const t = sub.timing;
    const items = [
      ["Duration", t.total_text + (t.loops ? " (loops)" : " (one-shot)")],
      ["Intro / Loop", t.intro_text + " / " + t.loop_text],
      ["Tick Rate", (sub.tick_hz !== null ? sub.tick_hz + " Hz" : "—") + " | spd " + (sub.speeds || []).join(",")],
      ["Layout", sub.n_channels + " ch | " + sub.n_orders + " ord | " + sub.n_rows + " rows"],
      ["Note Events", String(t.note_events) + (t.note_events_truncated ? "+" : "")],
      ["Termination", t.termination_reason + (t.unreachable_orders > 0 ? " (" + t.unreachable_orders + " unreach)" : "")]
    ];
    items.forEach(function (pair) {
      const box = document.createElement("div");
      box.className = "stat";
      const lbl = document.createElement("div");
      lbl.className = "stat-label";
      lbl.textContent = pair[0];
      const val = document.createElement("div");
      val.className = "stat-val";
      val.textContent = pair[1];
      box.appendChild(lbl);
      box.appendChild(val);
      statsHost.appendChild(box);
    });
  }

  function renderChannelPills(sub) {
    if (!chToggles) return;
    clearNode(chToggles);
    (sub.piano_roll_channels || sub.channels).forEach(function (ch) {
      const pill = document.createElement("span");
      pill.className = "ch-pill" + (hiddenCh.has(ch.index) ? " off" : "");
      const dot = document.createElement("span");
      dot.className = "ch-dot";
      dot.style.background = safeColor(ch.color);
      pill.appendChild(dot);
      pill.appendChild(document.createTextNode(ch.label));
      pill.addEventListener("click", function () {
        if (hiddenCh.has(ch.index)) hiddenCh.delete(ch.index);
        else hiddenCh.add(ch.index);
        pill.classList.toggle("off", hiddenCh.has(ch.index));
        applyChannelFilter();
      });
      chToggles.appendChild(pill);
    });
  }

  function renderOrderStrip(sub) {
    if (!ordStrip) return;
    clearNode(ordStrip);
    (sub.orders || []).forEach(function (ord, idx) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ord-btn"
        + (idx === activeOrder ? " active" : "")
        + (ord.unreachable ? " unreach" : "")
        + (ord.is_loop_target ? " loop-tgt" : "");
      btn.textContent = ord.order.toString(16).toUpperCase().padStart(2, "0")
        + (ord.is_loop_target ? " ↻" : "");
      btn.title = "Order " + ord.order
        + (ord.unreachable ? " (unreachable)" : "")
        + (ord.is_loop_target ? " (loop target)" : "");
      btn.addEventListener("click", function () {
        activeOrder = idx;
        renderOrderStrip(sub);
        renderOrderTable(sub, idx);
      });
      ordStrip.appendChild(btn);
    });
  }

  function renderOrderTable(sub, ordIdx) {
    if (!patHost) return;
    clearNode(patHost);
    const orders = sub.orders || [];
    if (!orders.length || ordIdx >= orders.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No playable orders in this subsong.";
      patHost.appendChild(p);
      return;
    }
    const ord = orders[ordIdx];
    const tracksMap = sub.tracks || {};
    const fxCatalog = sub.effects || [];
    const tkeys = ord.track_keys || [];
    const rowMap = new Map();
    if (Array.isArray(ord.rows)) {
      ord.rows.forEach(function (entry) { rowMap.set(entry[0], entry[1]); });
    } else {
      for (let ch = 0; ch < sub.channels.length; ch++) {
        const tkey = tkeys[ch];
        if (!tkey || !Object.prototype.hasOwnProperty.call(tracksMap, tkey)) continue;
        const tdata = tracksMap[tkey];
        if (!tdata || !Array.isArray(tdata.cells)) continue;
        tdata.cells.forEach(function (pair) {
          const r = pair[0];
          let cols = rowMap.get(r);
          if (!cols) {
            cols = new Array(sub.channels.length).fill(null);
            rowMap.set(r, cols);
          }
          cols[ch] = pair[1];
        });
      }
    }

    const table = document.createElement("table");
    table.className = "pat-table";
    const thead = document.createElement("thead");
    const htr = document.createElement("tr");
    const rth = document.createElement("th");
    rth.className = "row-col";
    rth.textContent = "ROW";
    htr.appendChild(rth);

    sub.channels.forEach(function (ch) {
      const th = document.createElement("th");
      const dot = document.createElement("span");
      dot.className = "ch-dot";
      dot.style.background = safeColor(ch.color);
      th.appendChild(dot);
      th.appendChild(document.createTextNode(ch.label));
      const tid = ord.tracks[ch.index];
      let meta = "";
      if (typeof tid === "number") {
        meta += " #" + tid.toString(16).toUpperCase().padStart(2, "0");
        if (ord.transposes && ord.transposes[ch.index]) {
          const tr = ord.transposes[ch.index];
          meta += " (" + (tr > 0 ? "+" : "") + tr + ")";
        }
      }
      if (meta) {
        const sm = document.createElement("span");
        sm.className = "muted";
        sm.textContent = meta;
        th.appendChild(sm);
      }
      htr.appendChild(th);
    });
    thead.appendChild(htr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    const offNotes = new Set(["off", "cut", "release", "OFF", "===", "---"]);
    for (let r = 0; r < ord.n_rows; r++) {
      const tr = document.createElement("tr");
      if (r % 4 === 0) tr.className = "beat-row";
      const rtd = document.createElement("td");
      rtd.className = "row-col";
      rtd.textContent = r.toString(16).toUpperCase().padStart(2, "0");
      tr.appendChild(rtd);

      const cols = rowMap.get(r);
      for (let ch = 0; ch < sub.channels.length; ch++) {
        const td = document.createElement("td");
        const c = cols ? cols[ch] : null;
        if (!c) {
          td.className = "cell-empty";
          td.textContent = "··· ·· ··";
          tr.appendChild(td);
          continue;
        }
        const nSpan = document.createElement("span");
        const noteTxt = c.n === "keyon" ? "+++" : (c.n || "···");
        nSpan.className = offNotes.has(noteTxt) ? "c-note-off" : "c-note";
        nSpan.textContent = noteTxt;
        td.appendChild(nSpan);
        td.appendChild(document.createTextNode(" "));

        const iSpan = document.createElement("span");
        iSpan.className = "c-inst";
        iSpan.textContent = typeof c.i === "number" ? c.i.toString(16).toUpperCase().padStart(2, "0") : "··";
        td.appendChild(iSpan);
        td.appendChild(document.createTextNode(" "));

        const vSpan = document.createElement("span");
        vSpan.className = "c-vol";
        vSpan.textContent = typeof c.v === "number" ? c.v.toString(16).toUpperCase().padStart(2, "0") : "··";
        td.appendChild(vSpan);

        (c.e || []).forEach(function (fxRef) {
          const fx = (typeof fxRef === "number") ? fxCatalog[fxRef] : fxRef;
          if (!fx) return;
          td.appendChild(document.createTextNode(" "));
          const chip = document.createElement("span");
          chip.className = "fx-chip";
          chip.tabIndex = 0;
          chip.setAttribute("data-fx-raw", fx.raw);
          chip.setAttribute("data-fx-name", fx.name);
          chip.setAttribute("data-fx-cat", fx.category);
          chip.setAttribute("data-fx-desc", fx.description);
          chip.title = fx.raw + " — " + fx.name + " (" + fx.category + "): " + fx.description;
          chip.textContent = fx.raw;
          td.appendChild(chip);
        });
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    patHost.appendChild(table);
    bindFxEvents(patHost);
  }

  function selectSubsong(idx) {
    if (idx < 0 || idx >= subsongs.length) return;
    activeSub = idx;
    activeOrder = 0;
    hiddenCh = new Set();
    const sub = subsongs[idx];
    renderStats(sub);
    renderChannelPills(sub);
    syncZoomButtons(activeZoom);
    if (prTip) {
      prTip.textContent = sub.piano_roll_fallback
        ? "Channel activity timeline (no pitched MIDI notes)"
        : "Hover or click notes to inspect; click channel pills to toggle";
    }
    if (prWarn) {
      if (sub.piano_roll_truncated || (typeof sub.piano_roll_total === "number" && sub.piano_roll_total > sub.piano_roll_rendered)) {
        const totalLabel = (typeof sub.piano_roll_total === "number")
          ? sub.piano_roll_total.toLocaleString()
          : (sub.piano_roll_rendered.toLocaleString() + "+");
        prWarn.textContent = "Showing first " + sub.piano_roll_rendered.toLocaleString()
          + " of " + totalLabel
          + " note events (increase max_notes / max_total_notes to show all).";
        prWarn.classList.remove("hidden");
      } else {
        prWarn.textContent = "";
        prWarn.classList.add("hidden");
      }
    }
    if (patWarn) {
      if (sub.patterns_truncated) {
        patWarn.textContent = "Pattern cells capped by max_pattern_cells (additional cells omitted).";
        patWarn.classList.remove("hidden");
      } else {
        patWarn.textContent = "";
        patWarn.classList.add("hidden");
      }
    }
    if (fxBar) {
      fxBar.textContent = "Hover or click a highlighted effect badge in the grid below to inspect it.";
    }
    if (prHost) {
      if (typeof sub.piano_roll_svg === "string") {
        const parser = new DOMParser();
        const doc = parser.parseFromString(sub.piano_roll_svg, "image/svg+xml");
        clearNode(prHost);
        if (doc.documentElement && !doc.querySelector("parsererror") && doc.documentElement.tagName.toLowerCase() === "svg") {
          doc.querySelectorAll("script,foreignObject").forEach(function (el) { el.remove(); });
          doc.querySelectorAll("*").forEach(function (el) {
            Array.from(el.attributes).forEach(function (attr) {
              if (attr.name.toLowerCase().startsWith("on")) el.removeAttribute(attr.name);
            });
          });
          const imported = document.importNode(doc.documentElement, true);
          prHost.appendChild(imported);
          applyZoom(imported, activeZoom);
        }
        bindPianoRoll();
      } else if (idx === 0 && initialSvg0) {
        clearNode(prHost);
        const cloned = initialSvg0.cloneNode(true);
        prHost.appendChild(cloned);
        applyZoom(cloned, activeZoom);
        bindPianoRoll();
      }
    }
    document.querySelectorAll(".sub-assets").forEach(function (blk) {
      blk.classList.toggle("hidden", Number(blk.getAttribute("data-sub-pos")) !== idx);
    });
    filterInsts();
    renderOrderStrip(sub);
    renderOrderTable(sub, 0);
  }

  if (subSel) {
    subSel.addEventListener("change", function () {
      selectSubsong(Number(subSel.value));
    });
  }

  function applyZoom(svg, z) {
    if (!svg || !svg.viewBox || !svg.viewBox.baseVal || !svg.viewBox.baseVal.width) return;
    svg.setAttribute("width", String(Math.round(svg.viewBox.baseVal.width * z)));
    if (svg.viewBox.baseVal.height) {
      svg.setAttribute("height", String(Math.round(svg.viewBox.baseVal.height * z)));
    }
  }

  document.querySelectorAll("[data-zoom]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      activeZoom = Number(btn.getAttribute("data-zoom")) || 1;
      const svg = prHost ? prHost.querySelector("svg") : null;
      applyZoom(svg, activeZoom);
      document.querySelectorAll("[data-zoom]").forEach(function (b) { b.classList.remove("active"); });
      btn.classList.add("active");
    });
  });

  const instSearch = document.getElementById("inst-search");
  const instUsedOnly = document.getElementById("inst-used-only");
  function filterInsts() {
    const q = (instSearch ? instSearch.value : "").trim().toLowerCase();
    const onlyUsed = Boolean(instUsedOnly && instUsedOnly.checked);
    document.querySelectorAll(".inst-grid .asset-card").forEach(function (card) {
      const blob = card.getAttribute("data-search") || "";
      const used = card.getAttribute("data-used") === "1";
      const ok = (!q || blob.indexOf(q) !== -1) && (!onlyUsed || used);
      card.classList.toggle("hidden", !ok);
    });
  }
  if (instSearch) instSearch.addEventListener("input", filterInsts);
  if (instUsedOnly) instUsedOnly.addEventListener("change", filterInsts);

  if (subsongs.length > 0) {
    renderChannelPills(subsongs[0]);
    renderOrderStrip(subsongs[0]);
    bindPianoRoll();
    bindFxEvents(patHost);
  }
})();
"""


def song_to_html(
    song: Song,
    *,
    subsong: int | None = None,
    title: str | None = None,
    max_loops: int = 1,
    max_seconds: float | None = None,
    max_steps: int = 250_000,
    max_notes: int = 8000,
    max_total_notes: int = DEFAULT_HTML_MAX_TOTAL_NOTES,
    max_pattern_cells: int = DEFAULT_HTML_MAX_PATTERN_CELLS,
    max_html_bytes: int = DEFAULT_HTML_MAX_HTML_BYTES,
    include_piano_roll: bool = True,
    include_patterns: bool = True,
    include_instruments: bool = True,
    include_lint: str | Sequence[str] | None = None,
    theme: HTMLTheme = "dark",
) -> str:
    """Render a self-contained offline interactive HTML report for ``song``.

    Parameters
    ----------
    song:
        Loaded or programmatically constructed :class:`~pulseroll.song.Song`.
    subsong:
        Optional 0-based subsong index. Defaults to all subsongs with an
        interactive selector.
    title:
        Optional override for the HTML document title and header heading.
    max_loops:
        Number of loop iterations rendered in the piano roll (default ``1``).
    max_seconds:
        Optional maximum timeline length in seconds for the piano roll.
    max_steps:
        Maximum simulated playback rows safety bound per subsong (default ``250_000``).
    max_notes:
        Maximum note rectangles rendered per subsong in the SVG piano roll (default ``8000``).
        When exceeded, event collection stops early and a visible truncation notice is shown.
    max_total_notes:
        Aggregate note-event budget retained across all selected subsongs (default ``32_000``).
    max_pattern_cells:
        Aggregate unique non-empty pattern cell budget across all selected subsongs
        (default ``50_000``). Shared tracks are stored once and referenced by ID.
    max_html_bytes:
        Maximum UTF-8 byte size of the generated HTML document (default ``16 MiB``).
        Raises :class:`~pulseroll.errors.FormatError` if exceeded.
    include_piano_roll:
        Include the interactive inline SVG piano roll section.
    include_patterns:
        Include the annotated pattern grid & order-list inspector.
    include_instruments:
        Include instrument, wavetable, and sample summary cards.
    include_lint:
        Optional lint target(s) (e.g. ``"general"`` or ``"famitone2"``) whose
        :class:`~pulseroll.lint.LintReport` will be embedded in the report.
    theme:
        Initial color theme: ``"dark"`` (default), ``"light"``, or ``"auto"``.
    """
    from .song import Song as _SongBase

    if not isinstance(song, _SongBase):
        raise TypeError(f"Expected a pulseroll Song instance, got {type(song).__name__}.")
    if title is not None and not isinstance(title, str):
        raise TypeError(f"Expected str or None for title, got {type(title).__name__}.")
    validate_int(max_loops, min_value=1, max_value=16, name="max_loops")
    if max_seconds is not None:
        validate_float(max_seconds, min_value=0.0, name="max_seconds")
    validate_int(max_steps, min_value=1, name="max_steps")
    validate_int(max_notes, min_value=1, name="max_notes")
    validate_int(max_total_notes, min_value=1, name="max_total_notes")
    validate_int(max_pattern_cells, min_value=1, name="max_pattern_cells")
    validate_int(max_html_bytes, min_value=1, name="max_html_bytes")
    validate_bool(include_piano_roll, name="include_piano_roll")
    validate_bool(include_patterns, name="include_patterns")
    validate_bool(include_instruments, name="include_instruments")
    if theme not in ("dark", "light", "auto"):
        raise ValueError(f"theme must be 'dark', 'light', or 'auto', got {theme!r}.")

    song._sync_derived_views()

    if subsong is not None:
        sub_idx, _ = song._resolve_subsong(subsong)
        sub_indices: tuple[int, ...] = (sub_idx,)
    else:
        sub_indices = tuple(range(len(song.subsongs)))

    doc_title = title if title is not None else (song.title or f"Untitled ({song.FORMAT_NAME})")
    author = song.author or ""
    chips = song._song_chips(sub_indices)
    header_bytes = (
        _utf8_len(_EMBEDDED_CSS)
        + _utf8_len(_EMBEDDED_JS)
        + _utf8_len(doc_title) * 3
        + _utf8_len(author) * 2
        + _utf8_len(song.tracker or "")
        + sum(_utf8_len(str(c)) + 28 for c in chips)
        + 1024
    )

    budget = _ReportBudget(
        remaining_notes=max_total_notes,
        remaining_cells=max_pattern_cells,
        max_html_bytes=max_html_bytes,
        estimated_bytes=header_bytes,
    )
    if budget.estimated_bytes > max_html_bytes:
        raise FormatError(f"HTML report exceeds max_html_bytes limit ({max_html_bytes} bytes).")

    effect_cache: dict[tuple[str, int | None], dict[str, Any]] = {}
    sub_payloads = [
        _extract_subsong_payload(
            song,
            idx,
            is_first_subsong=(pos == 0),
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            max_notes=max_notes,
            include_piano_roll=include_piano_roll,
            include_patterns=include_patterns,
            budget=budget,
            effect_cache=effect_cache,
        )
        for pos, idx in enumerate(sub_indices)
    ]

    lint_html = ""
    if include_lint is not None:
        lreport = lint_song(song, target=include_lint, subsong=subsong)
        lint_html = _render_lint_panel(lreport, budget=budget)

    first_sub = sub_payloads[0] if sub_payloads else None

    chip_badges = "".join(f'<span class="badge">{_esc(c)}</span>' for c in chips)
    tracker_badge = f'<span class="badge">{_esc(song.tracker)}</span>' if song.tracker else ""

    sub_select_html = ""
    if len(sub_payloads) > 1:
        opts = "".join(
            f'<option value="{i}">#{_esc(sp["index"])}: {_esc(sp["name"])}</option>'
            for i, sp in enumerate(sub_payloads)
        )
        sub_select_html = f'<label class="muted">Subsong <select id="subsong-select">{opts}</select></label>'

    stats_html = ""
    if first_sub is not None:
        t = first_sub["timing"]
        ne_txt = f"{t['note_events']}+" if t.get("note_events_truncated") else str(t["note_events"])
        stat_pairs = (
            ("Duration", f"{t['total_text']} ({'loops' if t['loops'] else 'one-shot'})"),
            ("Intro / Loop", f"{t['intro_text']} / {t['loop_text']}"),
            (
                "Tick Rate",
                f"{first_sub['tick_hz']} Hz | spd {','.join(str(s) for s in first_sub['speeds'])}"
                if first_sub["tick_hz"] is not None
                else "—",
            ),
            ("Layout", f"{first_sub['n_channels']} ch | {first_sub['n_orders']} ord | {first_sub['n_rows']} rows"),
            ("Note Events", ne_txt),
            (
                "Termination",
                f"{t['termination_reason']}"
                + (f" ({t['unreachable_orders']} unreach)" if t["unreachable_orders"] else ""),
            ),
        )
        stats_html = "".join(
            f'<div class="stat"><div class="stat-label">{_esc(k)}</div>'
            f'<div class="stat-val">{_esc(v)}</div></div>'
            for k, v in stat_pairs
        )

    pr_panel_html = ""
    if include_piano_roll and first_sub is not None:
        pr_note = (
            '<span class="muted">Channel activity timeline (no pitched MIDI notes)</span>'
            if first_sub["piano_roll_fallback"]
            else '<span class="muted">Hover or click notes to inspect; click channel pills to toggle</span>'
        )
        pr_tot = first_sub["piano_roll_total"]
        pr_ren = first_sub["piano_roll_rendered"]
        if first_sub.get("piano_roll_truncated") or (isinstance(pr_tot, int) and pr_tot > pr_ren):
            tot_lbl = f"{pr_tot:,}" if isinstance(pr_tot, int) else f"{pr_ren:,}+"
            trunc_msg = (
                f"Showing first {pr_ren:,} of {tot_lbl} note events "
                f"(increase max_notes / max_total_notes to show all)."
            )
            trunc_html = f'<div class="notice-banner" id="pr-warn">{_esc(trunc_msg)}</div>'
        else:
            trunc_html = '<div class="notice-banner hidden" id="pr-warn"></div>'
        pr_panel_html = (
            '<section class="panel" id="piano-roll-panel">'
            '<div class="panel-head"><h2>Piano Roll Timeline</h2>'
            '<div class="controls">'
            '<button type="button" class="active" data-zoom="1">1×</button>'
            '<button type="button" data-zoom="1.5">1.5×</button>'
            '<button type="button" data-zoom="2">2×</button>'
            '<button type="button" data-zoom="3">3×</button>'
            "</div></div>"
            f"{trunc_html}"
            '<div class="ch-toggles" id="ch-toggles"></div>'
            f'<div class="pr-scroll" id="pr-host">{first_sub["piano_roll_svg"]}</div>'
            f'<div class="pr-tip-bar" id="pr-tip">{pr_note}</div>'
            "</section>"
        )

    pat_panel_html = ""
    if include_patterns and first_sub is not None:
        static_grid = _render_static_order_table(
            first_sub,
            budget=budget,
            max_pattern_cells=max_pattern_cells,
        )
        if first_sub.get("patterns_truncated"):
            pat_warn_html = (
                '<div class="notice-banner" id="pat-warn">'
                "Pattern cells capped by max_pattern_cells (additional cells omitted).</div>"
            )
        else:
            pat_warn_html = '<div class="notice-banner hidden" id="pat-warn"></div>'
        pat_panel_html = (
            '<section class="panel" id="pattern-panel">'
            '<div class="panel-head"><h2>Annotated Pattern &amp; Order Inspector</h2>'
            '<span class="muted">Hover or click any hex effect for decoded semantics</span></div>'
            f"{pat_warn_html}"
            '<div class="order-strip" id="order-strip"></div>'
            '<div class="fx-bar" id="fx-bar">Hover or click a highlighted effect badge in the grid below to inspect it.</div>'
            f'<div class="pat-scroll" id="pat-host">{static_grid}</div>'
            "</section>"
        )

    inst_panel_html = ""
    if include_instruments:
        cards_html = _render_instrument_cards(
            song,
            sub_indices,
            single_subsong=sub_indices[0] if subsong is not None else None,
            budget=budget,
        )
        inst_panel_html = (
            '<section class="panel" id="instruments-panel">'
            '<div class="panel-head"><h2>Instruments, Wavetables &amp; Samples</h2>'
            '<div class="controls">'
            '<input type="search" id="inst-search" placeholder="Filter by name or type…" aria-label="Filter instruments"/>'
            '<label class="muted"><input type="checkbox" id="inst-used-only"/> Used only</label>'
            "</div></div>"
            f"{cards_html}</section>"
        )

    from . import __version__

    # Avoid duplicating the SSR piano roll SVG for subsong 0 inside JSON; JS clones the initial <svg>.
    json_subsongs: list[dict[str, Any]] = []
    for pos, sp in enumerate(sub_payloads):
        if pos == 0:
            sp_json = {k: v for k, v in sp.items() if k != "piano_roll_svg"}
        else:
            sp_json = sp
        json_subsongs.append(sp_json)

    payload_json = _safe_json_for_script(
        {
            "format": song.FORMAT_NAME,
            "title": doc_title,
            "author": author,
            "subsongs": json_subsongs,
        }
    )

    toggle_label = "Dark theme" if theme == "light" else ("Toggle theme" if theme == "auto" else "Light theme")
    author_line = f'<div class="muted">by {_esc(author)}</div>' if author else ""

    doc = (
        f'<!DOCTYPE html>\n'
        f'<html lang="en" data-theme="{_esc(theme)}">\n'
        f"<head>\n"
        f'<meta charset="utf-8"/>\n'
        f'<meta http-equiv="Content-Security-Policy" content="{_OFFLINE_CSP}"/>\n'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"/>\n'
        f"<title>{_esc(doc_title)} — pulseroll report</title>\n"
        f"<style>{_EMBEDDED_CSS}</style>\n"
        f"</head>\n"
        f"<body>\n"
        f'<div class="wrap">\n'
        f'<header class="hero">\n'
        f'<div><h1>{_esc(doc_title)}</h1>{author_line}'
        f'<div class="hero-meta">'
        f'<span class="badge badge-fmt">{_esc(song.FORMAT_NAME)}</span>'
        f"{tracker_badge}{chip_badges}"
        f"</div></div>\n"
        f'<div class="controls">{sub_select_html}'
        f'<button type="button" id="theme-toggle">{_esc(toggle_label)}</button></div>\n'
        f"</header>\n"
        f'<section class="stats-grid" id="stats-grid">{stats_html}</section>\n'
        f"{lint_html}\n"
        f"{pr_panel_html}\n"
        f"{pat_panel_html}\n"
        f"{inst_panel_html}\n"
        f"<footer>Generated offline by pulseroll {_esc(__version__)} — zero external assets</footer>\n"
        f"</div>\n"
        f'<script type="application/json" id="pulseroll-report-data">{payload_json}</script>\n'
        f"<script>{_EMBEDDED_JS}</script>\n"
        f"</body>\n"
        f"</html>\n"
    )
    doc_byte_len = len(doc.encode("utf-8"))
    if doc_byte_len > max_html_bytes:
        raise FormatError(
            f"HTML report exceeds max_html_bytes limit ({doc_byte_len} > {max_html_bytes} bytes)."
        )
    return doc


def export_html_report(
    song: Song,
    target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | TextIO | BinaryIO | IO[Any],
    *,
    subsong: int | None = None,
    title: str | None = None,
    max_loops: int = 1,
    max_seconds: float | None = None,
    max_steps: int = 250_000,
    max_notes: int = 8000,
    max_total_notes: int = DEFAULT_HTML_MAX_TOTAL_NOTES,
    max_pattern_cells: int = DEFAULT_HTML_MAX_PATTERN_CELLS,
    max_html_bytes: int = DEFAULT_HTML_MAX_HTML_BYTES,
    include_piano_roll: bool = True,
    include_patterns: bool = True,
    include_instruments: bool = True,
    include_lint: str | Sequence[str] | None = None,
    theme: HTMLTheme = "dark",
) -> None:
    """Write a self-contained interactive HTML song report to ``target``.

    ``target`` may be a filesystem path (``str`` / ``PathLike``), a writable
    text stream (``TextIO``), or a writable binary stream (``BinaryIO``).
    """
    doc = song_to_html(
        song,
        subsong=subsong,
        title=title,
        max_loops=max_loops,
        max_seconds=max_seconds,
        max_steps=max_steps,
        max_notes=max_notes,
        max_total_notes=max_total_notes,
        max_pattern_cells=max_pattern_cells,
        max_html_bytes=max_html_bytes,
        include_piano_roll=include_piano_roll,
        include_patterns=include_patterns,
        include_instruments=include_instruments,
        include_lint=include_lint,
        theme=theme,
    )
    write_fn: Any = getattr(target, "write", None)
    if callable(write_fn):
        try:
            write_fn(doc)
        except TypeError:
            write_fn(doc.encode("utf-8"))
        return
    path = os.fspath(target)  # type: ignore[arg-type]
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(doc)
