"""Pure-Python Standard MIDI File (SMF Type 1) writer for pulseroll songs."""

from __future__ import annotations

import os
import struct
from collections.abc import Iterable
from typing import TYPE_CHECKING, BinaryIO

from . import _io
from ._validation import validate_bool, validate_float, validate_int
from .timeline import LegatoMode, NoteEvent, _validate_note_event_args

if TYPE_CHECKING:
    from .song import Song

__all__ = [
    "save_song_midi",
    "song_to_midi",
]

_DEFAULT_MIDI_BPM: float = 120.0
_DEFAULT_TICKS_PER_BEAT: int = 480
_DEFAULT_VELOCITY: int = 100
_PITCH_BEND_CENTER: int = 8192

# Priority ordering for simultaneous events on the same MIDI tick:
# Note-Off first so re-triggered pitches never overlap, then Program / CC / Pitch-Bend, then Note-On.
_PRIO_META = 0
_PRIO_NOTE_OFF = 1
_PRIO_PROGRAM = 2
_PRIO_CC = 3
_PRIO_PITCH_BEND = 4
_PRIO_NOTE_ON = 5


def _encode_vlq(value: int) -> bytes:
    """Encode a non-negative integer as a MIDI variable-length quantity (VLQ)."""
    if value < 0:
        raise ValueError(f"MIDI VLQ value must be >= 0, got {value}.")
    buf = [value & 0x7F]
    value >>= 7
    while value:
        buf.append((value & 0x7F) | 0x80)
        value >>= 7
    buf.reverse()
    return bytes(buf)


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


def _pitch_bend_event(midi_ch: int, value_14bit: int) -> bytes:
    clamped = max(0, min(16383, value_14bit))
    lsb = clamped & 0x7F
    msb = (clamped >> 7) & 0x7F
    return bytes((0xE0 | (midi_ch & 0x0F), lsb, msb))


def _build_track_chunk(events: list[tuple[int, int, int, bytes]]) -> bytes:
    """Encode sorted ``(tick, priority, seq, raw_message)`` entries into an ``MTrk`` chunk."""
    events.sort(key=lambda item: (item[0], item[1], item[2]))
    body = bytearray()
    prev_tick = 0
    for tick, _prio, _seq, payload in events:
        delta = tick - prev_tick
        if delta < 0:
            delta = 0
        body.extend(_encode_vlq(delta))
        body.extend(payload)
        prev_tick = tick
    # End-of-Track meta-event (FF 2F 00) at delta 0 after final event.
    body.extend(b"\x00\xFF\x2F\x00")
    return b"MTrk" + struct.pack(">I", len(body)) + bytes(body)


def _assign_midi_channel(track_ordinal: int) -> int:
    """Assign MIDI channels 0..15 while skipping GM percussion channel 9."""
    slot = track_ordinal % 15
    return slot + 1 if slot >= 9 else slot


def _infer_volume_scale(song: Song, channel_events: list[NoteEvent]) -> int:
    """Choose a sensible volume scale ceiling for normalizing channel volumes into 0..127."""
    max_vol = song.MAX_VOLUME
    if max_vol is not None and max_vol <= 64:
        return max(1, max_vol)
    observed_max = 0
    for ev in channel_events:
        if ev.volume is not None and ev.volume > observed_max:
            observed_max = ev.volume
    for ceiling in (15, 31, 63, 64, 127):
        if observed_max <= ceiling:
            return ceiling
    return max(127, observed_max)


def _extract_fine_pitch_bend(ev: NoteEvent) -> int | None:
    """Map standard fine-pitch / detune effects (``Pxx`` or ``E5xx``) to 14-bit MIDI pitch bend."""
    for fx in ev.effects:
        code = fx.code.upper()
        param = fx.param
        if param is None:
            continue
        if code in ("P", "E5") and 0 <= param <= 0xFF:
            # 0x80 is center; +/-128 maps cleanly onto +/-1 semitone within standard +/-2 semitone range.
            offset = round(((param - 0x80) / 128.0) * 4096.0)
            return max(0, min(16383, _PITCH_BEND_CENTER + offset))
    return None


def _channel_label(song: Song, sub_idx: int, channel: int, chip_hint: str | None) -> str:
    chip = chip_hint
    if chip is None and 0 <= channel < song.subsongs[sub_idx].n_channels:
        chip = song._channel_chip(sub_idx, channel)
    if chip:
        return f"{chip} Ch {channel}"
    return f"Ch {channel}"


def _encode_events_to_smf(
    song: Song,
    sub_idx: int,
    events: Iterable[NoteEvent],
    *,
    ticks_per_beat: int,
    bpm: float,
    velocity: int,
    include_volume_cc: bool,
    include_program_changes: bool,
    include_pitch_bend: bool,
    include_empty_channels: bool,
    total_channels: int,
    channel_chips: dict[int, str | None],
) -> bytes:
    us_per_beat = round(60_000_000.0 / bpm)
    if us_per_beat < 1 or us_per_beat > 0xFFFFFF:
        raise ValueError(
            f"bpm {bpm!r} yields out-of-range MIDI tempo {us_per_beat} us/beat (must fit 1..16777215)."
        )
    ticks_per_second = (ticks_per_beat * 1_000_000.0) / us_per_beat

    by_channel: dict[int, list[NoteEvent]] = {}
    if include_empty_channels:
        for ch in range(total_channels):
            by_channel[ch] = []

    for ev in events:
        if ev.midi_note is None or ev.duration_seconds <= 0.0:
            continue
        if not (0 <= ev.midi_note <= 127):
            continue
        bucket = by_channel.get(ev.channel)
        if bucket is None:
            by_channel[ev.channel] = [ev]
        else:
            bucket.append(ev)
        if ev.chip is not None and ev.channel not in channel_chips:
            channel_chips[ev.channel] = ev.chip

    # Track 0: Conductor / Tempo track
    sub = song.subsongs[sub_idx]
    conductor_name = song.title or sub.name or f"{song.FORMAT_NAME.upper()} Subsong {sub_idx}"
    conductor_events: list[tuple[int, int, int, bytes]] = [
        (0, _PRIO_META, 0, _track_name_event(conductor_name)),
        (0, _PRIO_META, 1, _tempo_event(us_per_beat)),
        (0, _PRIO_META, 2, _time_signature_event()),
    ]
    tracks: list[bytes] = [_build_track_chunk(conductor_events)]

    # Tracks 1..N: One MIDI track per chip channel
    for ordinal, ch in enumerate(sorted(by_channel)):
        ch_events = by_channel[ch]
        midi_ch = _assign_midi_channel(ordinal)
        chip_hint = channel_chips.get(ch)
        if chip_hint is None and ch_events:
            chip_hint = ch_events[0].chip
        label = _channel_label(song, sub_idx, ch, chip_hint)

        vol_scale = _infer_volume_scale(song, ch_events) if ch_events else 127
        track_msgs: list[tuple[int, int, int, bytes] | None] = [
            (0, _PRIO_META, 0, _track_name_event(label)),
        ]
        seq = 1
        last_program: int | None = None
        last_cc7: int | None = None
        last_bend: int | None = None

        # Track (on_pos, off_pos, on_tick) per pitch to guarantee non-overlapping, strictly positive intervals.
        active_pitch: dict[int, tuple[int, int, int]] = {}

        for ev in ch_events:
            assert ev.midi_note is not None
            pitch = ev.midi_note
            start_tick = max(0, round(ev.start_seconds * ticks_per_second))
            end_tick = max(start_tick, round(ev.end_seconds * ticks_per_second))
            if end_tick == start_tick:
                end_tick = start_tick + 1

            # If this pitch is still active past start_tick (e.g. from rounding/1-tick clamping),
            # trim it cleanly to start_tick, or drop the superseded zero-tick predecessor.
            prev_active = active_pitch.get(pitch)
            if prev_active is not None:
                prev_on_pos, prev_off_pos, prev_on_tick = prev_active
                prev_entry = track_msgs[prev_off_pos]
                if prev_entry is not None and prev_entry[0] > start_tick:
                    if start_tick > prev_on_tick:
                        track_msgs[prev_off_pos] = (start_tick, prev_entry[1], prev_entry[2], prev_entry[3])
                    else:
                        track_msgs[prev_on_pos] = None
                        track_msgs[prev_off_pos] = None

            if include_program_changes and ev.instrument is not None:
                program = ev.instrument & 0x7F
                if program != last_program:
                    track_msgs.append((start_tick, _PRIO_PROGRAM, seq, bytes((0xC0 | midi_ch, program))))
                    seq += 1
                    last_program = program

            note_vel = velocity
            if ev.volume is not None:
                scaled_vol = song._normalize_midi_volume(sub_idx, ch, ev.volume, vol_scale)
                if include_volume_cc:
                    if scaled_vol != last_cc7:
                        track_msgs.append((start_tick, _PRIO_CC, seq, bytes((0xB0 | midi_ch, 7, scaled_vol))))
                        seq += 1
                        last_cc7 = scaled_vol
                else:
                    note_vel = max(1, scaled_vol)

            if include_pitch_bend:
                bend = _extract_fine_pitch_bend(ev)
                target_bend = _PITCH_BEND_CENTER if bend is None else bend
                if target_bend != last_bend and (bend is not None or last_bend is not None):
                    track_msgs.append((start_tick, _PRIO_PITCH_BEND, seq, _pitch_bend_event(midi_ch, target_bend)))
                    seq += 1
                    last_bend = target_bend

            on_pos = len(track_msgs)
            track_msgs.append((start_tick, _PRIO_NOTE_ON, seq, bytes((0x90 | midi_ch, pitch, note_vel))))
            seq += 1
            off_pos = len(track_msgs)
            track_msgs.append((end_tick, _PRIO_NOTE_OFF, seq, bytes((0x80 | midi_ch, pitch, 0))))
            seq += 1
            active_pitch[pitch] = (on_pos, off_pos, start_tick)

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
    ticks_per_beat: int = _DEFAULT_TICKS_PER_BEAT,
    bpm: float = _DEFAULT_MIDI_BPM,
    velocity: int = _DEFAULT_VELOCITY,
    include_volume_cc: bool = True,
    include_program_changes: bool = True,
    include_pitch_bend: bool = False,
    include_empty_channels: bool = False,
    include_second_chip: bool = True,
) -> bytes:
    """Serialize ``song`` to Standard MIDI File (SMF Type 1) bytes using pure Python stdlib.

    Built directly on :meth:`~pulseroll.song.Song.iter_note_events` so tempo changes,
    grooves, virtual tempo, transposes, note cuts/delays, and loop lengths translate
    faithfully into MIDI tick timestamps.

    :param song: Loaded or constructed :class:`~pulseroll.song.Song`.
    :param subsong: 0-based subsong index (defaults to ``song.current_subsong``).
    :param max_loops: Number of steady-state loop iterations to export (default ``1``).
    :param max_seconds: Optional playback duration cap in seconds.
    :param max_steps: Maximum visited rows safety bound.
    :param start_order: Optional 0-based order index overriding ``subsong.start_order``.
    :param legato_mode: ``"merge"`` (default) or ``"split"``.
    :param ticks_per_beat: SMF PPQ division (``1..32767``, default ``480``).
    :param bpm: Conductor track tempo in BPM (default ``120.0``).
    :param velocity: Default Note-On velocity (``1..127``, default ``100``).
    :param include_volume_cc: Emit MIDI CC7 volume controller messages when ``True`` (default);
        when ``False``, map tracker note volume to Note-On velocity instead.
    :param include_program_changes: Emit MIDI Program Change messages from instrument indices
        (modulo 128) when ``True`` (default).
    :param include_pitch_bend: Emit 14-bit MIDI pitch-bend messages for fine-pitch effects
        (``Pxx`` / ``E5xx``) when ``True`` (default ``False``).
    :param include_empty_channels: Emit named empty tracks for silent channels when ``True``
        (default ``False``).
    :param include_second_chip: On dual-chip VT2 TurboSound modules, include Chip 2 channels
        ``3..5`` when ``True`` (default). Ignored on single-chip formats.
    """
    from .song import Song as _Song

    if not isinstance(song, _Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    sub_idx, sub, loops_limit, sec_limit, steps_limit, start_ord = _validate_note_event_args(
        song,
        subsong,
        max_loops=max_loops,
        max_seconds=max_seconds,
        max_steps=max_steps,
        start_order=start_order,
        legato_mode=legato_mode,
    )
    ppq = validate_int(ticks_per_beat, min_value=1, max_value=32767, name="ticks_per_beat")
    tempo_bpm = validate_float(bpm, min_value=3.58, max_value=60_000_000.0, name="bpm")
    vel = validate_int(velocity, min_value=1, max_value=127, name="velocity")
    vol_cc_flag = validate_bool(include_volume_cc, name="include_volume_cc")
    prog_flag = validate_bool(include_program_changes, name="include_program_changes")
    bend_flag = validate_bool(include_pitch_bend, name="include_pitch_bend")
    empty_flag = validate_bool(include_empty_channels, name="include_empty_channels")
    second_chip_flag = validate_bool(include_second_chip, name="include_second_chip")

    total_channels = sub.n_channels
    channel_chips: dict[int, str | None] = {
        ch: song._channel_chip(sub_idx, ch) for ch in range(sub.n_channels)
    }

    second_chip = getattr(song, "second_chip", None)
    if second_chip_flag and second_chip is not None and isinstance(second_chip, _Song):
        events: Iterable[NoteEvent] = song.iter_note_events(  # type: ignore[call-arg]
            subsong=sub_idx,
            max_loops=loops_limit,
            max_seconds=sec_limit,
            max_steps=steps_limit,
            start_order=start_ord,
            legato_mode=legato_mode,
            include_second_chip=True,
        )
        chip1_name = song._channel_chip(sub_idx, 0)
        chip2_name = second_chip._channel_chip(0, 0)
        if chip1_name:
            for ch in range(sub.n_channels):
                channel_chips[ch] = f"{chip1_name} #1" if not chip1_name.endswith("#1") else chip1_name
        base_ch = sub.n_channels
        for ch2 in range(second_chip.n_channels):
            channel_chips[base_ch + ch2] = (
                f"{chip2_name} #2" if chip2_name and not chip2_name.endswith("#2") else chip2_name
            )
        total_channels = sub.n_channels + second_chip.n_channels
    elif second_chip is not None and isinstance(second_chip, _Song):
        events = song.iter_note_events(  # type: ignore[call-arg]
            subsong=sub_idx,
            max_loops=loops_limit,
            max_seconds=sec_limit,
            max_steps=steps_limit,
            start_order=start_ord,
            legato_mode=legato_mode,
            include_second_chip=False,
        )
    else:
        events = song.iter_note_events(
            subsong=sub_idx,
            max_loops=loops_limit,
            max_seconds=sec_limit,
            max_steps=steps_limit,
            start_order=start_ord,
            legato_mode=legato_mode,
        )

    return _encode_events_to_smf(
        song,
        sub_idx,
        events,
        ticks_per_beat=ppq,
        bpm=tempo_bpm,
        velocity=vel,
        include_volume_cc=vol_cc_flag,
        include_program_changes=prog_flag,
        include_pitch_bend=bend_flag,
        include_empty_channels=empty_flag,
        total_channels=total_channels,
        channel_chips=channel_chips,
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
    ticks_per_beat: int = _DEFAULT_TICKS_PER_BEAT,
    bpm: float = _DEFAULT_MIDI_BPM,
    velocity: int = _DEFAULT_VELOCITY,
    include_volume_cc: bool = True,
    include_program_changes: bool = True,
    include_pitch_bend: bool = False,
    include_empty_channels: bool = False,
    include_second_chip: bool = True,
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
    )
    _io.write(target, data)
