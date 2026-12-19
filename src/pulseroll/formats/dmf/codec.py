"""DefleMask (.dmf) binary container codec, probing, and canonical serializer."""

from __future__ import annotations

import dataclasses
import struct
import zlib
from typing import TYPE_CHECKING

from ..._binary import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    BinaryReader,
    BinaryWriter,
    check_alloc_bound,
    decompress_if_zlib,
    peek_magic_prefix,
)
from ..._validation import (
    HEX_DIGITS_UPPER,
    I32_MAX,
    I32_MIN,
    note_to_semitone,
    semitone_to_note,
    validate_bool,
    validate_format_int,
    validate_int,
)
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Subsong, Track
from .instruments import (
    DMFC64Params,
    DMFFMOperator,
    DMFFMParams,
    DMFGBParams,
    DMFInstrument,
    DMFMacro,
    DMFSample,
    DMFWavetable,
    _dmf_wave_i32_decoder,
    validate_c64_params,
)
from .systems import (
    DMF_SYSTEM_C64_6581,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_NES_FDS,
    DMF_SYSTEM_NES_VRC7,
    DMF_SYSTEM_SMS,
    DMF_SYSTEM_SMS_OPLL,
    DMF_SYSTEM_YMU759,
    dmf_scaled_sample_length,
    get_dmf_system,
)

if TYPE_CHECKING:
    from .song import DMFSong

__all__ = [
    "CANONICAL_DMF_VERSION",
    "DMF_MAGIC",
    "MAX_DMF_VERSION",
    "MIN_DMF_VERSION",
    "is_damaged_dmf",
    "is_valid_dmf",
    "load_dmf_into",
    "probe_dmf",
    "serialize_dmf",
]

DMF_MAGIC = b".DelekDefleMask."
MIN_DMF_VERSION = 9    # 0x09 (first version with system byte + 16-bit pattern cells)
MAX_DMF_VERSION = 27   # 0x1B (DefleMask 1.1.7 / 1.2)
CANONICAL_DMF_VERSION = 24  # 0x18 (DefleMask 0.12 / 0.13 / 1.0; auto-upgrades to 25/26/27)

_HEX_DIGITS = HEX_DIGITS_UPPER
_YMU759_HZ: tuple[int, ...] = (248, 200, 100, 50, 25, 20)
_YMU759_META_KEYS: tuple[str, ...] = (
    "vendor",
    "carrier",
    "category",
    "title",
    "author",
    "writer",
    "composer",
    "arranger",
    "copyright",
    "man_group",
    "man_info",
    "created_date",
    "revision_date",
)
_I32_MIN = I32_MIN
_I32_MAX = I32_MAX


def _decode_str(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _read_dmf_string(r: BinaryReader) -> str:
    length = r.read_u8()
    return _decode_str(r.read_bytes(length)) if length else ""


def _write_dmf_string(w: BinaryWriter, text: str, *, field_name: str) -> None:
    if not isinstance(text, str):
        raise FormatError(f"Expected str for {field_name}, got {type(text).__name__}.")
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise FormatError(f"Invalid UTF-8 in DMF {field_name}: {exc}") from exc
    if len(raw) > 255:
        raise FormatError(f"DMF {field_name} exceeds 255 UTF-8 bytes ({len(raw)} bytes).")
    w.write_u8(len(raw))
    w.write_bytes(raw)


def _peek_dmf_header(data: bytes, *, max_bytes: int = 1024) -> tuple[bytes, bool] | None:
    """Return ``(header_prefix, is_compressed)`` or ``None`` if magic is absent."""
    info = peek_magic_prefix(data, DMF_MAGIC, max_bytes=max_bytes)
    if info is None:
        return None
    hdr, compressed = info
    if len(hdr) >= 18 and hdr[17] == DMF_SYSTEM_YMU759 and hdr[16] < 16 and max_bytes < 4096:
        extended = peek_magic_prefix(data, DMF_MAGIC, max_bytes=4096)
        if extended is not None:
            return extended
    return hdr, compressed


def _parse_dmf_header_prefix(hdr: bytes) -> tuple[dict[str, object], str | None]:
    """Validate and extract header fields from a decompressed DefleMask header prefix."""
    metadata: dict[str, object] = {}
    if len(hdr) < 18:
        return metadata, "Truncated DefleMask header (fewer than 18 bytes)."

    version = hdr[16]
    system_id = hdr[17]
    metadata["format_version"] = version
    metadata["system_id"] = system_id

    if version < MIN_DMF_VERSION or version > MAX_DMF_VERSION:
        return (
            metadata,
            f"Unsupported DefleMask format version {version} (supported: {MIN_DMF_VERSION}..{MAX_DMF_VERSION}).",
        )

    sys_info = get_dmf_system(system_id)
    if sys_info is None:
        return metadata, f"Unknown DefleMask system ID 0x{system_id:02X}."

    metadata["system"] = sys_info.name
    metadata["n_channels"] = sys_info.n_channels

    r = BinaryReader(hdr, offset=18)
    try:
        if system_id == DMF_SYSTEM_YMU759 and version < 16:
            strings = [_read_dmf_string(r) for _ in range(13)]
            metadata["title"] = strings[3]
            metadata["author"] = strings[4]
        else:
            metadata["title"] = _read_dmf_string(r)
            metadata["author"] = _read_dmf_string(r)

        if version >= 13:
            r.read_u8()  # highlight_a
            r.read_u8()  # highlight_b

        r.read_u8()  # time_base
        r.read_u8()  # tick_time_1
        r.read_u8()  # tick_time_2
        r.read_u8()  # frames_mode
        r.read_u8()  # custom_hz_enabled
        if version >= 11:
            r.read_bytes(3)  # custom_hz ASCII

        pat_len = r.read_u32le() if version >= 24 else r.read_u8()
        orders_len = r.read_u8()
        if version < 20:
            r.read_u8()  # arp_len
    except TruncatedDataError:
        return metadata, "Truncated DefleMask header before pattern/order dimensions."

    metadata["n_rows"] = pat_len
    metadata["n_orders"] = orders_len
    if pat_len < 1 or pat_len > 256:
        return metadata, f"Invalid DefleMask pattern length {pat_len} (must be 1..256)."
    if orders_len < 1 or orders_len > 127:
        return metadata, f"Invalid DefleMask orders length {orders_len} (must be 1..127)."

    return metadata, None


_MAX_DMF_CELLS = 262_144


def _stream_verify_dmf_zlib_bound(
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> str | None:
    """Verify compressed DMF zlib payload fits within ``max_decompressed_bytes`` in 64 KiB RAM."""
    decompressor = zlib.decompressobj()
    total = 0
    try:
        chunk = decompressor.decompress(data, 65536)
        while True:
            total += len(chunk)
            if total > max_decompressed_bytes:
                return f"Decompressed zlib payload exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
            if not decompressor.unconsumed_tail:
                break
            chunk = decompressor.decompress(decompressor.unconsumed_tail, 65536)
        tail = decompressor.flush()
    except zlib.error as exc:
        return f"Invalid zlib stream: {exc}"
    total += len(tail)
    if total > max_decompressed_bytes:
        return f"Decompressed zlib payload exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
    if not decompressor.eof:
        return "Truncated zlib stream: unexpected end of compressed data."
    return None


def is_valid_dmf(data: bytes) -> bool:
    """Stage-1 header validation for compressed or uncompressed DefleMask ``.dmf`` files."""
    info = _peek_dmf_header(data, max_bytes=1024)
    if info is None:
        return False
    hdr, compressed = info
    _meta, err = _parse_dmf_header_prefix(hdr)
    if err is not None:
        return False
    if compressed and _stream_verify_dmf_zlib_bound(data) is not None:
        return False
    return True


def is_damaged_dmf(data: bytes) -> bool:
    """Stage-2 damaged signature check for truncated/corrupt ``.dmf`` files."""
    return peek_magic_prefix(data, DMF_MAGIC, max_bytes=32) is not None


def probe_dmf(
    path: str,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> ProbeResult:
    """Lightweight probe for a DefleMask ``.dmf`` module using bounded streaming verification."""
    warnings: list[str] = []
    errors: list[str] = []
    metadata: dict[str, object] = {}

    info = _peek_dmf_header(data, max_bytes=1024)
    if info is None:
        errors.append("Missing '.DelekDefleMask.' header signature.")
        return ProbeResult(path, "dmf", False, "DMFSong", tuple(warnings), tuple(errors), metadata)

    hdr, compressed = info
    metadata["compressed"] = compressed
    parsed_meta, err = _parse_dmf_header_prefix(hdr)
    metadata.update(parsed_meta)
    if err is not None:
        errors.append(err)
        return ProbeResult(path, "dmf", False, "DMFSong", tuple(warnings), tuple(errors), metadata)
    if compressed:
        z_err = _stream_verify_dmf_zlib_bound(data, max_decompressed_bytes=max_decompressed_bytes)
        if z_err is not None:
            errors.append(z_err)
            return ProbeResult(path, "dmf", False, "DMFSong", tuple(warnings), tuple(errors), metadata)

    return ProbeResult(path, "dmf", True, "DMFSong", tuple(warnings), tuple(errors), metadata)


def _decode_dmf_note(note: int, octave: int) -> str:
    if note == 100:
        return "off"
    if note == 101:
        return "release"
    if note == 102:
        return "macro_release"
    if note == 0 and octave == 0:
        return ""
    if note == 0 and octave != 0:
        note = 12
        octave -= 1
    if not (1 <= note <= 12):
        raise FormatError(f"Invalid DMF note value {note} (octave {octave}).")
    semitone = note + octave * 12
    if semitone < -60 or semitone > 119:
        raise FormatError(f"DMF note out of range: note={note}, octave={octave} (semitone {semitone}).")
    return semitone_to_note(semitone)


def _encode_dmf_note(note: str) -> tuple[int, int]:
    if not isinstance(note, str):
        raise TypeError(f"Expected str for note, got {type(note).__name__}.")
    if not note:
        return 0, 0
    if note == "off":
        return 100, 0
    if note == "release":
        return 101, 0
    if note == "macro_release":
        return 102, 0
    semitone = note_to_semitone(note)
    if semitone < -60 or semitone > 119:
        raise ValueError(f"DMF note {note!r} (semitone {semitone}) out of valid range -60..119 (C--5..B-9).")
    n = semitone % 12
    oct_val = semitone // 12
    if n == 0:
        n = 12
        oct_val -= 1
    return n, oct_val


def _read_dmf_macro(r: BinaryReader, version: int, *, has_arp_mode: bool = False) -> DMFMacro:
    mlen = r.read_u8()
    if mlen > 127:
        raise FormatError(f"Invalid DMF macro length {mlen} (maximum 127).")
    if mlen > 0:
        if version < 14:
            raw = r.read_bytes(mlen)
            vals = list(struct.unpack(f"<{mlen}b", raw))
        else:
            raw = r.read_bytes(mlen * 4)
            vals = list(struct.unpack(f"<{mlen}i", raw))
        loop = r.read_u8()
    else:
        vals = []
        loop = 255
    mode = r.read_u8() if (has_arp_mode and version >= 16) else 0
    return DMFMacro(values=vals, loop=loop, mode=mode)


def _write_dmf_macro(w: BinaryWriter, macro: DMFMacro, *, name: str, has_arp_mode: bool = False) -> None:
    if not isinstance(macro, DMFMacro):
        raise FormatError(f"Expected DMFMacro for {name}, got {type(macro).__name__}.")
    if not isinstance(macro.values, (list, tuple)):
        raise FormatError(f"Expected list or tuple for {name}.values, got {type(macro.values).__name__}.")
    mlen = len(macro.values)
    if mlen > 127:
        raise FormatError(f"DMF {name} length {mlen} exceeds maximum 127.")
    try:
        loop = validate_int(macro.loop, min_value=0, max_value=255, name=f"{name}.loop")
        mode = validate_int(macro.mode, min_value=0, max_value=255, name=f"{name}.mode")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc
    w.write_u8(mlen)
    if mlen > 0:
        validated_vals: list[int] = []
        for idx, v in enumerate(macro.values):
            try:
                iv = validate_int(v, min_value=_I32_MIN, max_value=_I32_MAX, name=f"{name}[{idx}]")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            validated_vals.append(iv)
        w.write_bytes(struct.pack(f"<{mlen}i", *validated_vals))
        w.write_u8(loop)
    if has_arp_mode:
        w.write_u8(mode)


def _compute_dmf_timing(
    system_id: int,
    time_base: int,
    tick_time_1: int,
    tick_time_2: int,
    frames_mode: int,
    custom_hz_enabled: bool,
    custom_hz: int,
) -> tuple[float, list[int]]:
    if system_id == DMF_SYSTEM_YMU759:
        hz = float(_YMU759_HZ[time_base]) if time_base < len(_YMU759_HZ) else 248.0
        spd1 = max(1, tick_time_1)
        spd2 = max(1, tick_time_2)
    else:
        hz = float(custom_hz) if custom_hz_enabled else (60.0 if frames_mode else 50.0)
        scale = time_base + 1
        spd1 = max(1, tick_time_1 * scale)
        spd2 = max(1, tick_time_2 * scale)
    speeds = [spd1] if spd1 == spd2 else [spd1, spd2]
    return hz, speeds


def load_dmf_into(
    song: DMFSong,
    data: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> None:
    """Decode a compressed or uncompressed DefleMask ``.dmf`` payload into ``song``."""
    raw, compressed = decompress_if_zlib(data, magic=DMF_MAGIC, max_output_bytes=max_decompressed_bytes)

    r = BinaryReader(raw)
    magic = r.read_bytes(16)
    if magic != DMF_MAGIC:
        raise FormatError(f"Invalid DefleMask magic: {magic!r}.")

    version = r.read_u8()
    if version < MIN_DMF_VERSION or version > MAX_DMF_VERSION:
        raise UnsupportedFormatError(
            f"Unsupported DefleMask format version {version} (supported: {MIN_DMF_VERSION}..{MAX_DMF_VERSION})."
        )

    system_id = r.read_u8()
    sys_info = get_dmf_system(system_id)
    if sys_info is None:
        raise UnsupportedFormatError(f"Unsupported DefleMask system ID 0x{system_id:02X}.")

    ymu_meta: dict[str, str] = {}
    if system_id == DMF_SYSTEM_YMU759 and version < 16:
        for key in _YMU759_META_KEYS:
            ymu_meta[key] = _read_dmf_string(r)
        title = ymu_meta["title"]
        author = ymu_meta["author"]
    else:
        title = _read_dmf_string(r)
        author = _read_dmf_string(r)

    highlight_a = r.read_u8() if version >= 13 else 4
    highlight_b = r.read_u8() if version >= 13 else 16

    time_base = r.read_u8()
    tick_time_1 = max(1, r.read_u8())
    tick_time_2 = max(1, r.read_u8())
    frames_mode = 1 if r.read_u8() else 0
    custom_hz_enabled = bool(r.read_u8())

    custom_hz = 60 if frames_mode else 50
    if version >= 11:
        hz_bytes = r.read_bytes(3)
        hz_text = hz_bytes.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
        if hz_text:
            try:
                parsed_hz = int(hz_text)
                if 1 <= parsed_hz <= 999:
                    custom_hz = parsed_hz
            except ValueError:
                pass

    pat_len = r.read_u32le() if version >= 24 else r.read_u8()
    if pat_len < 1 or pat_len > 256:
        raise FormatError(f"Invalid DMF pattern length {pat_len} (must be 1..256).")

    orders_len = r.read_u8()
    if orders_len < 1 or orders_len > 127:
        raise FormatError(f"Invalid DMF orders length {orders_len} (must be 1..127).")

    arp_len = r.read_u8() if version < 20 else 1

    # Order matrix (column-major: channel outer, order slot inner)
    n_channels = sys_info.n_channels
    orders = OrderMatrix(n_channels, [[0] * n_channels for _ in range(orders_len)], max_track_idx=127)
    pattern_names: dict[tuple[int, int], str] = {}
    for ch in range(n_channels):
        for ord_idx in range(orders_len):
            pat_idx = r.read_u8()
            if pat_idx > 127:
                raise FormatError(f"DMF order entry {pat_idx} at ({ord_idx}, {ch}) exceeds 127.")
            orders.set(ord_idx, ch, pat_idx)
            if version >= 25:
                pname = _read_dmf_string(r)
                if pname:
                    pattern_names[(ord_idx, ch)] = pname

    # Instruments
    n_inst = r.read_u8()
    if n_inst > 128:
        raise FormatError(f"Invalid DMF instrument count {n_inst} (maximum 128).")
    instruments: list[DMFInstrument] = []
    is_opll = system_id in (DMF_SYSTEM_SMS_OPLL, DMF_SYSTEM_NES_VRC7)
    is_c64 = system_id in (DMF_SYSTEM_C64_8580, DMF_SYSTEM_C64_6581)
    is_gb = system_id == DMF_SYSTEM_GB
    is_ymu = system_id == DMF_SYSTEM_YMU759

    for inst_idx in range(n_inst):
        iname = _read_dmf_string(r)
        mode = 1 if version < 11 else r.read_u8()
        if mode not in (0, 1):
            raise FormatError(f"Invalid DMF instrument mode {mode} at instrument {inst_idx}.")
        if mode == 1 and not sys_info.supports_fm:
            raise FormatError(
                f"FM instrument {inst_idx} (mode=1) is not supported on {sys_info.name!r}."
            )
        if mode == 0 and not sys_info.supports_std:
            raise FormatError(
                f"STD instrument {inst_idx} (mode=0) is not supported on {sys_info.name!r}."
            )
        if mode == 1:
            alg = r.read_u8()
            if version < 19:
                r.read_u8()
            fb = r.read_u8()
            if version < 19:
                r.read_u8()
            fms = r.read_u8()
            if version < 19:
                r.read_u8()
                ops_flag = r.read_u8()
                n_ops = (2 + ops_flag * 2) if is_ymu else 4
            else:
                n_ops = 4
            ams = r.read_u8()
            if n_ops not in (2, 4):
                raise FormatError(f"Invalid DMF FM operator count {n_ops} at instrument {inst_idx}.")
            opll_preset = 0
            ops: list[DMFFMOperator] = []
            for op_idx in range(n_ops):
                am = r.read_u8()
                ar = r.read_u8()
                dam = r.read_u8() if version < 19 else 0
                dr = r.read_u8()
                if version < 19:
                    dvb = r.read_u8()
                    egt = r.read_u8()
                    ksl = r.read_u8()
                    ksr = r.read_u8() if version < 17 else 0
                else:
                    dvb = egt = ksl = ksr = 0
                mult = r.read_u8()
                rr = r.read_u8()
                sl = r.read_u8()
                sus = r.read_u8() if version < 19 else 0
                tl = r.read_u8()
                dt2 = 0
                vib = 0
                ws = 0
                if version < 19:
                    vib = r.read_u8()
                    ws = r.read_u8()
                elif is_opll:
                    if op_idx == 0:
                        opll_preset = r.read_u8()
                    else:
                        r.read_u8()
                else:
                    dt2 = r.read_u8()
                if is_opll:
                    ksr = r.read_u8()
                    vib = r.read_u8()
                    ksl = r.read_u8()
                    ssg_eg = r.read_u8()
                    rs = dt = d2r = 0
                else:
                    rs = r.read_u8()
                    dt = r.read_u8()
                    d2r = r.read_u8()
                    ssg_eg = r.read_u8()

                # Legacy (< v19) non-YMU759 files stored unused YMU759 operator fields
                # that are dropped in canonical v24+; zero them for diff invariance.
                if version < 19 and not is_ymu:
                    dam = dvb = egt = sus = ws = 0
                    if not is_opll:
                        ksl = ksr = vib = 0

                ops.append(
                    DMFFMOperator(
                        am=am,
                        ar=ar,
                        dr=dr,
                        mult=mult,
                        rr=rr,
                        sl=sl,
                        tl=tl,
                        dt2=dt2,
                        rs=rs,
                        dt=dt,
                        d2r=d2r,
                        ssg_eg=ssg_eg,
                        dam=dam,
                        dvb=dvb,
                        egt=egt,
                        ksl=ksl,
                        ksr=ksr,
                        sus=sus,
                        vib=vib,
                        ws=ws,
                    )
                )
            instruments.append(
                DMFInstrument(
                    name=iname,
                    mode=1,
                    fm=DMFFMParams(
                        alg=alg,
                        fb=fb,
                        fms=fms,
                        ams=ams,
                        opll_preset=opll_preset,
                        operators=ops,
                    ),
                )
            )
        else:
            vol_macro = DMFMacro() if (is_gb and version >= 18) else _read_dmf_macro(r, version)
            arp_macro = _read_dmf_macro(r, version, has_arp_mode=True)
            duty_macro = _read_dmf_macro(r, version)
            wave_macro = _read_dmf_macro(r, version)

            c64_params: DMFC64Params | None = None
            gb_params: DMFGBParams | None = None
            if is_c64:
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
                vol_is_cutoff = bool(r.read_i32le()) if version < 17 else bool(r.read_u8())
                init_filter = bool(r.read_u8())
                resonance = r.read_u8()
                cutoff = r.read_u8()
                hp = bool(r.read_u8())
                bp = bool(r.read_u8())
                lp = bool(r.read_u8())
                ch3_off = bool(r.read_u8())
                c64_params = DMFC64Params(
                    tri_on=tri_on,
                    saw_on=saw_on,
                    pulse_on=pulse_on,
                    noise_on=noise_on,
                    attack=attack,
                    decay=decay,
                    sustain=sustain,
                    release=release,
                    duty=duty,
                    ring_mod=ring_mod,
                    osc_sync=osc_sync,
                    to_filter=to_filter,
                    vol_is_cutoff=vol_is_cutoff,
                    init_filter=init_filter,
                    resonance=resonance,
                    cutoff=cutoff,
                    hp=hp,
                    bp=bp,
                    lp=lp,
                    ch3_off=ch3_off,
                )
                try:
                    validate_c64_params(c64_params)
                except (TypeError, ValueError) as exc:
                    raise FormatError(f"Invalid DMF C64 parameters at instrument {inst_idx}: {exc}") from exc
            if is_gb:
                if version >= 18:
                    env_vol = r.read_u8()
                    env_dir = r.read_u8()
                    env_len = r.read_u8()
                    sound_len = r.read_u8()
                    gb_params = DMFGBParams(
                        env_vol=env_vol,
                        env_dir=env_dir,
                        env_len=env_len,
                        sound_len=sound_len,
                    )
                else:
                    # Legacy GB (< v18) stored a software volume macro instead of
                    # hardware envelope registers; preserve vol_macro losslessly while
                    # also populating fallback DMFGBParams for v18+ inspection.
                    gb_params = _derive_legacy_gb_params(vol_macro)
            inst_obj = DMFInstrument(
                name=iname,
                mode=0,
                vol_macro=vol_macro,
                arp_macro=arp_macro,
                duty_macro=duty_macro,
                wave_macro=wave_macro,
                c64=c64_params,
                gb=gb_params,
            )
            if is_gb and version < 18 and gb_params is not None:
                inst_obj._legacy_gb_snapshot = dataclasses.replace(gb_params)
            instruments.append(inst_obj)

    # Wavetables (v12+)
    wavetables: list[DMFWavetable] = []
    if version >= 12:
        n_waves = r.read_u8()
        if n_waves > 64:
            raise FormatError(f"Invalid DMF wavetable count {n_waves} (maximum 64).")
        is_fds_4bit = system_id == DMF_SYSTEM_NES_FDS and version < 26
        wave_max = sys_info.wave_max
        for _ in range(n_waves):
            wlen = r.read_u32le()
            if wlen > 65:
                raise FormatError(f"Invalid DMF wavetable length {wlen} (maximum 65).")
            byte_len = wlen if version < 14 else wlen * 4
            raw_wave = r.read_bytes(byte_len)
            wavetables.append(
                DMFWavetable(
                    width=wlen,
                    max_val=wave_max,
                    pending_raw=raw_wave,
                    legacy_u8=(version < 14),
                    fds_4bit=is_fds_4bit,
                )
            )

    # Patterns (channel outer, order slot inner)
    effect_columns: list[int] = []
    tracks: list[dict[int, Track]] = [{} for _ in range(n_channels)]
    total_nonempty_cells = 0

    for ch in range(n_channels):
        fx_cols = 1 if version < 10 else r.read_u8()
        if fx_cols < 1 or fx_cols > 4:
            raise FormatError(f"Invalid DMF effect column count {fx_cols} on channel {ch} (must be 1..4).")
        effect_columns.append(fx_cols)

        row_ints = 4 + 2 * fx_cols
        row_bytes = row_ints * 2
        chan_bytes = orders_len * pat_len * row_bytes
        if r.remaining < chan_bytes:
            raise TruncatedDataError(
                f"Truncated DMF pattern data on channel {ch}: needed {chan_bytes} bytes, {r.remaining} remaining."
            )
        row_struct = struct.Struct(f"<{row_ints}h")

        for ord_idx in range(orders_len):
            pat_idx = orders.get(ord_idx, ch)
            block = r.read_bytes(pat_len * row_bytes)
            cells: dict[int, Cell] = {}
            for row_idx, fields in enumerate(row_struct.iter_unpack(block)):
                raw_note = fields[0]
                raw_oct = fields[1]
                raw_vol = fields[2]
                raw_ins = fields[-1]

                # Normalize (0, oct != 0) -> (12, oct - 1) before applying legacy octave shifts
                # so C-1 (0, 1) and C-2 (0, 2) are never shifted to empty (0, 0) or inverted.
                if raw_note not in (100, 101, 102) and not (raw_note == 0 and raw_oct == 0):
                    if raw_note == 0 and raw_oct != 0:
                        raw_note = 12
                        raw_oct -= 1
                    if version < 14 and (
                        system_id == DMF_SYSTEM_SMS or (system_id == DMF_SYSTEM_GENESIS and ch > 5)
                    ):
                        raw_oct -= 1
                    if version < 18 and is_gb and ch == 3:
                        raw_oct -= 2
                    if is_ymu:
                        raw_oct += 2

                note_str = _decode_dmf_note(raw_note, raw_oct)

                vol_val: int | None = None if raw_vol < 0 else raw_vol
                if vol_val is not None:
                    if version < 10:
                        vol_val = (vol_val >> 4) if ch > 5 else (vol_val >> 1)
                    if version < 18 and is_gb and ch == 2 and vol_val > 0:
                        vol_val = (vol_val & 3) * 5
                    if vol_val > 255:
                        raise FormatError(f"Invalid DMF volume {vol_val} at ({ord_idx}, {row_idx}, {ch}).")

                ins_val: int | None = None if raw_ins < 0 else raw_ins
                if ins_val is not None and ins_val > 255:
                    raise FormatError(f"Invalid DMF instrument {ins_val} at ({ord_idx}, {row_idx}, {ch}).")

                fx_list: list[Effect | None] | None = None
                for col in range(fx_cols):
                    fx_cmd = fields[3 + 2 * col]
                    fx_val = fields[4 + 2 * col]
                    if fx_cmd < 0 and fx_val < 0:
                        continue
                    if fx_cmd > 255:
                        raise FormatError(f"Invalid DMF effect command {fx_cmd} at ({ord_idx}, {row_idx}, {ch}).")
                    if fx_val > 255:
                        raise FormatError(f"Invalid DMF effect parameter {fx_val} at ({ord_idx}, {row_idx}, {ch}).")
                    if fx_list is None:
                        fx_list = [None] * fx_cols
                    code = f"{fx_cmd:02X}" if fx_cmd >= 0 else ".."
                    param = None if fx_val < 0 else fx_val
                    fx_list[col] = Effect(code, param)

                if note_str or ins_val is not None or vol_val is not None or fx_list is not None:
                    total_nonempty_cells += 1
                    if total_nonempty_cells > _MAX_DMF_CELLS:
                        raise FormatError(
                            f"DefleMask decoded non-empty cell count exceeds safety limit ({_MAX_DMF_CELLS})."
                        )
                    cells[row_idx] = Cell(
                        note=note_str,
                        instrument=ins_val,
                        volume=vol_val,
                        effects=tuple(fx_list) if fx_list is not None else (),
                    )

            if cells:
                tracks[ch][pat_idx] = Track._from_cells(pat_len, cells)
            elif pat_idx in tracks[ch]:
                del tracks[ch][pat_idx]

    # Samples
    n_samples = r.read_u8()
    if version < 11 and n_samples > 0:
        r.read_u8()  # legacy YMU759 global sample rate byte

    samples: list[DMFSample] = []
    cumulative_sample_bytes = 0
    for smp_idx in range(n_samples):
        raw_len = r.read_u32le()
        if raw_len > (1 << 29):
            raise FormatError(f"Invalid DMF sample length {raw_len} at sample {smp_idx}.")
        sname = _read_dmf_string(r) if version >= 23 else ""
        if version >= 11:
            rate_idx = r.read_u8()
            pitch = r.read_u8()
            amp = r.read_u8()
            if rate_idx > 5:
                rate_idx = 5
            if pitch > 10:
                pitch = 5
            if amp > 100:
                amp = 100
        else:
            rate_idx = 4
            pitch = 5
            amp = 50

        if version >= 22:
            depth = r.read_u8()
            if depth not in (8, 16):
                depth = 16
        else:
            depth = 16

        if raw_len > 0:
            if version < 11:
                byte_len = raw_len
                declared_len = raw_len // 2
            else:
                byte_len = raw_len * 2
                declared_len = raw_len
        else:
            byte_len = 0
            declared_len = 0

        cut_start: int | None = None
        cut_end: int | None = None
        if version >= 27:
            cut_start = r.read_i32le()
            cut_end = r.read_i32le()
            if declared_len == 0:
                cut_start = 0
                cut_end = 0
            else:
                scaled_len = dmf_scaled_sample_length(declared_len, pitch)
                if cut_start < 0 or cut_end < cut_start or cut_end > scaled_len:
                    raise FormatError(
                        f"Invalid DMF sample cut range ({cut_start}..{cut_end}) for scaled length {scaled_len} "
                        f"at sample {smp_idx}."
                    )

        if byte_len > 0:
            check_alloc_bound(
                cumulative_sample_bytes + byte_len,
                max_bytes=max_decompressed_bytes,
                what="DMF sample data",
            )
            cumulative_sample_bytes += byte_len
            raw_payload = r.read_bytes(byte_len)
        else:
            raw_payload = b""

        samples.append(
            DMFSample(
                name=sname,
                rate_idx=rate_idx,
                pitch=pitch,
                amp=amp,
                depth=depth,
                cut_start=cut_start,
                cut_end=cut_end,
                declared_length=declared_len,
                raw_payload=raw_payload,
            )
        )

    tick_hz, speeds = _compute_dmf_timing(
        system_id,
        time_base,
        tick_time_1,
        tick_time_2,
        frames_mode,
        custom_hz_enabled,
        custom_hz,
    )

    sub = Subsong(
        n_channels,
        n_rows=pat_len,
        orders=orders,
        tracks=tracks,
        shared_track_pool=False,
        effect_columns=effect_columns,
        tick_hz=tick_hz,
        speeds=speeds,
        highlight_a=highlight_a,
        highlight_b=highlight_b,
        channel_names=list(sys_info.channel_names),
        supports_transposes=False,
        max_track_idx=127,
    )

    song.title = title
    song.author = author
    song.system = sys_info.name
    song.tracker = "DefleMask"
    song.format_version = version
    song.compressed = compressed
    song.system_id = system_id
    song._time_base = time_base
    song._tick_time_1 = tick_time_1
    song._tick_time_2 = tick_time_2
    song._frames_mode = frames_mode
    song._custom_hz_enabled = custom_hz_enabled
    song._custom_hz = custom_hz
    song.arp_len = arp_len
    song.ymu_metadata = ymu_meta
    song.pattern_names = pattern_names
    song.instruments = instruments
    song.wavetables = wavetables
    song.samples = samples
    song.subsongs = [sub]
    song.current_subsong = 0
    song.load_warnings = []


def _validate_u8(val: object, name: str, *, min_value: int = 0, max_value: int = 255) -> int:
    return validate_format_int(val, min_value=min_value, max_value=max_value, name=name)


def _derive_legacy_gb_params(vol_macro: DMFMacro) -> DMFGBParams:
    """Derive fallback v18+ ``DMFGBParams`` from a legacy (< v18) GB ``vol_macro``."""
    vals = vol_macro.values
    if vals:
        env_vol = max(0, min(15, vals[0]))
        env_dir = 1 if (len(vals) > 1 and vals[0] < vals[1]) else 0
        env_len = 0 if len(vals) == 1 else 2
        sound_len = min(64, len(vals) * 2) if vals[-1] == 0 else 64
        return DMFGBParams(
            env_vol=env_vol,
            env_dir=env_dir,
            env_len=env_len,
            sound_len=sound_len,
        )
    return DMFGBParams()


def _select_save_version(song: DMFSong, system_id: int) -> int:
    sys_info = get_dmf_system(system_id)
    assert sys_info is not None
    has_pat_names = any(name for name in song.pattern_names.values())
    has_sample_cuts = any(s.cut_start is not None or s.cut_end is not None for s in song.samples)
    if system_id == DMF_SYSTEM_GB and any(inst.vol_macro.values for inst in song.instruments):
        for idx, inst in enumerate(song.instruments):
            if (
                inst.gb is not None
                and inst.gb != _derive_legacy_gb_params(inst.vol_macro)
                and inst.gb != inst._legacy_gb_snapshot
            ):
                raise FormatError(
                    f"Cannot serialize a Game Boy DMF module mixing legacy v17 vol_macro instruments "
                    f"with custom v18+ DMFGBParams (instrument {idx}: {inst.name!r})."
                )
        if has_pat_names or has_sample_cuts or song.samples or song.subsongs[0].n_rows > 255:
            raise FormatError(
                "Cannot serialize a Game Boy DMF module with legacy v17 vol_macro instruments alongside "
                "v24+ features (pattern_names, samples, or n_rows=256); clear vol_macro to save as v24+."
            )
        # Preserve legacy Game Boy software volume macros losslessly as DMF v17.
        return 17
    version = max(CANONICAL_DMF_VERSION, sys_info.min_save_version)
    if has_pat_names:
        version = max(version, 25)
    if has_sample_cuts:
        version = max(version, 27)
    return version


def serialize_dmf(song: DMFSong) -> bytes:
    """Serialize ``song`` into canonical DefleMask ``.dmf`` binary form (v24..v27)."""
    if not isinstance(song.subsongs, list) or len(song.subsongs) != 1 or not isinstance(song.subsongs[0], Subsong):
        raise FormatError("DefleMask (.dmf) requires exactly 1 Subsong in song.subsongs.")

    system_id = _validate_u8(song.system_id, "system_id")
    sys_info = get_dmf_system(system_id)
    if sys_info is None:
        raise FormatError(f"Unknown DefleMask system ID 0x{system_id:02X}.")
    if system_id == DMF_SYSTEM_YMU759:
        raise FormatError("Saving legacy YMU759 DefleMask modules is not supported.")

    sub = song.subsongs[0]
    n_channels = sys_info.n_channels
    if not isinstance(sub.orders, OrderMatrix):
        raise FormatError(f"Expected OrderMatrix for subsong.orders, got {type(sub.orders).__name__}.")
    if not isinstance(sub.tracks, list):
        raise FormatError(f"Expected list for subsong.tracks, got {type(sub.tracks).__name__}.")
    if not isinstance(sub.effect_columns, list):
        raise FormatError(
            f"Expected list for subsong.effect_columns, got {type(sub.effect_columns).__name__}."
        )
    if (
        isinstance(sub.n_channels, bool)
        or not isinstance(sub.n_channels, int)
        or sub.n_channels != n_channels
        or len(sub.tracks) != n_channels
        or len(sub.effect_columns) != n_channels
        or sub.orders.n_channels != n_channels
    ):
        raise FormatError(
            f"DMF system {sys_info.name!r} requires {n_channels} channels "
            f"(got sub={sub.n_channels}, tracks={len(sub.tracks)}, "
            f"fx_cols={len(sub.effect_columns)}, orders={sub.orders.n_channels})."
        )
    try:
        n_rows = validate_int(sub.n_rows, min_value=1, max_value=256, name="n_rows")
        orders_len = validate_int(len(sub.orders), min_value=1, max_value=127, name="orders_len")
    except (TypeError, ValueError, AttributeError) as exc:
        raise FormatError(str(exc)) from exc

    if not isinstance(song.pattern_names, dict):
        raise FormatError(f"Expected dict for pattern_names, got {type(song.pattern_names).__name__}.")
    for key, pname in song.pattern_names.items():
        if not isinstance(key, tuple) or len(key) != 2:
            raise FormatError(f"Invalid pattern_names key {key!r} (expected (order_idx, channel)).")
        _validate_u8(key[0], "pattern_names order_idx", max_value=orders_len - 1)
        _validate_u8(key[1], "pattern_names channel", max_value=n_channels - 1)
        if not isinstance(pname, str):
            raise FormatError(f"Expected str for pattern_names[{key!r}], got {type(pname).__name__}.")

    if not isinstance(song.instruments, list):
        raise FormatError(f"Expected list for instruments, got {type(song.instruments).__name__}.")
    if not isinstance(song.wavetables, list):
        raise FormatError(f"Expected list for wavetables, got {type(song.wavetables).__name__}.")
    if not isinstance(song.samples, list):
        raise FormatError(f"Expected list for samples, got {type(song.samples).__name__}.")
    if len(song.instruments) > 128:
        raise FormatError(f"DMF supports at most 128 instruments, got {len(song.instruments)}.")
    if len(song.wavetables) > 64:
        raise FormatError(f"DMF supports at most 64 wavetables, got {len(song.wavetables)}.")
    if len(song.samples) > 255:
        raise FormatError(f"DMF supports at most 255 samples, got {len(song.samples)}.")

    for idx, inst in enumerate(song.instruments):
        if not isinstance(inst, DMFInstrument):
            raise FormatError(f"Expected DMFInstrument at index {idx}, got {type(inst).__name__}.")
    for idx, wave in enumerate(song.wavetables):
        if not isinstance(wave, DMFWavetable):
            raise FormatError(f"Expected DMFWavetable at index {idx}, got {type(wave).__name__}.")
    for idx, smp in enumerate(song.samples):
        if not isinstance(smp, DMFSample):
            raise FormatError(f"Expected DMFSample at index {idx}, got {type(smp).__name__}.")

    highlight_a = _validate_u8(sub.highlight_a, "highlight_a")
    highlight_b = _validate_u8(sub.highlight_b, "highlight_b")
    time_base = _validate_u8(song.time_base, "time_base")
    tick_time_1 = _validate_u8(song.tick_time_1, "tick_time_1", min_value=1)
    tick_time_2 = _validate_u8(song.tick_time_2, "tick_time_2", min_value=1)
    frames_mode = _validate_u8(song.frames_mode, "frames_mode", max_value=1)
    try:
        custom_hz_enabled = validate_bool(song.custom_hz_enabled, name="custom_hz_enabled")
        custom_hz = validate_int(song.custom_hz, min_value=1, max_value=999, name="custom_hz")
        compressed = validate_bool(song.compressed, name="compressed")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    for ch in range(n_channels):
        if not isinstance(sub.tracks[ch], dict):
            raise FormatError(
                f"Expected dict for subsong.tracks[{ch}], got {type(sub.tracks[ch]).__name__}."
            )
        fx_cols = _validate_u8(sub.effect_columns[ch], f"effect_columns[{ch}]", min_value=1, max_value=4)
        for ord_idx in range(orders_len):
            try:
                pat_idx = sub.orders.get(ord_idx, ch)
            except (TypeError, ValueError, IndexError, AttributeError) as exc:
                raise FormatError(f"Invalid DMF order entry at ({ord_idx}, {ch}): {exc}") from exc
            _validate_u8(pat_idx, f"orders[{ord_idx}][{ch}]", max_value=127)

    version = _select_save_version(song, system_id)

    w = BinaryWriter()
    w.write_bytes(DMF_MAGIC)
    w.write_u8(version)
    w.write_u8(system_id)
    _write_dmf_string(w, song.title, field_name="title")
    _write_dmf_string(w, song.author, field_name="author")
    w.write_u8(highlight_a)
    w.write_u8(highlight_b)
    w.write_u8(time_base)
    w.write_u8(tick_time_1)
    w.write_u8(tick_time_2)
    w.write_u8(frames_mode)
    w.write_u8(1 if custom_hz_enabled else 0)
    hz_ascii = f"{custom_hz}".encode("ascii")[:3].ljust(3, b"\x00")
    w.write_bytes(hz_ascii)
    if version >= 24:
        w.write_u32le(n_rows)
    else:
        w.write_u8(n_rows)
    w.write_u8(orders_len)
    if version < 20:
        w.write_u8(_validate_u8(song.arp_len, "arp_len"))

    # Order matrix (column-major)
    for ch in range(n_channels):
        for ord_idx in range(orders_len):
            w.write_u8(sub.orders.get(ord_idx, ch))
            if version >= 25:
                pname = song.pattern_names.get((ord_idx, ch), "")
                _write_dmf_string(w, pname, field_name=f"pattern_names[{ord_idx}, {ch}]")

    # Instruments
    is_opll = system_id in (DMF_SYSTEM_SMS_OPLL, DMF_SYSTEM_NES_VRC7)
    is_c64 = system_id in (DMF_SYSTEM_C64_8580, DMF_SYSTEM_C64_6581)
    is_gb = system_id == DMF_SYSTEM_GB

    w.write_u8(len(song.instruments))
    for inst_idx, inst in enumerate(song.instruments):
        _write_dmf_string(w, inst.name, field_name=f"instruments[{inst_idx}].name")
        mode = _validate_u8(inst.mode, f"instruments[{inst_idx}].mode", max_value=1)
        if mode == 1 and not sys_info.supports_fm:
            raise FormatError(
                f"FM instrument {inst_idx} (mode=1) is not supported on {sys_info.name!r}."
            )
        if mode == 0 and not sys_info.supports_std:
            raise FormatError(
                f"STD instrument {inst_idx} (mode=0) is not supported on {sys_info.name!r}."
            )
        w.write_u8(mode)
        if mode == 1:
            fm = inst.fm
            if not isinstance(fm, DMFFMParams):
                raise FormatError(f"FM instrument {inst_idx} requires a DMFFMParams instance.")
            if not isinstance(fm.operators, (list, tuple)) or len(fm.operators) != 4:
                raise FormatError(
                    f"FM instrument {inst_idx} must have a sequence of exactly 4 DMFFMOperator objects."
                )
            w.write_u8(_validate_u8(fm.alg, f"instruments[{inst_idx}].fm.alg"))
            w.write_u8(_validate_u8(fm.fb, f"instruments[{inst_idx}].fm.fb"))
            w.write_u8(_validate_u8(fm.fms, f"instruments[{inst_idx}].fm.fms"))
            w.write_u8(_validate_u8(fm.ams, f"instruments[{inst_idx}].fm.ams"))
            opll_preset = _validate_u8(fm.opll_preset, f"instruments[{inst_idx}].fm.opll_preset")
            for op_idx, op in enumerate(fm.operators):
                if not isinstance(op, DMFFMOperator):
                    raise FormatError(
                        f"Expected DMFFMOperator at instruments[{inst_idx}].fm.operators[{op_idx}]."
                    )
                prefix = f"instruments[{inst_idx}].fm.operators[{op_idx}]"
                w.write_u8(_validate_u8(op.am, f"{prefix}.am"))
                w.write_u8(_validate_u8(op.ar, f"{prefix}.ar"))
                w.write_u8(_validate_u8(op.dr, f"{prefix}.dr"))
                w.write_u8(_validate_u8(op.mult, f"{prefix}.mult"))
                w.write_u8(_validate_u8(op.rr, f"{prefix}.rr"))
                w.write_u8(_validate_u8(op.sl, f"{prefix}.sl"))
                w.write_u8(_validate_u8(op.tl, f"{prefix}.tl"))
                if is_opll:
                    w.write_u8(opll_preset if op_idx == 0 else 0)
                    w.write_u8(_validate_u8(op.ksr, f"{prefix}.ksr"))
                    w.write_u8(_validate_u8(op.vib, f"{prefix}.vib"))
                    w.write_u8(_validate_u8(op.ksl, f"{prefix}.ksl"))
                    w.write_u8(_validate_u8(op.ssg_eg, f"{prefix}.ssg_eg"))
                else:
                    w.write_u8(_validate_u8(op.dt2, f"{prefix}.dt2"))
                    w.write_u8(_validate_u8(op.rs, f"{prefix}.rs"))
                    w.write_u8(_validate_u8(op.dt, f"{prefix}.dt"))
                    w.write_u8(_validate_u8(op.d2r, f"{prefix}.d2r"))
                    w.write_u8(_validate_u8(op.ssg_eg, f"{prefix}.ssg_eg"))
        else:
            if not is_gb or version < 18:
                _write_dmf_macro(w, inst.vol_macro, name=f"instruments[{inst_idx}].vol_macro")
            _write_dmf_macro(w, inst.arp_macro, name=f"instruments[{inst_idx}].arp_macro", has_arp_mode=True)
            _write_dmf_macro(w, inst.duty_macro, name=f"instruments[{inst_idx}].duty_macro")
            _write_dmf_macro(w, inst.wave_macro, name=f"instruments[{inst_idx}].wave_macro")
            if is_c64:
                c64 = inst.c64
                if not isinstance(c64, DMFC64Params):
                    raise FormatError(
                        f"C64 instrument {inst_idx} requires a DMFC64Params instance at instruments[{inst_idx}].c64."
                    )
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
            if is_gb and version >= 18:
                gb = inst.gb
                if not isinstance(gb, DMFGBParams):
                    raise FormatError(
                        f"Game Boy instrument {inst_idx} requires a DMFGBParams instance at instruments[{inst_idx}].gb."
                    )
                w.write_u8(_validate_u8(gb.env_vol, f"instruments[{inst_idx}].gb.env_vol"))
                w.write_u8(_validate_u8(gb.env_dir, f"instruments[{inst_idx}].gb.env_dir"))
                w.write_u8(_validate_u8(gb.env_len, f"instruments[{inst_idx}].gb.env_len"))
                w.write_u8(_validate_u8(gb.sound_len, f"instruments[{inst_idx}].gb.sound_len"))

    # Wavetables
    w.write_u8(len(song.wavetables))
    for w_idx, wave in enumerate(song.wavetables):
        try:
            raw_wlen = wave.width
        except (TypeError, ValueError, AttributeError, AssertionError) as exc:
            raise FormatError(f"Invalid DMF wavetable width at index {w_idx}: {exc}") from exc
        wlen = _validate_u8(raw_wlen, f"wavetables[{w_idx}].width", max_value=65)
        try:
            pending = wave.raw_pending_bytes()
            can_passthrough = (
                pending is not None
                and wave._pending is not None
                and wave._pending[1] is _dmf_wave_i32_decoder(wave.max_val)
                and len(pending) == wlen * 4
            )
            if can_passthrough and pending is not None and wlen > 0:
                raw_vals = struct.unpack(f"<{wlen}i", pending)
                if not all((v & wave.max_val) == v for v in raw_vals):
                    can_passthrough = False
        except (TypeError, ValueError, AttributeError, AssertionError, struct.error) as exc:
            raise FormatError(f"Invalid DMF wavetable at index {w_idx}: {exc}") from exc
        if can_passthrough and pending is not None:
            w.write_u32le(wlen)
            w.write_bytes(pending)
        else:
            try:
                steps = list(wave._decoded_view())
            except (TypeError, ValueError, AttributeError, AssertionError) as exc:
                raise FormatError(f"Invalid DMF wavetable data at index {w_idx}: {exc}") from exc
            if len(steps) < wlen:
                steps.extend([0] * (wlen - len(steps)))
            elif len(steps) > wlen:
                steps = steps[:wlen]
            validated_steps: list[int] = []
            for s_idx, v in enumerate(steps):
                try:
                    iv = validate_int(v, min_value=_I32_MIN, max_value=_I32_MAX, name=f"wavetables[{w_idx}][{s_idx}]")
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc
                validated_steps.append(iv)
            w.write_u32le(wlen)
            if wlen > 0:
                w.write_bytes(struct.pack(f"<{wlen}i", *validated_steps))

    # Patterns
    for ch in range(n_channels):
        fx_cols = sub.effect_columns[ch]
        w.write_u8(fx_cols)
        row_struct = struct.Struct(f"<{4 + 2 * fx_cols}h")
        empty_row = row_struct.pack(0, 0, -1, *([-1] * (2 * fx_cols)), -1)
        empty_track_bytes = empty_row * n_rows

        for ord_idx in range(orders_len):
            pat_idx = sub.orders.get(ord_idx, ch)
            track = sub.tracks[ch].get(pat_idx)
            if track is None:
                w.write_bytes(empty_track_bytes)
                continue
            if not isinstance(track, Track):
                raise FormatError(
                    f"Expected Track at tracks[{ch}][{pat_idx}], got {type(track).__name__}."
                )
            try:
                is_empty = track.is_empty()
                nonempty_items = () if is_empty else tuple(track.iter_nonempty())
            except (TypeError, ValueError, AttributeError, AssertionError) as exc:
                raise FormatError(
                    f"Invalid DMF track at tracks[{ch}][{pat_idx}]: {exc}"
                ) from exc
            if is_empty:
                w.write_bytes(empty_track_bytes)
                continue
            buf = bytearray(empty_track_bytes)
            row_size = row_struct.size
            for row_idx, cell in nonempty_items:
                if isinstance(row_idx, bool) or not isinstance(row_idx, int):
                    raise FormatError(
                        f"Invalid DMF row index {row_idx!r} at ({ord_idx}, {ch})."
                    )
                if not (0 <= row_idx < n_rows):
                    continue
                if not isinstance(cell, Cell):
                    raise FormatError(
                        f"Expected Cell at ({ord_idx}, {row_idx}, {ch}), got {type(cell).__name__}."
                    )
                try:
                    n_val, oct_val = _encode_dmf_note(cell.note)
                except (TypeError, ValueError) as exc:
                    raise FormatError(
                        f"Invalid DMF note {cell.note!r} at ({ord_idx}, {row_idx}, {ch}): {exc}"
                    ) from exc
                if version < 18 and is_gb and ch == 3 and n_val not in (0, 100, 101, 102):
                    oct_val += 2
                vol_val = -1 if cell.volume is None else _validate_u8(cell.volume, "volume")
                if version < 18 and is_gb and ch == 2 and vol_val > 0:
                    vol_val = min(3, max(1, round(vol_val / 5)))
                ins_val = -1 if cell.instrument is None else _validate_u8(cell.instrument, "instrument")
                fx_vals: list[int] = [-1] * (2 * fx_cols)
                if not isinstance(cell.effects, (tuple, list)):
                    raise FormatError(
                        f"Expected tuple or list for cell.effects at ({ord_idx}, {row_idx}, {ch}), "
                        f"got {type(cell.effects).__name__}."
                    )
                if len(cell.effects) > fx_cols:
                    for extra in cell.effects[fx_cols:]:
                        if extra is not None:
                            raise FormatError(
                                f"Cell at ({ord_idx}, {row_idx}, {ch}) has effect beyond channel effect_columns={fx_cols}."
                            )
                for col_idx in range(min(fx_cols, len(cell.effects))):
                    fx = cell.effects[col_idx]
                    if fx is None:
                        continue
                    if not isinstance(fx, Effect):
                        raise FormatError(
                            f"Expected Effect at ({ord_idx}, {row_idx}, {ch}) col {col_idx}, got {type(fx).__name__}."
                        )
                    if not isinstance(fx.code, str):
                        raise FormatError(
                            f"Expected str for effect.code at ({ord_idx}, {row_idx}, {ch}) col {col_idx}, "
                            f"got {type(fx.code).__name__}."
                        )
                    if fx.code == "..":
                        if fx.param is None:
                            raise FormatError(
                                f"Empty DMF effect ('..', None) at ({ord_idx}, {row_idx}, {ch}) col {col_idx}."
                            )
                        fx_cmd = -1
                    else:
                        if len(fx.code) != 2 or not all(c in _HEX_DIGITS for c in fx.code):
                            raise FormatError(
                                f"Invalid DMF effect code {fx.code!r} at ({ord_idx}, {row_idx}, {ch})."
                            )
                        fx_cmd = int(fx.code, 16)
                    fx_param = -1 if fx.param is None else _validate_u8(fx.param, "effect.param")
                    fx_vals[2 * col_idx] = fx_cmd
                    fx_vals[2 * col_idx + 1] = fx_param
                row_struct.pack_into(buf, row_idx * row_size, n_val, oct_val, vol_val, *fx_vals, ins_val)
            w.write_bytes(bytes(buf))

    # Samples
    w.write_u8(len(song.samples))
    for smp_idx, smp in enumerate(song.samples):
        rate_idx = _validate_u8(smp.rate_idx, f"samples[{smp_idx}].rate_idx", max_value=5)
        pitch = _validate_u8(smp.pitch, f"samples[{smp_idx}].pitch", max_value=10)
        amp = _validate_u8(smp.amp, f"samples[{smp_idx}].amp", max_value=100)
        depth = _validate_u8(smp.depth, f"samples[{smp_idx}].depth", max_value=16)
        if depth not in (8, 16):
            raise FormatError(f"DMF sample {smp_idx} depth must be 8 or 16, got {depth}.")

        try:
            pending = smp.raw_pending_bytes()
            decl_len = validate_int(smp.declared_length, min_value=0, name=f"samples[{smp_idx}].declared_length")
        except (TypeError, ValueError, AttributeError, AssertionError) as exc:
            raise FormatError(f"Invalid DMF sample {smp_idx}: {exc}") from exc

        if pending is not None and len(pending) == decl_len * 2:
            smp_len = decl_len
            payload = pending
        else:
            try:
                pcm = smp.data
                smp_len = len(pcm)
                if depth == 8:
                    if pcm.typecode == "b":
                        payload = struct.pack(f"<{smp_len}h", *(v + 0x80 for v in pcm)) if smp_len else b""
                    elif pcm.typecode == "B":
                        payload = struct.pack(f"<{smp_len}h", *pcm) if smp_len else b""
                    else:
                        payload = struct.pack(f"<{smp_len}h", *((v >> 8) + 0x80 for v in pcm)) if smp_len else b""
                else:
                    if pcm.typecode == "h":
                        payload = struct.pack(f"<{smp_len}h", *pcm) if smp_len else b""
                    elif pcm.typecode == "b":
                        payload = struct.pack(f"<{smp_len}h", *(v << 8 for v in pcm)) if smp_len else b""
                    else:
                        payload = struct.pack(f"<{smp_len}h", *((v - 0x80) << 8 for v in pcm)) if smp_len else b""
            except (TypeError, ValueError, AttributeError, AssertionError, struct.error) as exc:
                raise FormatError(f"Invalid DMF sample {smp_idx} PCM data: {exc}") from exc

        w.write_u32le(smp_len)
        _write_dmf_string(w, smp.name, field_name=f"samples[{smp_idx}].name")
        w.write_u8(rate_idx)
        w.write_u8(pitch)
        w.write_u8(amp)
        w.write_u8(depth)
        if version >= 27:
            scaled_len = dmf_scaled_sample_length(smp_len, pitch)
            c_start = 0 if smp.cut_start is None else smp.cut_start
            c_end = scaled_len if smp.cut_end is None else smp.cut_end
            try:
                c_start = validate_int(
                    c_start, min_value=0, max_value=scaled_len, name=f"samples[{smp_idx}].cut_start"
                )
                c_end = validate_int(
                    c_end, min_value=c_start, max_value=scaled_len, name=f"samples[{smp_idx}].cut_end"
                )
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            w.write_i32le(c_start)
            w.write_i32le(c_end)
        if payload:
            w.write_bytes(payload)

    raw_out = w.to_bytes()
    return zlib.compress(raw_out) if compressed else raw_out
