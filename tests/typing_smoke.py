"""Type-checking and runtime smoke test for pulseroll's public API.

Not a pytest module (the name does not match ``test_*.py``). Checked both with
mypy (reading ``pulseroll/py.typed``) and directly via ``python -I``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pulseroll
from pulseroll import (
    Cell,
    CellView,
    Effect,
    EffectInfo,
    EffectView,
    FormatError,
    OrderMatrix,
    PlaybackRowView,
    PulserollError,
    RowView,
    Song,
    SongDifference,
    SongView,
    Subsong,
    SubsongView,
    Track,
    TruncatedDataError,
    UnsupportedFormatError,
)

if TYPE_CHECKING:
    from typing_extensions import assert_type
else:

    def assert_type(value: Any, _type: Any) -> Any:
        return value


def check_package() -> str:
    version = assert_type(pulseroll.__version__, str)
    assert version
    err = assert_type(TruncatedDataError("short read"), TruncatedDataError)
    assert isinstance(err, FormatError)
    assert isinstance(err, PulserollError)
    assert isinstance(err, ValueError)
    unsupported = assert_type(UnsupportedFormatError("unsupported"), UnsupportedFormatError)
    assert isinstance(unsupported, NotImplementedError)
    return version


def check_core_types() -> None:
    fx = assert_type(Effect("F", 6), Effect)
    assert_type(fx.raw(), str)
    cell = assert_type(Cell("C-4", 0, 15, (fx,)), Cell)
    assert_type(cell.get_effect(0), "Effect | None")
    track = assert_type(Track(64), Track)
    assert_type(track.n_rows, int)
    orders = assert_type(OrderMatrix(4), OrderMatrix)
    assert_type(orders[0, 0], int)
    assert_type(orders[0], "tuple[int, ...]")
    sub = assert_type(Subsong(4), Subsong)
    assert_type(sub.n_channels, int)
    _ = (CellView, EffectInfo, EffectView, PlaybackRowView, RowView, Song, SongDifference, SongView, SubsongView)


def main() -> None:
    check_package()
    check_core_types()


if __name__ == "__main__":
    main()
