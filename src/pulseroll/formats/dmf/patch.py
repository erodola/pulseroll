"""Standalone DefleMask preset (``.dmp`` v1–v11) probe, parser, and serializer."""

from __future__ import annotations

from ..._binary import BinaryReader, BinaryWriter
from ..._validation import validate_format_int
from ...errors import FormatError, TruncatedDataError
from ...instruments import InstrumentProbeResult
from .instruments import (
    DMFC64Params,
    DMFFMOperator,
    DMFFMParams,
    DMFGBParams,
    DMFInstrument,
    DMFMacro,
    validate_c64_params,
)
from .systems import (
    DMF_SYSTEM_ARCADE,
    DMF_SYSTEM_C64_6581,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_GENESIS_EXT,
    DMF_SYSTEM_MSX2,
    DMF_SYSTEM_NEOGEO,
    DMF_SYSTEM_NEOGEO_EXT,
    DMF_SYSTEM_NES,
    DMF_SYSTEM_NES_FDS,
    DMF_SYSTEM_NES_VRC7,
    DMF_SYSTEM_PCE,
    DMF_SYSTEM_SMS,
    DMF_SYSTEM_SMS_OPLL,
    DMF_SYSTEM_YMU759,
)

__all__ = [
    "DMP_CANONICAL_VERSION",
    "DMP_SYSTEM_ARCADE",
    "DMP_SYSTEM_C64",
    "DMP_SYSTEM_GB",
    "DMP_SYSTEM_GENESIS",
    "DMP_SYSTEM_NEOGEO",
    "DMP_SYSTEM_NES",
    "DMP_SYSTEM_PCE",
    "DMP_SYSTEM_SMS",
    "DMP_SYSTEM_YMU759",
    "dmf_system_id_to_dmp_system",
    "is_valid_dmp",
    "parse_dmp",
    "probe_dmp",
    "serialize_dmp",
]

DMP_CANONICAL_VERSION = 11

DMP_SYSTEM_YMU759 = 1
DMP_SYSTEM_GENESIS = 2
DMP_SYSTEM_SMS = 3
DMP_SYSTEM_GB = 4
DMP_SYSTEM_PCE = 5
DMP_SYSTEM_NES = 6
DMP_SYSTEM_C64 = 7
DMP_SYSTEM_ARCADE = 8
DMP_SYSTEM_NEOGEO = 9

_VALID_DMP_SYSTEMS = frozenset({1, 2, 3, 4, 5, 6, 7, 8, 9, 0x17})
_EXTENDED_TO_DMP_SYSTEM: dict[int, int] = {
    DMF_SYSTEM_GENESIS_EXT: DMP_SYSTEM_GENESIS,
    DMF_SYSTEM_SMS_OPLL: DMP_SYSTEM_SMS,
    DMF_SYSTEM_NES_FDS: DMP_SYSTEM_NES,
    DMF_SYSTEM_NES_VRC7: DMP_SYSTEM_NES,
    DMF_SYSTEM_C64_6581: DMP_SYSTEM_C64,
    DMF_SYSTEM_NEOGEO_EXT: DMP_SYSTEM_NEOGEO,
    DMF_SYSTEM_MSX2: DMP_SYSTEM_SMS,
}
_DMP_SYSTEM_NAMES: dict[int, str] = {
    1: "YMU759",
    2: "Genesis",
    3: "SMS",
    4: "Game Boy",
    5: "PC Engine",
    6: "NES",
    7: "C64",
    0x17: "C64",
    8: "Arcade",
    9: "Neo Geo",
}


def dmf_system_id_to_dmp_system(system_id: int) -> int:
    """Map a ``.dmf`` song ``system_id`` to the corresponding ``.dmp`` v11 system byte."""
    mapping = {
        DMF_SYSTEM_YMU759: DMP_SYSTEM_YMU759,
        DMF_SYSTEM_GENESIS: DMP_SYSTEM_GENESIS,
        DMF_SYSTEM_GENESIS_EXT: DMP_SYSTEM_GENESIS,
        DMF_SYSTEM_SMS: DMP_SYSTEM_SMS,
        DMF_SYSTEM_SMS_OPLL: DMP_SYSTEM_SMS,
        DMF_SYSTEM_GB: DMP_SYSTEM_GB,
        DMF_SYSTEM_PCE: DMP_SYSTEM_PCE,
        DMF_SYSTEM_NES: DMP_SYSTEM_NES,
        DMF_SYSTEM_NES_FDS: DMP_SYSTEM_NES,
        DMF_SYSTEM_NES_VRC7: DMP_SYSTEM_NES,
        DMF_SYSTEM_C64_6581: DMP_SYSTEM_C64,
        DMF_SYSTEM_C64_8580: DMP_SYSTEM_C64,
        DMF_SYSTEM_ARCADE: DMP_SYSTEM_ARCADE,
        DMF_SYSTEM_NEOGEO: DMP_SYSTEM_NEOGEO,
        DMF_SYSTEM_NEOGEO_EXT: DMP_SYSTEM_NEOGEO,
        DMF_SYSTEM_MSX2: DMP_SYSTEM_SMS,
    }
    return mapping.get(system_id, DMP_SYSTEM_GENESIS)


def _infer_dmp_system(inst: DMFInstrument) -> int:
    if inst.dmp_system is not None:
        return inst.dmp_system
    if inst.c64 is not None:
        return DMP_SYSTEM_C64
    if inst.gb is not None:
        return DMP_SYSTEM_GB
    if inst.mode == 1:
        return DMP_SYSTEM_GENESIS
    return DMP_SYSTEM_NES


def _read_dmp_macro(r: BinaryReader, version: int, *, read_mode: bool = False) -> DMFMacro:
    length = r.read_u8()
    if length > 127:
        raise FormatError(f"DMP macro length {length} exceeds maximum (127).")
    vals = [r.read_i32le() if version > 5 else r.read_u8() for _ in range(length)]
    loop = r.read_u8() if length > 0 else 255
    if length > 0 and loop != 255 and loop >= length:
        raise FormatError(f"DMP macro loop {loop} out of range (0..{length - 1} or 255).")
    mode = 0
    if read_mode and version > 8:
        mode = r.read_u8()
        if mode not in (0, 1):
            raise FormatError(f"DMP arpeggio macro mode {mode} out of range (0..1).")
    return DMFMacro(values=vals, loop=loop, mode=mode)


def _write_dmp_macro(w: BinaryWriter, macro: DMFMacro, *, write_mode: bool = False) -> None:
    if not isinstance(macro, DMFMacro):
        raise FormatError(f"Expected DMFMacro, got {type(macro).__name__}.")
    if not isinstance(macro.values, (list, tuple)):
        raise FormatError(f"Expected list of int for DMFMacro.values, got {type(macro.values).__name__}.")
    if len(macro.values) > 127:
        raise FormatError(f"DMP macro length {len(macro.values)} exceeds maximum (127).")
    w.write_u8(len(macro.values))
    for v in macro.values:
        w.write_i32le(validate_format_int(v, min_value=-0x80000000, max_value=0x7FFFFFFF, name="macro.values[]"))
    if macro.values:
        loop_val = validate_format_int(macro.loop, min_value=0, max_value=255, name="macro.loop")
        if loop_val != 255 and loop_val >= len(macro.values):
            raise FormatError(f"DMP macro loop {loop_val} out of range (0..{len(macro.values) - 1} or 255).")
        w.write_u8(loop_val)
    if write_mode:
        w.write_u8(validate_format_int(macro.mode, min_value=0, max_value=1, name="arp_macro.mode"))


def parse_dmp(data: bytes, *, strict_eof: bool = True) -> DMFInstrument:
    """Parse a standalone DefleMask ``.dmp`` (v1..v11) preset."""
    if len(data) < 3:
        raise TruncatedDataError("Truncated .dmp file (expected at least 3 bytes).")
    r = BinaryReader(data)
    version = r.read_u8()
    if version < 1 or version > 11:
        raise FormatError(f"Unsupported .dmp version {version} (supported: 1..11).")

    sys_id = 0
    if version >= 11:
        sys_id = r.read_u8()
        if sys_id not in _VALID_DMP_SYSTEMS:
            raise FormatError(f"Unknown .dmp v11 system code 0x{sys_id:02X}.")

    mode = 1
    if version > 1:
        mode = r.read_u8()
        if mode not in (0, 1):
            raise FormatError(f"Invalid .dmp instrument mode {mode} (expected 0=STD or 1=FM).")

    if mode == 1:
        if version < 10:
            if version > 1:
                if len(data) == 51:
                    _ = r.read_u8()
                    op_count = 4
                else:
                    op_count = 4 if r.read_u8() else 2
            else:
                if len(data) == 49:
                    _ = r.read_u8()
                    op_count = 4
                else:
                    op_count = 2 if r.read_u8() else 4
        else:
            op_count = 4

        fms = r.read_u8() if version > 1 else 0
        fb = r.read_u8()
        alg = r.read_u8()
        ams = r.read_u8() if sys_id != DMP_SYSTEM_YMU759 else 0

        if alg > 7 or fb > 7 or fms > 7 or ams > 3:
            raise FormatError("FM global parameters out of hardware range.")

        opll_preset = 0
        ops: list[DMFFMOperator] = []
        for j in range(op_count):
            mult = r.read_u8()
            tl = r.read_u8()
            ar = r.read_u8()
            dr = r.read_u8()
            sl = r.read_u8()
            rr = r.read_u8()
            am = r.read_u8()
            if mult > 15 or tl > 127 or ar > 31 or dr > 31 or sl > 15 or rr > 15 or am > 1:
                raise FormatError("FM operator parameters out of hardware range.")
            if sys_id == DMP_SYSTEM_YMU759:
                ws = r.read_u8()
                ksl = r.read_u8()
                vib = r.read_u8()
                egt = r.read_u8()
                sus = r.read_u8()
                ksr = r.read_u8()
                dvb = r.read_u8()
                dam = r.read_u8()
                ops.append(
                    DMFFMOperator(
                        am=am, ar=ar, dr=dr, mult=mult, rr=rr, sl=sl, tl=tl,
                        ws=ws, ksl=ksl, vib=vib, egt=egt, sus=sus, ksr=ksr, dvb=dvb, dam=dam,
                    )
                )
            elif sys_id in (DMP_SYSTEM_SMS, DMP_SYSTEM_NES):
                ksr = 1 if r.read_u8() else 0
                vib_byte = r.read_u8()
                if j == 0:
                    opll_preset = (vib_byte >> 4) & 0x0F
                vib = 1 if (vib_byte & 0x0F) else 0
                ksl = 1 if r.read_u8() else 0
                ssg_eg = r.read_u8()
                ops.append(
                    DMFFMOperator(
                        am=am, ar=ar, dr=dr, mult=mult, rr=rr, sl=sl, tl=tl,
                        ksr=ksr, vib=vib, ksl=ksl, ssg_eg=ssg_eg,
                    )
                )
            else:
                rs = r.read_u8()
                dt_raw = r.read_u8()
                dt2 = (dt_raw >> 4) & 0x0F
                dt = dt_raw & 0x0F
                d2r = r.read_u8()
                ssg_eg = r.read_u8()
                if rs > 3 or d2r > 31:
                    raise FormatError("OPN/OPM operator RS/D2R out of hardware range.")
                ops.append(
                    DMFFMOperator(
                        am=am, ar=ar, dr=dr, mult=mult, rr=rr, sl=sl, tl=tl,
                        rs=rs, dt=dt, dt2=dt2, d2r=d2r, ssg_eg=ssg_eg,
                    )
                )
        while len(ops) < 4:
            ops.append(DMFFMOperator())

        if strict_eof and r.remaining != 0:
            raise FormatError(f"Unexpected trailing bytes ({r.remaining}) in .dmp payload.")

        return DMFInstrument(
            name="",
            mode=1,
            fm=DMFFMParams(alg=alg, fb=fb, fms=fms, ams=ams, opll_preset=opll_preset, operators=ops),
            dmp_system=sys_id if version >= 11 else None,
        )

    # STD instrument (mode == 0)
    vol_macro = DMFMacro() if sys_id == DMP_SYSTEM_GB else _read_dmp_macro(r, version)
    arp_macro = _read_dmp_macro(r, version, read_mode=True)
    duty_macro = _read_dmp_macro(r, version)
    wave_macro = _read_dmp_macro(r, version)

    c64: DMFC64Params | None = None
    gb: DMFGBParams | None = None
    if sys_id in (DMP_SYSTEM_C64, 0x17):
        tri_on = bool(r.read_u8())
        saw_on = bool(r.read_u8())
        pulse_on = bool(r.read_u8())
        noise_on = bool(r.read_u8())
        attack = r.read_u8()
        decay = r.read_u8()
        sustain = r.read_u8()
        release = r.read_u8()
        duty = r.read_u8()
        ring_mod = bool(r.read_u8())
        osc_sync = bool(r.read_u8())
        to_filter = bool(r.read_u8())
        vol_is_cutoff = bool(r.read_i32le() if version < 7 else r.read_u8())
        init_filter = bool(r.read_u8())
        resonance = r.read_u8()
        cutoff = r.read_u8()
        hp = bool(r.read_u8())
        bp = bool(r.read_u8())
        lp = bool(r.read_u8())
        ch3_off = bool(r.read_u8())
        c64 = DMFC64Params(
            tri_on=tri_on,
            saw_on=saw_on,
            pulse_on=pulse_on,
            noise_on=noise_on,
            attack=min(15, attack),
            decay=min(15, decay),
            sustain=min(15, sustain),
            release=min(15, release),
            duty=min(100, duty),
            ring_mod=ring_mod,
            osc_sync=osc_sync,
            to_filter=to_filter,
            vol_is_cutoff=vol_is_cutoff,
            init_filter=init_filter,
            resonance=min(15, resonance),
            cutoff=min(100, cutoff),
            hp=hp,
            bp=bp,
            lp=lp,
            ch3_off=ch3_off,
        )
    elif sys_id == DMP_SYSTEM_GB:
        env_vol = r.read_u8()
        env_dir = r.read_u8()
        env_len = r.read_u8()
        sound_len = r.read_u8()
        if env_vol > 15 or env_dir > 1 or env_len > 7 or sound_len > 64:
            raise FormatError(
                f"DMP Game Boy parameters out of hardware range "
                f"(env_vol={env_vol}, env_dir={env_dir}, env_len={env_len}, sound_len={sound_len})."
            )
        gb = DMFGBParams(
            env_vol=env_vol,
            env_dir=env_dir,
            env_len=env_len,
            sound_len=sound_len,
        )

    if strict_eof and r.remaining != 0:
        raise FormatError(f"Unexpected trailing bytes ({r.remaining}) in .dmp payload.")

    return DMFInstrument(
        name="",
        mode=0,
        vol_macro=vol_macro,
        arp_macro=arp_macro,
        duty_macro=duty_macro,
        wave_macro=wave_macro,
        c64=c64,
        gb=gb,
        dmp_system=sys_id if version >= 11 else None,
    )


def serialize_dmp(inst: DMFInstrument, *, system: int | None = None) -> bytes:
    """Serialize a :class:`DMFInstrument` to canonical DefleMask v11 ``.dmp`` bytes."""
    if not isinstance(inst, DMFInstrument):
        raise TypeError(f"Expected DMFInstrument, got {type(inst).__name__}.")
    mode = validate_format_int(inst.mode, min_value=0, max_value=1, name="DMFInstrument.mode")
    if system is None:
        sys_id = _infer_dmp_system(inst)
    else:
        raw_sys = validate_format_int(system, min_value=1, max_value=0xFF, name="system")
        if raw_sys in _VALID_DMP_SYSTEMS:
            sys_id = raw_sys
        elif raw_sys in _EXTENDED_TO_DMP_SYSTEM:
            sys_id = _EXTENDED_TO_DMP_SYSTEM[raw_sys]
        else:
            raise FormatError(f"Unsupported .dmp v11 system code 0x{raw_sys:02X}.")
        # Prevent silent data loss when explicit system conflicts with attached chip-specific blocks
        if mode == 0 and inst.c64 is not None and sys_id not in (DMP_SYSTEM_C64, 0x17):
            raise FormatError(
                f"DMFInstrument carries C64 parameters, which would be dropped under system=0x{sys_id:02X}; "
                "use DMF_SYSTEM_C64_8580 / DMF_SYSTEM_C64_6581 or clear inst.c64 first."
            )
        if mode == 0 and inst.gb is not None and sys_id != DMP_SYSTEM_GB:
            raise FormatError(
                f"DMFInstrument carries Game Boy parameters, which would be dropped under system=0x{sys_id:02X}; "
                "use DMF_SYSTEM_GB or clear inst.gb first."
            )
    if sys_id not in _VALID_DMP_SYSTEMS:
        raise FormatError(f"Unsupported .dmp v11 system code 0x{sys_id:02X}.")

    w = BinaryWriter()
    w.write_u8(DMP_CANONICAL_VERSION)
    w.write_u8(sys_id)
    w.write_u8(mode)

    if mode == 1:
        fm = inst.fm if inst.fm is not None else DMFFMParams()
        if not isinstance(fm, DMFFMParams):
            raise FormatError(f"Expected DMFFMParams for DMFInstrument.fm, got {type(fm).__name__}.")
        if not isinstance(fm.operators, (list, tuple)):
            raise FormatError(f"Expected list of DMFFMOperator for fm.operators, got {type(fm.operators).__name__}.")
        w.write_u8(validate_format_int(fm.fms, min_value=0, max_value=7, name="fm.fms"))
        w.write_u8(validate_format_int(fm.fb, min_value=0, max_value=7, name="fm.fb"))
        w.write_u8(validate_format_int(fm.alg, min_value=0, max_value=7, name="fm.alg"))
        if sys_id != DMP_SYSTEM_YMU759:
            w.write_u8(validate_format_int(fm.ams, min_value=0, max_value=3, name="fm.ams"))
        ops = (list(fm.operators) + [DMFFMOperator() for _ in range(4)])[:4]
        for j, op in enumerate(ops):
            if not isinstance(op, DMFFMOperator):
                raise FormatError(f"Expected DMFFMOperator at fm.operators[{j}], got {type(op).__name__}.")
            w.write_u8(validate_format_int(op.mult, min_value=0, max_value=15, name="op.mult"))
            w.write_u8(validate_format_int(op.tl, min_value=0, max_value=127, name="op.tl"))
            w.write_u8(validate_format_int(op.ar, min_value=0, max_value=31, name="op.ar"))
            w.write_u8(validate_format_int(op.dr, min_value=0, max_value=31, name="op.dr"))
            w.write_u8(validate_format_int(op.sl, min_value=0, max_value=15, name="op.sl"))
            w.write_u8(validate_format_int(op.rr, min_value=0, max_value=15, name="op.rr"))
            w.write_u8(validate_format_int(op.am, min_value=0, max_value=1, name="op.am"))
            if sys_id == DMP_SYSTEM_YMU759:
                w.write_u8(validate_format_int(op.ws, min_value=0, max_value=255, name="op.ws"))
                w.write_u8(validate_format_int(op.ksl, min_value=0, max_value=255, name="op.ksl"))
                w.write_u8(validate_format_int(op.vib, min_value=0, max_value=255, name="op.vib"))
                w.write_u8(validate_format_int(op.egt, min_value=0, max_value=255, name="op.egt"))
                w.write_u8(validate_format_int(op.sus, min_value=0, max_value=255, name="op.sus"))
                w.write_u8(validate_format_int(op.ksr, min_value=0, max_value=255, name="op.ksr"))
                w.write_u8(validate_format_int(op.dvb, min_value=0, max_value=255, name="op.dvb"))
                w.write_u8(validate_format_int(op.dam, min_value=0, max_value=255, name="op.dam"))
            elif sys_id in (DMP_SYSTEM_SMS, DMP_SYSTEM_NES):
                opll_p = validate_format_int(fm.opll_preset, min_value=0, max_value=15, name="fm.opll_preset")
                w.write_u8(1 if op.ksr else 0)
                vib_byte = ((opll_p & 0x0F) << 4) | (1 if op.vib else 0) if j == 0 else (1 if op.vib else 0)
                w.write_u8(vib_byte)
                w.write_u8(1 if op.ksl else 0)
                w.write_u8(validate_format_int(op.ssg_eg, min_value=0, max_value=255, name="op.ssg_eg"))
            else:
                w.write_u8(validate_format_int(op.rs, min_value=0, max_value=3, name="op.rs"))
                dt = validate_format_int(op.dt, min_value=0, max_value=15, name="op.dt")
                dt2 = validate_format_int(op.dt2, min_value=0, max_value=15, name="op.dt2")
                w.write_u8((dt2 << 4) | dt)
                w.write_u8(validate_format_int(op.d2r, min_value=0, max_value=31, name="op.d2r"))
                w.write_u8(validate_format_int(op.ssg_eg, min_value=0, max_value=255, name="op.ssg_eg"))
        return w.to_bytes()

    if sys_id != DMP_SYSTEM_GB:
        _write_dmp_macro(w, inst.vol_macro)
    _write_dmp_macro(w, inst.arp_macro, write_mode=True)
    _write_dmp_macro(w, inst.duty_macro)
    _write_dmp_macro(w, inst.wave_macro)

    if sys_id in (DMP_SYSTEM_C64, 0x17):
        c64 = inst.c64 if inst.c64 is not None else DMFC64Params()
        if not isinstance(c64, DMFC64Params):
            raise FormatError(f"Expected DMFC64Params for DMFInstrument.c64, got {type(c64).__name__}.")
        try:
            validate_c64_params(c64)
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        w.write_u8(1 if c64.tri_on else 0)
        w.write_u8(1 if c64.saw_on else 0)
        w.write_u8(1 if c64.pulse_on else 0)
        w.write_u8(1 if c64.noise_on else 0)
        w.write_u8(c64.attack)
        w.write_u8(c64.decay)
        w.write_u8(c64.sustain)
        w.write_u8(c64.release)
        w.write_u8(c64.duty)
        w.write_u8(1 if c64.ring_mod else 0)
        w.write_u8(1 if c64.osc_sync else 0)
        w.write_u8(1 if c64.to_filter else 0)
        w.write_u8(1 if c64.vol_is_cutoff else 0)
        w.write_u8(1 if c64.init_filter else 0)
        w.write_u8(c64.resonance)
        w.write_u8(c64.cutoff)
        w.write_u8(1 if c64.hp else 0)
        w.write_u8(1 if c64.bp else 0)
        w.write_u8(1 if c64.lp else 0)
        w.write_u8(1 if c64.ch3_off else 0)
    elif sys_id == DMP_SYSTEM_GB:
        gb = inst.gb if inst.gb is not None else DMFGBParams()
        if not isinstance(gb, DMFGBParams):
            raise FormatError(f"Expected DMFGBParams for DMFInstrument.gb, got {type(gb).__name__}.")
        w.write_u8(validate_format_int(gb.env_vol, min_value=0, max_value=15, name="gb.env_vol"))
        w.write_u8(validate_format_int(gb.env_dir, min_value=0, max_value=1, name="gb.env_dir"))
        w.write_u8(validate_format_int(gb.env_len, min_value=0, max_value=7, name="gb.env_len"))
        w.write_u8(validate_format_int(gb.sound_len, min_value=0, max_value=64, name="gb.sound_len"))

    return w.to_bytes()


def is_valid_dmp(data: bytes, filename: str = "") -> bool:
    if len(data) < 3 or data[0] < 1 or data[0] > 11:
        return False
    # For headerless unnamed buffers, require strict v11 + exact EOF + hardware range check
    # so random binary files do not false-positive as .dmp.
    has_ext = filename.lower().endswith(".dmp")
    if not has_ext and data[0] != DMP_CANONICAL_VERSION:
        return False
    try:
        parse_dmp(data, strict_eof=True)
    except FormatError:
        return False
    return True


def probe_dmp(path: str, data: bytes) -> InstrumentProbeResult:
    """Inspect a standalone DefleMask ``.dmp`` preset without raising on corruption."""
    try:
        inst = parse_dmp(data, strict_eof=True)
    except FormatError as exc:
        return InstrumentProbeResult(
            path=path,
            detected_format="dmp",
            supported=False,
            loader="DMFInstrument",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    ver = data[0]
    sys_name = _DMP_SYSTEM_NAMES.get(inst.dmp_system, "legacy") if inst.dmp_system is not None else "legacy"
    return InstrumentProbeResult(
        path=path,
        detected_format="dmp",
        supported=True,
        loader="DMFInstrument",
        warnings=(),
        errors=(),
        metadata={
            "version": ver,
            "mode": "fm" if inst.mode == 1 else "std",
            "system": sys_name,
            "system_code": inst.dmp_system,
        },
    )
