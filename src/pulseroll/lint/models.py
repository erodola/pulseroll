"""Data models and diagnostic types for :mod:`pulseroll.lint`."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from ..song import Song

LintSeverity = Literal["error", "warning", "info"]

_SEVERITY_RANK: dict[str, int] = {"error": 0, "warning": 1, "info": 2}


@dataclass(frozen=True, slots=True)
class LintLocation:
    """Structured location pointer for a :class:`LintDiagnostic`."""

    subsong: int | None = None
    order_idx: int | None = None
    row: int | None = None
    channel: int | None = None
    instrument: int | None = None
    sample: int | None = None
    track_id: int | None = None
    section: str | None = None

    def format(self) -> str:
        """Render a compact human-readable location string."""
        parts: list[str] = []
        if self.section:
            parts.append(self.section)
        if self.subsong is not None:
            parts.append(f"sub={self.subsong}")
        if self.order_idx is not None:
            parts.append(f"order={self.order_idx}")
        if self.row is not None:
            parts.append(f"row={self.row}")
        if self.channel is not None:
            parts.append(f"ch={self.channel}")
        if self.track_id is not None:
            parts.append(f"track={self.track_id}")
        if self.instrument is not None:
            parts.append(f"inst={self.instrument}")
        if self.sample is not None:
            parts.append(f"sample={self.sample}")
        return " ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        """Serialize non-None location coordinates to a JSON-friendly dictionary."""
        out: dict[str, Any] = {}
        if self.section is not None:
            out["section"] = self.section
        if self.subsong is not None:
            out["subsong"] = self.subsong
        if self.order_idx is not None:
            out["order_idx"] = self.order_idx
        if self.row is not None:
            out["row"] = self.row
        if self.channel is not None:
            out["channel"] = self.channel
        if self.track_id is not None:
            out["track_id"] = self.track_id
        if self.instrument is not None:
            out["instrument"] = self.instrument
        if self.sample is not None:
            out["sample"] = self.sample
        return out


@dataclass(frozen=True, slots=True)
class LintDiagnostic:
    """One deterministic finding emitted by :func:`lint_song`."""

    severity: LintSeverity
    code: str
    target: str
    message: str
    location: LintLocation | None = None
    suggestion: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert this diagnostic to a JSON-compatible dictionary."""
        return {
            "severity": self.severity,
            "code": self.code,
            "target": self.target,
            "message": self.message,
            "location": self.location.to_dict() if self.location is not None else None,
            "suggestion": self.suggestion,
        }

    def format_line(self) -> str:
        """Render a concise single-line text representation."""
        from .._validation import sanitize_terminal_text

        loc = f" [{self.location.format()}]" if self.location is not None and self.location.format() else ""
        safe_msg = sanitize_terminal_text(self.message)
        base = f"{self.severity.upper():<7} {self.code} ({self.target}){loc}: {safe_msg}"
        if self.suggestion:
            return f"{base}\n        suggestion: {sanitize_terminal_text(self.suggestion)}"
        return base


@dataclass(frozen=True, slots=True)
class LintReport:
    """Aggregated lint result returned by :func:`lint_song` and :func:`check_driver`."""

    targets: tuple[str, ...]
    format: str
    diagnostics: tuple[LintDiagnostic, ...]
    truncated: bool = False

    @property
    def target(self) -> str:
        """Primary target name (comma-joined when multiple targets were evaluated)."""
        return ",".join(self.targets)

    @property
    def errors(self) -> tuple[LintDiagnostic, ...]:
        """Diagnostics with ``severity == 'error'``."""
        return tuple(d for d in self.diagnostics if d.severity == "error")

    @property
    def warnings(self) -> tuple[LintDiagnostic, ...]:
        """Diagnostics with ``severity == 'warning'``."""
        return tuple(d for d in self.diagnostics if d.severity == "warning")

    @property
    def infos(self) -> tuple[LintDiagnostic, ...]:
        """Diagnostics with ``severity == 'info'``."""
        return tuple(d for d in self.diagnostics if d.severity == "info")

    @property
    def error_count(self) -> int:
        """Number of ``error`` diagnostics in this report."""
        return sum(1 for d in self.diagnostics if d.severity == "error")

    @property
    def warning_count(self) -> int:
        """Number of ``warning`` diagnostics in this report."""
        return sum(1 for d in self.diagnostics if d.severity == "warning")

    @property
    def info_count(self) -> int:
        """Number of ``info`` diagnostics in this report."""
        return sum(1 for d in self.diagnostics if d.severity == "info")

    @property
    def ok(self) -> bool:
        """``True`` when no ``error`` diagnostics were emitted."""
        return not any(d.severity == "error" for d in self.diagnostics)

    @property
    def has_warnings(self) -> bool:
        """``True`` when at least one ``warning`` diagnostic was emitted."""
        return any(d.severity == "warning" for d in self.diagnostics)

    def to_dict(self) -> dict[str, Any]:
        """Serialize this report to a JSON-compatible dictionary."""
        return {
            "target": self.target,
            "targets": list(self.targets),
            "format": self.format,
            "ok": self.ok,
            "summary": {
                "errors": self.error_count,
                "warnings": self.warning_count,
                "info": self.info_count,
                "total": len(self.diagnostics),
                "truncated": self.truncated,
            },
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        """Serialize this report as UTF-8 JSON text."""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False, allow_nan=False)

    def format_text(self) -> str:
        """Format this report as readable multi-line terminal output."""
        lines: list[str] = []
        if not self.diagnostics:
            lines.append(f"OK ({self.target}): 0 errors, 0 warnings, 0 info.")
            return "\n".join(lines)
        for diag in self.diagnostics:
            lines.append(diag.format_line())
        suffix = " (truncated)" if self.truncated else ""
        status = "OK" if self.ok else "FAILED"
        lines.append(
            f"{status} ({self.target}): {self.error_count} error(s), "
            f"{self.warning_count} warning(s), {self.info_count} info{suffix}."
        )
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.format_text()


@dataclass(frozen=True, slots=True)
class LintTargetInfo:
    """Metadata describing a registered lint target profile."""

    name: str
    description: str
    applicable_formats: tuple[str, ...] = ()


LintCheckFn = Callable[["Song", Sequence[int]], list[LintDiagnostic]]


@dataclass(frozen=True, slots=True)
class _TargetSpec:
    info: LintTargetInfo
    check: LintCheckFn


_REGISTRY: dict[str, _TargetSpec] = {}

