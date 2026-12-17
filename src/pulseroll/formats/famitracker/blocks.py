"""FamiTracker / 0CC / Dn-FamiTracker binary container, block codecs, and two-stage probing."""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from ..._binary import BinaryReader, BinaryWriter, check_alloc_bound
from ..._validation import (
    HEX_DIGITS_UPPER,
    I32_MAX,
    I32_MIN,
    encode_text_once,
    parse_note,
    semitone_to_note,
    validate_bool,
    validate_float,
    validate_format_int,
    validate_int,
)
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, RawBlock, Subsong, Track
from .effects import _FTM_050B_TO_CANON_ID, effect_code_to_id, effect_id_to_code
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
DN_FTM_MAGIC = b"Dn-FamiTracker Module"
CANONICAL_FTM_VERSION = 0x0440

#: Expansion chip bitmask flag for Konami VRC6.
EXP_VRC6 = 0x01
#: Expansion chip bitmask flag for Konami VRC7.
EXP_VRC7 = 0x02
#: Expansion chip bitmask flag for Nintendo FDS.
EXP_FDS = 0x04
#: Expansion chip bitmask flag for Nintendo MMC5.
EXP_MMC5 = 0x08
#: Expansion chip bitmask flag for Namco 163 (N163).
EXP_N163 = 0x10
#: Expansion chip bitmask flag for Sunsoft 5B (S5B).
EXP_S5B = 0x20

FTM_INST_NONE = 0x40
#: Instrument hold pseudo-index (``0x41``, displayed as ``&&``) used by 0CC-FamiTracker and Dn-FamiTracker.
FTM_INST_HOLD = 0x41
FTM_VOL_NONE = 0x10


class FTMSubsong(Subsong):
    """FamiTracker subsong extending :class:`Subsong` with speed, tempo, and groove mode."""

    _DIFF_PROPERTIES = ("speed", "tempo", "use_groove", "speeds", "tick_hz")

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
        del base_tempo
        spd = validate_int(speed, min_value=0, max_value=255, name="speed")
        tmp = validate_int(tempo, min_value=0, max_value=255, name="tempo")
        rows = validate_int(n_rows, min_value=1, max_value=256, name="n_rows")
        groove_flag = validate_bool(use_groove, name="use_groove")
        self._engine_hz: float = validate_float(engine_hz, min_value=0.001, name="engine_hz")
        self._speed: int = spd
        self._tempo: int = tmp
        self._use_groove: bool = groove_flag
        eff_hz = self._engine_hz if tmp == 0 else (0.4 * tmp)
        self._tick_hz: float = eff_hz
        self._speeds: list[int] = [max(1, spd)]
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
        # Preserve exact speed=0 (Groove 0) and tempo=0 (direct engine rate) after Subsong.__init__
        self._speed = spd
        self._tempo = tmp
        self._tick_hz = eff_hz
        self._speeds = [max(1, spd)]

    @property
    def speed(self) -> int:
        return self._speed

    @speed.setter
    def speed(self, value: int) -> None:
        spd = validate_int(value, min_value=0, max_value=255, name="speed")
        self._speed = spd
        if not self._use_groove:
            self._speeds = [max(1, spd)]

    @property
    def speeds(self) -> list[int]:
        return self._speeds

    @speeds.setter
    def speeds(self, value: list[int]) -> None:
        seq = [validate_int(s, min_value=1, name="speed") for s in value]
        if not seq:
            raise ValueError("Subsong speeds must be non-empty.")
        self._speeds = seq
        if not self._use_groove and len(seq) == 1 and seq[0] <= 255:
            self._speed = seq[0]

    @property
    def tempo(self) -> int:
        return self._tempo

    @tempo.setter
    def tempo(self, value: int) -> None:
        tmp = validate_int(value, min_value=0, max_value=255, name="tempo")
        self._tempo = tmp
        self._tick_hz = self._engine_hz if tmp == 0 else (0.4 * tmp)

    @property
    def tick_hz(self) -> float:
        return self._tick_hz

    @tick_hz.setter
    def tick_hz(self, value: float) -> None:
        hz = validate_float(value, min_value=0.001, name="tick_hz")
        self._tick_hz = hz
        if not (self._tempo == 0 and abs(hz - self._engine_hz) < 1e-9):
            self._tempo = max(0, min(255, round(hz / 0.4)))

    @property
    def use_groove(self) -> bool:
        return self._use_groove

    @use_groove.setter
    def use_groove(self, value: bool) -> None:
        self._use_groove = validate_bool(value, name="use_groove")

    def _sync_engine_hz(self, engine_hz: float) -> None:
        self._engine_hz = float(engine_hz)
        if self._tempo == 0:
            self._tick_hz = self._engine_hz


def _match_ftm_magic(data: bytes) -> tuple[int, bool] | None:
    """Return ``(magic_len, is_dn_21byte_magic)`` or ``None``."""
    if data.startswith(DN_FTM_MAGIC):
        return len(DN_FTM_MAGIC), True
    if data.startswith(FTM_MAGIC):
        return len(FTM_MAGIC), False
    return None


def _has_ftm_magic(data: bytes) -> bool:
    return _match_ftm_magic(data) is not None


def _scan_ftm_block_headers(data: bytes) -> tuple[int, bool, set[bytes]] | tuple[int | None, bool, str]:
    """Validate FamiTracker header and walk the full block chain to ``END``.

    Returns ``(version, is_dn_magic, scanned_tags)`` on success, or
    ``(version_or_None, is_dn_magic, error_message)`` on failure.
    """
    matched = _match_ftm_magic(data)
    if matched is None:
        return None, False, "Missing FamiTracker Module header signature."
    magic_len, is_dn_magic = matched
    if len(data) < magic_len + 4:
        return None, is_dn_magic, f"Truncated {magic_len + 4}-byte FamiTracker header."

    version = struct.unpack_from("<I", data, magic_len)[0]
    if not (0x0100 <= version <= 0x0600):
        return version, is_dn_magic, f"Unsupported FamiTracker file version 0x{version:04X}."
    if len(data) < magic_len + 4 + 24:
        return version, is_dn_magic, "Truncated FamiTracker file: missing block header."

    scanned_tags: set[bytes] = set()
    pos = magic_len + 4
    n = len(data)
    found_end = False
    while pos < n:
        if pos + 3 <= n and data[pos : pos + 3] == b"END":
            found_end = True
            break
        if pos + 24 > n:
            return version, is_dn_magic, f"Truncated FamiTracker block header at offset {pos}."
        btag = data[pos : pos + 16].split(b"\x00", 1)[0]
        if btag == b"END":
            found_end = True
            break
        if not btag:
            return version, is_dn_magic, f"Empty FamiTracker block tag at offset {pos}."
        scanned_tags.add(btag)
        bsize = struct.unpack_from("<I", data, pos + 20)[0]
        next_pos = pos + 24 + bsize
        if next_pos <= pos or next_pos > n:
            return version, is_dn_magic, f"Truncated FamiTracker block {btag!r} payload ({bsize} bytes) at offset {pos}."
        pos = next_pos

    if not found_end:
        return version, is_dn_magic, "Truncated FamiTracker module: missing END terminator."
    if b"PARAMS" not in scanned_tags:
        return version, is_dn_magic, "Missing required PARAMS block in FamiTracker module."
    return version, is_dn_magic, scanned_tags


def is_valid_ftm(data: bytes) -> bool:
    """Stage-1 header validation for FamiTracker / 0CC / Dn-FamiTracker modules."""
    res = _scan_ftm_block_headers(data)
    return isinstance(res[2], set)


def is_damaged_ftm(data: bytes) -> bool:
    """Stage-2 damaged signature check for truncated/corrupt FTM modules."""
    return _has_ftm_magic(data)


def probe_ftm(path: str, data: bytes) -> ProbeResult:
    """Lightweight two-stage probe for FamiTracker / 0CC / Dn-FamiTracker modules."""
    warnings: list[str] = []
    errors: list[str] = []
    metadata: dict[str, object] = {}

    version, is_dn_magic, scan_res = _scan_ftm_block_headers(data)
    if version is not None:
        metadata["file_version"] = version
    if isinstance(scan_res, str):
        if version is not None:
            metadata["variant"] = "dn" if is_dn_magic else "ftm"
        errors.append(scan_res)
        return ProbeResult(path, "ftm", False, "FTMSong", tuple(warnings), tuple(errors), metadata)

    scanned_tags = scan_res
    lower_path = path.lower()
    if is_dn_magic or (scanned_tags & _DN_INDICATOR_BLOCKS) or lower_path.endswith(".dnm"):
        metadata["variant"] = "dn"
    elif (scanned_tags & _ZEROCC_INDICATOR_BLOCKS) or lower_path.endswith(".0cc"):
        metadata["variant"] = "0cc"
    else:
        metadata["variant"] = "ftm"

    return ProbeResult(path, "ftm", True, "FTMSong", tuple(warnings), tuple(errors), metadata)


def canonical_channel_ids(expansion: int, n163_channels: int = 0) -> list[int]:
    """Return canonical FamiTracker ``HEADER`` channel IDs for ``expansion``."""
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
    """Return the human-readable channel name for a FamiTracker ``HEADER`` channel ID."""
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
        buf_idx = octave_val & 0x03
        return "echo" if buf_idx == 0 else f"^{buf_idx}"
    if 1 <= note_val <= 12:
        semi = octave_val * 12 + (note_val - 1)
        if is_noise:
            if 0 <= semi <= 15:
                return f"{semi:X}-#"
            if 16 <= semi <= 95:
                period = semi & 0x0F
                bank = semi >> 4
                return f"{period:X}-#{bank}"
            return f"{semi & 0x0F:X}-#"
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
    if note == "echo" or note == "^0":
        return 15, 0
    if len(note) == 2 and note[0] == "^" and note[1] in ("1", "2", "3"):
        return 15, int(note[1])
    if len(note) in (3, 4) and note[1:3] == "-#":
        if note[0].upper() not in HEX_DIGITS_UPPER:
            raise FormatError(f"Cannot serialize invalid FTM noise note {note!r}.")
        period = int(note[0], 16)
        bank = 0
        if len(note) == 4:
            if note[3] not in "012345":
                raise FormatError(f"Cannot serialize invalid FTM noise note {note!r} (bank must be 0..5).")
            bank = int(note[3])
        linear = (bank << 4) | period
        return (linear % 12) + 1, linear // 12
    parsed = parse_note(note)
    if parsed is None:
        raise FormatError(f"Cannot serialize invalid FTM note {note!r}.")
    semitone, octave = parsed
    if not (0 <= octave <= 7):
        raise FormatError(f"FTM note {note!r} octave out of range 0..7.")
    return semitone + 1, octave


def _read_blocks(data: bytes) -> tuple[int, bool, list[tuple[bytes, int, bytes]]]:
    matched = _match_ftm_magic(data)
    if matched is None:
        raise FormatError(f"Invalid FamiTracker magic: {data[:21]!r}.")
    magic_len, is_dn_magic = matched
    r = BinaryReader(data)
    r.skip(magic_len)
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
        if not tag:
            raise FormatError("Empty FamiTracker block tag.")
        bver = r.read_u32le()
        bsize = r.read_u32le()
        payload = r.read_bytes(bsize)
        blocks.append((tag, bver, payload))
    if not saw_end:
        raise TruncatedDataError("Truncated FamiTracker module: missing END marker.")
    return file_version, is_dn_magic, blocks


_MAX_FTM_SEQUENCES_PER_BLOCK = 1024
_MAX_FTM_SEQUENCE_STEPS_PER_BLOCK = 131_072


def _parse_sequences_block(r: BinaryReader, bver: int, chip: str) -> list[FTMSequence]:
    count = r.read_u32le()
    if count > _MAX_FTM_SEQUENCES_PER_BLOCK:
        raise FormatError(
            f"FamiTracker {chip} sequence count {count} exceeds maximum ({_MAX_FTM_SEQUENCES_PER_BLOCK})."
        )
    check_alloc_bound(count, 16, max_bytes=4 * 1024 * 1024, what=f"{chip} sequences")
    seqs: list[FTMSequence] = []
    total_steps = 0
    if chip in ("n163", "s5b"):
        for _ in range(count):
            idx = r.read_u32le()
            stype = r.read_u32le()
            length = r.read_u8()
            total_steps += length
            if total_steps > _MAX_FTM_SEQUENCE_STEPS_PER_BLOCK:
                raise FormatError(f"FamiTracker {chip} sequence steps exceed safety limit.")
            loop = r.read_i32le()
            release = r.read_i32le()
            setting = r.read_u32le()
            vals = [r.read_i8() for _ in range(length)]
            seqs.append(FTMSequence(index=idx, seq_type=stype, chip=chip, loop=loop, release=release, setting=setting, data=vals))
        return seqs

    if bver in (1, 2):
        # FTM v1 and v2 stored (index: u32, [type: u32 in v2], count: u8, count * (value: i8, repeat: u8))
        # with no loop field, where each pair expands to `repeat` frames.
        for _ in range(count):
            idx = r.read_u32le()
            stype = r.read_u32le() if bver == 2 else 0
            n_entries = r.read_u8()
            vals_old: list[int] = []
            for _ in range(n_entries):
                val = r.read_i8()
                rep = r.read_u8()
                if rep > 0:
                    take = min(rep, max(0, 252 - len(vals_old)))
                    vals_old.extend([val] * take)
            total_steps += len(vals_old)
            if total_steps > _MAX_FTM_SEQUENCE_STEPS_PER_BLOCK:
                raise FormatError(f"FamiTracker {chip} sequence steps exceed safety limit.")
            seqs.append(FTMSequence(index=idx, seq_type=stype, chip=chip, data=vals_old))
        return seqs

    # bver 3..6: first pass reads index, type, length, loop, data; v3-v4/v5-v6 read release/setting
    indices_counts: list[FTMSequence] = []
    for _ in range(count):
        idx = r.read_u32le()
        stype = r.read_u32le()
        length = r.read_u8()
        total_steps += length
        if total_steps > _MAX_FTM_SEQUENCE_STEPS_PER_BLOCK:
            raise FormatError(f"FamiTracker {chip} sequence steps exceed safety limit.")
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


_DN_INDICATOR_BLOCKS = frozenset({b"PARAMS_EMU", b"JSON", b"TUNING"})
_ZEROCC_INDICATOR_BLOCKS = frozenset({b"GROOVES", b"PARAMS_EXTRA", b"BOOKMARKS", b"DETUNETABLES", b"SEQUENCES_S5B"})


def _check_save_int(val: object, min_v: int, max_v: int, name: str) -> int:
    label = name if name.startswith("FamiTracker ") else f"FamiTracker {name}"
    return validate_format_int(val, min_value=min_v, max_value=max_v, name=label)


def load_ftm_into(song: FTMSong, data: bytes, *, filename: str = "") -> None:
    """Parse a FamiTracker / 0CC / Dn-FamiTracker module into ``song``."""
    file_version, is_dn_magic, blocks = _read_blocks(data)
    song.file_version = file_version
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
        b"SEQUENCES_N106",
        b"SEQUENCES_S5B",
        b"FRAMES",
        b"PATTERNS",
        b"DPCM SAMPLES",
        b"COMMENTS",
        b"GROOVES",
        b"BOOKMARKS",
        b"PARAMS_EXTRA",
        b"TUNING",
    }
    block_tags: set[bytes] = set()
    for tag, bver, payload in blocks:
        block_tags.add(tag)
        if tag in known_tags:
            if tag in by_tag:
                # Preserve duplicate known blocks losslessly in unknown_blocks rather than discarding
                unknown_blocks.append((tag, bver, RawBlock.capture(tag, payload, expected_len=len(payload))))
                song.load_warnings.append(f"Preserved duplicate FamiTracker {tag.decode('latin-1')} block.")
            else:
                by_tag[tag] = [(bver, payload)]
        else:
            unknown_blocks.append((tag, bver, RawBlock.capture(tag, payload, expected_len=len(payload))))
    song.unknown_blocks = unknown_blocks

    lower_fn = filename.lower()
    if is_dn_magic or (block_tags & _DN_INDICATOR_BLOCKS) or lower_fn.endswith(".dnm"):
        variant = "dn"
    elif (block_tags & _ZEROCC_INDICATOR_BLOCKS) or lower_fn.endswith(".0cc"):
        variant = "0cc"
    else:
        variant = "ftm"
    song.variant = variant
    song.tracker = {"dn": "Dn-FamiTracker", "0cc": "0CC-FamiTracker", "ftm": "FamiTracker"}[variant]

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
    if n_channels == 5 and song.expansion == 0xFF:
        song.expansion = 0
    if song.expansion > 0x3F:
        raise FormatError(f"Invalid FamiTracker expansion chip mask 0x{song.expansion:02X}.")
    machine = pr.read_u32le()
    if machine not in (0, 1):
        raise FormatError(f"Invalid FamiTracker machine {machine} (expected 0=NTSC or 1=PAL).")
    song.machine = machine
    if pver >= 7:
        rate_type = pr.read_u32le()
        rate_val = pr.read_u32le()
        if rate_type == 1 and rate_val > 0:
            song.engine_speed = max(0, min(800, round(1_000_000.0 / rate_val)))
        else:
            song.engine_speed = 0
    else:
        raw_engine_speed = pr.read_u32le()
        if raw_engine_speed > 800:
            raise FormatError(f"Invalid FamiTracker engine_speed {raw_engine_speed} (expected 0..800).")
        song.engine_speed = raw_engine_speed
    song.vibrato_style = pr.read_u32le() if pver >= 3 else 0
    if pver >= 9:
        _sweep_reset = pr.read_u32le()
    hl_a = pr.read_u32le() if 4 <= pver <= 6 else 4
    hl_b = pr.read_u32le() if 4 <= pver <= 6 else 16
    if pver >= 5 and (song.expansion & EXP_N163):
        n163_ch = pr.read_u32le()
        if not (1 <= n163_ch <= 8):
            raise FormatError(f"Invalid FamiTracker N163 channel count {n163_ch} (expected 1..8).")
        song.n163_channels = n163_ch
    else:
        song.n163_channels = 0
    song.speed_split_point = pr.read_u32le() if pver >= 6 else 21
    song.linear_pitch = False
    song.global_semitone = 0
    song.global_cent = 0
    if pver == 8 and pr.remaining >= 2:
        song.global_semitone = pr.read_i8()
        song.global_cent = pr.read_i8()
    song.system = _expansion_system_name(song.expansion)

    # Optional PARAMS_EXTRA & TUNING
    if b"PARAMS_EXTRA" in by_tag:
        pe_ver, pe_pay = by_tag[b"PARAMS_EXTRA"][0]
        per = BinaryReader(pe_pay)
        song.linear_pitch = bool(per.read_u32le())
        if pe_ver >= 2:
            song.global_semitone = per.read_i8()
            song.global_cent = per.read_i8()
    if b"TUNING" in by_tag:
        t_ver, t_pay = by_tag[b"TUNING"][0]
        if t_ver == 1 and len(t_pay) >= 2:
            tr = BinaryReader(t_pay)
            song.global_semitone = tr.read_i8()
            song.global_cent = tr.read_i8()
        else:
            song.unknown_blocks.append((b"TUNING", t_ver, RawBlock.capture(b"TUNING", t_pay, expected_len=len(t_pay))))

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

    # 3. COMMENTS (tolerate non-NUL-terminated comment payloads)
    song.comment = ""
    song.show_comment_on_open = False
    if b"COMMENTS" in by_tag:
        _, cpay = by_tag[b"COMMENTS"][0]
        cr = BinaryReader(cpay)
        song.show_comment_on_open = bool(cr.read_u32le())
        if not cr.eof:
            rem = cr.slice_remaining()
            nul = rem.find(b"\x00")
            raw_txt = rem[:nul] if nul >= 0 else rem
            song.comment = raw_txt.decode("latin-1")

    # 4. HEADER
    n_tracks = 1
    track_names: list[str] = [""]
    channel_ids: list[int] = list(range(n_channels))
    fx_cols_per_track: list[list[int]] = [[1] * n_channels]
    per_track_hl: list[tuple[int, int]] | None = None
    if b"HEADER" in by_tag:
        hver, hpay = by_tag[b"HEADER"][0]
        hr = BinaryReader(hpay)
        n_tracks = (hr.read_u8() + 1) if hver >= 2 else 1
        if n_tracks < 1 or n_tracks > 64:
            raise FormatError(f"Invalid FamiTracker track count {n_tracks} (expected 1..64).")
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
        if hver >= 4 and hr.remaining >= n_tracks * 2:
            per_track_hl = [(hr.read_u8(), hr.read_u8()) for _ in range(n_tracks)]
    song.channel_ids = channel_ids

    # 5. SEQUENCES (including legacy SEQUENCES_N106 alias for N163)
    all_seqs: list[FTMSequence] = []
    for tag, chip in (
        (b"SEQUENCES", "2a03"),
        (b"SEQUENCES_VRC6", "vrc6"),
        (b"SEQUENCES_N163", "n163"),
        (b"SEQUENCES_N106", "n163"),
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
        if count > 64:
            raise FormatError(f"FamiTracker supports at most 64 instruments, got {count}.")
        for _ in range(count):
            idx = inr.read_u32le()
            if idx >= 64:
                raise FormatError(f"FamiTracker instrument index {idx} out of range 0..63.")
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
                            if smp > 0 or pitch != 0 or delta != -1:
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
                n_fds_seqs = 2 if ins_ver <= 2 else 3
                for stype in range(n_fds_seqs):
                    slen = inr.read_u8()
                    sloop = inr.read_i32le()
                    srel = inr.read_i32le()
                    sset = inr.read_u32le()
                    sdata = [inr.read_i8() for _ in range(slen)]
                    fds_seqs.append(
                        FTMSequence(index=idx, seq_type=stype, chip="fds", loop=sloop, release=srel, setting=sset, data=sdata)
                    )
                while len(fds_seqs) < 3:
                    fds_seqs.append(FTMSequence(index=idx, seq_type=len(fds_seqs), chip="fds"))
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
    song._had_dpcm_samples_block = b"DPCM SAMPLES" in by_tag
    if song._had_dpcm_samples_block:
        _, dpay = by_tag[b"DPCM SAMPLES"][0]
        dr = BinaryReader(dpay)
        scount = dr.read_u8()
        if scount > 64:
            raise FormatError(f"FamiTracker supports at most 64 DPCM samples, got {scount}.")
        for _ in range(scount):
            sidx = dr.read_u8()
            if sidx >= 64:
                raise FormatError(f"FamiTracker DPCM sample index {sidx} out of range 0..63.")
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
    default_tempo = 125 if song.machine == 1 else 150
    ch_names = [channel_name_for_id(cid) for cid in channel_ids]
    subsongs: list[FTMSubsong] = []
    if b"FRAMES" in by_tag:
        fver, fpay = by_tag[b"FRAMES"][0]
        fr = BinaryReader(fpay)
        if fver == 1:
            n_frames = fr.read_u32le()
            f_channels = fr.read_u32le()
            if f_channels < 1 or f_channels > 64:
                raise FormatError(f"Invalid FamiTracker v1 frame channel count {f_channels}.")
            if f_channels != n_channels:
                n_channels = f_channels
                channel_ids = list(range(n_channels))
                song.channel_ids = channel_ids
                ch_names = [channel_name_for_id(cid) for cid in channel_ids]
                fx_cols_per_track = [[1] * n_channels]
            if n_frames < 1 or n_frames > 256:
                raise FormatError(f"Invalid FamiTracker frame count {n_frames}.")
            v1_spd = old_speed
            if file_version == 0x0200 and v1_spd < 20:
                v1_spd += 1
            if v1_spd > 19:
                speed = 6
                tempo = min(255, v1_spd)
            else:
                speed = max(1, v1_spd)
                tempo = default_tempo
            rows_v1: list[list[int]] = [[fr.read_u8() for _ in range(n_channels)] for _ in range(n_frames)]
            om = OrderMatrix(n_channels, rows_v1, supports_transposes=False, max_track_idx=255)
            subsongs.append(
                FTMSubsong(
                    n_channels,
                    n_rows=64,
                    name=track_names[0] if track_names else "",
                    orders=om,
                    tracks=[{} for _ in range(n_channels)],
                    effect_columns=fx_cols_per_track[0],
                    channel_names=list(ch_names),
                    speed=speed,
                    tempo=tempo,
                    engine_hz=engine_hz,
                    highlight_a=min(255, hl_a),
                    highlight_b=min(255, hl_b),
                )
            )
        else:
            for t in range(n_tracks):
                n_frames = fr.read_u32le()
                raw_speed = fr.read_u32le()
                if fver >= 3:
                    speed = raw_speed
                    tempo = fr.read_u32le()
                else:
                    if raw_speed < 20:
                        speed = raw_speed
                        tempo = default_tempo
                    else:
                        speed = 6
                        tempo = raw_speed
                n_rows = fr.read_u32le()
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
                t_hl_a, t_hl_b = per_track_hl[t] if (per_track_hl is not None and t < len(per_track_hl)) else (min(255, hl_a), min(255, hl_b))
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
                        highlight_a=t_hl_a,
                        highlight_b=t_hl_b,
                    )
                )
    if not subsongs:
        subsongs = [FTMSubsong(n_channels, channel_names=list(ch_names), engine_hz=engine_hz)]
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
            wire_fx_cols = 1 if file_version == 0x0200 else (4 if pat_ver >= 6 else sub.effect_columns[ch])
            is_noise = ch < len(channel_ids) and channel_ids[ch] == 3
            cells: dict[int, Cell] = {}
            max_used_col = sub.effect_columns[ch]
            for _ in range(items):
                row = ptr_r.read_u8() if (file_version == 0x0200 or pat_ver >= 6) else ptr_r.read_u32le()
                nv = ptr_r.read_u8()
                ov = ptr_r.read_u8()
                iv = ptr_r.read_u8()
                vv = ptr_r.read_u8()
                fxs: list[Effect | None] = []
                for col_i in range(wire_fx_cols):
                    ef_id = ptr_r.read_u8()
                    if ef_id == 0:
                        if pat_ver < 6:
                            ptr_r.read_u8()
                        fxs.append(None)
                    else:
                        ef_param = ptr_r.read_u8()
                        if pat_ver < 3:
                            if ef_id == 7:  # Legacy portamento-off effect ID 7 -> 300
                                ef_id = 6
                                ef_param = 0
                            elif ef_id == 6 and ef_param < 0xFF:
                                ef_param += 1
                        if file_version == 0x0200 and ef_id == 1 and ef_param < 20:
                            ef_param += 1
                        if file_version >= 0x0450 and not is_dn_magic:
                            ef_id = _FTM_050B_TO_CANON_ID.get(ef_id, ef_id)
                        chan_id = channel_ids[ch] if ch < len(channel_ids) else ch
                        code = effect_id_to_code(ef_id, channel_id=chan_id)
                        fxs.append(Effect(code, ef_param))
                        if col_i + 1 > max_used_col:
                            max_used_col = col_i + 1
                if file_version == 0x0200:
                    vv = FTM_VOL_NONE if vv == 0 else ((vv - 1) & 0x0F)
                    if nv == 0:
                        iv = FTM_INST_NONE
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
            if max_used_col > sub.effect_columns[ch]:
                sub.effect_columns[ch] = min(4, max_used_col)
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

    expansion = _check_save_int(song.expansion, 0, 0x3F, "expansion")
    machine = _check_save_int(song.machine, 0, 1, "machine")
    engine_speed = _check_save_int(song.engine_speed, 0, 800, "engine_speed")
    vibrato_style = _check_save_int(song.vibrato_style, 0, 0xFFFFFFFF, "vibrato_style")
    speed_split_point = _check_save_int(song.speed_split_point, 0, 0xFFFFFFFF, "speed_split_point")
    n163_channels = _check_save_int(song.n163_channels, 0, 8, "n163_channels")
    if (expansion & EXP_N163) and n163_channels < 1:
        raise FormatError(f"FamiTracker EXP_N163 requires n163_channels in 1..8, got {n163_channels}.")
    global_semitone = _check_save_int(song.global_semitone, -128, 127, "global_semitone")
    global_cent = _check_save_int(song.global_cent, -128, 127, "global_cent")

    default_tempo = 125 if machine == 1 else 150
    subsongs: list[FTMSubsong] = [
        s if isinstance(s, FTMSubsong) else FTMSubsong(
            s.n_channels,
            n_rows=s.n_rows,
            name=s.name,
            orders=s.orders,
            tracks=s.tracks,
            effect_columns=s.effect_columns,
            speed=s.speeds[0] if s.speeds else 6,
            tempo=default_tempo,
            engine_hz=song.effective_engine_hz(),
            highlight_a=s.highlight_a,
            highlight_b=s.highlight_b,
        )
        for s in song.subsongs
    ]
    n_channels = subsongs[0].n_channels
    if not (1 <= n_channels <= 64):
        raise FormatError(f"FamiTracker channel count must be 1..64, got {n_channels}.")
    expected_ids = canonical_channel_ids(expansion, n163_channels if (expansion & EXP_N163) else 0)
    if n_channels != len(expected_ids):
        raise FormatError(
            f"FamiTracker expansion mask {expansion:#x} expects {len(expected_ids)} channels "
            f"({expected_ids}), but subsong has {n_channels} channels. "
            "Use song.set_expansion(...) to update expansion chips and channels cleanly."
        )
    if song.channel_ids and len(song.channel_ids) == n_channels:
        unexpected_ids = [cid for cid in song.channel_ids if cid not in expected_ids]
        if unexpected_ids:
            raise FormatError(
                f"FamiTracker channel_ids {song.channel_ids} contains channels {unexpected_ids} "
                f"incompatible with expansion mask {expansion:#x} (expected {expected_ids}). "
                "Use song.set_expansion(...) to update expansion chips and channels cleanly."
            )
    for sub in subsongs:
        if sub.n_channels != n_channels:
            raise FormatError(f"All FamiTracker subsongs must have {n_channels} channels, got {sub.n_channels}.")
        _check_save_int(sub.n_rows, 1, 256, "FamiTracker pattern length")
        _check_save_int(sub.n_orders, 1, 256, "FamiTracker frame count")
        _check_save_int(sub.speed, 0, 255, "subsong.speed")
        _check_save_int(sub.tempo, 0, 255, "subsong.tempo")
        if sub.use_groove and not song.grooves:
            raise FormatError("FamiTracker subsong has use_groove=True but song.grooves is empty.")
        for ch_idx, fc in enumerate(sub.effect_columns):
            _check_save_int(fc, 1, 4, f"FamiTracker effect_columns[{ch_idx}]")

    w = BinaryWriter()
    # Canonical 0x0440 modules always use the standard 18-byte "FamiTracker Module" header
    # opened by FamiTracker, 0CC-FamiTracker, and Dn-FamiTracker alike.
    w.write_bytes(FTM_MAGIC)
    w.write_u32le(CANONICAL_FTM_VERSION)

    # 1. PARAMS (v8 when vanilla FTM carries global tuning without linear_pitch, else v6)
    use_params_v8 = (
        song.variant == "ftm"
        and (global_semitone != 0 or global_cent != 0)
        and not song.linear_pitch
    )
    pw = BinaryWriter()
    pw.write_u8(expansion)
    pw.write_u32le(n_channels)
    pw.write_u32le(machine)
    if use_params_v8:
        if engine_speed > 0:
            pw.write_u32le(1)
            pw.write_u32le(max(1, round(1_000_000.0 / engine_speed)))
        else:
            pw.write_u32le(0)
            pw.write_u32le(0)
        pw.write_u32le(vibrato_style)
        if expansion & EXP_N163:
            pw.write_u32le(n163_channels)
        pw.write_u32le(speed_split_point)
        pw.write_i8(global_semitone)
        pw.write_i8(global_cent)
        _write_block(w, b"PARAMS", 8, pw.to_bytes())
    else:
        pw.write_u32le(engine_speed)
        pw.write_u32le(vibrato_style)
        pw.write_u32le(_check_save_int(subsongs[0].highlight_a, 0, 255, "highlight_a"))
        pw.write_u32le(_check_save_int(subsongs[0].highlight_b, 0, 255, "highlight_b"))
        if expansion & EXP_N163:
            pw.write_u32le(n163_channels)
        pw.write_u32le(speed_split_point)
        _write_block(w, b"PARAMS", 6, pw.to_bytes())

    # 2. INFO (v1)
    iw = BinaryWriter()
    try:
        iw.write_fixed_str(song.title, 32, pad=0, encoding="latin-1", what="Title")
        iw.write_fixed_str(song.author, 32, pad=0, encoding="latin-1", what="Author")
        iw.write_fixed_str(song.copyright, 32, pad=0, encoding="latin-1", what="Copyright")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc
    _write_block(w, b"INFO", 1, iw.to_bytes())

    # 3. HEADER (v3)
    hw = BinaryWriter()
    hw.write_u8(len(subsongs) - 1)
    try:
        for sub in subsongs:
            hw.write_cstr(sub.name, encoding="latin-1", what="Track name")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc
    default_ids = canonical_channel_ids(expansion, n163_channels)
    ch_ids: list[int] = list(song.channel_ids[:n_channels])
    used_ids = set(ch_ids)
    for cand in default_ids + list(range(256)):
        if len(ch_ids) >= n_channels:
            break
        if cand not in used_ids:
            ch_ids.append(cand)
            used_ids.add(cand)
    for ch in range(n_channels):
        hw.write_u8(_check_save_int(ch_ids[ch], 0, 255, f"channel_ids[{ch}]"))
        for sub in subsongs:
            hw.write_u8(sub.effect_columns[ch] - 1)
    if use_params_v8:
        for sub in subsongs:
            hw.write_u8(_check_save_int(sub.highlight_a, 0, 255, "highlight_a"))
            hw.write_u8(_check_save_int(sub.highlight_b, 0, 255, "highlight_b"))
        _write_block(w, b"HEADER", 4, hw.to_bytes())
    else:
        _write_block(w, b"HEADER", 3, hw.to_bytes())

    # 4. INSTRUMENTS (v6)
    if len(song.instruments) > 64:
        raise FormatError(f"FamiTracker supports at most 64 instruments, got {len(song.instruments)}.")
    ins_w = BinaryWriter()
    ins_w.write_u32le(len(song.instruments))
    for inst in song.instruments:
        _check_save_int(inst.index, 0, 63, "instrument.index")
        if inst.inst_type not in (INST_2A03, INST_VRC6, INST_VRC7, INST_FDS, INST_N163, INST_S5B):
            raise FormatError(f"Unsupported FamiTracker instrument type {inst.inst_type}.")
        ins_w.write_u32le(inst.index)
        ins_w.write_u8(inst.inst_type)
        if inst.inst_type in (INST_2A03, INST_VRC6, INST_S5B):
            ins_w.write_u32le(len(inst.sequences))
            for en, sidx in inst.sequences:
                ins_w.write_u8(1 if en else 0)
                ins_w.write_u8(_check_save_int(sidx, 0, 255, "instrument sequence index"))
            if inst.inst_type == INST_2A03:
                for note_i in range(96):
                    entry = inst.dpcm_keymap.get(note_i, (0, 0, -1))
                    if not isinstance(entry, (tuple, list)) or len(entry) != 3:
                        raise FormatError(
                            f"FamiTracker dpcm_keymap[{note_i}] must be a 3-tuple (sample, pitch, delta), got {entry!r}."
                        )
                    smp, pitch, delta = entry
                    ins_w.write_u8(_check_save_int(smp, 0, 255, "dpcm sample index"))
                    ins_w.write_u8(_check_save_int(pitch, 0, 255, "dpcm pitch"))
                    d_val = _check_save_int(delta, I32_MIN, I32_MAX, "dpcm delta")
                    ins_w.write_i8(max(-128, min(127, d_val)))
        elif inst.inst_type == INST_VRC7:
            ins_w.write_u32le(_check_save_int(inst.vrc7_patch, 0, 0xFFFFFFFF, "vrc7_patch"))
            if not isinstance(inst.vrc7_regs, (bytes, bytearray)):
                raise FormatError(f"Expected bytes for vrc7_regs, got {type(inst.vrc7_regs).__name__}.")
            ins_w.write_bytes((bytes(inst.vrc7_regs) + b"\x00" * 8)[:8])
        elif inst.inst_type == INST_FDS:
            for b in (inst.fds_wave + [0] * 64)[:64]:
                ins_w.write_u8(_check_save_int(b, 0, 255, "fds_wave byte"))
            for b in (inst.fds_mod_table + [0] * 32)[:32]:
                ins_w.write_u8(_check_save_int(b, 0, 255, "fds_mod_table byte"))
            ins_w.write_u32le(_check_save_int(inst.fds_mod_rate, 0, 0xFFFFFFFF, "fds_mod_rate"))
            ins_w.write_u32le(_check_save_int(inst.fds_mod_depth, 0, 0xFFFFFFFF, "fds_mod_depth"))
            ins_w.write_u32le(_check_save_int(inst.fds_mod_delay, 0, 0xFFFFFFFF, "fds_mod_delay"))
            seqs_fds = list(inst.fds_sequences)
            while len(seqs_fds) < 3:
                seqs_fds.append(FTMSequence(index=inst.index, seq_type=len(seqs_fds), chip="fds"))
            for seq in seqs_fds[:3]:
                if len(seq.data) > 252:
                    raise FormatError(f"FDS sequence length {len(seq.data)} exceeds maximum (252).")
                ins_w.write_u8(len(seq.data))
                ins_w.write_i32le(_check_save_int(seq.loop, I32_MIN, I32_MAX, "fds sequence loop"))
                ins_w.write_i32le(_check_save_int(seq.release, I32_MIN, I32_MAX, "fds sequence release"))
                ins_w.write_u32le(_check_save_int(seq.setting, 0, 0xFFFFFFFF, "fds sequence setting"))
                for v in seq.data:
                    v_i = _check_save_int(v, I32_MIN, I32_MAX, "fds sequence step")
                    ins_w.write_i8(max(-128, min(127, v_i)))
        elif inst.inst_type == INST_N163:
            _check_save_int(inst.n163_wave_size, 0, 256, "n163_wave_size")
            if len(inst.n163_waves) > 64:
                raise FormatError(
                    f"Invalid N163 wavetable dimensions (size={inst.n163_wave_size}, count={len(inst.n163_waves)})."
                )
            ins_w.write_u32le(len(inst.sequences))
            for en, sidx in inst.sequences:
                ins_w.write_u8(1 if en else 0)
                ins_w.write_u8(_check_save_int(sidx, 0, 255, "n163 sequence index"))
            ins_w.write_u32le(inst.n163_wave_size)
            ins_w.write_u32le(_check_save_int(inst.n163_wave_pos, 0, 0xFFFFFFFF, "n163_wave_pos"))
            ins_w.write_u32le(len(inst.n163_waves))
            for wave in inst.n163_waves:
                for b in (wave + [0] * inst.n163_wave_size)[: inst.n163_wave_size]:
                    ins_w.write_u8(_check_save_int(b, 0, 255, "n163 wave sample"))
        try:
            name_bytes = encode_text_once(inst.name, encoding="latin-1", what="Instrument name")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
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
            sw.write_u32le(_check_save_int(s.index, 0, 0xFFFFFFFF, "sequence.index"))
            sw.write_u32le(_check_save_int(s.seq_type, 0, 0xFFFFFFFF, "sequence.seq_type"))
            sw.write_u8(len(s.data))
            sw.write_i32le(_check_save_int(s.loop, I32_MIN, I32_MAX, "sequence.loop"))
            for v in s.data:
                v_i = _check_save_int(v, I32_MIN, I32_MAX, "sequence step")
                sw.write_i8(max(-128, min(127, v_i)))
        for s in seqs:
            sw.write_i32le(_check_save_int(s.release, I32_MIN, I32_MAX, "sequence.release"))
            sw.write_u32le(_check_save_int(s.setting, 0, 0xFFFFFFFF, "sequence.setting"))
        _write_block(w, tag, 6, sw.to_bytes())

    def _emit_seq_v1(tag: bytes, seqs: list[FTMSequence]) -> None:
        sw = BinaryWriter()
        sw.write_u32le(len(seqs))
        for s in seqs:
            sw.write_u32le(_check_save_int(s.index, 0, 0xFFFFFFFF, "sequence.index"))
            sw.write_u32le(_check_save_int(s.seq_type, 0, 0xFFFFFFFF, "sequence.seq_type"))
            sw.write_u8(len(s.data))
            sw.write_i32le(_check_save_int(s.loop, I32_MIN, I32_MAX, "sequence.loop"))
            sw.write_i32le(_check_save_int(s.release, I32_MIN, I32_MAX, "sequence.release"))
            sw.write_u32le(_check_save_int(s.setting, 0, 0xFFFFFFFF, "sequence.setting"))
            for v in s.data:
                v_i = _check_save_int(v, I32_MIN, I32_MAX, "sequence step")
                sw.write_i8(max(-128, min(127, v_i)))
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
                if track.n_rows > sub.n_rows:
                    raise FormatError(
                        f"FamiTracker track (subsong={t_idx}, ch={ch}, pattern={pat_idx}) has {track.n_rows} rows, "
                        f"exceeding subsong n_rows={sub.n_rows}."
                    )
                nonempty = list(track.iter_nonempty())
                if not nonempty:
                    continue
                pat_w.write_u32le(t_idx)
                pat_w.write_u32le(ch)
                pat_w.write_u32le(pat_idx)
                pat_w.write_u32le(len(nonempty))
                for row, cell in nonempty:
                    if row >= sub.n_rows:
                        raise FormatError(f"FamiTracker cell row {row} exceeds subsong n_rows={sub.n_rows}.")
                    pat_w.write_u32le(row)
                    nv, ov = _encode_ftm_note(cell.note)
                    pat_w.write_u8(nv & 0xFF)
                    pat_w.write_u8(ov & 0xFF)
                    if cell.instrument is None:
                        pat_w.write_u8(FTM_INST_NONE)
                    elif cell.instrument == FTM_INST_HOLD or (
                        isinstance(cell.instrument, int)
                        and not isinstance(cell.instrument, bool)
                        and 0 <= cell.instrument < FTM_INST_NONE
                    ):
                        pat_w.write_u8(cell.instrument)
                    else:
                        raise FormatError(f"Invalid FamiTracker instrument index {cell.instrument!r}.")
                    if cell.volume is None:
                        pat_w.write_u8(FTM_VOL_NONE)
                    else:
                        pat_w.write_u8(_check_save_int(cell.volume, 0, 15, "cell volume"))
                    if any(fx is not None for fx in cell.effects[fx_cols:]):
                        raise FormatError(
                            f"Cell at (subsong={t_idx}, ch={ch}, pat={pat_idx}, row={row}) has effects beyond "
                            f"channel effect_columns={fx_cols}."
                        )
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

    # 8. DPCM SAMPLES (v1) — emit when non-empty or when the loaded source file contained one
    if len(song.samples) > 64:
        raise FormatError(f"FamiTracker supports at most 64 DPCM samples, got {len(song.samples)}.")
    if song.samples or song._had_dpcm_samples_block:
        dw = BinaryWriter()
        dw.write_u8(len(song.samples))
        for dpcm_smp in song.samples:
            _check_save_int(dpcm_smp.index, 0, 63, "DPCM sample index")
            dw.write_u8(dpcm_smp.index)
            try:
                nbytes = encode_text_once(dpcm_smp.name, encoding="latin-1", what="DPCM sample name")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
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
        try:
            cw.write_cstr(song.comment, encoding="latin-1", what="Comment")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        _write_block(w, b"COMMENTS", 1, cw.to_bytes())

    if song.grooves:
        if len(song.grooves) > 32:
            raise FormatError(f"FamiTracker supports at most 32 grooves, got {len(song.grooves)}.")
        gw = BinaryWriter()
        gw.write_u8(len(song.grooves))
        for gidx in sorted(song.grooves):
            _check_save_int(gidx, 0, 31, "groove index")
            entries = song.grooves[gidx]
            if not (1 <= len(entries) <= 128):
                raise FormatError(f"FamiTracker groove length must be 1..128, got {len(entries)}.")
            gw.write_u8(gidx)
            gw.write_u8(len(entries))
            for e in entries:
                gw.write_u8(_check_save_int(e, 1, 255, "groove entry"))
        gw.write_u8(len(subsongs))
        for sub in subsongs:
            gw.write_u8(1 if sub.use_groove else 0)
        _write_block(w, b"GROOVES", 1, gw.to_bytes())

    if song.bookmarks:
        bw = BinaryWriter()
        bw.write_u32le(len(song.bookmarks))
        for bm in song.bookmarks:
            bw.write_u8(_check_save_int(bm.track, 0, 255, "bookmark.track"))
            bw.write_u8(_check_save_int(bm.frame, 0, 255, "bookmark.frame"))
            bw.write_u8(_check_save_int(bm.row, 0, 255, "bookmark.row"))
            bw.write_u32le(_check_save_int(bm.highlight1, 0, 0xFFFFFFFF, "bookmark.highlight1"))
            bw.write_u32le(_check_save_int(bm.highlight2, 0, 0xFFFFFFFF, "bookmark.highlight2"))
            bw.write_u8(1 if bm.persist else 0)
            try:
                bw.write_cstr(bm.name, encoding="latin-1", what="Bookmark name")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
        _write_block(w, b"BOOKMARKS", 1, bw.to_bytes())

    has_dn_unknown = any(tag in _DN_INDICATOR_BLOCKS for tag, _, _ in song.unknown_blocks)
    if song.variant == "dn":
        if song.linear_pitch:
            pew = BinaryWriter()
            pew.write_u32le(1)
            pew.write_i8(global_semitone)
            pew.write_i8(global_cent)
            _write_block(w, b"PARAMS_EXTRA", 2, pew.to_bytes())
        if global_semitone or global_cent or not has_dn_unknown:
            tw = BinaryWriter()
            tw.write_i8(global_semitone)
            tw.write_i8(global_cent)
            _write_block(w, b"TUNING", 1, tw.to_bytes())
    elif not use_params_v8 and (song.linear_pitch or global_semitone or global_cent):
        pew = BinaryWriter()
        pew.write_u32le(1 if song.linear_pitch else 0)
        pew.write_i8(global_semitone)
        pew.write_i8(global_cent)
        _write_block(w, b"PARAMS_EXTRA", 2, pew.to_bytes())

    for tag, bver, rb in song.unknown_blocks:
        if rb.can_passthrough and rb.payload is not None:
            _write_block(w, tag, bver, rb.payload)

    w.write_bytes(b"END")
    return w.to_bytes()
