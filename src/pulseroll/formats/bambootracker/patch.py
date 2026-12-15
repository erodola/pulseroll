"""Standalone BambooTracker instrument (``.bti``: ``BambooTrackerIst``) probe, parser, and serializer."""

from __future__ import annotations

from ..._binary import BinaryReader, BinaryWriter
from ..._validation import validate_format_int
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...instruments import InstrumentProbeResult
from .instruments import (
    BTM_INST_ADPCM,
    BTM_INST_DRUMKIT,
    BTM_INST_FM,
    BTM_INST_SSG,
    PROP_ADPCM_ARPEGGIO,
    PROP_ADPCM_ENVELOPE,
    PROP_ADPCM_PAN,
    PROP_ADPCM_PITCH,
    PROP_ADPCM_SAMPLE,
    PROP_FM_ARPEGGIO,
    PROP_FM_ENVELOPE,
    PROP_FM_LFO,
    PROP_FM_OPSEQ_END,
    PROP_FM_OPSEQ_START,
    PROP_FM_PAN,
    PROP_FM_PITCH,
    PROP_SSG_ARPEGGIO,
    PROP_SSG_ENVELOPE,
    PROP_SSG_PITCH,
    PROP_SSG_TONE_NOISE,
    PROP_SSG_WAVEFORM,
    BTMADPCMSample,
    BTMDrumkitEntry,
    BTMFMEnvelope,
    BTMFMLFO,
    BTMFMOperator,
    BTMInstrument,
    BTMProperties,
    BTMSequence,
    BTMSequenceLoop,
)

__all__ = [
    "BTI_LATEST_VERSION_BCD",
    "BTI_MAGIC",
    "is_damaged_bti",
    "is_valid_bti",
    "parse_bti",
    "probe_bti",
    "serialize_bti",
]

BTI_MAGIC: bytes = b"BambooTrackerIst"
BTI_LATEST_VERSION_BCD: int = 0x010501  # v1.5.1
_MAX_BTI_SAMPLE_BYTES = 16 * 1024 * 1024
_MAX_BTI_SEQ_LEN = 4096


def _read_bti_sequence(
    r: BinaryReader,
    *,
    prop_id: int,
    bti_ver: int,
    entry_end: int,
    index: int = 0,
) -> BTMSequence:
    def _need(n: int) -> None:
        if r.tell() + n > entry_end:
            raise TruncatedDataError(f"Truncated BTI INSTPROP 0x{prop_id:02X} sequence.")

    _need(2)
    seq_len = r.read_u16le()
    if seq_len > _MAX_BTI_SEQ_LEN:
        raise FormatError(f"BTI sequence length {seq_len} exceeds maximum ({_MAX_BTI_SEQ_LEN}).")

    data: list[int] = []
    subdata: list[int] | None = None

    if prop_id == PROP_SSG_WAVEFORM:
        subdata = []
        for _ in range(seq_len):
            _need(2)
            val = r.read_u16le()
            if bti_ver < 0x010200:
                if val == 3:
                    val = 4
                elif val == 4:
                    val = 5
            if bti_ver >= 0x010200:
                _need(4)
                sub = r.read_i32le()
            else:
                _need(2)
                raw_sub = r.read_u16le()
                if val in (4, 5, 6) and raw_sub < 3072:
                    freq = 440.0 * (2.0 ** ((raw_sub / 32.0 - 57.0) / 12.0))
                    sub = round(62400.0 / freq)
                else:
                    sub = -1
            data.append(val)
            subdata.append(sub)
    elif prop_id == PROP_SSG_ENVELOPE:
        subdata = []
        for _ in range(seq_len):
            _need(2)
            val = r.read_u16le()
            if bti_ver >= 0x010200:
                _need(4)
                sub = r.read_i32le()
            else:
                _need(2)
                sub = r.read_i16le()
            data.append(val)
            subdata.append(sub)
    elif PROP_FM_OPSEQ_START <= prop_id <= PROP_FM_OPSEQ_END:
        for _ in range(seq_len):
            _need(2)
            data.append(r.read_u16le())
            if bti_ver < 0x010201:
                _need(2)
                r.skip(2)
    elif prop_id in (PROP_FM_ARPEGGIO, PROP_FM_PITCH, PROP_SSG_ARPEGGIO, PROP_SSG_PITCH):
        for _ in range(seq_len):
            _need(2)
            data.append(r.read_u16le())
            if bti_ver < 0x010200:
                _need(2)
                r.skip(2)
    elif prop_id == PROP_SSG_TONE_NOISE:
        for _ in range(seq_len):
            _need(2)
            val = r.read_u16le()
            if bti_ver < 0x010300 and val > 0:
                tmp = val - 1
                val = (tmp // 32) * 32 + (31 - (tmp % 32)) + 1
            if bti_ver < 0x010200:
                _need(2)
                r.skip(2)
            data.append(val)
    elif prop_id == PROP_ADPCM_ENVELOPE:
        for _ in range(seq_len):
            _need(2)
            data.append(r.read_u16le())
            if bti_ver < 0x010500:
                _need(4)
                r.skip(4)
    elif prop_id in (PROP_FM_PAN, PROP_ADPCM_PAN):
        if seq_len == 0:
            raise FormatError(f"BTI pan sequence 0x{prop_id:02X} cannot have length 0.")
        for _ in range(seq_len):
            _need(2)
            val = r.read_u16le()
            if val > 3:
                raise FormatError(f"Invalid BTI pan value {val} (expected 0..3).")
            data.append(val)
    else:
        for _ in range(seq_len):
            _need(2)
            data.append(r.read_u16le())

    _need(2)
    loop_cnt = r.read_u16le()
    loops: list[BTMSequenceLoop] = []
    for _ in range(loop_cnt):
        _need(5)
        loops.append(BTMSequenceLoop(begin=r.read_u16le(), end=r.read_u16le(), times=r.read_u8()))

    _need(1)
    rel_type = r.read_u8()
    rel_pos = 0
    if rel_type in (1, 2, 3):
        if rel_type in (2, 3) and prop_id not in (PROP_SSG_ENVELOPE, PROP_ADPCM_ENVELOPE):
            raise FormatError(f"Unsupported BTI release type {rel_type} for INSTPROP 0x{prop_id:02X}.")
        _need(2)
        pos_val = r.read_u16le()
        if pos_val < seq_len:
            rel_pos = pos_val
        else:
            rel_type = 0
            rel_pos = 0
    elif rel_type != 0:
        raise FormatError(f"Invalid BTI sequence release type {rel_type}.")

    seq_type = 0
    has_seq_type = prop_id not in (PROP_FM_PAN, PROP_ADPCM_PAN) and (
        bti_ver >= 0x010001 or prop_id in (PROP_ADPCM_ENVELOPE, PROP_ADPCM_ARPEGGIO, PROP_ADPCM_PITCH)
    )
    if has_seq_type and r.tell() < entry_end:
        raw_st = r.read_u8()
        if prop_id in (PROP_FM_ARPEGGIO, PROP_SSG_ARPEGGIO, PROP_ADPCM_ARPEGGIO):
            if raw_st in (0, 1, 2):
                seq_type = raw_st
            elif bti_ver < 0x010203:
                seq_type = 0
            else:
                raise FormatError(f"Invalid BTI arpeggio sequence type {raw_st}.")
        elif prop_id in (PROP_FM_PITCH, PROP_SSG_PITCH, PROP_ADPCM_PITCH):
            if raw_st in (0, 2):
                seq_type = raw_st
            elif bti_ver < 0x010203:
                seq_type = 0
            else:
                raise FormatError(f"Invalid BTI pitch sequence type {raw_st}.")

    return BTMSequence(
        prop_id=prop_id,
        index=index,
        data=data,
        subdata=subdata,
        loops=loops,
        release_type=rel_type,
        release_pos=rel_pos,
        seq_type=seq_type,
    )


def _write_bti_sequence(w: BinaryWriter, seq: BTMSequence) -> None:
    if not isinstance(seq, BTMSequence):
        raise FormatError(f"Expected BTMSequence, got {type(seq).__name__}.")
    prop_id = validate_format_int(seq.prop_id, min_value=0, max_value=255, name="seq.prop_id")
    if not isinstance(seq.data, (list, tuple)):
        raise FormatError(f"Expected list of int for BTMSequence.data, got {type(seq.data).__name__}.")
    if len(seq.data) > _MAX_BTI_SEQ_LEN:
        raise FormatError(f"BTI sequence length {len(seq.data)} exceeds maximum ({_MAX_BTI_SEQ_LEN}).")
    if not isinstance(seq.loops, (list, tuple)):
        raise FormatError(f"Expected list of BTMSequenceLoop for BTMSequence.loops, got {type(seq.loops).__name__}.")
    if len(seq.loops) > 0xFFFF:
        raise FormatError(f"BTI sequence loop count {len(seq.loops)} exceeds maximum (65535).")
    if prop_id in (PROP_FM_PAN, PROP_ADPCM_PAN):
        if not seq.data:
            raise FormatError(f"BTI pan sequence 0x{prop_id:02X} cannot be empty.")
        for v in seq.data:
            validate_format_int(v, min_value=0, max_value=3, name="pan sequence data[]")
    rel_type = validate_format_int(seq.release_type, min_value=0, max_value=3, name="seq.release_type")
    if rel_type in (2, 3) and prop_id not in (PROP_SSG_ENVELOPE, PROP_ADPCM_ENVELOPE):
        raise FormatError(f"Unsupported release_type {rel_type} for BTI sequence 0x{prop_id:02X}.")
    rel_pos = 0
    if rel_type != 0:
        rel_pos = validate_format_int(seq.release_pos, min_value=0, max_value=0xFFFF, name="seq.release_pos")
        if rel_pos >= len(seq.data):
            raise FormatError(
                f"BTI sequence release_pos ({rel_pos}) must be < len(data) ({len(seq.data)})."
            )
    seq_type = 0
    if prop_id not in (PROP_FM_PAN, PROP_ADPCM_PAN):
        seq_type = validate_format_int(seq.seq_type, min_value=0, max_value=2, name="seq.seq_type")
        if prop_id in (PROP_FM_PITCH, PROP_SSG_PITCH, PROP_ADPCM_PITCH) and seq_type not in (0, 2):
            raise FormatError(f"Invalid BTI pitch sequence type {seq_type} (expected 0 or 2).")
    w.write_u8(prop_id)
    body = BinaryWriter()
    body.write_u16le(len(seq.data))
    if prop_id in (PROP_SSG_WAVEFORM, PROP_SSG_ENVELOPE):
        if seq.subdata is not None and not isinstance(seq.subdata, (list, tuple)):
            raise FormatError(f"Expected list of int or None for BTMSequence.subdata, got {type(seq.subdata).__name__}.")
        subs = seq.subdata if seq.subdata is not None else [-1] * len(seq.data)
        if len(subs) != len(seq.data):
            raise FormatError(
                f"BTI sequence 0x{prop_id:02X} subdata length ({len(subs)}) does not match data length ({len(seq.data)})."
            )
        for v, s in zip(seq.data, subs, strict=True):
            body.write_u16le(validate_format_int(v, min_value=0, max_value=0xFFFF, name="seq.data[]"))
            body.write_i32le(validate_format_int(s, min_value=-0x80000000, max_value=0x7FFFFFFF, name="seq.subdata[]"))
    else:
        for v in seq.data:
            body.write_u16le(validate_format_int(v, min_value=0, max_value=0xFFFF, name="seq.data[]"))
    body.write_u16le(len(seq.loops))
    for i, lp in enumerate(seq.loops):
        if not isinstance(lp, BTMSequenceLoop):
            raise FormatError(f"Expected BTMSequenceLoop at seq.loops[{i}], got {type(lp).__name__}.")
        body.write_u16le(validate_format_int(lp.begin, min_value=0, max_value=0xFFFF, name="loop.begin"))
        body.write_u16le(validate_format_int(lp.end, min_value=0, max_value=0xFFFF, name="loop.end"))
        body.write_u8(validate_format_int(lp.times, min_value=0, max_value=255, name="loop.times"))
    body.write_u8(rel_type)
    if rel_type != 0:
        body.write_u16le(rel_pos)
    if prop_id not in (PROP_FM_PAN, PROP_ADPCM_PAN):
        body.write_u8(seq_type)
    raw = body.to_bytes()
    ofs = 2 + len(raw)
    if ofs > 0xFFFF:
        raise FormatError(f"BTI sequence 0x{prop_id:02X} block size {ofs} exceeds 65535 bytes.")
    w.write_u16le(ofs)
    w.write_bytes(raw)


def _read_bti_fm_envelope(r: BinaryReader, index: int = 0) -> BTMFMEnvelope:
    b0 = r.read_u8()
    al = (b0 >> 4) & 0x07
    fb = b0 & 0x07
    ops: list[BTMFMOperator] = []
    for _ in range(4):
        t0 = r.read_u8()
        t1 = r.read_u8()
        t2 = r.read_u8()
        t3 = r.read_u8()
        tl = r.read_u8()
        t5 = r.read_u8()
        ops.append(
            BTMFMOperator(
                enabled=bool(t0 & 0x20),
                ar=t0 & 0x1F,
                ks=(t1 >> 5) & 0x03,
                dr=t1 & 0x1F,
                dt=(t2 >> 5) & 0x07,
                sr=t2 & 0x1F,
                sl=(t3 >> 4) & 0x0F,
                rr=t3 & 0x0F,
                tl=min(127, tl),
                ml=t5 & 0x0F,
                ssg_eg=-1 if (t5 & 0x80) else ((t5 >> 4) & 0x07),
            )
        )
    return BTMFMEnvelope(index=index, al=al, fb=fb, operators=ops)


def _write_bti_fm_envelope(w: BinaryWriter, env: BTMFMEnvelope) -> None:
    if not isinstance(env, BTMFMEnvelope) or not isinstance(env.operators, (list, tuple)) or len(env.operators) != 4:
        raise FormatError("BTMFMEnvelope must have exactly 4 operators.")
    w.write_u8(PROP_FM_ENVELOPE)
    body = BinaryWriter()
    al = validate_format_int(env.al, min_value=0, max_value=7, name="env.al")
    fb = validate_format_int(env.fb, min_value=0, max_value=7, name="env.fb")
    body.write_u8((al << 4) | fb)
    for i, op in enumerate(env.operators):
        if not isinstance(op, BTMFMOperator):
            raise FormatError(f"Expected BTMFMOperator at env.operators[{i}], got {type(op).__name__}.")
        ar = validate_format_int(op.ar, min_value=0, max_value=31, name="op.ar")
        ks = validate_format_int(op.ks, min_value=0, max_value=3, name="op.ks")
        dr = validate_format_int(op.dr, min_value=0, max_value=31, name="op.dr")
        dt = validate_format_int(op.dt, min_value=0, max_value=7, name="op.dt")
        sr = validate_format_int(op.sr, min_value=0, max_value=31, name="op.sr")
        sl = validate_format_int(op.sl, min_value=0, max_value=15, name="op.sl")
        rr = validate_format_int(op.rr, min_value=0, max_value=15, name="op.rr")
        tl = validate_format_int(op.tl, min_value=0, max_value=127, name="op.tl")
        ml = validate_format_int(op.ml, min_value=0, max_value=15, name="op.ml")
        ssg_eg = validate_format_int(op.ssg_eg, min_value=-1, max_value=7, name="op.ssg_eg")
        body.write_u8((0x20 if op.enabled else 0) | ar)
        body.write_u8((ks << 5) | dr)
        body.write_u8((dt << 5) | sr)
        body.write_u8((sl << 4) | rr)
        body.write_u8(tl)
        ssg_bits = 0x80 if ssg_eg < 0 else (ssg_eg << 4)
        body.write_u8(ssg_bits | ml)
    raw = body.to_bytes()
    w.write_u8(1 + len(raw))
    w.write_bytes(raw)


def _read_bti_fm_lfo(r: BinaryReader, index: int = 0) -> BTMFMLFO:
    b0 = r.read_u8()
    b1 = r.read_u8()
    cnt = r.read_u8()
    return BTMFMLFO(
        index=index,
        freq=(b0 >> 4) & 0x07,
        pms=b0 & 0x07,
        ams=b1 & 0x03,
        am=(bool(b1 & 0x10), bool(b1 & 0x20), bool(b1 & 0x40), bool(b1 & 0x80)),
        count=cnt,
    )


def _write_bti_fm_lfo(w: BinaryWriter, lfo: BTMFMLFO) -> None:
    if not isinstance(lfo, BTMFMLFO):
        raise FormatError(f"Expected BTMFMLFO, got {type(lfo).__name__}.")
    if not isinstance(lfo.am, (tuple, list)) or len(lfo.am) < 4:
        raise FormatError("BTMFMLFO.am must be a 4-element boolean sequence.")
    freq = validate_format_int(lfo.freq, min_value=0, max_value=7, name="lfo.freq")
    pms = validate_format_int(lfo.pms, min_value=0, max_value=7, name="lfo.pms")
    ams = validate_format_int(lfo.ams, min_value=0, max_value=3, name="lfo.ams")
    count = validate_format_int(lfo.count, min_value=0, max_value=255, name="lfo.count")
    w.write_u8(PROP_FM_LFO)
    w.write_u8(4)
    w.write_u8((freq << 4) | pms)
    am_bits = (
        (0x10 if lfo.am[0] else 0)
        | (0x20 if lfo.am[1] else 0)
        | (0x40 if lfo.am[2] else 0)
        | (0x80 if lfo.am[3] else 0)
    )
    w.write_u8(am_bits | ams)
    w.write_u8(count)


def _read_bti_adpcm_sample(
    r: BinaryReader,
    *,
    bti_ver: int,
    entry_end: int,
    index: int,
) -> BTMADPCMSample:
    if r.tell() + 8 > entry_end:
        raise TruncatedDataError("Truncated BTI ADPCM sample header.")
    root_key = r.read_u8()
    if root_key > 95:
        raise FormatError(f"Invalid BTI ADPCM root_key {root_key} (expected 0..95).")
    root_delta_n = r.read_u16le()
    repeat = bool(r.read_u8())
    smp_len = r.read_u32le()
    if smp_len > _MAX_BTI_SAMPLE_BYTES or r.tell() + smp_len > entry_end:
        raise TruncatedDataError(f"Truncated or oversized BTI ADPCM sample ({smp_len} bytes).")
    raw_adpcm = r.read_bytes(smp_len)
    rep_b = 0
    rep_e = max(0, (smp_len // 32) - 1) if repeat and smp_len >= 32 else 0
    if bti_ver >= 0x010501 and r.tell() + 4 <= entry_end:
        rep_b = r.read_u16le()
        rep_e = r.read_u16le()
    return BTMADPCMSample(
        index=index,
        root_key=root_key,
        root_delta_n=root_delta_n,
        repeat=repeat,
        repeat_begin=rep_b,
        repeat_end=rep_e,
        raw_adpcm=raw_adpcm,
    )


def _write_bti_adpcm_sample(w: BinaryWriter, smp: BTMADPCMSample) -> None:
    if not isinstance(smp, BTMADPCMSample):
        raise FormatError(f"Expected BTMADPCMSample, got {type(smp).__name__}.")
    root_key = validate_format_int(smp.root_key, min_value=0, max_value=95, name="BTMADPCMSample.root_key")
    root_delta_n = validate_format_int(smp.root_delta_n, min_value=0, max_value=0xFFFF, name="BTMADPCMSample.root_delta_n")
    repeat_begin = validate_format_int(smp.repeat_begin, min_value=0, max_value=0xFFFF, name="BTMADPCMSample.repeat_begin")
    repeat_end = validate_format_int(smp.repeat_end, min_value=0, max_value=0xFFFF, name="BTMADPCMSample.repeat_end")
    raw = smp.raw_adpcm_bytes()
    if len(raw) > _MAX_BTI_SAMPLE_BYTES:
        raise FormatError(f"BTI ADPCM sample size {len(raw)} exceeds maximum ({_MAX_BTI_SAMPLE_BYTES}).")
    w.write_u8(PROP_ADPCM_SAMPLE)
    body = BinaryWriter()
    body.write_u8(root_key)
    body.write_u16le(root_delta_n)
    body.write_u8(1 if smp.repeat else 0)
    body.write_u32le(len(raw))
    body.write_bytes(raw)
    body.write_u16le(repeat_begin)
    body.write_u16le(repeat_end)
    payload = body.to_bytes()
    w.write_u32le(4 + len(payload))
    w.write_bytes(payload)


def is_damaged_bti(data: bytes, filename: str = "") -> bool:
    del filename
    return data.startswith(BTI_MAGIC)


def is_valid_bti(data: bytes, filename: str = "") -> bool:
    del filename
    if len(data) < 36 or not data.startswith(BTI_MAGIC):
        return False
    try:
        parse_bti(data)
    except (FormatError, UnsupportedFormatError):
        return False
    return True


def parse_bti(data: bytes) -> BTMInstrument:
    """Parse a standalone BambooTracker ``.bti`` (``BambooTrackerIst``) instrument with embedded properties."""
    if len(data) < 24:
        raise TruncatedDataError("Truncated BambooTracker .bti header (expected at least 24 bytes).")
    if not data.startswith(BTI_MAGIC):
        raise FormatError(f"Invalid .bti signature {data[:16]!r} (expected b'BambooTrackerIst').")

    r = BinaryReader(data)
    r.read_bytes(16)
    eof_ofs_pos = r.tell()
    eof_ofs = r.read_u32le()
    eof_end = eof_ofs_pos + eof_ofs
    if eof_ofs < 8 or eof_end > len(data):
        raise TruncatedDataError(f"BTI EOF offset out of bounds (need {eof_end}, got {len(data)}).")
    bti_ver = r.read_u32le()
    if bti_ver > 0x010600:
        raise UnsupportedFormatError(f"Unsupported BambooTracker .bti version 0x{bti_ver:06X}.")

    # INSTRMNT section
    if r.tell() + 12 > eof_end or r.read_bytes(8) != b"INSTRMNT":
        raise FormatError("Missing or truncated INSTRMNT section in .bti file.")
    inst_ofs_pos = r.tell()
    inst_ofs = r.read_u32le()
    inst_end = inst_ofs_pos + inst_ofs
    if inst_ofs < 4 or inst_end > eof_end:
        raise TruncatedDataError("BTI INSTRMNT section offset out of bounds.")

    name_len = r.read_u32le()
    if name_len > 4096 or r.tell() + name_len > inst_end:
        raise TruncatedDataError("Truncated BTI instrument name.")
    name = r.read_bytes(name_len).decode("utf-8", errors="replace") if name_len else ""
    if r.tell() + 1 > inst_end:
        raise TruncatedDataError("Truncated BTI instrument type.")
    inst_type = r.read_u8()
    if inst_type not in (BTM_INST_FM, BTM_INST_SSG, BTM_INST_ADPCM, BTM_INST_DRUMKIT):
        raise FormatError(f"Unknown BambooTracker .bti instrument type 0x{inst_type:02X}.")

    inst = BTMInstrument(index=0, name=name, inst_type=inst_type)
    # Mapping of target slot (0..4) -> occurrence order in INSTPROP for FM arp/pitch
    fm_arp_slots: dict[int, int] = {}
    fm_pt_slots: dict[int, int] = {}
    drumkit_raw_entries: list[tuple[int, int, int, int]] = []

    if inst_type == BTM_INST_FM:
        if r.tell() + 1 > inst_end:
            raise TruncatedDataError("Truncated BTI FM env_reset byte.")
        rst = r.read_u8()
        inst.env_reset = [bool(rst & (1 << i)) for i in range(5)]
        if bti_ver >= 0x010100:
            if r.tell() + 10 > inst_end:
                raise TruncatedDataError("Truncated BTI FM arp/pitch mapping bytes.")
            all_arp = r.read_u8()
            if not (all_arp & 0x80):
                fm_arp_slots[0] = all_arp & 0x7F
            for op_i in range(1, 5):
                val = r.read_u8()
                if not (val & 0x80):
                    fm_arp_slots[op_i] = val & 0x7F
            all_pt = r.read_u8()
            if not (all_pt & 0x80):
                fm_pt_slots[0] = all_pt & 0x7F
            for op_i in range(1, 5):
                val = r.read_u8()
                if not (val & 0x80):
                    fm_pt_slots[op_i] = val & 0x7F
    elif inst_type in (BTM_INST_SSG, BTM_INST_ADPCM):
        pass
    elif inst_type == BTM_INST_DRUMKIT:
        if r.tell() + 1 > inst_end:
            raise TruncatedDataError("Truncated BTI drumkit key count.")
        k_cnt = r.read_u8()
        if k_cnt > 96:
            raise FormatError(f"BTI drumkit key count {k_cnt} exceeds 96.")
        entry_size = 4 if bti_ver >= 0x010500 else 3
        if r.tell() + k_cnt * entry_size > inst_end:
            raise TruncatedDataError("Truncated BTI drumkit key entries.")
        for _ in range(k_cnt):
            key = r.read_u8()
            if key > 95:
                raise FormatError(f"Invalid BTI drumkit key {key} (expected 0..95).")
            smp_ref = r.read_u8()
            if smp_ref >= 128:
                raise FormatError(f"Invalid BTI drumkit sample reference {smp_ref} (expected 0..127).")
            pitch = r.read_i8()
            pan = r.read_u8() if bti_ver >= 0x010500 else 3
            if pan > 3:
                raise FormatError(f"Invalid BTI drumkit pan {pan} (expected 0..3).")
            drumkit_raw_entries.append((key, smp_ref, pitch, pan))

    r.seek(inst_end)

    # INSTPROP section
    if r.tell() + 12 > eof_end or r.read_bytes(8) != b"INSTPROP":
        raise FormatError("Missing or truncated INSTPROP section in .bti file.")
    prop_ofs_pos = r.tell()
    prop_ofs = r.read_u32le()
    prop_end = prop_ofs_pos + prop_ofs
    if prop_ofs < 4 or prop_end > eof_end:
        raise TruncatedDataError("BTI INSTPROP section offset out of bounds.")

    props = BTMProperties()
    embedded_samples: list[BTMADPCMSample] = []
    arp_occurrence = 0
    pt_occurrence = 0
    sample_occurrence = 0

    while r.tell() < prop_end:
        prop_id = r.read_u8()
        if prop_id == PROP_FM_ENVELOPE:
            ofs_pos = r.tell()
            ofs = r.read_u8()
            e_end = ofs_pos + ofs
            if ofs < 26 or e_end > prop_end:
                raise TruncatedDataError("Truncated BTI FM envelope block.")
            env = _read_bti_fm_envelope(r, index=0)
            props.fm_envelopes[0] = env
            inst.env_idx = 0
            r.seek(e_end)
        elif prop_id == PROP_FM_LFO:
            ofs_pos = r.tell()
            ofs = r.read_u8()
            e_end = ofs_pos + ofs
            if ofs < 4 or e_end > prop_end:
                raise TruncatedDataError("Truncated BTI FM LFO block.")
            lfo = _read_bti_fm_lfo(r, index=0)
            props.fm_lfos[0] = lfo
            inst.lfo_enabled = True
            inst.lfo_idx = 0
            r.seek(e_end)
        elif PROP_FM_OPSEQ_START <= prop_id <= PROP_FM_OPSEQ_END:
            ofs_pos = r.tell()
            ofs = r.read_u16le()
            e_end = ofs_pos + ofs
            if ofs < 2 or e_end > prop_end:
                raise TruncatedDataError(f"Truncated BTI FM opseq 0x{prop_id:02X}.")
            seq = _read_bti_sequence(r, prop_id=prop_id, bti_ver=bti_ver, entry_end=e_end, index=0)
            props.sequences[(prop_id, 0)] = seq
            op_idx = prop_id - PROP_FM_OPSEQ_START
            inst.opseq_enabled[op_idx] = True
            inst.opseq_idx[op_idx] = 0
            r.seek(e_end)
        elif prop_id == PROP_FM_ARPEGGIO:
            ofs_pos = r.tell()
            ofs = r.read_u16le()
            e_end = ofs_pos + ofs
            if ofs < 2 or e_end > prop_end:
                raise TruncatedDataError("Truncated BTI FM arpeggio block.")
            if arp_occurrence >= 128:
                raise FormatError("BTI FM arpeggio entry count exceeds maximum (128).")
            seq_idx = arp_occurrence
            seq = _read_bti_sequence(r, prop_id=prop_id, bti_ver=bti_ver, entry_end=e_end, index=seq_idx)
            props.sequences[(prop_id, seq_idx)] = seq
            if bti_ver >= 0x010100:
                for slot_i, target_occ in fm_arp_slots.items():
                    if target_occ == arp_occurrence:
                        inst.arp_enabled[slot_i] = True
                        inst.arp_idx[slot_i] = seq_idx
            else:
                inst.arp_enabled[0] = True
                inst.arp_idx[0] = seq_idx
            arp_occurrence += 1
            r.seek(e_end)
        elif prop_id == PROP_FM_PITCH:
            ofs_pos = r.tell()
            ofs = r.read_u16le()
            e_end = ofs_pos + ofs
            if ofs < 2 or e_end > prop_end:
                raise TruncatedDataError("Truncated BTI FM pitch block.")
            if pt_occurrence >= 128:
                raise FormatError("BTI FM pitch entry count exceeds maximum (128).")
            seq_idx = pt_occurrence
            seq = _read_bti_sequence(r, prop_id=prop_id, bti_ver=bti_ver, entry_end=e_end, index=seq_idx)
            props.sequences[(prop_id, seq_idx)] = seq
            if bti_ver >= 0x010100:
                for slot_i, target_occ in fm_pt_slots.items():
                    if target_occ == pt_occurrence:
                        inst.pitch_enabled[slot_i] = True
                        inst.pitch_idx[slot_i] = seq_idx
            else:
                inst.pitch_enabled[0] = True
                inst.pitch_idx[0] = seq_idx
            pt_occurrence += 1
            r.seek(e_end)
        elif prop_id == PROP_FM_PAN:
            ofs_pos = r.tell()
            ofs = r.read_u16le()
            e_end = ofs_pos + ofs
            if ofs < 2 or e_end > prop_end:
                raise TruncatedDataError("Truncated BTI FM pan block.")
            seq = _read_bti_sequence(r, prop_id=prop_id, bti_ver=bti_ver, entry_end=e_end, index=0)
            props.sequences[(prop_id, 0)] = seq
            inst.pan_enabled = True
            inst.pan_idx = 0
            r.seek(e_end)
        elif prop_id in (
            PROP_SSG_WAVEFORM,
            PROP_SSG_TONE_NOISE,
            PROP_SSG_ENVELOPE,
            PROP_SSG_ARPEGGIO,
            PROP_SSG_PITCH,
            PROP_ADPCM_ENVELOPE,
            PROP_ADPCM_ARPEGGIO,
            PROP_ADPCM_PITCH,
            PROP_ADPCM_PAN,
        ):
            ofs_pos = r.tell()
            ofs = r.read_u16le()
            e_end = ofs_pos + ofs
            if ofs < 2 or e_end > prop_end:
                raise TruncatedDataError(f"Truncated BTI sequence block 0x{prop_id:02X}.")
            seq = _read_bti_sequence(r, prop_id=prop_id, bti_ver=bti_ver, entry_end=e_end, index=0)
            props.sequences[(prop_id, 0)] = seq
            if prop_id == PROP_SSG_WAVEFORM:
                inst.ssg_wave_enabled, inst.ssg_wave_idx = True, 0
            elif prop_id == PROP_SSG_TONE_NOISE:
                inst.ssg_tn_enabled, inst.ssg_tn_idx = True, 0
            elif prop_id == PROP_SSG_ENVELOPE:
                inst.ssg_env_enabled, inst.ssg_env_idx = True, 0
            elif prop_id == PROP_SSG_ARPEGGIO:
                inst.ssg_arp_enabled, inst.ssg_arp_idx = True, 0
            elif prop_id == PROP_SSG_PITCH:
                inst.ssg_pitch_enabled, inst.ssg_pitch_idx = True, 0
            elif prop_id == PROP_ADPCM_ENVELOPE:
                inst.adpcm_env_enabled, inst.adpcm_env_idx = True, 0
            elif prop_id == PROP_ADPCM_ARPEGGIO:
                inst.adpcm_arp_enabled, inst.adpcm_arp_idx = True, 0
            elif prop_id == PROP_ADPCM_PITCH:
                inst.adpcm_pitch_enabled, inst.adpcm_pitch_idx = True, 0
            elif prop_id == PROP_ADPCM_PAN:
                inst.adpcm_pan_enabled, inst.adpcm_pan_idx = True, 0
            r.seek(e_end)
        elif prop_id == PROP_ADPCM_SAMPLE:
            ofs_pos = r.tell()
            ofs = r.read_u32le()
            e_end = ofs_pos + ofs
            if ofs < 12 or e_end > prop_end:
                raise TruncatedDataError("Truncated BTI ADPCM sample block.")
            if sample_occurrence >= 128:
                raise FormatError("BTI ADPCM sample entry count exceeds maximum (128).")
            smp_idx = sample_occurrence
            smp = _read_bti_adpcm_sample(r, bti_ver=bti_ver, entry_end=e_end, index=smp_idx)
            embedded_samples.append(smp)
            if inst_type == BTM_INST_ADPCM:
                inst.adpcm_sample_idx = smp_idx
            sample_occurrence += 1
            r.seek(e_end)
        else:
            raise FormatError(f"Unknown BTI INSTPROP property ID 0x{prop_id:02X}.")

    if inst_type == BTM_INST_DRUMKIT:
        # In BTI, drumkit sample references directly index the sequential INSTPROP ADPCM samples (0..N-1).
        inst.drumkit = []
        for k, s_ref, p, pan in drumkit_raw_entries:
            if s_ref >= len(embedded_samples):
                raise FormatError(
                    f"BTI drumkit key {k} references sample {s_ref}, but only {len(embedded_samples)} samples are present."
                )
            inst.drumkit.append(BTMDrumkitEntry(key=k, sample_idx=s_ref, pitch=p, pan=pan))

    inst.embedded_properties = props
    inst.embedded_samples = embedded_samples
    return inst


def serialize_bti(inst: BTMInstrument) -> bytes:
    """Serialize a :class:`BTMInstrument` (and its ``embedded_properties``/``embedded_samples``) to ``.bti`` v1.5.1."""
    if not isinstance(inst, BTMInstrument):
        raise TypeError(f"Expected BTMInstrument, got {type(inst).__name__}.")
    inst_type = validate_format_int(inst.inst_type, min_value=0, max_value=3, name="BTMInstrument.inst_type")
    if not isinstance(inst.name, str):
        raise FormatError(f"Expected str for BTMInstrument.name, got {type(inst.name).__name__}.")
    try:
        name_b = inst.name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise FormatError(f"BTMInstrument.name contains invalid UTF-8: {exc}") from exc
    if len(name_b) > 4096:
        raise FormatError(f"BTMInstrument.name UTF-8 length {len(name_b)} exceeds maximum (4096 bytes).")

    props = inst.embedded_properties if inst.embedded_properties is not None else BTMProperties()
    if not isinstance(props, BTMProperties):
        raise FormatError(f"Expected BTMProperties for embedded_properties, got {type(props).__name__}.")
    if not isinstance(inst.embedded_samples, (list, tuple)):
        raise FormatError(f"Expected list of BTMADPCMSample for embedded_samples, got {type(inst.embedded_samples).__name__}.")
    for i, s_obj in enumerate(inst.embedded_samples):
        if not isinstance(s_obj, BTMADPCMSample):
            raise FormatError(f"Expected BTMADPCMSample at embedded_samples[{i}], got {type(s_obj).__name__}.")
    samples_by_idx = {s.index: s for s in inst.embedded_samples}

    # Collect ordered unique FM arp / pitch sequences and drumkit samples for compact BTI referencing
    fm_arp_order: list[int] = []
    fm_pt_order: list[int] = []
    if inst_type == BTM_INST_FM:
        for attr, expected_len in (
            ("env_reset", 5),
            ("arp_enabled", 5),
            ("arp_idx", 5),
            ("pitch_enabled", 5),
            ("pitch_idx", 5),
            ("opseq_enabled", 38),
            ("opseq_idx", 38),
        ):
            seq_val = getattr(inst, attr)
            if not isinstance(seq_val, (list, tuple)) or len(seq_val) < expected_len:
                raise FormatError(f"BTMInstrument.{attr} must be a sequence of at least {expected_len} elements.")
        for slot in range(5):
            if inst.arp_enabled[slot] and (PROP_FM_ARPEGGIO, inst.arp_idx[slot]) in props.sequences:
                if inst.arp_idx[slot] not in fm_arp_order:
                    fm_arp_order.append(inst.arp_idx[slot])
            if inst.pitch_enabled[slot] and (PROP_FM_PITCH, inst.pitch_idx[slot]) in props.sequences:
                if inst.pitch_idx[slot] not in fm_pt_order:
                    fm_pt_order.append(inst.pitch_idx[slot])

    kit_sample_order: list[int] = []
    if inst_type == BTM_INST_DRUMKIT:
        if not isinstance(inst.drumkit, (list, tuple)):
            raise FormatError(f"Expected list of BTMDrumkitEntry for drumkit, got {type(inst.drumkit).__name__}.")
        if len(inst.drumkit) > 96:
            raise FormatError(f"BTI drumkit key count {len(inst.drumkit)} exceeds maximum (96).")
        for i, entry in enumerate(inst.drumkit):
            if not isinstance(entry, BTMDrumkitEntry):
                raise FormatError(f"Expected BTMDrumkitEntry at drumkit[{i}], got {type(entry).__name__}.")
            validate_format_int(entry.key, min_value=0, max_value=95, name="drumkit.key")
            validate_format_int(entry.sample_idx, min_value=0, max_value=127, name="drumkit.sample_idx")
            validate_format_int(entry.pitch, min_value=-128, max_value=127, name="drumkit.pitch")
            validate_format_int(entry.pan, min_value=0, max_value=3, name="drumkit.pan")
            if entry.sample_idx not in kit_sample_order:
                kit_sample_order.append(entry.sample_idx)

    # Build INSTRMNT body
    inst_body = BinaryWriter()
    inst_body.write_u32le(len(name_b))
    inst_body.write_bytes(name_b)
    inst_body.write_u8(inst_type)

    if inst_type == BTM_INST_FM:
        rst_byte = 0
        for i in range(5):
            if inst.env_reset[i]:
                rst_byte |= 1 << i
        inst_body.write_u8(rst_byte)
        for slot in range(5):
            if inst.arp_enabled[slot] and inst.arp_idx[slot] in fm_arp_order:
                inst_body.write_u8(fm_arp_order.index(inst.arp_idx[slot]))
            else:
                inst_body.write_u8(0x80)
        for slot in range(5):
            if inst.pitch_enabled[slot] and inst.pitch_idx[slot] in fm_pt_order:
                inst_body.write_u8(fm_pt_order.index(inst.pitch_idx[slot]))
            else:
                inst_body.write_u8(0x80)
    elif inst_type == BTM_INST_DRUMKIT:
        inst_body.write_u8(len(inst.drumkit))
        for entry in inst.drumkit:
            inst_body.write_u8(entry.key)
            inst_body.write_u8(kit_sample_order.index(entry.sample_idx))
            inst_body.write_i8(entry.pitch)
            inst_body.write_u8(entry.pan)

    inst_raw = inst_body.to_bytes()

    # Build INSTPROP body
    prop_body = BinaryWriter()
    if inst.inst_type == BTM_INST_FM:
        env = props.fm_envelopes.get(inst.env_idx, BTMFMEnvelope(index=0))
        _write_bti_fm_envelope(prop_body, env)
        if inst.lfo_enabled and inst.lfo_idx in props.fm_lfos:
            _write_bti_fm_lfo(prop_body, props.fm_lfos[inst.lfo_idx])
        for op_i in range(38):
            if inst.opseq_enabled[op_i]:
                pid = PROP_FM_OPSEQ_START + op_i
                seq = props.sequences.get((pid, inst.opseq_idx[op_i]))
                if seq is not None:
                    _write_bti_sequence(prop_body, seq)
        for a_idx in fm_arp_order:
            _write_bti_sequence(prop_body, props.sequences[(PROP_FM_ARPEGGIO, a_idx)])
        for p_idx in fm_pt_order:
            _write_bti_sequence(prop_body, props.sequences[(PROP_FM_PITCH, p_idx)])
        if inst.pan_enabled:
            seq = props.sequences.get((PROP_FM_PAN, inst.pan_idx))
            if seq is not None:
                _write_bti_sequence(prop_body, seq)
    elif inst.inst_type == BTM_INST_SSG:
        for enabled, pid, s_idx in (
            (inst.ssg_wave_enabled, PROP_SSG_WAVEFORM, inst.ssg_wave_idx),
            (inst.ssg_tn_enabled, PROP_SSG_TONE_NOISE, inst.ssg_tn_idx),
            (inst.ssg_env_enabled, PROP_SSG_ENVELOPE, inst.ssg_env_idx),
            (inst.ssg_arp_enabled, PROP_SSG_ARPEGGIO, inst.ssg_arp_idx),
            (inst.ssg_pitch_enabled, PROP_SSG_PITCH, inst.ssg_pitch_idx),
        ):
            if enabled:
                seq = props.sequences.get((pid, s_idx))
                if seq is not None:
                    _write_bti_sequence(prop_body, seq)
    elif inst.inst_type == BTM_INST_ADPCM:
        smp = samples_by_idx.get(inst.adpcm_sample_idx, BTMADPCMSample(index=0))
        _write_bti_adpcm_sample(prop_body, smp)
        for enabled, pid, s_idx in (
            (inst.adpcm_env_enabled, PROP_ADPCM_ENVELOPE, inst.adpcm_env_idx),
            (inst.adpcm_arp_enabled, PROP_ADPCM_ARPEGGIO, inst.adpcm_arp_idx),
            (inst.adpcm_pitch_enabled, PROP_ADPCM_PITCH, inst.adpcm_pitch_idx),
            (inst.adpcm_pan_enabled, PROP_ADPCM_PAN, inst.adpcm_pan_idx),
        ):
            if enabled:
                seq = props.sequences.get((pid, s_idx))
                if seq is not None:
                    _write_bti_sequence(prop_body, seq)
    elif inst.inst_type == BTM_INST_DRUMKIT:
        for s_idx in kit_sample_order:
            smp = samples_by_idx.get(s_idx, BTMADPCMSample(index=s_idx))
            _write_bti_adpcm_sample(prop_body, smp)

    prop_raw = prop_body.to_bytes()

    # Assemble full BTI container
    sections = BinaryWriter()
    sections.write_bytes(b"INSTRMNT")
    sections.write_u32le(4 + len(inst_raw))
    sections.write_bytes(inst_raw)
    sections.write_bytes(b"INSTPROP")
    sections.write_u32le(4 + len(prop_raw))
    sections.write_bytes(prop_raw)
    sec_bytes = sections.to_bytes()

    out = BinaryWriter()
    out.write_bytes(BTI_MAGIC)
    out.write_u32le(8 + len(sec_bytes))  # eofOfs from offset 16 (4B eofOfs + 4B version + sections)
    out.write_u32le(BTI_LATEST_VERSION_BCD)
    out.write_bytes(sec_bytes)
    return out.to_bytes()


def probe_bti(path: str, data: bytes) -> InstrumentProbeResult:
    """Inspect a standalone BambooTracker ``.bti`` payload without raising on corruption."""
    if not data.startswith(BTI_MAGIC):
        return InstrumentProbeResult(
            path=path,
            detected_format="bti",
            supported=False,
            loader="BTMInstrument",
            warnings=(),
            errors=("Missing .bti signature ('BambooTrackerIst').",),
            metadata={},
        )
    try:
        inst = parse_bti(data)
    except (FormatError, UnsupportedFormatError) as exc:
        return InstrumentProbeResult(
            path=path,
            detected_format="bti",
            supported=False,
            loader="BTMInstrument",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )
    ver = int.from_bytes(data[20:24], "little")
    type_names = {0: "FM", 1: "SSG", 2: "ADPCM", 3: "Drumkit"}
    return InstrumentProbeResult(
        path=path,
        detected_format="bti",
        supported=True,
        loader="BTMInstrument",
        warnings=(),
        errors=(),
        metadata={
            "name": inst.name,
            "version_bcd": f"0x{ver:06X}",
            "inst_type": inst.inst_type,
            "type_name": type_names.get(inst.inst_type, "unknown"),
        },
    )
