"""Little Sound DJ (LSDJ) RLE / special-action block compression and decompression.

LSDJ stores compressed 32 KiB (``0x8000``-byte) songs in 512-byte (``0x200``-byte)
blocks across both ``.lsdsng`` project files and 128 KiB ``.sav`` Game Boy SRAM
flashcart banks (up to 191 data blocks in a ``.sav`` bank).

Compression stream tokens:

- ``0xC0 0xC0`` -> literal byte ``0xC0``
- ``0xC0 <val> <count>`` -> repeat byte ``<val>`` ``<count>`` times
- ``0xE0 0xE0`` -> literal byte ``0xE0``
- ``0xE0 0xF0 <count>`` -> repeat 16-byte default wavetable ``<count>`` times
- ``0xE0 0xF1 <count>`` -> repeat 16-byte default instrument ``<count>`` times
- ``0xE0 0xFF`` -> end of compressed song stream
- ``0xE0 <block_id>`` (``1..191``) -> switch to next 512-byte block
"""

from __future__ import annotations

from ...errors import FormatError, TruncatedDataError

__all__ = [
    "LSDJ_BLOCK_SIZE",
    "LSDJ_DEFAULT_INSTRUMENT",
    "LSDJ_DEFAULT_WAVE",
    "LSDJ_LSDSNG_HEADER_SIZE",
    "LSDJ_LSDSNG_NAME_LENGTH",
    "LSDJ_SAV_BLOCK_COUNT",
    "LSDJ_SAV_BLOCKS_OFFSET",
    "LSDJ_SAV_HEADER_OFFSET",
    "LSDJ_SAV_MAX_PROJECTS",
    "LSDJ_SAV_SIZE",
    "LSDJ_SONG_SIZE",
    "compress_song_blocks",
    "decompress_lsdsng_blocks",
    "decompress_sav_project",
]

LSDJ_SONG_SIZE: int = 0x8000
LSDJ_BLOCK_SIZE: int = 0x200
LSDJ_LSDSNG_NAME_LENGTH: int = 8
LSDJ_LSDSNG_HEADER_SIZE: int = 9
LSDJ_SAV_SIZE: int = 0x20000
LSDJ_SAV_HEADER_OFFSET: int = 0x8000
LSDJ_SAV_BLOCKS_OFFSET: int = 0x8200
LSDJ_SAV_MAX_PROJECTS: int = 32
LSDJ_SAV_BLOCK_COUNT: int = 191
LSDJ_MAX_LSDSNG_BLOCKS: int = 192

_RLE_BYTE: int = 0xC0
_SA_BYTE: int = 0xE0
_SA_DEFAULT_WAVE: int = 0xF0
_SA_DEFAULT_INSTRUMENT: int = 0xF1
_SA_EOF: int = 0xFF

LSDJ_DEFAULT_WAVE: bytes = bytes(
    (
        0x8E,
        0xCD,
        0xCC,
        0xBB,
        0xAA,
        0xA9,
        0x99,
        0x88,
        0x87,
        0x76,
        0x66,
        0x55,
        0x54,
        0x43,
        0x32,
        0x31,
    )
)

LSDJ_DEFAULT_INSTRUMENT: bytes = bytes(
    (
        0xA8,
        0x00,
        0x00,
        0xFF,
        0x00,
        0x00,
        0x03,
        0x00,
        0x00,
        0xD0,
        0x00,
        0x00,
        0x00,
        0xF3,
        0x00,
        0x00,
    )
)


def _decompress_one_block(block: bytes, out: bytearray) -> int:
    """Decompress a single 512-byte LSDJ block into ``out``.

    Returns ``0xFF`` on EOF or the 1-based next block index ``0..254`` on block jump.
    Raises :class:`TruncatedDataError` or :class:`FormatError` on malformed input.
    """
    if len(block) != LSDJ_BLOCK_SIZE:
        raise TruncatedDataError(
            f"LSDJ compressed block must be {LSDJ_BLOCK_SIZE} bytes, got {len(block)}."
        )

    pos = 0
    size = LSDJ_BLOCK_SIZE
    out_extend = out.extend
    out_append = out.append

    while pos < size:
        b = block[pos]
        pos += 1
        if b == _RLE_BYTE:
            if pos >= size:
                raise TruncatedDataError("Truncated LSDJ RLE token at end of compressed block.")
            val = block[pos]
            pos += 1
            if val == _RLE_BYTE:
                if len(out) >= LSDJ_SONG_SIZE:
                    raise FormatError(
                        f"LSDJ compressed stream exceeds {LSDJ_SONG_SIZE} uncompressed bytes."
                    )
                out_append(_RLE_BYTE)
            else:
                if pos >= size:
                    raise TruncatedDataError("Truncated LSDJ RLE count at end of compressed block.")
                count = block[pos]
                pos += 1
                if len(out) + count > LSDJ_SONG_SIZE:
                    raise FormatError(
                        f"LSDJ RLE run ({count} bytes) overflows {LSDJ_SONG_SIZE}-byte song memory."
                    )
                if count:
                    out_extend(bytes((val,)) * count)
        elif b == _SA_BYTE:
            if pos >= size:
                raise TruncatedDataError("Truncated LSDJ special-action token at end of compressed block.")
            cmd = block[pos]
            pos += 1
            if cmd == _SA_BYTE:
                if len(out) >= LSDJ_SONG_SIZE:
                    raise FormatError(
                        f"LSDJ compressed stream exceeds {LSDJ_SONG_SIZE} uncompressed bytes."
                    )
                out_append(_SA_BYTE)
            elif cmd == _SA_DEFAULT_WAVE:
                if pos >= size:
                    raise TruncatedDataError("Truncated LSDJ default-wave repeat count.")
                count = block[pos]
                pos += 1
                add_len = count * 16
                if len(out) + add_len > LSDJ_SONG_SIZE:
                    raise FormatError(
                        f"LSDJ default-wave repeat ({add_len} bytes) overflows {LSDJ_SONG_SIZE}-byte song memory."
                    )
                if count:
                    out_extend(LSDJ_DEFAULT_WAVE * count)
            elif cmd == _SA_DEFAULT_INSTRUMENT:
                if pos >= size:
                    raise TruncatedDataError("Truncated LSDJ default-instrument repeat count.")
                count = block[pos]
                pos += 1
                add_len = count * 16
                if len(out) + add_len > LSDJ_SONG_SIZE:
                    raise FormatError(
                        f"LSDJ default-instrument repeat ({add_len} bytes) overflows "
                        f"{LSDJ_SONG_SIZE}-byte song memory."
                    )
                if count:
                    out_extend(LSDJ_DEFAULT_INSTRUMENT * count)
            elif cmd == _SA_EOF or (1 <= cmd <= LSDJ_SAV_BLOCK_COUNT):
                # 0xFF = EOF, 1..191 = next block jump target (1-based in .sav)
                return cmd
            else:
                raise FormatError(f"Invalid LSDJ special-action opcode 0xE0 0x{cmd:02X}.")
        else:
            if len(out) >= LSDJ_SONG_SIZE:
                raise FormatError(
                    f"LSDJ compressed stream exceeds {LSDJ_SONG_SIZE} uncompressed bytes."
                )
            out_append(b)

    raise FormatError("LSDJ compressed block ended without a block-jump or EOF (0xE0 0xFF) marker.")


def decompress_lsdsng_blocks(blocks: bytes) -> bytes:
    """Decompress linear 512-byte blocks from an ``.lsdsng`` payload into 32 KiB song memory.

    Per the ``.lsdsng`` format specification, block-jump IDs embedded in each block
    are ignored and blocks are consumed sequentially because ``.lsdsng`` files store
    a single project's blocks contiguously.
    """
    n_bytes = len(blocks)
    if n_bytes < LSDJ_BLOCK_SIZE:
        raise TruncatedDataError(
            f"LSDJ .lsdsng compressed payload too short ({n_bytes} bytes; need at least {LSDJ_BLOCK_SIZE})."
        )
    if n_bytes % LSDJ_BLOCK_SIZE != 0:
        raise FormatError(
            f"LSDJ .lsdsng compressed payload length ({n_bytes}) is not a multiple of {LSDJ_BLOCK_SIZE} bytes."
        )
    n_blocks = n_bytes // LSDJ_BLOCK_SIZE
    if n_blocks > LSDJ_MAX_LSDSNG_BLOCKS:
        raise FormatError(
            f"LSDJ .lsdsng contains {n_blocks} blocks (maximum {LSDJ_MAX_LSDSNG_BLOCKS})."
        )

    out = bytearray()
    for block_idx in range(n_blocks):
        start = block_idx * LSDJ_BLOCK_SIZE
        marker = _decompress_one_block(blocks[start : start + LSDJ_BLOCK_SIZE], out)
        if marker == _SA_EOF:
            if block_idx != n_blocks - 1:
                raise FormatError(
                    f"LSDJ .lsdsng contains {n_blocks - 1 - block_idx} trailing block(s) after EOF marker."
                )
            if len(out) != LSDJ_SONG_SIZE:
                raise FormatError(
                    f"LSDJ .lsdsng decompressed to {len(out)} bytes (expected exactly {LSDJ_SONG_SIZE})."
                )
            return bytes(out)

    raise TruncatedDataError("LSDJ .lsdsng compressed stream reached end of blocks without EOF marker.")


def decompress_sav_project(
    sav_bytes: bytes,
    project_slot: int,
    block_alloc_table: bytes,
) -> tuple[bytes, tuple[int, ...]]:
    """Decompress one archived project slot (``0..31``) from a 128 KiB ``.sav`` bank.

    Returns ``(song_memory_bytes, used_1based_block_ids)`` after verifying that
    every jumped block is in range ``1..191``, acyclic, and owned by ``project_slot``
    in ``block_alloc_table``.
    """
    if len(sav_bytes) != LSDJ_SAV_SIZE:
        raise TruncatedDataError(
            f"LSDJ .sav payload must be exactly {LSDJ_SAV_SIZE} bytes, got {len(sav_bytes)}."
        )
    if len(block_alloc_table) != LSDJ_SAV_BLOCK_COUNT:
        raise FormatError(
            f"LSDJ .sav block allocation table must be {LSDJ_SAV_BLOCK_COUNT} bytes."
        )
    if not (0 <= project_slot < LSDJ_SAV_MAX_PROJECTS):
        raise ValueError(f"LSDJ .sav project slot must be in 0..31, got {project_slot}.")

    first_idx = -1
    for i, owner in enumerate(block_alloc_table):
        if owner == project_slot:
            first_idx = i + 1  # 1-based block ID
            break
    if first_idx < 0:
        raise FormatError(f"LSDJ .sav project slot {project_slot} has no allocated blocks.")

    out = bytearray()
    visited: set[int] = set()
    chain: list[int] = []
    cur_block = first_idx

    while True:
        if cur_block < 1 or cur_block > LSDJ_SAV_BLOCK_COUNT:
            raise FormatError(
                f"LSDJ .sav project slot {project_slot} references out-of-range block {cur_block} "
                f"(valid range 1..{LSDJ_SAV_BLOCK_COUNT})."
            )
        if cur_block in visited:
            raise FormatError(
                f"LSDJ .sav project slot {project_slot} contains a cyclic block chain at block {cur_block}."
            )
        owner = block_alloc_table[cur_block - 1]
        if owner != project_slot:
            raise FormatError(
                f"LSDJ .sav project slot {project_slot} jumped to block {cur_block} owned by slot {owner}."
            )
        visited.add(cur_block)
        chain.append(cur_block)

        off = LSDJ_SAV_BLOCKS_OFFSET + (cur_block - 1) * LSDJ_BLOCK_SIZE
        marker = _decompress_one_block(sav_bytes[off : off + LSDJ_BLOCK_SIZE], out)
        if marker == _SA_EOF:
            if len(out) != LSDJ_SONG_SIZE:
                raise FormatError(
                    f"LSDJ .sav project slot {project_slot} decompressed to {len(out)} bytes "
                    f"(expected exactly {LSDJ_SONG_SIZE})."
                )
            return bytes(out), tuple(chain)
        cur_block = marker


def compress_song_blocks(
    song_bytes: bytes,
    *,
    start_block: int = 1,
    max_blocks: int = LSDJ_SAV_BLOCK_COUNT,
) -> list[bytes]:
    """Compress 32 KiB LSDJ song memory into deterministic 512-byte blocks.

    Block jump tokens use consecutive 1-based block IDs starting at ``start_block``.
    Raises :class:`FormatError` if ``song_bytes`` is not 32,768 bytes or requires
    more than ``max_blocks`` blocks.
    """
    if len(song_bytes) != LSDJ_SONG_SIZE:
        raise FormatError(
            f"LSDJ song memory must be exactly {LSDJ_SONG_SIZE} bytes, got {len(song_bytes)}."
        )
    if start_block < 1 or max_blocks < 1:
        raise ValueError("start_block and max_blocks must be >= 1.")

    blocks: list[bytes] = []
    cur = bytearray()
    cur_block = start_block
    pos = 0
    end = LSDJ_SONG_SIZE

    def _emit(token: bytes) -> None:
        nonlocal cur, cur_block
        # Reserve 2 bytes at the end of every block for 0xE0 <next_block> or 0xE0 0xFF.
        if len(cur) + len(token) + 2 > LSDJ_BLOCK_SIZE:
            next_block = cur_block + 1
            if len(blocks) + 1 >= max_blocks or next_block >= 0xF0:
                raise FormatError(
                    f"Compressed LSDJ song exceeds available block capacity ({max_blocks} blocks)."
                )
            cur.append(_SA_BYTE)
            cur.append(next_block)
            if len(cur) < LSDJ_BLOCK_SIZE:
                cur.extend(b"\x00" * (LSDJ_BLOCK_SIZE - len(cur)))
            blocks.append(bytes(cur))
            cur = bytearray()
            cur_block = next_block
        cur.extend(token)

    while pos < end:
        # 1. Default wavetable run (16 bytes)
        if pos + 16 <= end and song_bytes[pos : pos + 16] == LSDJ_DEFAULT_WAVE:
            count = 1
            pos += 16
            while count < 0xFF and pos + 16 <= end and song_bytes[pos : pos + 16] == LSDJ_DEFAULT_WAVE:
                count += 1
                pos += 16
            _emit(bytes((_SA_BYTE, _SA_DEFAULT_WAVE, count)))
            continue

        # 2. Default instrument run (16 bytes)
        if pos + 16 <= end and song_bytes[pos : pos + 16] == LSDJ_DEFAULT_INSTRUMENT:
            count = 1
            pos += 16
            while (
                count < 0xFF
                and pos + 16 <= end
                and song_bytes[pos : pos + 16] == LSDJ_DEFAULT_INSTRUMENT
            ):
                count += 1
                pos += 16
            _emit(bytes((_SA_BYTE, _SA_DEFAULT_INSTRUMENT, count)))
            continue

        b = song_bytes[pos]
        if b == _RLE_BYTE:
            _emit(b"\xC0\xC0")
            pos += 1
            continue
        if b == _SA_BYTE:
            # Check for a long run of 0xE0 (>= 4) which compresses via RLE (0xC0 0xE0 <count>).
            if pos + 3 < end and song_bytes[pos + 1] == b and song_bytes[pos + 2] == b and song_bytes[pos + 3] == b:
                count = 4
                pos += 4
                while count < 0xFF and pos < end and song_bytes[pos] == b:
                    count += 1
                    pos += 1
                _emit(bytes((_RLE_BYTE, b, count)))
            else:
                _emit(b"\xE0\xE0")
                pos += 1
            continue

        # 3. Standard RLE for >= 4 consecutive identical non-0xC0 bytes
        if pos + 3 < end and song_bytes[pos + 1] == b and song_bytes[pos + 2] == b and song_bytes[pos + 3] == b:
            count = 4
            pos += 4
            while count < 0xFF and pos < end and song_bytes[pos] == b:
                count += 1
                pos += 1
            _emit(bytes((_RLE_BYTE, b, count)))
            continue

        _emit(bytes((b,)))
        pos += 1

    # Terminate stream with 0xE0 0xFF and pad final block with zeros to 512 bytes.
    if len(blocks) >= max_blocks:
        raise FormatError(
            f"Compressed LSDJ song exceeds available block capacity ({max_blocks} blocks)."
        )
    cur.append(_SA_BYTE)
    cur.append(_SA_EOF)
    if len(cur) < LSDJ_BLOCK_SIZE:
        cur.extend(b"\x00" * (LSDJ_BLOCK_SIZE - len(cur)))
    blocks.append(bytes(cur))
    return blocks
