"""Strict edit-time and save-time validation and text-encoding helpers."""

from __future__ import annotations

import functools
import math
import os
import re
import sys
import warnings
from typing import TYPE_CHECKING

from .errors import FormatError

if TYPE_CHECKING:
    from types import FrameType

__all__: list[str] = []

_ANSI_ESCAPE_RE = re.compile(
    r"(?:\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|\x9d[^\x07\x9c\x1b]*(?:\x07|\x9c|\x1b\\)?"
    r"|\x1b[PX^_][^\x1b\x9c]*(?:\x1b\\|\x9c)?"
    r"|\x1b[@-Z\\-_])"
)
_CTRL_RUN_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def sanitize_terminal_text(text: str) -> str:
    """Strip ANSI/VT escape sequences and neutralize C0, DEL, and C1 control characters."""
    if not text:
        return ""
    stripped = _ANSI_ESCAPE_RE.sub("", text)
    return _CTRL_RUN_RE.sub(" ", stripped)

NOTE_NAMES: tuple[str, ...] = ("C-", "C#", "D-", "D#", "E-", "F-", "F#", "G-", "G#", "A-", "A#", "B-")
_NOTE_TO_SEMITONE: dict[str, int] = {name: idx for idx, name in enumerate(NOTE_NAMES)}
KEY_OFF_NOTES: frozenset[str] = frozenset({"off"})
NOTE_CUT_NOTES: frozenset[str] = frozenset({"cut"})
RELEASE_NOTES: frozenset[str] = frozenset({"release", "macro_release"})
SUSTAIN_ONLY_NOTES: frozenset[str] = frozenset({"keyon"})
SPECIAL_NOTES: frozenset[str] = KEY_OFF_NOTES | NOTE_CUT_NOTES | RELEASE_NOTES
NON_TRIGGER_SPECIAL_NOTES: frozenset[str] = SPECIAL_NOTES | SUSTAIN_ONLY_NOTES
ECHO_NOTE_SLOTS: dict[str, int] = {"echo": 0, "^0": 0, "^1": 1, "^2": 2, "^3": 3}
HEX_DIGITS_UPPER: frozenset[str] = frozenset("0123456789ABCDEF")
I32_MIN: int = -(1 << 31)
I32_MAX: int = (1 << 31) - 1

_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))


def user_stacklevel() -> int:
    """Return the ``warnings.warn`` stacklevel of the first frame outside ``pulseroll``."""
    frame: FrameType | None = sys._getframe(1)
    level = 1
    prefix = _PACKAGE_DIR + os.sep
    while frame is not None and os.path.abspath(frame.f_code.co_filename).startswith(prefix):
        frame = frame.f_back
        level += 1
    return level


def validate_int(
    value: object,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
    name: str = "value",
) -> int:
    """Validate that ``value`` is a real ``int`` (never a ``bool``) within optional bounds."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"Expected int for {name}, got {type(value).__name__}.")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value}.")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {value}.")
    return value


def validate_optional_int(
    value: object,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
    name: str = "value",
) -> int | None:
    """Validate an optional ``int`` (``None`` allowed; ``bool`` rejected)."""
    if value is None:
        return None
    return validate_int(value, min_value=min_value, max_value=max_value, name=name)


def validate_float(
    value: object,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    allow_nan: bool = False,
    allow_inf: bool = False,
    name: str = "value",
) -> float:
    """Validate a finite numeric float/int (``bool`` rejected) within optional bounds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"Expected float or int for {name}, got {type(value).__name__}.")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} overflows IEEE-754 float range.") from exc
    if not allow_nan and math.isnan(result):
        raise ValueError(f"{name} must not be NaN.")
    if not allow_inf and math.isinf(result):
        raise ValueError(f"{name} must be finite, got {result}.")
    if min_value is not None and result < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {result}.")
    if max_value is not None and result > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {result}.")
    return result


def validate_bool(value: object, *, name: str = "value") -> bool:
    """Validate that ``value`` is strictly a ``bool``."""
    if not isinstance(value, bool):
        raise TypeError(f"Expected bool for {name}, got {type(value).__name__}.")
    return value


def validate_format_int(
    value: object,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
    name: str = "value",
) -> int:
    """Save-time wrapper around :func:`validate_int` converting type/range errors to :class:`FormatError`."""
    try:
        return validate_int(value, min_value=min_value, max_value=max_value, name=name)
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc


def validate_format_bool(value: object, *, name: str = "value") -> bool:
    """Save-time wrapper around :func:`validate_bool` converting type errors to :class:`FormatError`."""
    try:
        return validate_bool(value, name=name)
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc


def validate_format_float(
    value: object,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    allow_nan: bool = False,
    allow_inf: bool = False,
    name: str = "value",
) -> float:
    """Save-time wrapper around :func:`validate_float` converting type/range errors to :class:`FormatError`."""
    try:
        return validate_float(
            value,
            min_value=min_value,
            max_value=max_value,
            allow_nan=allow_nan,
            allow_inf=allow_inf,
            name=name,
        )
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc


def encode_text_once(
    text: str,
    *,
    encoding: str = "latin-1",
    what: str = "Name",
    max_bytes: int | None = None,
    pad: int | None = None,
) -> bytes:
    """Encode ``text`` for binary serialization, emitting at most one warning on lossy replacement.

    Call this at save time (not edit time) to honor the single-warning encoding policy.
    """
    if not isinstance(text, str):
        raise TypeError(f"Expected str for {what}, got {type(text).__name__}.")
    if max_bytes is not None:
        validate_int(max_bytes, min_value=0, name="max_bytes")
    if pad is not None:
        validate_int(pad, min_value=0, max_value=255, name="pad")

    try:
        raw = text.encode(encoding)
    except UnicodeEncodeError:
        raw = text.encode(encoding, errors="replace")
        warnings.warn(
            f"{what} {text!r} contains characters not representable in {encoding}; saving with replacement.",
            UserWarning,
            stacklevel=user_stacklevel(),
        )

    if max_bytes is not None:
        if len(raw) > max_bytes:
            if encoding.lower().replace("_", "-") in ("utf-8", "utf8"):
                raw = raw[:max_bytes].decode("utf-8", errors="ignore").encode("utf-8")
            else:
                raw = raw[:max_bytes]
        if pad is not None and len(raw) < max_bytes:
            raw = raw.ljust(max_bytes, bytes([pad]))
    return raw


@functools.lru_cache(maxsize=512)
def _parse_note_str(note: str) -> tuple[int, int] | None:
    if len(note) < 3:
        return None
    semitone = _NOTE_TO_SEMITONE.get(note[:2].upper())
    if semitone is None:
        return None
    octave_str = note[2:]
    if octave_str.startswith("+"):
        return None
    if octave_str.startswith("-"):
        digits = octave_str[1:]
        if not digits or not (digits.isascii() and digits.isdigit()):
            return None
        octave = -int(digits)
    else:
        if not (octave_str.isascii() and octave_str.isdigit()):
            return None
        octave = int(octave_str)
    return semitone, octave


def parse_note(note: str) -> tuple[int, int] | None:
    """Parse a pitch note string like ``'C-4'``, ``'F#3'``, or ``'C--1'`` into ``(semitone, octave)``.

    Returns ``None`` if ``note`` is not a standard pitch note.
    """
    if not isinstance(note, str):
        return None
    return _parse_note_str(note)


@functools.lru_cache(maxsize=512)
def _semitone_to_note_int(idx: int) -> str:
    octave, semitone = divmod(idx, 12)
    return f"{NOTE_NAMES[semitone]}{octave}"


def format_note(semitone: int, octave: int) -> str:
    """Format ``(semitone, octave)`` (``0 <= semitone <= 11``) into canonical tracker notation."""
    semitone = validate_int(semitone, min_value=0, max_value=11, name="semitone")
    octave = validate_int(octave, name="octave")
    return f"{NOTE_NAMES[semitone]}{octave}"


def note_to_semitone(note: str) -> int:
    """Convert a pitch note string to an absolute semitone index where ``C-0 == 0``."""
    parsed = parse_note(note)
    if parsed is None:
        raise ValueError(f"Invalid pitch note: {note!r}.")
    semitone, octave = parsed
    return octave * 12 + semitone


def semitone_to_note(semitone_index: int) -> str:
    """Convert an absolute semitone index (where ``C-0 == 0``) to canonical note text."""
    idx = validate_int(semitone_index, name="semitone_index")
    return _semitone_to_note_int(idx)


def validate_note(
    note: object,
    *,
    min_semitone: int,
    max_semitone: int,
    allowed_special: frozenset[str] = frozenset(),
    allow_empty: bool = True,
) -> str:
    """Validate and canonicalize a cell note string against format bounds."""
    if not isinstance(note, str):
        raise TypeError(f"Expected str for note, got {type(note).__name__}.")
    if note == "":
        if allow_empty:
            return ""
        raise ValueError("Empty note is not allowed here.")
    if note in allowed_special:
        return note
    parsed = parse_note(note)
    if parsed is None:
        raise ValueError(f"Invalid note {note!r}.")
    semitone, octave = parsed
    absolute = octave * 12 + semitone
    if not (min_semitone <= absolute <= max_semitone):
        lo = semitone_to_note(min_semitone)
        hi = semitone_to_note(max_semitone)
        raise ValueError(f"Note {note!r} is outside allowed range {lo}..{hi}.")
    return f"{NOTE_NAMES[semitone]}{octave}"


def validate_track_note(note: object) -> str:
    """Validate format-agnostic tracker note syntax for :meth:`Track.set_note`."""
    if not isinstance(note, str):
        raise TypeError(f"Expected str for note, got {type(note).__name__}.")
    if note == "":
        return ""
    if note in NON_TRIGGER_SPECIAL_NOTES or note in ECHO_NOTE_SLOTS:
        return note
    if len(note) == 3 and note[1:] == "-#" and note[0].upper() in HEX_DIGITS_UPPER:
        return f"{note[0].upper()}-#"
    if (
        len(note) == 4
        and note[1:3] == "-#"
        and note[0].upper() in HEX_DIGITS_UPPER
        and note[3] in "012345"
    ):
        return f"{note[0].upper()}-#" if note[3] == "0" else f"{note[0].upper()}-#{note[3]}"
    if note.startswith("FREQ:"):
        raw_tail = note[5:]
        if raw_tail.isascii() and raw_tail.isdigit():
            return f"FREQ:{int(raw_tail)}"
        raise ValueError(f"Invalid FREQ note {note!r}.")
    parsed = parse_note(note)
    if parsed is None:
        raise ValueError(f"Invalid note {note!r}.")
    semitone, octave = parsed
    return f"{NOTE_NAMES[semitone]}{octave}"
