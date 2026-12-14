"""Format-specific chip-tracker parsers, synthesis structs, and song classes."""

from __future__ import annotations

__all__: list[str] = []


def register_all() -> None:
    """Register all built-in format detectors and loaders with ``pulseroll.probe``."""
    from . import a2m, ahx, bambootracker, dmf, famitracker, furnace, goattracker, rad, vt2

    furnace.register()
    famitracker.register()
    ahx.register()
    dmf.register()
    vt2.register()
    goattracker.register()
    bambootracker.register()
    rad.register()
    a2m.register()
