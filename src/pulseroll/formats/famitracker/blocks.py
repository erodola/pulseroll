"""FamiTracker / 0CC / Dn-FamiTracker binary container, block codecs, and two-stage probing."""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from ..._binary import BinaryReader, BinaryWriter, RawBlock, check_alloc_bound
from ..._validation import encode_text_once, parse_note, semitone_to_note, validate_int
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Subsong, Track
from .effects import FTM_EFFECT_ID_TO_CODE, effect_code_to_id
from .instruments import (
    INST_2A03,
    INST_FDS,
    INST_N163,
    INST_S5B,
    INST_VRC6,
    INST_VRC7,
    FTMBookmark,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
)

if TYPE_CHECKING:
    from .song import FTMSong

__all__ = [
    "DN_FTM_MAGIC",
    "EXP_FDS",
    "EXP_MMC5",
    "EXP_N163",
    "EXP_S5B",
    "EXP_VRC6",
    "EXP_VRC7",
    "FTMSubsong",
    "FTM_INST_HOLD",
    "FTM_MAGIC",
    "canonical_channel_ids",
    "channel_name_for_id",
    "is_damaged_ftm",
    "is_valid_ftm",
    "probe_ftm",
]

FTM_MAGIC = b"FamiTracker Module"
DN_FTM_MAGIC = b"Dn-FamiTracker Mod"
CANONICAL_FTM_VERSION = 0x0440

EXP_VRC6 = 0x01
EXP_VRC7 = 0x02
EXP_FDS = 0x04
EXP_MMC5 = 0x08
EXP_N163 = 0x10
EXP_S5B = 0x20

# Instrument hold pseudo-index used by 0CC/Dn-FamiTracker (0x41 = &&)
FTM_INST_NONE = 0x40
FTM_INST_HOLD = 0x41
FTM_VOL_NONE = 0x10


class FTMSubsong(Subsong):
    """FamiTracker subsong extending :class:`Subsong` with speed, tempo, and groove mode."""

    def __init__(
        self,
        n_channels: int,
        *,
        n_rows: int = 64,
        name: str = "",
        orders: OrderMatrix | None = None,
        tracks: list[dict[int, Track]] | None = None,
        effect_columns: list[int] | None = None,
        channel_names: list[str] | None = None,
        speed: int = 6,
        tempo: int = 150,
        engine_hz: float = 60.0,
        base_tempo: float = 150.0,
        use_groove: bool = False,
        highlight_a: int = 4,
        highlight_b: int = 16,
    ) -> None:
        spd = validate_int(speed, min_value=0, max_value=255, name="speed")
        tmp = validate_int(tempo, min_value=0, max_value=255, name="tempo")
        rows = validate_int(n_rows, min_value=1, max_value=256, name="n_rows")
        eff_hz = engine_hz if tmp == 0 else (engine_hz * tmp / base_tempo)
        super().__init__(
            n_channels,
            n_rows=rows,
            name=name,
            orders=orders,
            tracks=tracks if tracks is not None else [{} for _ in range(n_channels)],
            shared_track_pool=False,
            effect_columns=effect_columns,
            channel_names=channel_names,
            tick_hz=eff_hz,
            speeds=[max(1, spd)],
            highlight_a=highlight_a,
            highlight_b=highlight_b,
            supports_transposes=False,
            max_track_idx=255,
        )
        self.speed: int = spd
        self.tempo: int = tmp
        self.use_groove: bool = use_groove


def _has_ftm_magic(data: bytes) -> bool:
    return data.startswith(FTM_MAGIC) or data.startswith(DN_FTM_MAGIC)


def is_valid_ftm(data: bytes) -> bool:
    """Stage-1 header validation for FamiTracker / 0CC / Dn-FamiTracker modules."""
    if len(data) < 22 + 24 or not _has_ftm_magic(data):
        return False
    version = struct.unpack_from("<I", data, 18)[0]
    if not (0x0100 <= version <= 0x0600):
        return False
    tag = data[22:38].split(b"\x00", 1)[0]
    return tag in (b"PARAMS", b"INFO", b"HEADER")


def is_damaged_ftm(data: bytes) -> bool:
    """Stage-2 damaged signature check for truncated/corrupt FTM modules."""
    return _has_ftm_magic(data)


def probe_ftm(path: str, data: bytes) -> ProbeResult:
    """Lightweight two-stage probe for FamiTracker / 0CC / Dn-FamiTracker modules."""
    warnings: list[str] = []
    errors: list[str] = []
    metadata: dict[str, object] = {}

    if not _has_ftm_magic(data):
        errors.append("Missing FamiTracker Module header signature.")
        return ProbeResult(path, "ftm", False, "FTMSong", tuple(warnings), tuple(errors), metadata)
    if len(data) < 22:
        errors.append("Truncated 22-byte FamiTracker header.")
        return ProbeResult(path, "ftm", False, "FTMSong", tuple(warnings), tuple(errors), metadata)

    version = struct.unpack_from("<I", data, 18)[0]
    metadata["file_version"] = version
    metadata["variant"] = "dn" if data.startswith(DN_FTM_MAGIC) else "ftm"
    if not (0x0100 <= version <= 0x0600):
        errors.append(f"Unsupported FamiTracker file version 0x{version:04X}.")
        return ProbeResult(path, "ftm", False, "FTMSong", tuple(warnings), tuple(errors), metadata)
    if len(data) < 22 + 24:
        errors.append("Truncated FamiTracker file: missing block header.")
        return ProbeResult(path, "ftm", False, "FTMSong", tuple(warnings), tuple(errors), metadata)

    tag = data[22:38].split(b"\x00", 1)[0]
    if tag not in (b"PARAMS", b"INFO", b"HEADER"):
        errors.append(f"Unexpected first FamiTracker block {tag!r}.")
        return ProbeResult(path, "ftm", False, "FTMSong", tuple(warnings), tuple(errors), metadata)

    return ProbeResult(path, "ftm", True, "FTMSong", tuple(warnings), tuple(errors), metadata)


def expected_channels_for_expansion(expansion: int, n163_channels: int = 0) -> int:
    """Compute total channel count for 2A03 + FamiTracker expansion chips."""
    return len(canonical_channel_ids(expansion, n163_channels))


def canonical_channel_ids(expansion: int, n163_channels: int = 0) -> list[int]:
    """Return canonical FamiTracker ``HEADER`` ``chan_id_t`` values for ``expansion``."""
    ids = [0, 1, 2, 3, 4]  # 2A03: Pulse 1, Pulse 2, Triangle, Noise, DPCM
    if expansion & EXP_VRC6:
        ids.extend([5, 6, 7])
    if expansion & EXP_VRC7:
        ids.extend([20, 21, 22, 23, 24, 25])
    if expansion & EXP_FDS:
        ids.append(19)
    if expansion & EXP_MMC5:
        ids.extend([8, 9])
    if expansion & EXP_N163:
        cnt = max(1, min(8, n163_channels))
        ids.extend(range(11, 11 + cnt))
    if expansion & EXP_S5B:
        ids.extend([26, 27, 28])
    return ids


_FTM_CHANNEL_NAMES: dict[int, str] = {
    0: "Pulse 1",
    1: "Pulse 2",
    2: "Triangle",
    3: "Noise",
    4: "DPCM",
    5: "VRC6 Pulse 1",
    6: "VRC6 Pulse 2",
    7: "VRC6 Sawtooth",
    8: "MMC5 Pulse 1",
    9: "MMC5 Pulse 2",
    11: "N163 Wave 1",
    12: "N163 Wave 2",
    13: "N163 Wave 3",
    14: "N163 Wave 4",
    15: "N163 Wave 5",
    16: "N163 Wave 6",
    17: "N163 Wave 7",
    18: "N163 Wave 8",
    19: "FDS",
    20: "VRC7 FM 1",
    21: "VRC7 FM 2",
    22: "VRC7 FM 3",
    23: "VRC7 FM 4",
    24: "VRC7 FM 5",
    25: "VRC7 FM 6",
    26: "S5B Square 1",
    27: "S5B Square 2",
    28: "S5B Square 3",
}


def channel_name_for_id(chan_id: int) -> str:
    """Return the human-readable channel name for a FamiTracker ``chan_id_t`` value."""
    return _FTM_CHANNEL_NAMES.get(chan_id, f"Channel {chan_id}")


def _expansion_system_name(expansion: int) -> str:
    chips = ["2A03"]
    if expansion & EXP_VRC6:
        chips.append("VRC6")
    if expansion & EXP_VRC7:
        chips.append("VRC7")
    if expansion & EXP_FDS:
        chips.append("FDS")
    if expansion & EXP_MMC5:
        chips.append("MMC5")
    if expansion & EXP_N163:
        chips.append("N163")
    if expansion & EXP_S5B:
        chips.append("S5B")
    return " + ".join(chips)


def _decode_ftm_note(note_val: int, octave_val: int, *, is_noise: bool) -> str:
    if note_val == 0:
        return ""
    if note_val == 13:
        return "release"
    if note_val == 14:
        return "cut"
    if note_val == 15:
        return "echo"
    if 1 <= note_val <= 12:
        if is_noise:
            period = ((note_val - 1) + octave_val * 12) & 0x0F
            return f"{period:X}-#"
        semi = octave_val * 12 + (note_val - 1)
        if 0 <= semi <= 95:
            return semitone_to_note(semi)
    return ""


def _encode_ftm_note(note: str) -> tuple[int, int]:
    if not note:
        return 0, 0
    if note == "release":
        return 13, 0
    if note == "cut":
        return 14, 0
    if note == "echo":
        return 15, 0
    if len(note) == 3 and note[1:] == "-#":
        period = int(note[0], 16)
        return (period % 12) + 1, period // 12
    parsed = parse_note(note)
    if parsed is None:
        raise FormatError(f"Cannot serialize invalid FTM note {note!r}.")
    semitone, octave = parsed
    return semitone + 1, octave


def _read_blocks(data: bytes) -> tuple[int, str, list[tuple[bytes, int, bytes]]]:
    r = BinaryReader(data)
    magic = r.read_bytes(18)
    if magic == FTM_MAGIC:
        variant = "ftm"
    elif magic == DN_FTM_MAGIC:
        variant = "dn"
    else:
        raise FormatError(f"Invalid FamiTracker magic: {magic!r}.")
    file_version = r.read_u32le()
    if not (0x0100 <= file_version <= 0x0600):
        raise UnsupportedFormatError(f"Unsupported FamiTracker file version 0x{file_version:04X}.")
    blocks: list[tuple[bytes, int, bytes]] = []
    saw_end = False
    while not r.eof:
        if r.remaining >= 3 and r.peek_bytes(3) == b"END":
            saw_end = True
            break
        if r.remaining < 24:
            raise TruncatedDataError("Truncated FamiTracker block header.")
        raw_id = r.read_bytes(16)
        tag = raw_id.split(b"\x00", 1)[0]
        if tag == b"END":
            saw_end = True
            break
        bver = r.read_u32le()
        bsize = r.read_u32le()
        payload = r.read_bytes(bsize)
        blocks.append((tag, bver, payload))
    if not saw_end:
        raise TruncatedDataError("Truncated FamiTracker module: missing END marker.")
    return file_version, variant, blocks


def _parse_sequences_block(r: BinaryReader, bver: int, chip: str) -> list[FTMSequence]:
    count = r.read_u32le()
    check_alloc_bound(count, 16, max_bytes=4 * 1024 * 1024, what=f"{chip} sequences")
    seqs: list[FTMSequence] = []
    if chip in ("n163", "s5b"):
        for _ in range(count):
            idx = r.read_u32le()
            stype = r.read_u32le()
            length = r.read_u8()
            loop = r.read_i32le()
            release = r.read_i32le()
            setting = r.read_u32le()
            vals = [r.read_i8() for _ in range(length)]
            seqs.append(FTMSequence(index=idx, seq_type=stype, chip=chip, loop=loop, release=release, setting=setting, data=vals))
        return seqs

    if bver == 1:
        # FTM v1 stored (index: u32, count: u8, count * (value: i8, repeat: u8))
        # where each entry repeats (repeat + 1) frames.
        for _ in range(count):
            idx = r.read_u32le()
            n_entries = r.read_u8()
            vals_v1: list[int] = []
            for _ in range(n_entries):
                val = r.read_i8()
                rep = r.read_u8()
                if len(vals_v1) + rep + 1 > 252:
                    vals_v1.extend([val] * max(0, 252 - len(vals_v1)))
                else:
                    vals_v1.extend([val] * (rep + 1))
            seqs.append(FTMSequence(index=idx, seq_type=0, chip=chip, data=vals_v1))
        return seqs

    if bver == 2:
        for _ in range(count):
            idx = r.read_u32le()
            stype = r.read_u32le()
            length = r.read_u8()
            loop = r.read_i32le()
            vals = [r.read_i8() for _ in range(length)]
            seqs.append(FTMSequence(index=idx, seq_type=stype, chip=chip, loop=loop, data=vals))
        return seqs

    # bver 3..6: first pass reads index, type, length, loop, data; v3-v4/v5-v6 read release/setting
    indices_counts: list[FTMSequence] = []
    for _ in range(count):
        idx = r.read_u32le()
        stype = r.read_u32le()
        length = r.read_u8()
        loop = r.read_i32le()
        release = r.read_i32le() if bver == 4 else -1
        setting = r.read_u32le() if bver == 4 else 0
        vals = [r.read_i8() for _ in range(length)]
        indices_counts.append(
            FTMSequence(index=idx, seq_type=stype, chip=chip, loop=loop, release=release, setting=setting, data=vals)
        )

    if bver == 5:
        # In v5, pass 2 writes a fixed 128 x 5 table of (release: i32le, setting: u32le).
        rel_table: dict[tuple[int, int], tuple[int, int]] = {}
        for s_idx in range(128):
            for s_type in range(5):
                rel_table[(s_idx, s_type)] = (r.read_i32le(), r.read_u32le())
        for seq in indices_counts:
            if (seq.index, seq.seq_type) in rel_table:
                seq.release, seq.setting = rel_table[(seq.index, seq.seq_type)]
    elif bver >= 6:
        # In v6, release & setting are stored in a second pass for each sequence in the same order.
        for seq in indices_counts:
            seq.release = r.read_i32le()
            seq.setting = r.read_u32le()

    return indices_counts


def load_ftm_into(song: FTMSong, data: bytes) -> None:
    """Parse a FamiTracker / 0CC / Dn-FamiTracker module into ``song``."""
    file_version, variant, blocks = _read_blocks(data)
    song.file_version = file_version
    song.variant = variant
    song.tracker = "Dn-FamiTracker" if variant == "dn" else "FamiTracker"
    song.load_warnings = []

    by_tag: dict[bytes, list[tuple[int, bytes]]] = {}
    unknown_blocks: list[tuple[bytes, int, RawBlock]] = []
    known_tags = {
        b"PARAMS",
        b"INFO",
        b"HEADER",
        b"INSTRUMENTS",
        b"SEQUENCES",
        b"SEQUENCES_VRC6",
        b"SEQUENCES_N163",
        b"SEQUENCES_S5B",
        b"FRAMES",
        b"PATTERNS",
        b"DPCM SAMPLES",
        b"COMMENTS",
        b"GROOVES",
        b"BOOKMARKS",
        b"PARAMS_EXTRA",
    }
    for tag, bver, payload in blocks:
        if tag in known_tags:
            by_tag.setdefault(tag, []).append((bver, payload))
        else:
            unknown_blocks.append((tag, bver, RawBlock.capture(tag, payload, expected_len=len(payload))))
    song.unknown_blocks = unknown_blocks

    # 1. PARAMS
    if b"PARAMS" not in by_tag:
        raise FormatError("Missing required PARAMS block in FamiTracker module.")
    pver, ppay = by_tag[b"PARAMS"][0]
    pr = BinaryReader(ppay)
    old_speed = 6
    if pver == 1:
        old_speed = pr.read_u32le()
        song.expansion = 0
    else:
        song.expansion = pr.read_u8()
    n_channels = pr.read_u32le()
    if n_channels < 1 or n_channels > 64:
        raise FormatError(f"Invalid FamiTracker channel count {n_channels}.")
    song.machine = pr.read_u32le()
    song.engine_speed = pr.read_u32le()
    song.vibrato_style = pr.read_u32le() if pver >= 3 else 1
    hl_a = pr.read_u32le() if pver >= 4 else 4
    hl_b = pr.read_u32le() if pver >= 4 else 16
    song.n163_channels = pr.read_u32le() if (pver >= 5 and (song.expansion & EXP_N163)) else 0
    song.speed_split_point = pr.read_u32le() if pver >= 6 else 21
    song.system = _expansion_system_name(song.expansion)

    # Optional PARAMS_EXTRA
    song.linear_pitch = False
    song.global_semitone = 0
    song.global_cent = 0
    if b"PARAMS_EXTRA" in by_tag:
        pe_ver, pe_pay = by_tag[b"PARAMS_EXTRA"][0]
        per = BinaryReader(pe_pay)
        song.linear_pitch = bool(per.read_u32le())
        if pe_ver >= 2:
            song.global_semitone = per.read_i8()
            song.global_cent = per.read_i8()

    # 2. INFO
    if b"INFO" in by_tag:
        _, ipay = by_tag[b"INFO"][0]
        ir = BinaryReader(ipay)
        song.title = ir.read_fixed_str(32, encoding="latin-1")
        song.author = ir.read_fixed_str(32, encoding="latin-1")
        song.copyright = ir.read_fixed_str(32, encoding="latin-1")
    else:
        song.title = ""
        song.author = ""
        song.copyright = ""

    # 3. COMMENTS
    song.comment = ""
    song.show_comment_on_open = False
    if b"COMMENTS" in by_tag:
        _, cpay = by_tag[b"COMMENTS"][0]
        cr = BinaryReader(cpay)
        song.show_comment_on_open = bool(cr.read_u32le())
        song.comment = cr.read_cstr(encoding="latin-1") if not cr.eof else ""

    # 4. HEADER
    n_tracks = 1
    track_names: list[str] = [""]
    channel_ids: list[int] = list(range(n_channels))
    fx_cols_per_track: list[list[int]] = [[1] * n_channels]
    if b"HEADER" in by_tag:
        hver, hpay = by_tag[b"HEADER"][0]
        hr = BinaryReader(hpay)
        n_tracks = (hr.read_u8() + 1) if hver >= 2 else 1
        if hver >= 3:
            track_names = [hr.read_cstr(encoding="latin-1") for _ in range(n_tracks)]
        else:
            track_names = [""] * n_tracks
        channel_ids = []
        fx_cols_per_track = [[1] * n_channels for _ in range(n_tracks)]
        for ch in range(n_channels):
            channel_ids.append(hr.read_u8())
            for t in range(n_tracks):
                fx_cols_per_track[t][ch] = max(1, min(4, hr.read_u8() + 1))
    song.channel_ids = channel_ids

    # 5. SEQUENCES
    all_seqs: list[FTMSequence] = []
    for tag, chip in (
        (b"SEQUENCES", "2a03"),
        (b"SEQUENCES_VRC6", "vrc6"),
        (b"SEQUENCES_N163", "n163"),
        (b"SEQUENCES_S5B", "s5b"),
    ):
        if tag in by_tag:
            sver, spay = by_tag[tag][0]
            all_seqs.extend(_parse_sequences_block(BinaryReader(spay), sver, chip))
    song.sequences = all_seqs

    # 6. INSTRUMENTS
    instruments: list[FTMInstrument] = []
    if b"INSTRUMENTS" in by_tag:
        ins_ver, ins_pay = by_tag[b"INSTRUMENTS"][0]
        inr = BinaryReader(ins_pay)
        count = inr.read_u32le()
        check_alloc_bound(count, 16, max_bytes=4 * 1024 * 1024, what="FTM instruments")
        for _ in range(count):
            idx = inr.read_u32le()
            itype = inr.read_u8()
            inst = FTMInstrument(index=idx, inst_type=itype)
            if itype in (INST_2A03, INST_VRC6, INST_S5B):
                scnt = inr.read_u32le()
                check_alloc_bound(scnt, 2, max_bytes=1024, what="instrument sequences")
                inst.sequences = [(bool(inr.read_u8()), inr.read_u8()) for _ in range(scnt)]
                if itype == INST_2A03:
                    octs = 6 if ins_ver == 1 else 8
                    for oct_i in range(octs):
                        for note_i in range(12):
                            smp = inr.read_u8()
                            pitch = inr.read_u8()
                            delta = inr.read_i8() if ins_ver >= 6 else -1
                            if smp > 0:
                                inst.dpcm_keymap[oct_i * 12 + note_i] = (smp, pitch, delta)
            elif itype == INST_VRC7:
                inst.vrc7_patch = inr.read_u32le()
                inst.vrc7_regs = inr.read_bytes(8)
            elif itype == INST_FDS:
                inst.fds_wave = [inr.read_u8() for _ in range(64)]
                inst.fds_mod_table = [inr.read_u8() for _ in range(32)]
                inst.fds_mod_rate = inr.read_u32le()
                inst.fds_mod_depth = inr.read_u32le()
                inst.fds_mod_delay = inr.read_u32le()
                fds_seqs: list[FTMSequence] = []
                for stype in range(3):
                    slen = inr.read_u8()
                    sloop = inr.read_i32le()
                    srel = inr.read_i32le()
                    sset = inr.read_u32le()
                    sdata = [inr.read_i8() for _ in range(slen)]
                    fds_seqs.append(
                        FTMSequence(index=idx, seq_type=stype, chip="fds", loop=sloop, release=srel, setting=sset, data=sdata)
                    )
                inst.fds_sequences = fds_seqs
            elif itype == INST_N163:
                scnt = inr.read_u32le()
                check_alloc_bound(scnt, 2, max_bytes=1024, what="N163 sequences")
                inst.sequences = [(bool(inr.read_u8()), inr.read_u8()) for _ in range(scnt)]
                wsize = inr.read_u32le()
                wpos = inr.read_u32le()
                wcount = inr.read_u32le()
                if wsize > 256 or wcount > 64:
                    raise FormatError(f"Invalid N163 wavetable dimensions (size={wsize}, count={wcount}).")
                check_alloc_bound(wcount, max(1, wsize), max_bytes=1024 * 1024, what="N163 waves")
                inst.n163_wave_size = wsize
                inst.n163_wave_pos = wpos
                inst.n163_waves = [[inr.read_u8() for _ in range(wsize)] for _ in range(wcount)]
            else:
                raise FormatError(f"Unknown FamiTracker instrument type {itype}.")
            name_len = inr.read_u32le()
            check_alloc_bound(name_len, 1, max_bytes=65536, what="instrument name")
            inst.name = inr.read_fixed_str(name_len, encoding="latin-1", strip_nul=False)
            instruments.append(inst)
    song.instruments = instruments

    # 7. DPCM SAMPLES (lazy _pending!)
    samples: list[FTMDPCMSample] = []
    if b"DPCM SAMPLES" in by_tag:
        _, dpay = by_tag[b"DPCM SAMPLES"][0]
        dr = BinaryReader(dpay)
        scount = dr.read_u8()
        for _ in range(scount):
            sidx = dr.read_u8()
            nlen = dr.read_u32le()
            check_alloc_bound(nlen, 1, max_bytes=65536, what="DPCM name")
            sname = dr.read_fixed_str(nlen, encoding="latin-1", strip_nul=False)
            dsize = dr.read_u32le()
            check_alloc_bound(dsize, 1, max_bytes=4 * 1024 * 1024, what="DPCM sample")
            raw_dpcm = dr.read_bytes(dsize)
            samples.append(FTMDPCMSample(index=sidx, name=sname, raw_payload=raw_dpcm))
    song.samples = samples

    # 8. FRAMES -> build FTMSubsong list
    engine_hz = song.effective_engine_hz()
    base_tempo = song.base_tempo()
    ch_names = [channel_name_for_id(cid) for cid in channel_ids]
    subsongs: list[FTMSubsong] = []
    if b"FRAMES" in by_tag:
        fver, fpay = by_tag[b"FRAMES"][0]
        fr = BinaryReader(fpay)
        for t in range(n_tracks):
            n_frames = fr.read_u32le()
            speed = fr.read_u32le()
            tempo = fr.read_u32le() if fver >= 3 else int(base_tempo)
            n_rows = 64 if fver == 1 else fr.read_u32le()
            if fver == 1 and speed == 0:
                speed = old_speed
            if n_frames < 1 or n_frames > 256:
                raise FormatError(f"Invalid FamiTracker frame count {n_frames}.")
            if n_rows < 1 or n_rows > 256:
                raise FormatError(f"Invalid FamiTracker pattern length {n_rows}.")
            if speed > 255:
                raise FormatError(f"Invalid FamiTracker speed {speed}.")
            if tempo > 255:
                raise FormatError(f"Invalid FamiTracker tempo {tempo}.")
            rows: list[list[int]] = []
            for _ in range(n_frames):
                rows.append([fr.read_u8() for _ in range(n_channels)])
            om = OrderMatrix(n_channels, rows, supports_transposes=False, max_track_idx=255)
            subsongs.append(
                FTMSubsong(
                    n_channels,
                    n_rows=n_rows,
                    name=track_names[t] if t < len(track_names) else "",
                    orders=om,
                    tracks=[{} for _ in range(n_channels)],
                    effect_columns=fx_cols_per_track[t],
                    channel_names=list(ch_names),
                    speed=speed,
                    tempo=tempo,
                    engine_hz=engine_hz,
                    base_tempo=base_tempo,
                    highlight_a=min(255, hl_a),
                    highlight_b=min(255, hl_b),
                )
            )
    if not subsongs:
        subsongs = [FTMSubsong(n_channels, channel_names=list(ch_names), engine_hz=engine_hz, base_tempo=base_tempo)]
    song.subsongs = subsongs  # type: ignore[assignment]
    song.current_subsong = 0

    # 9. PATTERNS -> lazy sparse Track._from_cells()
    if b"PATTERNS" in by_tag:
        pat_ver, pat_pay = by_tag[b"PATTERNS"][0]
        ptr_r = BinaryReader(pat_pay)
        if pat_ver == 1 and ptr_r.remaining >= 4:
            v1_rows = ptr_r.read_u32le()
            if 1 <= v1_rows <= 256:
                subsongs[0].n_rows = v1_rows
        while not ptr_r.eof:
            t_idx = ptr_r.read_u32le() if pat_ver >= 2 else 0
            ch = ptr_r.read_u32le()
            pat_idx = ptr_r.read_u32le()
            items = ptr_r.read_u32le()
            check_alloc_bound(items, 8, max_bytes=4 * 1024 * 1024, what="FTM pattern items")
            if not (0 <= t_idx < len(subsongs)) or not (0 <= ch < n_channels):
                raise FormatError(f"FTM pattern targets out-of-range (track={t_idx}, ch={ch}).")
            if pat_idx > 255:
                raise FormatError(f"FTM pattern index {pat_idx} exceeds maximum (255).")
            sub = subsongs[t_idx]
            fx_cols = sub.effect_columns[ch]
            is_noise = ch < len(channel_ids) and channel_ids[ch] == 3
            cells: dict[int, Cell] = {}
            for _ in range(items):
                row = ptr_r.read_u32le()
                nv = ptr_r.read_u8()
                ov = ptr_r.read_u8()
                iv = ptr_r.read_u8()
                vv = ptr_r.read_u8()
                fxs: list[Effect | None] = []
                for _ in range(fx_cols):
                    ef_id = ptr_r.read_u8()
                    ef_param = ptr_r.read_u8()
                    if ef_id == 0:
                        fxs.append(None)
                    else:
                        code = FTM_EFFECT_ID_TO_CODE.get(ef_id, "?")
                        fxs.append(Effect(code, ef_param))
                note = _decode_ftm_note(nv, ov, is_noise=is_noise)
                if iv == FTM_INST_HOLD:
                    inst_val: int | None = FTM_INST_HOLD
                elif iv >= FTM_INST_NONE:
                    inst_val = None
                else:
                    inst_val = iv
                vol_val: int | None = None if vv >= FTM_VOL_NONE else vv
                if row < sub.n_rows:
                    cell = Cell(note, inst_val, vol_val, fxs)
                    if not cell.is_empty():
                        cells[row] = cell
            sub.tracks[ch][pat_idx] = Track._from_cells(sub.n_rows, cells)

    # 10. GROOVES (0CC/Dn)
    song.grooves = {}
    if b"GROOVES" in by_tag:
        _, gpay = by_tag[b"GROOVES"][0]
        gr = BinaryReader(gpay)
        gcount = gr.read_u8()
        if gcount > 32:
            raise FormatError(f"Invalid FamiTracker groove count {gcount}.")
        for _ in range(gcount):
            gidx = gr.read_u8()
            gsize = gr.read_u8()
            if gidx > 31:
                raise FormatError(f"Invalid FamiTracker groove index {gidx}.")
            if gsize < 1 or gsize > 128:
                raise FormatError(f"Invalid FamiTracker groove length {gsize}.")
            song.grooves[gidx] = [max(1, gr.read_u8()) for _ in range(gsize)]
        if not gr.eof:
            g_tracks = gr.read_u8()
            for t in range(g_tracks):
                flag = bool(gr.read_u8())
                if t < len(subsongs):
                    subsongs[t].use_groove = flag
                    if flag and subsongs[t].speed in song.grooves:
                        subsongs[t].speeds = list(song.grooves[subsongs[t].speed])

    # Clamp non-groove speed==0 to 1 only after GROOVES (where speed==0 selects Groove 0).
    for sub in subsongs:
        if not sub.use_groove and sub.speed == 0:
            sub.speed = 1
            sub.speeds = [1]

    # 11. BOOKMARKS (0CC/Dn)
    song.bookmarks = []
    if b"BOOKMARKS" in by_tag:
        _, bpay = by_tag[b"BOOKMARKS"][0]
        br = BinaryReader(bpay)
        bcount = br.read_u32le()
        check_alloc_bound(bcount, 16, max_bytes=4 * 1024 * 1024, what="FTM bookmarks")
        for _ in range(bcount):
            b_tr = br.read_u8()
            b_fr = br.read_u8()
            b_rw = br.read_u8()
            b_h1 = br.read_u32le()
            b_h2 = br.read_u32le()
            b_fl = bool(br.read_u8())
            b_nm = br.read_cstr(encoding="latin-1")
            song.bookmarks.append(FTMBookmark(b_tr, b_fr, b_rw, b_h1, b_h2, b_fl, b_nm))


def _write_block(w: BinaryWriter, tag: bytes, version: int, payload: bytes) -> None:
    w.write_bytes(tag[:16].ljust(16, b"\x00"))
    w.write_u32le(version)
    w.write_u32le(len(payload))
    w.write_bytes(payload)


def serialize_ftm(song: FTMSong) -> bytes:
    """Serialize ``song`` to canonical FamiTracker 0x0440 binary format."""
    if not (1 <= len(song.subsongs) <= 64):
        raise FormatError(f"FamiTracker supports 1..64 subsongs, got {len(song.subsongs)}.")

    base_tempo = song.base_tempo()
    subsongs: list[FTMSubsong] = [
        s if isinstance(s, FTMSubsong) else FTMSubsong(
            s.n_channels,
            n_rows=s.n_rows,
            name=s.name,
            orders=s.orders,
            tracks=s.tracks,
            effect_columns=s.effect_columns,
            speed=s.speeds[0] if s.speeds else 6,
            tempo=int(base_tempo),
            engine_hz=song.effective_engine_hz(),
            base_tempo=base_tempo,
            highlight_a=s.highlight_a,
            highlight_b=s.highlight_b,
        )
        for s in song.subsongs
    ]
    n_channels = subsongs[0].n_channels
    if not (1 <= n_channels <= 64):
        raise FormatError(f"FamiTracker channel count must be 1..64, got {n_channels}.")
    for sub in subsongs:
        if sub.n_channels != n_channels:
            raise FormatError(f"All FamiTracker subsongs must have {n_channels} channels, got {sub.n_channels}.")
        if not (1 <= sub.n_rows <= 256):
            raise FormatError(f"FamiTracker pattern length must be 1..256, got {sub.n_rows}.")
        if not (1 <= sub.n_orders <= 256):
            raise FormatError(f"FamiTracker frame count must be 1..256, got {sub.n_orders}.")
        if not (0 <= sub.speed <= 255):
            raise FormatError(f"FamiTracker subsong speed must be 0..255, got {sub.speed}.")
        if not (0 <= sub.tempo <= 255):
            raise FormatError(f"FamiTracker subsong tempo must be 0..255, got {sub.tempo}.")
        for ch_idx, fc in enumerate(sub.effect_columns):
            if not (1 <= fc <= 4):
                raise FormatError(f"FamiTracker effect columns must be 1..4 (channel {ch_idx} has {fc}).")

    w = BinaryWriter()
    magic = DN_FTM_MAGIC if song.variant == "dn" else FTM_MAGIC
    w.write_bytes(magic)
    w.write_u32le(CANONICAL_FTM_VERSION)

    # 1. PARAMS (v6)
    pw = BinaryWriter()
    pw.write_u8(song.expansion & 0xFF)
    pw.write_u32le(n_channels)
    pw.write_u32le(song.machine)
    pw.write_u32le(song.engine_speed)
    pw.write_u32le(song.vibrato_style)
    pw.write_u32le(subsongs[0].highlight_a)
    pw.write_u32le(subsongs[0].highlight_b)
    if song.expansion & EXP_N163:
        pw.write_u32le(song.n163_channels)
    pw.write_u32le(song.speed_split_point)
    _write_block(w, b"PARAMS", 6, pw.to_bytes())

    # 2. INFO (v1)
    iw = BinaryWriter()
    iw.write_fixed_str(song.title, 32, pad=0, encoding="latin-1", what="Title")
    iw.write_fixed_str(song.author, 32, pad=0, encoding="latin-1", what="Author")
    iw.write_fixed_str(song.copyright, 32, pad=0, encoding="latin-1", what="Copyright")
    _write_block(w, b"INFO", 1, iw.to_bytes())

    # 3. HEADER (v3)
    hw = BinaryWriter()
    hw.write_u8(len(subsongs) - 1)
    for sub in subsongs:
        hw.write_cstr(sub.name, encoding="latin-1", what="Track name")
    default_ids = canonical_channel_ids(song.expansion, song.n163_channels)
    ch_ids = (song.channel_ids + default_ids + list(range(n_channels)))[:n_channels]
    for ch in range(n_channels):
        hw.write_u8(ch_ids[ch] & 0xFF)
        for sub in subsongs:
            hw.write_u8(sub.effect_columns[ch] - 1)
    _write_block(w, b"HEADER", 3, hw.to_bytes())

    # 4. INSTRUMENTS (v6)
    if len(song.instruments) > 64:
        raise FormatError(f"FamiTracker supports at most 64 instruments, got {len(song.instruments)}.")
    ins_w = BinaryWriter()
    ins_w.write_u32le(len(song.instruments))
    for inst in song.instruments:
        if inst.inst_type not in (INST_2A03, INST_VRC6, INST_VRC7, INST_FDS, INST_N163, INST_S5B):
            raise FormatError(f"Unsupported FamiTracker instrument type {inst.inst_type}.")
        ins_w.write_u32le(inst.index)
        ins_w.write_u8(inst.inst_type)
        if inst.inst_type in (INST_2A03, INST_VRC6, INST_S5B):
            ins_w.write_u32le(len(inst.sequences))
            for en, sidx in inst.sequences:
                ins_w.write_u8(1 if en else 0)
                ins_w.write_u8(sidx & 0xFF)
            if inst.inst_type == INST_2A03:
                for note_i in range(96):
                    smp, pitch, delta = inst.dpcm_keymap.get(note_i, (0, 0, -1))
                    ins_w.write_u8(smp & 0xFF)
                    ins_w.write_u8(pitch & 0xFF)
                    ins_w.write_i8(max(-128, min(127, delta)))
        elif inst.inst_type == INST_VRC7:
            ins_w.write_u32le(inst.vrc7_patch)
            ins_w.write_bytes((inst.vrc7_regs + b"\x00" * 8)[:8])
        elif inst.inst_type == INST_FDS:
            for b in (inst.fds_wave + [0] * 64)[:64]:
                ins_w.write_u8(b & 0xFF)
            for b in (inst.fds_mod_table + [0] * 32)[:32]:
                ins_w.write_u8(b & 0xFF)
            ins_w.write_u32le(inst.fds_mod_rate)
            ins_w.write_u32le(inst.fds_mod_depth)
            ins_w.write_u32le(inst.fds_mod_delay)
            seqs_fds = list(inst.fds_sequences)
            while len(seqs_fds) < 3:
                seqs_fds.append(FTMSequence(index=inst.index, seq_type=len(seqs_fds), chip="fds"))
            for seq in seqs_fds[:3]:
                if len(seq.data) > 252:
                    raise FormatError(f"FDS sequence length {len(seq.data)} exceeds maximum (252).")
                ins_w.write_u8(len(seq.data))
                ins_w.write_i32le(seq.loop)
                ins_w.write_i32le(seq.release)
                ins_w.write_u32le(seq.setting)
                for v in seq.data:
                    ins_w.write_i8(max(-128, min(127, v)))
        elif inst.inst_type == INST_N163:
            if inst.n163_wave_size > 256 or len(inst.n163_waves) > 64:
                raise FormatError(
                    f"Invalid N163 wavetable dimensions (size={inst.n163_wave_size}, count={len(inst.n163_waves)})."
                )
            ins_w.write_u32le(len(inst.sequences))
            for en, sidx in inst.sequences:
                ins_w.write_u8(1 if en else 0)
                ins_w.write_u8(sidx & 0xFF)
            ins_w.write_u32le(inst.n163_wave_size)
            ins_w.write_u32le(inst.n163_wave_pos)
            ins_w.write_u32le(len(inst.n163_waves))
            for wave in inst.n163_waves:
                for b in (wave + [0] * inst.n163_wave_size)[: inst.n163_wave_size]:
                    ins_w.write_u8(b & 0xFF)
        name_bytes = encode_text_once(inst.name, encoding="latin-1", what="Instrument name")
        ins_w.write_u32le(len(name_bytes))
        ins_w.write_bytes(name_bytes)
    _write_block(w, b"INSTRUMENTS", 6, ins_w.to_bytes())

    # 5. SEQUENCES per chip
    by_chip: dict[str, list[FTMSequence]] = {"2a03": [], "vrc6": [], "n163": [], "s5b": []}
    for seq in song.sequences:
        if seq.chip not in by_chip:
            raise FormatError(f"Unsupported FamiTracker sequence chip {seq.chip!r}; expected 2a03/vrc6/n163/s5b.")
        if len(seq.data) > 252:
            raise FormatError(f"FamiTracker sequence length {len(seq.data)} exceeds maximum (252).")
        by_chip[seq.chip].append(seq)

    def _emit_seq_v6(tag: bytes, seqs: list[FTMSequence]) -> None:
        sw = BinaryWriter()
        sw.write_u32le(len(seqs))
        for s in seqs:
            sw.write_u32le(s.index)
            sw.write_u32le(s.seq_type)
            sw.write_u8(len(s.data))
            sw.write_i32le(s.loop)
            for v in s.data:
                sw.write_i8(max(-128, min(127, v)))
        for s in seqs:
            sw.write_i32le(s.release)
            sw.write_u32le(s.setting)
        _write_block(w, tag, 6, sw.to_bytes())

    def _emit_seq_v1(tag: bytes, seqs: list[FTMSequence]) -> None:
        sw = BinaryWriter()
        sw.write_u32le(len(seqs))
        for s in seqs:
            sw.write_u32le(s.index)
            sw.write_u32le(s.seq_type)
            sw.write_u8(len(s.data))
            sw.write_i32le(s.loop)
            sw.write_i32le(s.release)
            sw.write_u32le(s.setting)
            for v in s.data:
                sw.write_i8(max(-128, min(127, v)))
        _write_block(w, tag, 1, sw.to_bytes())

    _emit_seq_v6(b"SEQUENCES", by_chip["2a03"])
    if by_chip["vrc6"]:
        _emit_seq_v6(b"SEQUENCES_VRC6", by_chip["vrc6"])
    if by_chip["n163"]:
        _emit_seq_v1(b"SEQUENCES_N163", by_chip["n163"])
    if by_chip["s5b"]:
        _emit_seq_v1(b"SEQUENCES_S5B", by_chip["s5b"])

    # 6. FRAMES (v3)
    fw = BinaryWriter()
    for sub in subsongs:
        fw.write_u32le(sub.n_orders)
        fw.write_u32le(sub.speed)
        fw.write_u32le(sub.tempo)
        fw.write_u32le(sub.n_rows)
        for o in range(sub.n_orders):
            for ch in range(n_channels):
                fw.write_u8(sub.orders.get(o, ch))
    _write_block(w, b"FRAMES", 3, fw.to_bytes())

    # 7. PATTERNS (v5)
    pat_w = BinaryWriter()
    for t_idx, sub in enumerate(subsongs):
        for ch in range(n_channels):
            fx_cols = sub.effect_columns[ch]
            chan_id = ch_ids[ch]
            for pat_idx in sorted(sub.tracks[ch]):
                if pat_idx > 255:
                    raise FormatError(f"FamiTracker pattern index {pat_idx} exceeds maximum (255).")
                track = sub.tracks[ch][pat_idx]
                nonempty = list(track.iter_nonempty())
                if not nonempty:
                    continue
                pat_w.write_u32le(t_idx)
                pat_w.write_u32le(ch)
                pat_w.write_u32le(pat_idx)
                pat_w.write_u32le(len(nonempty))
                for row, cell in nonempty:
                    pat_w.write_u32le(row)
                    nv, ov = _encode_ftm_note(cell.note)
                    pat_w.write_u8(nv & 0xFF)
                    pat_w.write_u8(ov & 0xFF)
                    if cell.instrument is None:
                        pat_w.write_u8(FTM_INST_NONE)
                    elif cell.instrument == FTM_INST_HOLD or 0 <= cell.instrument < FTM_INST_NONE:
                        pat_w.write_u8(cell.instrument)
                    else:
                        raise FormatError(f"Invalid FamiTracker instrument index {cell.instrument}.")
                    pat_w.write_u8(FTM_VOL_NONE if cell.volume is None else (cell.volume & 0xFF))
                    for col in range(fx_cols):
                        fx = cell.get_effect(col)
                        if fx is None:
                            pat_w.write_u8(0)
                            pat_w.write_u8(0)
                        else:
                            ef_id = effect_code_to_id(fx.code, channel_id=chan_id)
                            if ef_id is None:
                                raise FormatError(f"Unsupported FamiTracker effect code {fx.code!r}.")
                            pat_w.write_u8(ef_id)
                            pat_w.write_u8(0 if fx.param is None else (fx.param & 0xFF))
    _write_block(w, b"PATTERNS", 5, pat_w.to_bytes())

    # 8. DPCM SAMPLES (v1)
    if len(song.samples) > 64:
        raise FormatError(f"FamiTracker supports at most 64 DPCM samples, got {len(song.samples)}.")
    dw = BinaryWriter()
    dw.write_u8(len(song.samples))
    for dpcm_smp in song.samples:
        dw.write_u8(dpcm_smp.index)
        nbytes = encode_text_once(dpcm_smp.name, encoding="latin-1", what="DPCM sample name")
        dw.write_u32le(len(nbytes))
        dw.write_bytes(nbytes)
        raw_dpcm = dpcm_smp.encoded_dpcm_bytes()
        dw.write_u32le(len(raw_dpcm))
        dw.write_bytes(raw_dpcm)
    _write_block(w, b"DPCM SAMPLES", 1, dw.to_bytes())

    # Optional COMMENTS, GROOVES, BOOKMARKS, PARAMS_EXTRA, and unknown blocks
    if song.comment or song.show_comment_on_open:
        cw = BinaryWriter()
        cw.write_u32le(1 if song.show_comment_on_open else 0)
        cw.write_cstr(song.comment, encoding="latin-1", what="Comment")
        _write_block(w, b"COMMENTS", 1, cw.to_bytes())

    if song.grooves:
        if len(song.grooves) > 32:
            raise FormatError(f"FamiTracker supports at most 32 grooves, got {len(song.grooves)}.")
        gw = BinaryWriter()
        gw.write_u8(len(song.grooves))
        for gidx in sorted(song.grooves):
            if not (0 <= gidx <= 31):
                raise FormatError(f"FamiTracker groove index must be 0..31, got {gidx}.")
            entries = song.grooves[gidx]
            if not (1 <= len(entries) <= 128):
                raise FormatError(f"FamiTracker groove length must be 1..128, got {len(entries)}.")
            gw.write_u8(gidx)
            gw.write_u8(len(entries))
            for e in entries:
                gw.write_u8(validate_int(e, min_value=1, max_value=255, name="groove entry"))
        gw.write_u8(len(subsongs))
        for sub in subsongs:
            gw.write_u8(1 if sub.use_groove else 0)
        _write_block(w, b"GROOVES", 1, gw.to_bytes())

    if song.bookmarks:
        bw = BinaryWriter()
        bw.write_u32le(len(song.bookmarks))
        for bm in song.bookmarks:
            bw.write_u8(bm.track & 0xFF)
            bw.write_u8(bm.frame & 0xFF)
            bw.write_u8(bm.row & 0xFF)
            bw.write_u32le(bm.highlight1)
            bw.write_u32le(bm.highlight2)
            bw.write_u8(1 if bm.persist else 0)
            bw.write_cstr(bm.name, encoding="latin-1", what="Bookmark name")
        _write_block(w, b"BOOKMARKS", 1, bw.to_bytes())

    if song.linear_pitch or song.global_semitone or song.global_cent:
        pew = BinaryWriter()
        pew.write_u32le(1 if song.linear_pitch else 0)
        pew.write_i8(song.global_semitone)
        pew.write_i8(song.global_cent)
        _write_block(w, b"PARAMS_EXTRA", 2, pew.to_bytes())

    for tag, bver, rb in song.unknown_blocks:
        if rb.can_passthrough and rb.payload is not None:
            _write_block(w, tag, bver, rb.payload)

    w.write_bytes(b"END")
    return w.to_bytes()
