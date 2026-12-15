"""Standalone GoatTracker 2 instrument (``.ins``: ``GTI5`` / ``GTI4`` / ``GTI3`` / ``GTI2`` / ``GTI!``) I/O."""

from __future__ import annotations

from ..._binary import BinaryReader, BinaryWriter
from ..._validation import validate_format_int
from ...errors import FormatError, TruncatedDataError
from ...instruments import InstrumentProbeResult
from .instruments import (
    MAX_GT_INSTR_NAME_LEN,
    MAX_GT_TABLE_LEN,
    GoatInstrument,
    GoatTableEntry,
)

__all__ = [
    "GTI_MAGIC",
    "extract_table_slice",
    "is_damaged_gti",
    "is_valid_gti",
    "parse_gti",
    "probe_gti",
    "serialize_gti",
]

GTI_MAGIC: bytes = b"GTI5"
_GTI_ALL_MAGICS: tuple[bytes, ...] = (b"GTI5", b"GTI4", b"GTI3", b"GTI2", b"GTI!")


def _decode_gt_name(raw: bytes) -> str:
    nul = raw.find(b"\x00")
    trimmed = raw if nul < 0 else raw[:nul]
    return trimmed.decode("latin-1")


def _encode_gt_name(name: str) -> bytes:
    if not isinstance(name, str):
        raise FormatError(f"Expected str for GoatInstrument.name, got {type(name).__name__}.")
    try:
        encoded = name.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise FormatError(f"GoatInstrument.name contains non-Latin-1 characters: {exc}") from exc
    if b"\x00" in encoded:
        raise FormatError("GoatInstrument.name cannot contain NUL bytes.")
    if len(encoded) > MAX_GT_INSTR_NAME_LEN:
        encoded = encoded[:MAX_GT_INSTR_NAME_LEN]
    return encoded + b"\x00" * (MAX_GT_INSTR_NAME_LEN - len(encoded))


def _relocate_table_entries(
    entries: list[GoatTableEntry],
    orig_ptr: int,
    *,
    is_speed_table: bool = False,
) -> list[GoatTableEntry]:
    """Normalize table jump targets from ``orig_ptr``-based song coordinates to 1-based slice coordinates."""
    if is_speed_table or not entries:
        return [e.copy() for e in entries]
    out: list[GoatTableEntry] = []
    n = len(entries)
    for entry in entries:
        if entry.left == 0xFF and entry.right != 0:
            relocated = entry.right - orig_ptr + 1
            if 1 <= relocated <= n:
                out.append(GoatTableEntry(left=0xFF, right=relocated))
            else:
                out.append(GoatTableEntry(left=0xFF, right=0))
        else:
            out.append(entry.copy())
    return out


def extract_table_slice(
    table: list[GoatTableEntry],
    ptr: int,
    *,
    is_speed_table: bool = False,
) -> list[GoatTableEntry]:
    """Extract all table rows reachable from 1-based ``ptr``, remapping ``0xFF`` jump targets to 1-based local rows.

    Follows both forward jumps and backward jumps into shared sustain/loop tails so
    complex GoatTracker 2 tables are exported losslessly.
    """
    if ptr <= 0 or ptr > len(table):
        return []
    start = ptr - 1
    if is_speed_table:
        return [table[start].copy()]

    # Trace every reachable contiguous segment starting from `start`, preserving execution order
    # so `ptr` is always local row 1. If sequential execution falls through into an already-visited
    # row, emit an explicit synthetic (0xFF, remapped_target) jump so control flow stays identical.
    plan: list[tuple[str, int]] = []  # ("row", old_idx) | ("jump", target_old_1based) | ("stop", 0)
    old_1based_to_new: dict[int, int] = {}
    seen: set[int] = set()
    queue: list[int] = [start]
    while queue:
        cur = queue.pop(0)
        if cur in seen or not (0 <= cur < len(table)):
            continue
        while 0 <= cur < len(table):
            if cur in seen:
                # Sequential fallthrough into an already-emitted row: bridge with an explicit 0xFF jump.
                plan.append(("jump", cur + 1))
                break
            seen.add(cur)
            old_1based_to_new[cur + 1] = len(plan) + 1
            plan.append(("row", cur))
            entry = table[cur]
            if entry.left == 0xFF:
                if entry.right != 0:
                    target = entry.right - 1
                    if 0 <= target < len(table) and target not in seen:
                        queue.append(target)
                break
            cur += 1
        else:
            # Reached end of song table without 0xFF; prevent fallthrough if another segment follows.
            if any(0 <= q < len(table) and q not in seen for q in queue):
                plan.append(("stop", 0))

    out: list[GoatTableEntry] = []
    for kind, val in plan:
        if kind == "jump":
            out.append(GoatTableEntry(left=0xFF, right=old_1based_to_new.get(val, 0)))
        elif kind == "stop":
            out.append(GoatTableEntry(left=0xFF, right=0))
        else:
            entry = table[val]
            if entry.left == 0xFF and entry.right != 0:
                out.append(GoatTableEntry(left=0xFF, right=old_1based_to_new.get(entry.right, 0)))
            else:
                out.append(entry.copy())
    return out


def is_damaged_gti(data: bytes, filename: str = "") -> bool:
    del filename
    return data.startswith(_GTI_ALL_MAGICS)


def is_valid_gti(data: bytes, filename: str = "") -> bool:
    del filename
    if len(data) < 29 or not data.startswith(_GTI_ALL_MAGICS):
        return False
    try:
        parse_gti(data)
    except FormatError:
        return False
    return True


def _read_table_block(r: BinaryReader) -> list[GoatTableEntry]:
    length = r.read_u8()
    if length == 0:
        return []
    left = r.read_bytes(length)
    right = r.read_bytes(length)
    return [GoatTableEntry(left=left[i], right=right[i]) for i in range(length)]


def parse_gti(data: bytes) -> GoatInstrument:
    """Parse a standalone GoatTracker 2 ``.ins`` file (``GTI5``, ``GTI4``, ``GTI3``, ``GTI2``, or ``GTI!``)."""
    if len(data) < 4:
        raise TruncatedDataError("Truncated GoatTracker .ins header (expected at least 4 bytes).")
    magic = data[:4]
    if magic not in _GTI_ALL_MAGICS:
        raise FormatError(f"Invalid GoatTracker .ins signature {magic!r} (expected GTI5/GTI4/GTI3/GTI2/GTI!).")

    r = BinaryReader(data)
    r.read_bytes(4)

    if magic in (b"GTI5", b"GTI4", b"GTI3"):
        ad = r.read_u8()
        sr = r.read_u8()
        optr = [r.read_u8() for _ in range(4)]
        vib_delay = r.read_u8()
        gate_timer = r.read_u8()
        first_wave = r.read_u8()
        name = _decode_gt_name(r.read_bytes(MAX_GT_INSTR_NAME_LEN))

        tables = [_read_table_block(r) for _ in range(4)]

        # Convert GTI3/GTI4 legacy gate_timer/first_wave flags to canonical GTI5 layout
        if magic in (b"GTI3", b"GTI4"):
            if first_wave >= 0x80:
                gate_timer |= 0x80
                first_wave &= 0x7F
            if first_wave == 0:
                gate_timer |= 0x40
            if magic == b"GTI3":
                # Convert legacy GTI3 pulse table nybbles (swap high/low nibble on pulse set >= 0x80)
                converted_pulse: list[GoatTableEntry] = []
                for entry in tables[1]:
                    if entry.left >= 0x80 and entry.left != 0xFF:
                        new_right = ((entry.right & 0x0F) << 4) | ((entry.right >> 4) & 0x0F)
                        converted_pulse.append(GoatTableEntry(left=entry.left, right=new_right))
                    else:
                        converted_pulse.append(entry)
                tables[1] = converted_pulse

        wave_t = _relocate_table_entries(tables[0], optr[0] or 1)
        pulse_t = _relocate_table_entries(tables[1], optr[1] or 1)
        filter_t = _relocate_table_entries(tables[2], optr[2] or 1)
        speed_t = [e.copy() for e in tables[3]]

        return GoatInstrument(
            name=name,
            ad=ad,
            sr=sr,
            wave_ptr=1 if wave_t else 0,
            pulse_ptr=1 if pulse_t else 0,
            filter_ptr=1 if filter_t else 0,
            speed_ptr=1 if speed_t else 0,
            vib_delay=vib_delay,
            gate_timer=gate_timer,
            first_wave=first_wave,
            wave_table=wave_t,
            pulse_table=pulse_t,
            filter_table=filter_t,
            speed_table=speed_t,
        )

    if magic == b"GTI2":
        ad = r.read_u8()
        sr = r.read_u8()
        optr = [r.read_u8() for _ in range(3)]
        vib_delay = r.read_u8()
        vib_param = r.read_u8()
        gate_timer = r.read_u8()
        first_wave = r.read_u8()
        name = _decode_gt_name(r.read_bytes(MAX_GT_INSTR_NAME_LEN))

        if first_wave >= 0x80:
            gate_timer |= 0x80
            first_wave &= 0x7F
        if first_wave == 0:
            gate_timer |= 0x40

        tables = [_read_table_block(r) for _ in range(3)]
        wave_t = _relocate_table_entries(tables[0], optr[0] or 1)
        pulse_t = _relocate_table_entries(tables[1], optr[1] or 1)
        filter_t = _relocate_table_entries(tables[2], optr[2] or 1)
        speed_t = [GoatTableEntry(left=(vib_param >> 4) & 0x0F, right=(vib_param & 0x0F) << 4)] if vib_param else []

        return GoatInstrument(
            name=name,
            ad=ad,
            sr=sr,
            wave_ptr=1 if wave_t else 0,
            pulse_ptr=1 if pulse_t else 0,
            filter_ptr=1 if filter_t else 0,
            speed_ptr=1 if speed_t else 0,
            vib_delay=vib_delay,
            gate_timer=gate_timer,
            first_wave=first_wave,
            wave_table=wave_t,
            pulse_table=pulse_t,
            filter_table=filter_t,
            speed_table=speed_t,
        )

    # Legacy GoatTracker 1.xx ("GTI!")
    ad = r.read_u8()
    sr = r.read_u8()
    pulse = r.read_u8()
    pulse_add = r.read_u8()
    pulse_lo = r.read_u8()
    pulse_hi = r.read_u8()
    filter_type = r.read_u8()
    filter_val = r.read_u8()
    filter_add = r.read_u8()
    filter_lim = r.read_u8()
    vib_delay = r.read_u8()
    vib_param = r.read_u8()
    gate_timer = r.read_u8()
    first_wave = r.read_u8()
    name = _decode_gt_name(r.read_bytes(MAX_GT_INSTR_NAME_LEN))
    wave_t = _read_table_block(r)

    if first_wave >= 0x80:
        gate_timer |= 0x80
        first_wave &= 0x7F
    if first_wave == 0:
        gate_timer |= 0x40

    pulse_t = []
    if pulse:
        pulse_t.append(GoatTableEntry(left=0x80 | (pulse >> 4), right=(pulse & 0x0F) << 4))
        if pulse_add:
            pulse_t.append(GoatTableEntry(left=pulse_lo, right=pulse_add))
            pulse_t.append(GoatTableEntry(left=pulse_hi, right=(256 - pulse_add) & 0xFF))
            pulse_t.append(GoatTableEntry(left=0xFF, right=2))
        else:
            pulse_t.append(GoatTableEntry(left=0xFF, right=0))

    filter_t = []
    if filter_type:
        filter_t.append(GoatTableEntry(left=0x80 | (filter_type & 0x7F), right=filter_val))
        if filter_add:
            filter_t.append(GoatTableEntry(left=filter_lim, right=filter_add))
        filter_t.append(GoatTableEntry(left=0xFF, right=0))

    speed_t = [GoatTableEntry(left=(vib_param >> 4) & 0x0F, right=(vib_param & 0x0F) << 4)] if vib_param else []

    return GoatInstrument(
        name=name,
        ad=ad,
        sr=sr,
        wave_ptr=1 if wave_t else 0,
        pulse_ptr=1 if pulse_t else 0,
        filter_ptr=1 if filter_t else 0,
        speed_ptr=1 if speed_t else 0,
        vib_delay=vib_delay,
        gate_timer=gate_timer,
        first_wave=first_wave,
        wave_table=wave_t,
        pulse_table=pulse_t,
        filter_table=filter_t,
        speed_table=speed_t,
    )


def serialize_gti(inst: GoatInstrument) -> bytes:
    """Serialize a :class:`GoatInstrument` and its embedded table slices to canonical ``GTI5`` ``.ins`` bytes."""
    if not isinstance(inst, GoatInstrument):
        raise TypeError(f"Expected GoatInstrument, got {type(inst).__name__}.")
    tables = (inst.wave_table, inst.pulse_table, inst.filter_table, inst.speed_table)
    for tbl_name, tbl in zip(("wave_table", "pulse_table", "filter_table", "speed_table"), tables, strict=True):
        if not isinstance(tbl, (list, tuple)):
            raise FormatError(f"Expected list of GoatTableEntry for GoatInstrument.{tbl_name}, got {type(tbl).__name__}.")
        if len(tbl) > MAX_GT_TABLE_LEN:
            raise FormatError(f"GoatInstrument.{tbl_name} length {len(tbl)} exceeds maximum ({MAX_GT_TABLE_LEN}).")
        for i, entry in enumerate(tbl):
            if not isinstance(entry, GoatTableEntry):
                raise FormatError(
                    f"Expected GoatTableEntry at GoatInstrument.{tbl_name}[{i}], got {type(entry).__name__}."
                )

    w = BinaryWriter()
    w.write_bytes(GTI_MAGIC)
    w.write_u8(validate_format_int(inst.ad, min_value=0, max_value=255, name="GoatInstrument.ad"))
    w.write_u8(validate_format_int(inst.sr, min_value=0, max_value=255, name="GoatInstrument.sr"))
    # Pointers in GTI5 match the 1-based start of the embedded tables (1 if present, 0 if empty)
    w.write_u8(1 if inst.wave_table else 0)
    w.write_u8(1 if inst.pulse_table else 0)
    w.write_u8(1 if inst.filter_table else 0)
    w.write_u8(1 if inst.speed_table else 0)
    w.write_u8(validate_format_int(inst.vib_delay, min_value=0, max_value=255, name="GoatInstrument.vib_delay"))
    w.write_u8(validate_format_int(inst.gate_timer, min_value=0, max_value=255, name="GoatInstrument.gate_timer"))
    w.write_u8(validate_format_int(inst.first_wave, min_value=0, max_value=255, name="GoatInstrument.first_wave"))
    w.write_bytes(_encode_gt_name(inst.name))

    for tbl in tables:
        w.write_u8(len(tbl))
        if tbl:
            for entry in tbl:
                w.write_u8(validate_format_int(entry.left, min_value=0, max_value=255, name="GoatTableEntry.left"))
            for entry in tbl:
                w.write_u8(validate_format_int(entry.right, min_value=0, max_value=255, name="GoatTableEntry.right"))
    return w.to_bytes()


def probe_gti(path: str, data: bytes) -> InstrumentProbeResult:
    """Inspect a standalone GoatTracker 2 ``.ins`` payload without raising on corruption."""
    if not data.startswith(_GTI_ALL_MAGICS):
        return InstrumentProbeResult(
            path=path,
            detected_format="ins",
            supported=False,
            loader="GoatInstrument",
            warnings=(),
            errors=("Missing GoatTracker .ins signature ('GTI5', 'GTI4', 'GTI3', 'GTI2', or 'GTI!').",),
            metadata={},
        )
    try:
        inst = parse_gti(data)
    except FormatError as exc:
        return InstrumentProbeResult(
            path=path,
            detected_format="ins",
            supported=False,
            loader="GoatInstrument",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    return InstrumentProbeResult(
        path=path,
        detected_format="ins",
        supported=True,
        loader="GoatInstrument",
        warnings=(),
        errors=(),
        metadata={
            "magic": data[:4].decode("ascii"),
            "name": inst.name,
            "wave_rows": len(inst.wave_table),
            "pulse_rows": len(inst.pulse_table),
            "filter_rows": len(inst.filter_table),
            "speed_rows": len(inst.speed_table),
        },
    )
