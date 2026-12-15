"""Standalone FamiTracker / 0CC / Dn-FamiTracker instrument (``.fti``) probe, parser, and serializer."""

from __future__ import annotations

from ..._binary import BinaryReader, BinaryWriter
from ..._validation import validate_format_int
from ...errors import FormatError, TruncatedDataError
from ...instruments import InstrumentProbeResult
from .instruments import (
    INST_2A03,
    INST_FDS,
    INST_N163,
    INST_S5B,
    INST_VRC6,
    INST_VRC7,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
)

__all__ = [
    "FTI_CANONICAL_VERSION",
    "FTI_MAGIC",
    "is_damaged_fti",
    "is_valid_fti",
    "parse_fti",
    "probe_fti",
    "serialize_fti",
]

FTI_MAGIC: bytes = b"FTI"
FTI_CANONICAL_VERSION: bytes = b"2.4"

_VALID_INST_TYPES = frozenset({INST_2A03, INST_VRC6, INST_VRC7, INST_FDS, INST_N163, INST_S5B})
_CHIP_BY_TYPE: dict[int, str] = {
    INST_2A03: "2a03",
    INST_VRC6: "vrc6",
    INST_VRC7: "vrc7",
    INST_FDS: "fds",
    INST_N163: "n163",
    INST_S5B: "s5b",
}
_MAX_SEQ_ITEMS = 255
_MAX_DPCM_SAMPLE_SIZE = 4096 * 4  # 16 KiB generous cap (NES max 4081B)


def _parse_fti_version(ver_bytes: bytes) -> int:
    """Parse 3-byte ASCII FTI version like ``b'2.4'`` -> ``24``."""
    if len(ver_bytes) != 3 or ver_bytes[1] != ord("."):
        raise FormatError(f"Invalid FTI version string {ver_bytes!r} (expected 'M.m', e.g. '2.4').")
    if not (ord("0") <= ver_bytes[0] <= ord("9") and ord("0") <= ver_bytes[2] <= ord("9")):
        raise FormatError(f"Invalid FTI version digits {ver_bytes!r}.")
    ver = (ver_bytes[0] - ord("0")) * 10 + (ver_bytes[2] - ord("0"))
    if ver < 20 or ver > 25:
        raise FormatError(f"Unsupported FTI version {ver_bytes.decode('ascii')!r} (supported: 2.0..2.5).")
    return ver


def is_damaged_fti(data: bytes, filename: str = "") -> bool:
    del filename
    return data.startswith(FTI_MAGIC) and (len(data) < 6 or data[4:5] == b".")


def is_valid_fti(data: bytes, filename: str = "") -> bool:
    del filename
    if len(data) < 11 or not data.startswith(FTI_MAGIC):
        return False
    try:
        parse_fti(data)
    except FormatError:
        return False
    return True


def _read_seq_instrument_sequences(
    r: BinaryReader,
    ver: int,
    chip: str,
) -> tuple[list[tuple[bool, int]], dict[int, FTMSequence]]:
    seq_count = r.read_u8()
    if seq_count > 5:
        raise FormatError(f"FTI sequence count {seq_count} exceeds maximum (5).")
    bindings: list[tuple[bool, int]] = [(False, 0)] * 5
    embedded: dict[int, FTMSequence] = {}
    for seq_type in range(seq_count):
        enabled = r.read_u8()
        if enabled != 1:
            bindings[seq_type] = (False, 0)
            continue
        item_count = r.read_u32le()
        if item_count > _MAX_SEQ_ITEMS:
            raise FormatError(f"FTI sequence item count {item_count} exceeds maximum ({_MAX_SEQ_ITEMS}).")
        loop = r.read_i32le()
        release = r.read_i32le() if ver > 20 else -1
        setting = r.read_u32le() if ver >= 22 else 0
        if loop < -1 or (item_count > 0 and loop >= item_count) or (item_count == 0 and loop != -1):
            raise FormatError(f"FTI sequence loop point {loop} out of range for item_count={item_count}.")
        if release < -1 or (item_count > 0 and release >= item_count) or (item_count == 0 and release != -1):
            raise FormatError(f"FTI sequence release point {release} out of range for item_count={item_count}.")
        items = [r.read_i8() for _ in range(item_count)]
        bindings[seq_type] = (True, 0)
        embedded[seq_type] = FTMSequence(
            index=0,
            seq_type=seq_type,
            chip=chip,
            loop=loop,
            release=release,
            setting=setting,
            data=items,
        )
    return bindings, embedded


def _validate_fti_seq(seq: FTMSequence, *, label: str) -> None:
    if not isinstance(seq, FTMSequence):
        raise FormatError(f"Expected FTMSequence for {label}, got {type(seq).__name__}.")
    if not isinstance(seq.data, (list, tuple)):
        raise FormatError(f"Expected list of int for {label}.data, got {type(seq.data).__name__}.")
    n = len(seq.data)
    if n > _MAX_SEQ_ITEMS:
        raise FormatError(f"{label} length {n} exceeds maximum ({_MAX_SEQ_ITEMS}).")
    loop = validate_format_int(seq.loop, min_value=-1, max_value=n - 1 if n > 0 else -1, name=f"{label}.loop")
    rel = validate_format_int(seq.release, min_value=-1, max_value=n - 1 if n > 0 else -1, name=f"{label}.release")
    del loop, rel
    validate_format_int(seq.setting, min_value=0, max_value=0xFFFFFFFF, name=f"{label}.setting")
    for v in seq.data:
        validate_format_int(v, min_value=-128, max_value=127, name=f"{label}.data[]")


def _write_seq_instrument_sequences(w: BinaryWriter, inst: FTMInstrument) -> None:
    if not isinstance(inst.embedded_sequences, dict):
        raise FormatError(
            f"Expected dict for FTMInstrument.embedded_sequences, got {type(inst.embedded_sequences).__name__}."
        )
    w.write_u8(5)
    for seq_type in range(5):
        seq = inst.embedded_sequences.get(seq_type)
        # Emit any present embedded sequence (even if sequences[seq_type][0] was left at default False)
        if seq is not None:
            _validate_fti_seq(seq, label=f"FTI embedded_sequences[{seq_type}]")
            w.write_u8(1)
            w.write_u32le(len(seq.data))
            w.write_i32le(seq.loop)
            w.write_i32le(seq.release)
            w.write_u32le(seq.setting & 0xFFFFFFFF)
            for val in seq.data:
                w.write_i8(val)
        else:
            w.write_u8(0)


def parse_fti(data: bytes) -> FTMInstrument:
    """Parse a standalone FamiTracker / 0CC / Dn-FamiTracker ``.fti`` (v2.0..v2.5) instrument."""
    if len(data) < 7:
        raise TruncatedDataError("Truncated .fti header (expected at least 7 bytes).")
    if not data.startswith(FTI_MAGIC):
        raise FormatError(f"Invalid .fti signature {data[:3]!r} (expected b'FTI').")

    r = BinaryReader(data)
    r.read_bytes(3)  # "FTI"
    ver = _parse_fti_version(r.read_bytes(3))
    inst_type = r.read_u8()
    if inst_type not in _VALID_INST_TYPES:
        raise FormatError(f"Unsupported .fti instrument type {inst_type} (expected 1..6).")
    name_len = r.read_u32le()
    if name_len > 256:
        raise FormatError(f"FTI instrument name length {name_len} exceeds maximum (256).")
    name = r.read_bytes(name_len).decode("latin-1")
    chip = _CHIP_BY_TYPE[inst_type]

    inst = FTMInstrument(index=0, name=name, inst_type=inst_type)

    if inst_type in (INST_2A03, INST_VRC6, INST_N163, INST_S5B):
        bindings, embedded = _read_seq_instrument_sequences(r, ver, chip)
        inst.sequences = bindings
        inst.embedded_sequences = embedded

    if inst_type == INST_2A03:
        assign_count = r.read_u32le()
        if assign_count > 96:
            raise FormatError(f"FTI 2A03 DPCM assignment count {assign_count} exceeds maximum (96).")
        for _ in range(assign_count):
            raw_note = r.read_u8()
            # FamiTracker stores MIDI_NOTE(oct, note) + 1 (1..96); accept 0..96 safely
            note_idx = raw_note - 1 if raw_note >= 1 else 0
            if not (0 <= note_idx <= 95):
                raise FormatError(f"FTI DPCM assignment note {raw_note} out of range (1..96).")
            smp_idx = r.read_u8()
            if smp_idx > 64:
                raise FormatError(f"FTI DPCM sample index {smp_idx} out of range (0..64).")
            pitch_loop = r.read_u8()
            if (pitch_loop & 0x7F) > 15:
                raise FormatError(f"FTI DPCM pitch {pitch_loop & 0x7F} out of range (0..15).")
            delta = r.read_i8() if ver >= 24 else -1
            if delta < -1 or delta > 127:
                raise FormatError(f"FTI DPCM delta value {delta} out of range (-1..127).")
            if smp_idx > 0:
                inst.dpcm_keymap[note_idx] = (smp_idx, pitch_loop, delta)

        smp_count = r.read_u32le()
        if smp_count > 64:
            raise FormatError(f"FTI DPCM sample count {smp_count} exceeds maximum (64).")
        samples: list[FTMDPCMSample] = []
        for _ in range(smp_count):
            s_idx = r.read_u32le()
            if s_idx > 63:
                raise FormatError(f"FTI DPCM sample slot {s_idx} out of range (0..63).")
            s_nlen = r.read_u32le()
            if s_nlen > 256:
                raise FormatError(f"FTI DPCM sample name length {s_nlen} exceeds maximum (256).")
            s_name = r.read_bytes(s_nlen).decode("latin-1")
            s_size = r.read_u32le()
            if s_size > _MAX_DPCM_SAMPLE_SIZE:
                raise FormatError(f"FTI DPCM sample size {s_size} exceeds maximum ({_MAX_DPCM_SAMPLE_SIZE}).")
            s_raw = r.read_bytes(s_size)
            samples.append(FTMDPCMSample(index=s_idx, name=s_name, raw_payload=s_raw))
        inst.embedded_samples = samples

    elif inst_type == INST_VRC7:
        patch = r.read_u32le()
        if patch > 15:
            raise FormatError(f"FTI VRC7 patch {patch} out of range (0..15).")
        inst.vrc7_patch = patch
        inst.vrc7_regs = r.read_bytes(8)

    elif inst_type == INST_FDS:
        inst.fds_wave = [r.read_u8() & 0x3F for _ in range(64)]
        inst.fds_mod_table = [r.read_u8() & 0x07 for _ in range(32)]
        inst.fds_mod_rate = r.read_u32le()
        inst.fds_mod_depth = r.read_u32le()
        inst.fds_mod_delay = r.read_u32le()
        fds_seqs: list[FTMSequence] = []
        for seq_type in range(3):
            item_count = r.read_u32le()
            if item_count > _MAX_SEQ_ITEMS:
                raise FormatError(f"FTI FDS sequence length {item_count} exceeds maximum ({_MAX_SEQ_ITEMS}).")
            loop = r.read_i32le()
            release = r.read_i32le()
            setting = r.read_u32le()
            if loop < -1 or (item_count > 0 and loop >= item_count) or (item_count == 0 and loop != -1):
                raise FormatError(f"FTI FDS sequence loop point {loop} out of range for item_count={item_count}.")
            if release < -1 or (item_count > 0 and release >= item_count) or (item_count == 0 and release != -1):
                raise FormatError(f"FTI FDS sequence release point {release} out of range for item_count={item_count}.")
            items = [r.read_i8() for _ in range(item_count)]
            if ver <= 22 and seq_type == 0:
                items = [min(31, v * 2) if v >= 0 else v for v in items]
            fds_seqs.append(
                FTMSequence(
                    index=0,
                    seq_type=seq_type,
                    chip="fds",
                    loop=loop,
                    release=release,
                    setting=setting,
                    data=items,
                )
            )
        inst.fds_sequences = fds_seqs

    elif inst_type == INST_N163:
        wave_size = r.read_u32le()
        wave_pos = r.read_u32le()
        if ver >= 25:
            _auto_wave_pos = r.read_u32le()
        wave_count = r.read_u32le()
        if not (4 <= wave_size <= 240):
            raise FormatError(f"FTI N163 wave_size {wave_size} out of range (4..240).")
        if wave_pos >= 240:
            raise FormatError(f"FTI N163 wave_pos {wave_pos} out of range (0..239).")
        if not (1 <= wave_count <= 64):
            raise FormatError(f"FTI N163 wave_count {wave_count} out of range (1..64).")
        inst.n163_wave_size = wave_size
        inst.n163_wave_pos = wave_pos
        waves: list[list[int]] = []
        for _ in range(wave_count):
            waves.append([r.read_u8() & 0x0F for _ in range(wave_size)])
        inst.n163_waves = waves

    return inst


def serialize_fti(inst: FTMInstrument) -> bytes:
    """Serialize an :class:`FTMInstrument` into canonical FamiTracker 2.4 ``.fti`` bytes."""
    if not isinstance(inst, FTMInstrument):
        raise TypeError(f"Expected FTMInstrument, got {type(inst).__name__}.")
    if inst.inst_type not in _VALID_INST_TYPES:
        raise FormatError(f"Unsupported FTMInstrument.inst_type {inst.inst_type} (expected 1..6).")

    if not isinstance(inst.name, str):
        raise FormatError(f"Expected str for FTMInstrument.name, got {type(inst.name).__name__}.")
    try:
        name_bytes = inst.name.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise FormatError(f"FTMInstrument.name contains non-Latin-1 characters: {exc}") from exc
    if len(name_bytes) > 256:
        raise FormatError(f"FTMInstrument.name length {len(name_bytes)} exceeds 256 bytes.")

    w = BinaryWriter()
    w.write_bytes(FTI_MAGIC)
    w.write_bytes(FTI_CANONICAL_VERSION)
    w.write_u8(inst.inst_type)
    w.write_u32le(len(name_bytes))
    w.write_bytes(name_bytes)

    if inst.inst_type in (INST_2A03, INST_VRC6, INST_N163, INST_S5B):
        _write_seq_instrument_sequences(w, inst)

    if inst.inst_type == INST_2A03:
        if not isinstance(inst.dpcm_keymap, dict):
            raise FormatError(f"Expected dict for FTMInstrument.dpcm_keymap, got {type(inst.dpcm_keymap).__name__}.")
        validated_entries: list[tuple[int, tuple[int, int, int]]] = []
        for note, val in inst.dpcm_keymap.items():
            if not isinstance(val, (tuple, list)) or len(val) != 3:
                raise FormatError(f"FTMInstrument.dpcm_keymap[{note!r}] must be a 3-tuple (sample, pitch_loop, delta).")
            n = validate_format_int(note, min_value=0, max_value=95, name="dpcm_keymap note")
            s = validate_format_int(val[0], min_value=0, max_value=64, name="dpcm_keymap sample")
            p = validate_format_int(val[1], min_value=0, max_value=255, name="dpcm_keymap pitch_and_loop")
            if (p & 0x7F) > 15:
                raise FormatError(f"FTI DPCM pitch {p & 0x7F} out of range (0..15).")
            d = validate_format_int(val[2], min_value=-1, max_value=127, name="dpcm_keymap delta")
            if s > 0:
                validated_entries.append((n, (s, p, d)))
        validated_entries.sort(key=lambda item: item[0])
        w.write_u32le(len(validated_entries))
        used_sample_indices: set[int] = set()
        for n, (s, p, d) in validated_entries:
            w.write_u8(n + 1)
            w.write_u8(s)
            w.write_u8(p)
            w.write_i8(d)
            used_sample_indices.add(s - 1)

        if not isinstance(inst.embedded_samples, (list, tuple)):
            raise FormatError(
                f"Expected list of FTMDPCMSample for FTMInstrument.embedded_samples, got {type(inst.embedded_samples).__name__}."
            )
        for i, s_obj in enumerate(inst.embedded_samples):
            if not isinstance(s_obj, FTMDPCMSample):
                raise FormatError(f"Expected FTMDPCMSample at embedded_samples[{i}], got {type(s_obj).__name__}.")
        samples_by_idx = {s.index: s for s in inst.embedded_samples}
        emit_samples = [
            samples_by_idx[idx] for idx in sorted(used_sample_indices) if idx in samples_by_idx
        ]
        if not emit_samples and inst.embedded_samples and not validated_entries:
            emit_samples = list(inst.embedded_samples)
        if len(emit_samples) > 64:
            raise FormatError(f"FTI DPCM sample count {len(emit_samples)} exceeds maximum (64).")
        w.write_u32le(len(emit_samples))
        for smp in emit_samples:
            smp_idx = validate_format_int(smp.index, min_value=0, max_value=63, name="FTMDPCMSample.index")
            if not isinstance(smp.name, str):
                raise FormatError(f"Expected str for FTMDPCMSample.name, got {type(smp.name).__name__}.")
            try:
                s_name_b = smp.name.encode("latin-1")
            except UnicodeEncodeError as exc:
                raise FormatError(f"FTMDPCMSample.name contains non-Latin-1 characters: {exc}") from exc
            if len(s_name_b) > 255:
                s_name_b = s_name_b[:255]
            raw = smp.encoded_dpcm_bytes()
            if len(raw) > _MAX_DPCM_SAMPLE_SIZE:
                raise FormatError(f"FTI DPCM sample size {len(raw)} exceeds maximum ({_MAX_DPCM_SAMPLE_SIZE}).")
            w.write_u32le(smp_idx)
            w.write_u32le(len(s_name_b))
            w.write_bytes(s_name_b)
            w.write_u32le(len(raw))
            w.write_bytes(raw)

    elif inst.inst_type == INST_VRC7:
        patch = validate_format_int(inst.vrc7_patch, min_value=0, max_value=15, name="vrc7_patch")
        if not isinstance(inst.vrc7_regs, (bytes, bytearray)):
            raise FormatError(f"Expected bytes for FTMInstrument.vrc7_regs, got {type(inst.vrc7_regs).__name__}.")
        if len(inst.vrc7_regs) != 8:
            raise FormatError(f"FTMInstrument.vrc7_regs must be 8 bytes, got {len(inst.vrc7_regs)}.")
        w.write_u32le(patch)
        w.write_bytes(bytes(inst.vrc7_regs))

    elif inst.inst_type == INST_FDS:
        if not isinstance(inst.fds_wave, (list, tuple)):
            raise FormatError(f"Expected list of int for FTMInstrument.fds_wave, got {type(inst.fds_wave).__name__}.")
        if not isinstance(inst.fds_mod_table, (list, tuple)):
            raise FormatError(
                f"Expected list of int for FTMInstrument.fds_mod_table, got {type(inst.fds_mod_table).__name__}."
            )
        if not isinstance(inst.fds_sequences, (list, tuple)):
            raise FormatError(
                f"Expected list of FTMSequence for FTMInstrument.fds_sequences, got {type(inst.fds_sequences).__name__}."
            )
        wave = (list(inst.fds_wave) + [0] * 64)[:64]
        mod_table = (list(inst.fds_mod_table) + [0] * 32)[:32]
        for v in wave:
            w.write_u8(validate_format_int(v, min_value=0, max_value=63, name="fds_wave[]"))
        for v in mod_table:
            w.write_u8(validate_format_int(v, min_value=0, max_value=7, name="fds_mod_table[]"))
        w.write_u32le(validate_format_int(inst.fds_mod_rate, min_value=0, max_value=0xFFFFFFFF, name="fds_mod_rate"))
        w.write_u32le(validate_format_int(inst.fds_mod_depth, min_value=0, max_value=0xFFFFFFFF, name="fds_mod_depth"))
        w.write_u32le(validate_format_int(inst.fds_mod_delay, min_value=0, max_value=0xFFFFFFFF, name="fds_mod_delay"))
        for seq_type in range(3):
            seq = (
                inst.fds_sequences[seq_type]
                if seq_type < len(inst.fds_sequences)
                else FTMSequence(index=0, seq_type=seq_type, chip="fds")
            )
            _validate_fti_seq(seq, label=f"FTI fds_sequences[{seq_type}]")
            w.write_u32le(len(seq.data))
            w.write_i32le(seq.loop)
            w.write_i32le(seq.release)
            w.write_u32le(seq.setting & 0xFFFFFFFF)
            for v in seq.data:
                w.write_i8(v)

    elif inst.inst_type == INST_N163:
        if not isinstance(inst.n163_waves, (list, tuple)):
            raise FormatError(f"Expected list of waves for FTMInstrument.n163_waves, got {type(inst.n163_waves).__name__}.")
        raw_wsize = validate_format_int(inst.n163_wave_size, min_value=0, max_value=240, name="n163_wave_size")
        waves: list[list[int]] | list[tuple[int, ...]] | tuple[list[int], ...]
        if inst.n163_waves:
            for i, wv in enumerate(inst.n163_waves):
                if not isinstance(wv, (list, tuple)):
                    raise FormatError(f"Expected list of int at n163_waves[{i}], got {type(wv).__name__}.")
            waves = list(inst.n163_waves)
        else:
            waves = [[0] * max(4, raw_wsize or 16)]
        if len(waves) > 64:
            raise FormatError(f"N163 wave_count {len(waves)} exceeds maximum (64).")
        wave_size = raw_wsize or len(waves[0])
        if not (4 <= wave_size <= 240):
            raise FormatError(f"N163 wave_size {wave_size} out of range (4..240).")
        wave_pos = validate_format_int(inst.n163_wave_pos, min_value=0, max_value=239, name="n163_wave_pos")
        w.write_u32le(wave_size)
        w.write_u32le(wave_pos)
        w.write_u32le(len(waves))
        for wave in waves:
            padded = (list(wave) + [0] * wave_size)[:wave_size]
            for v in padded:
                w.write_u8(validate_format_int(v, min_value=0, max_value=15, name="n163_waves[][]"))

    return w.to_bytes()


def probe_fti(path: str, data: bytes) -> InstrumentProbeResult:
    """Inspect a standalone FamiTracker ``.fti`` payload without raising on corruption."""
    if not data.startswith(FTI_MAGIC):
        return InstrumentProbeResult(
            path=path,
            detected_format="fti",
            supported=False,
            loader="FTMInstrument",
            warnings=(),
            errors=("Missing .fti signature ('FTI').",),
            metadata={},
        )
    try:
        inst = parse_fti(data)
    except FormatError as exc:
        return InstrumentProbeResult(
            path=path,
            detected_format="fti",
            supported=False,
            loader="FTMInstrument",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    ver_str = data[3:6].decode("ascii", errors="replace")
    return InstrumentProbeResult(
        path=path,
        detected_format="fti",
        supported=True,
        loader="FTMInstrument",
        warnings=(),
        errors=(),
        metadata={
            "name": inst.name,
            "version": ver_str,
            "inst_type": inst.inst_type,
            "chip": _CHIP_BY_TYPE.get(inst.inst_type, "unknown"),
            "n_sequences": len(inst.embedded_sequences) if inst.inst_type != INST_FDS else len(inst.fds_sequences),
            "n_samples": len(inst.embedded_samples),
        },
    )
