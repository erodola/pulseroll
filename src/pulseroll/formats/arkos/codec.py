"""Arkos Tracker 2/3 (``.aks``) XML + ZIP parser, serializer, and header prober."""

from __future__ import annotations

import base64
import binascii
import io
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import TYPE_CHECKING

from ... import _containers
from ..._binary import DEFAULT_MAX_DECOMPRESSED_BYTES
from ..._validation import note_to_semitone, semitone_to_note
from ...effects import Effect
from ...errors import FormatError
from ...probe import ProbeResult
from ...types import Cell, OrderMatrix, Track
from .effects import (
    ARKOS_MAX_EFFECT_COLUMNS,
    arkos_effect,
    decode_arkos_effect,
    decode_legacy_hex_value,
    effect_digit_count,
)
from .instruments import (
    ARKOS_DEFAULT_DIGIDRUM_NOTE,
    ARKOS_DEFAULT_PSG_FREQUENCY_HZ,
    ARKOS_DEFAULT_REPLAY_HZ,
    ArkosArpeggio,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPattern,
    ArkosPitchTable,
    ArkosPosition,
    ArkosPSGConfig,
    ArkosSampleData,
    ArkosSpecialTrack,
    ArkosSubsong,
)

if TYPE_CHECKING:
    from .song import ArkosSong

__all__ = [
    "AKS_AT3_NAMESPACE",
    "AKS_CANONICAL_VERSION",
    "dump_aks_bytes",
    "is_damaged_aks",
    "is_valid_aks",
    "load_aks_into",
    "probe_aks",
]

AKS_AT3_NAMESPACE: str = "https://www.julien-nevo.com/arkostracker/ArkosTrackerSong"
AKS_CANONICAL_VERSION: str = "3.0"

_MAX_SUBSONGS = 256
_MAX_PSGS_PER_SUBSONG = 32
_MAX_INSTRUMENTS = 1024
_MAX_EXPRESSIONS = 1024
_MAX_POSITIONS = 4096
_MAX_PATTERNS = 4096
_MAX_TRACKS = 65536
_MAX_TRACK_HEIGHT = 256
_MAX_SAMPLE_BYTES = 16 * 1024 * 1024

_UNSAFE_XML_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_AKS_NS_MARKER = b"ArkosTrackerSong"
_AKS_ROOT_RE = re.compile(rb"<\s*(?:aks:)?song(?:\s|>)", re.IGNORECASE)

_LEGACY_LINK_MAP: dict[str, str] = {
    "noSoftwareNoHardware": "noSoftwareNoHardware",
    "noSoftNoHard": "noSoftwareNoHardware",
    "softwareOnly": "softwareOnly",
    "softOnly": "softwareOnly",
    "hardwareOnly": "hardwareOnly",
    "hardOnly": "hardwareOnly",
    "softwareAndHardware": "softwareAndHardware",
    "softAndHard": "softwareAndHardware",
    "softwareToHardware": "softwareToHardware",
    "softToHard": "softwareToHardware",
    "hardwareToSoftware": "hardwareToSoftware",
    "hardToSoft": "hardwareToSoftware",
}


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _split_signed_arpeggio(value: int) -> tuple[int, int]:
    """Split a legacy signed semitone offset into ``(note_in_octave, octave)`` matching AT2/AT3."""
    if value >= 0:
        return value % 12, value // 12
    # Truncate toward zero like C++/Rust integer division
    q = -((-value) // 12)
    r = -((-value) % 12)
    return r, q


def _unwrap_if_zip(data: bytes, max_decompressed_bytes: int) -> tuple[bytes, bool]:
    """If ``data`` starts with ZIP magic, extract its single ``.aks`` XML member safely."""
    if len(data) >= 4 and data[:4] == b"PK\x03\x04":
        unwrapped = _containers.unwrap_bytes(
            data,
            filename="song.aks",
            max_decompressed_bytes=max_decompressed_bytes,
            known_extensions=(".aks",),
            item_label="Arkos Tracker song",
        )
        if unwrapped is None:
            raise FormatError("Corrupt ZIP-wrapped Arkos Tracker (.aks) archive.")
        return unwrapped.data, True
    return data, False


def _strip_bom_ws(data: bytes) -> bytes:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.lstrip(b" \t\r\n")


def _looks_like_aks_xml(data: bytes) -> bool:
    head = _strip_bom_ws(data[:4096])
    if not head.startswith(b"<"):
        return False
    if _AKS_ROOT_RE.search(head) is None:
        return False
    if _AKS_NS_MARKER in head:
        return True
    return b"formatVersion" in head and (
        b"subsongs" in head or b"fmInstruments" in head or b"instruments" in head
    )


def _reject_unsafe_xml(data: bytes) -> None:
    if _UNSAFE_XML_RE.search(data) is not None:
        raise FormatError("Arkos Tracker XML must not contain DOCTYPE or ENTITY declarations.")


def is_valid_aks(data: bytes) -> bool:
    """Return True if ``data`` is a structurally plausible Arkos Tracker 2/3 XML payload."""
    if not data or len(data) < 32:
        return False
    head = _strip_bom_ws(data[:4096])
    if not head.startswith(b"<"):
        return False
    if _UNSAFE_XML_RE.search(head) is not None:
        return False
    return _looks_like_aks_xml(data)


def is_damaged_aks(data: bytes) -> bool:
    """Return True if ``data`` carries Arkos Tracker XML markers even if truncated or malformed."""
    if not data:
        return False
    head = _strip_bom_ws(data[:4096])
    if not head.startswith(b"<"):
        return False
    if _AKS_NS_MARKER in head:
        return True
    if _AKS_ROOT_RE.search(head) is not None and (
        b"formatVersion" in head or b"aks:" in head or b"fmInstruments" in head
    ):
        return True
    return False


def _parse_int(text: str | None, default: int = 0) -> int:
    if text is None:
        return default
    s = text.strip()
    if not s:
        return default
    try:
        return int(s, 10)
    except ValueError:
        try:
            return int(float(s))
        except ValueError as exc:
            raise FormatError(f"Invalid integer value {text!r} in Arkos Tracker XML.") from exc


def _parse_float(text: str | None, default: float = 0.0) -> float:
    if text is None:
        return default
    s = text.strip()
    if not s:
        return default
    try:
        val = float(s)
    except ValueError as exc:
        raise FormatError(f"Invalid floating-point value {text!r} in Arkos Tracker XML.") from exc
    if not math.isfinite(val):
        raise FormatError(f"Non-finite floating-point value {text!r} in Arkos Tracker XML.")
    return val


def _parse_bool(text: str | None, default: bool = False) -> bool:
    if text is None:
        return default
    s = text.strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no"):
        return False
    return default


def _parse_xml_root(raw: bytes, max_decompressed_bytes: int) -> tuple[ET.Element, bool]:
    xml_bytes, was_zip = _unwrap_if_zip(raw, max_decompressed_bytes)
    if len(xml_bytes) > max_decompressed_bytes:
        raise FormatError(
            f"Arkos Tracker XML exceeds maximum allowed size ({max_decompressed_bytes} bytes)."
        )
    if not xml_bytes.strip():
        raise FormatError("Arkos Tracker file is empty.")
    _reject_unsafe_xml(xml_bytes)
    try:
        root = ET.fromstring(xml_bytes)
    except (ET.ParseError, UnicodeDecodeError, ValueError) as exc:
        raise FormatError(f"Malformed Arkos Tracker XML: {exc}") from exc
    if _strip_ns(root.tag) != "song":
        raise FormatError(f"Expected Arkos Tracker <song> root element, got <{_strip_ns(root.tag)}>.")
    return root, was_zip


def _parse_instrument_cell(el: ET.Element) -> ArkosInstrumentCell:
    volume = 0
    noise = 0
    primary_period = 0
    primary_arp_note = 0
    primary_arp_oct = 0
    primary_pitch = 0
    link = "noSoftwareNoHardware"
    ratio = 4
    hw_env = 8
    secondary_period = 0
    secondary_arp_note = 0
    secondary_arp_oct = 0
    secondary_pitch = 0
    is_retrig = False

    for child in el:
        tag = _strip_ns(child.tag)
        txt = child.text
        if tag == "volume":
            volume = max(0, min(15, _parse_int(txt, 0)))
        elif tag == "noise":
            noise = max(0, min(31, _parse_int(txt, 0)))
        elif tag in ("primaryPeriod", "softwarePeriod"):
            primary_period = max(-65535, min(65535, _parse_int(txt, 0)))
        elif tag == "primaryArpeggioNoteInOctave":
            primary_arp_note = max(-12, min(12, _parse_int(txt, 0)))
        elif tag == "primaryArpeggioOctave":
            primary_arp_oct = max(-16, min(16, _parse_int(txt, 0)))
        elif tag == "softwareArpeggio":
            n, o = _split_signed_arpeggio(_parse_int(txt, 0))
            primary_arp_note = max(-12, min(12, n))
            primary_arp_oct = max(-16, min(16, o))
        elif tag in ("primaryPitch", "softwarePitch"):
            primary_pitch = max(-65535, min(65535, _parse_int(txt, 0)))
        elif tag == "link":
            link = _LEGACY_LINK_MAP.get((txt or "").strip(), "noSoftwareNoHardware")
        elif tag == "ratio":
            ratio = max(0, min(15, _parse_int(txt, 4)))
        elif tag in ("hardwareEnvelope", "hardwareCurve"):
            hw_env = max(0, min(15, _parse_int(txt, 8)))
        elif tag in ("secondaryPeriod", "hardwarePeriod"):
            secondary_period = max(-65535, min(65535, _parse_int(txt, 0)))
        elif tag == "secondaryArpeggioNoteInOctave":
            secondary_arp_note = max(-12, min(12, _parse_int(txt, 0)))
        elif tag == "secondaryArpeggioOctave":
            secondary_arp_oct = max(-16, min(16, _parse_int(txt, 0)))
        elif tag == "hardwareArpeggio":
            n, o = _split_signed_arpeggio(_parse_int(txt, 0))
            secondary_arp_note = max(-12, min(12, n))
            secondary_arp_oct = max(-16, min(16, o))
        elif tag in ("secondaryPitch", "hardwarePitch"):
            secondary_pitch = max(-65535, min(65535, _parse_int(txt, 0)))
        elif tag == "isRetrig":
            is_retrig = _parse_bool(txt, False)

    return ArkosInstrumentCell(
        volume=volume,
        noise=noise,
        primary_period=primary_period,
        primary_arpeggio_note_in_octave=primary_arp_note,
        primary_arpeggio_octave=primary_arp_oct,
        primary_pitch=primary_pitch,
        link=link,
        ratio=ratio,
        hardware_envelope=hw_env,
        secondary_period=secondary_period,
        secondary_arpeggio_note_in_octave=secondary_arp_note,
        secondary_arpeggio_octave=secondary_arp_oct,
        secondary_pitch=secondary_pitch,
        is_retrig=is_retrig,
    )


def _parse_instrument(el: ET.Element, *, is_legacy: bool) -> tuple[int | None, ArkosInstrument]:
    number: int | None = None
    name = ""
    color_argb = 0xFFC0C0C0
    itype = "psg"
    speed = 0
    is_retrig = False
    loop_start = 0
    end_idx = 0
    is_looping = False
    is_sfx_exported = True
    cells: list[ArkosInstrumentCell] = []

    # Optional digi/sample fields
    sample_freq = 44_100
    sample_amp = 1.0
    sample_orig_file = ""
    sample_digi_note = ARKOS_DEFAULT_DIGIDRUM_NOTE
    sample_pcm = b""
    has_sample_data = False

    if _strip_ns(el.tag) == "sampleInstrument":
        itype = "digi"

    for child in el:
        tag = _strip_ns(child.tag)
        txt = child.text
        if tag == "number":
            number = _parse_int(txt, 0)
        elif tag in ("name", "title"):
            name = txt or ""
        elif tag == "colorArgb":
            color_argb = _parse_int(txt, 0xFFC0C0C0) & 0xFFFFFFFF
        elif tag == "type":
            raw_t = (txt or "psg").strip().lower()
            itype = "digi" if raw_t in ("digi", "sample") else "psg"
        elif tag == "speed":
            speed = max(0, min(255, _parse_int(txt, 0)))
        elif tag == "isRetrig":
            is_retrig = _parse_bool(txt, False)
        elif tag == "loopStartIndex":
            loop_start = max(0, _parse_int(txt, 0))
        elif tag == "endIndex":
            end_idx = max(0, _parse_int(txt, 0))
        elif tag == "isLooping":
            is_looping = _parse_bool(txt, False)
        elif tag == "isSfxExported":
            is_sfx_exported = _parse_bool(txt, True)
        elif tag == "cells":
            for cell_el in child:
                if _strip_ns(cell_el.tag) in ("cell", "fmInstrumentCell"):
                    cells.append(_parse_instrument_cell(cell_el))
        elif tag == "fmInstrumentCell":
            cells.append(_parse_instrument_cell(child))
        elif tag == "frequencyHz":
            sample_freq = max(1, min(1_000_000, _parse_int(txt, 44_100)))
        elif tag == "amplificationRatio":
            sample_amp = max(0.0, min(1000.0, _parse_float(txt, 1.0)))
        elif tag == "originalFilename":
            sample_orig_file = txt or ""
        elif tag == "digiNote":
            sample_digi_note = max(0, min(127, _parse_int(txt, ARKOS_DEFAULT_DIGIDRUM_NOTE)))
        elif tag in ("sampleUnsigned8BitsBase64", "data"):
            b64 = "".join((txt or "").split())
            if b64:
                # Base64 expands 3 bytes to 4 chars
                if (len(b64) * 3) // 4 > _MAX_SAMPLE_BYTES:
                    raise FormatError(
                        f"Arkos digi instrument sample exceeds maximum allowed size ({_MAX_SAMPLE_BYTES} bytes)."
                    )
                try:
                    sample_pcm = base64.b64decode(b64, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise FormatError(f"Invalid base64 sample data in Arkos instrument {name!r}: {exc}") from exc
                if len(sample_pcm) > _MAX_SAMPLE_BYTES:
                    raise FormatError(
                        f"Arkos digi instrument sample exceeds maximum allowed size ({_MAX_SAMPLE_BYTES} bytes)."
                    )
                has_sample_data = True
        elif tag == "autoSpread":
            # UI-only AT3 envelope auto-spread metadata; ignore cleanly
            continue

    sample_obj: ArkosSampleData | None = None
    if itype == "digi" or has_sample_data:
        itype = "digi"
        sample_obj = ArkosSampleData(
            frequency_hz=sample_freq,
            amplification_ratio=sample_amp,
            original_filename=sample_orig_file,
            loop_start_index=loop_start,
            end_index=end_idx if end_idx > 0 or not sample_pcm else max(0, len(sample_pcm) - 1),
            is_looping=is_looping,
            digidrum_note=sample_digi_note,
            pcm_u8=sample_pcm,
        )
    elif is_legacy and not cells:
        cells.append(ArkosInstrumentCell())

    inst = ArkosInstrument(
        name=name,
        instrument_type=itype,
        color_argb=color_argb,
        speed=speed,
        is_retrig=is_retrig,
        loop_start_index=loop_start,
        end_index=end_idx,
        is_looping=is_looping,
        is_sfx_exported=is_sfx_exported,
        cells=cells,
        sample=sample_obj,
    )
    return number, inst


def _parse_arpeggio(el: ET.Element) -> tuple[int | None, ArkosArpeggio]:
    index: int | None = None
    name = ""
    speed = 0
    shift = 0
    loop_start = 0
    end_idx = 0
    values: list[int] = []

    for child in el:
        tag = _strip_ns(child.tag)
        txt = child.text
        if tag == "index":
            index = _parse_int(txt, 0)
        elif tag == "name":
            name = txt or ""
        elif tag == "speed":
            speed = max(0, min(255, _parse_int(txt, 0)))
        elif tag == "shift":
            shift = max(0, min(255, _parse_int(txt, 0)))
        elif tag == "loopStartIndex":
            loop_start = max(0, _parse_int(txt, 0))
        elif tag == "endIndex":
            end_idx = max(0, _parse_int(txt, 0))
        elif tag == "values":
            for v_el in child:
                if _strip_ns(v_el.tag) == "value":
                    values.append(max(-128, min(127, _parse_int(v_el.text, 0))))
        elif tag == "value":
            values.append(max(-128, min(127, _parse_int(txt, 0))))
        elif tag == "arpeggioCell":
            note_val = 0
            oct_val = 0
            for c in child:
                ct = _strip_ns(c.tag)
                if ct == "note":
                    note_val = _parse_int(c.text, 0)
                elif ct == "octave":
                    oct_val = _parse_int(c.text, 0)
            values.append(max(-128, min(127, oct_val * 12 + note_val)))

    if not values:
        values = [0]
    return index, ArkosArpeggio(
        name=name,
        speed=speed,
        shift=shift,
        loop_start_index=loop_start,
        end_index=end_idx,
        values=values,
    )


def _parse_pitch_table(el: ET.Element) -> tuple[int | None, ArkosPitchTable]:
    index: int | None = None
    name = ""
    speed = 0
    shift = 0
    loop_start = 0
    end_idx = 0
    values: list[int] = []

    for child in el:
        tag = _strip_ns(child.tag)
        txt = child.text
        if tag == "index":
            index = _parse_int(txt, 0)
        elif tag == "name":
            name = txt or ""
        elif tag == "speed":
            speed = max(0, min(255, _parse_int(txt, 0)))
        elif tag == "shift":
            shift = max(0, min(255, _parse_int(txt, 0)))
        elif tag == "loopStartIndex":
            loop_start = max(0, _parse_int(txt, 0))
        elif tag == "endIndex":
            end_idx = max(0, _parse_int(txt, 0))
        elif tag == "values":
            for v_el in child:
                if _strip_ns(v_el.tag) == "value":
                    values.append(max(-32768, min(32767, _parse_int(v_el.text, 0))))
        elif tag == "value":
            values.append(max(-32768, min(32767, _parse_int(txt, 0))))

    if not values:
        values = [0]
    return index, ArkosPitchTable(
        name=name,
        speed=speed,
        shift=shift,
        loop_start_index=loop_start,
        end_index=end_idx,
        values=values,
    )


def _parse_psg(el: ET.Element, *, is_legacy: bool) -> ArkosPSGConfig:
    psg_type: str | None = None
    freq_hz = ARKOS_DEFAULT_PSG_FREQUENCY_HZ
    ref_hz = 440.0
    sample_hz = 11_025
    mix = "ABC"
    for child in el:
        tag = _strip_ns(child.tag)
        txt = child.text
        if tag == "type":
            t = (txt or "ym").strip().lower()
            psg_type = "ay" if t == "ay" else "ym"
        elif tag in ("frequencyHz", "psgFrequency"):
            freq_hz = max(1, min(100_000_000, _parse_int(txt, ARKOS_DEFAULT_PSG_FREQUENCY_HZ)))
        elif tag in ("referenceFrequencyHz", "referenceFrequency"):
            ref_hz = max(1.0, min(100_000.0, _parse_float(txt, 440.0)))
        elif tag in ("samplePlayerFrequencyHz", "samplePlayerFrequency"):
            sample_hz = max(1, min(1_000_000, _parse_int(txt, 11_025)))
        elif tag == "mixingOutput":
            m = (txt or "ABC").strip().upper()
            if m in ("ABC", "ACB", "BAC", "BCA", "CAB", "CBA"):
                mix = m
    if psg_type is None:
        if is_legacy and freq_hz in (1_000_000, 1_773_400, 1_750_000):
            psg_type = "ay"
        else:
            psg_type = "ym"
    return ArkosPSGConfig(
        psg_type=psg_type,
        frequency_hz=freq_hz,
        reference_frequency_hz=ref_hz,
        sample_player_frequency_hz=sample_hz,
        mixing_output=mix,
    )


def _parse_special_track(el: ET.Element) -> ArkosSpecialTrack:
    idx = 0
    cells: dict[int, int] = {}
    for child in el:
        tag = _strip_ns(child.tag)
        if tag in ("index", "number"):
            idx = max(0, _parse_int(child.text, 0))
        elif tag in ("cell", "speedCell", "eventCell"):
            row = 0
            val = 0
            for c in child:
                ct = _strip_ns(c.tag)
                if ct == "index":
                    row = _parse_int(c.text, 0)
                elif ct == "value":
                    val = _parse_int(c.text, 0)
            if 0 <= row < _MAX_TRACK_HEIGHT:
                cells[row] = max(0, min(255, val))
    return ArkosSpecialTrack(index=idx, cells=cells)


def _parse_effect(
    el: ET.Element,
    *,
    is_legacy: bool,
    legacy_arp_map: dict[int, int],
    legacy_pitch_map: dict[int, int],
) -> tuple[int, Effect | None]:
    col_idx = 0
    ename = ""
    raw_logical: int | None = None
    raw_hex: int | None = None

    for child in el:
        tag = _strip_ns(child.tag)
        txt = (child.text or "").strip()
        if tag == "index":
            col_idx = max(0, _parse_int(txt, 0))
        elif tag in ("name", "effect"):
            ename = txt
        elif tag == "logicalValue":
            raw_logical = _parse_int(txt, 0)
        elif tag == "hexValue":
            hex_s = txt[1:] if txt.startswith("#") else txt
            if hex_s:
                try:
                    raw_hex = int(hex_s, 16)
                except ValueError as exc:
                    raise FormatError(f"Invalid hex effect value {txt!r} in Arkos Tracker XML.") from exc

    if not ename or ename == "noEffect" or effect_digit_count(ename) == 0:
        return col_idx, None

    if raw_logical is not None:
        val = raw_logical
    elif raw_hex is not None:
        val = decode_legacy_hex_value(ename, raw_hex) if is_legacy else raw_hex
        if is_legacy and val > 0:
            if ename == "arpeggioTable" and val in legacy_arp_map:
                val = legacy_arp_map[val]
            elif ename == "pitchTable" and val in legacy_pitch_map:
                val = legacy_pitch_map[val]
    else:
        val = 0

    digits = effect_digit_count(ename)
    max_val = (1 << (digits * 4)) - 1
    val = max(0, min(max_val, val))
    return col_idx, arkos_effect(ename, val)


def _parse_track(
    el: ET.Element,
    *,
    is_legacy: bool,
    legacy_inst_map: dict[int, int],
    legacy_arp_map: dict[int, int],
    legacy_pitch_map: dict[int, int],
) -> tuple[int, dict[int, Cell]]:
    track_idx = 0
    cell_map: dict[int, Cell] = {}

    for child in el:
        tag = _strip_ns(child.tag)
        if tag in ("index", "number"):
            track_idx = max(0, _parse_int(child.text, 0))
        elif tag == "cell":
            row_idx = 0
            note_val: int | None = None
            inst_val: int | None = None
            fx_slots: dict[int, Effect] = {}
            for c in child:
                ct = _strip_ns(c.tag)
                if ct == "index":
                    row_idx = _parse_int(c.text, 0)
                elif ct == "note":
                    note_val = _parse_int(c.text, -1)
                elif ct == "instrument":
                    inst_val = _parse_int(c.text, -1)
                elif ct in ("effect", "effectAndValue"):
                    col, fx = _parse_effect(
                        c,
                        is_legacy=is_legacy,
                        legacy_arp_map=legacy_arp_map,
                        legacy_pitch_map=legacy_pitch_map,
                    )
                    if fx is not None and 0 <= col < ARKOS_MAX_EFFECT_COLUMNS:
                        fx_slots[col] = fx

            if not (0 <= row_idx < _MAX_TRACK_HEIGHT):
                continue

            note_str = ""
            out_inst: int | None = None
            if inst_val is not None and inst_val == 0:
                # Arkos Tracker uses instrument 0 (with a placeholder note) for RST / note-off
                note_str = "OFF"
                out_inst = None
            else:
                if note_val is not None and 0 <= note_val <= 127:
                    note_str = semitone_to_note(note_val)
                if inst_val is not None and inst_val > 0:
                    if is_legacy and inst_val in legacy_inst_map:
                        out_inst = legacy_inst_map[inst_val]
                    else:
                        out_inst = inst_val

            effects: tuple[Effect, ...] = ()
            if fx_slots:
                effects = tuple(fx_slots[k] for k in sorted(fx_slots))

            if note_str or out_inst is not None or effects:
                cell_map[row_idx] = Cell(note=note_str, instrument=out_inst, effects=effects)

    return track_idx, cell_map


def _parse_subsong(
    el: ET.Element,
    *,
    is_legacy: bool,
    legacy_inst_map: dict[int, int],
    legacy_arp_map: dict[int, int],
    legacy_pitch_map: dict[int, int],
) -> ArkosSubsong:
    title = "Main"
    initial_speed = 6
    end_pos = 0
    loop_start = 0
    replay_hz = ARKOS_DEFAULT_REPLAY_HZ
    digi_ch = 0
    hl1 = 4
    hl2 = 4
    psgs: list[ArkosPSGConfig] = []
    positions: list[ArkosPosition] = []
    patterns: list[ArkosPattern] = []
    raw_tracks: dict[int, dict[int, Cell]] = {}
    speed_tracks: dict[int, ArkosSpecialTrack] = {}
    event_tracks: dict[int, ArkosSpecialTrack] = {}

    for child in el:
        tag = _strip_ns(child.tag)
        txt = child.text
        if tag == "title":
            title = txt or ""
        elif tag == "initialSpeed":
            initial_speed = max(1, min(255, _parse_int(txt, 6)))
        elif tag in ("endPosition", "endIndex"):
            end_pos = max(0, _parse_int(txt, 0))
        elif tag in ("loopStartPosition", "loopStartIndex"):
            loop_start = max(0, _parse_int(txt, 0))
        elif tag in ("replayFrequencyHz", "replayFrequency"):
            replay_hz = max(1.0, min(1000.0, _parse_float(txt, ARKOS_DEFAULT_REPLAY_HZ)))
        elif tag == "digiChannel":
            digi_ch = max(0, _parse_int(txt, 0))
        elif tag == "highlightSpacing":
            hl1 = max(1, min(256, _parse_int(txt, 4)))
        elif tag == "secondaryHighlight":
            hl2 = max(1, min(256, _parse_int(txt, 4)))
        elif tag == "psgs":
            for psg_el in child:
                if _strip_ns(psg_el.tag) == "psg":
                    if len(psgs) >= _MAX_PSGS_PER_SUBSONG:
                        raise FormatError(f"Arkos subsong exceeds maximum PSG count ({_MAX_PSGS_PER_SUBSONG}).")
                    psgs.append(_parse_psg(psg_el, is_legacy=is_legacy))
        elif tag == "psgMetadata":
            if len(psgs) >= _MAX_PSGS_PER_SUBSONG:
                raise FormatError(f"Arkos subsong exceeds maximum PSG count ({_MAX_PSGS_PER_SUBSONG}).")
            psgs.append(_parse_psg(child, is_legacy=True))
        elif tag == "positions":
            for pos_el in child:
                if _strip_ns(pos_el.tag) != "position":
                    continue
                if len(positions) >= _MAX_POSITIONS:
                    raise FormatError(f"Arkos subsong exceeds maximum position count ({_MAX_POSITIONS}).")
                pat_idx = 0
                height = 64
                marker_name = ""
                marker_color = 0xFF808080
                transps: list[int] = []
                for pc in pos_el:
                    pt = _strip_ns(pc.tag)
                    if pt == "patternIndex":
                        pat_idx = max(0, _parse_int(pc.text, 0))
                    elif pt == "height":
                        height = max(1, min(_MAX_TRACK_HEIGHT, _parse_int(pc.text, 64)))
                    elif pt == "markerName":
                        marker_name = pc.text or ""
                    elif pt == "markerColor":
                        marker_color = _parse_int(pc.text, 0xFF808080) & 0xFFFFFFFF
                    elif pt == "transpositions":
                        for tr_el in pc:
                            if _strip_ns(tr_el.tag) == "transposition":
                                transps.append(max(-128, min(127, _parse_int(tr_el.text, 0))))
                positions.append(
                    ArkosPosition(
                        pattern_index=pat_idx,
                        height=height,
                        marker_name=marker_name,
                        marker_color=marker_color,
                        transpositions=transps,
                    )
                )
        elif tag == "patterns":
            for pat_el in child:
                if _strip_ns(pat_el.tag) != "pattern":
                    continue
                if len(patterns) >= _MAX_PATTERNS:
                    raise FormatError(f"Arkos subsong exceeds maximum pattern count ({_MAX_PATTERNS}).")
                track_indexes: list[int] = []
                transpositions: list[int] = []
                height = 64
                speed_idx = 0
                event_idx = 0
                color_argb = 0xFF808080

                for pc in pat_el:
                    pt = _strip_ns(pc.tag)
                    if pt == "trackIndexes":
                        for ti_el in pc:
                            if _strip_ns(ti_el.tag) == "trackIndex":
                                track_indexes.append(max(0, _parse_int(ti_el.text, 0)))
                    elif pt == "patternCell":
                        tnum = 0
                        trsp = 0
                        for pcc in pc:
                            pct = _strip_ns(pcc.tag)
                            if pct in ("trackNumber", "trackIndex"):
                                tnum = max(0, _parse_int(pcc.text, 0))
                            elif pct == "transposition":
                                trsp = max(-128, min(127, _parse_int(pcc.text, 0)))
                        track_indexes.append(tnum)
                        transpositions.append(trsp)
                    elif pt == "height":
                        height = max(1, min(_MAX_TRACK_HEIGHT, _parse_int(pc.text, 64)))
                    elif pt == "speedTrackIndex":
                        for sc in pc:
                            if _strip_ns(sc.tag) in ("trackIndex", "speedTrackNumber"):
                                speed_idx = max(0, _parse_int(sc.text, 0))
                    elif pt == "eventTrackIndex":
                        for ec in pc:
                            if _strip_ns(ec.tag) in ("trackIndex", "eventTrackNumber"):
                                event_idx = max(0, _parse_int(ec.text, 0))
                    elif pt == "speedTrackNumber":
                        speed_idx = max(0, _parse_int(pc.text, 0))
                    elif pt == "eventTrackNumber":
                        event_idx = max(0, _parse_int(pc.text, 0))
                    elif pt == "colorArgb":
                        color_argb = _parse_int(pc.text, 0xFF808080) & 0xFFFFFFFF

                pat_idx = len(patterns)
                patterns.append(
                    ArkosPattern(
                        track_indexes=track_indexes,
                        speed_track_index=speed_idx,
                        event_track_index=event_idx,
                        color_argb=color_argb,
                    )
                )
                if is_legacy:
                    if len(positions) >= _MAX_POSITIONS:
                        raise FormatError(f"Arkos subsong exceeds maximum position count ({_MAX_POSITIONS}).")
                    positions.append(
                        ArkosPosition(
                            pattern_index=pat_idx,
                            height=height,
                            marker_name="",
                            marker_color=color_argb,
                            transpositions=transpositions,
                        )
                    )
        elif tag == "tracks":
            for tr_el in child:
                if _strip_ns(tr_el.tag) != "track":
                    continue
                if len(raw_tracks) >= _MAX_TRACKS:
                    raise FormatError(f"Arkos subsong exceeds maximum track count ({_MAX_TRACKS}).")
                t_idx, cell_map = _parse_track(
                    tr_el,
                    is_legacy=is_legacy,
                    legacy_inst_map=legacy_inst_map,
                    legacy_arp_map=legacy_arp_map,
                    legacy_pitch_map=legacy_pitch_map,
                )
                raw_tracks[t_idx] = cell_map
        elif tag == "speedTracks":
            for st_el in child:
                if _strip_ns(st_el.tag) == "speedTrack":
                    st = _parse_special_track(st_el)
                    if st.cells:
                        speed_tracks[st.index] = st
        elif tag == "eventTracks":
            for et_el in child:
                if _strip_ns(et_el.tag) == "eventTrack":
                    et = _parse_special_track(et_el)
                    if et.cells:
                        event_tracks[et.index] = et

    if not psgs:
        psgs = [ArkosPSGConfig.atari_st()]
    n_channels = 3 * len(psgs)
    digi_ch = min(digi_ch, n_channels - 1)

    if not patterns:
        patterns = [ArkosPattern(track_indexes=[0] * n_channels)]
    if not positions:
        positions = [ArkosPosition(pattern_index=0, height=64, transpositions=[0] * n_channels)]

    # Normalize pattern track widths and position transposition widths
    for pat in patterns:
        if len(pat.track_indexes) < n_channels:
            pat.track_indexes.extend([0] * (n_channels - len(pat.track_indexes)))
        elif len(pat.track_indexes) > n_channels:
            pat.track_indexes = pat.track_indexes[:n_channels]

    # Canonicalize patterns to those referenced by positions (deduplicated in first-use order)
    canon_patterns: list[ArkosPattern] = []
    pat_key_map: dict[tuple[tuple[int, ...], int, int, int], int] = {}
    max_height = 1
    order_rows: list[list[int]] = []
    for pos in positions:
        if pos.pattern_index >= len(patterns):
            raise FormatError(
                f"Arkos position references out-of-range pattern index {pos.pattern_index} "
                f"(subsong has {len(patterns)} patterns)."
            )
        if len(pos.transpositions) < n_channels:
            pos.transpositions.extend([0] * (n_channels - len(pos.transpositions)))
        elif len(pos.transpositions) > n_channels:
            pos.transpositions = pos.transpositions[:n_channels]
        orig_pat = patterns[pos.pattern_index]
        pkey = (
            tuple(orig_pat.track_indexes),
            orig_pat.speed_track_index,
            orig_pat.event_track_index,
            orig_pat.color_argb,
        )
        if pkey not in pat_key_map:
            pat_key_map[pkey] = len(canon_patterns)
            canon_patterns.append(
                ArkosPattern(
                    track_indexes=list(orig_pat.track_indexes),
                    speed_track_index=orig_pat.speed_track_index,
                    event_track_index=orig_pat.event_track_index,
                    color_argb=orig_pat.color_argb,
                )
            )
        pos.pattern_index = pat_key_map[pkey]
        max_height = max(max_height, pos.height)
        order_rows.append(list(orig_pat.track_indexes))
    patterns = canon_patterns

    n_positions = len(positions)
    end_pos = min(end_pos, n_positions - 1) if n_positions > 0 else 0
    loop_start = min(loop_start, end_pos) if n_positions > 0 else 0

    sub = ArkosSubsong(
        name=title,
        psgs=psgs,
        initial_speed=initial_speed,
        replay_frequency_hz=replay_hz,
        loop_start_position=loop_start,
        end_position=end_pos,
        digi_channel=digi_ch,
        highlight_spacing=hl1,
        secondary_highlight=hl2,
        n_rows=max_height,
        positions=positions,
        patterns=patterns,
        speed_tracks=speed_tracks,
        event_tracks=event_tracks,
    )
    sub.orders = OrderMatrix(
        n_channels,
        order_rows,
        transposes=[list(pos.transpositions) for pos in positions],
        supports_transposes=True,
    )

    # Compute the maximum height each (channel, track_idx) is played at
    track_heights: dict[tuple[int, int], int] = {}
    for pos_idx, row in enumerate(order_rows):
        h = positions[pos_idx].height
        for ch, tidx in enumerate(row):
            prev = track_heights.get((ch, tidx), 0)
            if h > prev:
                track_heights[(ch, tidx)] = h

    for (ch, tidx), h in track_heights.items():
        cells = raw_tracks.get(tidx, {})
        max_cell_row = max(cells.keys(), default=-1)
        tr_rows = max(h, max_cell_row + 1)
        filtered = {r: c for r, c in cells.items() if r < tr_rows}
        sub.tracks[ch][tidx] = Track._from_cells(tr_rows, filtered)

    return sub


def load_aks_into(
    song: ArkosSong,
    raw: bytes,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> None:
    """Parse an Arkos Tracker 2/3 ``.aks`` payload (plain XML or ZIP) into ``song``."""
    root, _was_zip = _parse_xml_root(raw, max_decompressed_bytes)

    format_version = ""
    title = ""
    author = ""
    composer = ""
    comment = ""
    creation_date = ""
    modification_date = ""

    for child in root:
        tag = _strip_ns(child.tag)
        if tag == "formatVersion":
            format_version = (child.text or "").strip()
        elif tag == "title":
            title = child.text or ""
        elif tag == "author":
            author = child.text or ""
        elif tag == "composer":
            composer = child.text or ""
        elif tag == "comment":
            comment = child.text or ""
        elif tag in ("creationDate", "creationDateMs"):
            creation_date = (child.text or "").strip()
        elif tag in ("modificationDate", "modificationDateMs"):
            modification_date = (child.text or "").strip()

    is_legacy = format_version.startswith("1") or any(
        _strip_ns(c.tag) in ("fmInstruments", "pitchs") for c in root
    )

    instruments: list[ArkosInstrument] = []
    arpeggios: list[ArkosArpeggio] = []
    pitch_tables: list[ArkosPitchTable] = []
    legacy_inst_map: dict[int, int] = {}
    legacy_arp_map: dict[int, int] = {}
    legacy_pitch_map: dict[int, int] = {}

    if is_legacy:
        instruments.append(ArkosInstrument.empty())
        arpeggios.append(ArkosArpeggio.empty())
        pitch_tables.append(ArkosPitchTable.empty())

    for child in root:
        tag = _strip_ns(child.tag)
        if tag in ("instruments", "fmInstruments", "sampleInstruments"):
            for inst_el in child:
                itag = _strip_ns(inst_el.tag)
                if itag not in ("instrument", "fmInstrument", "sampleInstrument"):
                    continue
                if len(instruments) >= _MAX_INSTRUMENTS:
                    raise FormatError(f"Arkos song exceeds maximum instrument count ({_MAX_INSTRUMENTS}).")
                num, inst = _parse_instrument(inst_el, is_legacy=is_legacy)
                slot = len(instruments)
                if is_legacy and num is not None and num > 0:
                    legacy_inst_map[num] = slot
                instruments.append(inst)
        elif tag == "arpeggios":
            for arp_el in child:
                if _strip_ns(arp_el.tag) not in ("expression", "arpeggio"):
                    continue
                if len(arpeggios) >= _MAX_EXPRESSIONS:
                    raise FormatError(f"Arkos song exceeds maximum arpeggio table count ({_MAX_EXPRESSIONS}).")
                idx, arp = _parse_arpeggio(arp_el)
                slot = len(arpeggios)
                if is_legacy and idx is not None and idx > 0:
                    legacy_arp_map[idx] = slot
                arpeggios.append(arp)
        elif tag in ("pitches", "pitchs", "pitchTables"):
            for pt_el in child:
                if _strip_ns(pt_el.tag) not in ("expression", "pitch"):
                    continue
                if len(pitch_tables) >= _MAX_EXPRESSIONS:
                    raise FormatError(f"Arkos song exceeds maximum pitch table count ({_MAX_EXPRESSIONS}).")
                idx, pt = _parse_pitch_table(pt_el)
                slot = len(pitch_tables)
                if is_legacy and idx is not None and idx > 0:
                    legacy_pitch_map[idx] = slot
                pitch_tables.append(pt)

    if not instruments:
        instruments.append(ArkosInstrument.empty())
    if not arpeggios:
        arpeggios.append(ArkosArpeggio.empty())
    if not pitch_tables:
        pitch_tables.append(ArkosPitchTable.empty())

    subsongs: list[ArkosSubsong] = []
    for child in root:
        if _strip_ns(child.tag) == "subsongs":
            for sub_el in child:
                if _strip_ns(sub_el.tag) != "subsong":
                    continue
                if len(subsongs) >= _MAX_SUBSONGS:
                    raise FormatError(f"Arkos song exceeds maximum subsong count ({_MAX_SUBSONGS}).")
                subsongs.append(
                    _parse_subsong(
                        sub_el,
                        is_legacy=is_legacy,
                        legacy_inst_map=legacy_inst_map,
                        legacy_arp_map=legacy_arp_map,
                        legacy_pitch_map=legacy_pitch_map,
                    )
                )

    if not subsongs:
        raise FormatError("Arkos Tracker song contains no <subsong> definitions.")

    song._source_format_version = format_version or ("1.0" if is_legacy else AKS_CANONICAL_VERSION)
    song.title = title
    song.author = author
    song._composer = composer
    song._comment = comment
    song._creation_date = creation_date
    song._modification_date = modification_date
    song.instruments = instruments
    song._arpeggios = arpeggios
    song._pitch_tables = pitch_tables
    song.subsongs = list(subsongs)
    song._current_subsong = 0
    song._refresh_system_label()


def probe_aks(path: str, data: bytes) -> ProbeResult:
    """Inspect an Arkos Tracker 2/3 ``.aks`` payload without constructing full track objects."""
    try:
        root, was_zip = _parse_xml_root(data, DEFAULT_MAX_DECOMPRESSED_BYTES)
    except FormatError as exc:
        return ProbeResult(
            path=path,
            detected_format="arkos",
            supported=False,
            loader="ArkosSong",
            warnings=(),
            errors=(str(exc),),
            metadata={},
        )

    fmt_ver = ""
    title = ""
    author = ""
    composer = ""
    inst_count = 0
    sub_count = 0
    psg_count = 0
    replay_hz = ARKOS_DEFAULT_REPLAY_HZ
    is_legacy = False

    for child in root:
        tag = _strip_ns(child.tag)
        if tag == "formatVersion":
            fmt_ver = (child.text or "").strip()
            if fmt_ver.startswith("1"):
                is_legacy = True
        elif tag == "title":
            title = child.text or ""
        elif tag == "author":
            author = child.text or ""
        elif tag == "composer":
            composer = child.text or ""
        elif tag in ("instruments", "fmInstruments", "sampleInstruments"):
            if tag == "fmInstruments":
                is_legacy = True
            inst_count += sum(
                1 for c in child if _strip_ns(c.tag) in ("instrument", "fmInstrument", "sampleInstrument")
            )
        elif tag == "subsongs":
            for sub_el in child:
                if _strip_ns(sub_el.tag) != "subsong":
                    continue
                sub_count += 1
                if sub_count == 1:
                    sub_psgs = 0
                    for sc in sub_el:
                        st = _strip_ns(sc.tag)
                        if st == "psgs":
                            sub_psgs += sum(1 for p in sc if _strip_ns(p.tag) == "psg")
                        elif st == "psgMetadata":
                            sub_psgs += 1
                        elif st in ("replayFrequencyHz", "replayFrequency"):
                            try:
                                replay_hz = _parse_float(sc.text, ARKOS_DEFAULT_REPLAY_HZ)
                            except FormatError:
                                pass
                    psg_count = max(1, sub_psgs)

    if sub_count == 0:
        return ProbeResult(
            path=path,
            detected_format="arkos",
            supported=False,
            loader="ArkosSong",
            warnings=(),
            errors=("Arkos Tracker song contains no <subsong> definitions.",),
            metadata={"format_version": fmt_ver},
        )

    meta: dict[str, object] = {
        "format_version": fmt_ver or ("1.0" if is_legacy else AKS_CANONICAL_VERSION),
        "schema": "at2_legacy" if is_legacy else "at3_modern",
        "title": title,
        "author": author,
        "composer": composer,
        "subsong_count": sub_count,
        "psg_count": psg_count,
        "channel_count": psg_count * 3,
        "instrument_count": inst_count,
        "replay_frequency_hz": replay_hz,
    }
    if was_zip:
        meta["container"] = "zip"
    return ProbeResult(
        path=path,
        detected_format="arkos",
        supported=True,
        loader="ArkosSong",
        warnings=(),
        errors=(),
        metadata=meta,
    )


def _sub_text(parent: ET.Element, tag: str, value: object) -> ET.Element:
    el = ET.SubElement(parent, tag)
    el.text = str(value)
    return el


def _bool_str(val: bool) -> str:
    return "true" if val else "false"


def _fmt_float(val: float) -> str:
    if float(val).is_integer():
        return str(int(val))
    return f"{val:g}"


def _serialize_subsong(parent: ET.Element, sub: ArkosSubsong) -> None:
    sub_el = ET.SubElement(parent, "subsong")
    _sub_text(sub_el, "title", sub.name)
    _sub_text(sub_el, "initialSpeed", sub.initial_speed)
    _sub_text(sub_el, "digiChannel", sub.digi_channel)
    _sub_text(sub_el, "highlightSpacing", sub.highlight_spacing)
    _sub_text(sub_el, "secondaryHighlight", sub.secondary_highlight)

    n_orders = len(sub.orders)
    end_pos = min(sub.end_position, n_orders - 1) if n_orders > 0 else 0
    loop_pos = min(sub.loop_start_position, end_pos) if n_orders > 0 else 0
    _sub_text(sub_el, "loopStartPosition", loop_pos)
    _sub_text(sub_el, "endPosition", end_pos)
    _sub_text(sub_el, "replayFrequencyHz", _fmt_float(sub.replay_frequency_hz))

    psgs_el = ET.SubElement(sub_el, "psgs")
    for psg in sub.psgs:
        p_el = ET.SubElement(psgs_el, "psg")
        _sub_text(p_el, "type", psg.psg_type)
        _sub_text(p_el, "frequencyHz", psg.frequency_hz)
        _sub_text(p_el, "referenceFrequencyHz", _fmt_float(psg.reference_frequency_hz))
        _sub_text(p_el, "samplePlayerFrequencyHz", psg.sample_player_frequency_hz)
        _sub_text(p_el, "mixingOutput", psg.mixing_output)

    # Build unified subsong track index pool (deterministic, collision-free across channels)
    n_channels = sub.n_channels
    # Map (ch, local_track_idx) -> global_track_idx
    track_id_map: dict[tuple[int, int], int] = {}
    global_tracks: dict[int, Track] = {}
    # Assign original track_idx when unambiguous; allocate fresh IDs on cross-channel content collision
    used_ids: set[int] = set()

    def _track_sig(
        tr: Track,
    ) -> tuple[tuple[int, str, int | None, tuple[tuple[str, int | None] | None, ...]], ...]:
        return tuple(
            (r, c.note, c.instrument, tuple((fx.code, fx.param) if fx is not None else None for fx in c.effects))
            for r, c in tr.iter_nonempty()
        )

    sig_by_id: dict[int, tuple[tuple[int, str, int | None, tuple[tuple[str, int | None] | None, ...]], ...]] = {}

    referenced: list[tuple[int, int]] = []
    seen_ref: set[tuple[int, int]] = set()
    for order_idx in range(n_orders):
        row = sub.orders[order_idx]
        for ch in range(n_channels):
            tidx = row[ch]
            if (ch, tidx) not in seen_ref:
                seen_ref.add((ch, tidx))
                referenced.append((ch, tidx))

    # First pass: try preserving native track indices
    collisions: list[tuple[int, int, Track]] = []
    for ch, tidx in referenced:
        tr = sub.tracks[ch].get(tidx)
        if tr is None:
            tr = Track(sub.n_rows)
        sig = _track_sig(tr)
        if tidx not in used_ids:
            used_ids.add(tidx)
            track_id_map[(ch, tidx)] = tidx
            global_tracks[tidx] = tr
            sig_by_id[tidx] = sig
        elif sig_by_id[tidx] == sig:
            track_id_map[(ch, tidx)] = tidx
        else:
            collisions.append((ch, tidx, tr))

    next_id = (max(used_ids) + 1) if used_ids else 0
    for ch, tidx, tr in collisions:
        while next_id in used_ids:
            next_id += 1
        used_ids.add(next_id)
        track_id_map[(ch, tidx)] = next_id
        global_tracks[next_id] = tr
        next_id += 1

    # Deduplicate patterns cleanly while preserving speed/event track links and color
    pat_list: list[ArkosPattern] = []
    pat_key_map: dict[tuple[tuple[int, ...], int, int, int], int] = {}
    out_positions: list[ArkosPosition] = []

    for pos_idx in range(n_orders):
        order_row = sub.orders[pos_idx]
        mapped_tracks = tuple(track_id_map[(ch, order_row[ch])] for ch in range(n_channels))
        if pos_idx < len(sub.positions):
            orig_pos = sub.positions[pos_idx]
            height = orig_pos.height
            marker_name = orig_pos.marker_name
            marker_color = orig_pos.marker_color
            transps = [
                sub.orders.get_transpose(pos_idx, ch)
                if sub.orders.has_transposes
                else (orig_pos.transpositions[ch] if ch < len(orig_pos.transpositions) else 0)
                for ch in range(n_channels)
            ]
            if orig_pos.pattern_index < len(sub.patterns):
                orig_pat = sub.patterns[orig_pos.pattern_index]
                speed_idx = orig_pat.speed_track_index
                event_idx = orig_pat.event_track_index
                pat_color = orig_pat.color_argb
            else:
                speed_idx = 0
                event_idx = 0
                pat_color = 0xFF808080
        else:
            height = sub.n_rows
            marker_name = ""
            marker_color = 0xFF808080
            transps = [
                sub.orders.get_transpose(pos_idx, ch) if sub.orders.has_transposes else 0
                for ch in range(n_channels)
            ]
            speed_idx = 0
            event_idx = 0
            pat_color = 0xFF808080

        pkey = (mapped_tracks, speed_idx, event_idx, pat_color)
        if pkey not in pat_key_map:
            pat_key_map[pkey] = len(pat_list)
            pat_list.append(
                ArkosPattern(
                    track_indexes=list(mapped_tracks),
                    speed_track_index=speed_idx,
                    event_track_index=event_idx,
                    color_argb=pat_color,
                )
            )
        out_positions.append(
            ArkosPosition(
                pattern_index=pat_key_map[pkey],
                height=height,
                marker_name=marker_name,
                marker_color=marker_color,
                transpositions=transps,
            )
        )

    positions_el = ET.SubElement(sub_el, "positions")
    for pos in out_positions:
        p_el = ET.SubElement(positions_el, "position")
        _sub_text(p_el, "patternIndex", pos.pattern_index)
        _sub_text(p_el, "height", pos.height)
        _sub_text(p_el, "markerName", pos.marker_name)
        _sub_text(p_el, "markerColor", pos.marker_color)
        if any(t != 0 for t in pos.transpositions):
            tr_el = ET.SubElement(p_el, "transpositions")
            for t in pos.transpositions:
                _sub_text(tr_el, "transposition", t)

    patterns_el = ET.SubElement(sub_el, "patterns")
    for pat in pat_list:
        pat_el = ET.SubElement(patterns_el, "pattern")
        ti_el = ET.SubElement(pat_el, "trackIndexes")
        for tidx in pat.track_indexes:
            _sub_text(ti_el, "trackIndex", tidx)
        st_el = ET.SubElement(pat_el, "speedTrackIndex")
        _sub_text(st_el, "trackIndex", pat.speed_track_index)
        et_el = ET.SubElement(pat_el, "eventTrackIndex")
        _sub_text(et_el, "trackIndex", pat.event_track_index)
        _sub_text(pat_el, "colorArgb", pat.color_argb)

    tracks_el = ET.SubElement(sub_el, "tracks")
    for tidx in sorted(global_tracks):
        tr = global_tracks[tidx]
        tr_el = ET.SubElement(tracks_el, "track")
        _sub_text(tr_el, "index", tidx)
        for row_idx, cell in tr.iter_nonempty():
            c_el = ET.SubElement(tr_el, "cell")
            _sub_text(c_el, "index", row_idx)
            if cell.note == "OFF":
                _sub_text(c_el, "note", 48)
                _sub_text(c_el, "instrument", 0)
            else:
                if cell.note:
                    semi = note_to_semitone(cell.note)
                    if not (0 <= semi <= 127):
                        raise ValueError(f"Arkos note {cell.note!r} out of range 0..127 (got {semi}).")
                    _sub_text(c_el, "note", semi)
                if cell.instrument is not None:
                    _sub_text(c_el, "instrument", cell.instrument)
            for fx_idx, fx in enumerate(cell.effects):
                if fx is None:
                    continue
                ename, val = decode_arkos_effect(fx)
                e_el = ET.SubElement(c_el, "effect")
                _sub_text(e_el, "index", fx_idx)
                _sub_text(e_el, "name", ename)
                _sub_text(e_el, "logicalValue", val)

    st_parent = ET.SubElement(sub_el, "speedTracks")
    for st_idx in sorted(sub.speed_tracks):
        st = sub.speed_tracks[st_idx]
        if not st.cells:
            continue
        st_el = ET.SubElement(st_parent, "speedTrack")
        _sub_text(st_el, "index", st_idx)
        for row_idx in sorted(st.cells):
            c_el = ET.SubElement(st_el, "cell")
            _sub_text(c_el, "index", row_idx)
            _sub_text(c_el, "value", st.cells[row_idx])

    et_parent = ET.SubElement(sub_el, "eventTracks")
    for et_idx in sorted(sub.event_tracks):
        et = sub.event_tracks[et_idx]
        if not et.cells:
            continue
        et_el = ET.SubElement(et_parent, "eventTrack")
        _sub_text(et_el, "index", et_idx)
        for row_idx in sorted(et.cells):
            c_el = ET.SubElement(et_el, "cell")
            _sub_text(c_el, "index", row_idx)
            _sub_text(c_el, "value", et.cells[row_idx])


def dump_aks_bytes(song: ArkosSong, *, compressed: bool = False) -> bytes:
    """Serialize ``song`` to canonical Arkos Tracker 3.0 XML bytes (or deterministic ZIP)."""
    root = ET.Element(
        "song",
        {
            "xmlns:aks": AKS_AT3_NAMESPACE,
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
        },
    )
    _sub_text(root, "formatVersion", AKS_CANONICAL_VERSION)
    _sub_text(root, "title", song.title)
    _sub_text(root, "author", song.author)
    _sub_text(root, "composer", song.composer)
    _sub_text(root, "comment", song.comment)
    if song.creation_date:
        _sub_text(root, "creationDateMs", song.creation_date)
    if song.modification_date:
        _sub_text(root, "modificationDateMs", song.modification_date)

    insts_el = ET.SubElement(root, "instruments")
    for inst in song.instruments:
        i_el = ET.SubElement(insts_el, "instrument")
        _sub_text(i_el, "name", inst.name)
        _sub_text(i_el, "colorArgb", inst.color_argb)
        _sub_text(i_el, "type", inst.instrument_type)
        if inst.instrument_type == "digi" and inst.sample is not None:
            smp = inst.sample
            _sub_text(i_el, "frequencyHz", smp.frequency_hz)
            _sub_text(i_el, "amplificationRatio", _fmt_float(smp.amplification_ratio))
            if smp.original_filename:
                _sub_text(i_el, "originalFilename", smp.original_filename)
            _sub_text(i_el, "loopStartIndex", smp.loop_start_index)
            _sub_text(i_el, "endIndex", smp.end_index)
            _sub_text(i_el, "isLooping", _bool_str(smp.is_looping))
            _sub_text(i_el, "digiNote", smp.digidrum_note)
            _sub_text(i_el, "sampleUnsigned8BitsBase64", base64.b64encode(smp.pcm_u8).decode("ascii"))
        else:
            _sub_text(i_el, "speed", inst.speed)
            _sub_text(i_el, "isRetrig", _bool_str(inst.is_retrig))
            _sub_text(i_el, "loopStartIndex", inst.loop_start_index)
            _sub_text(i_el, "endIndex", inst.end_index)
            _sub_text(i_el, "isLooping", _bool_str(inst.is_looping))
            _sub_text(i_el, "isSfxExported", _bool_str(inst.is_sfx_exported))
            cells_el = ET.SubElement(i_el, "cells")
            for cell in inst.cells:
                c_el = ET.SubElement(cells_el, "cell")
                _sub_text(c_el, "volume", cell.volume)
                _sub_text(c_el, "noise", cell.noise)
                _sub_text(c_el, "primaryPeriod", cell.primary_period)
                _sub_text(c_el, "primaryArpeggioNoteInOctave", cell.primary_arpeggio_note_in_octave)
                _sub_text(c_el, "primaryArpeggioOctave", cell.primary_arpeggio_octave)
                _sub_text(c_el, "primaryPitch", cell.primary_pitch)
                _sub_text(c_el, "link", cell.link)
                _sub_text(c_el, "ratio", cell.ratio)
                _sub_text(c_el, "hardwareEnvelope", cell.hardware_envelope)
                _sub_text(c_el, "secondaryPeriod", cell.secondary_period)
                _sub_text(c_el, "secondaryArpeggioNoteInOctave", cell.secondary_arpeggio_note_in_octave)
                _sub_text(c_el, "secondaryArpeggioOctave", cell.secondary_arpeggio_octave)
                _sub_text(c_el, "secondaryPitch", cell.secondary_pitch)
                _sub_text(c_el, "isRetrig", _bool_str(cell.is_retrig))

    arps_el = ET.SubElement(root, "arpeggios")
    for arp in song._arpeggios:
        e_el = ET.SubElement(arps_el, "expression")
        _sub_text(e_el, "name", arp.name)
        _sub_text(e_el, "isArpeggio", "true")
        _sub_text(e_el, "speed", arp.speed)
        _sub_text(e_el, "shift", arp.shift)
        _sub_text(e_el, "loopStartIndex", arp.loop_start_index)
        _sub_text(e_el, "endIndex", arp.end_index)
        vals_el = ET.SubElement(e_el, "values")
        for v in arp.values:
            _sub_text(vals_el, "value", v)

    pitches_el = ET.SubElement(root, "pitches")
    for pt in song._pitch_tables:
        e_el = ET.SubElement(pitches_el, "expression")
        _sub_text(e_el, "name", pt.name)
        _sub_text(e_el, "isArpeggio", "false")
        _sub_text(e_el, "speed", pt.speed)
        _sub_text(e_el, "shift", pt.shift)
        _sub_text(e_el, "loopStartIndex", pt.loop_start_index)
        _sub_text(e_el, "endIndex", pt.end_index)
        vals_el = ET.SubElement(e_el, "values")
        for v in pt.values:
            _sub_text(vals_el, "value", v)

    subs_el = ET.SubElement(root, "subsongs")
    for sub in song.subsongs:
        if not isinstance(sub, ArkosSubsong):
            raise TypeError(f"Expected ArkosSubsong, got {type(sub).__name__}.")
        _serialize_subsong(subs_el, sub)

    ET.indent(root, space="  ")
    xml_body: bytes = bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True)) + b"\n"

    if not compressed:
        return xml_body

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zinfo = zipfile.ZipInfo(filename="song.aks", date_time=(1980, 1, 1, 0, 0, 0))
        zinfo.compress_type = zipfile.ZIP_DEFLATED
        zinfo.external_attr = 0o644 << 16
        zf.writestr(zinfo, xml_body)
    return buf.getvalue()
