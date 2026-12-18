"""Pure-Python Standard MIDI File (SMF Type 1) writer for pulseroll songs."""

from __future__ import annotations

from bisect import bisect_right
import os
import struct
from collections.abc import Iterable
from operator import itemgetter
from typing import TYPE_CHECKING, BinaryIO

from . import _io
from ._validation import validate_bool, validate_float, validate_int
from .timeline import LegatoMode, NoteEvent, _validate_note_event_args

if TYPE_CHECKING:
    from .song import Song

__all__ = [
    "song_to_midi",
    "save_song_midi",
]

_MAX_VLQ: int = 0x0FFFFFFF
_MAX_SMF_TRACKS: int = 0xFFFF

# Priority ordering for simultaneous events on the same MIDI tick:
# Note-Off first so re-triggered pitches never overlap, then Program / CC / Pitch-Bend, then Note-On.
_PRIO_META = 0
_PRIO_NOTE_OFF = 1
_PRIO_PROGRAM = 2
_PRIO_CC = 3
_PRIO_PITCH_BEND = 4
_PRIO_NOTE_ON = 5

_EVENT_SORT_KEY = itemgetter(0, 1, 2)

# Lightweight per-note tuple stored while grouping events by channel:
# (start_seconds, end_seconds, midi_note, instrument, volume, pitch_bend, note_velocity)
_CompactNote = tuple[float, float, int, int | None, int | None, int | None, int]


def _encode_vlq(value: int) -> bytes:
    """Encode a non-negative integer as a 1..4 byte SMF 1.0 variable-length quantity (VLQ)."""
    if value < 0 or value > _MAX_VLQ:
        raise ValueError(f"MIDI VLQ value must be in 0..{_MAX_VLQ}, got {value}.")
    if value < 0x80:
        return bytes((value,))
    if value < 0x4000:
        return bytes((((value >> 7) & 0x7F) | 0x80, value & 0x7F))
    if value < 0x200000:
        return bytes((((value >> 14) & 0x7F) | 0x80, ((value >> 7) & 0x7F) | 0x80, value & 0x7F))
    return bytes((
        ((value >> 21) & 0x7F) | 0x80,
        ((value >> 14) & 0x7F) | 0x80,
        ((value >> 7) & 0x7F) | 0x80,
        value & 0x7F,
    ))


def _meta_event(meta_type: int, payload: bytes) -> bytes:
    return bytes((0xFF, meta_type)) + _encode_vlq(len(payload)) + payload


def _track_name_event(name: str) -> bytes:
    encoded = name.encode("utf-8", errors="replace")
    return _meta_event(0x03, encoded)


def _tempo_event(us_per_beat: int) -> bytes:
    return _meta_event(
        0x51,
        bytes(((us_per_beat >> 16) & 0xFF, (us_per_beat >> 8) & 0xFF, us_per_beat & 0xFF)),
    )


def _time_signature_event() -> bytes:
    # 4/4 time, 24 MIDI clocks per quarter note, 8 thirty-second notes per quarter note.
    return _meta_event(0x58, bytes((4, 2, 24, 8)))


def _midi_port_event(port: int) -> bytes:
    return _meta_event(0x21, bytes((port & 0x7F,)))


def _pitch_bend_event(midi_ch: int, value_14bit: int) -> bytes:
    clamped = max(0, min(16383, value_14bit))
    lsb = clamped & 0x7F
    msb = (clamped >> 7) & 0x7F
    return bytes((0xE0 | (midi_ch & 0x0F), lsb, msb))


def _build_track_chunk(
    events: list[tuple[int, int, int, bytes]],
    *,
    end_tick: int | None = None,
) -> bytes:
    """Encode sorted ``(tick, priority, seq, raw_message)`` entries into an ``MTrk`` chunk."""
    events.sort(key=_EVENT_SORT_KEY)
    body = bytearray()
    append_byte = body.append
    extend_bytes = body.extend

    def _write_delta(delta: int) -> None:
        if delta < 0:
            delta = 0
        if delta < 0x80:
            append_byte(delta)
        elif delta < 0x4000:
            append_byte(((delta >> 7) & 0x7F) | 0x80)
            append_byte(delta & 0x7F)
        elif delta < 0x200000:
            append_byte(((delta >> 14) & 0x7F) | 0x80)
            append_byte(((delta >> 7) & 0x7F) | 0x80)
            append_byte(delta & 0x7F)
        elif delta <= _MAX_VLQ:
            append_byte(((delta >> 21) & 0x7F) | 0x80)
            append_byte(((delta >> 14) & 0x7F) | 0x80)
            append_byte(((delta >> 7) & 0x7F) | 0x80)
            append_byte(delta & 0x7F)
        else:
            raise ValueError(
                f"MIDI delta time {delta} exceeds SMF 1.0 4-byte VLQ limit ({_MAX_VLQ}); "
                "use a lower ticks_per_beat or bpm."
            )

    prev_tick = 0
    for tick, _prio, _seq, payload in events:
        _write_delta(tick - prev_tick)
        extend_bytes(payload)
        prev_tick = tick
    # End-of-Track meta-event (FF 2F 00), advancing to end_tick when trailing silence exists.
    eot_delta = (end_tick - prev_tick) if (end_tick is not None and end_tick > prev_tick) else 0
    _write_delta(eot_delta)
    extend_bytes(b"\xFF\x2F\x00")
    return b"MTrk" + struct.pack(">I", len(body)) + bytes(body)


def _assign_midi_channel(track_ordinal: int) -> int:
    """Assign MIDI channels 0..15 while skipping GM percussion channel 9."""
    slot = track_ordinal % 15
    return slot + 1 if slot >= 9 else slot


def _infer_volume_scale(song: Song, channel_notes: list[_CompactNote]) -> int:
    """Choose a fallback volume scale ceiling for generic/unclassified chips."""
    max_vol = song.MAX_VOLUME
    if max_vol is not None and max_vol <= 64:
        return max(1, max_vol)
    observed_max = 0
    for item in channel_notes:
        vol = item[4]
        if vol is not None and vol > observed_max:
            observed_max = vol
    for ceiling in (15, 31, 63, 64, 127):
        if observed_max <= ceiling:
            return ceiling
    return max(127, observed_max)


def _encode_events_to_smf(
    song: Song,
    sub_idx: int,
    events: Iterable[NoteEvent],
    *,
    ticks_per_beat: int,
    bpm: float,
    tempo_map: list[tuple[float, float]] | None = None,
    velocity: int,
    include_volume_cc: bool,
    include_program_changes: bool,
    include_pitch_bend: bool,
    include_empty_channels: bool,
    gm_percussion: bool = False,
    total_channels: int,
    channel_chips: dict[int, str | None],
    end_sec_out: list[float] | None = None,
) -> bytes:
    from .song import Song as _Song

    # Build piecewise-linear tempo segments for sec -> SMF tick conversion & Track 0 meta-events.
    raw_segments: list[tuple[float, float]] = [(0.0, bpm)]
    if tempo_map:
        cleaned: list[tuple[float, float]] = []
        for t_sec, t_bpm in tempo_map:
            if t_sec < 0.0:
                t_sec = 0.0
            if t_bpm < 3.58:
                t_bpm = 3.58
            elif t_bpm > 60_000_000.0:
                t_bpm = 60_000_000.0
            if not cleaned:
                cleaned.append((0.0, t_bpm) if t_sec == 0.0 else (0.0, bpm))
                if t_sec > 0.0:
                    cleaned.append((t_sec, t_bpm))
            elif t_sec <= cleaned[-1][0]:
                cleaned[-1] = (cleaned[-1][0], t_bpm)
            else:
                cleaned.append((t_sec, t_bpm))
        if cleaned:
            raw_segments = cleaned

    seg_times: list[float] = []
    seg_ticks: list[int] = []
    seg_tps: list[float] = []
    conductor_tempos: list[tuple[int, int]] = []  # (tick, us_per_beat)
    prev_us: int | None = None
    for idx_seg, (t_sec, seg_bpm) in enumerate(raw_segments):
        us_val = max(1, min(0xFFFFFF, round(60_000_000.0 / seg_bpm)))
        tps_val = (ticks_per_beat * 1_000_000.0) / us_val
        if idx_seg == 0:
            s_tick = 0
        else:
            dt = max(0.0, t_sec - seg_times[-1])
            s_tick = seg_ticks[-1] + round(dt * seg_tps[-1])
        if prev_us is None or us_val != prev_us:
            seg_times.append(t_sec)
            seg_ticks.append(s_tick)
            seg_tps.append(tps_val)
            conductor_tempos.append((s_tick, us_val))
            prev_us = us_val

    single_tempo = len(seg_times) == 1
    tps0 = seg_tps[0]

    def _sec_to_tick(sec: float) -> int:
        if single_tempo:
            return max(0, round(sec * tps0))
        k = bisect_right(seg_times, sec) - 1
        if k < 0:
            k = 0
        return max(0, seg_ticks[k] + round((sec - seg_times[k]) * seg_tps[k]))

    by_channel: dict[int, list[_CompactNote]] = {}
    if include_empty_channels:
        for ch in range(total_channels):
            by_channel[ch] = []

    extract_bend = song._extract_midi_pitch_bend if include_pitch_bend else None
    has_custom_vel = type(song)._extract_midi_velocity is not _Song._extract_midi_velocity
    extract_vel = song._extract_midi_velocity if has_custom_vel else None
    reset_bend_on_note = type(song)._MIDI_PITCH_BEND_RESETS_ON_NOTE

    for ev in events:
        midi_note = ev.midi_note
        if midi_note is None or ev.duration_seconds <= 0.0:
            continue
        if not (0 <= midi_note <= 127):
            continue
        bend = extract_bend(ev) if extract_bend is not None else None
        if ev.volume is None and extract_vel is not None:
            ev_vel = max(1, min(127, extract_vel(ev, sub_idx, ev.channel, velocity)))
        else:
            ev_vel = velocity
        compact: _CompactNote = (
            ev.start_seconds,
            ev.end_seconds,
            midi_note,
            ev.instrument,
            ev.volume,
            bend,
            ev_vel,
        )
        ch = ev.channel
        bucket = by_channel.get(ch)
        if bucket is None:
            by_channel[ch] = [compact]
        else:
            bucket.append(compact)
        if ev.chip is not None and ch not in channel_chips:
            channel_chips[ch] = ev.chip

    sorted_channels = sorted(by_channel)
    n_tracks = 1 + len(sorted_channels)
    if n_tracks > _MAX_SMF_TRACKS:
        raise ValueError(
            f"SMF Type 1 supports at most {_MAX_SMF_TRACKS} tracks, got {n_tracks}."
        )

    # Track 0: Conductor / Tempo track
    sub = song.subsongs[sub_idx]
    conductor_name = song.title or sub.name or f"{song.FORMAT_NAME.upper()} Subsong {sub_idx}"
    conductor_events: list[tuple[int, int, int, bytes]] = [
        (0, _PRIO_META, 0, _track_name_event(conductor_name)),
        (0, _PRIO_META, 1, _tempo_event(conductor_tempos[0][1])),
        (0, _PRIO_META, 2, _time_signature_event()),
    ]
    c_seq = 3
    for t_tick, t_us in conductor_tempos[1:]:
        conductor_events.append((t_tick, _PRIO_META, c_seq, _tempo_event(t_us)))
        c_seq += 1
    total_end_sec = max(end_sec_out) if end_sec_out else 0.0
    conductor_end_tick = _sec_to_tick(total_end_sec) if total_end_sec > 0.0 else None
    tracks: list[bytes] = [_build_track_chunk(conductor_events, end_tick=conductor_end_tick)]

    melodic_count = sum(
        1 for ch in sorted_channels if not (gm_percussion and song._is_percussion_channel(sub_idx, ch))
    )
    use_multi_port = melodic_count > 15
    norm_vol = song._normalize_midi_volume

    # Tracks 1..N: One MIDI track per chip channel
    melodic_ordinal = 0
    built_tracks: list[tuple[bool, list[tuple[int, int, int, bytes] | None]]] = []
    gm_perc_note_refs: list[tuple[int, int, int, int, int]] = []  # (start_tick, trk_idx, on_pos, off_pos, pitch)
    gm_perc_track_count = 0

    for ch in sorted_channels:
        ch_notes = by_channel.pop(ch)
        is_gm_perc = gm_percussion and song._is_percussion_channel(sub_idx, ch)
        if is_gm_perc:
            midi_ch = 9
            track_port = 0
            gm_perc_track_count += 1
        else:
            midi_ch = _assign_midi_channel(melodic_ordinal)
            track_port = melodic_ordinal // 15
            melodic_ordinal += 1
        label = song._midi_channel_name(sub_idx, ch, channel_chips.get(ch))

        vol_scale = _infer_volume_scale(song, ch_notes) if ch_notes else 127
        track_msgs: list[tuple[int, int, int, bytes] | None] = [
            (0, _PRIO_META, 0, _track_name_event(label)),
        ]
        seq = 1
        if use_multi_port:
            track_msgs.append((0, _PRIO_META, seq, _midi_port_event(track_port)))
            seq += 1

        last_program: int | None = None
        last_cc7: int | None = None
        last_bend: int | None = None

        # Track (on_pos, off_pos, on_tick) per pitch to guarantee non-overlapping, strictly positive intervals.
        active_pitch: dict[int, tuple[int, int, int]] = {}
        trk_idx = len(built_tracks)

        for start_sec, end_sec, pitch, inst, vol, bend, ev_vel in ch_notes:
            eff_pitch = max(0, min(127, song._gm_percussion_key(sub_idx, ch, pitch))) if is_gm_perc else pitch
            start_tick = _sec_to_tick(start_sec)
            end_tick = max(start_tick, _sec_to_tick(end_sec))
            if end_tick == start_tick:
                end_tick = start_tick + 1

            # If this pitch is still active past start_tick (e.g. from rounding/1-tick clamping),
            # trim it cleanly to start_tick, or drop the superseded zero-tick predecessor.
            prev_active = active_pitch.get(eff_pitch)
            if prev_active is not None:
                prev_on_pos, prev_off_pos, prev_on_tick = prev_active
                prev_entry = track_msgs[prev_off_pos]
                if prev_entry is not None and prev_entry[0] > start_tick:
                    if start_tick > prev_on_tick:
                        track_msgs[prev_off_pos] = (start_tick, prev_entry[1], prev_entry[2], prev_entry[3])
                    else:
                        track_msgs[prev_on_pos] = None
                        track_msgs[prev_off_pos] = None

            if include_program_changes and not is_gm_perc and inst is not None:
                program = inst & 0x7F
                if program != last_program:
                    track_msgs.append((start_tick, _PRIO_PROGRAM, seq, bytes((0xC0 | midi_ch, program))))
                    seq += 1
                    last_program = program

            note_vel = ev_vel
            if vol is not None:
                scaled_vol = norm_vol(sub_idx, ch, vol, vol_scale)
                if include_volume_cc:
                    if scaled_vol != last_cc7:
                        track_msgs.append((start_tick, _PRIO_CC, seq, bytes((0xB0 | midi_ch, 7, scaled_vol))))
                        seq += 1
                        last_cc7 = scaled_vol
                else:
                    note_vel = max(1, scaled_vol)

            if include_pitch_bend:
                eff_bend = (
                    bend
                    if bend is not None
                    else (8192 if (reset_bend_on_note and last_bend is not None and last_bend != 8192) else None)
                )
                if eff_bend is not None and eff_bend != last_bend:
                    track_msgs.append((start_tick, _PRIO_PITCH_BEND, seq, _pitch_bend_event(midi_ch, eff_bend)))
                    seq += 1
                    last_bend = eff_bend

            on_pos = len(track_msgs)
            track_msgs.append((start_tick, _PRIO_NOTE_ON, seq, bytes((0x90 | midi_ch, eff_pitch, note_vel))))
            seq += 1
            off_pos = len(track_msgs)
            track_msgs.append((end_tick, _PRIO_NOTE_OFF, seq, bytes((0x80 | midi_ch, eff_pitch, 0))))
            seq += 1
            active_pitch[eff_pitch] = (on_pos, off_pos, start_tick)
            if is_gm_perc:
                gm_perc_note_refs.append((start_tick, trk_idx, on_pos, off_pos, eff_pitch))

        built_tracks.append((is_gm_perc, track_msgs))

    # Resolve cross-track overlaps when multiple percussion tracks share GM Channel 10.
    if gm_perc_track_count > 1 and gm_perc_note_refs:
        # 1. If two DIFFERENT percussion tracks (e.g. NES Noise Ch 3 + DPCM Ch 4) collide at the
        #    exact same tick on the same GM drum key, reassign the colliding key consistently across
        #    the later track to an unused GM percussion key so zero hits are silently dropped!
        per_trk_pitches: dict[int, set[int]] = {}
        per_trk_tick_pitches: dict[int, dict[int, set[int]]] = {}
        all_used_pitches: set[int] = set()
        for start_tick, trk_idx, _on_pos, _off_pos, eff_pitch in gm_perc_note_refs:
            per_trk_pitches.setdefault(trk_idx, set()).add(eff_pitch)
            per_trk_tick_pitches.setdefault(trk_idx, {}).setdefault(eff_pitch, set()).add(start_tick)
            all_used_pitches.add(eff_pitch)

        seen_tick_pitch_owner: dict[tuple[int, int], int] = {}
        colliding_pairs: list[tuple[int, int]] = []
        colliding_set: set[tuple[int, int]] = set()
        for start_tick, trk_idx, _on_pos, _off_pos, eff_pitch in sorted(gm_perc_note_refs):
            tp_key = (start_tick, eff_pitch)
            owner = seen_tick_pitch_owner.get(tp_key)
            if owner is None:
                seen_tick_pitch_owner[tp_key] = trk_idx
            elif owner != trk_idx and (trk_idx, eff_pitch) not in colliding_set:
                colliding_set.add((trk_idx, eff_pitch))
                colliding_pairs.append((trk_idx, eff_pitch))

        if colliding_pairs:
            # Candidate pool prefers standard GM Percussion keys (35..81), then remaining MIDI keys.
            gm_candidates = list(range(35, 82)) + list(range(82, 128)) + list(range(34, -1, -1))
            trk_pitch_remap: dict[tuple[int, int], int] = {}
            occupied_by_other_ticks: dict[int, set[int]] = {}
            for _t_idx, p_map in per_trk_tick_pitches.items():
                for p_val, ticks in p_map.items():
                    occupied_by_other_ticks.setdefault(p_val, set()).update(ticks)

            for trk_idx, old_pitch in colliding_pairs:
                trk_pitches = per_trk_pitches[trk_idx]
                trk_ticks = per_trk_tick_pitches[trk_idx][old_pitch]
                chosen: int | None = None
                for cand in gm_candidates:
                    if cand not in all_used_pitches and cand not in trk_pitches:
                        chosen = cand
                        break
                if chosen is None:
                    for cand in gm_candidates:
                        if cand not in trk_pitches and occupied_by_other_ticks.get(cand, set()).isdisjoint(trk_ticks):
                            chosen = cand
                            break
                if chosen is not None:
                    trk_pitch_remap[(trk_idx, old_pitch)] = chosen
                    trk_pitches.add(chosen)
                    all_used_pitches.add(chosen)
                    occupied_by_other_ticks.setdefault(chosen, set()).update(trk_ticks)

            if trk_pitch_remap:
                remapped_refs: list[tuple[int, int, int, int, int]] = []
                for start_tick, trk_idx, on_pos, off_pos, eff_pitch in gm_perc_note_refs:
                    new_pitch = trk_pitch_remap.get((trk_idx, eff_pitch), eff_pitch)
                    if new_pitch != eff_pitch:
                        msgs = built_tracks[trk_idx][1]
                        on_entry = msgs[on_pos]
                        off_entry = msgs[off_pos]
                        if on_entry is not None:
                            raw_on = on_entry[3]
                            msgs[on_pos] = (
                                on_entry[0],
                                on_entry[1],
                                on_entry[2],
                                bytes((raw_on[0], new_pitch, raw_on[2])),
                            )
                        if off_entry is not None:
                            raw_off = off_entry[3]
                            msgs[off_pos] = (
                                off_entry[0],
                                off_entry[1],
                                off_entry[2],
                                bytes((raw_off[0], new_pitch, raw_off[2])),
                            )
                    remapped_refs.append((start_tick, trk_idx, on_pos, off_pos, new_pitch))
                gm_perc_note_refs = remapped_refs

        # 2. Trim any remaining non-simultaneous cross-track overlaps on identical keys.
        gm_perc_note_refs.sort()
        shared_ch9_active: dict[int, tuple[int, int, int, int]] = {}  # pitch -> (trk_idx, on_pos, off_pos, on_tick)
        for start_tick, trk_idx, on_pos, off_pos, eff_pitch in gm_perc_note_refs:
            cur_msgs = built_tracks[trk_idx][1]
            if cur_msgs[on_pos] is None or cur_msgs[off_pos] is None:
                continue
            prev_ch9 = shared_ch9_active.get(eff_pitch)
            if prev_ch9 is not None:
                p_trk, p_on, p_off, p_tick = prev_ch9
                p_msgs = built_tracks[p_trk][1]
                p_off_entry = p_msgs[p_off]
                if p_off_entry is not None and p_off_entry[0] > start_tick:
                    if start_tick > p_tick:
                        p_msgs[p_off] = (start_tick, p_off_entry[1], p_off_entry[2], p_off_entry[3])
                    else:
                        # Fallback only if all 128 MIDI keys were simultaneously saturated.
                        cur_msgs[on_pos] = None
                        cur_msgs[off_pos] = None
                        continue
            shared_ch9_active[eff_pitch] = (trk_idx, on_pos, off_pos, start_tick)

    for _is_p, track_msgs in built_tracks:
        tracks.append(_build_track_chunk([msg for msg in track_msgs if msg is not None]))

    header = b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), ticks_per_beat)
    return header + b"".join(tracks)


def song_to_midi(
    song: Song,
    *,
    subsong: int | None = None,
    max_loops: int = 1,
    max_seconds: float | None = None,
    max_steps: int = 250_000,
    start_order: int | None = None,
    legato_mode: LegatoMode = "merge",
    ticks_per_beat: int = 480,
    bpm: float | None = None,
    velocity: int = 100,
    include_volume_cc: bool = True,
    include_program_changes: bool = True,
    include_pitch_bend: bool = False,
    include_empty_channels: bool = False,
    include_second_chip: bool = True,
    gm_percussion: bool = False,
) -> bytes:
    """Serialize ``song`` to Standard MIDI File (SMF Type 1) bytes using pure Python stdlib.

    Built directly on :meth:`~pulseroll.song.Song.iter_note_events` (``steady_state_loops=True``,
    matching :func:`~pulseroll.analysis.get_loop_info` — note that :meth:`~pulseroll.song.Song.get_duration`
    uses ``steady_state_loops=False`` when speed changes precede loop wrap). Track 0's
    End-of-Track meta-event advances to the full simulated playback duration so trailing silence
    before loop wrap is preserved in DAWs.

    :param song: Loaded or constructed :class:`~pulseroll.song.Song`.
    :param subsong: 0-based subsong index (defaults to ``song.current_subsong``).
    :param max_loops: Number of steady-state loop iterations to export (default ``1``).
    :param max_seconds: Optional playback duration cap in seconds.
    :param max_steps: Maximum visited rows safety bound.
    :param start_order: Optional 0-based order index overriding ``subsong.start_order``.
    :param legato_mode: ``"merge"`` (default) or ``"split"``.
    :param ticks_per_beat: SMF PPQ division (``1..32767``, default ``480``).
    :param bpm: Optional fixed conductor track tempo in BPM. When omitted (``None``),
        defaults to ``120.0`` for most formats or the song's native BPM and tempo map
        (``Txx`` changes) on BPM-native formats such as LSDJ.
    :param velocity: Default Note-On velocity (``1..127``, default ``100``).
    :param include_volume_cc: Emit MIDI CC7 volume controller messages when ``True`` (default);
        when ``False``, map tracker note volume to Note-On velocity instead.
    :param include_program_changes: Emit MIDI Program Change messages from instrument indices
        (modulo 128) when ``True`` (default).
    :param include_pitch_bend: Emit 14-bit MIDI pitch-bend messages for format-native
        static fine-pitch / detune effects (``Pxx`` on FTM, ``E5xx`` on Furnace/DMF,
        ``0Pxx`` on BambooTracker) attached to note-trigger rows when ``True`` (default ``False``).
    :param include_empty_channels: Emit named empty tracks for silent channels when ``True``
        (default ``False``).
    :param include_second_chip: On dual-chip VT2 TurboSound modules, include Chip 2 channels
        ``3..5`` when ``True`` (default). Ignored on single-chip formats.
    :param gm_percussion: When ``True``, route noise, rhythm, DPCM, and digidrum channels to
        GM Percussion Channel 10 (0-based MIDI channel ``9``) instead of melodic channels.
        Defaults to ``False`` (all tracks use melodic channels ``0..8, 10..15``).
    """
    from .song import Song as _Song

    if not isinstance(song, _Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    sub_idx, _sub, loops_limit, sec_limit, steps_limit, start_ord = _validate_note_event_args(
        song,
        subsong,
        max_loops=max_loops,
        max_seconds=max_seconds,
        max_steps=max_steps,
        start_order=start_order,
        legato_mode=legato_mode,
    )
    ppq = validate_int(ticks_per_beat, min_value=1, max_value=32767, name="ticks_per_beat")
    if bpm is None:
        tempo_bpm = validate_float(song._default_midi_bpm(sub_idx), min_value=3.58, max_value=60_000_000.0, name="bpm")
        tempo_map = song._midi_tempo_map(
            sub_idx,
            max_loops=loops_limit,
            max_seconds=sec_limit,
            max_steps=steps_limit,
            start_order=start_ord,
        )
    else:
        tempo_bpm = validate_float(bpm, min_value=3.58, max_value=60_000_000.0, name="bpm")
        tempo_map = None
    vel = validate_int(velocity, min_value=1, max_value=127, name="velocity")
    vol_cc_flag = validate_bool(include_volume_cc, name="include_volume_cc")
    prog_flag = validate_bool(include_program_changes, name="include_program_changes")
    bend_flag = validate_bool(include_pitch_bend, name="include_pitch_bend")
    empty_flag = validate_bool(include_empty_channels, name="include_empty_channels")
    second_chip_flag = validate_bool(include_second_chip, name="include_second_chip")
    gm_perc_flag = validate_bool(gm_percussion, name="gm_percussion")

    end_sec_box: list[float] = []
    events, total_channels, channel_chips = song._midi_stream_source(
        sub_idx,
        max_loops=loops_limit,
        max_seconds=sec_limit,
        max_steps=steps_limit,
        start_order=start_ord,
        legato_mode=legato_mode,
        include_second_chip=second_chip_flag,
        end_sec_out=end_sec_box,
    )
    return _encode_events_to_smf(
        song,
        sub_idx,
        events,
        ticks_per_beat=ppq,
        bpm=tempo_bpm,
        tempo_map=tempo_map,
        velocity=vel,
        include_volume_cc=vol_cc_flag,
        include_program_changes=prog_flag,
        include_pitch_bend=bend_flag,
        include_empty_channels=empty_flag,
        gm_percussion=gm_perc_flag,
        total_channels=total_channels,
        channel_chips=channel_chips,
        end_sec_out=end_sec_box,
    )


def save_song_midi(
    song: Song,
    target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
    *,
    subsong: int | None = None,
    max_loops: int = 1,
    max_seconds: float | None = None,
    max_steps: int = 250_000,
    start_order: int | None = None,
    legato_mode: LegatoMode = "merge",
    ticks_per_beat: int = 480,
    bpm: float | None = None,
    velocity: int = 100,
    include_volume_cc: bool = True,
    include_program_changes: bool = True,
    include_pitch_bend: bool = False,
    include_empty_channels: bool = False,
    include_second_chip: bool = True,
    gm_percussion: bool = False,
) -> None:
    """Export ``song`` via :func:`song_to_midi` and write it to ``target`` (path or writable binary stream)."""
    data = song_to_midi(
        song,
        subsong=subsong,
        max_loops=max_loops,
        max_seconds=max_seconds,
        max_steps=max_steps,
        start_order=start_order,
        legato_mode=legato_mode,
        ticks_per_beat=ticks_per_beat,
        bpm=bpm,
        velocity=velocity,
        include_volume_cc=include_volume_cc,
        include_program_changes=include_program_changes,
        include_pitch_bend=include_pitch_bend,
        include_empty_channels=include_empty_channels,
        include_second_chip=include_second_chip,
        gm_percussion=gm_percussion,
    )
    _io.write(target, data)
