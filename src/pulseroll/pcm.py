"""Zero-dependency PCM, DPCM, and wavetable buffers with optional lazy NumPy conversion."""

from __future__ import annotations

import array
import copy as _copy
from collections.abc import Callable, Sequence
from typing import Any

from ._validation import validate_bool, validate_float, validate_int, validate_optional_int

__all__ = [
    "SampleBuffer",
    "Wavetable",
    "as_pcm",
    "decode_dpcm_1bit",
    "encode_dpcm_1bit",
    "floats_to_pcm",
    "numpy_to_pcm",
    "pcm_to_floats",
    "pcm_to_numpy",
]


def _import_numpy() -> Any:
    try:
        import numpy as np
    except ImportError as exc:
        raise ImportError(
            "NumPy is required for array conversions; install it with `pip install 'pulseroll[numpy]'`."
        ) from exc
    return np


def as_pcm(data: Sequence[int] | bytes | bytearray | memoryview | array.array[int], sample_width: int = 2) -> array.array[int]:
    """Convert integer PCM frames or little-endian raw bytes to ``array('b')`` (width 1) or ``array('h')`` (width 2)."""
    width = validate_int(sample_width, min_value=1, max_value=2, name="sample_width")
    typecode = "b" if width == 1 else "h"
    if isinstance(data, array.array) and data.typecode == typecode:
        return array.array(typecode, data)
    if isinstance(data, (bytes, bytearray, memoryview)):
        raw = bytes(data)
        if width == 2 and len(raw) % 2 != 0:
            raise ValueError(f"16-bit PCM byte length must be even, got {len(raw)}.")
        out = array.array(typecode)
        out.frombytes(raw)
        if width == 2 and array.array("h", [1]).tobytes() != b"\x01\x00":
            out.byteswap()
        return out
    lo, hi = (-128, 127) if width == 1 else (-32768, 32767)
    return array.array(typecode, (validate_int(v, min_value=lo, max_value=hi, name="sample") for v in data))


def pcm_to_floats(pcm: array.array[int]) -> list[float]:
    """Convert signed 8-bit (``'b'``), unsigned 8-bit (``'B'``), or signed 16-bit (``'h'``) PCM to ``[-1.0, 1.0)``."""
    if not isinstance(pcm, array.array):
        raise TypeError(f"Expected array.array, got {type(pcm).__name__}.")
    if pcm.typecode == "b":
        return [v / 128.0 for v in pcm]
    if pcm.typecode == "B":
        return [(v - 128) / 128.0 for v in pcm]
    if pcm.typecode == "h":
        return [v / 32768.0 for v in pcm]
    raise ValueError(f"Unsupported PCM array typecode {pcm.typecode!r} (expected 'b', 'B', or 'h').")


def floats_to_pcm(floats: Sequence[float], sample_width: int = 2) -> array.array[int]:
    """Quantize normalized floats in ``[-1.0, 1.0)`` to signed 8-bit or 16-bit PCM."""
    width = validate_int(sample_width, min_value=1, max_value=2, name="sample_width")
    if width == 1:
        scale, lo, hi, code = 128.0, -128, 127, "b"
    else:
        scale, lo, hi, code = 32768.0, -32768, 32767, "h"
    out = array.array(code)
    for sample in floats:
        val = validate_float(sample, name="sample")
        q = int(round(val * scale))
        if q < lo:
            q = lo
        elif q > hi:
            q = hi
        out.append(q)
    return out


def decode_dpcm_1bit(raw: bytes | bytearray | memoryview, *, initial_level: int = 64) -> array.array[int]:
    """Decode NES 2A03 1-bit DPCM bytes (LSB-first, +/-2 step in 0..127) to signed 8-bit PCM."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes-like object for raw DPCM data, got {type(raw).__name__}.")
    level = validate_int(initial_level, min_value=0, max_value=127, name="initial_level")
    out = array.array("b")
    for byte in raw:
        for bit in range(8):
            if (byte >> bit) & 1:
                if level <= 125:
                    level += 2
            else:
                if level >= 2:
                    level -= 2
            out.append((level - 64) * 2)
    return out


def encode_dpcm_1bit(pcm: array.array[int], *, initial_level: int = 64) -> bytes:
    """Encode signed/unsigned 8-bit or signed 16-bit PCM into NES 2A03 1-bit DPCM bytes."""
    if not isinstance(pcm, array.array):
        raise TypeError(f"Expected array.array, got {type(pcm).__name__}.")
    if pcm.typecode not in ("b", "B", "h"):
        raise ValueError(f"Unsupported PCM array typecode {pcm.typecode!r} (expected 'b', 'B', or 'h').")
    level = validate_int(initial_level, min_value=0, max_value=127, name="initial_level")
    out = bytearray()
    cur_byte = 0
    bit = 0
    for sample in pcm:
        if pcm.typecode == "b":
            target = (sample // 2) + 64
        elif pcm.typecode == "B":
            target = sample // 2
        else:
            target = (sample >> 9) + 64
        if target >= level:
            cur_byte |= 1 << bit
            if level <= 125:
                level += 2
        else:
            if level >= 2:
                level -= 2
        bit += 1
        if bit == 8:
            out.append(cur_byte)
            cur_byte = 0
            bit = 0
    if bit:
        out.append(cur_byte)
    return bytes(out)


def pcm_to_numpy(pcm: array.array[int], *, normalized: bool = True) -> Any:
    """Convert a PCM ``array.array`` to a NumPy array without Python-level iteration."""
    if not isinstance(pcm, array.array):
        raise TypeError(f"Expected array.array, got {type(pcm).__name__}.")
    np = _import_numpy()
    norm = validate_bool(normalized, name="normalized")
    if pcm.typecode == "b":
        arr = np.frombuffer(pcm, dtype=np.int8).copy()
        return (arr.astype(np.float32) / np.float32(128.0)) if norm else arr
    if pcm.typecode == "B":
        arr = np.frombuffer(pcm, dtype=np.uint8).copy()
        return ((arr.astype(np.float32) - np.float32(128.0)) / np.float32(128.0)) if norm else arr
    if pcm.typecode == "h":
        arr = np.frombuffer(pcm, dtype=np.int16).copy()
        return (arr.astype(np.float32) / np.float32(32768.0)) if norm else arr
    raise ValueError(f"Unsupported PCM array typecode {pcm.typecode!r}.")


def numpy_to_pcm(arr: Any, *, sample_width: int | None = None) -> array.array[int]:
    """Convert a NumPy integer or float array to signed 8-bit or 16-bit PCM without Python loops."""
    np = _import_numpy()
    a = np.asarray(arr)
    if a.ndim != 1:
        raise ValueError(f"Expected 1D audio array, got shape {a.shape}.")
    if a.dtype == np.uint8:
        width = 1 if sample_width is None else validate_int(sample_width, min_value=1, max_value=2, name="sample_width")
        signed = a.astype(np.int16) - np.int16(128)
        if width == 1:
            out8 = array.array("b")
            out8.frombytes(signed.astype(np.int8).tobytes())
            return out8
        out16 = array.array("h")
        out16.frombytes((signed << 8).astype(np.dtype("=i2")).tobytes())
        return out16
    if a.dtype == np.int8:
        width = 1 if sample_width is None else validate_int(sample_width, min_value=1, max_value=2, name="sample_width")
        if width == 1:
            out = array.array("b")
            out.frombytes(a.tobytes())
            return out
        scaled = (a.astype(np.int16) << 8).astype(np.dtype("=i2"))
        out16 = array.array("h")
        out16.frombytes(scaled.tobytes())
        return out16
    if a.dtype.kind == "i" and a.dtype.itemsize == 2:
        width = 2 if sample_width is None else validate_int(sample_width, min_value=1, max_value=2, name="sample_width")
        native = a.astype(np.dtype("=i2"), copy=False)
        if width == 2:
            out16 = array.array("h")
            out16.frombytes(native.tobytes())
            return out16
        scaled8 = (native >> 8).astype(np.int8)
        out8 = array.array("b")
        out8.frombytes(scaled8.tobytes())
        return out8
    if np.issubdtype(a.dtype, np.floating):
        if not np.all(np.isfinite(a)):
            raise ValueError("Floating-point audio array must contain only finite values (no NaN or Inf).")
        width = 2 if sample_width is None else validate_int(sample_width, min_value=1, max_value=2, name="sample_width")
        if width == 1:
            q = np.clip(np.rint(a.astype(np.float64) * 128.0), -128, 127).astype(np.int8)
            out8 = array.array("b")
            out8.frombytes(q.tobytes())
            return out8
        q16 = np.clip(np.rint(a.astype(np.float64) * 32768.0), -32768, 32767).astype(np.dtype("=i2"))
        out16 = array.array("h")
        out16.frombytes(q16.tobytes())
        return out16
    raise TypeError(f"Unsupported NumPy dtype {a.dtype} for PCM conversion.")


class SampleBuffer:
    """Lazy-decoding sample audio container supporting raw pass-through via ``_pending``."""

    __slots__ = (
        "name",
        "sample_rate",
        "depth",
        "loop_start",
        "loop_end",
        "loop_mode",
        "_pending",
        "_data",
        "_decoded_snapshot",
    )

    def __init__(
        self,
        *,
        name: str = "",
        sample_rate: int = 8363,
        depth: int = 16,
        loop_start: int | None = None,
        loop_end: int | None = None,
        loop_mode: int = 0,
        data: array.array[int] | None = None,
        pending: tuple[bytes, Callable[[bytes], array.array[int]]] | None = None,
    ) -> None:
        if not isinstance(name, str):
            raise TypeError(f"Expected str for name, got {type(name).__name__}.")
        if data is not None and pending is not None:
            raise ValueError("Cannot pass both data and pending to SampleBuffer.")
        if data is not None:
            if not isinstance(data, array.array):
                raise TypeError(f"Expected array.array for data, got {type(data).__name__}.")
            if data.typecode not in ("b", "B", "h"):
                raise ValueError(f"Unsupported PCM array typecode {data.typecode!r} (expected 'b', 'B', or 'h').")
        self.name: str = name
        self.sample_rate: int = validate_int(sample_rate, min_value=0, name="sample_rate")
        self.depth: int = validate_int(depth, min_value=0, name="depth")
        self.loop_start: int | None = validate_optional_int(loop_start, min_value=0, name="loop_start")
        self.loop_end: int | None = validate_optional_int(loop_end, min_value=0, name="loop_end")
        self.loop_mode: int = validate_int(loop_mode, min_value=0, name="loop_mode")
        self._pending: tuple[bytes, Callable[[bytes], array.array[int]]] | None = pending
        self._data: array.array[int] | None = data
        self._decoded_snapshot: bytes | None = data.tobytes() if data is not None else None
        if data is None and pending is None:
            self._data = array.array("h" if depth == 16 else "b")
            self._decoded_snapshot = b""

    @classmethod
    def from_numpy(
        cls,
        arr: Any,
        *,
        name: str = "",
        sample_rate: int = 8363,
        sample_width: int | None = None,
        loop_start: int | None = None,
        loop_end: int | None = None,
        loop_mode: int = 0,
    ) -> SampleBuffer:
        """Construct a :class:`SampleBuffer` from a 1D NumPy array (requires optional NumPy)."""
        pcm = numpy_to_pcm(arr, sample_width=sample_width)
        depth = 16 if pcm.typecode == "h" else 8
        return cls(
            name=name,
            sample_rate=sample_rate,
            depth=depth,
            loop_start=loop_start,
            loop_end=loop_end,
            loop_mode=loop_mode,
            data=pcm,
        )

    def _decoded_view(self) -> array.array[int]:
        """Return decoded PCM without mutating lazy ``_pending`` state."""
        if self._data is not None:
            return self._data
        assert self._pending is not None
        raw, decoder = self._pending
        return decoder(raw)

    @property
    def is_decoded(self) -> bool:
        """Return True if sample PCM has already been decoded into memory."""
        return self._data is not None

    def raw_pending_bytes(self) -> bytes | None:
        """Return undecoded raw payload bytes if still lazy, else ``None``."""
        return None if self._pending is None else self._pending[0]

    @property
    def data(self) -> array.array[int]:
        """Decoded PCM ``array.array`` (lazily decoded on first access)."""
        if self._data is None:
            assert self._pending is not None
            raw, decoder = self._pending
            decoded = decoder(raw)
            self._data = decoded
            self._decoded_snapshot = decoded.tobytes()
            self._pending = None
        return self._data

    @data.setter
    def data(self, value: array.array[int]) -> None:
        if not isinstance(value, array.array):
            raise TypeError(f"Expected array.array, got {type(value).__name__}.")
        if value.typecode not in ("b", "B", "h"):
            raise ValueError(f"Unsupported PCM array typecode {value.typecode!r} (expected 'b', 'B', or 'h').")
        self._data = value
        self._decoded_snapshot = None
        self._pending = None
        self._on_data_mutated(value)

    def _data_was_mutated(self) -> bool:
        """Return True if ``self._data`` was reassigned or mutated in place since lazy decode."""
        if self._data is None:
            return False
        if self._decoded_snapshot is None:
            return True
        return self._data.tobytes() != self._decoded_snapshot

    def _on_data_mutated(self, value: array.array[int]) -> None:
        """Hook called after ``self.data = value`` for subclasses tracking raw payloads."""

    def to_floats(self) -> list[float]:
        """Return decoded sample frames normalized to ``[-1.0, 1.0)`` without mutating lazy state."""
        return pcm_to_floats(self._decoded_view())

    def to_numpy(self, *, normalized: bool = True) -> Any:
        """Return decoded sample frames as a NumPy array without mutating lazy state."""
        return pcm_to_numpy(self._decoded_view(), normalized=normalized)

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        assert isinstance(other, SampleBuffer)
        if (
            self.name != other.name
            or self.sample_rate != other.sample_rate
            or self.depth != other.depth
            or self.loop_start != other.loop_start
            or self.loop_end != other.loop_end
            or self.loop_mode != other.loop_mode
        ):
            return False
        if (
            self._pending is not None
            and other._pending is not None
            and self._pending[1] is other._pending[1]
            and self._pending[0] == other._pending[0]
        ):
            return True
        return self._decoded_view() == other._decoded_view()

    def _clone_base_into(self, clone: SampleBuffer) -> None:
        clone.name = self.name
        clone.sample_rate = self.sample_rate
        clone.depth = self.depth
        clone.loop_start = self.loop_start
        clone.loop_end = self.loop_end
        clone.loop_mode = self.loop_mode
        clone._pending = self._pending
        clone._data = None if self._data is None else array.array(self._data.typecode, self._data)
        clone._decoded_snapshot = self._decoded_snapshot

    def __copy__(self) -> SampleBuffer:
        cls = type(self)
        clone = cls.__new__(cls)
        self._clone_base_into(clone)
        for base in cls.__mro__:
            if base is SampleBuffer:
                break
            slots = getattr(base, "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot not in ("__dict__", "__weakref__") and hasattr(self, slot):
                    setattr(clone, slot, getattr(self, slot))
        if hasattr(self, "__dict__"):
            clone.__dict__.update(self.__dict__)
        return clone

    def __deepcopy__(self, memo: dict[int, object]) -> SampleBuffer:
        cls = type(self)
        clone = cls.__new__(cls)
        memo[id(self)] = clone
        self._clone_base_into(clone)
        for base in cls.__mro__:
            if base is SampleBuffer:
                break
            slots = getattr(base, "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot not in ("__dict__", "__weakref__") and hasattr(self, slot):
                    val = getattr(self, slot)
                    if isinstance(val, (int, float, str, bytes, bool, type(None))):
                        setattr(clone, slot, val)
                    else:
                        setattr(clone, slot, _copy.deepcopy(val, memo))
        if hasattr(self, "__dict__"):
            clone.__dict__.update(_copy.deepcopy(self.__dict__, memo))
        return clone


class Wavetable:
    """Lazy-decoding chip wavetable container supporting raw pass-through via ``_pending``."""

    __slots__ = ("_width", "max_val", "_pending", "_data")

    def __init__(
        self,
        *,
        width: int | None = None,
        max_val: int = 31,
        data: Sequence[int] | None = None,
        pending: tuple[bytes, Callable[[bytes], list[int]]] | None = None,
    ) -> None:
        if data is not None and pending is not None:
            raise ValueError("Cannot pass both data and pending to Wavetable.")
        self.max_val: int = validate_int(max_val, min_value=0, name="max_val")
        self._pending: tuple[bytes, Callable[[bytes], list[int]]] | None = pending
        if data is not None:
            steps = [validate_int(v, name="step") for v in data]
            if width is not None:
                w = validate_int(width, min_value=0, name="width")
                if w != len(steps):
                    raise ValueError(f"Wavetable width ({w}) must match len(data) ({len(steps)}).")
                self._width = w
            else:
                self._width = len(steps)
            self._data: list[int] | None = steps
        elif pending is not None:
            self._width = validate_int(32 if width is None else width, min_value=0, name="width")
            self._data = None
        else:
            self._width = validate_int(32 if width is None else width, min_value=0, name="width")
            self._data = [0] * self._width

    @property
    def width(self) -> int:
        """Number of steps in this wavetable (always reflects ``len(data)`` when decoded)."""
        return len(self._data) if self._data is not None else self._width

    @width.setter
    def width(self, value: int) -> None:
        w = validate_int(value, min_value=0, name="width")
        if self._data is None:
            if w == self._width:
                return
            _ = self.data
        self._width = w
        assert self._data is not None
        if len(self._data) < w:
            self._data.extend([0] * (w - len(self._data)))
        elif len(self._data) > w:
            del self._data[w:]

    @classmethod
    def from_numpy(cls, arr: Any, *, max_val: int = 31, normalized: bool = True) -> Wavetable:
        """Construct a :class:`Wavetable` from a 1D NumPy array (requires optional NumPy)."""
        np = _import_numpy()
        mv = validate_int(max_val, min_value=0, name="max_val")
        norm = validate_bool(normalized, name="normalized")
        a = np.asarray(arr)
        if a.ndim != 1:
            raise ValueError(f"Expected 1D wavetable array, got shape {a.shape}.")
        if norm:
            if np.issubdtype(a.dtype, np.floating) and not np.all(np.isfinite(a)):
                raise ValueError("Floating-point wavetable array must contain only finite values (no NaN or Inf).")
            if mv == 0:
                steps = [0] * len(a)
            else:
                scaled = np.clip(np.rint(((a.astype(np.float64) + 1.0) * 0.5) * mv), 0, mv).astype(np.int64)
                steps = [int(v) for v in scaled.tolist()]
        else:
            if not np.issubdtype(a.dtype, np.integer):
                raise TypeError(f"Expected integer NumPy dtype when normalized=False, got {a.dtype}.")
            steps = [int(v) for v in a.tolist()]
        return cls(width=len(steps), max_val=mv, data=steps)

    def _decoded_view(self) -> list[int]:
        """Return decoded wavetable steps without mutating lazy ``_pending`` state."""
        if self._data is not None:
            return self._data
        assert self._pending is not None
        raw, decoder = self._pending
        return decoder(raw)

    @property
    def is_decoded(self) -> bool:
        return self._data is not None

    def raw_pending_bytes(self) -> bytes | None:
        return None if self._pending is None else self._pending[0]

    @property
    def data(self) -> list[int]:
        """Decoded integer wavetable steps (lazily decoded on first access)."""
        if self._data is None:
            assert self._pending is not None
            raw, decoder = self._pending
            self._data = decoder(raw)
            self._pending = None
        return self._data

    @data.setter
    def data(self, value: Sequence[int]) -> None:
        self._data = [validate_int(v, name="step") for v in value]
        self._width = len(self._data)
        self._pending = None

    def to_numpy(self, *, normalized: bool = True) -> Any:
        """Return wavetable steps as a NumPy array without mutating lazy state."""
        np = _import_numpy()
        arr = np.asarray(self._decoded_view(), dtype=np.int32)
        if not validate_bool(normalized, name="normalized"):
            return arr
        if self.max_val <= 0:
            return np.zeros(len(arr), dtype=np.float32)
        return ((arr.astype(np.float32) / np.float32(self.max_val)) * np.float32(2.0)) - np.float32(1.0)

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        assert isinstance(other, Wavetable)
        if self.width != other.width or self.max_val != other.max_val:
            return False
        if (
            self._pending is not None
            and other._pending is not None
            and self._pending[1] is other._pending[1]
            and self._pending[0] == other._pending[0]
        ):
            return True
        return self._decoded_view() == other._decoded_view()

    def _clone_base_into(self, clone: Wavetable) -> None:
        clone._width = self._width
        clone.max_val = self.max_val
        clone._pending = self._pending
        clone._data = None if self._data is None else self._data[:]

    def __copy__(self) -> Wavetable:
        cls = type(self)
        clone = cls.__new__(cls)
        self._clone_base_into(clone)
        for base in cls.__mro__:
            if base is Wavetable:
                break
            slots = getattr(base, "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot not in ("__dict__", "__weakref__") and hasattr(self, slot):
                    setattr(clone, slot, getattr(self, slot))
        if hasattr(self, "__dict__"):
            clone.__dict__.update(self.__dict__)
        return clone

    def __deepcopy__(self, memo: dict[int, object]) -> Wavetable:
        cls = type(self)
        clone = cls.__new__(cls)
        memo[id(self)] = clone
        self._clone_base_into(clone)
        for base in cls.__mro__:
            if base is Wavetable:
                break
            slots = getattr(base, "__slots__", ())
            if isinstance(slots, str):
                slots = (slots,)
            for slot in slots:
                if slot not in ("__dict__", "__weakref__") and hasattr(self, slot):
                    val = getattr(self, slot)
                    if isinstance(val, (int, float, str, bytes, bool, type(None))):
                        setattr(clone, slot, val)
                    else:
                        setattr(clone, slot, _copy.deepcopy(val, memo))
        if hasattr(self, "__dict__"):
            clone.__dict__.update(_copy.deepcopy(self.__dict__, memo))
        return clone
