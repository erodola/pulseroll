"""Vortex Tracker II (.vt2) plain-text codec, two-stage probe, and canonical serializer."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..._binary import DEFAULT_MAX_DECOMPRESSED_BYTES
from ..._validation import note_to_semitone, semitone_to_note, validate_bool, validate_int
from ...effects import Effect
from ...errors import FormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Subsong, Track
from .instruments import (
    MAX_VT2_ORNAMENT_LEN,
    MAX_VT2_SAMPLE_LEN,
    VT2Ornament,
    VT2Sample,
    VT2SampleLine,
    validate_vt2_ornament,
    validate_vt2_sample,
)

if TYPE_CHECKING:
    from .song import VT2Song

__all__ = [
    "DEFAULT_VT2_CHIP_FREQ",
    "DEFAULT_VT2_INT_FREQ",
    "VT2_NOTE_TABLE_NAMES",
    "is_damaged_vt2",
    "is_valid_vt2",
    "load_vt2_into",
    "probe_vt2",
    "serialize_vt2",
]

DEFAULT_VT2_CHIP_FREQ = 1_750_000
DEFAULT_VT2_INT_FREQ = 50_000  # 50.000 Hz in millihertz

VT2_NOTE_TABLE_NAMES: dict[int, str] = {
    0: "ProTracker 3.3 / 3.4",
    1: "Sound Tracker",
    2: "ASM / PSC",
    3: "Real / ProTracker 3.5+",
    4: "Natural",
}

_HEX_DIGITS = frozenset("0123456789ABCDEF")
_SAMPLE_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
_SAMPLE_CHAR_MAP = {ch: idx for idx, ch in enumerate(_SAMPLE_CHARS)}
_SAMPLE_CHAR_MAP["."] = 0

_SECTION_RE = re.compile(r"^\[(Ornament|Sample|Pattern)(\d+)\]$", re.IGNORECASE)
_NOTE_NAMES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_KNOWN_HEADER_KEYS = frozenset(
    {
        "VORTEXTRACKERII",
        "VERSION",
        "TITLE",
        "AUTHOR",
        "SHOWINFO",
        "NOTETABLE",
        "CHIPFREQ",
        "INTFREQ",
        "SPEED",
        "NOISE",
        "PLAYORDER",
        "COLORS",
    }
)

# Standard AY-3-8910 / ProTracker 3.5+ note period table (C-1..B-8) for 48-char EnvelopeAsNote decoding.
_PT3_BASE_PERIODS: tuple[int, ...] = (
    0x0EF8, 0x0E10, 0x0D60, 0x0C80, 0x0BD8, 0x0B28, 0x0A88, 0x09F0, 0x0960, 0x08E0, 0x0858, 0x07E0,
)


def _vt2_note_to_env_period(note_idx: int) -> int:
    octave = note_idx // 12
    tone = _PT3_BASE_PERIODS[note_idx % 12] >> octave
    return max(0, min(0xFFFF, round(tone / 16.0)))


def _decode_vt2_text(data: bytes) -> str:
    if b"\x00" in data:
        raise FormatError("Vortex Tracker II (.vt2) text module must not contain NUL bytes.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("cp1251")
        except UnicodeDecodeError:
            return data.decode("latin-1")


def _parse_play_order(raw: str) -> tuple[list[int], int]:
    cleaned = raw.strip()
    if not cleaned:
        raise FormatError("Empty PlayOrder in Vortex Tracker II module.")
    orders: list[int] = []
    loop_pos = 0
    for token in cleaned.split(","):
        tok = token.strip()
        if not tok:
            raise FormatError(f"Empty token in VT2 PlayOrder: {raw!r}.")
        is_loop = False
        if tok[0] in ("L", "l"):
            is_loop = True
            tok = tok[1:].strip()
        if not tok or not tok.isdigit():
            raise FormatError(f"Invalid pattern index {token!r} in VT2 PlayOrder.")
        pat_idx = int(tok)
        if pat_idx < 0 or pat_idx > 255:
            raise FormatError(f"VT2 PlayOrder pattern index {pat_idx} out of range 0..255.")
        if is_loop:
            loop_pos = len(orders)
        orders.append(pat_idx)
        if len(orders) > 256:
            raise FormatError("VT2 PlayOrder exceeds maximum length of 256 entries.")
    return orders, loop_pos


def _parse_header_preview(data: bytes) -> tuple[dict[str, object], bool, str | None]:
    """Parse the leading ``[Module]`` section for Stage-1/Stage-2 probing.

    Returns ``(metadata, has_vt2_signature, error_or_None)``.
    """
    metadata: dict[str, object] = {}
    if not data or b"\x00" in data[:8192]:
        return metadata, False, "Not a plain-text Vortex Tracker II (.vt2) module."
    try:
        text = _decode_vt2_text(data[:8192])
    except FormatError as exc:
        return metadata, False, str(exc)

    lines = text.splitlines()
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines) or lines[idx].strip().upper() != "[MODULE]":
        return metadata, False, "Missing leading '[Module]' header section."
    idx += 1

    has_vt2_key = False
    has_play_order = False
    has_subsequent_section = False

    while idx < len(lines):
        line = lines[idx].strip()
        idx += 1
        if not line:
            continue
        if line.startswith("["):
            upper_sec = line.upper()
            if (
                upper_sec.startswith("[ORNAMENT")
                or upper_sec.startswith("[SAMPLE")
                or upper_sec.startswith("[PATTERN")
            ):
                has_subsequent_section = True
            break
        if "=" not in line:
            return metadata, has_vt2_key, f"Malformed [Module] line (missing '='): {line!r}."
        key_raw, val_raw = line.split("=", 1)
        key = key_raw.strip().upper()
        val = val_raw.strip()
        if key == "VORTEXTRACKERII":
            if val not in ("0", "1"):
                return metadata, True, f"Invalid VortexTrackerII header flag {val!r}."
            has_vt2_key = True
            metadata["vortex_header"] = val != "0"
        elif key == "VERSION":
            if not val:
                return metadata, has_vt2_key, "Empty Version field in [Module]."
            metadata["version"] = val
        elif key == "TITLE":
            metadata["title"] = val
        elif key == "AUTHOR":
            metadata["author"] = val
        elif key == "NOTETABLE":
            if not val.isdigit() or not (0 <= int(val) <= 4):
                return metadata, has_vt2_key, f"Invalid VT2 NoteTable {val!r} (must be 0..4)."
            metadata["note_table"] = int(val)
        elif key == "CHIPFREQ":
            if not val.isdigit() or int(val) < 1:
                return metadata, has_vt2_key, f"Invalid VT2 ChipFreq {val!r}."
            metadata["chip_freq"] = int(val)
        elif key == "INTFREQ":
            if not val.isdigit() or int(val) < 1:
                return metadata, has_vt2_key, f"Invalid VT2 IntFreq {val!r}."
            metadata["int_freq"] = int(val)
        elif key == "SPEED":
            if not val.isdigit() or not (1 <= int(val) <= 255):
                return metadata, has_vt2_key, f"Invalid VT2 Speed {val!r} (must be 1..255)."
            metadata["speed"] = int(val)
        elif key == "PLAYORDER":
            try:
                orders, loop_pos = _parse_play_order(val)
            except FormatError as exc:
                return metadata, has_vt2_key, str(exc)
            has_play_order = True
            metadata["n_orders"] = len(orders)
            metadata["restart_order"] = loop_pos

    if not has_vt2_key:
        return metadata, False, "Missing 'VortexTrackerII=' key in [Module] section."
    if not has_play_order and not has_subsequent_section:
        return metadata, True, "Truncated VT2 header: missing PlayOrder and body sections."
    return metadata, True, None


def is_valid_vt2(data: bytes) -> bool:
    """Stage-1 header validation for Vortex Tracker II ``.vt2`` modules."""
    _meta, _sig, err = _parse_header_preview(data)
    return err is None


def is_damaged_vt2(data: bytes) -> bool:
    """Stage-2 damaged signature check for truncated/malformed ``.vt2`` modules."""
    _meta, has_sig, _err = _parse_header_preview(data)
    return has_sig


def probe_vt2(path: str, data: bytes) -> ProbeResult:
    """Lightweight probe for a Vortex Tracker II ``.vt2`` module."""
    warnings: list[str] = []
    errors: list[str] = []
    meta, _has_sig, err = _parse_header_preview(data)
    if err is not None:
        errors.append(err)
        return ProbeResult(path, "vt2", False, "VT2Song", tuple(warnings), tuple(errors), meta)

    # Best-effort TurboSound check if full file is in memory
    if b"\x00" not in data:
        lower = data.lower()
        mod_count = lower.count(b"\n[module]") + (1 if lower.lstrip().startswith(b"[module]") else 0)
        if mod_count >= 2:
            meta["is_turbosound"] = True
            meta["n_channels"] = 6
        else:
            meta["is_turbosound"] = False
            meta["n_channels"] = 3

    return ProbeResult(path, "vt2", True, "VT2Song", tuple(warnings), tuple(errors), meta)


def _parse_hex_dots(token: str, *, max_val: int, is_sample: bool = False) -> int:
    val = 0
    for ch in token.upper():
        if ch == ".":
            digit = 0
        elif "0" <= ch <= "9":
            digit = ord(ch) - ord("0")
        elif "A" <= ch <= ("V" if is_sample else "F"):
            digit = ord(ch) - ord("A") + 10
        else:
            raise FormatError(f"Invalid VT2 pattern token {token!r}.")
        val = val * 16 + digit
    if val > max_val:
        raise FormatError(f"VT2 pattern field {token!r} ({val}) exceeds maximum {max_val}.")
    return val


def _parse_dec_dots(token: str, *, max_val: int) -> int:
    val = 0
    for ch in token:
        if ch == ".":
            digit = 0
        elif "0" <= ch <= "9":
            digit = ord(ch) - ord("0")
        else:
            raise FormatError(f"Invalid VT2 decimal token {token!r}.")
        val = val * 10 + digit
    if val > max_val:
        raise FormatError(f"VT2 decimal field {token!r} ({val}) exceeds maximum {max_val}.")
    return val


def _parse_vt2_note_index(token: str) -> int:
    """Parse VT2 3-char note into ``-1`` (empty), ``-2`` (rest/off), or ``0..95`` (C-1..B-8)."""
    up = token.upper()
    if up == "---":
        return -1
    if up == "R--":
        return -2
    if len(up) != 3:
        raise FormatError(f"Invalid VT2 note token {token!r}.")
    base = _NOTE_NAMES.get(up[0])
    if base is None:
        raise FormatError(f"Invalid VT2 note letter in {token!r}.")
    if up[1] == "#":
        sharp = 1
    elif up[1] == "-":
        sharp = 0
    else:
        raise FormatError(f"Invalid VT2 note accidental in {token!r}.")
    if not ("1" <= up[2] <= "8"):
        raise FormatError(f"Invalid VT2 note octave in {token!r} (must be 1..8).")
    idx = (ord(up[2]) - ord("1")) * 12 + base + sharp
    if idx < 0 or idx > 95:
        raise FormatError(f"VT2 note {token!r} out of range C-1..B-8.")
    return idx


def _parse_vt2_note_str(token: str) -> str:
    idx = _parse_vt2_note_index(token)
    if idx == -1:
        return ""
    if idx == -2:
        return "off"
    return semitone_to_note(idx + 12)  # VT2 C-1 (0) -> pulseroll C-1 (semitone 12)


def _format_vt2_note(note: str) -> str:
    if not note:
        return "---"
    if note == "off":
        return "R--"
    semitone = note_to_semitone(note)
    if semitone < 12 or semitone > 107:
        raise FormatError(f"VT2 note {note!r} out of valid range C-1..B-8.")
    return semitone_to_note(semitone)


def _parse_ornament_line(index: int, line: str) -> VT2Ornament:
    cleaned = line.strip()
    if not cleaned:
        raise FormatError(f"Empty [Ornament{index}] definition.")
    values: list[int] = []
    loop = 0
    for token in cleaned.split(","):
        tok = token.strip()
        if not tok:
            raise FormatError(f"Empty token in [Ornament{index}]: {line!r}.")
        is_loop = False
        if tok[0] in ("L", "l"):
            is_loop = True
            tok = tok[1:].strip()
        try:
            val = int(tok, 10)
        except ValueError as exc:
            raise FormatError(f"Invalid integer {token!r} in [Ornament{index}].") from exc
        if val < -96 or val > 96:
            raise FormatError(f"Ornament {index} offset {val} out of range -96..96.")
        if is_loop:
            loop = len(values)
        values.append(val)
        if len(values) > MAX_VT2_ORNAMENT_LEN:
            raise FormatError(f"[Ornament{index}] exceeds maximum length of {MAX_VT2_ORNAMENT_LEN}.")
    return VT2Ornament(index=index, values=values, loop=loop)


def _parse_sample_line(raw: str, *, dec_noise: bool) -> tuple[VT2SampleLine, bool]:
    """Parse one line inside ``[SampleN]`` returning ``(VT2SampleLine, is_loop)``."""
    s = raw.strip()
    if not s:
        raise FormatError("Empty sample line in VT2 sample section.")
    pos = 0
    n = len(s)

    def _read_flag(chars: str, upper_on: str) -> bool:
        nonlocal pos
        while pos < n and s[pos] not in chars:
            pos += 1
        if pos >= n:
            raise FormatError(f"Truncated VT2 sample line flags: {raw!r}.")
        val = s[pos] == upper_on
        pos += 1
        return val

    def _read_signed_num(*, decimal: bool = False) -> int:
        nonlocal pos
        while pos < n and s[pos] not in "+-0123456789ABCDEFabcdef":
            pos += 1
        if pos >= n:
            raise FormatError(f"Missing numeric field in VT2 sample line: {raw!r}.")
        sign = 1
        if s[pos] in "+-":
            if s[pos] == "-":
                sign = -1
            pos += 1
        start = pos
        while pos < n and s[pos] in ("0123456789" if decimal else "0123456789ABCDEFabcdef"):
            pos += 1
        if pos == start:
            raise FormatError(f"Invalid numeric field in VT2 sample line: {raw!r}.")
        return sign * int(s[start:pos], 10 if decimal else 16)

    def _read_char(allowed: str) -> str:
        nonlocal pos
        while pos < n and s[pos] not in allowed:
            pos += 1
        if pos >= n:
            raise FormatError(f"Missing token ({allowed!r}) in VT2 sample line: {raw!r}.")
        ch = s[pos]
        pos += 1
        return ch

    tone = _read_flag("tT.", "T")
    noise = _read_flag("nN.", "N")
    envelope = _read_flag("eE.", "E")
    tone_shift = _read_signed_num(decimal=False)
    if tone_shift < -4095 or tone_shift > 4095:
        raise FormatError(f"VT2 sample tone shift {tone_shift} out of range -4095..4095.")
    tone_accum = _read_char("_^") == "^"

    raw_ne = _read_signed_num(decimal=dec_noise)
    ne_5bit = raw_ne & 0x1F
    if ne_5bit & 0x10:
        ne_5bit -= 32
    ne_accum = _read_char("_^") == "^"

    vol_raw = _read_signed_num(decimal=False)
    volume = vol_raw & 0x0F
    slide_ch = _read_char("_+-")
    vol_slide = 1 if slide_ch == "+" else (-1 if slide_ch == "-" else 0)

    rest = s[pos:].strip().upper()
    is_loop = rest.startswith("L")

    return (
        VT2SampleLine(
            tone=tone,
            noise=noise,
            envelope=envelope,
            tone_shift=tone_shift,
            tone_accum=tone_accum,
            noise_or_env_shift=ne_5bit,
            noise_or_env_accum=ne_accum,
            volume=volume,
            volume_slide=vol_slide,
        ),
        is_loop,
    )


def _parse_pattern_row(
    line: str,
    *,
    dec_noise: bool,
) -> tuple[int, int, tuple[Cell, Cell, Cell], tuple[tuple[int, int], tuple[int, int], tuple[int, int]]]:
    s = line.rstrip("\r\n")
    if len(s) == 48:
        env_note = _parse_vt2_note_index(s[0:3])
        if env_note < 0:
            raise FormatError(f"Invalid 48-char VT2 envelope-as-note prefix in {line!r}.")
        env_period = _vt2_note_to_env_period(env_note)
        s = " " + s
    elif len(s) == 49:
        env_period = _parse_hex_dots(s[0:4], max_val=0xFFFF)
    else:
        raise FormatError(f"Invalid VT2 pattern row length {len(s)} (expected 48 or 49): {line!r}.")

    noise_tok = s[5:7]
    noise_period = (
        _parse_dec_dots(noise_tok, max_val=31)
        if dec_noise
        else _parse_hex_dots(noise_tok, max_val=31)
    )

    cells: list[Cell] = []
    env_orns: list[tuple[int, int]] = []
    for ch in range(3):
        base = 8 + ch * 14
        note_str = _parse_vt2_note_str(s[base : base + 3])
        smp_raw = _parse_hex_dots(s[base + 4 : base + 5], max_val=31, is_sample=True)
        env_type = _parse_hex_dots(s[base + 5 : base + 6], max_val=15)
        orn_val = _parse_hex_dots(s[base + 6 : base + 7], max_val=15)
        vol_raw = _parse_hex_dots(s[base + 7 : base + 8], max_val=15)

        cmd_num = _parse_hex_dots(s[base + 9 : base + 10], max_val=15)
        cmd_delay = _parse_hex_dots(s[base + 10 : base + 11], max_val=15)
        cmd_param = _parse_hex_dots(s[base + 11 : base + 13], max_val=255)

        ins_val: int | None = None if smp_raw == 0 else (smp_raw - 1)
        vol_val: int | None = None if vol_raw == 0 else vol_raw
        effects: tuple[Effect | None, ...] = ()
        if cmd_num != 0 or cmd_delay != 0 or cmd_param != 0:
            effects = (Effect(f"{cmd_num:X}{cmd_delay:X}", cmd_param),)

        cells.append(Cell(note=note_str, instrument=ins_val, volume=vol_val, effects=effects))
        env_orns.append((env_type, orn_val))

    return (
        env_period,
        noise_period,
        (cells[0], cells[1], cells[2]),
        (env_orns[0], env_orns[1], env_orns[2]),
    )


def _split_vt2_modules(text: str) -> list[list[str]]:
    """Split a ``.vt2`` text document into 1 (standard) or 2 (TurboSound) module line lists."""
    modules: list[list[str]] = []
    current: list[str] | None = None
    in_info = False

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        upper = stripped.upper()
        if in_info:
            assert current is not None
            current.append(raw_line)
            if upper == "[/INFO]":
                in_info = False
            continue
        if upper == "[INFO]":
            if current is None:
                raise FormatError("Unexpected [Info] section before [Module].")
            current.append(raw_line)
            in_info = True
            continue
        if upper == "[MODULE]":
            if current is not None:
                modules.append(current)
            current = [raw_line]
            continue
        if current is None:
            if stripped:
                raise FormatError(f"Expected '[Module]' header, found {stripped!r}.")
            continue
        current.append(raw_line)

    if current is not None:
        modules.append(current)
    if not modules:
        raise FormatError("Missing '[Module]' header in Vortex Tracker II (.vt2) file.")
    if len(modules) > 2:
        raise FormatError(f"Vortex Tracker II supports at most 2 chips (TurboSound), got {len(modules)} [Module] blocks.")
    return modules


def _load_single_vt2_module(song: VT2Song, lines: list[str]) -> None:
    vortex_header = True
    version = "3.7"
    title = ""
    author = ""
    show_info = False
    note_table = 1
    chip_freq = DEFAULT_VT2_CHIP_FREQ
    int_freq = DEFAULT_VT2_INT_FREQ
    speed = 3
    dec_noise = False
    play_order: list[int] | None = None
    restart_order = 0
    order_colors: list[int] = []
    extra_metadata: dict[str, str] = {}
    info_text = ""

    ornaments_by_idx: dict[int, VT2Ornament] = {}
    samples_by_idx: dict[int, VT2Sample] = {}
    tracks: list[dict[int, Track]] = [{}, {}, {}]
    pattern_env_noise: dict[int, dict[int, tuple[int, int]]] = {}
    cell_env_orn: dict[tuple[int, int, int], tuple[int, int]] = {}
    pattern_lengths: dict[int, int] = {}

    idx = 0
    n_lines = len(lines)
    if idx >= n_lines or lines[idx].strip().upper() != "[MODULE]":
        raise FormatError("Missing '[Module]' header.")
    idx += 1

    # 1. Parse [Module] key=value pairs
    has_vt2_flag = False
    while idx < n_lines:
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped:
            idx += 1
            continue
        if stripped.startswith("["):
            break
        idx += 1
        if "=" not in stripped:
            raise FormatError(f"Malformed [Module] header line: {stripped!r}.")
        key_raw, val_raw = stripped.split("=", 1)
        key = key_raw.strip()
        key_up = key.upper()
        val = val_raw.strip()

        if key_up == "VORTEXTRACKERII":
            if val not in ("0", "1"):
                raise FormatError(f"Invalid VortexTrackerII flag {val!r}.")
            vortex_header = val != "0"
            has_vt2_flag = True
        elif key_up == "VERSION":
            if not val:
                raise FormatError("Empty Version field in [Module].")
            version = val
        elif key_up == "TITLE":
            title = val_raw.lstrip()
        elif key_up == "AUTHOR":
            author = val_raw.lstrip()
        elif key_up == "SHOWINFO":
            show_info = val == "1"
        elif key_up == "NOTETABLE":
            if not val.isdigit() or not (0 <= int(val) <= 4):
                raise FormatError(f"Invalid VT2 NoteTable {val!r} (must be 0..4).")
            note_table = int(val)
        elif key_up == "CHIPFREQ":
            if not val.isdigit() or int(val) < 1:
                raise FormatError(f"Invalid VT2 ChipFreq {val!r}.")
            chip_freq = int(val)
        elif key_up == "INTFREQ":
            if not val.isdigit() or int(val) < 1:
                raise FormatError(f"Invalid VT2 IntFreq {val!r}.")
            int_freq = int(val)
        elif key_up == "SPEED":
            if not val.isdigit() or not (1 <= int(val) <= 255):
                raise FormatError(f"Invalid VT2 Speed {val!r} (must be 1..255).")
            speed = int(val)
        elif key_up == "NOISE":
            if val.upper() == "DEC":
                dec_noise = True
        elif key_up == "PLAYORDER":
            play_order, restart_order = _parse_play_order(val)
        elif key_up == "COLORS":
            if val:
                order_colors = []
                for tok in val.split(","):
                    t = tok.strip()
                    if not t:
                        continue
                    try:
                        order_colors.append(int(t))
                    except ValueError as exc:
                        raise FormatError(f"Invalid color value {t!r} in VT2 Colors.") from exc
        else:
            extra_metadata[key] = val_raw

    if not has_vt2_flag:
        raise FormatError("Missing 'VortexTrackerII=' key in [Module] section.")

    # 2. Parse remaining sections ([OrnamentN], [SampleN], [PatternN], [Info]...[/Info])
    while idx < n_lines:
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue
        upper = stripped.upper()
        if upper == "[INFO]":
            idx += 1
            info_lines: list[str] = []
            found_close = False
            while idx < n_lines:
                if lines[idx].strip().upper() == "[/INFO]":
                    found_close = True
                    idx += 1
                    break
                info_lines.append(lines[idx])
                idx += 1
            if not found_close:
                raise FormatError("Unterminated [Info] block in Vortex Tracker II module.")
            info_text = "\n".join(info_lines)
            continue

        m = _SECTION_RE.match(stripped)
        if m is None:
            raise FormatError(f"Unexpected section or line in VT2 module: {stripped!r}.")
        kind = m.group(1).upper()
        sec_num = int(m.group(2))
        idx += 1

        if kind == "ORNAMENT":
            if not (1 <= sec_num <= 15):
                raise FormatError(f"VT2 ornament index {sec_num} out of range 1..15.")
            while idx < n_lines and not lines[idx].strip():
                idx += 1
            if idx >= n_lines or lines[idx].strip().startswith("["):
                raise FormatError(f"Missing body for [Ornament{sec_num}].")
            ornaments_by_idx[sec_num] = _parse_ornament_line(sec_num, lines[idx])
            idx += 1
        elif kind == "SAMPLE":
            if not (1 <= sec_num <= 31):
                raise FormatError(f"VT2 sample index {sec_num} out of range 1..31.")
            smp_lines: list[VT2SampleLine] = []
            smp_loop = 0
            while idx < n_lines:
                raw_s = lines[idx]
                s_strip = raw_s.strip()
                if not s_strip:
                    idx += 1
                    continue
                if s_strip.startswith("["):
                    break
                if len(smp_lines) >= MAX_VT2_SAMPLE_LEN:
                    raise FormatError(f"[Sample{sec_num}] exceeds maximum {MAX_VT2_SAMPLE_LEN} lines.")
                parsed_line, is_loop = _parse_sample_line(raw_s, dec_noise=dec_noise)
                if is_loop:
                    smp_loop = len(smp_lines)
                smp_lines.append(parsed_line)
                idx += 1
            if not smp_lines:
                raise FormatError(f"Empty [Sample{sec_num}] section.")
            samples_by_idx[sec_num] = VT2Sample(index=sec_num, lines=smp_lines, loop=smp_loop)
        elif kind == "PATTERN":
            if not (0 <= sec_num <= 255):
                raise FormatError(f"VT2 pattern index {sec_num} out of range 0..255.")
            ch_cells: list[dict[int, Cell]] = [{}, {}, {}]
            env_noise_rows: dict[int, tuple[int, int]] = {}
            row_idx = 0
            while idx < n_lines:
                raw_p = lines[idx]
                p_strip = raw_p.strip()
                if not p_strip:
                    idx += 1
                    continue
                if p_strip.startswith("["):
                    break
                if row_idx >= 256:
                    raise FormatError(f"[Pattern{sec_num}] exceeds maximum 256 rows.")
                env_p, noise_p, row_cells, row_env_orns = _parse_pattern_row(raw_p, dec_noise=dec_noise)
                if env_p != 0 or noise_p != 0:
                    env_noise_rows[row_idx] = (env_p, noise_p)
                for ch in range(3):
                    if not row_cells[ch].is_empty():
                        ch_cells[ch][row_idx] = row_cells[ch]
                    if row_env_orns[ch] != (0, 0):
                        cell_env_orn[(sec_num, row_idx, ch)] = row_env_orns[ch]
                row_idx += 1
                idx += 1
            if row_idx == 0:
                raise FormatError(f"Empty [Pattern{sec_num}] section.")
            pattern_lengths[sec_num] = row_idx
            for ch in range(3):
                tracks[ch][sec_num] = Track._from_cells(row_idx, ch_cells[ch])
            if env_noise_rows:
                pattern_env_noise[sec_num] = env_noise_rows

    if play_order is None:
        if pattern_lengths:
            play_order = [min(pattern_lengths)]
        else:
            raise FormatError("Missing PlayOrder and patterns in Vortex Tracker II module.")

    if restart_order >= len(play_order):
        restart_order = 0

    default_rows = pattern_lengths.get(play_order[0], next(iter(pattern_lengths.values()), 64))
    orders = OrderMatrix(3, [[pat, pat, pat] for pat in play_order], max_track_idx=255)
    tick_hz = int_freq / 1000.0

    sub = Subsong(
        3,
        n_rows=default_rows,
        orders=orders,
        tracks=tracks,
        shared_track_pool=False,
        effect_columns=[1, 1, 1],
        tick_hz=tick_hz,
        speeds=[speed],
        highlight_a=4,
        highlight_b=16,
        channel_names=["A", "B", "C"],
        supports_transposes=False,
        restart_order=restart_order,
        max_track_idx=255,
    )

    song.title = title
    song.author = author
    song.system = "AY-3-8910 / YM2149"
    song.tracker = "Vortex Tracker II"
    song.vortex_header = vortex_header
    song.version = version
    song.show_info = show_info
    song.info = info_text
    song.note_table = note_table
    song.chip_freq = chip_freq
    song._int_freq = int_freq
    song._speed = speed
    song.order_colors = order_colors
    song.extra_metadata = extra_metadata
    song.ornaments = [ornaments_by_idx[k] for k in sorted(ornaments_by_idx)]
    song.instruments = [samples_by_idx[k] for k in sorted(samples_by_idx)]
    song.pattern_env_noise = pattern_env_noise
    song.cell_env_orn = cell_env_orn
    song.subsongs = [sub]
    song.current_subsong = 0
    song.load_warnings = []


def load_vt2_into(song: VT2Song, data: bytes) -> None:
    """Decode a single-chip or TurboSound Vortex Tracker II ``.vt2`` payload into ``song``."""
    if len(data) > DEFAULT_MAX_DECOMPRESSED_BYTES:
        raise FormatError(
            f"VT2 payload size {len(data)} exceeds maximum allowed {DEFAULT_MAX_DECOMPRESSED_BYTES} bytes."
        )
    text = _decode_vt2_text(data)
    modules = _split_vt2_modules(text)
    _load_single_vt2_module(song, modules[0])
    if len(modules) == 2:
        from .song import VT2Song

        chip2 = VT2Song()
        _load_single_vt2_module(chip2, modules[1])
        song.second_chip = chip2
        song.system = "TurboSound (2x AY-3-8910 / YM2149)"
    else:
        song.second_chip = None


def _fmt_hex4(val: int) -> str:
    if val == 0:
        return "...."
    if val < 0x10:
        return f"...{val:X}"
    if val < 0x100:
        return f"..{val:02X}"
    if val < 0x1000:
        return f".{val:03X}"
    return f"{val:04X}"


def _fmt_hex2(val: int) -> str:
    if val == 0:
        return ".."
    if val < 0x10:
        return f".{val:X}"
    return f"{val:02X}"


def _fmt_hex1(val: int) -> str:
    return "." if val == 0 else f"{val:X}"


def _fmt_sample_char(ins: int | None) -> str:
    if ins is None:
        return "."
    return _SAMPLE_CHARS[ins + 1]


def _fmt_sample_line(line: VT2SampleLine, *, is_loop: bool) -> str:
    flags = ("T" if line.tone else ".") + ("N" if line.noise else ".") + ("E" if line.envelope else ".")
    t_sign = "+" if line.tone_shift >= 0 else "-"
    t_hex = f"{abs(line.tone_shift):03X}"
    t_acc = "^" if line.tone_accum else "_"
    ne_sign = "+" if line.noise_or_env_shift >= 0 else "-"
    ne_hex = f"{abs(line.noise_or_env_shift):02X}"
    ne_acc = "^" if line.noise_or_env_accum else "_"
    vol_s = f"{line.volume:X}"
    slide_s = "+" if line.volume_slide > 0 else ("-" if line.volume_slide < 0 else "_")
    loop_s = " L" if is_loop else ""
    return f"{flags} {t_sign}{t_hex}{t_acc} {ne_sign}{ne_hex}{ne_acc} {vol_s}{slide_s}{loop_s}"


def _validate_single_line_str(text: object, name: str) -> str:
    if not isinstance(text, str):
        raise FormatError(f"Expected str for {name}, got {type(text).__name__}.")
    if "\r" in text or "\n" in text or "\x00" in text:
        raise FormatError(f"VT2 header field {name!r} must not contain newlines or NUL bytes.")
    return text


def _serialize_single_vt2_module(song: VT2Song, *, is_second_chip: bool) -> str:
    if not isinstance(song.subsongs, list) or len(song.subsongs) != 1 or not isinstance(song.subsongs[0], Subsong):
        raise FormatError("Vortex Tracker II (.vt2) requires exactly 1 Subsong in song.subsongs.")
    sub = song.subsongs[0]
    if (
        sub.n_channels != 3
        or len(sub.tracks) != 3
        or len(sub.effect_columns) != 3
        or sub.orders.n_channels != 3
    ):
        raise FormatError(f"Vortex Tracker II chip module requires exactly 3 channels (A, B, C), got {sub.n_channels}.")

    try:
        vortex_header = validate_bool(song.vortex_header, name="vortex_header")
        show_info = validate_bool(song.show_info, name="show_info")
        note_table = validate_int(song.note_table, min_value=0, max_value=4, name="note_table")
        chip_freq = validate_int(song.chip_freq, min_value=1, max_value=100_000_000, name="chip_freq")
        int_freq = validate_int(song.int_freq, min_value=100, max_value=10_000_000, name="int_freq")
        speed = validate_int(song.speed, min_value=1, max_value=255, name="speed")
        default_n_rows = validate_int(sub.n_rows, min_value=1, max_value=256, name="n_rows")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    version = _validate_single_line_str(song.version, "version")
    if not version:
        raise FormatError("VT2 version must be non-empty.")
    title = _validate_single_line_str(song.title, "title")
    author = _validate_single_line_str(song.author, "author")
    if not isinstance(song.info, str) or "\x00" in song.info:
        raise FormatError("VT2 info must be a str without NUL bytes.")
    if "[/info]" in song.info.lower():
        raise FormatError("VT2 info must not contain '[/Info]'.")

    orders_len = len(sub.orders)
    if not (1 <= orders_len <= 256):
        raise FormatError(f"VT2 PlayOrder length must be 1..256, got {orders_len}.")
    try:
        restart_order = validate_int(sub.restart_order, min_value=0, max_value=orders_len - 1, name="restart_order")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    play_order: list[int] = []
    for ord_idx in range(orders_len):
        p0 = sub.orders.get(ord_idx, 0)
        p1 = sub.orders.get(ord_idx, 1)
        p2 = sub.orders.get(ord_idx, 2)
        if not (p0 == p1 == p2):
            raise FormatError(
                f"VT2 order {ord_idx} must reference the same pattern across all 3 channels, got ({p0}, {p1}, {p2})."
            )
        if not (0 <= p0 <= 255):
            raise FormatError(f"VT2 pattern index {p0} at order {ord_idx} out of range 0..255.")
        play_order.append(p0)

    if not isinstance(song.order_colors, list):
        raise FormatError(f"Expected list for order_colors, got {type(song.order_colors).__name__}.")
    validated_colors: list[int] = []
    for c_idx, c_val in enumerate(song.order_colors):
        try:
            validated_colors.append(validate_int(c_val, min_value=0, max_value=255, name=f"order_colors[{c_idx}]"))
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc

    if not isinstance(song.extra_metadata, dict):
        raise FormatError(f"Expected dict for extra_metadata, got {type(song.extra_metadata).__name__}.")
    for k, v in song.extra_metadata.items():
        k_s = _validate_single_line_str(k, "extra_metadata key")
        if not k_s or "=" in k_s or k_s.upper() in _KNOWN_HEADER_KEYS:
            raise FormatError(f"Invalid VT2 extra_metadata key {k!r}.")
        _validate_single_line_str(v, f"extra_metadata[{k!r}]")

    if not isinstance(song.ornaments, list):
        raise FormatError(f"Expected list for ornaments, got {type(song.ornaments).__name__}.")
    orn_seen: set[int] = set()
    orn_list: list[VT2Ornament] = []
    for orn in song.ornaments:
        try:
            validate_vt2_ornament(orn)
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if orn.index in orn_seen:
            raise FormatError(f"Duplicate VT2 ornament index {orn.index}.")
        orn_seen.add(orn.index)
        orn_list.append(orn)
    orn_list.sort(key=lambda o: o.index)

    if not isinstance(song.instruments, list):
        raise FormatError(f"Expected list for instruments, got {type(song.instruments).__name__}.")
    smp_seen: set[int] = set()
    smp_list: list[VT2Sample] = []
    for smp in song.instruments:
        try:
            validate_vt2_sample(smp)
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if smp.index in smp_seen:
            raise FormatError(f"Duplicate VT2 sample index {smp.index}.")
        smp_seen.add(smp.index)
        smp_list.append(smp)
    smp_list.sort(key=lambda s: s.index)

    if not isinstance(song.pattern_env_noise, dict):
        raise FormatError("Expected dict for pattern_env_noise.")
    if not isinstance(song.cell_env_orn, dict):
        raise FormatError("Expected dict for cell_env_orn.")

    # Gather all pattern indices referenced by tracks or orders
    pat_indices: set[int] = set(play_order)
    for ch in range(3):
        for pat_idx in sub.tracks[ch]:
            try:
                pi = validate_int(pat_idx, min_value=0, max_value=255, name="pattern index")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            pat_indices.add(pi)
    for pat_idx in song.pattern_env_noise:
        try:
            pi = validate_int(pat_idx, min_value=0, max_value=255, name="pattern_env_noise key")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        pat_indices.add(pi)

    out: list[str] = ["[Module]"]
    out.append(f"VortexTrackerII={'1' if vortex_header else '0'}")
    out.append(f"Version={version}")
    out.append(f"Title={title}")
    out.append(f"Author={author}")
    if show_info and not is_second_chip:
        out.append("ShowInfo=1")
    out.append(f"NoteTable={note_table}")
    out.append(f"ChipFreq={chip_freq}")
    out.append(f"IntFreq={int_freq}")
    out.append(f"Speed={speed}")
    out.append("Noise=HEX")
    po_tokens = [f"L{p}" if i == restart_order else str(p) for i, p in enumerate(play_order)]
    out.append("PlayOrder=" + ",".join(po_tokens))
    if validated_colors:
        out.append("Colors=" + ",".join(str(c) for c in validated_colors))
    for k, v in song.extra_metadata.items():
        out.append(f"{k}={v}")
    out.append("")
    out.append("")

    # Ornaments
    for orn in orn_list:
        out.append(f"[Ornament{orn.index}]")
        o_tokens = [f"L{v}" if i == orn.loop else str(v) for i, v in enumerate(orn.values)]
        out.append(",".join(o_tokens))
        out.append("")

    # Samples (AY synth instruments)
    for smp in smp_list:
        out.append(f"[Sample{smp.index}]")
        for line_idx, line in enumerate(smp.lines):
            out.append(_fmt_sample_line(line, is_loop=(line_idx == smp.loop)))
        out.append("")

    # Patterns
    for pat_idx in sorted(pat_indices):
        pat_tracks = [sub.tracks[ch].get(pat_idx) for ch in range(3)]
        lengths = {tr.n_rows for tr in pat_tracks if tr is not None}
        if len(lengths) > 1:
            raise FormatError(f"VT2 pattern {pat_idx} has mismatched channel track lengths: {sorted(lengths)}.")
        pat_len = next(iter(lengths)) if lengths else default_n_rows
        if not (1 <= pat_len <= 256):
            raise FormatError(f"VT2 pattern {pat_idx} length {pat_len} out of range 1..256.")

        env_noise_map = song.pattern_env_noise.get(pat_idx, {})
        if not isinstance(env_noise_map, dict):
            raise FormatError(f"Expected dict for pattern_env_noise[{pat_idx}].")

        out.append(f"[Pattern{pat_idx}]")
        for row_idx in range(pat_len):
            en_pair = env_noise_map.get(row_idx, (0, 0))
            if not isinstance(en_pair, tuple) or len(en_pair) != 2:
                raise FormatError(f"Invalid pattern_env_noise entry at ({pat_idx}, {row_idx}): {en_pair!r}.")
            try:
                env_p = validate_int(en_pair[0], min_value=0, max_value=0xFFFF, name="envelope_period")
                noise_p = validate_int(en_pair[1], min_value=0, max_value=31, name="noise_period")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc

            parts = [_fmt_hex4(env_p), _fmt_hex2(noise_p)]
            for ch in range(3):
                tr = pat_tracks[ch]
                cell = tr.peek_cell(row_idx) if tr is not None else Cell()
                note_s = _format_vt2_note(cell.note)
                if cell.instrument is not None:
                    try:
                        ins_idx = validate_int(cell.instrument, min_value=0, max_value=30, name="instrument")
                    except (TypeError, ValueError) as exc:
                        raise FormatError(str(exc)) from exc
                else:
                    ins_idx = None
                if cell.volume is not None:
                    try:
                        vol_val = validate_int(cell.volume, min_value=1, max_value=15, name="volume")
                    except (TypeError, ValueError) as exc:
                        raise FormatError(str(exc)) from exc
                else:
                    vol_val = 0

                eo_pair = song.cell_env_orn.get((pat_idx, row_idx, ch), (0, 0))
                if not isinstance(eo_pair, tuple) or len(eo_pair) != 2:
                    raise FormatError(f"Invalid cell_env_orn entry at ({pat_idx}, {row_idx}, {ch}): {eo_pair!r}.")
                try:
                    env_t = validate_int(eo_pair[0], min_value=0, max_value=15, name="envelope_type")
                    orn_v = validate_int(eo_pair[1], min_value=0, max_value=15, name="ornament")
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc

                if not isinstance(cell.effects, (tuple, list)):
                    raise FormatError(f"Expected tuple or list for cell.effects at ({pat_idx}, {row_idx}, {ch}).")
                fx_s = "...."
                if len(cell.effects) > 1:
                    for extra in cell.effects[1:]:
                        if extra is not None:
                            raise FormatError(
                                f"VT2 supports only 1 effect column per channel at ({pat_idx}, {row_idx}, {ch})."
                            )
                if cell.effects and cell.effects[0] is not None:
                    fx = cell.effects[0]
                    if not isinstance(fx, Effect):
                        raise FormatError(f"Expected Effect at ({pat_idx}, {row_idx}, {ch}), got {type(fx).__name__}.")
                    if len(fx.code) != 2 or not all(c in _HEX_DIGITS for c in fx.code):
                        raise FormatError(f"Invalid VT2 effect code {fx.code!r} at ({pat_idx}, {row_idx}, {ch}).")
                    if fx.param is None:
                        raise FormatError(f"VT2 effect {fx!r} requires a parameter byte.")
                    c_num = int(fx.code[0], 16)
                    c_del = int(fx.code[1], 16)
                    try:
                        c_par = validate_int(fx.param, min_value=0, max_value=255, name="effect.param")
                    except (TypeError, ValueError) as exc:
                        raise FormatError(str(exc)) from exc
                    fx_s = _fmt_hex1(c_num) + _fmt_hex1(c_del) + _fmt_hex2(c_par)

                seov = _fmt_sample_char(ins_idx) + _fmt_hex1(env_t) + _fmt_hex1(orn_v) + _fmt_hex1(vol_val)
                parts.append(f"{note_s} {seov} {fx_s}")
            out.append("|".join(parts))
        out.append("")

    if song.info and not is_second_chip:
        out.append("[Info]")
        out.append(song.info)
        out.append("[/Info]")
        out.append("")

    return "\r\n".join(out) + "\r\n"


def serialize_vt2(song: VT2Song) -> bytes:
    """Serialize ``song`` (and optional TurboSound ``second_chip``) to UTF-8 ``.vt2`` bytes."""
    text = _serialize_single_vt2_module(song, is_second_chip=False)
    if song.second_chip is not None:
        from .song import VT2Song

        if not isinstance(song.second_chip, VT2Song):
            raise FormatError(f"Expected VT2Song or None for second_chip, got {type(song.second_chip).__name__}.")
        if song.second_chip.second_chip is not None:
            raise FormatError("Nested TurboSound second_chip beyond 2 chips is not supported.")
        text += "\r\n" + _serialize_single_vt2_module(song.second_chip, is_second_chip=True)
    return text.encode("utf-8")
