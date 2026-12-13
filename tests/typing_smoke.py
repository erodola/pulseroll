"""Type-checking and runtime smoke test for pulseroll's public API.

Not a pytest module (the name does not match ``test_*.py``). Checked both with
mypy (reading ``pulseroll/py.typed``) and directly via ``python -I``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pulseroll
from pulseroll import (
    FormatError,
    PulserollError,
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


def main() -> None:
    check_package()


if __name__ == "__main__":
    main()
