"""Effect value types, hex/nibble helpers, and generic effect decoding utilities."""

from __future__ import annotations

import functools
from dataclasses import dataclass

from ._validation import HEX_DIGITS_UPPER, validate_int, validate_optional_int

__all__ = [
    "Effect",
    "EffectInfo",
    "merge_xy",
    "parse_effect_text",
    "split_xy",
]


def split_xy(param: int) -> tuple[int, int]:
    """Split an 8-bit effect parameter ``0x00..0xFF`` into high and low nibbles ``(x, y)``."""
    val = validate_int(param, min_value=0, max_value=0xFF, name="param")
    return val >> 4, val & 0x0F


def merge_xy(x: int, y: int) -> int:
    """Combine high nibble ``x`` and low nibble ``y`` (each ``0..15``) into an 8-bit parameter."""
    hi = validate_int(x, min_value=0, max_value=0x0F, name="x")
    lo = validate_int(y, min_value=0, max_value=0x0F, name="y")
    return (hi << 4) | lo


@dataclass(frozen=True, slots=True)
class Effect:
    """Immutable value object representing one effect-column entry.

    ``code`` is the canonical uppercase format-native command token (for example
    ``'04'`` or ``'ED'`` in Furnace, ``'F'`` or ``'Q'`` in FamiTracker, ``'C'``
    in AHX/HivelyTracker). ``param`` is ``0..255`` or ``None`` when a format
    permits a command with an omitted parameter (e.g. Furnace ``01..``).
    """

    code: str
    param: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, str):
            raise TypeError(f"Expected str for effect code, got {type(self.code).__name__}.")
        normalized = self.code.strip().upper()
        if not normalized:
            raise ValueError("Effect code must be non-empty.")
        object.__setattr__(self, "code", normalized)
        validated_param = validate_optional_int(self.param, min_value=0, max_value=0xFF, name="param")
        object.__setattr__(self, "param", validated_param)

    @property
    def x(self) -> int | None:
        """High nibble of ``param``, or ``None`` if ``param`` is omitted."""
        return None if self.param is None else (self.param >> 4)

    @property
    def y(self) -> int | None:
        """Low nibble of ``param``, or ``None`` if ``param`` is omitted."""
        return None if self.param is None else (self.param & 0x0F)

    def raw(self) -> str:
        """Return compact tracker-style text such as ``'F06'``, ``'0481'``, or ``'01..'``."""
        if self.param is None:
            return f"{self.code}.."
        return f"{self.code}{self.param:02X}"

    def __str__(self) -> str:
        return self.raw()

    def __copy__(self) -> Effect:
        return self

    def __deepcopy__(self, memo: dict[int, object]) -> Effect:
        return self


@dataclass(frozen=True, slots=True)
class EffectInfo:
    """Decoded metadata for a single effect command."""

    raw: str
    code: str
    param: int | None
    x: int | None
    y: int | None
    name: str | None = None
    value: int | None = None


@functools.lru_cache(maxsize=2048)
def _parse_effect_text_cached(cleaned: str, width: int, allow_missing_param: bool) -> Effect:
    if len(cleaned) < width:
        raise ValueError(f"Effect text {cleaned!r} is too short for code width {width}.")
    code = cleaned[:width]
    if any(ch.isspace() for ch in code):
        raise ValueError(f"Effect code in {cleaned!r} must not contain whitespace.")
    rest = cleaned[width:]
    if rest in ("", "..", "--"):
        if not allow_missing_param:
            raise ValueError(f"Effect text {cleaned!r} is missing its 2-digit hex parameter.")
        return Effect(code, None)
    if len(rest) != 2 or not all(ch in HEX_DIGITS_UPPER for ch in rest):
        raise ValueError(
            f"Invalid effect {cleaned!r}: expected {width}-character effect code + 2 hex parameter digits "
            f"(got parameter {rest!r})."
        )
    param = int(rest, 16)
    return Effect(code, param)


def parse_effect_text(text: str, *, code_width: int = 1, allow_missing_param: bool = False) -> Effect:
    """Parse compact tracker effect text into an :class:`Effect`.

    Examples:
        - ``code_width=1``: ``'F06'`` -> ``Effect('F', 0x06)``
        - ``code_width=2``: ``'0481'`` -> ``Effect('04', 0x81)``, ``'01..'`` -> ``Effect('01', None)``
    """
    if not isinstance(text, str):
        raise TypeError(f"Expected str for effect text, got {type(text).__name__}.")
    width = validate_int(code_width, min_value=1, max_value=4, name="code_width")
    return _parse_effect_text_cached(text.strip().upper(), width, bool(allow_missing_param))
