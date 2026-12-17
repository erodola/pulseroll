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
        data = self._read_source_bytes(source)
        if not (len(data) >= 8 and data[4:8] in (b"OKAY", b"BETA")):
            raise FormatError("Damaged synthetic module header.")
        self.loaded_bytes = data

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

    with pytest.raises(FormatError):
        load_song_from_bytes(b"ALPHBAD!")
    with pytest.raises(FormatError):
        load_song_from_bytes(b"completely_unknown")

    # Registered format with factory=None raises UnsupportedFormatError
    spec_gamma = _probe._FormatSpec(
        name="gamma",
        loader_name="GammaSong",
        extensions=(".gam",),
        check_valid=lambda d: d.startswith(b"GAMMA"),
        check_damaged=lambda d: d.startswith(b"GAM"),
        probe=lambda p, d: ProbeResult(p, "gamma", False, "GammaSong", (), ("Not implemented yet.",), {}),
        factory=None,
    )
    monkeypatch.setattr(_probe, "_REGISTRY", [spec_alpha, spec_beta, spec_gamma])
    monkeypatch.setattr(_probe, "_BY_NAME", {"alpha": spec_alpha, "beta": spec_beta, "gamma": spec_gamma})
    with pytest.raises(UnsupportedFormatError):
        load_song_from_bytes(b"GAMMA123")


def test_load_song_raises_format_error_on_truncated_real_formats_and_honors_hints(tmp_path: pytest.TempPathFactory) -> None:
    from pathlib import Path
    from pulseroll import TruncatedDataError

    # Truncated real formats raise FormatError/TruncatedDataError, not UnsupportedFormatError
    for payload, fname in (
        (b"-Furnace module-\x00\x00", "x.fur"),
        (b"FamiTracker Module\x40\x04\x00\x00", "x.ftm"),
        (b"THX\x00\x00", "x.ahx"),
        (b"HVL\x01\x00", "x.hvl"),
    ):
        with pytest.raises(TruncatedDataError):
            load_song_from_bytes(payload, filename=fname)

    # filename= hint overrides stream.name and also works on Path objects
    class _NonSeekable(io.RawIOBase):
        def __init__(self, data: bytes, name: str) -> None:
            self._buf = io.BytesIO(data)
            self.name = name

        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return False

        def read(self, size: int = -1) -> bytes:
            return self._buf.read(size)

    ns = _NonSeekable(b"NOT_A_FUR_FILE", name="wrong.ahx")
    with pytest.raises(FormatError):
        load_song(ns, filename="hint.fur")  # type: ignore[arg-type]

    blob = Path(str(tmp_path)) / "blob.bin"
    blob.write_bytes(b"NOT_A_FUR_FILE")
    assert detect_format(blob, filename="hint.fur") == "fur"
    with pytest.raises(FormatError):
        load_song(blob, filename="hint.fur")


# regression #226
def test_filename_none_accepted_across_loader_prober_and_instrument_apis() -> None:
    from pulseroll import (
        FTMInstrument,
        FTMSong,
        FurnaceInstrument,
        FurnaceSong,
        detect_instrument_format_from_bytes,
        load_instrument_from_bytes,
        probe_instrument_bytes,
    )

    fur_bytes = FurnaceSong(n_rows=4).to_bytes()
    assert detect_format_from_bytes(fur_bytes, filename=None) == "fur"
    assert probe_bytes(fur_bytes, filename=None).detected_format == "fur"
    assert isinstance(load_song_from_bytes(fur_bytes, filename=None), FurnaceSong)
    assert isinstance(FurnaceSong.from_bytes(fur_bytes, filename=None), FurnaceSong)

    ftm_bytes = FTMSong(n_rows=4).to_bytes()
    assert isinstance(FTMSong.from_bytes(ftm_bytes, filename=None), FTMSong)

    fui_bytes = FurnaceInstrument(name="NoneHint").to_bytes()
    assert detect_instrument_format_from_bytes(fui_bytes, filename=None) == "fui"
    assert probe_instrument_bytes(fui_bytes, filename=None).detected_format == "fui"
    assert isinstance(load_instrument_from_bytes(fui_bytes, filename=None), FurnaceInstrument)
    assert isinstance(FurnaceInstrument.from_bytes(fui_bytes, filename=None), FurnaceInstrument)

    fti_bytes = FTMInstrument(index=0, name="FtiNone").to_bytes()
    assert isinstance(FTMInstrument.from_bytes(fti_bytes, filename=None), FTMInstrument)
