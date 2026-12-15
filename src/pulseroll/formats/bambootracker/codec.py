"""Binary parser, two-stage probe, and canonical v1.6.1 serializer for BambooTracker (``.btm``)."""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from ..._binary import BinaryReader, BinaryWriter
from ..._validation import note_to_semitone, semitone_to_note, validate_bool, validate_format_int, validate_int
from ...effects import Effect
from ...errors import FormatError, TruncatedDataError, UnsupportedFormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Track
from .instruments import (
    BTM_FM3_EXPANDED_CHANNEL_NAMES,
    BTM_INST_ADPCM,
    BTM_INST_DRUMKIT,
    BTM_INST_FM,
    BTM_INST_SSG,
    BTM_LATEST_VERSION_BCD,
    BTM_MAGIC,
    BTM_MIXER_CUSTOM,
    BTM_MIXER_UNSPECIFIED,
    BTM_SONG_FM3_EXPANDED,
    BTM_SONG_STANDARD,
    BTM_STANDARD_CHANNEL_NAMES,
    DEFAULT_BTM_TICK_HZ,
    MAX_BTM_GROOVES,
    MAX_BTM_INSTRUMENTS,
    MAX_BTM_ORDERS,
    MAX_BTM_PATTERN_ROWS,
    MAX_BTM_PATTERNS,
    MAX_BTM_SONGS,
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
    BTMBookmark,
    BTMDrumkitEntry,
    BTMFMEnvelope,
    BTMFMLFO,
    BTMFMOperator,
    BTMInstrument,
    BTMKeySignature,
    BTMProperties,
    BTMRawSection,
    BTMSequence,
    BTMSequenceLoop,
    BTMSubsong,
    validate_mixer_level,
)

if TYPE_CHECKING:
    from .song import BambooTrackerSong

__all__ = [
    "format_bcd_version",
    "is_damaged_btm",
    "is_valid_btm",
    "load_btm_into",
    "probe_btm",
    "serialize_btm",
]

_KNOWN_SECTIONS: frozenset[bytes] = frozenset(
    {b"MODULE  ", b"INSTRMNT", b"INSTPROP", b"GROOVE  ", b"SONG    "}
)

_MAX_STR_BYTES = 1 * 1024 * 1024  # 1 MiB sanity cap per UTF-8 string
_MAX_SAMPLE_BYTES = 2 * 1024 * 1024  # 2 MiB cap (maximum 16-bit 32-byte ADPCM repeat_end span)

_SPECIAL_INT_TO_STR: dict[int, str] = {
    -1: "",
    -2: "off",
    -3: "^0",
    -4: "^1",
    -5: "^2",
    -6: "^3",
    -7: "cut",
}
_SPECIAL_STR_TO_INT: dict[str, int] = {v: k for k, v in _SPECIAL_INT_TO_STR.items()}


def format_bcd_version(bcd: int) -> str:
    """Format a BambooTracker 24-bit BCD version integer (e.g. ``0x010601`` -> ``'1.6.1'``)."""
    maj = ((bcd >> 20) & 0xF) * 10 + ((bcd >> 16) & 0xF)
    mn = ((bcd >> 12) & 0xF) * 10 + ((bcd >> 8) & 0xF)
    rev = ((bcd >> 4) & 0xF) * 10 + (bcd & 0xF)
    return f"{maj}.{mn}.{rev}"


def _is_valid_bcd(bcd: int) -> bool:
    if (bcd >> 24) != 0:
        return False
    for shift in (0, 4, 8, 12, 16, 20):
        if ((bcd >> shift) & 0xF) > 9:
            return False
    return True


def _read_utf8_len_str(r: BinaryReader, limit: int, *, label: str) -> str:
    if r.tell() + 4 > limit:
        raise TruncatedDataError(f"Truncated {label} length in BambooTracker module.")
    length = r.read_u32le()
    if length > _MAX_STR_BYTES or r.tell() + length > limit:
        raise TruncatedDataError(f"Truncated or oversized {label} ({length} bytes) in BambooTracker module.")
    raw = r.read_bytes(length)
    return raw.decode("utf-8", errors="replace")


def _decode_btm_note(val: int) -> str:
    if 0 <= val <= 95:
        return semitone_to_note(val)
    special = _SPECIAL_INT_TO_STR.get(val)
    if special is not None:
        return special
    raise FormatError(f"Invalid BambooTracker note byte {val}.")


def _encode_btm_note(note: object) -> int:
    if not isinstance(note, str):
        raise FormatError(f"Expected str for BambooTracker note, got {type(note).__name__}.")
    if note in _SPECIAL_STR_TO_INT:
        return _SPECIAL_STR_TO_INT[note]
    try:
        semi = note_to_semitone(note)
    except ValueError as exc:
        raise FormatError(str(exc)) from exc
    if not (0 <= semi <= 95):
        raise FormatError(f"BambooTracker note {note!r} is outside allowed range C-0..B-7.")
    return semi


def _parse_header_and_sections(data: bytes) -> tuple[int, int, list[tuple[bytes, int, int]]]:
    """Validate 24-byte header and enumerate ``(tag, payload_start, section_end)`` spans."""
    if len(data) < 24:
        raise TruncatedDataError(f"Truncated BambooTracker header ({len(data)} bytes; minimum 24).")
    if data[:16] != BTM_MAGIC:
        raise FormatError("Missing 'BambooTrackerMod' magic header.")
    eof_ofs, version = struct.unpack_from("<II", data, 16)
    if not _is_valid_bcd(version):
        raise FormatError(f"Invalid BambooTracker BCD version 0x{version:08X}.")
    if version > BTM_LATEST_VERSION_BCD:
        raise UnsupportedFormatError(
            f"Unsupported BambooTracker module version {format_bcd_version(version)} "
            f"(maximum supported is {format_bcd_version(BTM_LATEST_VERSION_BCD)})."
        )
    eof = 16 + eof_ofs
    if eof < 24 or eof > len(data):
        raise TruncatedDataError(
            f"BambooTracker EOF offset ({eof}) is outside buffer size ({len(data)})."
        )

    sections: list[tuple[bytes, int, int]] = []
    pos = 24
    while pos < eof:
        if pos + 12 > eof:
            raise TruncatedDataError(f"Truncated BambooTracker section header at offset {pos}.")
        tag = data[pos : pos + 8]
        sec_ofs = struct.unpack_from("<I", data, pos + 8)[0]
        if sec_ofs < 4:
            raise FormatError(f"Invalid BambooTracker section offset {sec_ofs} for {tag!r}.")
        sec_end = pos + 8 + sec_ofs
        if sec_end > eof:
            raise TruncatedDataError(
                f"BambooTracker section {tag!r} extends past EOF ({sec_end} > {eof})."
            )
        sections.append((tag, pos + 12, sec_end))
        pos = sec_end
    return version, eof, sections


def is_valid_btm(data: bytes) -> bool:
    """Stage 1 format detector for BambooTracker (``.btm``) modules."""
    if len(data) < 24 or data[:16] != BTM_MAGIC:
        return False
    try:
        _, _, sections = _parse_header_and_sections(data)
    except (FormatError, UnsupportedFormatError):
        return False
    tags = {tag for tag, _, _ in sections}
    return b"MODULE  " in tags and b"SONG    " in tags


def is_damaged_btm(data: bytes) -> bool:
    """Stage 2 format detector recognizing damaged or future-version ``.btm`` files."""
    return data.startswith(BTM_MAGIC)


def probe_btm(path: str, data: bytes) -> ProbeResult:
    """Lightweight structural probe for BambooTracker (``.btm``) modules."""
    try:
        version, _, sections = _parse_header_and_sections(data)
    except UnsupportedFormatError as exc:
        ver_str = ""
        if len(data) >= 24:
            ver_raw = struct.unpack_from("<I", data, 20)[0]
            if _is_valid_bcd(ver_raw):
                ver_str = format_bcd_version(ver_raw)
        return ProbeResult(
            path=path,
            detected_format="btm",
            supported=False,
            loader=None,
            warnings=(),
            errors=(str(exc),),
            metadata={"version": ver_str} if ver_str else {},
        )
    except FormatError as exc:
        return ProbeResult(
            path=path,
            detected_format="btm",
            supported=False,
            loader=None,
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )

    tags = {tag for tag, _, _ in sections}
    if b"MODULE  " not in tags or b"SONG    " not in tags:
        return ProbeResult(
            path=path,
            detected_format="btm",
            supported=False,
            loader=None,
            warnings=(),
            errors=("Missing required MODULE or SONG section in BambooTracker module.",),
            metadata={"version": format_bcd_version(version)},
        )

    meta: dict[str, object] = {"version": format_bcd_version(version), "version_bcd": version}
    grooves_count = 1
    seen_groove_section = False
    seen_song_section = False
    subsong_groove_refs: list[tuple[bool, int]] = []
    try:
        for tag, start, end in sections:
            r = BinaryReader(data)
            r.seek(start)
            if tag == b"MODULE  ":
                meta["title"] = _read_utf8_len_str(r, end, label="title")
                meta["author"] = _read_utf8_len_str(r, end, label="author")
                meta["copyright"] = _read_utf8_len_str(r, end, label="copyright")
                _read_utf8_len_str(r, end, label="comment")
                if r.tell() + 8 > end:
                    raise TruncatedDataError("Truncated MODULE section timing/highlight fields.")
                tfreq = r.read_u32le()
                if not (1 <= tfreq <= 10000):
                    raise FormatError(f"Invalid BambooTracker tick frequency {tfreq}.")
                meta["tick_frequency"] = tfreq
                r.skip(4)  # highlight_a
                if version >= 0x010003:
                    if r.tell() + 4 > end:
                        raise TruncatedDataError("Truncated MODULE section highlight_b.")
                    r.skip(4)
                if version >= 0x010300:
                    if r.tell() + 1 > end:
                        raise TruncatedDataError("Truncated MODULE section mixer_type.")
                    mix_t = r.read_u8()
                    if mix_t > 5:
                        raise FormatError(f"Invalid BambooTracker mixer_type {mix_t}.")
                    if mix_t == BTM_MIXER_CUSTOM and r.tell() + 2 > end:
                        raise TruncatedDataError("Truncated MODULE section custom mixer levels.")
            elif tag == b"INSTRMNT":
                if r.tell() + 1 > end:
                    raise TruncatedDataError("Truncated INSTRMNT section count.")
                inst_cnt = r.read_u8()
                if inst_cnt > MAX_BTM_INSTRUMENTS:
                    raise FormatError(f"BambooTracker instrument count {inst_cnt} exceeds {MAX_BTM_INSTRUMENTS}.")
                meta["n_instruments"] = inst_cnt
                for _ in range(inst_cnt):
                    if r.tell() + 5 > end:
                        raise TruncatedDataError("Truncated instrument header in INSTRMNT section.")
                    idx = r.read_u8()
                    if idx >= MAX_BTM_INSTRUMENTS:
                        raise FormatError(f"BambooTracker instrument index {idx} exceeds 127.")
                    i_ofs_pos = r.tell()
                    i_ofs = r.read_u32le()
                    i_end = i_ofs_pos + i_ofs
                    if i_ofs < 4 or i_end > end:
                        raise TruncatedDataError(f"Instrument {idx} offset out of bounds.")
                    _read_utf8_len_str(r, i_end, label=f"instrument {idx} name")
                    if r.tell() + 1 > i_end:
                        raise TruncatedDataError(f"Truncated instrument {idx} type.")
                    inst_type = r.read_u8()
                    if inst_type == BTM_INST_FM:
                        min_fm = 43 + (8 if version >= 0x010100 else 0) + (1 if version >= 0x010600 else 0)
                        if r.tell() + min_fm > i_end:
                            raise TruncatedDataError(f"Truncated FM instrument {idx} body.")
                        if r.read_u8() >= 128:
                            raise FormatError(f"Invalid FM envelope index in instrument {idx}.")
                    elif inst_type == BTM_INST_SSG:
                        if r.tell() + 5 > i_end:
                            raise TruncatedDataError(f"Truncated SSG instrument {idx} body.")
                    elif inst_type == BTM_INST_ADPCM:
                        min_adp = 4 + (1 if version >= 0x010600 else 0)
                        if r.tell() + min_adp > i_end:
                            raise TruncatedDataError(f"Truncated ADPCM instrument {idx} body.")
                        if r.read_u8() >= 128:
                            raise FormatError(f"Invalid ADPCM sample index in instrument {idx}.")
                    elif inst_type == BTM_INST_DRUMKIT:
                        if r.tell() + 1 > i_end:
                            raise TruncatedDataError(f"Truncated Drumkit instrument {idx} key count.")
                        k_cnt = r.read_u8()
                        if k_cnt > 96:
                            raise FormatError(f"Drumkit instrument {idx} key count {k_cnt} exceeds 96.")
                        per_key = 4 if version >= 0x010600 else 3
                        if r.tell() + k_cnt * per_key > i_end:
                            raise TruncatedDataError(f"Truncated Drumkit instrument {idx} key entries.")
                        for _ in range(k_cnt):
                            key = r.read_u8()
                            s_idx = r.read_u8()
                            r.skip(1)  # pitch
                            pan = r.read_u8() if version >= 0x010600 else 3
                            if key > 95 or s_idx >= 128 or pan > 3:
                                raise FormatError(f"Invalid drumkit entry (key={key}, sample={s_idx}, pan={pan}).")
                    else:
                        raise FormatError(f"Unknown BambooTracker instrument type 0x{inst_type:02X}.")
                    r.seek(i_end)
            elif tag == b"INSTPROP":
                while r.tell() < end:
                    if r.tell() + 2 > end:
                        raise TruncatedDataError("Truncated INSTPROP subsection header.")
                    prop_id = r.read_u8()
                    cnt = r.read_u8()
                    if prop_id == PROP_FM_ENVELOPE:
                        for _ in range(cnt):
                            if r.tell() + 2 > end:
                                raise TruncatedDataError("Truncated FM envelope header in INSTPROP.")
                            idx = r.read_u8()
                            ofs_pos = r.tell()
                            ofs = r.read_u8()
                            e_end = ofs_pos + ofs
                            if idx >= 128 or ofs < 26 or e_end > end:
                                raise FormatError(f"Invalid FM envelope block (idx={idx}, ofs={ofs}).")
                            r.seek(e_end)
                    elif prop_id == PROP_FM_LFO:
                        for _ in range(cnt):
                            if r.tell() + 2 > end:
                                raise TruncatedDataError("Truncated FM LFO header in INSTPROP.")
                            idx = r.read_u8()
                            ofs_pos = r.tell()
                            ofs = r.read_u8()
                            e_end = ofs_pos + ofs
                            if idx >= 128 or ofs < 4 or e_end > end:
                                raise FormatError(f"Invalid FM LFO block (idx={idx}, ofs={ofs}).")
                            r.seek(e_end)
                    elif prop_id == PROP_ADPCM_SAMPLE:
                        for _ in range(cnt):
                            if r.tell() + 5 > end:
                                raise TruncatedDataError("Truncated ADPCM sample header in INSTPROP.")
                            idx = r.read_u8()
                            ofs_pos = r.tell()
                            ofs = r.read_u32le()
                            e_end = ofs_pos + ofs
                            if idx >= 128 or ofs < 12 or e_end > end:
                                raise FormatError(f"Invalid ADPCM sample block (idx={idx}, ofs={ofs}).")
                            root_key = r.read_u8()
                            if root_key > 95:
                                raise FormatError(f"Invalid ADPCM root_key {root_key} (expected 0..95).")
                            r.skip(3)  # root_delta_n + repeat
                            smp_len = r.read_u32le()
                            if smp_len > _MAX_SAMPLE_BYTES or r.tell() + smp_len > e_end:
                                raise TruncatedDataError(f"Truncated or oversized ADPCM sample {idx} ({smp_len} bytes).")
                            r.skip(smp_len)
                            if version >= 0x010601 and r.tell() + 4 > e_end:
                                raise TruncatedDataError(f"Truncated ADPCM sample {idx} repeat range.")
                            r.seek(e_end)
                    elif (
                        (PROP_FM_OPSEQ_START <= prop_id <= PROP_FM_PAN)
                        or (PROP_SSG_WAVEFORM <= prop_id <= PROP_SSG_PITCH)
                        or (PROP_ADPCM_ENVELOPE <= prop_id <= PROP_ADPCM_PAN)
                    ):
                        for _ in range(cnt):
                            if r.tell() + 3 > end:
                                raise TruncatedDataError(f"Truncated INSTPROP 0x{prop_id:02X} header.")
                            idx = r.read_u8()
                            if idx >= 128:
                                raise FormatError(f"Invalid INSTPROP 0x{prop_id:02X} index {idx}.")
                            ofs_pos = r.tell()
                            ofs = r.read_u16le()
                            e_end = ofs_pos + ofs
                            if ofs < 2 or e_end > end:
                                raise TruncatedDataError(f"INSTPROP 0x{prop_id:02X}[{idx}] offset out of bounds.")
                            _read_sequence_entry(r, prop_id=prop_id, version=version, entry_end=e_end)
                            r.seek(e_end)
                    else:
                        raise FormatError(f"Unknown INSTPROP property ID 0x{prop_id:02X}.")
            elif tag == b"GROOVE  ":
                if seen_groove_section:
                    raise FormatError("Duplicate GROOVE section in BambooTracker module.")
                seen_groove_section = True
                if r.tell() + 1 > end:
                    raise TruncatedDataError("Truncated GROOVE section count.")
                grv_cnt = r.read_u8() + 1
                max_g = -1
                for _ in range(grv_cnt):
                    if r.tell() + 2 > end:
                        raise TruncatedDataError("Truncated groove header in GROOVE section.")
                    g_idx = r.read_u8()
                    seq_len = r.read_u8()
                    if r.tell() + seq_len > end:
                        raise TruncatedDataError(f"Truncated groove {g_idx} sequence.")
                    r.skip(seq_len)
                    if g_idx > max_g:
                        max_g = g_idx
                if max_g >= 0:
                    grooves_count = max_g + 1
            elif tag == b"SONG    ":
                if seen_song_section:
                    raise FormatError("Duplicate SONG section in BambooTracker module.")
                seen_song_section = True
                if r.tell() + 1 > end:
                    raise TruncatedDataError("Truncated SONG section count.")
                n_songs = r.read_u8()
                if n_songs < 1:
                    raise FormatError("BambooTracker SONG section must contain at least 1 subsong.")
                if n_songs > MAX_BTM_SONGS:
                    raise FormatError(f"BambooTracker subsong count {n_songs} exceeds maximum ({MAX_BTM_SONGS}).")
                meta["n_subsongs"] = n_songs
                for s_i in range(n_songs):
                    if r.tell() + 5 > end:
                        raise TruncatedDataError("Truncated subsong header in SONG section.")
                    r.skip(1)  # song idx
                    s_ofs_pos = r.tell()
                    s_ofs = r.read_u32le()
                    s_end = s_ofs_pos + s_ofs
                    if s_ofs < 4 or s_end > end:
                        raise TruncatedDataError("Subsong block offset out of bounds.")
                    _read_utf8_len_str(r, s_end, label="subsong title")
                    if r.tell() + 11 > s_end:
                        raise TruncatedDataError("Truncated subsong header fields.")
                    tempo_val = r.read_u32le()
                    if not (1 <= tempo_val <= 65535):
                        raise FormatError(f"Invalid BambooTracker tempo {tempo_val}.")
                    grv_byte = r.read_u8()
                    subsong_groove_refs.append((bool(grv_byte & 0x80), grv_byte & 0x7F))
                    speed_val = r.read_u32le()
                    if not (1 <= speed_val <= 65535):
                        raise FormatError(f"Invalid BambooTracker speed {speed_val}.")
                    r.skip(1)  # pattern size
                    stype = r.read_u8()
                    if stype == BTM_SONG_STANDARD:
                        n_ch = 16
                        if s_i == 0:
                            meta["n_channels"] = 16
                            meta["song_type"] = "standard"
                    elif stype == BTM_SONG_FM3_EXPANDED:
                        n_ch = 19
                        if s_i == 0:
                            meta["n_channels"] = 19
                            meta["song_type"] = "fm3_expanded"
                    else:
                        raise FormatError(f"Unknown BambooTracker song type 0x{stype:02X}.")
                    if version >= 0x010600:
                        if r.tell() + 1 > s_end:
                            raise TruncatedDataError("Truncated invisible track count.")
                        invis_cnt = r.read_u8()
                        if r.tell() + invis_cnt > s_end:
                            raise TruncatedDataError("Truncated invisible track list.")
                        r.skip(invis_cnt)
                    if version >= 0x010401:
                        if r.tell() + 1 > s_end:
                            raise TruncatedDataError("Truncated bookmark count.")
                        bm_cnt = r.read_u8()
                        for _ in range(bm_cnt):
                            _read_utf8_len_str(r, s_end, label="bookmark name")
                            if r.tell() + 2 > s_end:
                                raise TruncatedDataError("Truncated bookmark position.")
                            r.skip(2)
                    if version >= 0x010600:
                        if r.tell() + 1 > s_end:
                            raise TruncatedDataError("Truncated key signature count.")
                        ks_cnt = r.read_u8()
                        if r.tell() + ks_cnt * 3 > s_end:
                            raise TruncatedDataError("Truncated key signatures.")
                        r.skip(ks_cnt * 3)
                    has_track = False
                    while r.tell() < s_end:
                        if r.tell() + 5 > s_end:
                            raise TruncatedDataError("Truncated track header in SONG section.")
                        trk_idx = r.read_u8()
                        if trk_idx >= n_ch:
                            raise FormatError(f"BambooTracker track index {trk_idx} >= n_channels ({n_ch}).")
                        t_ofs_pos = r.tell()
                        t_ofs = r.read_u32le()
                        t_end = t_ofs_pos + t_ofs
                        if t_ofs < 4 or t_end > s_end:
                            raise TruncatedDataError(f"Track {trk_idx} offset out of bounds.")
                        if r.tell() + 1 > t_end:
                            raise TruncatedDataError(f"Truncated order length in track {trk_idx}.")
                        odr_len = r.read_u8() + 1
                        if r.tell() + odr_len > t_end:
                            raise TruncatedDataError(f"Truncated order list in track {trk_idx}.")
                        r.skip(odr_len)
                        if version >= 0x010201:
                            if r.tell() + 1 > t_end:
                                raise TruncatedDataError(f"Truncated effect display width in track {trk_idx}.")
                            fx_w = r.read_u8()
                            if fx_w > 3:
                                raise FormatError(
                                    f"Invalid BambooTracker effect column width {fx_w} in track {trk_idx}."
                                )
                        while r.tell() < t_end:
                            if r.tell() + 5 > t_end:
                                raise TruncatedDataError(f"Truncated pattern header in track {trk_idx}.")
                            r.skip(1)  # pat_idx
                            p_ofs_pos = r.tell()
                            p_ofs = r.read_u32le()
                            p_end = p_ofs_pos + p_ofs
                            if p_ofs < 4 or p_end > t_end:
                                raise TruncatedDataError(f"Pattern offset out of bounds in track {trk_idx}.")
                            r.seek(p_end)
                        has_track = True
                        r.seek(t_end)
                    if not has_track:
                        raise FormatError("BambooTracker subsong contains no track definitions.")
                    r.seek(s_end)

        for use_tempo, g_idx in subsong_groove_refs:
            if not use_tempo and g_idx >= grooves_count:
                raise FormatError(
                    f"BambooTracker subsong references groove index {g_idx}, "
                    f"but only {grooves_count} groove(s) are defined."
                )
    except FormatError as exc:
        return ProbeResult(
            path=path,
            detected_format="btm",
            supported=False,
            loader=None,
            warnings=(),
            errors=(str(exc),),
            metadata=meta,
        )

    return ProbeResult(
        path=path,
        detected_format="btm",
        supported=True,
        loader="BambooTrackerSong",
        warnings=(),
        errors=(),
        metadata=meta,
    )


def _read_sequence_entry(
    r: BinaryReader,
    *,
    prop_id: int,
    version: int,
    entry_end: int,
) -> BTMSequence:
    def _need(n: int) -> None:
        if r.tell() + n > entry_end:
            raise TruncatedDataError(f"Truncated INSTPROP 0x{prop_id:02X} sequence entry.")

    _need(2)
    seq_len = r.read_u16le()
    data: list[int] = []
    subdata: list[int] | None = None

    if prop_id == PROP_SSG_WAVEFORM:
        subdata = []
        for _ in range(seq_len):
            _need(2)
            val = r.read_u16le()
            if version < 0x010200:
                if val == 3:
                    val = 4  # triangle waveform
                elif val == 4:
                    val = 5  # sawtooth waveform
            if version >= 0x010200:
                _need(4)
                sub = r.read_i32le()
            else:
                _need(2)
                raw_sub = r.read_u16le()
                if val in (4, 5, 6):  # triangle, sawtooth, and inverse-sawtooth waveforms
                    if raw_sub < 3072:
                        freq = 440.0 * (2.0 ** ((raw_sub / 32.0 - 57.0) / 12.0))
                        sub = round(62400.0 / freq)
                    else:
                        sub = -1
                else:
                    sub = -1
            data.append(val)
            subdata.append(sub)
    elif prop_id == PROP_SSG_ENVELOPE:
        subdata = []
        for _ in range(seq_len):
            _need(2)
            val = r.read_u16le()
            if version >= 0x010200:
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
            if version < 0x010202:
                _need(2)
                r.skip(2)
    elif prop_id in (PROP_FM_ARPEGGIO, PROP_FM_PITCH, PROP_SSG_ARPEGGIO, PROP_SSG_PITCH):
        for _ in range(seq_len):
            _need(2)
            data.append(r.read_u16le())
            if version < 0x010200:
                _need(2)
                r.skip(2)
    elif prop_id == PROP_SSG_TONE_NOISE:
        for _ in range(seq_len):
            _need(2)
            raw_val = r.read_u16le()
            val = raw_val
            if version < 0x010301 and val > 0:
                tmp = val - 1
                val = (tmp // 32) * 32 + (31 - (tmp % 32)) + 1
                if val > 0xFFFF:
                    raise FormatError(
                        f"Invalid legacy BambooTracker SSG tone-noise value {raw_val} in INSTPROP."
                    )
            if version < 0x010200:
                _need(2)
                r.skip(2)
            data.append(val)
    elif prop_id == PROP_ADPCM_ENVELOPE:
        for _ in range(seq_len):
            _need(2)
            data.append(r.read_u16le())
            if version < 0x010600:
                _need(4)
                r.skip(4)
    elif prop_id in (PROP_FM_PAN, PROP_ADPCM_PAN):
        if seq_len == 0:
            raise FormatError(f"Pan sequence (INSTPROP 0x{prop_id:02X}) cannot have length 0.")
        for _ in range(seq_len):
            _need(2)
            val = r.read_u16le()
            if val > 3:
                raise FormatError(f"Invalid pan value {val} in INSTPROP 0x{prop_id:02X} (expected 0..3).")
            data.append(val)
    else:  # PROP_ADPCM_ARPEGGIO, PROP_ADPCM_PITCH
        for _ in range(seq_len):
            _need(2)
            data.append(r.read_u16le())

    _need(2)
    loop_cnt = r.read_u16le()
    loops: list[BTMSequenceLoop] = []
    for _ in range(loop_cnt):
        _need(5)
        begin = r.read_u16le()
        end = r.read_u16le()
        times = r.read_u8()
        loops.append(BTMSequenceLoop(begin=begin, end=end, times=times))

    _need(1)
    rel_type = r.read_u8()
    rel_pos = 0
    if rel_type == 0:
        rel_pos = 0
    elif rel_type in (1, 2, 3):
        if rel_type in (2, 3) and prop_id not in (PROP_SSG_ENVELOPE, PROP_ADPCM_ENVELOPE):
            raise FormatError(f"Unsupported release type {rel_type} for INSTPROP 0x{prop_id:02X}.")
        _need(2)
        pos_val = r.read_u16le()
        if pos_val < seq_len:
            rel_pos = pos_val
        else:
            rel_type = 0
            rel_pos = 0
    else:
        raise FormatError(f"Invalid release type {rel_type} in INSTPROP 0x{prop_id:02X}.")

    seq_type = 0
    has_seq_type = prop_id not in (PROP_FM_PAN, PROP_ADPCM_PAN) and (
        version >= 0x010001 or prop_id in (PROP_ADPCM_ENVELOPE, PROP_ADPCM_ARPEGGIO, PROP_ADPCM_PITCH)
    )
    if has_seq_type:
        _need(1)
        raw_st = r.read_u8()
        if prop_id in (PROP_FM_ARPEGGIO, PROP_SSG_ARPEGGIO, PROP_ADPCM_ARPEGGIO):
            if raw_st in (0, 1, 2):
                seq_type = raw_st
                if seq_type == 1 and version < 0x010601 and data:
                    if not any(lp.times == 0 for lp in loops):
                        end_idx = len(data)
                        data.append(data[-1])
                        loops.append(BTMSequenceLoop(begin=end_idx, end=end_idx, times=0))
            elif version < 0x010302:
                seq_type = 0
            else:
                raise FormatError(f"Invalid arpeggio sequence type {raw_st} in INSTPROP 0x{prop_id:02X}.")
        elif prop_id in (PROP_FM_PITCH, PROP_SSG_PITCH, PROP_ADPCM_PITCH):
            if raw_st in (0, 2):
                seq_type = raw_st
            elif version < 0x010302:
                seq_type = 0
            else:
                raise FormatError(f"Invalid pitch sequence type {raw_st} in INSTPROP 0x{prop_id:02X}.")
        else:
            seq_type = 0

    return BTMSequence(
        prop_id=prop_id,
        index=0,
        data=data,
        subdata=subdata,
        loops=loops,
        release_type=rel_type,
        release_pos=rel_pos,
        seq_type=seq_type,
    )


def load_btm_into(song: BambooTrackerSong, data: bytes) -> None:
    """Decode a BambooTracker (``.btm``) binary payload into ``song``."""
    version, _, sections = _parse_header_and_sections(data)
    tags = {tag for tag, _, _ in sections}
    if b"MODULE  " not in tags or b"SONG    " not in tags:
        raise FormatError("BambooTracker module is missing required MODULE or SONG section.")

    title = ""
    author = ""
    copyright_text = ""
    comment = ""
    tick_frequency = DEFAULT_BTM_TICK_HZ
    highlight_a = 4
    highlight_b = 16
    mixer_type = BTM_MIXER_UNSPECIFIED
    custom_fm_level = 0.0
    custom_ssg_level = 0.0

    instruments_map: dict[int, BTMInstrument] = {}
    properties = BTMProperties()
    samples_map: dict[int, BTMADPCMSample] = {}
    grooves: list[list[int]] = [[6, 6]]
    seen_groove_section = False
    subsongs: list[BTMSubsong] = []
    extra_sections: list[BTMRawSection] = []

    r = BinaryReader(data)

    for tag, sec_start, sec_end in sections:
        r.seek(sec_start)
        if tag == b"MODULE  ":
            title = _read_utf8_len_str(r, sec_end, label="title")
            author = _read_utf8_len_str(r, sec_end, label="author")
            copyright_text = _read_utf8_len_str(r, sec_end, label="copyright")
            comment = _read_utf8_len_str(r, sec_end, label="comment")
            if r.tell() + 8 > sec_end:
                raise TruncatedDataError("Truncated MODULE section timing/highlight fields.")
            tick_frequency = r.read_u32le()
            if not (1 <= tick_frequency <= 10000):
                raise FormatError(f"Invalid BambooTracker tick frequency {tick_frequency}.")
            highlight_a = r.read_u32le()
            if version >= 0x010003:
                if r.tell() + 4 > sec_end:
                    raise TruncatedDataError("Truncated MODULE section highlight_b.")
                highlight_b = r.read_u32le()
            else:
                highlight_b = min(0xFFFFFFFF, highlight_a * 4)
            if version >= 0x010300:
                if r.tell() + 1 > sec_end:
                    raise TruncatedDataError("Truncated MODULE section mixer_type.")
                mixer_type = r.read_u8()
                if mixer_type > 5:
                    raise FormatError(f"Invalid BambooTracker mixer_type {mixer_type}.")
                if mixer_type == BTM_MIXER_CUSTOM:
                    if r.tell() + 2 > sec_end:
                        raise TruncatedDataError("Truncated MODULE section custom mixer levels.")
                    custom_fm_level = r.read_i8() / 10.0
                    custom_ssg_level = r.read_i8() / 10.0
            else:
                mixer_type = BTM_MIXER_UNSPECIFIED

        elif tag == b"INSTRMNT":
            if r.tell() + 1 > sec_end:
                raise TruncatedDataError("Truncated INSTRMNT section count.")
            inst_cnt = r.read_u8()
            if inst_cnt > MAX_BTM_INSTRUMENTS:
                raise FormatError(f"BambooTracker instrument count {inst_cnt} exceeds {MAX_BTM_INSTRUMENTS}.")
            for _ in range(inst_cnt):
                if r.tell() + 5 > sec_end:
                    raise TruncatedDataError("Truncated instrument header in INSTRMNT section.")
                idx = r.read_u8()
                if idx >= MAX_BTM_INSTRUMENTS:
                    raise FormatError(f"BambooTracker instrument index {idx} exceeds 127.")
                i_ofs_pos = r.tell()
                i_ofs = r.read_u32le()
                i_end = i_ofs_pos + i_ofs
                if i_ofs < 4 or i_end > sec_end:
                    raise TruncatedDataError(f"Instrument {idx} offset out of bounds.")
                inst_name = _read_utf8_len_str(r, i_end, label=f"instrument {idx} name")
                if r.tell() + 1 > i_end:
                    raise TruncatedDataError(f"Truncated instrument {idx} type.")
                inst_type = r.read_u8()

                if inst_type == BTM_INST_FM:
                    min_fm = 43 + (8 if version >= 0x010100 else 0) + (1 if version >= 0x010600 else 0)
                    if r.tell() + min_fm > i_end:
                        raise TruncatedDataError(f"Truncated FM instrument {idx} body.")
                    env_idx = r.read_u8()
                    if env_idx >= 128:
                        raise FormatError(f"Invalid FM envelope index {env_idx}.")
                    tmp = r.read_u8()
                    lfo_en = (tmp & 0x80) == 0
                    lfo_idx = tmp & 0x7F
                    opseq_en: list[bool] = []
                    opseq_idx: list[int] = []
                    for _ in range(38):
                        b = r.read_u8()
                        opseq_en.append((b & 0x80) == 0)
                        opseq_idx.append(b & 0x7F)
                    b_arp = r.read_u8()
                    b_pt = r.read_u8()
                    b_rst = r.read_u8()
                    arp_en = [(b_arp & 0x80) == 0, False, False, False, False]
                    arp_idx = [b_arp & 0x7F, 0, 0, 0, 0]
                    pt_en = [(b_pt & 0x80) == 0, False, False, False, False]
                    pt_idx = [b_pt & 0x7F, 0, 0, 0, 0]
                    env_rst = [bool(b_rst & (1 << bit)) for bit in range(5)]
                    if version >= 0x010100:
                        for op_i in range(4):
                            b = r.read_u8()
                            arp_en[op_i + 1] = (b & 0x80) == 0
                            arp_idx[op_i + 1] = b & 0x7F
                        for op_i in range(4):
                            b = r.read_u8()
                            pt_en[op_i + 1] = (b & 0x80) == 0
                            pt_idx[op_i + 1] = b & 0x7F
                    pan_en = False
                    pan_idx = 0
                    if version >= 0x010600:
                        b = r.read_u8()
                        pan_en = (b & 0x80) == 0
                        pan_idx = b & 0x7F
                    instruments_map[idx] = BTMInstrument(
                        index=idx,
                        name=inst_name,
                        inst_type=BTM_INST_FM,
                        env_idx=env_idx,
                        lfo_enabled=lfo_en,
                        lfo_idx=lfo_idx,
                        opseq_enabled=opseq_en,
                        opseq_idx=opseq_idx,
                        arp_enabled=arp_en,
                        arp_idx=arp_idx,
                        pitch_enabled=pt_en,
                        pitch_idx=pt_idx,
                        env_reset=env_rst,
                        pan_enabled=pan_en,
                        pan_idx=pan_idx,
                    )
                elif inst_type == BTM_INST_SSG:
                    if r.tell() + 5 > i_end:
                        raise TruncatedDataError(f"Truncated SSG instrument {idx} body.")
                    b_w, b_tn, b_e, b_a, b_p = r.read_bytes(5)
                    instruments_map[idx] = BTMInstrument(
                        index=idx,
                        name=inst_name,
                        inst_type=BTM_INST_SSG,
                        ssg_wave_enabled=(b_w & 0x80) == 0,
                        ssg_wave_idx=b_w & 0x7F,
                        ssg_tn_enabled=(b_tn & 0x80) == 0,
                        ssg_tn_idx=b_tn & 0x7F,
                        ssg_env_enabled=(b_e & 0x80) == 0,
                        ssg_env_idx=b_e & 0x7F,
                        ssg_arp_enabled=(b_a & 0x80) == 0,
                        ssg_arp_idx=b_a & 0x7F,
                        ssg_pitch_enabled=(b_p & 0x80) == 0,
                        ssg_pitch_idx=b_p & 0x7F,
                    )
                elif inst_type == BTM_INST_ADPCM:
                    min_adp = 4 + (1 if version >= 0x010600 else 0)
                    if r.tell() + min_adp > i_end:
                        raise TruncatedDataError(f"Truncated ADPCM instrument {idx} body.")
                    smp_idx = r.read_u8()
                    if smp_idx >= 128:
                        raise FormatError(f"Invalid ADPCM sample index {smp_idx}.")
                    b_e, b_a, b_p = r.read_bytes(3)
                    pan_en = False
                    pan_idx = 0
                    if version >= 0x010600:
                        b_pan = r.read_u8()
                        pan_en = (b_pan & 0x80) == 0
                        pan_idx = b_pan & 0x7F
                    instruments_map[idx] = BTMInstrument(
                        index=idx,
                        name=inst_name,
                        inst_type=BTM_INST_ADPCM,
                        adpcm_sample_idx=smp_idx,
                        adpcm_env_enabled=(b_e & 0x80) == 0,
                        adpcm_env_idx=b_e & 0x7F,
                        adpcm_arp_enabled=(b_a & 0x80) == 0,
                        adpcm_arp_idx=b_a & 0x7F,
                        adpcm_pitch_enabled=(b_p & 0x80) == 0,
                        adpcm_pitch_idx=b_p & 0x7F,
                        adpcm_pan_enabled=pan_en,
                        adpcm_pan_idx=pan_idx,
                    )
                elif inst_type == BTM_INST_DRUMKIT:
                    if r.tell() + 1 > i_end:
                        raise TruncatedDataError(f"Truncated Drumkit instrument {idx} key count.")
                    k_cnt = r.read_u8()
                    if k_cnt > 96:
                        raise FormatError(f"Drumkit instrument {idx} key count {k_cnt} exceeds 96.")
                    per_key = 4 if version >= 0x010600 else 3
                    if r.tell() + k_cnt * per_key > i_end:
                        raise TruncatedDataError(f"Truncated Drumkit instrument {idx} key entries.")
                    entries: list[BTMDrumkitEntry] = []
                    for _ in range(k_cnt):
                        key = r.read_u8()
                        s_idx = r.read_u8()
                        pitch = r.read_i8()
                        pan = r.read_u8() if version >= 0x010600 else 3
                        if key > 95 or s_idx >= 128 or pan > 3:
                            raise FormatError(f"Invalid drumkit entry (key={key}, sample={s_idx}, pan={pan}).")
                        entries.append(BTMDrumkitEntry(key=key, sample_idx=s_idx, pitch=pitch, pan=pan))
                    instruments_map[idx] = BTMInstrument(
                        index=idx, name=inst_name, inst_type=BTM_INST_DRUMKIT, drumkit=entries
                    )
                else:
                    raise FormatError(f"Unknown BambooTracker instrument type 0x{inst_type:02X}.")
                r.seek(i_end)

        elif tag == b"INSTPROP":
            while r.tell() < sec_end:
                if r.tell() + 2 > sec_end:
                    raise TruncatedDataError("Truncated INSTPROP subsection header.")
                prop_id = r.read_u8()
                cnt = r.read_u8()
                if prop_id == PROP_FM_ENVELOPE:
                    for _ in range(cnt):
                        if r.tell() + 2 > sec_end:
                            raise TruncatedDataError("Truncated FM envelope header in INSTPROP.")
                        idx = r.read_u8()
                        ofs_pos = r.tell()
                        ofs = r.read_u8()
                        e_end = ofs_pos + ofs
                        if idx >= 128 or ofs < 26 or e_end > sec_end:
                            raise FormatError(f"Invalid FM envelope block (idx={idx}, ofs={ofs}).")
                        al_fb = r.read_u8()
                        ops: list[BTMFMOperator] = []
                        for _ in range(4):
                            b0, b1, b2, b3, b4, b5 = r.read_bytes(6)
                            ssg_eg = -1 if (b5 & 0x80) else ((b5 >> 4) & 0x07)
                            ops.append(
                                BTMFMOperator(
                                    enabled=bool(b0 & 0x20),
                                    ar=b0 & 0x1F,
                                    ks=(b1 >> 5) & 0x03,
                                    dr=b1 & 0x1F,
                                    dt=(b2 >> 5) & 0x07,
                                    sr=b2 & 0x1F,
                                    sl=(b3 >> 4) & 0x0F,
                                    rr=b3 & 0x0F,
                                    tl=b4 & 0x7F,
                                    ml=b5 & 0x0F,
                                    ssg_eg=ssg_eg,
                                )
                            )
                        properties.fm_envelopes[idx] = BTMFMEnvelope(
                            index=idx, al=(al_fb >> 4) & 0x07, fb=al_fb & 0x07, operators=ops
                        )
                        r.seek(e_end)
                elif prop_id == PROP_FM_LFO:
                    for _ in range(cnt):
                        if r.tell() + 2 > sec_end:
                            raise TruncatedDataError("Truncated FM LFO header in INSTPROP.")
                        idx = r.read_u8()
                        ofs_pos = r.tell()
                        ofs = r.read_u8()
                        e_end = ofs_pos + ofs
                        if idx >= 128 or ofs < 4 or e_end > sec_end:
                            raise FormatError(f"Invalid FM LFO block (idx={idx}, ofs={ofs}).")
                        b0, b1, b2 = r.read_bytes(3)
                        properties.fm_lfos[idx] = BTMFMLFO(
                            index=idx,
                            freq=(b0 >> 4) & 0x07,
                            pms=b0 & 0x07,
                            ams=b1 & 0x03,
                            am=(bool(b1 & 0x10), bool(b1 & 0x20), bool(b1 & 0x40), bool(b1 & 0x80)),
                            count=b2,
                        )
                        r.seek(e_end)
                elif prop_id == PROP_ADPCM_SAMPLE:
                    for _ in range(cnt):
                        if r.tell() + 5 > sec_end:
                            raise TruncatedDataError("Truncated ADPCM sample header in INSTPROP.")
                        idx = r.read_u8()
                        ofs_pos = r.tell()
                        ofs = r.read_u32le()
                        e_end = ofs_pos + ofs
                        if idx >= 128 or ofs < 12 or e_end > sec_end:
                            raise FormatError(f"Invalid ADPCM sample block (idx={idx}, ofs={ofs}).")
                        root_key = r.read_u8()
                        if root_key > 95:
                            raise FormatError(f"Invalid ADPCM root_key {root_key} (expected 0..95).")
                        root_delta_n = r.read_u16le()
                        repeat = bool(r.read_u8() & 0x01)
                        smp_len = r.read_u32le()
                        if smp_len > _MAX_SAMPLE_BYTES or r.tell() + smp_len > e_end:
                            raise TruncatedDataError(f"Truncated or oversized ADPCM sample {idx} ({smp_len} bytes).")
                        raw_adpcm = r.read_bytes(smp_len)
                        if version >= 0x010601:
                            if r.tell() + 4 > e_end:
                                raise TruncatedDataError(f"Truncated ADPCM sample {idx} repeat range.")
                            rep_begin = r.read_u16le()
                            rep_end = r.read_u16le()
                        else:
                            rep_begin = 0
                            rep_end = ((smp_len - 1) >> 5) if smp_len > 0 else 0
                        samples_map[idx] = BTMADPCMSample(
                            index=idx,
                            name="",
                            root_key=root_key,
                            root_delta_n=root_delta_n,
                            repeat=repeat,
                            repeat_begin=rep_begin,
                            repeat_end=rep_end,
                            raw_adpcm=raw_adpcm,
                        )
                        r.seek(e_end)
                elif (
                    (PROP_FM_OPSEQ_START <= prop_id <= PROP_FM_PAN)
                    or (PROP_SSG_WAVEFORM <= prop_id <= PROP_SSG_PITCH)
                    or (PROP_ADPCM_ENVELOPE <= prop_id <= PROP_ADPCM_PAN)
                ):
                    for _ in range(cnt):
                        if r.tell() + 3 > sec_end:
                            raise TruncatedDataError(f"Truncated INSTPROP 0x{prop_id:02X} header.")
                        idx = r.read_u8()
                        if idx >= 128:
                            raise FormatError(f"Invalid INSTPROP 0x{prop_id:02X} index {idx}.")
                        ofs_pos = r.tell()
                        ofs = r.read_u16le()
                        e_end = ofs_pos + ofs
                        if ofs < 2 or e_end > sec_end:
                            raise TruncatedDataError(f"INSTPROP 0x{prop_id:02X}[{idx}] offset out of bounds.")
                        seq = _read_sequence_entry(r, prop_id=prop_id, version=version, entry_end=e_end)
                        seq.index = idx
                        properties.sequences[(prop_id, idx)] = seq
                        r.seek(e_end)
                else:
                    raise FormatError(f"Unknown INSTPROP property ID 0x{prop_id:02X}.")

        elif tag == b"GROOVE  ":
            if seen_groove_section:
                raise FormatError("Duplicate GROOVE section in BambooTracker module.")
            seen_groove_section = True
            if r.tell() + 1 > sec_end:
                raise TruncatedDataError("Truncated GROOVE section count.")
            grv_cnt = r.read_u8() + 1
            grooves_map: dict[int, list[int]] = {}
            for _ in range(grv_cnt):
                if r.tell() + 2 > sec_end:
                    raise TruncatedDataError("Truncated groove header in GROOVE section.")
                g_idx = r.read_u8()
                seq_len = r.read_u8()
                if r.tell() + seq_len > sec_end:
                    raise TruncatedDataError(f"Truncated groove {g_idx} sequence.")
                grv_seq = [max(1, b) for b in r.read_bytes(seq_len)]
                grooves_map[g_idx] = grv_seq if grv_seq else [6]
            if grooves_map:
                max_g = max(grooves_map)
                grooves = [grooves_map.get(i, [6, 6]) for i in range(max_g + 1)]

        elif tag == b"SONG    ":
            if subsongs:
                raise FormatError("Duplicate SONG section in BambooTracker module.")
            if r.tell() + 1 > sec_end:
                raise TruncatedDataError("Truncated SONG section count.")
            song_cnt = r.read_u8()
            if song_cnt < 1:
                raise FormatError("BambooTracker SONG section must contain at least 1 subsong.")
            if song_cnt > MAX_BTM_SONGS:
                raise FormatError(f"BambooTracker subsong count {song_cnt} exceeds maximum ({MAX_BTM_SONGS}).")
            for _ in range(song_cnt):
                if r.tell() + 5 > sec_end:
                    raise TruncatedDataError("Truncated subsong header in SONG section.")
                _s_idx = r.read_u8()
                s_ofs_pos = r.tell()
                s_ofs = r.read_u32le()
                s_end = s_ofs_pos + s_ofs
                if s_ofs < 4 or s_end > sec_end:
                    raise TruncatedDataError("Subsong block offset out of bounds.")
                s_title = _read_utf8_len_str(r, s_end, label="subsong title")
                if r.tell() + 11 > s_end:
                    raise TruncatedDataError("Truncated subsong header fields.")
                tempo = r.read_u32le()
                if not (1 <= tempo <= 65535):
                    raise FormatError(f"Invalid BambooTracker tempo {tempo}.")
                grv_byte = r.read_u8()
                use_tempo = bool(grv_byte & 0x80)
                groove_idx = grv_byte & 0x7F
                speed = r.read_u32le()
                if not (1 <= speed <= 65535):
                    raise FormatError(f"Invalid BambooTracker speed {speed}.")
                ptn_size = r.read_u8() + 1
                song_type = r.read_u8()
                if song_type == BTM_SONG_STANDARD:
                    n_channels = 16
                    ch_names = list(BTM_STANDARD_CHANNEL_NAMES)
                elif song_type == BTM_SONG_FM3_EXPANDED:
                    n_channels = 19
                    ch_names = list(BTM_FM3_EXPANDED_CHANNEL_NAMES)
                else:
                    raise FormatError(f"Unknown BambooTracker song type 0x{song_type:02X}.")

                ch_enabled = [True] * n_channels
                if version >= 0x010600:
                    if r.tell() + 1 > s_end:
                        raise TruncatedDataError("Truncated invisible track count.")
                    invis_cnt = r.read_u8()
                    if r.tell() + invis_cnt > s_end:
                        raise TruncatedDataError("Truncated invisible track list.")
                    for t_num in r.read_bytes(invis_cnt):
                        if t_num < n_channels:
                            ch_enabled[t_num] = False

                bookmarks: list[BTMBookmark] = []
                if version >= 0x010401:
                    if r.tell() + 1 > s_end:
                        raise TruncatedDataError("Truncated bookmark count.")
                    bm_cnt = r.read_u8()
                    for _ in range(bm_cnt):
                        bm_name = _read_utf8_len_str(r, s_end, label="bookmark name")
                        if r.tell() + 2 > s_end:
                            raise TruncatedDataError("Truncated bookmark position.")
                        bm_ord = r.read_u8()
                        bm_step = r.read_u8()
                        bookmarks.append(BTMBookmark(name=bm_name, order=bm_ord, step=bm_step))

                key_sigs: list[BTMKeySignature] = []
                if version >= 0x010600:
                    if r.tell() + 1 > s_end:
                        raise TruncatedDataError("Truncated key signature count.")
                    ks_cnt = r.read_u8()
                    if r.tell() + ks_cnt * 3 > s_end:
                        raise TruncatedDataError("Truncated key signatures.")
                    for _ in range(ks_cnt):
                        sig_t, ks_o, ks_s = r.read_bytes(3)
                        key_sigs.append(BTMKeySignature(sig_type=sig_t, order=ks_o, step=ks_s))

                per_ch_orders: dict[int, list[int]] = {}
                effect_cols = [1] * n_channels
                tracks: list[dict[int, Track]] = [{} for _ in range(n_channels)]

                while r.tell() < s_end:
                    if r.tell() + 5 > s_end:
                        raise TruncatedDataError("Truncated track header in SONG section.")
                    trk_idx = r.read_u8()
                    if trk_idx >= n_channels:
                        raise FormatError(f"BambooTracker track index {trk_idx} >= n_channels ({n_channels}).")
                    t_ofs_pos = r.tell()
                    t_ofs = r.read_u32le()
                    t_end = t_ofs_pos + t_ofs
                    if t_ofs < 4 or t_end > s_end:
                        raise TruncatedDataError(f"Track {trk_idx} offset out of bounds.")

                    if r.tell() + 1 > t_end:
                        raise TruncatedDataError(f"Truncated order length in track {trk_idx}.")
                    odr_len = r.read_u8() + 1
                    if r.tell() + odr_len > t_end:
                        raise TruncatedDataError(f"Truncated order list in track {trk_idx}.")
                    per_ch_orders[trk_idx] = list(r.read_bytes(odr_len))

                    if version >= 0x010201:
                        if r.tell() + 1 > t_end:
                            raise TruncatedDataError(f"Truncated effect display width in track {trk_idx}.")
                        fx_w = r.read_u8()
                        if fx_w > 3:
                            raise FormatError(f"Invalid BambooTracker effect width {fx_w} (expected 0..3).")
                        effect_cols[trk_idx] = fx_w + 1
                    else:
                        effect_cols[trk_idx] = 1

                    # Determine FM (for v < 1.0.2 octave shift) and SSG (for v < 1.3.1 0Wxx inversion)
                    is_fm_v101 = version < 0x010002 and trk_idx < (6 if song_type == BTM_SONG_STANDARD else 9)
                    is_ssg_v130 = version < 0x010301 and (
                        (6 <= trk_idx <= 8) if song_type == BTM_SONG_STANDARD else (9 <= trk_idx <= 11)
                    )

                    while r.tell() < t_end:
                        if r.tell() + 5 > t_end:
                            raise TruncatedDataError(f"Truncated pattern header in track {trk_idx}.")
                        ptn_idx = r.read_u8()
                        p_ofs_pos = r.tell()
                        p_ofs = r.read_u32le()
                        p_end = p_ofs_pos + p_ofs
                        if p_ofs < 4 or p_end > t_end:
                            raise TruncatedDataError(f"Pattern {ptn_idx} offset out of bounds in track {trk_idx}.")
                        cells: dict[int, Cell] = {}
                        while r.tell() < p_end:
                            if r.tell() + 3 > p_end:
                                raise TruncatedDataError(f"Truncated step header in track {trk_idx} pat {ptn_idx}.")
                            step_idx = r.read_u8()
                            ev_flag = r.read_u16le()
                            note_str = ""
                            inst_val: int | None = None
                            vol_val: int | None = None

                            if ev_flag & 0x0001:
                                if r.tell() + 1 > p_end:
                                    raise TruncatedDataError("Truncated step note.")
                                nn = r.read_i8()
                                if is_fm_v101 and 0 <= nn < 84:
                                    nn += 12
                                note_str = _decode_btm_note(nn)
                            if ev_flag & 0x0002:
                                if r.tell() + 1 > p_end:
                                    raise TruncatedDataError("Truncated step instrument.")
                                iv = r.read_u8()
                                if iv >= MAX_BTM_INSTRUMENTS:
                                    raise FormatError(f"Step instrument {iv} exceeds 127.")
                                inst_val = iv
                            if ev_flag & 0x0004:
                                if r.tell() + 1 > p_end:
                                    raise TruncatedDataError("Truncated step volume.")
                                vol_val = r.read_u8()

                            fxs: list[Effect | None] = [None, None, None, None]
                            for col in range(4):
                                id_bit = 0x0008 << (col * 2)
                                val_bit = 0x0010 << (col * 2)
                                fx_id: str | None = None
                                fx_val: int | None = None
                                if ev_flag & id_bit:
                                    if r.tell() + 2 > p_end:
                                        raise TruncatedDataError("Truncated step effect ID.")
                                    raw_fx = r.read_bytes(2)
                                    if not (0x21 <= raw_fx[0] <= 0x7E and 0x21 <= raw_fx[1] <= 0x7E):
                                        raise FormatError(f"Invalid BambooTracker effect ID bytes {raw_fx!r}.")
                                    fx_id = raw_fx.decode("ascii").upper()
                                if ev_flag & val_bit:
                                    if r.tell() + 1 > p_end:
                                        raise TruncatedDataError("Truncated step effect value.")
                                    v = r.read_u8()
                                    if is_ssg_v130 and fx_id == "0W" and v < 32:
                                        v = 31 - v
                                    fx_val = v
                                if fx_id is not None or fx_val is not None:
                                    fxs[col] = Effect("--" if fx_id is None else fx_id, fx_val)
                                    if col + 1 > effect_cols[trk_idx]:
                                        effect_cols[trk_idx] = col + 1

                            while fxs and fxs[-1] is None:
                                fxs.pop()
                            if step_idx < ptn_size and (note_str or inst_val is not None or vol_val is not None or fxs):
                                cells[step_idx] = Cell(note=note_str, instrument=inst_val, volume=vol_val, effects=tuple(fxs))
                        if cells:
                            tracks[trk_idx][ptn_idx] = Track._from_cells(ptn_size, cells)
                        r.seek(p_end)
                    r.seek(t_end)

                if not per_ch_orders:
                    raise FormatError("BambooTracker subsong contains no track order data.")
                odr_size = max(len(v) for v in per_ch_orders.values())
                order_rows: list[list[int]] = []
                for o in range(odr_size):
                    row_pats: list[int] = []
                    for ch in range(n_channels):
                        ch_ord = per_ch_orders.get(ch)
                        row_pats.append(ch_ord[o] if (ch_ord is not None and o < len(ch_ord)) else 0)
                    order_rows.append(row_pats)

                orders = OrderMatrix(n_channels, order_rows, max_track_idx=MAX_BTM_PATTERNS - 1)
                subsongs.append(
                    BTMSubsong(
                        n_channels,
                        song_type=song_type,
                        tempo=tempo,
                        speed=speed,
                        groove_idx=groove_idx,
                        use_tempo=use_tempo,
                        bookmarks=bookmarks,
                        key_signatures=key_sigs,
                        n_rows=ptn_size,
                        name=s_title,
                        orders=orders,
                        tracks=tracks,
                        effect_columns=effect_cols,
                        highlight_a=min(255, highlight_a),
                        highlight_b=min(255, highlight_b),
                        channel_names=ch_names,
                        channel_enabled=ch_enabled,
                        restart_order=0,
                    )
                )
                r.seek(s_end)

        else:
            extra_sections.append(BTMRawSection(tag=tag, payload=data[sec_start:sec_end]))

    if not subsongs:
        raise FormatError("BambooTracker module contains no subsongs.")
    hl_a_clamped = min(255, highlight_a)
    hl_b_clamped = min(255, highlight_b)
    for s_idx, sub in enumerate(subsongs):
        if not sub.use_tempo and sub.groove_idx >= len(grooves):
            raise FormatError(
                f"Subsong {s_idx} references out-of-range groove {sub.groove_idx} (only {len(grooves)} groove(s))."
            )
        sub._sub_highlight_a = hl_a_clamped
        sub._sub_highlight_b = hl_b_clamped
        sub._owner = song

    song.title = title
    song.author = author
    song.copyright = copyright_text
    song.comment = comment
    song._source_version = format_bcd_version(version)
    song._tick_frequency = tick_frequency
    song._highlight_a = highlight_a
    song._highlight_b = highlight_b
    song.mixer_type = mixer_type
    song.custom_fm_level = custom_fm_level
    song.custom_ssg_level = custom_ssg_level
    song.system = "NEC PC-98 YM2608 (OPNA)"
    song.tracker = "BambooTracker"
    song.instruments = [instruments_map[k] for k in sorted(instruments_map)]
    song.properties = properties
    song.samples = [samples_map[k] for k in sorted(samples_map)]
    song.wavetables = []
    song.grooves = grooves
    song.extra_sections = extra_sections
    song.subsongs = list(subsongs)
    song.current_subsong = 0
    song.load_warnings = []


def _write_utf8_len_str(w: BinaryWriter, text: object, label: str) -> None:
    if not isinstance(text, str):
        raise FormatError(f"Expected str for {label}, got {type(text).__name__}.")
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise FormatError(f"Invalid UTF-8 string in {label}: {exc}") from exc
    if len(raw) > _MAX_STR_BYTES:
        raise FormatError(f"String {label} ({len(raw)} bytes) exceeds {_MAX_STR_BYTES}-byte limit.")
    w.write_u32le(len(raw))
    if raw:
        w.write_bytes(raw)


def _serialize_sequence_entry(seq: BTMSequence, prop_id: int) -> bytes:
    if not isinstance(seq, BTMSequence):
        raise FormatError(f"Expected BTMSequence for INSTPROP 0x{prop_id:02X}, got {type(seq).__name__}.")
    if not isinstance(seq.data, list):
        raise FormatError(f"Expected list for BTMSequence.data in INSTPROP 0x{prop_id:02X}.")
    if len(seq.data) > 0xFFFF:
        raise FormatError(f"INSTPROP 0x{prop_id:02X} sequence length {len(seq.data)} exceeds 65535.")
    if prop_id in (PROP_FM_PAN, PROP_ADPCM_PAN) and len(seq.data) == 0:
        raise FormatError(f"Pan sequence (INSTPROP 0x{prop_id:02X}) cannot be empty.")

    body = BinaryWriter()
    body.write_u16le(len(seq.data))
    has_subdata = prop_id in (PROP_SSG_WAVEFORM, PROP_SSG_ENVELOPE)
    if has_subdata:
        if seq.subdata is None:
            raise FormatError(f"INSTPROP 0x{prop_id:02X} requires non-None subdata matching data length.")
        sub_list = seq.subdata
        if not isinstance(sub_list, list) or len(sub_list) != len(seq.data):
            raise FormatError(f"INSTPROP 0x{prop_id:02X} subdata length must match data length.")
        for v, s in zip(seq.data, sub_list):
            try:
                iv = validate_int(v, min_value=0, max_value=0xFFFF, name="seq.data[]")
                isub = validate_int(s, min_value=-0x80000000, max_value=0x7FFFFFFF, name="seq.subdata[]")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            body.write_u16le(iv)
            body.write_i32le(isub)
    else:
        for v in seq.data:
            try:
                iv = validate_int(v, min_value=0, max_value=0xFFFF, name="seq.data[]")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            if prop_id in (PROP_FM_PAN, PROP_ADPCM_PAN) and iv > 3:
                raise FormatError(f"Pan sequence (INSTPROP 0x{prop_id:02X}) value {iv} exceeds 3.")
            body.write_u16le(iv)

    if not isinstance(seq.loops, list):
        raise FormatError(f"Expected list for BTMSequence.loops in INSTPROP 0x{prop_id:02X}.")
    if len(seq.loops) > 0xFFFF:
        raise FormatError(f"INSTPROP 0x{prop_id:02X} loop count {len(seq.loops)} exceeds 65535.")
    body.write_u16le(len(seq.loops))
    for lp in seq.loops:
        if not isinstance(lp, BTMSequenceLoop):
            raise FormatError(f"Expected BTMSequenceLoop, got {type(lp).__name__}.")
        try:
            b_pos = validate_int(lp.begin, min_value=0, max_value=0xFFFF, name="loop.begin")
            e_pos = validate_int(lp.end, min_value=0, max_value=0xFFFF, name="loop.end")
            times = validate_int(lp.times, min_value=0, max_value=255, name="loop.times")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        body.write_u16le(b_pos)
        body.write_u16le(e_pos)
        body.write_u8(times)

    try:
        rel_type = validate_int(seq.release_type, min_value=0, max_value=3, name="release_type")
        rel_pos = validate_int(seq.release_pos, min_value=0, max_value=0xFFFF, name="release_pos")
        seq_type = validate_int(seq.seq_type, min_value=0, max_value=2, name="seq_type")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc
    if rel_type in (2, 3) and prop_id not in (PROP_SSG_ENVELOPE, PROP_ADPCM_ENVELOPE):
        raise FormatError(f"Unsupported release type {rel_type} for INSTPROP 0x{prop_id:02X}.")
    if rel_type != 0 and rel_pos >= len(seq.data):
        raise FormatError(
            f"INSTPROP 0x{prop_id:02X} release_pos ({rel_pos}) must be < len(data) ({len(seq.data)}) "
            f"when release_type={rel_type}."
        )
    body.write_u8(rel_type)
    if rel_type != 0:
        body.write_u16le(rel_pos)

    if prop_id not in (PROP_FM_PAN, PROP_ADPCM_PAN):
        if prop_id in (PROP_FM_ARPEGGIO, PROP_SSG_ARPEGGIO, PROP_ADPCM_ARPEGGIO):
            body.write_u8(seq_type)
        elif prop_id in (PROP_FM_PITCH, PROP_SSG_PITCH, PROP_ADPCM_PITCH):
            if seq_type not in (0, 2):
                raise FormatError(f"Pitch sequence seq_type must be 0 or 2, got {seq_type}.")
            body.write_u8(seq_type)
        else:
            body.write_u8(0)

    raw = body.to_bytes()
    if len(raw) + 2 > 0xFFFF:
        raise FormatError(f"INSTPROP 0x{prop_id:02X} sequence entry exceeds 65535-byte offset limit.")
    out = BinaryWriter()
    out.write_u8(seq.index)
    out.write_u16le(len(raw) + 2)
    out.write_bytes(raw)
    return out.to_bytes()


def _write_btm_section(w: BinaryWriter, tag: bytes, payload: bytes) -> None:
    w.write_bytes(tag)
    w.write_u32le(len(payload) + 4)
    w.write_bytes(payload)


def serialize_btm(song: BambooTrackerSong) -> bytes:
    """Serialize ``song`` into canonical BambooTracker v1.6.1 (``.btm``) bytes."""
    if not isinstance(song.subsongs, list) or not (1 <= len(song.subsongs) <= MAX_BTM_SONGS):
        raise FormatError(f"BambooTracker requires 1..{MAX_BTM_SONGS} subsongs.")
    if not isinstance(song.grooves, list) or not (1 <= len(song.grooves) <= MAX_BTM_GROOVES):
        raise FormatError(f"BambooTracker requires 1..{MAX_BTM_GROOVES} grooves.")
    if not isinstance(song.instruments, list) or len(song.instruments) > MAX_BTM_INSTRUMENTS:
        raise FormatError(f"BambooTracker supports 0..{MAX_BTM_INSTRUMENTS} instruments.")
    if not isinstance(song.properties, BTMProperties):
        raise FormatError(f"Expected BTMProperties for song.properties, got {type(song.properties).__name__}.")
    if not isinstance(song.samples, list) or len(song.samples) > 128:
        raise FormatError("BambooTracker supports 0..128 ADPCM samples.")
    if not isinstance(song.extra_sections, list):
        raise FormatError("Expected list for song.extra_sections.")

    try:
        tick_freq = validate_int(song.tick_frequency, min_value=1, max_value=10000, name="tick_frequency")
        hl_a = validate_int(song.highlight_a, min_value=0, max_value=0xFFFFFFFF, name="highlight_a")
        hl_b = validate_int(song.highlight_b, min_value=0, max_value=0xFFFFFFFF, name="highlight_b")
        mix_t = validate_int(song.mixer_type, min_value=0, max_value=5, name="mixer_type")
        fm_lvl = validate_mixer_level(song.custom_fm_level, "custom_fm_level")
        ssg_lvl = validate_mixer_level(song.custom_ssg_level, "custom_ssg_level")
    except (TypeError, ValueError) as exc:
        raise FormatError(str(exc)) from exc

    body = BinaryWriter()

    # 1. MODULE section
    mod_w = BinaryWriter()
    _write_utf8_len_str(mod_w, song.title, "title")
    _write_utf8_len_str(mod_w, song.author, "author")
    _write_utf8_len_str(mod_w, song.copyright, "copyright")
    _write_utf8_len_str(mod_w, song.comment, "comment")
    mod_w.write_u32le(tick_freq)
    mod_w.write_u32le(hl_a)
    mod_w.write_u32le(hl_b)
    mod_w.write_u8(mix_t)
    if mix_t == BTM_MIXER_CUSTOM:
        mod_w.write_i8(max(-128, min(127, round(fm_lvl * 10.0))))
        mod_w.write_i8(max(-128, min(127, round(ssg_lvl * 10.0))))
    _write_btm_section(body, b"MODULE  ", mod_w.to_bytes())

    # 2. INSTRMNT section
    seen_ins: set[int] = set()
    sorted_ins: list[BTMInstrument] = []
    for ins in song.instruments:
        if not isinstance(ins, BTMInstrument):
            raise FormatError(f"Expected BTMInstrument, got {type(ins).__name__}.")
        try:
            idx = validate_int(ins.index, min_value=0, max_value=127, name="instrument.index")
            validate_int(ins.inst_type, min_value=0, max_value=3, name="instrument.inst_type")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if idx in seen_ins:
            raise FormatError(f"Duplicate BambooTracker instrument index {idx}.")
        seen_ins.add(idx)
        sorted_ins.append(ins)
    sorted_ins.sort(key=lambda x: x.index)

    inst_w = BinaryWriter()
    inst_w.write_u8(len(sorted_ins))
    for ins in sorted_ins:
        item_w = BinaryWriter()
        _write_utf8_len_str(item_w, ins.name, f"instrument[{ins.index}].name")
        item_w.write_u8(ins.inst_type)
        try:
            if ins.inst_type == BTM_INST_FM:
                item_w.write_u8(validate_int(ins.env_idx, min_value=0, max_value=127, name="env_idx"))
                lfo_en = validate_bool(ins.lfo_enabled, name="lfo_enabled")
                lfo_i = validate_int(ins.lfo_idx, min_value=0, max_value=127, name="lfo_idx")
                item_w.write_u8(lfo_i if lfo_en else (0x80 | lfo_i))
                if not isinstance(ins.opseq_enabled, list) or len(ins.opseq_enabled) != 38:
                    raise ValueError("opseq_enabled must have 38 entries.")
                if not isinstance(ins.opseq_idx, list) or len(ins.opseq_idx) != 38:
                    raise ValueError("opseq_idx must have 38 entries.")
                for k in range(38):
                    en = validate_bool(ins.opseq_enabled[k], name=f"opseq_enabled[{k}]")
                    val = validate_int(ins.opseq_idx[k], min_value=0, max_value=127, name=f"opseq_idx[{k}]")
                    item_w.write_u8(val if en else (0x80 | val))
                for arr_name in ("arp_enabled", "pitch_enabled", "env_reset", "arp_idx", "pitch_idx"):
                    arr = getattr(ins, arr_name)
                    if not isinstance(arr, list) or len(arr) != 5:
                        raise ValueError(f"{arr_name} must have 5 entries.")
                a0_en = validate_bool(ins.arp_enabled[0], name="arp_enabled[0]")
                a0_i = validate_int(ins.arp_idx[0], min_value=0, max_value=127, name="arp_idx[0]")
                item_w.write_u8(a0_i if a0_en else (0x80 | a0_i))
                p0_en = validate_bool(ins.pitch_enabled[0], name="pitch_enabled[0]")
                p0_i = validate_int(ins.pitch_idx[0], min_value=0, max_value=127, name="pitch_idx[0]")
                item_w.write_u8(p0_i if p0_en else (0x80 | p0_i))
                rst_byte = 0
                for bit in range(5):
                    if validate_bool(ins.env_reset[bit], name=f"env_reset[{bit}]"):
                        rst_byte |= 1 << bit
                item_w.write_u8(rst_byte)
                for op_i in range(1, 5):
                    en = validate_bool(ins.arp_enabled[op_i], name=f"arp_enabled[{op_i}]")
                    val = validate_int(ins.arp_idx[op_i], min_value=0, max_value=127, name=f"arp_idx[{op_i}]")
                    item_w.write_u8(val if en else (0x80 | val))
                for op_i in range(1, 5):
                    en = validate_bool(ins.pitch_enabled[op_i], name=f"pitch_enabled[{op_i}]")
                    val = validate_int(ins.pitch_idx[op_i], min_value=0, max_value=127, name=f"pitch_idx[{op_i}]")
                    item_w.write_u8(val if en else (0x80 | val))
                pan_en = validate_bool(ins.pan_enabled, name="pan_enabled")
                pan_i = validate_int(ins.pan_idx, min_value=0, max_value=127, name="pan_idx")
                item_w.write_u8(pan_i if pan_en else (0x80 | pan_i))
            elif ins.inst_type == BTM_INST_SSG:
                for en_attr, idx_attr in (
                    ("ssg_wave_enabled", "ssg_wave_idx"),
                    ("ssg_tn_enabled", "ssg_tn_idx"),
                    ("ssg_env_enabled", "ssg_env_idx"),
                    ("ssg_arp_enabled", "ssg_arp_idx"),
                    ("ssg_pitch_enabled", "ssg_pitch_idx"),
                ):
                    en = validate_bool(getattr(ins, en_attr), name=en_attr)
                    val = validate_int(getattr(ins, idx_attr), min_value=0, max_value=127, name=idx_attr)
                    item_w.write_u8(val if en else (0x80 | val))
            elif ins.inst_type == BTM_INST_ADPCM:
                item_w.write_u8(validate_int(ins.adpcm_sample_idx, min_value=0, max_value=127, name="adpcm_sample_idx"))
                for en_attr, idx_attr in (
                    ("adpcm_env_enabled", "adpcm_env_idx"),
                    ("adpcm_arp_enabled", "adpcm_arp_idx"),
                    ("adpcm_pitch_enabled", "adpcm_pitch_idx"),
                    ("adpcm_pan_enabled", "adpcm_pan_idx"),
                ):
                    en = validate_bool(getattr(ins, en_attr), name=en_attr)
                    val = validate_int(getattr(ins, idx_attr), min_value=0, max_value=127, name=idx_attr)
                    item_w.write_u8(val if en else (0x80 | val))
            else:  # Drumkit
                if not isinstance(ins.drumkit, list) or len(ins.drumkit) > 96:
                    raise ValueError("drumkit must be a list of at most 96 BTMDrumkitEntry items.")
                item_w.write_u8(len(ins.drumkit))
                for entry in ins.drumkit:
                    if not isinstance(entry, BTMDrumkitEntry):
                        raise TypeError(f"Expected BTMDrumkitEntry, got {type(entry).__name__}.")
                    item_w.write_u8(validate_int(entry.key, min_value=0, max_value=95, name="drumkit.key"))
                    item_w.write_u8(validate_int(entry.sample_idx, min_value=0, max_value=127, name="drumkit.sample_idx"))
                    item_w.write_i8(validate_int(entry.pitch, min_value=-128, max_value=127, name="drumkit.pitch"))
                    item_w.write_u8(validate_int(entry.pan, min_value=0, max_value=3, name="drumkit.pan"))
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        item_bytes = item_w.to_bytes()
        inst_w.write_u8(ins.index)
        inst_w.write_u32le(len(item_bytes) + 4)
        inst_w.write_bytes(item_bytes)
    _write_btm_section(body, b"INSTRMNT", inst_w.to_bytes())

    # 3. INSTPROP section
    prop_w = BinaryWriter()
    if not isinstance(song.properties.fm_envelopes, dict):
        raise FormatError("Expected dict for properties.fm_envelopes.")
    if len(song.properties.fm_envelopes) > 128:
        raise FormatError("BambooTracker supports at most 128 FM envelopes.")
    if song.properties.fm_envelopes:
        env_items: list[tuple[int, BTMFMEnvelope]] = []
        for idx, env in song.properties.fm_envelopes.items():
            try:
                e_idx = validate_int(idx, min_value=0, max_value=127, name="fm_envelope.index")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            if not isinstance(env, BTMFMEnvelope):
                raise FormatError(f"Expected BTMFMEnvelope at fm_envelopes[{e_idx}].")
            env_items.append((e_idx, env))
        env_items.sort(key=lambda pair: pair[0])
        prop_w.write_u8(PROP_FM_ENVELOPE)
        prop_w.write_u8(len(env_items))
        for e_idx, env in env_items:
            try:
                al = validate_int(env.al, min_value=0, max_value=7, name="al")
                fb = validate_int(env.fb, min_value=0, max_value=7, name="fb")
                if not isinstance(env.operators, list) or len(env.operators) != 4:
                    raise ValueError("BTMFMEnvelope requires 4 operators.")
                op_bytes = bytearray()
                for op in env.operators:
                    if not isinstance(op, BTMFMOperator):
                        raise TypeError(f"Expected BTMFMOperator, got {type(op).__name__}.")
                    en_bit = 0x20 if validate_bool(op.enabled, name="enabled") else 0
                    ar = validate_int(op.ar, min_value=0, max_value=31, name="ar")
                    ks = validate_int(op.ks, min_value=0, max_value=3, name="ks")
                    dr = validate_int(op.dr, min_value=0, max_value=31, name="dr")
                    dt = validate_int(op.dt, min_value=0, max_value=7, name="dt")
                    sr = validate_int(op.sr, min_value=0, max_value=31, name="sr")
                    sl = validate_int(op.sl, min_value=0, max_value=15, name="sl")
                    rr = validate_int(op.rr, min_value=0, max_value=15, name="rr")
                    tl = validate_int(op.tl, min_value=0, max_value=127, name="tl")
                    ml = validate_int(op.ml, min_value=0, max_value=15, name="ml")
                    ssg_eg = validate_int(op.ssg_eg, min_value=-1, max_value=7, name="ssg_eg")
                    ssg_b = 0x80 if ssg_eg == -1 else (ssg_eg << 4)
                    op_bytes.extend([en_bit | ar, (ks << 5) | dr, (dt << 5) | sr, (sl << 4) | rr, tl, ssg_b | ml])
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            prop_w.write_u8(e_idx)
            prop_w.write_u8(26)  # 1 (ofs) + 1 (al/fb) + 24 (4 ops * 6)
            prop_w.write_u8((al << 4) | fb)
            prop_w.write_bytes(bytes(op_bytes))

    if not isinstance(song.properties.fm_lfos, dict):
        raise FormatError("Expected dict for properties.fm_lfos.")
    if len(song.properties.fm_lfos) > 128:
        raise FormatError("BambooTracker supports at most 128 FM LFOs.")
    if song.properties.fm_lfos:
        lfo_items: list[tuple[int, BTMFMLFO]] = []
        for idx, lfo in song.properties.fm_lfos.items():
            try:
                l_idx = validate_int(idx, min_value=0, max_value=127, name="fm_lfo.index")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            if not isinstance(lfo, BTMFMLFO):
                raise FormatError(f"Expected BTMFMLFO at fm_lfos[{l_idx}].")
            lfo_items.append((l_idx, lfo))
        lfo_items.sort(key=lambda pair: pair[0])
        prop_w.write_u8(PROP_FM_LFO)
        prop_w.write_u8(len(lfo_items))
        for l_idx, lfo in lfo_items:
            try:
                freq = validate_int(lfo.freq, min_value=0, max_value=7, name="freq")
                pms = validate_int(lfo.pms, min_value=0, max_value=7, name="pms")
                ams = validate_int(lfo.ams, min_value=0, max_value=3, name="ams")
                if not isinstance(lfo.am, (tuple, list)) or len(lfo.am) != 4:
                    raise ValueError("fm_lfo.am must have 4 booleans.")
                am_bits = sum((1 << (4 + k)) for k in range(4) if validate_bool(lfo.am[k], name=f"am[{k}]"))
                cnt = validate_int(lfo.count, min_value=0, max_value=255, name="count")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            prop_w.write_u8(l_idx)
            prop_w.write_u8(4)
            prop_w.write_u8((freq << 4) | pms)
            prop_w.write_u8(am_bits | ams)
            prop_w.write_u8(cnt)

    if not isinstance(song.properties.sequences, dict):
        raise FormatError("Expected dict for properties.sequences.")
    ordered_props: list[int] = (
        list(range(PROP_FM_OPSEQ_START, PROP_FM_PAN + 1))
        + list(range(PROP_SSG_WAVEFORM, PROP_SSG_PITCH + 1))
        + [PROP_ADPCM_SAMPLE]
        + list(range(PROP_ADPCM_ENVELOPE, PROP_ADPCM_PAN + 1))
    )
    valid_seq_props = set(ordered_props) - {PROP_ADPCM_SAMPLE}
    seqs_by_prop: dict[int, list[tuple[int, BTMSequence]]] = {}
    for key, seq in song.properties.sequences.items():
        if not isinstance(key, tuple) or len(key) != 2:
            raise FormatError(f"Invalid properties.sequences key {key!r}; expected (prop_id, index).")
        try:
            pid = validate_int(key[0], min_value=0, max_value=255, name="prop_id")
            sidx = validate_int(key[1], min_value=0, max_value=127, name="seq_idx")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc
        if pid not in valid_seq_props:
            raise FormatError(f"Unsupported BambooTracker INSTPROP sequence property ID 0x{pid:02X}.")
        if not isinstance(seq, BTMSequence):
            raise FormatError(f"Expected BTMSequence at sequences[{key!r}].")
        seq_pid = validate_format_int(seq.prop_id, min_value=0, max_value=255, name="sequence.prop_id")
        seq_idx = validate_format_int(seq.index, min_value=0, max_value=127, name="sequence.index")
        if seq_pid != pid or seq_idx != sidx:
            raise FormatError(
                f"BTMSequence key (0x{pid:02X}, {sidx}) mismatches sequence fields "
                f"(prop_id=0x{seq_pid:02X}, index={seq_idx})."
            )
        seqs_by_prop.setdefault(pid, []).append((sidx, seq))

    # Emit sequence subsections in canonical BambooTracker order, inserting ADPCM samples at 0x40
    for pid in ordered_props:
        if pid == PROP_ADPCM_SAMPLE:
            if song.samples:
                seen_smp: set[int] = set()
                sorted_smps: list[BTMADPCMSample] = []
                for smp in song.samples:
                    if not isinstance(smp, BTMADPCMSample):
                        raise FormatError(f"Expected BTMADPCMSample in song.samples, got {type(smp).__name__}.")
                    try:
                        s_idx = validate_int(smp.index, min_value=0, max_value=127, name="sample.index")
                    except (TypeError, ValueError) as exc:
                        raise FormatError(str(exc)) from exc
                    if s_idx in seen_smp:
                        raise FormatError(f"Duplicate ADPCM sample index {s_idx}.")
                    seen_smp.add(s_idx)
                    sorted_smps.append(smp)
                sorted_smps.sort(key=lambda x: x.index)
                prop_w.write_u8(PROP_ADPCM_SAMPLE)
                prop_w.write_u8(len(sorted_smps))
                for smp in sorted_smps:
                    try:
                        rk = validate_int(smp.root_key, min_value=0, max_value=95, name="root_key")
                        rdn = validate_int(smp.root_delta_n, min_value=0, max_value=0xFFFF, name="root_delta_n")
                        rep = validate_bool(smp.repeat, name="repeat")
                        rb = validate_int(smp.repeat_begin, min_value=0, max_value=0xFFFF, name="repeat_begin")
                        re = validate_int(smp.repeat_end, min_value=0, max_value=0xFFFF, name="repeat_end")
                    except (TypeError, ValueError) as exc:
                        raise FormatError(str(exc)) from exc
                    try:
                        raw_s = smp.raw_adpcm_bytes()
                    except (TypeError, ValueError, AttributeError, AssertionError) as exc:
                        raise FormatError(f"Invalid ADPCM sample {smp.index} payload: {exc}") from exc
                    if not isinstance(raw_s, bytes):
                        raise FormatError(
                            f"Expected bytes for ADPCM sample {smp.index} payload, got {type(raw_s).__name__}."
                        )
                    if len(raw_s) > _MAX_SAMPLE_BYTES:
                        raise FormatError(
                            f"ADPCM sample {smp.index} ({len(raw_s)} bytes) exceeds {_MAX_SAMPLE_BYTES}-byte limit."
                        )
                    sw = BinaryWriter()
                    sw.write_u8(rk)
                    sw.write_u16le(rdn)
                    sw.write_u8(1 if rep else 0)
                    sw.write_u32le(len(raw_s))
                    sw.write_bytes(raw_s)
                    sw.write_u16le(rb)
                    sw.write_u16le(re)
                    s_bytes = sw.to_bytes()
                    prop_w.write_u8(smp.index)
                    prop_w.write_u32le(len(s_bytes) + 4)
                    prop_w.write_bytes(s_bytes)
            continue
        entries = seqs_by_prop.get(pid)
        if not entries:
            continue
        if len(entries) > 128:
            raise FormatError(f"INSTPROP 0x{pid:02X} supports at most 128 entries.")
        entries.sort(key=lambda pair: pair[0])
        prop_w.write_u8(pid)
        prop_w.write_u8(len(entries))
        for sidx, seq in entries:
            if pid in (PROP_SSG_WAVEFORM, PROP_SSG_ENVELOPE) and seq.subdata is None:
                raise FormatError(f"INSTPROP 0x{pid:02X} sequence {sidx} requires non-None subdata.")
            try:
                seq_copy = BTMSequence(
                    prop_id=pid,
                    index=sidx,
                    data=seq.data,
                    subdata=seq.subdata,
                    loops=seq.loops,
                    release_type=seq.release_type,
                    release_pos=seq.release_pos,
                    seq_type=seq.seq_type,
                )
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            prop_w.write_bytes(_serialize_sequence_entry(seq_copy, pid))

    _write_btm_section(body, b"INSTPROP", prop_w.to_bytes())

    # 4. GROOVE section
    grv_w = BinaryWriter()
    grv_w.write_u8(len(song.grooves) - 1)
    for g_idx, g_seq in enumerate(song.grooves):
        if not isinstance(g_seq, list) or not (1 <= len(g_seq) <= 255):
            raise FormatError(f"Groove {g_idx} must be a list of 1..255 speed integers.")
        grv_w.write_u8(g_idx)
        grv_w.write_u8(len(g_seq))
        for val in g_seq:
            try:
                gv = validate_int(val, min_value=1, max_value=255, name=f"grooves[{g_idx}][]")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            grv_w.write_u8(gv)
    _write_btm_section(body, b"GROOVE  ", grv_w.to_bytes())

    # 5. SONG section
    song_w = BinaryWriter()
    song_w.write_u8(len(song.subsongs))
    for s_idx, sub in enumerate(song.subsongs):
        if not isinstance(sub, BTMSubsong):
            raise FormatError(f"Expected BTMSubsong at subsongs[{s_idx}], got {type(sub).__name__}.")
        if not isinstance(sub.orders, OrderMatrix):
            raise FormatError(f"Expected OrderMatrix at subsongs[{s_idx}].orders.")
        try:
            stype = validate_int(sub.song_type, min_value=0, max_value=1, name="song_type")
            expected_ch = 16 if stype == BTM_SONG_STANDARD else 19
            if sub.n_channels != expected_ch:
                raise ValueError(f"Subsong {s_idx} with song_type={stype} requires {expected_ch} channels, got {sub.n_channels}.")
            if sub.orders.n_channels != expected_ch:
                raise ValueError(
                    f"Subsong {s_idx} OrderMatrix has {sub.orders.n_channels} channels (expected {expected_ch})."
                )
            if not isinstance(sub.channel_enabled, list) or len(sub.channel_enabled) != expected_ch:
                raise ValueError(f"Subsong {s_idx} channel_enabled must have {expected_ch} entries.")
            for ch_i, en in enumerate(sub.channel_enabled):
                validate_bool(en, name=f"channel_enabled[{ch_i}]")
            if not isinstance(sub.effect_columns, list) or len(sub.effect_columns) != expected_ch:
                raise ValueError(f"Subsong {s_idx} effect_columns must have {expected_ch} entries.")
            if not isinstance(sub.tracks, list) or len(sub.tracks) != expected_ch:
                raise ValueError(f"Subsong {s_idx} tracks must have {expected_ch} channel banks.")
            tempo = validate_int(sub.tempo, min_value=1, max_value=65535, name="tempo")
            speed = validate_int(sub.speed, min_value=1, max_value=65535, name="speed")
            grv_i = validate_int(sub.groove_idx, min_value=0, max_value=127, name="groove_idx")
            use_t = validate_bool(sub.use_tempo, name="use_tempo")
            if not use_t and grv_i >= len(song.grooves):
                raise ValueError(
                    f"Subsong {s_idx} groove_idx {grv_i} out of range for {len(song.grooves)} groove(s)."
                )
            n_rows = validate_int(sub.n_rows, min_value=1, max_value=MAX_BTM_PATTERN_ROWS, name="n_rows")
            if not (1 <= sub.n_orders <= MAX_BTM_ORDERS):
                raise ValueError(f"Subsong {s_idx} order count {sub.n_orders} out of range 1..{MAX_BTM_ORDERS}.")
        except (TypeError, ValueError) as exc:
            raise FormatError(str(exc)) from exc

        sw = BinaryWriter()
        _write_utf8_len_str(sw, sub.name, f"subsongs[{s_idx}].name")
        sw.write_u32le(tempo)
        sw.write_u8((0x80 | grv_i) if use_t else grv_i)
        sw.write_u32le(speed)
        sw.write_u8(n_rows - 1)
        sw.write_u8(stype)

        invis = [ch for ch in range(expected_ch) if not sub.channel_enabled[ch]]
        sw.write_u8(len(invis))
        for ch in invis:
            sw.write_u8(ch)

        if not isinstance(sub.bookmarks, list) or len(sub.bookmarks) > 255:
            raise FormatError(f"Subsong {s_idx} bookmarks must be a list of at most 255 entries.")
        sw.write_u8(len(sub.bookmarks))
        for bm in sub.bookmarks:
            if not isinstance(bm, BTMBookmark):
                raise FormatError(f"Expected BTMBookmark, got {type(bm).__name__}.")
            _write_utf8_len_str(sw, bm.name, "bookmark.name")
            try:
                sw.write_u8(validate_int(bm.order, min_value=0, max_value=255, name="bookmark.order"))
                sw.write_u8(validate_int(bm.step, min_value=0, max_value=255, name="bookmark.step"))
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc

        if not isinstance(sub.key_signatures, list) or len(sub.key_signatures) > 255:
            raise FormatError(f"Subsong {s_idx} key_signatures must be a list of at most 255 entries.")
        sw.write_u8(len(sub.key_signatures))
        for ksig in sub.key_signatures:
            if not isinstance(ksig, BTMKeySignature):
                raise FormatError(f"Expected BTMKeySignature, got {type(ksig).__name__}.")
            try:
                sw.write_u8(validate_int(ksig.sig_type, min_value=0, max_value=255, name="key_signature.sig_type"))
                sw.write_u8(validate_int(ksig.order, min_value=0, max_value=255, name="key_signature.order"))
                sw.write_u8(validate_int(ksig.step, min_value=0, max_value=255, name="key_signature.step"))
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc

        for ch in range(expected_ch):
            tw = BinaryWriter()
            tw.write_u8(sub.n_orders - 1)
            for o in range(sub.n_orders):
                pat_i = sub.orders.get(o, ch)
                if not (0 <= pat_i < MAX_BTM_PATTERNS):
                    raise FormatError(f"Order pattern index {pat_i} out of range 0..255.")
                tw.write_u8(pat_i)
            try:
                fx_cols = validate_int(sub.effect_columns[ch], min_value=1, max_value=4, name="effect_columns[]")
            except (TypeError, ValueError) as exc:
                raise FormatError(str(exc)) from exc
            tw.write_u8(fx_cols - 1)

            bank = sub.tracks[ch]
            if not isinstance(bank, dict):
                raise FormatError(f"Expected dict for subsongs[{s_idx}].tracks[{ch}].")
            bank_items: list[tuple[int, Track]] = []
            for ptn_idx, tr in bank.items():
                try:
                    pid_v = validate_int(ptn_idx, min_value=0, max_value=255, name="pattern_idx")
                except (TypeError, ValueError) as exc:
                    raise FormatError(str(exc)) from exc
                if not isinstance(tr, Track):
                    raise FormatError(f"Expected Track at pattern {pid_v}, got {type(tr).__name__}.")
                if tr.n_rows > n_rows:
                    raise FormatError(
                        f"Subsong {s_idx} ch {ch} pattern {pid_v} has {tr.n_rows} rows (exceeds {n_rows})."
                    )
                bank_items.append((pid_v, tr))
            bank_items.sort(key=lambda pair: pair[0])
            for pid_v, tr in bank_items:
                pw = BinaryWriter()
                for row_idx, cell in tr.iter_nonempty():
                    if not isinstance(cell, Cell):
                        raise FormatError(f"Expected Cell at ({s_idx}, {ch}, {pid_v}, {row_idx}).")
                    ev_flag = 0
                    step_w = BinaryWriter()
                    if cell.note:
                        ev_flag |= 0x0001
                        step_w.write_i8(_encode_btm_note(cell.note))
                    if cell.instrument is not None:
                        ev_flag |= 0x0002
                        try:
                            step_w.write_u8(
                                validate_int(cell.instrument, min_value=0, max_value=127, name="cell.instrument")
                            )
                        except (TypeError, ValueError) as exc:
                            raise FormatError(str(exc)) from exc
                    if cell.volume is not None:
                        ev_flag |= 0x0004
                        try:
                            step_w.write_u8(validate_int(cell.volume, min_value=0, max_value=255, name="cell.volume"))
                        except (TypeError, ValueError) as exc:
                            raise FormatError(str(exc)) from exc
                    if not isinstance(cell.effects, (tuple, list)) or len(cell.effects) > 4:
                        raise FormatError("BambooTracker supports at most 4 effect columns per cell.")
                    for col_i, fx in enumerate(cell.effects):
                        if fx is None:
                            continue
                        if col_i >= fx_cols:
                            raise FormatError(
                                f"Cell at ({s_idx}, {ch}, {pid_v}, {row_idx}) has effect in column {col_i} "
                                f"beyond subsong.effect_columns[{ch}]={fx_cols}."
                            )
                        if not isinstance(fx, Effect):
                            raise FormatError(f"Expected Effect at column {col_i}, got {type(fx).__name__}.")
                        if not isinstance(fx.code, str) or len(fx.code) != 2 or not all(0x21 <= ord(c) <= 0x7E for c in fx.code):
                            raise FormatError(
                                f"BambooTracker effect code must be 2 printable non-space ASCII chars, got {fx.code!r}."
                            )
                        if fx.code != "--":
                            ev_flag |= 0x0008 << (col_i * 2)
                            step_w.write_bytes(fx.code.upper().encode("ascii"))
                        if fx.param is not None:
                            ev_flag |= 0x0010 << (col_i * 2)
                            try:
                                step_w.write_u8(validate_int(fx.param, min_value=0, max_value=255, name="fx.param"))
                            except (TypeError, ValueError) as exc:
                                raise FormatError(str(exc)) from exc
                    if ev_flag != 0:
                        pw.write_u8(row_idx)
                        pw.write_u16le(ev_flag)
                        pw.write_bytes(step_w.to_bytes())
                p_bytes = pw.to_bytes()
                if p_bytes:
                    tw.write_u8(pid_v)
                    tw.write_u32le(len(p_bytes) + 4)
                    tw.write_bytes(p_bytes)

            t_bytes = tw.to_bytes()
            sw.write_u8(ch)
            sw.write_u32le(len(t_bytes) + 4)
            sw.write_bytes(t_bytes)

        s_bytes = sw.to_bytes()
        song_w.write_u8(s_idx)
        song_w.write_u32le(len(s_bytes) + 4)
        song_w.write_bytes(s_bytes)

    _write_btm_section(body, b"SONG    ", song_w.to_bytes())

    # 6. Unknown/future pass-through sections
    for raw_sec in song.extra_sections:
        if not isinstance(raw_sec, BTMRawSection):
            raise FormatError(f"Expected BTMRawSection in extra_sections, got {type(raw_sec).__name__}.")
        if not isinstance(raw_sec.tag, bytes) or len(raw_sec.tag) != 8:
            raise FormatError("BTMRawSection.tag must be an 8-byte bytes object.")
        if not isinstance(raw_sec.payload, bytes):
            raise FormatError(f"Expected bytes for BTMRawSection.payload, got {type(raw_sec.payload).__name__}.")
        if raw_sec.tag in _KNOWN_SECTIONS:
            raise FormatError(f"extra_sections cannot duplicate built-in section tag {raw_sec.tag!r}.")
        _write_btm_section(body, raw_sec.tag, raw_sec.payload)

    body_bytes = body.to_bytes()
    out = BinaryWriter()
    out.write_bytes(BTM_MAGIC)
    out.write_u32le(8 + len(body_bytes))  # EOF offset relative to offset 16 (includes eof_ofs + version + body)
    out.write_u32le(BTM_LATEST_VERSION_BCD)
    out.write_bytes(body_bytes)
    return out.to_bytes()
