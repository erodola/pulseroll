"""Unit tests for pulseroll._io (paths, streams, filename precedence, peek, partial writes)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from pulseroll import _io


class _PartialWriter:
    def __init__(self, chunk_size: int) -> None:
        self.chunk_size = chunk_size
        self.chunks: list[bytes] = []

    def write(self, data: memoryview) -> int:
        take = min(len(data), self.chunk_size)
        self.chunks.append(bytes(data[:take]))
        return take


class _NoneWriter:
    def __init__(self) -> None:
        self.received = bytearray()

    def write(self, data: memoryview) -> None:
        self.received.extend(data)


class _ZeroWriter:
    def write(self, data: memoryview) -> int:
        return 0


class _BrokenSeekableStream:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def seekable(self) -> bool:
        raise OSError("cannot check seekability")

    def read(self) -> bytes:
        return self._buf.read()


class _NamedBytesIO(io.BytesIO):
    def __init__(self, initial: bytes, name: object) -> None:
        super().__init__(initial)
        self.name = name


def test_read_from_paths_and_streams(tmp_path: Path) -> None:
    payload = b"\x00\x01pulseroll\xff"
    path = tmp_path / "song.fur"
    path.write_bytes(payload)

    assert _io.read(path) == payload
    assert _io.read(str(path)) == payload
    assert _io.read(str(path).encode()) == payload

    stream = io.BytesIO(b"PREFIX" + payload)
    stream.seek(6)
    assert _io.read(stream) == payload


def test_read_rejects_text_stream() -> None:
    with pytest.raises(TypeError, match="binary mode"):
        _io.read(io.StringIO("not bytes"))  # type: ignore[arg-type]


def test_peek_restores_seekable_stream_position(tmp_path: Path) -> None:
    payload = b"HEADER_DATA_TAIL"
    stream = io.BytesIO(payload)
    stream.seek(7)

    assert _io.peek(stream) == b"DATA_TAIL"
    assert stream.tell() == 7

    path = tmp_path / "mod.fur"
    path.write_bytes(payload)
    with open(path, "rb") as handle:
        handle.seek(3)
        assert _io.peek(handle) == payload[3:]
        assert handle.tell() == 3


def test_peek_works_on_non_seekable_streams(tmp_path: Path) -> None:
    archive = tmp_path / "mods.zip"
    payload = b"ZIP_MEMBER_PAYLOAD"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("track.fur", payload)

    with zipfile.ZipFile(archive) as zf, zf.open("track.fur") as member:
        assert _io.peek(member) == payload

    broken = _BrokenSeekableStream(payload)
    assert _io.peek(broken) == payload  # type: ignore[arg-type]


def test_stream_name_filename_hint_wins_over_stream_name(tmp_path: Path) -> None:
    named = _NamedBytesIO(b"abc", name=str(tmp_path / "from_stream.ftm"))
    assert _io.stream_name(named) == str(tmp_path / "from_stream.ftm")
    assert _io.stream_name(named, filename="override.fur") == "override.fur"
    assert _io.stream_name(named, filename=Path("override.hvl")) == "override.hvl"

    fd_stream = _NamedBytesIO(b"abc", name=42)
    assert _io.stream_name(fd_stream) == ""
    assert _io.stream_name(fd_stream, filename="hint.ahx") == "hint.ahx"

    anon = io.BytesIO(b"abc")
    assert _io.stream_name(anon) == ""
    assert _io.label(anon) == "<stream>"
    assert _io.label(anon, filename="mem.fur") == "mem.fur"
    assert _io.label(tmp_path / "disk.fur") == str(tmp_path / "disk.fur")


def test_write_paths_and_streams(tmp_path: Path) -> None:
    payload = b"0123456789ABCDEF"
    dest = tmp_path / "out.fur"
    _io.write(dest, payload)
    assert dest.read_bytes() == payload

    buf = io.BytesIO()
    _io.write(buf, bytearray(payload))
    assert buf.getvalue() == payload

    partial = _PartialWriter(chunk_size=3)
    _io.write(partial, memoryview(payload))  # type: ignore[arg-type]
    assert b"".join(partial.chunks) == payload
    assert len(partial.chunks) == 6

    none_writer = _NoneWriter()
    _io.write(none_writer, payload)  # type: ignore[arg-type]
    assert bytes(none_writer.received) == payload

    with pytest.raises(OSError, match="accepted 0"):
        _io.write(_ZeroWriter(), payload)  # type: ignore[arg-type]


def test_as_payload() -> None:
    assert _io.as_payload(b"abc") == b"abc"
    assert _io.as_payload(bytearray(b"abc")) == b"abc"
    assert _io.as_payload(memoryview(b"abc")) == b"abc"
    with pytest.raises(TypeError):
        _io.as_payload("abc")
    with pytest.raises(TypeError):
        _io.as_payload(123)
