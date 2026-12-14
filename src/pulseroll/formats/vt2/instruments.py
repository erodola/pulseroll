"""Format-native Vortex Tracker II (.vt2) AY-3-8910 / YM2149 samples and ornaments."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..._validation import validate_bool, validate_int

__all__ = [
    "MAX_VT2_ORNAMENT_LEN",
    "MAX_VT2_SAMPLE_LEN",
    "VT2Ornament",
    "VT2Sample",
    "VT2SampleLine",
    "validate_vt2_ornament",
    "validate_vt2_sample",
]

MAX_VT2_SAMPLE_LEN = 64
MAX_VT2_ORNAMENT_LEN = 255


@dataclass(slots=True)
class VT2SampleLine:
    """One tick line inside a Vortex Tracker II AY sample macro."""

    tone: bool = False
    noise: bool = False
    envelope: bool = False
    tone_shift: int = 0
    tone_accum: bool = False
    noise_or_env_shift: int = 0
    noise_or_env_accum: bool = False
    volume: int = 0
    volume_slide: int = 0  # -1 ('-'), 0 ('_'), +1 ('+')

    def __post_init__(self) -> None:
        self.tone = validate_bool(self.tone, name="tone")
        self.noise = validate_bool(self.noise, name="noise")
        self.envelope = validate_bool(self.envelope, name="envelope")
        self.tone_shift = validate_int(self.tone_shift, min_value=-4095, max_value=4095, name="tone_shift")
        self.tone_accum = validate_bool(self.tone_accum, name="tone_accum")
        self.noise_or_env_shift = validate_int(
            self.noise_or_env_shift, min_value=-16, max_value=15, name="noise_or_env_shift"
        )
        self.noise_or_env_accum = validate_bool(self.noise_or_env_accum, name="noise_or_env_accum")
        self.volume = validate_int(self.volume, min_value=0, max_value=15, name="volume")
        self.volume_slide = validate_int(self.volume_slide, min_value=-1, max_value=1, name="volume_slide")


@dataclass(slots=True)
class VT2Sample:
    """Vortex Tracker II AY-3-8910 / YM2149 macro instrument (``[Sample1..31]``)."""

    index: int = 1
    lines: list[VT2SampleLine] = field(default_factory=lambda: [VT2SampleLine()])
    loop: int = 0

    def __post_init__(self) -> None:
        self.index = validate_int(self.index, min_value=1, max_value=31, name="index")
        if not isinstance(self.lines, list) or not (1 <= len(self.lines) <= MAX_VT2_SAMPLE_LEN):
            raise ValueError(f"VT2Sample.lines must contain 1..{MAX_VT2_SAMPLE_LEN} VT2SampleLine items.")
        for idx, line in enumerate(self.lines):
            if not isinstance(line, VT2SampleLine):
                raise TypeError(f"Expected VT2SampleLine at lines[{idx}], got {type(line).__name__}.")
        self.loop = validate_int(self.loop, min_value=0, max_value=len(self.lines) - 1, name="loop")


@dataclass(slots=True)
class VT2Ornament:
    """Vortex Tracker II semitone arpeggio sequence (``[Ornament1..15]``)."""

    index: int = 1
    values: list[int] = field(default_factory=lambda: [0])
    loop: int = 0

    def __post_init__(self) -> None:
        self.index = validate_int(self.index, min_value=1, max_value=15, name="index")
        if not isinstance(self.values, list) or not (1 <= len(self.values) <= MAX_VT2_ORNAMENT_LEN):
            raise ValueError(f"VT2Ornament.values must contain 1..{MAX_VT2_ORNAMENT_LEN} integers.")
        self.values = [
            validate_int(v, min_value=-128, max_value=127, name=f"values[{idx}]")
            for idx, v in enumerate(self.values)
        ]
        self.loop = validate_int(self.loop, min_value=0, max_value=len(self.values) - 1, name="loop")


def validate_vt2_sample(sample: VT2Sample) -> None:
    """Validate all fields of a :class:`VT2Sample` before serialization."""
    if not isinstance(sample, VT2Sample):
        raise TypeError(f"Expected VT2Sample, got {type(sample).__name__}.")
    validate_int(sample.index, min_value=1, max_value=31, name="sample.index")
    if not isinstance(sample.lines, list) or not (1 <= len(sample.lines) <= MAX_VT2_SAMPLE_LEN):
        raise ValueError(f"VT2Sample {sample.index} must have 1..{MAX_VT2_SAMPLE_LEN} lines.")
    validate_int(sample.loop, min_value=0, max_value=len(sample.lines) - 1, name="sample.loop")
    for idx, line in enumerate(sample.lines):
        if not isinstance(line, VT2SampleLine):
            raise TypeError(f"Expected VT2SampleLine at sample {sample.index} line {idx}, got {type(line).__name__}.")
        validate_bool(line.tone, name=f"sample[{sample.index}].lines[{idx}].tone")
        validate_bool(line.noise, name=f"sample[{sample.index}].lines[{idx}].noise")
        validate_bool(line.envelope, name=f"sample[{sample.index}].lines[{idx}].envelope")
        validate_int(
            line.tone_shift, min_value=-4095, max_value=4095, name=f"sample[{sample.index}].lines[{idx}].tone_shift"
        )
        validate_bool(line.tone_accum, name=f"sample[{sample.index}].lines[{idx}].tone_accum")
        validate_int(
            line.noise_or_env_shift,
            min_value=-16,
            max_value=15,
            name=f"sample[{sample.index}].lines[{idx}].noise_or_env_shift",
        )
        validate_bool(line.noise_or_env_accum, name=f"sample[{sample.index}].lines[{idx}].noise_or_env_accum")
        validate_int(line.volume, min_value=0, max_value=15, name=f"sample[{sample.index}].lines[{idx}].volume")
        validate_int(
            line.volume_slide,
            min_value=-1,
            max_value=1,
            name=f"sample[{sample.index}].lines[{idx}].volume_slide",
        )


def validate_vt2_ornament(ornament: VT2Ornament) -> None:
    """Validate all fields of a :class:`VT2Ornament` before serialization."""
    if not isinstance(ornament, VT2Ornament):
        raise TypeError(f"Expected VT2Ornament, got {type(ornament).__name__}.")
    validate_int(ornament.index, min_value=1, max_value=15, name="ornament.index")
    if not isinstance(ornament.values, list) or not (1 <= len(ornament.values) <= MAX_VT2_ORNAMENT_LEN):
        raise ValueError(f"VT2Ornament {ornament.index} must have 1..{MAX_VT2_ORNAMENT_LEN} values.")
    validate_int(ornament.loop, min_value=0, max_value=len(ornament.values) - 1, name="ornament.loop")
    for idx, val in enumerate(ornament.values):
        validate_int(val, min_value=-128, max_value=127, name=f"ornament[{ornament.index}].values[{idx}]")
