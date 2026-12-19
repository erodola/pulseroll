"""Sound Blaster OPL2/OPL3 standalone patch (``.sbi``) and 128-patch bank (``.ibk``) I/O."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import BinaryIO, overload

from .. import _io
from .._validation import validate_format_int, validate_int
from ..errors import FormatError, TruncatedDataError
from ..instruments import InstrumentProbeResult
from .a2m.instruments import A2MFMOPLData, A2MInstrument
from .rad.instruments import (
    RAD_ALG_2OP_ADD,
    RAD_ALG_2OP_FM,
    RAD_ALG_4OP_ADD_ADD,
    RAD_ALG_4OP_ADD_FM,
    RAD_ALG_4OP_ALL_ADD,
    RAD_ALG_4OP_FM_ADD,
    RAD_ALG_4OP_FM_FM,
    RADInstrument,
    RADOPLOperator,
)

__all__ = [
    "IBKBank",
    "IBK_INSTRUMENT_COUNT",
    "IBK_MAGIC",
    "SBIInstrument",
    "SBI_MAGIC",
    "SBI_MAGIC_2OP",
    "SBI_MAGIC_4OP",
]

SBI_MAGIC: bytes = b"SBI\x1a"
SBI_MAGIC_2OP: bytes = b"2OP\x1a"
SBI_MAGIC_4OP: bytes = b"4OP\x1a"
_SBI_QUIRK_MAGIC: bytes = b"SBI\x1d"
_SBI_ALL_MAGICS = (SBI_MAGIC, SBI_MAGIC_2OP, SBI_MAGIC_4OP, _SBI_QUIRK_MAGIC)

IBK_MAGIC: bytes = b"IBK\x1a"
IBK_INSTRUMENT_COUNT: int = 128
_IBK_TOTAL_BYTES: int = 4 + IBK_INSTRUMENT_COUNT * 16 + IBK_INSTRUMENT_COUNT * 9  # 3204


def _decode_fixed_cstr(raw: bytes) -> str:
    nul = raw.find(b"\x00")
    trimmed = raw if nul < 0 else raw[:nul]
    return trimmed.decode("latin-1")


def _encode_fixed_cstr(text: str, length: int, *, name: str) -> bytes:
    if not isinstance(text, str):
        raise FormatError(f"Expected str for {name}, got {type(text).__name__}.")
    try:
        encoded = text.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise FormatError(f"{name} contains non-Latin-1 characters: {exc}") from exc
    if b"\x00" in encoded:
        raise FormatError(f"{name} cannot contain NUL bytes.")
    if len(encoded) > length:
        encoded = encoded[:length]
    return encoded + b"\x00" * (length - len(encoded))


def _a2m_opl_to_rad_ops(fm: A2MFMOPLData) -> tuple[RADOPLOperator, RADOPLOperator]:
    """Convert 2-op ``A2MFMOPLData`` (modulator + carrier) to RAD ``(carrier, modulator)`` ops.

    Note: RAD stores carrier in ``operators[0]`` and modulator in ``operators[1]``.
    """
    car = RADOPLOperator(
        reg_20=fm.am_vib_eg_car,
        reg_40=fm.ksl_vol_car,
        reg_60=fm.attck_dec_car,
        reg_80=fm.sustn_rel_car,
        reg_e0=fm.waveform_car & 0x07,
    )
    mod = RADOPLOperator(
        reg_20=fm.am_vib_eg_mod,
        reg_40=fm.ksl_vol_mod,
        reg_60=fm.attck_dec_mod,
        reg_80=fm.sustn_rel_mod,
        reg_e0=fm.waveform_mod & 0x07,
    )
    return car, mod


def _rad_ops_to_a2m_opl(car: RADOPLOperator, mod: RADOPLOperator, feedback: int, connection: int) -> A2MFMOPLData:
    return A2MFMOPLData(
        am_vib_eg_mod=mod.reg_20,
        am_vib_eg_car=car.reg_20,
        ksl_vol_mod=mod.reg_40,
        ksl_vol_car=car.reg_40,
        attck_dec_mod=mod.reg_60,
        attck_dec_car=car.reg_60,
        sustn_rel_mod=mod.reg_80,
        sustn_rel_car=car.reg_80,
        waveform_mod=mod.reg_e0 & 0x07,
        waveform_car=car.reg_e0 & 0x07,
        feedback_fm=((feedback & 0x07) << 1) | (connection & 0x01),
    )


@dataclass(slots=True)
class SBIInstrument:
    """Honest format-native Sound Blaster OPL2/OPL3 instrument (``.sbi``).

    Stores the raw 11-byte OPL2 modulator/carrier register set in :attr:`fm_data`
    (plus an optional second 11-byte register pair :attr:`fm_data_4op` for ``4OP\\x1a``
    OPL3 instruments), SBTimbre ``perc_voice`` / ``transpose`` extension bytes, and
    lossless ``reserved`` / ``extra_bytes`` preservation.
    """

    name: str = ""
    fm_data: A2MFMOPLData = field(default_factory=A2MFMOPLData)
    fm_data_4op: A2MFMOPLData | None = None
    perc_voice: int = 0
    transpose: int = 0
    reserved: bytes = b"\x00\x00\x00"
    extra_bytes: bytes = b""
    magic: bytes = SBI_MAGIC

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError(f"Expected str for name, got {type(self.name).__name__}.")
        if not isinstance(self.fm_data, A2MFMOPLData):
            raise TypeError(f"Expected A2MFMOPLData for fm_data, got {type(self.fm_data).__name__}.")
        if self.fm_data_4op is not None and not isinstance(self.fm_data_4op, A2MFMOPLData):
            raise TypeError(f"Expected A2MFMOPLData or None for fm_data_4op, got {type(self.fm_data_4op).__name__}.")
        self.perc_voice = validate_int(self.perc_voice, min_value=0, max_value=255, name="perc_voice")
        self.transpose = validate_int(self.transpose, min_value=-128, max_value=127, name="transpose")
        if not isinstance(self.reserved, bytes) or len(self.reserved) > 3:
            raise ValueError("SBIInstrument.reserved must be bytes of length 0..3.")
        if not isinstance(self.extra_bytes, bytes):
            raise TypeError(f"Expected bytes for extra_bytes, got {type(self.extra_bytes).__name__}.")
        if not isinstance(self.magic, bytes) or len(self.magic) != 4:
            raise ValueError("SBIInstrument.magic must be a 4-byte signature.")

    @property
    def is_4op(self) -> bool:
        """Return ``True`` when this patch carries a 4-operator OPL3 secondary register pair."""
        return self.fm_data_4op is not None

    def to_a2m_instrument(self) -> A2MInstrument:
        """Convert this SBI patch into an :class:`~pulseroll.A2MInstrument` (including 4-op second voice if present)."""
        second: A2MInstrument | None = None
        if self.fm_data_4op is not None:
            second = A2MInstrument(
                name=f"{self.name} [4OP 2/2]" if self.name else "",
                fm_data=A2MFMOPLData.from_bytes(self.fm_data_4op.to_bytes()),
                panning=0,
                fine_tune=0,
                perc_voice=0,
            )
        return A2MInstrument(
            name=self.name,
            fm_data=A2MFMOPLData.from_bytes(self.fm_data.to_bytes()),
            panning=0,
            fine_tune=0,
            perc_voice=self.perc_voice if self.perc_voice <= 10 else 0,
            second_voice=second,
        )

    @classmethod
    def from_a2m_instrument(cls, inst: A2MInstrument) -> SBIInstrument:
        """Create an :class:`SBIInstrument` from an :class:`~pulseroll.A2MInstrument`."""
        if not isinstance(inst, A2MInstrument):
            raise TypeError(f"Expected A2MInstrument, got {type(inst).__name__}.")
        second_fm: A2MFMOPLData | None = None
        magic = SBI_MAGIC
        if inst.second_voice is not None:
            second_fm = A2MFMOPLData.from_bytes(inst.second_voice.fm_data.to_bytes())
            magic = SBI_MAGIC_4OP
        return cls(
            name=inst.name[:31],
            fm_data=A2MFMOPLData.from_bytes(inst.fm_data.to_bytes()),
            fm_data_4op=second_fm,
            perc_voice=inst.perc_voice,
            magic=magic,
        )

    def to_rad_instrument(self, *, index: int = 1) -> RADInstrument:
        """Convert this SBI patch into a :class:`~pulseroll.RADInstrument`."""
        car0, mod0 = _a2m_opl_to_rad_ops(self.fm_data)
        if self.fm_data_4op is None:
            alg = RAD_ALG_2OP_ADD if self.fm_data.connection else RAD_ALG_2OP_FM
            return RADInstrument(
                index=index,
                name=self.name,
                algorithm=alg,
                feedback=(self.fm_data.feedback, 0),
                operators=[car0, mod0, RADOPLOperator(), RADOPLOperator()],
            )
        car1, mod1 = _a2m_opl_to_rad_ops(self.fm_data_4op)
        c0 = self.fm_data.connection
        c1 = self.fm_data_4op.connection
        alg_map = {
            (0, 0): RAD_ALG_4OP_FM_FM,
            (0, 1): RAD_ALG_4OP_FM_ADD,
            (1, 0): RAD_ALG_4OP_ADD_FM,
            (1, 1): RAD_ALG_4OP_ADD_ADD,
        }
        return RADInstrument(
            index=index,
            name=self.name,
            algorithm=alg_map[(c0, c1)],
            feedback=(self.fm_data.feedback, self.fm_data_4op.feedback),
            operators=[car0, mod0, car1, mod1],
        )

    @classmethod
    def from_rad_instrument(cls, inst: RADInstrument) -> SBIInstrument:
        """Create an :class:`SBIInstrument` from an OPL2/OPL3 :class:`~pulseroll.RADInstrument`."""
        if not isinstance(inst, RADInstrument):
            raise TypeError(f"Expected RADInstrument, got {type(inst).__name__}.")
        if inst.is_midi:
            raise FormatError("Cannot convert a MIDI RADInstrument to an OPL SBIInstrument.")
        if inst.algorithm == RAD_ALG_4OP_ALL_ADD:
            raise FormatError(
                "RAD_ALG_4OP_ALL_ADD (algorithm 6) is not representable in standard 4-op OPL3 SBI (4OP\\x1a)."
            )
        if not inst.is_4op:
            conn = 1 if inst.algorithm == RAD_ALG_2OP_ADD else 0
            fm0 = _rad_ops_to_a2m_opl(inst.operators[0], inst.operators[1], inst.feedback[0], conn)
            return cls(name=inst.name[:31], fm_data=fm0, magic=SBI_MAGIC)
        conn_map = {
            RAD_ALG_4OP_FM_FM: (0, 0),
            RAD_ALG_4OP_FM_ADD: (0, 1),
            RAD_ALG_4OP_ADD_FM: (1, 0),
            RAD_ALG_4OP_ADD_ADD: (1, 1),
        }
        c0, c1 = conn_map[inst.algorithm]
        fm0 = _rad_ops_to_a2m_opl(inst.operators[0], inst.operators[1], inst.feedback[0], c0)
        fm1 = _rad_ops_to_a2m_opl(inst.operators[2], inst.operators[3], inst.feedback[1], c1)
        return cls(name=inst.name[:31], fm_data=fm0, fm_data_4op=fm1, magic=SBI_MAGIC_4OP)

    def to_bytes(self) -> bytes:
        """Serialize this patch to Sound Blaster ``.sbi`` bytes (52B for 2-op, 60B+ for 4-op)."""
        if not isinstance(self.fm_data, A2MFMOPLData):
            raise FormatError(f"Expected A2MFMOPLData for fm_data, got {type(self.fm_data).__name__}.")
        try:
            fm0_b = self.fm_data.to_bytes()
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        magic = SBI_MAGIC_4OP if self.fm_data_4op is not None else (
            self.magic if self.magic in (SBI_MAGIC, SBI_MAGIC_2OP) else SBI_MAGIC
        )
        name_bytes = _encode_fixed_cstr(self.name, 32, name="SBIInstrument.name")
        if self.fm_data_4op is not None:
            if not isinstance(self.fm_data_4op, A2MFMOPLData):
                raise FormatError(f"Expected A2MFMOPLData for fm_data_4op, got {type(self.fm_data_4op).__name__}.")
            try:
                fm1_b = self.fm_data_4op.to_bytes()
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            if not isinstance(self.extra_bytes, bytes):
                raise FormatError(f"Expected bytes for extra_bytes, got {type(self.extra_bytes).__name__}.")
            pad = self.extra_bytes if self.extra_bytes else b"\x00\x00"
            return magic + name_bytes + fm0_b + fm1_b + pad
        perc = validate_format_int(self.perc_voice, min_value=0, max_value=255, name="SBIInstrument.perc_voice")
        tr = validate_format_int(self.transpose, min_value=-128, max_value=127, name="SBIInstrument.transpose")
        if not isinstance(self.reserved, bytes) or len(self.reserved) > 3:
            raise FormatError("SBIInstrument.reserved must be bytes of length 0..3.")
        if not isinstance(self.extra_bytes, bytes):
            raise FormatError(f"Expected bytes for extra_bytes, got {type(self.extra_bytes).__name__}.")
        res = (self.reserved + b"\x00\x00\x00")[:3]
        return magic + name_bytes + fm0_b + bytes((perc, tr & 0xFF)) + res + self.extra_bytes

    def save(self, target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> None:
        """Write this ``.sbi`` patch to a filesystem path or writable binary stream."""
        _io.write(target, self.to_bytes())

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> SBIInstrument:
        """Parse an :class:`SBIInstrument` from in-memory ``.sbi`` bytes (including compressed containers)."""
        from ..instruments import _unwrap_instrument_bytes

        return parse_sbi(
            _unwrap_instrument_bytes(
                data,
                filename=filename,
                max_decompressed_bytes=max_decompressed_bytes,
                max_input_bytes=max_input_bytes,
            )
        )

    @classmethod
    def from_file(
        cls,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> SBIInstrument:
        """Load an :class:`SBIInstrument` from a path or readable binary stream (including compressed containers)."""
        from ..instruments import _read_instrument_source_bytes

        raw, _, _ = _read_instrument_source_bytes(
            source,
            filename=filename,
            max_decompressed_bytes=max_decompressed_bytes,
            max_raw_bytes=max_input_bytes,
        )
        return parse_sbi(raw)


@dataclass(slots=True)
class IBKBank:
    """Honest format-native Sound Blaster OPL2 128-instrument bank (``.ibk``, 3204 bytes)."""

    instruments: list[SBIInstrument] = field(
        default_factory=lambda: [SBIInstrument() for _ in range(IBK_INSTRUMENT_COUNT)]
    )

    def __post_init__(self) -> None:
        if not isinstance(self.instruments, list) or len(self.instruments) != IBK_INSTRUMENT_COUNT:
            raise ValueError(f"IBKBank requires exactly {IBK_INSTRUMENT_COUNT} SBIInstrument entries.")
        for i, inst in enumerate(self.instruments):
            if not isinstance(inst, SBIInstrument):
                raise TypeError(f"Expected SBIInstrument at instruments[{i}], got {type(inst).__name__}.")
            if inst.is_4op:
                raise ValueError(f"IBKBank supports only 2-op OPL2 instruments (instruments[{i}] is 4-op).")

    def __len__(self) -> int:
        return len(self.instruments)

    def __iter__(self) -> Iterator[SBIInstrument]:
        return iter(self.instruments)

    @overload
    def __getitem__(self, index: int) -> SBIInstrument: ...

    @overload
    def __getitem__(self, index: slice) -> list[SBIInstrument]: ...

    def __getitem__(self, index: int | slice) -> SBIInstrument | list[SBIInstrument]:
        return self.instruments[index]

    @overload
    def __setitem__(self, index: int, value: SBIInstrument) -> None: ...

    @overload
    def __setitem__(self, index: slice, value: list[SBIInstrument]) -> None: ...

    def __setitem__(self, index: int | slice, value: SBIInstrument | list[SBIInstrument]) -> None:
        if isinstance(index, slice):
            if not isinstance(value, (list, tuple)):
                raise TypeError(f"Expected a sequence of SBIInstrument for slice assignment, got {type(value).__name__}.")
            target_len = len(range(*index.indices(len(self.instruments))))
            if len(value) != target_len:
                raise ValueError(
                    f"IBKBank must stay fixed at {IBK_INSTRUMENT_COUNT} instruments "
                    f"(slice length {target_len} != replacement length {len(value)})."
                )
            for i, item in enumerate(value):
                if not isinstance(item, SBIInstrument):
                    raise TypeError(f"Expected SBIInstrument at replacement[{i}], got {type(item).__name__}.")
                if item.is_4op:
                    raise ValueError(f"IBKBank supports only 2-op OPL2 instruments (replacement[{i}] is 4-op).")
            self.instruments[index] = list(value)
            return
        if not isinstance(value, SBIInstrument):
            raise TypeError(f"Expected SBIInstrument, got {type(value).__name__}.")
        if value.is_4op:
            raise ValueError("IBKBank supports only 2-op OPL2 instruments (4-op SBIInstrument is unsupported).")
        self.instruments[index] = value

    def to_bytes(self) -> bytes:
        """Serialize this bank to the canonical 3204-byte ``IBK\\x1a`` format."""
        if len(self.instruments) != IBK_INSTRUMENT_COUNT:
            raise FormatError(f"IBKBank requires exactly {IBK_INSTRUMENT_COUNT} instruments, got {len(self.instruments)}.")
        out = bytearray(IBK_MAGIC)
        for i, inst in enumerate(self.instruments):
            if not isinstance(inst, SBIInstrument):
                raise FormatError(f"Expected SBIInstrument at instruments[{i}], got {type(inst).__name__}.")
            if inst.is_4op:
                raise FormatError(f"IBKBank supports only 2-op OPL2 instruments (instruments[{i}] is 4-op).")
            if not isinstance(inst.fm_data, A2MFMOPLData):
                raise FormatError(f"Expected A2MFMOPLData at instruments[{i}].fm_data.")
            try:
                fm_b = inst.fm_data.to_bytes()
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            perc = validate_format_int(inst.perc_voice, min_value=0, max_value=255, name=f"instruments[{i}].perc_voice")
            tr = validate_format_int(inst.transpose, min_value=-128, max_value=127, name=f"instruments[{i}].transpose")
            if not isinstance(inst.reserved, bytes) or len(inst.reserved) > 3:
                raise FormatError(f"instruments[{i}].reserved must be bytes of length 0..3.")
            res = (inst.reserved + b"\x00\x00\x00")[:3]
            out.extend(fm_b)
            out.append(perc)
            out.append(tr & 0xFF)
            out.extend(res)
        for i, inst in enumerate(self.instruments):
            # Validate full name for Latin-1 and NULs before truncating to 8 visible characters + NUL
            name_raw = _encode_fixed_cstr(inst.name, 8, name=f"IBK instrument[{i}] name") + b"\x00"
            out.extend(name_raw)
        return bytes(out)

    def save(self, target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO) -> None:
        """Write this ``.ibk`` bank to a filesystem path or writable binary stream."""
        _io.write(target, self.to_bytes())

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> IBKBank:
        """Parse an :class:`IBKBank` from in-memory ``.ibk`` bytes (including compressed containers)."""
        from ..instruments import _unwrap_instrument_bytes

        return parse_ibk(
            _unwrap_instrument_bytes(
                data,
                filename=filename,
                max_decompressed_bytes=max_decompressed_bytes,
                max_input_bytes=max_input_bytes,
            )
        )

    @classmethod
    def from_file(
        cls,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
        max_decompressed_bytes: int = 64 * 1024 * 1024,
        max_input_bytes: int = 64 * 1024 * 1024,
    ) -> IBKBank:
        """Load an :class:`IBKBank` from a path or readable binary stream (including compressed containers)."""
        from ..instruments import _read_instrument_source_bytes

        raw, _, _ = _read_instrument_source_bytes(
            source,
            filename=filename,
            max_decompressed_bytes=max_decompressed_bytes,
            max_raw_bytes=max_input_bytes,
        )
        return parse_ibk(raw)


def is_damaged_sbi(data: bytes, filename: str = "") -> bool:
    del filename
    return data.startswith(_SBI_ALL_MAGICS)


def is_valid_sbi(data: bytes, filename: str = "") -> bool:
    del filename
    if not data.startswith(_SBI_ALL_MAGICS):
        return False
    if data.startswith(SBI_MAGIC_4OP):
        return len(data) >= 58
    return len(data) >= 47


def parse_sbi(data: bytes) -> SBIInstrument:
    """Parse a Sound Blaster ``.sbi`` (2-op ``SBI\\x1a``/``2OP\\x1a`` or 4-op ``4OP\\x1a``) patch."""
    if len(data) < 4:
        raise TruncatedDataError("Truncated .sbi header (expected at least 4 bytes).")
    magic = data[:4]
    if magic not in _SBI_ALL_MAGICS:
        raise FormatError(f"Invalid .sbi signature {magic!r} (expected b'SBI\\x1a', b'2OP\\x1a', or b'4OP\\x1a').")
    if magic == SBI_MAGIC_4OP:
        if len(data) < 58:
            raise TruncatedDataError(f"Truncated 4-op .sbi file ({len(data)} bytes; expected >= 58).")
        name = _decode_fixed_cstr(data[4:36])
        fm0 = A2MFMOPLData.from_bytes(data[36:47])
        fm1 = A2MFMOPLData.from_bytes(data[47:58])
        return SBIInstrument(name=name, fm_data=fm0, fm_data_4op=fm1, extra_bytes=data[58:], magic=magic)

    if len(data) < 47:
        raise TruncatedDataError(f"Truncated 2-op .sbi file ({len(data)} bytes; expected >= 47).")
    name = _decode_fixed_cstr(data[4:36])
    fm0 = A2MFMOPLData.from_bytes(data[36:47])
    perc_voice = data[47] if len(data) >= 48 else 0
    t_raw = data[48] if len(data) >= 49 else 0
    transpose = t_raw - 256 if t_raw >= 128 else t_raw
    reserved = data[49:52] if len(data) > 49 else b""
    extra = data[52:] if len(data) > 52 else b""
    return SBIInstrument(
        name=name,
        fm_data=fm0,
        perc_voice=perc_voice,
        transpose=transpose,
        reserved=reserved,
        extra_bytes=extra,
        magic=SBI_MAGIC if magic == _SBI_QUIRK_MAGIC else magic,
    )


def probe_sbi(path: str, data: bytes) -> InstrumentProbeResult:
    """Inspect a Sound Blaster ``.sbi`` payload without raising on corruption."""
    if not data.startswith(_SBI_ALL_MAGICS):
        return InstrumentProbeResult(
            path=path,
            detected_format="sbi",
            supported=False,
            loader="SBIInstrument",
            warnings=(),
            errors=("Missing .sbi signature ('SBI\\x1a', '2OP\\x1a', or '4OP\\x1a').",),
            metadata={},
        )
    try:
        inst = parse_sbi(data)
    except FormatError as exc:
        return InstrumentProbeResult(
            path=path,
            detected_format="sbi",
            supported=False,
            loader="SBIInstrument",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    return InstrumentProbeResult(
        path=path,
        detected_format="sbi",
        supported=True,
        loader="SBIInstrument",
        warnings=(),
        errors=(),
        metadata={"name": inst.name, "is_4op": inst.is_4op, "perc_voice": inst.perc_voice},
    )


def is_damaged_ibk(data: bytes, filename: str = "") -> bool:
    del filename
    return data.startswith(IBK_MAGIC)


def is_valid_ibk(data: bytes, filename: str = "") -> bool:
    del filename
    return data.startswith(IBK_MAGIC) and len(data) >= _IBK_TOTAL_BYTES


def parse_ibk(data: bytes) -> IBKBank:
    """Parse a Sound Blaster 128-instrument OPL2 ``.ibk`` bank (3204 bytes)."""
    if len(data) < 4:
        raise TruncatedDataError("Truncated .ibk header (expected at least 4 bytes).")
    if not data.startswith(IBK_MAGIC):
        raise FormatError(f"Invalid .ibk signature {data[:4]!r} (expected b'IBK\\x1a').")
    if len(data) < _IBK_TOTAL_BYTES:
        raise TruncatedDataError(f"Truncated .ibk bank ({len(data)} bytes; expected {_IBK_TOTAL_BYTES}).")

    instruments: list[SBIInstrument] = []
    name_base = 4 + IBK_INSTRUMENT_COUNT * 16
    for idx in range(IBK_INSTRUMENT_COUNT):
        rec_off = 4 + idx * 16
        fm = A2MFMOPLData.from_bytes(data[rec_off : rec_off + 11])
        perc_voice = data[rec_off + 11]
        t_raw = data[rec_off + 12]
        transpose = t_raw - 256 if t_raw >= 128 else t_raw
        reserved = data[rec_off + 13 : rec_off + 16]
        name_off = name_base + idx * 9
        name = _decode_fixed_cstr(data[name_off : name_off + 9])
        instruments.append(
            SBIInstrument(
                name=name,
                fm_data=fm,
                perc_voice=perc_voice,
                transpose=transpose,
                reserved=reserved,
            )
        )
    return IBKBank(instruments=instruments)


def probe_ibk(path: str, data: bytes) -> InstrumentProbeResult:
    """Inspect a Sound Blaster ``.ibk`` bank without raising on corruption."""
    if not data.startswith(IBK_MAGIC):
        return InstrumentProbeResult(
            path=path,
            detected_format="ibk",
            supported=False,
            loader="IBKBank",
            warnings=(),
            errors=("Missing .ibk signature ('IBK\\x1a').",),
            metadata={},
        )
    try:
        bank = parse_ibk(data)
    except FormatError as exc:
        return InstrumentProbeResult(
            path=path,
            detected_format="ibk",
            supported=False,
            loader="IBKBank",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    non_empty = sum(1 for inst in bank.instruments if inst.name or not inst.fm_data.is_zero())
    return InstrumentProbeResult(
        path=path,
        detected_format="ibk",
        supported=True,
        loader="IBKBank",
        warnings=(),
        errors=(),
        metadata={"instrument_count": len(bank.instruments), "non_empty_count": non_empty},
    )
