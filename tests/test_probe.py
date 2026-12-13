"""Unit tests for two-stage format detection (probe.py) and loader.py."""

from __future__ import annotations

import io
from typing import BinaryIO

import pytest

from pulseroll import (
    FormatError,
    ProbeResult,
    Song,
    UnsupportedFormatError,
    detect_format,
    detect_format_from_bytes,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)
from pulseroll import probe as _probe


class _FakeFormatSong(Song):
    FORMAT_NAME = "fakefmt"

    def __init__(self) -> None:
        super().__init__(n_channels=2, n_rows=4)
        self.loaded_bytes: bytes = b""

    def load(self, source: str | bytes | BinaryIO, *, filename: str = "") -> None:  # type: ignore[override]
        self.loaded_bytes = self._read_source_bytes(source)

    def to_bytes(self) -> bytes:
        return self.loaded_bytes


def test_two_stage_detection_and_loader_stream_behavior(monkeypatch: pytest.MonkeyPatch) -> None:
    # Register two synthetic formats: "alpha" (strong valid check) and "beta" (damaged magic overlap)
    spec_alpha = _probe._FormatSpec(
        name="alpha",
        loader_name="AlphaSong",
        extensions=(".alp",),
        check_valid=lambda d: d.startswith(b"ALPH") and len(d) >= 8 and d[4:8] == b"OKAY",
        check_damaged=lambda d: d.startswith(b"ALPH"),
        probe=lambda p, d: ProbeResult(
            p,
            "alpha",
            len(d) >= 8 and d[4:8] == b"OKAY",
            "AlphaSong",
            (),
            () if (len(d) >= 8 and d[4:8] == b"OKAY") else ("Damaged ALPHA header.",),
            {"size": len(d)},
        ),
        factory=_FakeFormatSong,
    )
    spec_beta = _probe._FormatSpec(
        name="beta",
        loader_name="BetaSong",
        extensions=(".bet",),
        check_valid=lambda d: len(d) >= 8 and d[4:8] == b"BETA",
        check_damaged=lambda d: False,
        probe=lambda p, d: ProbeResult(p, "beta", True, "BetaSong", (), (), {}),
        factory=_FakeFormatSong,
    )

    monkeypatch.setattr(_probe, "_REGISTRY", [spec_alpha, spec_beta])
    monkeypatch.setattr(_probe, "_BY_NAME", {"alpha": spec_alpha, "beta": spec_beta})
    monkeypatch.setattr(_probe, "_BUILTINS_LOADED", True)

    # Stage 1 beats Stage 2: starts with "ALPH" (damaged alpha) but has valid "BETA" at offset 4 -> beta wins!
    assert detect_format_from_bytes(b"ALPHBETA") == "beta"
    # Damaged alpha with no other valid format -> alpha damaged
    assert detect_format_from_bytes(b"ALPHBAD!") == "alpha"
    res = probe_bytes(b"ALPHBAD!")
    assert res.detected_format == "alpha"
    assert not res.supported
    assert res.errors == ("Damaged ALPHA header.",)

    # Extension fallback when magic absent
    assert detect_format_from_bytes(b"unknown", filename="song.alp") == "alpha"
    assert detect_format_from_bytes(b"unknown") is None

    # Seekable stream position restored on detect_format / probe_file
    stream = io.BytesIO(b"XXALPHOKAY!!")
    stream.seek(2)
    assert detect_format(stream) == "alpha"
    assert stream.tell() == 2
    pr = probe_file(stream, filename="hint.alp")
    assert pr.supported and pr.path == "hint.alp"
    assert stream.tell() == 2

    # load_song reads stream once and passes preloaded bytes
    song = load_song(stream)
    assert isinstance(song, _FakeFormatSong)
    assert song.loaded_bytes == b"ALPHOKAY!!"

    song2 = load_song_from_bytes(b"ALPHOKAY!!")
    assert isinstance(song2, _FakeFormatSong)

    with pytest.raises(UnsupportedFormatError):
        load_song_from_bytes(b"ALPHBAD!")
    with pytest.raises(FormatError):
        load_song_from_bytes(b"completely_unknown")
