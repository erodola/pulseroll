"""Vortex Tracker II (.vt2) plain-text codec, two-stage probe, and canonical serializer."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..._binary import DEFAULT_MAX_DECOMPRESSED_BYTES
from ..._validation import (
    HEX_DIGITS_UPPER,
    I32_MAX,
    I32_MIN,
    note_to_semitone,
    semitone_to_note,
    validate_bool,
    validate_int,
    validate_optional_int,
)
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

#: Default AY-3-8910 / YM2149 chip clock frequency in Hz (``1_750_000``, ZX Spectrum 128K).
DEFAULT_VT2_CHIP_FREQ = 1_750_000
#: Default Vortex Tracker II interrupt frequency in millihertz (``48_828`` = 48.828 Hz, Pentagon 128K).
DEFAULT_VT2_INT_FREQ = 48_828
DEFAULT_VT2_PAT_LEN = 64

#: Mapping from Vortex Tracker II ``NoteTable`` indices (``0..4``) to their display names.
VT2_NOTE_TABLE_NAMES: dict[int, str] = {
    0: "ProTracker 3.3 / 3.4",
    1: "Sound Tracker",
    2: "ASM / PSC",
    3: "Real / ProTracker 3.5+",
    4: "Natural",
}

_I32_MIN = I32_MIN
_I32_MAX = I32_MAX
_HEX_DIGITS = HEX_DIGITS_UPPER
_SAMPLE_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
_SECTION_RE = re.compile(r"^\[(Ornament|Sample|Pattern)([0-9]+)\]$", re.IGNORECASE | re.ASCII)
_SAMPLE_LINE_HEX_RE = re.compile(
    r"^([Tt.])([Nn.])([Ee.])\s+([+-]?[0-9A-Fa-f]{1,3})([_^])\s+"
    r"([+-]?[0-9A-Fa-f]{1,2})([_^])\s+([0-9A-Fa-f])([_+-])(?:\s+([Ll]))?$",
    re.ASCII,
)
_SAMPLE_LINE_DEC_RE = re.compile(
    r"^([Tt.])([Nn.])([Ee.])\s+([+-]?[0-9A-Fa-f]{1,3})([_^])\s+"
    r"([+-]?[0-9]{1,2})([_^])\s+([0-9A-Fa-f])([_+-])(?:\s+([Ll]))?$",
    re.ASCII,
)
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

# All 5 official 96-entry Vortex Tracker II AY-3-8910 note period tables (C-1..B-8).
_VT2_NOTE_TABLES: tuple[tuple[int, ...], ...] = (
    # Table 0: ProTracker 3.4x - 3.5x (PT)
    (
        0x0C22, 0x0B73, 0x0ACF, 0x0A33, 0x09A1, 0x0917, 0x0894, 0x0819, 0x07A4, 0x0737, 0x06CF, 0x066D,
        0x0611, 0x05BA, 0x0567, 0x051A, 0x04D0, 0x048B, 0x044A, 0x040C, 0x03D2, 0x039B, 0x0367, 0x0337,
        0x0308, 0x02DD, 0x02B4, 0x028D, 0x0268, 0x0246, 0x0225, 0x0206, 0x01E9, 0x01CE, 0x01B4, 0x019B,
        0x0184, 0x016E, 0x015A, 0x0146, 0x0134, 0x0123, 0x0112, 0x0103, 0x00F5, 0x00E7, 0x00DA, 0x00CE,
        0x00C2, 0x00B7, 0x00AD, 0x00A3, 0x009A, 0x0091, 0x0089, 0x0082, 0x007A, 0x0073, 0x006D, 0x0067,
        0x0061, 0x005C, 0x0056, 0x0052, 0x004D, 0x0049, 0x0045, 0x0041, 0x003D, 0x003A, 0x0036, 0x0033,
        0x0031, 0x002E, 0x002B, 0x0029, 0x0027, 0x0024, 0x0022, 0x0020, 0x001F, 0x001D, 0x001B, 0x001A,
        0x0018, 0x0017, 0x0016, 0x0014, 0x0013, 0x0012, 0x0011, 0x0010, 0x000F, 0x000E, 0x000D, 0x000C,
    ),
    # Table 1: Sound Tracker (ST)
    (
        0x0EF8, 0x0E10, 0x0D60, 0x0C80, 0x0BD8, 0x0B28, 0x0A88, 0x09F0, 0x0960, 0x08E0, 0x0858, 0x07E0,
        0x077C, 0x0708, 0x06B0, 0x0640, 0x05EC, 0x0594, 0x0544, 0x04F8, 0x04B0, 0x0470, 0x042C, 0x03FD,
        0x03BE, 0x0384, 0x0358, 0x0320, 0x02F6, 0x02CA, 0x02A2, 0x027C, 0x0258, 0x0238, 0x0216, 0x01F8,
        0x01DF, 0x01C2, 0x01AC, 0x0190, 0x017B, 0x0165, 0x0151, 0x013E, 0x012C, 0x011C, 0x010A, 0x00FC,
        0x00EF, 0x00E1, 0x00D6, 0x00C8, 0x00BD, 0x00B2, 0x00A8, 0x009F, 0x0096, 0x008E, 0x0085, 0x007E,
        0x0077, 0x0070, 0x006B, 0x0064, 0x005E, 0x0059, 0x0054, 0x004F, 0x004B, 0x0047, 0x0042, 0x003F,
        0x003B, 0x0038, 0x0035, 0x0032, 0x002F, 0x002C, 0x002A, 0x0027, 0x0025, 0x0023, 0x0021, 0x001F,
        0x001D, 0x001C, 0x001A, 0x0019, 0x0017, 0x0016, 0x0015, 0x0013, 0x0012, 0x0011, 0x0010, 0x000F,
    ),
    # Table 2: ASM / PSC
    (
        0x0D10, 0x0C55, 0x0BA4, 0x0AFC, 0x0A5F, 0x09CA, 0x093D, 0x08B8, 0x083B, 0x07C5, 0x0755, 0x06EC,
        0x0688, 0x062A, 0x05D2, 0x057E, 0x052F, 0x04E5, 0x049E, 0x045C, 0x041D, 0x03E2, 0x03AB, 0x0376,
        0x0344, 0x0315, 0x02E9, 0x02BF, 0x0298, 0x0272, 0x024F, 0x022E, 0x020F, 0x01F1, 0x01D5, 0x01BB,
        0x01A2, 0x018B, 0x0174, 0x0160, 0x014C, 0x0139, 0x0128, 0x0117, 0x0107, 0x00F9, 0x00EB, 0x00DD,
        0x00D1, 0x00C5, 0x00BA, 0x00B0, 0x00A6, 0x009D, 0x0094, 0x008C, 0x0084, 0x007C, 0x0075, 0x006F,
        0x0069, 0x0063, 0x005D, 0x0058, 0x0053, 0x004E, 0x004A, 0x0046, 0x0042, 0x003E, 0x003B, 0x0037,
        0x0034, 0x0031, 0x002F, 0x002C, 0x0029, 0x0027, 0x0025, 0x0023, 0x0021, 0x001F, 0x001D, 0x001C,
        0x001A, 0x0019, 0x0017, 0x0016, 0x0015, 0x0014, 0x0012, 0x0011, 0x0010, 0x000F, 0x000E, 0x000D,
    ),
    # Table 3: Real / ProTracker 3.4x - 3.5x (REAL)
    (
        0x0CDA, 0x0C22, 0x0B73, 0x0ACF, 0x0A33, 0x09A1, 0x0917, 0x0894, 0x0819, 0x07A4, 0x0737, 0x06CF,
        0x066D, 0x0611, 0x05BA, 0x0567, 0x051A, 0x04D0, 0x048B, 0x044A, 0x040C, 0x03D2, 0x039B, 0x0367,
        0x0337, 0x0308, 0x02DD, 0x02B4, 0x028D, 0x0268, 0x0246, 0x0225, 0x0206, 0x01E9, 0x01CE, 0x01B4,
        0x019B, 0x0184, 0x016E, 0x015A, 0x0146, 0x0134, 0x0123, 0x0112, 0x0103, 0x00F5, 0x00E7, 0x00DA,
        0x00CE, 0x00C2, 0x00B7, 0x00AD, 0x00A3, 0x009A, 0x0091, 0x0089, 0x0082, 0x007A, 0x0073, 0x006D,
        0x0067, 0x0061, 0x005C, 0x0056, 0x0052, 0x004D, 0x0049, 0x0045, 0x0041, 0x003D, 0x003A, 0x0036,
        0x0033, 0x0031, 0x002E, 0x002B, 0x0029, 0x0027, 0x0024, 0x0022, 0x0020, 0x001F, 0x001D, 0x001B,
        0x001A, 0x0018, 0x0017, 0x0016, 0x0014, 0x0013, 0x0012, 0x0011, 0x0010, 0x000F, 0x000E, 0x000D,
    ),
    # Table 4: Natural Cmaj/Am
    (
        2880, 2700, 2560, 2400, 2304, 2160, 2025, 1920, 1800, 1728, 1620, 1536,
        1440, 1350, 1280, 1200, 1152, 1080, 1013, 960, 900, 864, 810, 768,
        720, 675, 640, 600, 576, 540, 506, 480, 450, 432, 405, 384,
        360, 338, 320, 300, 288, 270, 253, 240, 225, 216, 203, 192,
        180, 169, 160, 150, 144, 135, 127, 120, 113, 108, 101, 96,
        90, 84, 80, 75, 72, 68, 63, 60, 56, 54, 51, 48,
        45, 42, 40, 38, 36, 34, 32, 30, 28, 27, 25, 24,
        23, 21, 20, 19, 18, 17, 16, 15, 14, 14, 13, 12,
    ),
)


def _vt2_note_to_env_period(note_idx: int, note_table: int = 1) -> int:
    table = _VT2_NOTE_TABLES[note_table] if 0 <= note_table < len(_VT2_NOTE_TABLES) else _VT2_NOTE_TABLES[1]
    tone = table[note_idx]
    return max(0, min(0xFFFF, round(tone / 16.0)))


def _parse_ascii_int(
    token: str,
    *,
    min_value: int,
    max_value: int,
    name: str,
    allow_sign: bool = False,
    max_digits: int = 16,
) -> int:
    s = token.strip()
    if not s:
        raise FormatError(f"Empty integer value for {name}.")
    digits = s[1:] if (allow_sign and s[0] in "+-") else s
    if not digits or len(digits) > max_digits or not (digits.isascii() and digits.isdigit()):
        raise FormatError(f"Invalid integer {token!r} for {name}.")
    val = int(s, 10)
    if val < min_value or val > max_value:
        raise FormatError(f"VT2 {name} value {val} out of range {min_value}..{max_value}.")
    return val


def _decode_vt2_text(data: bytes, *, is_prefix: bool = False) -> str:
    if b"\x00" in data:
        raise FormatError("Vortex Tracker II (.vt2) text module must not contain NUL bytes.")
    buf = data
    if is_prefix and len(buf) > 0:
        # Trim an incomplete trailing multi-byte UTF-8 sequence so prefix slicing
        # does not force a spurious CP1251 fallback on valid UTF-8 files.
        trim = 0
        while trim < 3 and trim < len(buf) and (buf[len(buf) - 1 - trim] & 0xC0) == 0x80:
            trim += 1
        if trim < len(buf) and (buf[len(buf) - 1 - trim] & 0x80) != 0:
            lead = buf[len(buf) - 1 - trim]
            expected = 2 if (lead & 0xE0) == 0xC0 else (3 if (lead & 0xF0) == 0xE0 else (4 if (lead & 0xF8) == 0xF0 else 1))
            if trim + 1 < expected:
                buf = buf[: len(buf) - 1 - trim]
    try:
        return buf.decode("utf-8-sig")
    except UnicodeDecodeError:
        if buf.startswith(b"\xef\xbb\xbf"):
            buf = buf[3:]
        try:
            return buf.decode("cp1251")
        except UnicodeDecodeError:
            return buf.decode("latin-1")


def _parse_play_order(raw: str) -> tuple[list[int], int]:
    cleaned = raw.strip()
    if not cleaned:
        raise FormatError("Empty PlayOrder in Vortex Tracker II module.")
    orders: list[int] = []
    loop_pos = 0
    tokens = cleaned.split(",", 257)
    if len(tokens) > 256:
        raise FormatError("VT2 PlayOrder exceeds maximum length of 256 entries.")
    for token in tokens:
        tok = token.strip()
        if not tok:
            raise FormatError(f"Empty token in VT2 PlayOrder: {raw!r}.")
        is_loop = False
        if tok[0] in ("L", "l"):
            is_loop = True
            tok = tok[1:].strip()
        pat_idx = _parse_ascii_int(tok, min_value=0, max_value=255, name="PlayOrder pattern index", max_digits=6)
        if is_loop:
            loop_pos = len(orders)
        orders.append(pat_idx)
        if len(orders) > 256:
            raise FormatError("VT2 PlayOrder exceeds maximum length of 256 entries.")
    return orders, loop_pos


def _parse_module_header_lines(
    lines: list[str],
    *,
    require_pattern_if_no_playorder: bool = False,
) -> tuple[dict[str, object], bool, str | None]:
    """Validate one ``[Module]`` section and optional body presence.

    Returns ``(metadata, has_vt2_signature, error_or_None)``.
    """
    metadata: dict[str, object] = {}
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines) or lines[idx].strip().upper() != "[MODULE]":
        return metadata, False, "Missing leading '[Module]' header section."
    idx += 1

    has_vt2_key = False
    has_play_order = False
    has_pattern_section = False
    has_subsequent_section = False
    started_in_info = False

    while idx < len(lines):
        raw_line = lines[idx]
        line = raw_line.strip()
        idx += 1
        if not line:
            continue
        if line.startswith("["):
            upper_sec = line.upper()
            if _SECTION_RE.match(line):
                has_subsequent_section = True
                if upper_sec.startswith("[PATTERN"):
                    has_pattern_section = True
            elif upper_sec == "[INFO]":
                has_subsequent_section = True
                started_in_info = True
            break
        if "=" not in raw_line:
            return metadata, has_vt2_key, f"Malformed [Module] line (missing '='): {line!r}."
        key_raw, val_raw = raw_line.split("=", 1)
        key = key_raw.strip().upper()
        if not key:
            return metadata, has_vt2_key, f"Empty key in [Module] line: {line!r}."
        val = val_raw.strip()
        try:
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
                metadata["title"] = val_raw
            elif key == "AUTHOR":
                metadata["author"] = val_raw
            elif key == "NOTETABLE":
                metadata["note_table"] = _parse_ascii_int(val, min_value=0, max_value=4, name="NoteTable")
            elif key == "CHIPFREQ":
                metadata["chip_freq"] = _parse_ascii_int(val, min_value=1, max_value=100_000_000, name="ChipFreq")
            elif key == "INTFREQ":
                metadata["int_freq"] = _parse_ascii_int(val, min_value=100, max_value=10_000_000, name="IntFreq")
            elif key == "SPEED":
                metadata["speed"] = _parse_ascii_int(val, min_value=1, max_value=255, name="Speed")
            elif key == "PLAYORDER":
                orders, loop_pos = _parse_play_order(val)
                has_play_order = True
                metadata["n_orders"] = len(orders)
                metadata["restart_order"] = loop_pos
            elif key == "COLORS":
                if val:
                    tokens = val.split(",", 257)
                    if len(tokens) > 256:
                        return metadata, has_vt2_key, "VT2 Colors exceeds maximum length of 256 entries."
                    for tok in tokens:
                        t = tok.strip()
                        if not t:
                            continue
                        _parse_ascii_int(t, min_value=_I32_MIN, max_value=_I32_MAX, name="Colors", allow_sign=True)
        except FormatError as exc:
            return metadata, has_vt2_key, str(exc)

    if not has_vt2_key:
        return metadata, False, "Missing 'VortexTrackerII=' key in [Module] section."

    if require_pattern_if_no_playorder and not has_play_order:
        if not has_pattern_section:
            in_info = started_in_info
            while idx < len(lines):
                stripped = lines[idx].strip()
                idx += 1
                if not stripped:
                    continue
                upper = stripped.upper()
                if in_info:
                    if upper == "[/INFO]":
                        in_info = False
                    continue
                if upper == "[INFO]":
                    in_info = True
                    continue
                m = _SECTION_RE.match(stripped)
                if m is not None and m.group(1).upper() == "PATTERN":
                    has_pattern_section = True
                    break
        if not has_pattern_section:
            return metadata, True, "Missing PlayOrder and patterns in Vortex Tracker II module."
    elif not has_play_order and not has_subsequent_section:
        return metadata, True, "Truncated VT2 header: missing PlayOrder and body sections."

    return metadata, True, None


def _parse_header_preview(data: bytes) -> tuple[dict[str, object], bool, str | None]:
    """Parse the leading ``[Module]`` section for Stage-1/Stage-2 probing.

    Returns ``(metadata, has_vt2_signature, error_or_None)``.
    """
    metadata: dict[str, object] = {}
    if not data or b"\x00" in data:
        return metadata, False, "Not a plain-text Vortex Tracker II (.vt2) module."
    # Scan up to 64 KiB so large [Module] headers with extra metadata still probe cleanly.
    window = min(len(data), 65536)
    try:
        text = _decode_vt2_text(data[:window], is_prefix=(window < len(data)))
    except FormatError as exc:
        return metadata, False, str(exc)

    return _parse_module_header_lines(
        text.splitlines(),
        require_pattern_if_no_playorder=(window == len(data)),
    )


def is_valid_vt2(data: bytes) -> bool:
    """Stage-1 header validation for Vortex Tracker II ``.vt2`` modules."""
    if not data or b"\x00" in data or len(data) > DEFAULT_MAX_DECOMPRESSED_BYTES:
        return False
    _meta, has_sig, err = _parse_header_preview(data)
    if not has_sig and len(data) <= 65536:
        return False
    if err is not None and len(data) <= 65536:
        return False
    try:
        modules = _split_vt2_modules(_decode_vt2_text(data))
    except FormatError:
        return False
    for mod_lines in modules:
        _, _, mod_err = _parse_module_header_lines(mod_lines, require_pattern_if_no_playorder=True)
        if mod_err is not None:
            return False
    return True


def is_damaged_vt2(data: bytes) -> bool:
    """Stage-2 damaged signature check for truncated/malformed ``.vt2`` modules."""
    _meta, has_sig, _err = _parse_header_preview(data)
    return has_sig


def probe_vt2(path: str, data: bytes) -> ProbeResult:
    """Lightweight probe for a Vortex Tracker II ``.vt2`` module."""
    warnings: list[str] = []
    errors: list[str] = []
    meta: dict[str, object] = {}

    if not data or b"\x00" in data:
        errors.append("Not a plain-text Vortex Tracker II (.vt2) module.")
        return ProbeResult(path, "vt2", False, "VT2Song", tuple(warnings), tuple(errors), meta)

    if len(data) > DEFAULT_MAX_DECOMPRESSED_BYTES:
        errors.append(
            f"VT2 payload size {len(data)} exceeds maximum allowed {DEFAULT_MAX_DECOMPRESSED_BYTES} bytes."
        )
        return ProbeResult(path, "vt2", False, "VT2Song", tuple(warnings), tuple(errors), meta)

    try:
        full_text = _decode_vt2_text(data)
        modules = _split_vt2_modules(full_text)
    except FormatError as exc:
        errors.append(str(exc))
        return ProbeResult(path, "vt2", False, "VT2Song", tuple(warnings), tuple(errors), meta)

    mod1_meta, _sig1, err1 = _parse_module_header_lines(modules[0], require_pattern_if_no_playorder=True)
    meta.update(mod1_meta)
    if err1 is not None:
        errors.append(err1)
        return ProbeResult(path, "vt2", False, "VT2Song", tuple(warnings), tuple(errors), meta)

    if len(modules) == 2:
        _mod2_meta, _sig2, err2 = _parse_module_header_lines(modules[1], require_pattern_if_no_playorder=True)
        if err2 is not None:
            errors.append(f"Invalid second TurboSound chip header: {err2}")
            return ProbeResult(path, "vt2", False, "VT2Song", tuple(warnings), tuple(errors), meta)

    meta["is_turbosound"] = len(modules) == 2
    meta["n_channels"] = 6 if len(modules) == 2 else 3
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


def _parse_orn_char(token: str) -> int | None:
    if len(token) != 1:
        raise FormatError(f"Invalid VT2 ornament token {token!r}.")
    ch = token.upper()
    if ch == ".":
        return None
    if "0" <= ch <= "9":
        return ord(ch) - ord("0")
    if "A" <= ch <= "F":
        return ord(ch) - ord("A") + 10
    raise FormatError(f"Invalid VT2 ornament token {token!r}.")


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
        if up[0] in ("E", "B"):
            raise FormatError(f"Invalid VT2 sharp note {token!r}.")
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


def _format_vt2_note(note: object) -> str:
    if not isinstance(note, str):
        raise FormatError(f"Expected str for VT2 note, got {type(note).__name__}.")
    if not note:
        return "---"
    if note == "off":
        return "R--"
    try:
        semitone = note_to_semitone(note)
    except ValueError as exc:
        raise FormatError(str(exc)) from exc
    if semitone < 12 or semitone > 107:
        raise FormatError(f"VT2 note {note!r} out of valid range C-1..B-8.")
    return semitone_to_note(semitone)


def _parse_ornament_line(index: int, line: str) -> VT2Ornament:
    cleaned = line.strip()
    if not cleaned:
        raise FormatError(f"Empty [Ornament{index}] definition.")
    values: list[int] = []
    loop = 0
    tokens = cleaned.split(",", MAX_VT2_ORNAMENT_LEN + 1)
    if len(tokens) > MAX_VT2_ORNAMENT_LEN:
        raise FormatError(f"[Ornament{index}] exceeds maximum length of {MAX_VT2_ORNAMENT_LEN}.")
    for token in tokens:
        tok = token.strip()
        if not tok:
            raise FormatError(f"Empty token in [Ornament{index}]: {line!r}.")
        is_loop = False
        if tok[0] in ("L", "l"):
            is_loop = True
            tok = tok[1:].strip()
        val = _parse_ascii_int(
            tok,
            min_value=-128,
            max_value=127,
            name=f"[Ornament{index}] offset",
            allow_sign=True,
            max_digits=6,
        )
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
    pattern = _SAMPLE_LINE_DEC_RE if dec_noise else _SAMPLE_LINE_HEX_RE
    m = pattern.match(s)
    if m is None:
        raise FormatError(f"Malformed VT2 sample line: {raw!r}.")

    tone = m.group(1) == "T"
    noise = m.group(2) == "N"
    envelope = m.group(3) == "E"
    tone_shift = int(m.group(4), 16)
    if tone_shift < -4095 or tone_shift > 4095:
        raise FormatError(f"VT2 sample tone shift {tone_shift} out of range -4095..4095.")
    tone_accum = m.group(5) == "^"

    raw_ne = int(m.group(6), 10 if dec_noise else 16)
    if raw_ne < -31 or raw_ne > 31:
        raise FormatError(f"VT2 sample noise/envelope shift {raw_ne} out of range -31..31.")
    ne_5bit = raw_ne & 0x1F
    if ne_5bit & 0x10:
        ne_5bit -= 32
    ne_accum = m.group(7) == "^"

    volume = int(m.group(8), 16)
    slide_ch = m.group(9)
    vol_slide = 1 if slide_ch == "+" else (-1 if slide_ch == "-" else 0)
    is_loop = m.group(10) is not None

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
    note_table: int = 1,
) -> tuple[
    int,
    int,
    tuple[Cell, Cell, Cell],
    tuple[tuple[int, int | None], tuple[int, int | None], tuple[int, int | None]],
]:
    s = line.strip()
    if len(s) == 48:
        prefix = s[0:3]
        if prefix in ("---", "..."):
            env_period = 0
        else:
            env_note = _parse_vt2_note_index(prefix)
            if env_note < 0:
                raise FormatError(f"Invalid 48-char VT2 envelope-as-note prefix in {line!r}.")
            env_period = _vt2_note_to_env_period(env_note, note_table)
        s = " " + s
    elif len(s) == 49:
        env_period = _parse_hex_dots(s[0:4], max_val=0xFFFF)
    else:
        raise FormatError(f"Invalid VT2 pattern row length {len(s)} (expected 48 or 49): {line!r}.")

    if s[4] != "|" or s[7] != "|" or s[21] != "|" or s[35] != "|":
        raise FormatError(f"Malformed VT2 pattern row delimiters: {line!r}.")

    noise_tok = s[5:7]
    noise_period = (
        _parse_dec_dots(noise_tok, max_val=31)
        if dec_noise
        else _parse_hex_dots(noise_tok, max_val=31)
    )

    cells: list[Cell] = []
    env_orns: list[tuple[int, int | None]] = []
    for ch in range(3):
        base = 8 + ch * 14
        if s[base + 3] != " " or s[base + 8] != " ":
            raise FormatError(f"Malformed VT2 pattern channel spacing on channel {ch}: {line!r}.")
        note_str = _parse_vt2_note_str(s[base : base + 3])
        smp_raw = _parse_hex_dots(s[base + 4 : base + 5], max_val=31, is_sample=True)
        env_type = _parse_hex_dots(s[base + 5 : base + 6], max_val=15)
        orn_val = _parse_orn_char(s[base + 6 : base + 7])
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

    if in_info:
        raise FormatError("Unterminated [Info] section (missing [/Info]).")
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
    cell_env_orn_by_pat: dict[int, dict[tuple[int, int], tuple[int, int | None]]] = {}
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
        if "=" not in raw:
            raise FormatError(f"Malformed [Module] header line: {stripped!r}.")
        key_raw, val_raw = raw.split("=", 1)
        key = key_raw.strip()
        if not key:
            raise FormatError(f"Empty key in [Module] header line: {stripped!r}.")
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
            title = val_raw
        elif key_up == "AUTHOR":
            author = val_raw
        elif key_up == "SHOWINFO":
            show_info = val == "1"
        elif key_up == "NOTETABLE":
            note_table = _parse_ascii_int(val, min_value=0, max_value=4, name="NoteTable")
        elif key_up == "CHIPFREQ":
            chip_freq = _parse_ascii_int(val, min_value=1, max_value=100_000_000, name="ChipFreq")
        elif key_up == "INTFREQ":
            int_freq = _parse_ascii_int(val, min_value=100, max_value=10_000_000, name="IntFreq")
        elif key_up == "SPEED":
            speed = _parse_ascii_int(val, min_value=1, max_value=255, name="Speed")
        elif key_up == "NOISE":
            if val.upper() == "DEC":
                dec_noise = True
        elif key_up == "PLAYORDER":
            play_order, restart_order = _parse_play_order(val)
        elif key_up == "COLORS":
            if val:
                tokens = val.split(",", 257)
                if len(tokens) > 256:
                    raise FormatError("VT2 Colors exceeds maximum length of 256 entries.")
                order_colors = []
                for tok in tokens:
                    t = tok.strip()
                    if not t:
                        continue
                    order_colors.append(
                        _parse_ascii_int(t, min_value=_I32_MIN, max_value=_I32_MAX, name="Colors", allow_sign=True)
                    )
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
        sec_num = _parse_ascii_int(m.group(2), min_value=0, max_value=255, name=f"[{kind}] index", max_digits=6)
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
            # Clear any previous definition of this pattern in O(1) before populating
            pattern_env_noise.pop(sec_num, None)
            pat_env_orn: dict[tuple[int, int], tuple[int, int | None]] = {}
            cell_env_orn_by_pat[sec_num] = pat_env_orn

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
                env_p, noise_p, row_cells, row_env_orns = _parse_pattern_row(
                    raw_p,
                    dec_noise=dec_noise,
                    note_table=note_table,
                )
                if env_p != 0 or noise_p != 0:
                    env_noise_rows[row_idx] = (env_p, noise_p)
                for ch in range(3):
                    if not row_cells[ch].is_empty():
                        ch_cells[ch][row_idx] = row_cells[ch]
                    if row_env_orns[ch] != (0, None):
                        pat_env_orn[(row_idx, ch)] = row_env_orns[ch]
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

    # Allocate empty 64-row default tracks for any omitted pattern referenced by PlayOrder
    for pat_idx in play_order:
        if pat_idx not in pattern_lengths:
            pattern_lengths[pat_idx] = DEFAULT_VT2_PAT_LEN
            for ch in range(3):
                tracks[ch][pat_idx] = Track._from_cells(DEFAULT_VT2_PAT_LEN, {})

    default_rows = pattern_lengths.get(play_order[0], DEFAULT_VT2_PAT_LEN)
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
    song.ornaments = [ornaments_by_idx.get(i, VT2Ornament(index=i)) for i in range(1, 16)]
    song.instruments = [samples_by_idx.get(i, VT2Sample(index=i)) for i in range(1, 32)]
    song.pattern_env_noise = pattern_env_noise
    song.cell_env_orn = {
        (pat_idx, r_idx, ch_idx): val
        for pat_idx, pat_map in cell_env_orn_by_pat.items()
        for (r_idx, ch_idx), val in pat_map.items()
    }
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


def _fmt_orn_char(val: int | None) -> str:
    return "." if val is None else f"{val:X}"


def _fmt_sample_char(ins: int | None) -> str:
    if ins is None:
        return "."
    return _SAMPLE_CHARS[ins + 1]


def _fmt_sample_line(line: VT2SampleLine, *, is_loop: bool) -> str:
    flags = ("T" if line.tone else "t") + ("N" if line.noise else "n") + ("E" if line.envelope else "e")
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


def _serialize_single_vt2_module(song: VT2Song) -> str:
    if not isinstance(song.subsongs, list) or len(song.subsongs) != 1 or not isinstance(song.subsongs[0], Subsong):
        raise FormatError("Vortex Tracker II (.vt2) requires exactly 1 Subsong in song.subsongs.")
    sub = song.subsongs[0]
    if not isinstance(sub.orders, OrderMatrix):
        raise FormatError(f"Expected OrderMatrix for subsong.orders, got {type(sub.orders).__name__}.")
    if not isinstance(sub.tracks, list) or len(sub.tracks) != 3 or not all(isinstance(b, dict) for b in sub.tracks):
        raise FormatError("Vortex Tracker II requires 3 channel track dicts in subsong.tracks.")
    if (
        sub.n_channels != 3
        or not isinstance(sub.effect_columns, list)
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
    if any(line.strip().upper() == "[/INFO]" for line in song.info.splitlines()):
        raise FormatError("VT2 info must not contain a standalone '[/Info]' line.")

    orders_len = len(sub.orders)
    if not (1 <= orders_len <= 256):
        raise FormatError(f"VT2 PlayOrder length must be 1..256, got {orders_len}.")
    try:
        restart_order = validate_int(sub.restart_order, min_value=0, max_value=orders_len - 1, name="restart_order")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    play_order: list[int] = []
    for ord_idx in range(orders_len):
        try:
            p0 = validate_int(sub.orders.get(ord_idx, 0), min_value=0, max_value=255, name=f"orders[{ord_idx}, 0]")
            p1 = validate_int(sub.orders.get(ord_idx, 1), min_value=0, max_value=255, name=f"orders[{ord_idx}, 1]")
            p2 = validate_int(sub.orders.get(ord_idx, 2), min_value=0, max_value=255, name=f"orders[{ord_idx}, 2]")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if not (p0 == p1 == p2):
            raise FormatError(
                f"VT2 order {ord_idx} must reference the same pattern across all 3 channels, got ({p0}, {p1}, {p2})."
            )
        play_order.append(p0)

    if not isinstance(song.order_colors, list) or len(song.order_colors) > 256:
        raise FormatError("VT2 order_colors must be a list of at most 256 integers.")
    validated_colors: list[int] = []
    for c_idx, c_val in enumerate(song.order_colors):
        try:
            validated_colors.append(
                validate_int(c_val, min_value=_I32_MIN, max_value=_I32_MAX, name=f"order_colors[{c_idx}]")
            )
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc

    if not isinstance(song.extra_metadata, dict):
        raise FormatError(f"Expected dict for extra_metadata, got {type(song.extra_metadata).__name__}.")
    for k, v in song.extra_metadata.items():
        k_s = _validate_single_line_str(k, "extra_metadata key")
        k_stripped = k_s.strip()
        if (
            not k_stripped
            or k_s != k_stripped
            or "=" in k_s
            or k_s.startswith("[")
            or k_stripped.upper() in _KNOWN_HEADER_KEYS
        ):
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

    # Gather and validate all pattern indices & metadata dicts up front
    pat_indices: set[int] = set(play_order)
    for ch in range(3):
        for pat_idx, tr in sub.tracks[ch].items():
            try:
                pi = validate_int(pat_idx, min_value=0, max_value=255, name="pattern index")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            if not isinstance(tr, Track):
                raise FormatError(f"Expected Track at tracks[{ch}][{pi}], got {type(tr).__name__}.")
            try:
                validate_int(tr.n_rows, min_value=1, max_value=256, name=f"tracks[{ch}][{pi}].n_rows")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            pat_indices.add(pi)

    for pat_idx, row_map in song.pattern_env_noise.items():
        try:
            pi = validate_int(pat_idx, min_value=0, max_value=255, name="pattern_env_noise key")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if not isinstance(row_map, dict):
            raise FormatError(f"Expected dict for pattern_env_noise[{pi}].")
        for r_key, en_pair in row_map.items():
            try:
                validate_int(r_key, min_value=0, max_value=255, name=f"pattern_env_noise[{pi}] row")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            if not isinstance(en_pair, tuple) or len(en_pair) != 2:
                raise FormatError(f"Invalid pattern_env_noise entry at ({pi}, {r_key}): {en_pair!r}.")
            try:
                validate_int(en_pair[0], min_value=0, max_value=0xFFFF, name="envelope_period")
                validate_int(en_pair[1], min_value=0, max_value=31, name="noise_period")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
        pat_indices.add(pi)

    for key, eo_pair in song.cell_env_orn.items():
        if not isinstance(key, tuple) or len(key) != 3:
            raise FormatError(f"Invalid cell_env_orn key {key!r} (expected (pat_idx, row, channel)).")
        try:
            pi = validate_int(key[0], min_value=0, max_value=255, name="cell_env_orn pattern")
            validate_int(key[1], min_value=0, max_value=255, name="cell_env_orn row")
            validate_int(key[2], min_value=0, max_value=2, name="cell_env_orn channel")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if not isinstance(eo_pair, tuple) or len(eo_pair) != 2:
            raise FormatError(f"Invalid cell_env_orn entry at {key!r}: {eo_pair!r}.")
        try:
            validate_int(eo_pair[0], min_value=0, max_value=15, name="envelope_type")
            validate_optional_int(eo_pair[1], min_value=0, max_value=15, name="ornament")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        pat_indices.add(pi)

    out: list[str] = ["[Module]"]
    out.append(f"VortexTrackerII={'1' if vortex_header else '0'}")
    out.append(f"Version={version}")
    out.append(f"Title={title}")
    out.append(f"Author={author}")
    if show_info:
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

    # Ornaments (always emit canonical [Ornament1]..[Ornament15] per VT2 trfuncs.pas:2803-2815)
    orn_by_idx = {o.index: o for o in orn_list}
    for orn_idx in range(1, 16):
        orn_opt = orn_by_idx.get(orn_idx)
        out.append(f"[Ornament{orn_idx}]")
        if orn_opt is not None:
            o_tokens = [f"L{v}" if i == orn_opt.loop else str(v) for i, v in enumerate(orn_opt.values)]
            out.append(",".join(o_tokens))
        else:
            out.append("L0")
        out.append("")

    # Samples (always emit canonical [Sample1]..[Sample31] per VT2 trfuncs.pas & Arkos Tracker 3)
    smp_by_idx = {s.index: s for s in smp_list}
    _empty_smp_line = _fmt_sample_line(VT2SampleLine(), is_loop=True)
    for smp_idx in range(1, 32):
        smp_opt = smp_by_idx.get(smp_idx)
        out.append(f"[Sample{smp_idx}]")
        if smp_opt is not None:
            for line_idx, line in enumerate(smp_opt.lines):
                out.append(_fmt_sample_line(line, is_loop=(line_idx == smp_opt.loop)))
        else:
            out.append(_empty_smp_line)
        out.append("")

    # Patterns
    for pat_idx in sorted(pat_indices):
        pat_tracks = [sub.tracks[ch].get(pat_idx) for ch in range(3)]
        lengths = {tr.n_rows for tr in pat_tracks if tr is not None}
        if len(lengths) > 1:
            raise FormatError(f"VT2 pattern {pat_idx} has mismatched channel track lengths: {sorted(lengths)}.")
        pat_len = next(iter(lengths)) if lengths else default_n_rows

        env_noise_map = song.pattern_env_noise.get(pat_idx, {})
        for r_key in env_noise_map:
            if r_key >= pat_len:
                raise FormatError(f"pattern_env_noise[{pat_idx}] row {r_key} exceeds pattern length {pat_len}.")
        for key in song.cell_env_orn:
            if key[0] == pat_idx and key[1] >= pat_len:
                raise FormatError(f"cell_env_orn key {key} row exceeds pattern length {pat_len}.")

        out.append(f"[Pattern{pat_idx}]")
        for row_idx in range(pat_len):
            env_p, noise_p = env_noise_map.get(row_idx, (0, 0))
            parts = [_fmt_hex4(env_p), _fmt_hex2(noise_p)]
            for ch in range(3):
                pat_tr = pat_tracks[ch]
                cell = pat_tr.peek_cell(row_idx) if pat_tr is not None else Cell()
                if not isinstance(cell, Cell):
                    raise FormatError(
                        f"Expected Cell at ({pat_idx}, {row_idx}, {ch}), got {type(cell).__name__}."
                    )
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

                env_t, orn_v = song.cell_env_orn.get((pat_idx, row_idx, ch), (0, None))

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
                    if not isinstance(fx.code, str) or len(fx.code) != 2 or not all(c in _HEX_DIGITS for c in fx.code):
                        raise FormatError(f"Invalid VT2 effect code {fx.code!r} at ({pat_idx}, {row_idx}, {ch}).")
                    if fx.param is None:
                        raise FormatError(f"VT2 effect {fx!r} requires a parameter byte.")
                    c_num = int(fx.code[0], 16)
                    c_del = int(fx.code[1], 16)
                    try:
                        c_par = validate_int(fx.param, min_value=0, max_value=255, name="effect.param")
                    except (TypeError, ValueError) as exc:
                        raise FormatError(str(exc)) from exc
                    if c_num == 0 and c_del == 0 and c_par == 0:
                        raise FormatError(
                            f"Empty VT2 effect Effect('00', 0) at ({pat_idx}, {row_idx}, {ch}); "
                            "use None or empty effects tuple."
                        )
                    fx_s = _fmt_hex1(c_num) + _fmt_hex1(c_del) + _fmt_hex2(c_par)

                seov = _fmt_sample_char(ins_idx) + _fmt_hex1(env_t) + _fmt_orn_char(orn_v) + _fmt_hex1(vol_val)
                parts.append(f"{note_s} {seov} {fx_s}")
            out.append("|".join(parts))
        out.append("")

    if song.info:
        out.append("[Info]")
        out.extend(song.info.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
        out.append("[/Info]")
        out.append("")

    return "\r\n".join(out) + "\r\n"


def serialize_vt2(song: VT2Song) -> bytes:
    """Serialize ``song`` (and optional TurboSound ``second_chip``) to UTF-8 ``.vt2`` bytes."""
    text = _serialize_single_vt2_module(song)
    if song._second_chip is not None:
        from .song import VT2Song

        if not isinstance(song._second_chip, VT2Song):
            raise FormatError(f"Expected VT2Song or None for second_chip, got {type(song._second_chip).__name__}.")
        if song._second_chip._second_chip is not None:
            raise FormatError("Nested TurboSound second_chip beyond 2 chips is not supported.")
        text += "\r\n" + _serialize_single_vt2_module(song._second_chip)
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise FormatError(f"Invalid UTF-8 in VT2 output: {exc}") from exc
