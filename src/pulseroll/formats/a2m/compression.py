"""Pure-Python, strictly bounded compression and decompression codecs for AdLib Tracker II (``.a2m``).

Supports decompression across all 14 ``.a2m`` format revisions:
- Sixpack (v1, v5)
- LZW (v2, v6)
- LZSS (v3, v7)
- Unpacked (v4, v8)
- aPLib v0.26b (v9, v10, v11)
- LZH (v12, v13, v14)

and deterministic LZH compression for canonical v14 serialization.
"""

from __future__ import annotations

import heapq
import struct

from ...errors import FormatError, TruncatedDataError

__all__ = [
    "compress_lzh",
    "decompress_aplib",
    "decompress_lzh",
    "decompress_lzss",
    "decompress_lzw",
    "decompress_sixpack",
    "decompress_unpacked",
]

# ---------------------------------------------------------------------------
# Unpacked (v4, v8)
# ---------------------------------------------------------------------------


def decompress_unpacked(data: bytes, max_output: int) -> bytes:
    """Validate and return an uncompressed ``.a2m`` v4/v8 block."""
    if len(data) > max_output:
        raise FormatError(f"Unpacked A2M block ({len(data)} bytes) exceeds limit ({max_output} bytes).")
    return bytes(data)


# ---------------------------------------------------------------------------
# Sixpack (v1, v5) - Philip G. Gage adaptive Huffman + LZ77
# ---------------------------------------------------------------------------

_SIX_COPYRANGES = 6
_SIX_MINCOPY = 3
_SIX_MAXCOPY = 255
_SIX_CODESPERRANGE = _SIX_MAXCOPY - _SIX_MINCOPY + 1  # 253
_SIX_ROOT = 1
_SIX_TERMINATE = 256
_SIX_FIRSTCODE = 257
_SIX_MAXCHAR = _SIX_FIRSTCODE + _SIX_COPYRANGES * _SIX_CODESPERRANGE - 1  # 1774
_SIX_SUCCMAX = _SIX_MAXCHAR + 1  # 1775
_SIX_TWICEMAX = 2 * _SIX_MAXCHAR + 1  # 3549
_SIX_MAXFREQ = 2000
_SIX_COPYBITS = (4, 6, 8, 10, 12, 14)
_SIX_COPYMIN = (0, 16, 80, 336, 1360, 5456)


def decompress_sixpack(data: bytes, max_output: int) -> bytes:
    """Decompress a Sixpack-compressed ``.a2m`` v1/v5 block with strict output bounds."""
    if len(data) < 2 or len(data) % 2 != 0:
        raise TruncatedDataError("Truncated Sixpack block in A2M module.")
    n_words = len(data) // 2
    words = struct.unpack_from(f"<{n_words}H", data, 0)

    dad = [0] * (_SIX_TWICEMAX + 1)
    freq = [0] * (_SIX_TWICEMAX + 1)
    leftc = [0] * (_SIX_MAXCHAR + 1)
    rghtc = [0] * (_SIX_MAXCHAR + 1)

    for i in range(2, _SIX_TWICEMAX + 1):
        dad[i] = i >> 1
        freq[i] = 1
    for i in range(1, _SIX_MAXCHAR + 1):
        leftc[i] = i << 1
        rghtc[i] = (i << 1) + 1

    def updatefreq(a: int, b: int) -> None:
        while True:
            da = dad[a]
            freq[da] = freq[a] + freq[b]
            a = da
            if a == _SIX_ROOT:
                break
            da = dad[a]
            b = rghtc[da] if leftc[da] == a else leftc[da]
        if freq[_SIX_ROOT] == _SIX_MAXFREQ:
            for k in range(1, _SIX_TWICEMAX + 1):
                freq[k] >>= 1

    def updatemodel(code: int) -> None:
        a = code + _SIX_SUCCMAX
        freq[a] += 1
        if dad[a] != _SIX_ROOT:
            code1 = dad[a]
            if leftc[code1] == a:
                updatefreq(a, rghtc[code1])
            else:
                updatefreq(a, leftc[code1])
            while True:
                code2 = dad[code1]
                b = rghtc[code2] if leftc[code2] == code1 else leftc[code2]
                if freq[a] > freq[b]:
                    if leftc[code2] == code1:
                        rghtc[code2] = a
                    else:
                        leftc[code2] = a
                    if leftc[code1] == a:
                        leftc[code1] = b
                        c = rghtc[code1]
                    else:
                        rghtc[code1] = b
                        c = leftc[code1]
                    dad[b] = code1
                    dad[a] = code2
                    updatefreq(b, c)
                    a = b
                a = dad[a]
                code1 = dad[a]
                if code1 == _SIX_ROOT:
                    break

    ibufcount = 0
    ibitcount = 0
    ibitbuffer = 0
    out = bytearray()

    while True:
        a = 1
        while a <= _SIX_MAXCHAR:
            if ibitcount == 0:
                if ibufcount >= n_words:
                    raise TruncatedDataError("Truncated Sixpack stream (missing terminate code) in A2M module.")
                ibitbuffer = words[ibufcount]
                ibufcount += 1
                ibitcount = 15
            else:
                ibitcount -= 1
            a = rghtc[a] if (ibitbuffer & 0x8000) else leftc[a]
            ibitbuffer = (ibitbuffer << 1) & 0xFFFF
        c = a - _SIX_SUCCMAX
        updatemodel(c)

        if c == _SIX_TERMINATE:
            return bytes(out)
        if c < 256:
            if len(out) >= max_output:
                raise FormatError(f"Sixpack block decompressed size exceeds {max_output}-byte limit.")
            out.append(c)
        else:
            t = c - _SIX_FIRSTCODE
            idx = t // _SIX_CODESPERRANGE
            if idx >= _SIX_COPYRANGES:
                raise FormatError(f"Invalid Sixpack copy range {idx}.")
            length = t + _SIX_MINCOPY - idx * _SIX_CODESPERRANGE
            nbits = _SIX_COPYBITS[idx]
            bits_val = 0
            for bi in range(nbits):
                if ibitcount == 0:
                    if ibufcount >= n_words:
                        raise TruncatedDataError("Truncated Sixpack distance code in A2M module.")
                    ibitbuffer = words[ibufcount]
                    ibufcount += 1
                    ibitcount = 15
                else:
                    ibitcount -= 1
                if ibitbuffer & 0x8000:
                    bits_val |= 1 << bi
                ibitbuffer = (ibitbuffer << 1) & 0xFFFF
            dist = bits_val + _SIX_COPYMIN[idx] + length
            if len(out) + length > max_output:
                raise FormatError(f"Sixpack block decompressed size exceeds {max_output}-byte limit.")
            for _ in range(length):
                cur = len(out)
                out.append(0 if dist > cur else out[cur - dist])


# ---------------------------------------------------------------------------
# LZW (v2, v6) - 9..14-bit variable-width LSB-first LZW
# ---------------------------------------------------------------------------

_LZW_MASKS = (0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF, 0x3FFF)


def decompress_lzw(data: bytes, max_output: int) -> bytes:
    """Decompress an AdLib Tracker II LZW-compressed ``.a2m`` v2/v6 block."""
    n = len(data)
    if n == 0:
        raise TruncatedDataError("Empty LZW block in A2M module.")

    bitshift = 9
    bitpos = 0

    def next_code() -> int:
        nonlocal bitpos
        if bitpos + bitshift > n * 8:
            raise TruncatedDataError("Truncated LZW bitstream in A2M module.")
        byte_idx = bitpos >> 3
        b0 = data[byte_idx]
        b1 = data[byte_idx + 1] if byte_idx + 1 < n else 0
        b2 = data[byte_idx + 2] if byte_idx + 2 < n else 0
        val = (b0 | (b1 << 8) | (b2 << 16)) >> (bitpos & 7)
        bitpos += bitshift
        return val & _LZW_MASKS[bitshift - 9]

    prefix = [0] * 16384
    suffix = [0] * 16384
    next_entry = 0x102
    limit = 0x200
    prev_code = 0
    first_char = 0
    initialized = False
    out = bytearray()

    while True:
        code = next_code()
        if code == 0x101:
            return bytes(out)
        if code == 0x100:
            bitshift = 9
            limit = 0x200
            next_entry = 0x102
            code = next_code()
            if code == 0x101:
                return bytes(out)
            if code > 0xFF:
                raise FormatError(f"Invalid LZW initial symbol {code} after clear code.")
            prev_code = code
            first_char = code
            initialized = True
            if len(out) >= max_output:
                raise FormatError(f"LZW block decompressed size exceeds {max_output}-byte limit.")
            out.append(code)
            continue

        if not initialized:
            raise FormatError(f"LZW stream in A2M module missing initial CLEAR (0x100) code (got {code:#x}).")

        orig_code = code
        stack: list[int] = []
        if code >= next_entry:
            if code > next_entry:
                raise FormatError(f"Invalid LZW code {code} (dictionary size {next_entry}).")
            stack.append(first_char)
            code = prev_code

        steps = 0
        while code > 0xFF:
            if code >= 16384 or steps >= 16384:
                raise FormatError("Corrupted LZW dictionary chain.")
            stack.append(suffix[code])
            code = prefix[code]
            steps += 1

        first_char = code
        stack.append(code)
        if len(out) + len(stack) > max_output:
            raise FormatError(f"LZW block decompressed size exceeds {max_output}-byte limit.")
        stack.reverse()
        out.extend(stack)

        if next_entry < 16384:
            prefix[next_entry] = prev_code
            suffix[next_entry] = first_char
            next_entry += 1
        prev_code = orig_code

        if next_entry >= limit and bitshift < 14:
            bitshift += 1
            limit <<= 1


# ---------------------------------------------------------------------------
# LZSS (v3, v7) - 12-bit offset / 4-bit length + 3
# ---------------------------------------------------------------------------


def decompress_lzss(data: bytes, max_output: int) -> bytes:
    """Decompress an AdLib Tracker II LZSS-compressed ``.a2m`` v3/v7 block."""
    n = len(data)
    ring = bytearray(4096)
    edi = 4096 - 18  # N - F = 4078
    dx = 0
    pos = 0
    out = bytearray()

    while True:
        dx >>= 1
        if (dx >> 8) == 0:
            if pos >= n:
                break
            dx = 0xFF00 | data[pos]
            pos += 1
        if dx & 1:
            if pos >= n:
                break
            b = data[pos]
            pos += 1
            if len(out) >= max_output:
                raise FormatError(f"LZSS block decompressed size exceeds {max_output}-byte limit.")
            ring[edi] = b
            edi = (edi + 1) & 0xFFF
            out.append(b)
        else:
            if pos + 2 > n:
                break
            b0 = data[pos]
            b1 = data[pos + 1]
            pos += 2
            ebx = ((b1 << 4) & 0xF00) | b0
            length = (b1 & 0x0F) + 3
            if len(out) + length > max_output:
                raise FormatError(f"LZSS block decompressed size exceeds {max_output}-byte limit.")
            for _ in range(length):
                b = ring[ebx]
                ring[edi] = b
                out.append(b)
                ebx = (ebx + 1) & 0xFFF
                edi = (edi + 1) & 0xFFF
    return bytes(out)


# ---------------------------------------------------------------------------
# aPLib v0.26b (v9, v10, v11)
# ---------------------------------------------------------------------------


def decompress_aplib(data: bytes, max_output: int) -> bytes:
    """Decompress an aPLib v0.26b block used in ``.a2m`` v9–v11 with strict bounds."""
    n = len(data)
    if n == 0:
        raise TruncatedDataError("Empty aPLib block in A2M module.")
    if max_output <= 0:
        raise FormatError("aPLib output limit must be positive.")

    src = 1
    out = bytearray([data[0]])
    tag = 0
    bitcount = 0
    r0 = 0

    def getbit() -> int:
        nonlocal src, tag, bitcount
        if bitcount == 0:
            if src >= n:
                raise TruncatedDataError("Truncated aPLib tag byte in A2M module.")
            tag = data[src]
            src += 1
            bitcount = 8
        bitcount -= 1
        bit = (tag >> 7) & 1
        tag = (tag << 1) & 0xFF
        return bit

    def getgamma() -> int:
        result = 1
        for _ in range(30):
            result = (result << 1) | getbit()
            if getbit() == 0:
                return result
        raise FormatError("Corrupted aPLib gamma code (overflow).")

    def copy_match(offs: int, length: int) -> None:
        if offs == 0 or offs > len(out):
            raise FormatError(f"Invalid aPLib back-reference offset {offs} at output pos {len(out)}.")
        if len(out) + length > max_output:
            raise FormatError(f"aPLib block decompressed size exceeds {max_output}-byte limit.")
        start = len(out) - offs
        if offs >= length:
            out.extend(out[start : start + length])
        elif offs == 1:
            out.extend(bytes([out[-1]]) * length)
        else:
            # Overlapping copy
            chunk = out[start:]
            full, rem = divmod(length, offs)
            if full:
                out.extend(chunk * full)
            if rem:
                out.extend(chunk[:rem])

    while True:
        if getbit():
            if getbit():
                if getbit():
                    offs = (getbit() << 3) | (getbit() << 2) | (getbit() << 1) | getbit()
                    if len(out) >= max_output:
                        raise FormatError(f"aPLib block decompressed size exceeds {max_output}-byte limit.")
                    if offs:
                        if offs > len(out):
                            raise FormatError(f"Invalid aPLib 4-bit offset {offs} at output pos {len(out)}.")
                        out.append(out[-offs])
                    else:
                        out.append(0)
                else:
                    if src >= n:
                        raise TruncatedDataError("Truncated aPLib short match byte.")
                    b = data[src]
                    src += 1
                    length = 2 + (b & 1)
                    offs = b >> 1
                    if offs == 0:
                        return bytes(out)
                    copy_match(offs, length)
                    r0 = offs
            else:
                offs = getgamma()
                if offs == 2:
                    length = getgamma()
                    copy_match(r0, length)
                else:
                    if src >= n:
                        raise TruncatedDataError("Truncated aPLib long match offset byte.")
                    offs = ((offs - 3) << 8) + data[src]
                    src += 1
                    length = getgamma()
                    if offs >= 32000:
                        length += 1
                    if offs >= 1280:
                        length += 1
                    if offs < 128:
                        length += 2
                    copy_match(offs, length)
                    r0 = offs
        else:
            if src >= n:
                raise TruncatedDataError("Truncated aPLib literal byte.")
            if len(out) >= max_output:
                raise FormatError(f"aPLib block decompressed size exceeds {max_output}-byte limit.")
            out.append(data[src])
            src += 1


# ---------------------------------------------------------------------------
# LZH (v12, v13, v14) - LZSS + canonical Huffman (8 KiB / 16 KiB window)
# ---------------------------------------------------------------------------

_LZH_MAX_MATCH = 256
_LZH_ZERO_RUN = b"\x00" * _LZH_MAX_MATCH
_LZH_THRESHOLD = 2
_LZH_DIC_BIT = 14
_LZH_CODE_BIT = 16
_LZH_NC = 255 + _LZH_MAX_MATCH + 2 - _LZH_THRESHOLD  # 511
_LZH_NP = _LZH_DIC_BIT + 1  # 15
_LZH_NT = _LZH_CODE_BIT + 3  # 19
_LZH_CBIT = 16
_LZH_PBIT = 14
_LZH_TBIT = 15
_LZH_NPT = max(_LZH_NP, _LZH_NT)  # 19


def _lzh_make_decode_table(
    nchar: int,
    bitlen: list[int],
    tablebits: int,
    left: list[int],
    right: list[int],
) -> list[int]:
    count = [0] * 17
    for i in range(nchar):
        bl = bitlen[i]
        if bl > 16:
            raise FormatError(f"Invalid LZH Huffman code length {bl}.")
        if bl > 0:
            count[bl] += 1

    start = [0] * 18
    for i in range(1, 17):
        start[i + 1] = start[i] + (count[i] << (16 - i))
    if start[17] != 0x10000:
        raise FormatError("Malformed LZH Huffman code-length distribution.")

    table_size = 1 << tablebits
    table = [0] * table_size
    jutbits = 16 - tablebits
    weight = [0] * 17
    for i in range(1, tablebits + 1):
        start[i] >>= jutbits
        weight[i] = 1 << (tablebits - i)
    for i in range(tablebits + 1, 17):
        weight[i] = 1 << (16 - i)

    avail = nchar
    mask = 1 << (15 - tablebits)
    max_nodes = 2 * _LZH_NC - 1

    for ch in range(nchar):
        bl = bitlen[ch]
        if bl == 0:
            continue
        nextcode = start[bl] + weight[bl]
        if bl <= tablebits:
            if nextcode > table_size:
                raise FormatError("Malformed LZH Huffman lookup table overflow.")
            for i in range(start[bl], nextcode):
                table[i] = ch
        else:
            k = start[bl]
            idx = k >> jutbits
            # Walk/build binary tree starting from table[idx]
            rem = bl - tablebits
            if table[idx] == 0:
                if avail >= max_nodes:
                    raise FormatError("Malformed LZH Huffman tree (too many internal nodes).")
                left[avail] = 0
                right[avail] = 0
                table[idx] = avail
                avail += 1
            node = table[idx]
            while True:
                is_right = bool(k & mask)
                k = (k << 1) & 0xFFFF
                rem -= 1
                if rem == 0:
                    if is_right:
                        right[node] = ch
                    else:
                        left[node] = ch
                    break
                nxt = right[node] if is_right else left[node]
                if nxt == 0:
                    if avail >= max_nodes:
                        raise FormatError("Malformed LZH Huffman tree (too many internal nodes).")
                    left[avail] = 0
                    right[avail] = 0
                    nxt = avail
                    avail += 1
                    if is_right:
                        right[node] = nxt
                    else:
                        left[node] = nxt
                node = nxt
        start[bl] = nextcode
    return table


def decompress_lzh(data: bytes, max_output: int) -> bytes:
    """Decompress an AdLib Tracker II LZH block (``.a2m`` v12–v14) with strict bounds."""
    n_in = len(data)
    if n_in < 5:
        raise TruncatedDataError("Truncated LZH header in A2M module.")
    ultra = bool(data[0] & 1)
    size_unpacked = struct.unpack_from("<I", data, 1)[0]
    if size_unpacked > max_output:
        raise FormatError(
            f"LZH declared unpacked size ({size_unpacked} bytes) exceeds limit ({max_output} bytes)."
        )
    if size_unpacked == 0:
        return b""

    dic_size = (1 << 14) if ultra else (1 << 13)
    dic_mask = dic_size - 1

    in_pos = 5
    bitbuf = 0
    subbitbuf = 0
    bitcount = 0
    eof_padding_bits = 0

    def fillbuf(nb: int) -> None:
        nonlocal in_pos, bitbuf, subbitbuf, bitcount, eof_padding_bits
        if nb <= 0:
            return
        bitbuf = (bitbuf << nb) & 0xFFFF
        while nb > bitcount:
            nb -= bitcount
            bitbuf |= (subbitbuf << nb) & 0xFFFF
            if in_pos < n_in:
                subbitbuf = data[in_pos]
                in_pos += 1
            else:
                subbitbuf = 0
                eof_padding_bits += 8
                if eof_padding_bits > 128:
                    raise TruncatedDataError("Unexpected end of LZH compressed bitstream.")
            bitcount = 8
        bitcount -= nb
        bitbuf |= subbitbuf >> bitcount

    def getbits(nb: int) -> int:
        if nb == 0:
            return 0
        x = bitbuf >> (16 - nb)
        fillbuf(nb)
        return x

    fillbuf(16)

    left = [0] * (2 * _LZH_NC - 1)
    right = [0] * (2 * _LZH_NC - 1)
    c_len = [0] * _LZH_NC
    pt_len = [0] * _LZH_NPT
    pt_table = [0] * 256
    c_table = [0] * 4096
    blocksize = 0

    def read_pt_len(nn: int, nbit: int, i_special: int) -> None:
        nonlocal pt_table
        cnt = getbits(nbit)
        if cnt == 0:
            sym = getbits(nbit)
            if sym >= nn:
                raise FormatError(f"LZH constant symbol {sym} out of range (max {nn - 1}).")
            for k in range(nn):
                pt_len[k] = 0
            pt_table = [sym] * 256
            return
        if cnt > nn:
            raise FormatError(f"LZH pt_len count {cnt} exceeds alphabet size {nn}.")
        i = 0
        while i < cnt:
            c = bitbuf >> 13
            if c == 7:
                mask = 1 << 12
                while bitbuf & mask:
                    mask >>= 1
                    c += 1
                    if c > 16:
                        raise FormatError(f"Invalid LZH pt code length {c}.")
            fillbuf(3 if c < 7 else (c - 3))
            pt_len[i] = c
            i += 1
            if i == i_special:
                zeros = getbits(2)
                for _ in range(zeros):
                    if i >= nn:
                        raise FormatError("LZH pt_len zero-run overflow.")
                    pt_len[i] = 0
                    i += 1
        while i < nn:
            pt_len[i] = 0
            i += 1
        pt_table = _lzh_make_decode_table(nn, pt_len, 8, left, right)

    def read_c_len() -> None:
        nonlocal c_table
        cnt = getbits(_LZH_CBIT)
        if cnt == 0:
            sym = getbits(_LZH_CBIT)
            if sym >= _LZH_NC:
                raise FormatError(f"LZH constant char symbol {sym} out of range.")
            for k in range(_LZH_NC):
                c_len[k] = 0
            c_table = [sym] * 4096
            return
        if cnt > _LZH_NC:
            raise FormatError(f"LZH c_len count {cnt} exceeds alphabet size {_LZH_NC}.")
        i = 0
        while i < cnt:
            c = pt_table[bitbuf >> 8]
            if c >= _LZH_NT:
                mask = 1 << 7
                steps = 0
                while c >= _LZH_NT:
                    c = right[c] if (bitbuf & mask) else left[c]
                    mask >>= 1
                    steps += 1
                    if steps > 16:
                        raise FormatError("Corrupted LZH pt Huffman traversal.")
            fillbuf(pt_len[c])
            if c <= 2:
                if c == 0:
                    run = 1
                elif c == 1:
                    run = getbits(4) + 3
                else:
                    run = getbits(_LZH_CBIT) + 20
                for _ in range(run):
                    if i >= _LZH_NC:
                        break
                    c_len[i] = 0
                    i += 1
            else:
                c_len[i] = c - 2
                i += 1
        while i < _LZH_NC:
            c_len[i] = 0
            i += 1
        c_table = _lzh_make_decode_table(_LZH_NC, c_len, 12, left, right)

    def decode_c() -> int:
        nonlocal blocksize
        if blocksize == 0:
            blocksize = getbits(16)
            if blocksize == 0:
                return _LZH_NC
            read_pt_len(_LZH_NT, _LZH_TBIT, 3)
            read_c_len()
            read_pt_len(_LZH_NP, _LZH_PBIT, -1)
        blocksize -= 1
        j = c_table[bitbuf >> 4]
        if j >= _LZH_NC:
            mask = 1 << 3
            steps = 0
            while j >= _LZH_NC:
                j = right[j] if (bitbuf & mask) else left[j]
                mask >>= 1
                steps += 1
                if steps > 16:
                    raise FormatError("Corrupted LZH char Huffman traversal.")
        fillbuf(c_len[j])
        return j

    def decode_p() -> int:
        j = pt_table[bitbuf >> 8]
        if j >= _LZH_NP:
            mask = 1 << 7
            steps = 0
            while j >= _LZH_NP:
                j = right[j] if (bitbuf & mask) else left[j]
                mask >>= 1
                steps += 1
                if steps > 16:
                    raise FormatError("Corrupted LZH pos Huffman traversal.")
        fillbuf(pt_len[j])
        if j != 0:
            j = (1 << (j - 1)) + getbits(j - 1)
        return j

    ring = bytearray(dic_size)
    out = bytearray()
    remaining = size_unpacked
    copy_rem = 0
    copy_idx = 0

    while remaining > 0:
        chunk_target = dic_size if remaining > dic_size else remaining
        r = 0
        while copy_rem > 0 and r < chunk_target:
            ring[r] = ring[copy_idx]
            copy_idx = (copy_idx + 1) & dic_mask
            r += 1
            copy_rem -= 1
        while r < chunk_target:
            c = decode_c()
            if c == _LZH_NC:
                raise TruncatedDataError("Premature EOF in LZH compressed stream.")
            if c <= 255:
                ring[r] = c
                r += 1
            else:
                match_len = c - (256 - _LZH_THRESHOLD)
                dist = decode_p()
                copy_idx = (r - dist - 1) & dic_mask
                copy_rem = match_len
                take = copy_rem if copy_rem <= (chunk_target - r) else (chunk_target - r)
                period = dist + 1
                if dist == 0:
                    val = ring[copy_idx]
                    ring[r : r + take] = _LZH_ZERO_RUN[:take] if val == 0 else (bytes((val,)) * take)
                    copy_idx = (copy_idx + take) & dic_mask
                    r += take
                    copy_rem -= take
                elif period <= 64 and take > period:
                    if copy_idx + period <= dic_size:
                        pat = bytes(ring[copy_idx : copy_idx + period])
                    else:
                        first_part = dic_size - copy_idx
                        pat = bytes(ring[copy_idx:dic_size]) + bytes(ring[: period - first_part])
                    ring[r : r + take] = (pat * (take // period + 1))[:take]
                    copy_idx = (copy_idx + take) & dic_mask
                    r += take
                    copy_rem -= take
                elif take <= period and copy_idx + take <= dic_size:
                    ring[r : r + take] = ring[copy_idx : copy_idx + take]
                    copy_idx = (copy_idx + take) & dic_mask
                    r += take
                    copy_rem -= take
                else:
                    while copy_rem > 0 and r < chunk_target:
                        ring[r] = ring[copy_idx]
                        copy_idx = (copy_idx + 1) & dic_mask
                        r += 1
                        copy_rem -= 1
        out.extend(ring[:chunk_target])
        remaining -= chunk_target

    return bytes(out)


# ---------------------------------------------------------------------------
# Deterministic LZH Compressor (canonical v14 writer)
# ---------------------------------------------------------------------------


def _build_canonical_huffman(freqs: list[int], max_bits: int = 16) -> tuple[int, list[int], list[int]]:
    """Build length-limited (<= 16-bit) canonical Huffman lengths and codes.

    Returns ``(root_or_sym, lengths, codes)``. When fewer than 2 symbols have
    non-zero frequency, ``root_or_sym < len(freqs)`` is that single symbol
    (or 0 if all frequencies are zero).
    """
    n_syms = len(freqs)
    lengths = [0] * n_syms
    codes = [0] * n_syms
    active = [(f, sym) for sym, f in enumerate(freqs) if f > 0]
    if len(active) == 0:
        return 0, lengths, codes
    if len(active) == 1:
        return active[0][1], lengths, codes

    # Build Huffman tree using deterministic min-heap
    heap: list[tuple[int, int]] = [(f, sym) for f, sym in active]
    heapq.heapify(heap)
    left_c: dict[int, int] = {}
    right_c: dict[int, int] = {}
    next_node = n_syms
    sort_order: list[int] = []

    while len(heap) > 1:
        f1, n1 = heapq.heappop(heap)
        if n1 < n_syms:
            sort_order.append(n1)
        f2, n2 = heapq.heappop(heap)
        if n2 < n_syms:
            sort_order.append(n2)
        node = next_node
        next_node += 1
        left_c[node] = n1
        right_c[node] = n2
        heapq.heappush(heap, (f1 + f2, node))

    root = heap[0][1]

    # Count depths clamped at max_bits
    len_count = [0] * (max_bits + 1)
    stack: list[tuple[int, int]] = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        if node < n_syms:
            len_count[max_bits if depth > max_bits else depth] += 1
        else:
            stack.append((left_c[node], depth + 1))
            stack.append((right_c[node], depth + 1))

    # Enforce the Kraft inequality for length-limited canonical Huffman codes
    kraft = 0
    for d in range(1, max_bits + 1):
        kraft += len_count[d] << (max_bits - d)
    limit = 1 << max_bits
    while kraft > limit:
        len_count[max_bits] -= 1
        for d in range(max_bits - 1, 0, -1):
            if len_count[d] > 0:
                len_count[d] -= 1
                len_count[d + 1] += 2
                break
        kraft -= 1

    # Assign lengths (deepest to shallowest matching sort_order from lowest freq to highest)
    s_idx = 0
    for d in range(max_bits, 0, -1):
        for _ in range(len_count[d]):
            lengths[sort_order[s_idx]] = d
            s_idx += 1

    # Assign canonical MSB-first codes
    start = [0] * (max_bits + 2)
    for d in range(1, max_bits + 1):
        start[d + 1] = (start[d] + len_count[d]) << 1
    for sym in range(n_syms):
        bl = lengths[sym]
        if bl > 0:
            codes[sym] = start[bl]
            start[bl] += 1

    return root, lengths, codes


def compress_lzh(data: bytes) -> bytes:
    """Compress ``data`` into AdLib Tracker II LZH format (``ultra=0``, 8 KiB dictionary)."""
    n = len(data)
    out = bytearray()
    out.append(0)  # compression mode 0 (standard 8 KiB sliding-window dictionary)
    out.extend(struct.pack("<I", n))
    if n == 0:
        return bytes(out)

    # MSB-first bit writer for the A2M LZH bitstream
    bit_acc = 0
    bit_len = 0

    def put_bits(nb: int, val: int) -> None:
        nonlocal bit_acc, bit_len
        if nb <= 0:
            return
        bit_acc = (bit_acc << nb) | (val & ((1 << nb) - 1))
        bit_len += nb
        while bit_len >= 8:
            bit_len -= 8
            out.append((bit_acc >> bit_len) & 0xFF)
            bit_acc &= (1 << bit_len) - 1

    def write_pt_len(nn: int, nbit: int, s_bit: int, plen: list[int]) -> None:
        cnt = nn
        while cnt > 0 and plen[cnt - 1] == 0:
            cnt -= 1
        put_bits(nbit, cnt)
        i = 0
        while i < cnt:
            v = plen[i]
            i += 1
            if v <= 6:
                put_bits(3, v)
            else:
                k = v - 3
                put_bits(k, (1 << k) - 2)
            if i == s_bit:
                while i < 6 and plen[i] == 0:
                    i += 1
                put_bits(2, (i - 3) & 3)

    def send_block(tok_syms: list[int], tok_dists: list[int]) -> None:
        nonlocal bit_acc, bit_len
        n_tok = len(tok_syms)
        if not n_tok:
            return
        c_freq = [0] * _LZH_NC
        p_freq = [0] * _LZH_NP
        for sym, dist in zip(tok_syms, tok_dists):
            c_freq[sym] += 1
            if sym >= 256:
                p_freq[dist.bit_length()] += 1

        c_root, c_len, c_code = _build_canonical_huffman(c_freq)
        put_bits(16, n_tok)

        if c_root >= _LZH_NC:
            t_freq = [0] * _LZH_NT
            cnt = _LZH_NC
            while cnt > 0 and c_len[cnt - 1] == 0:
                cnt -= 1
            i = 0
            while i < cnt:
                v = c_len[i]
                i += 1
                if v == 0:
                    run = 1
                    while i < cnt and c_len[i] == 0:
                        i += 1
                        run += 1
                    if run <= 2:
                        t_freq[0] += run
                    elif run <= 18:
                        t_freq[1] += 1
                    elif run == 19:
                        t_freq[0] += 1
                        t_freq[1] += 1
                    else:
                        t_freq[2] += 1
                else:
                    t_freq[v + 2] += 1

            t_root, t_len, t_code = _build_canonical_huffman(t_freq)
            if t_root >= _LZH_NT:
                write_pt_len(_LZH_NT, _LZH_TBIT, 3, t_len)
            else:
                put_bits(_LZH_TBIT, 0)
                put_bits(_LZH_TBIT, t_root)

            # Emit RLE-encoded character/length Huffman bit-length table
            put_bits(_LZH_CBIT, cnt)
            i = 0
            while i < cnt:
                v = c_len[i]
                i += 1
                if v == 0:
                    run = 1
                    while i < cnt and c_len[i] == 0:
                        i += 1
                        run += 1
                    if run <= 2:
                        for _ in range(run):
                            put_bits(t_len[0], t_code[0])
                    elif run <= 18:
                        put_bits(t_len[1], t_code[1])
                        put_bits(4, run - 3)
                    elif run == 19:
                        put_bits(t_len[0], t_code[0])
                        put_bits(t_len[1], t_code[1])
                        put_bits(4, 15)
                    else:
                        put_bits(t_len[2], t_code[2])
                        put_bits(_LZH_CBIT, run - 20)
                else:
                    put_bits(t_len[v + 2], t_code[v + 2])
        else:
            put_bits(_LZH_TBIT, 0)
            put_bits(_LZH_TBIT, 0)
            put_bits(_LZH_CBIT, 0)
            put_bits(_LZH_CBIT, c_root)

        p_root, p_len, p_code = _build_canonical_huffman(p_freq)
        if p_root >= _LZH_NP:
            write_pt_len(_LZH_NP, _LZH_PBIT, -1, p_len)
        else:
            put_bits(_LZH_PBIT, 0)
            put_bits(_LZH_PBIT, p_root)

        acc = bit_acc
        blen = bit_len
        out_append = out.append
        for sym, dist in zip(tok_syms, tok_dists):
            nb = c_len[sym]
            if nb:
                acc = (acc << nb) | c_code[sym]
                blen += nb
                while blen >= 8:
                    blen -= 8
                    out_append((acc >> blen) & 0xFF)
                    acc &= (1 << blen) - 1
            if sym >= 256:
                bl = dist.bit_length()
                nb = p_len[bl]
                if nb:
                    acc = (acc << nb) | p_code[bl]
                    blen += nb
                    while blen >= 8:
                        blen -= 8
                        out_append((acc >> blen) & 0xFF)
                        acc &= (1 << blen) - 1
                if bl > 1:
                    nb = bl - 1
                    acc = (acc << nb) | (dist & ((1 << nb) - 1))
                    blen += nb
                    while blen >= 8:
                        blen -= 8
                        out_append((acc >> blen) & 0xFF)
                        acc &= (1 << blen) - 1
        bit_acc = acc
        bit_len = blen

    # Fast LZSS tokenization with RLE fast-path + 3-byte hash table (8 KiB window)
    dic_size = 8192
    block_limit = 8192  # tokens per Huffman block (well under uint16 65535)
    head: dict[int, int] = {}
    tok_syms: list[int] = []
    tok_dists: list[int] = []
    syms_append = tok_syms.append
    dists_append = tok_dists.append
    head_get = head.get
    zero_run = _LZH_ZERO_RUN
    sym_bias = 256 - _LZH_THRESHOLD
    pos = 0

    while pos < n:
        # Fast path: repeated-byte run (distance 0 -> previous byte)
        if pos > 0 and data[pos] == data[pos - 1]:
            b = data[pos]
            end = pos + _LZH_MAX_MATCH
            if end > n:
                end = n
            span = end - pos
            if b == 0 and data[pos:end] == zero_run[:span]:
                run_end = end
            else:
                run_end = pos + 1
                while run_end < end and data[run_end] == b:
                    run_end += 1
            run_len = run_end - pos
            if run_len >= 2:
                if pos + 3 <= n:
                    head[(data[pos] << 16) | (data[pos + 1] << 8) | data[pos + 2]] = pos
                syms_append(run_len + sym_bias)
                dists_append(0)
                pos = run_end
                if len(tok_syms) >= block_limit:
                    send_block(tok_syms, tok_dists)
                    tok_syms.clear()
                    tok_dists.clear()
                continue

        best_len = 0
        best_dist = 0
        if pos + 3 <= n:
            key = (data[pos] << 16) | (data[pos + 1] << 8) | data[pos + 2]
            prev = head_get(key)
            head[key] = pos
            if prev is not None:
                dist = pos - prev - 1
                if 0 <= dist < dic_size:
                    max_l = n - pos
                    if max_l > _LZH_MAX_MATCH:
                        max_l = _LZH_MAX_MATCH
                    ml = 3
                    while ml < max_l and data[prev + ml] == data[pos + ml]:
                        ml += 1
                    best_len = ml
                    best_dist = dist

        if best_len >= 3:
            syms_append(best_len + sym_bias)
            dists_append(best_dist)
            limit_pos = pos + best_len
            if best_len <= 16:
                end_idx = limit_pos if limit_pos < n - 2 else n - 2
                for p2 in range(pos + 1, end_idx):
                    head[(data[p2] << 16) | (data[p2 + 1] << 8) | data[p2 + 2]] = p2
            pos = limit_pos
        else:
            syms_append(data[pos])
            dists_append(0)
            pos += 1

        if len(tok_syms) >= block_limit:
            send_block(tok_syms, tok_dists)
            tok_syms.clear()
            tok_dists.clear()

    if tok_syms:
        send_block(tok_syms, tok_dists)
    put_bits(7, 0)  # Flush trailing bits
    return bytes(out)
