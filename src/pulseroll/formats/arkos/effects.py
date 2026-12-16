"""Arkos Tracker 2/3 (``.aks``) effect catalog and lossless 12-bit encoding.

Arkos Tracker defines 17 track effects whose logical values span 1, 2, or 3
hexadecimal digits (4-bit ``0x0..0xF``, 8-bit ``0x00..0xFF``, or 12-bit
``0x000..0xFFF``). Each effect is represented natively in :class:`pulseroll.Effect`
using a 2-character code ``<letter><high_nibble>`` and an 8-bit ``param`` byte
(``0x00..0xFF``), encoding the full 12-bit logical value as
``(int(code[1], 16) << 8) | param`` with zero loss.
"""

from __future__ import annotations

from ..._validation import validate_int
from ...effects import Effect, EffectInfo

__all__ = [
    "ARKOS_EFFECT_LETTERS",
    "ARKOS_EFFECT_NAMES",
    "ARKOS_MAX_EFFECT_COLUMNS",
    "arkos_effect",
    "decode_arkos_effect",
    "decode_arkos_effect_info",
    "decode_legacy_hex_value",
    "effect_digit_count",
]

ARKOS_MAX_EFFECT_COLUMNS: int = 4

# Canonical mapping: Arkos XML effect name -> (letter, digit_count)
_NAME_SPEC: dict[str, tuple[str, int]] = {
    "reset": ("R", 1),
    "volume": ("V", 1),
    "volumeIn": ("I", 3),
    "volumeOut": ("O", 3),
    "pitchUp": ("U", 3),
    "pitchDown": ("D", 3),
    "fastPitchUp": ("W", 3),
    "fastPitchDown": ("X", 3),
    "pitchGlide": ("G", 3),
    "pitchTable": ("P", 2),
    "arpeggioTable": ("A", 2),
    "arpeggio3Notes": ("B", 2),
    "arpeggio4Notes": ("C", 3),
    "forceInstrumentSpeed": ("S", 2),
    "forceArpeggioSpeed": ("T", 2),
    "forcePitchTableSpeed": ("Y", 2),
    "legato": ("L", 2),
}

#: Mapping from Arkos XML effect name to its single-letter command code.
ARKOS_EFFECT_LETTERS: dict[str, str] = {name: letter for name, (letter, _) in _NAME_SPEC.items()}

#: Mapping from single-letter command code to its Arkos XML effect name.
ARKOS_EFFECT_NAMES: dict[str, str] = {letter: name for name, (letter, _) in _NAME_SPEC.items()}

_LETTER_DIGITS: dict[str, int] = {letter: digits for letter, digits in _NAME_SPEC.values()}


def effect_digit_count(name_or_letter: str) -> int:
    """Return the hex-digit width (1, 2, or 3) of an Arkos effect name or letter, or ``0``."""
    if not isinstance(name_or_letter, str):
        raise TypeError(f"Expected str for name_or_letter, got {type(name_or_letter).__name__}.")
    if name_or_letter in _NAME_SPEC:
        return _NAME_SPEC[name_or_letter][1]
    upper = name_or_letter.upper()
    if upper in _LETTER_DIGITS:
        return _LETTER_DIGITS[upper]
    return 0


def decode_legacy_hex_value(name: str, raw_hex_value: int) -> int:
    """Convert an Arkos Tracker 2 legacy shifted ``#xxx`` hex value to an AT3 logical value."""
    digits = effect_digit_count(name)
    if digits == 1:
        return (raw_hex_value >> 8) & 0x0F
    if digits == 2:
        return (raw_hex_value >> 4) & 0xFF
    if digits == 3:
        return raw_hex_value & 0xFFF
    return 0


def arkos_effect(name: str, logical_value: int = 0) -> Effect:
    """Construct a :class:`~pulseroll.Effect` from an Arkos XML effect name and logical value.

    Parameters
    ----------
    name:
        Arkos Tracker XML effect name (e.g. ``"volume"``, ``"pitchGlide"``,
        ``"arpeggioTable"``) or its single-letter mnemonic (e.g. ``"V"``,
        ``"G"``, ``"A"``).
    logical_value:
        Effect parameter value within the effect's digit range (``0..0xF`` for
        1-digit, ``0..0xFF`` for 2-digit, ``0..0xFFF`` for 3-digit effects).
    """
    if not isinstance(name, str):
        raise TypeError(f"Expected str for Arkos effect name, got {type(name).__name__}.")
    spec = _NAME_SPEC.get(name)
    if spec is None:
        upper = name.upper()
        canonical = ARKOS_EFFECT_NAMES.get(upper)
        if canonical is None:
            raise ValueError(f"Unknown Arkos Tracker effect {name!r}.")
        spec = _NAME_SPEC[canonical]
    letter, digits = spec
    max_val = (1 << (digits * 4)) - 1
    val = validate_int(logical_value, min_value=0, max_value=max_val, name="logical_value")
    hi = (val >> 8) & 0x0F
    lo = val & 0xFF
    return Effect(f"{letter}{hi:X}", lo)


def decode_arkos_effect(effect: Effect) -> tuple[str, int]:
    """Decode a 2-character Arkos :class:`~pulseroll.Effect` into ``(xml_name, logical_value)``.

    Raises :class:`ValueError` if ``effect`` is not a valid Arkos Tracker effect.
    """
    if not isinstance(effect, Effect):
        raise TypeError(f"Expected Effect, got {type(effect).__name__}.")
    code = effect.code.upper()
    if len(code) != 2:
        raise ValueError(f"Arkos effect code must be 2 characters (<letter><hi_nibble>), got {effect.code!r}.")
    letter = code[0]
    name = ARKOS_EFFECT_NAMES.get(letter)
    if name is None:
        raise ValueError(f"Unknown Arkos effect letter {letter!r} in {effect.code!r}.")
    try:
        hi = int(code[1], 16)
    except ValueError as exc:
        raise ValueError(f"Invalid high-nibble hex digit in Arkos effect code {effect.code!r}.") from exc
    digits = _LETTER_DIGITS[letter]
    lo = 0 if effect.param is None else int(effect.param)
    val = (hi << 8) | lo
    max_val = (1 << (digits * 4)) - 1
    if val > max_val:
        raise ValueError(
            f"Arkos effect {name!r} ({effect.code} {lo:02X}) exceeds max value 0x{max_val:X} (got 0x{val:X})."
        )
    return name, val


def decode_arkos_effect_info(effect: Effect) -> EffectInfo:
    """Decode an Arkos :class:`~pulseroll.Effect` into a structured :class:`~pulseroll.EffectInfo`."""
    try:
        name, val = decode_arkos_effect(effect)
    except (TypeError, ValueError):
        return EffectInfo(
            raw=effect.raw(),
            code=effect.code,
            param=effect.param,
            x=effect.x,
            y=effect.y,
            name=None,
            value=effect.param,
        )
    return EffectInfo(
        raw=effect.raw(),
        code=effect.code.upper(),
        param=effect.param,
        x=effect.x,
        y=effect.y,
        name=name,
        value=val,
    )


def is_valid_arkos_effect(effect: Effect) -> bool:
    """Return True if ``effect`` is a valid Arkos Tracker effect."""
    try:
        decode_arkos_effect(effect)
        return True
    except (TypeError, ValueError):
        return False
