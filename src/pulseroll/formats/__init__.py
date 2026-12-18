"""Format-specific chip-tracker parsers, synthesis structs, and song classes."""

from __future__ import annotations

__all__: list[str] = []


def register_all() -> None:
    """Register all built-in module format detectors and loaders with ``pulseroll.probe``."""
    from . import a2m, ahx, arkos, bambootracker, dmf, famitracker, furnace, goattracker, lsdj, rad, sf2, uge, vt2

    furnace.register()
    famitracker.register()
    ahx.register()
    dmf.register()
    vt2.register()
    goattracker.register()
    bambootracker.register()
    rad.register()
    a2m.register()
    lsdj.register()
    uge.register()
    arkos.register()
    sf2.register()


def register_instrument_formats() -> None:
    """Register all built-in standalone instrument/patch detectors and loaders with ``pulseroll.instruments``."""
    from ..instruments import _InstrumentFormatSpec, _register_instrument_format
    from .a2m.patch import is_damaged_a2i, is_valid_a2i, parse_a2i, probe_a2i
    from .bambootracker.patch import is_damaged_bti, is_valid_bti, parse_bti, probe_bti
    from .dmf.patch import is_valid_dmp, parse_dmp, probe_dmp
    from .famitracker.patch import is_damaged_fti, is_valid_fti, parse_fti, probe_fti
    from .furnace.patch import is_damaged_fui, is_valid_fui, parse_fui, probe_fui
    from .goattracker.patch import is_damaged_gti, is_valid_gti, parse_gti, probe_gti
    from .opl import (
        is_damaged_ibk,
        is_damaged_sbi,
        is_valid_ibk,
        is_valid_sbi,
        parse_ibk,
        parse_sbi,
        probe_ibk,
        probe_sbi,
    )

    _register_instrument_format(
        _InstrumentFormatSpec(
            name="fui",
            loader_name="FurnaceInstrument",
            extensions=(".fui",),
            has_magic=True,
            check_valid=is_valid_fui,
            check_damaged=is_damaged_fui,
            probe=probe_fui,
            load=lambda data, _name: parse_fui(data),
            probe_bounded=lambda path, data, cap: probe_fui(path, data, max_decompressed_bytes=cap),
            load_bounded=lambda data, _name, cap: parse_fui(data, max_decompressed_bytes=cap),
        )
    )
    _register_instrument_format(
        _InstrumentFormatSpec(
            name="fti",
            loader_name="FTMInstrument",
            extensions=(".fti",),
            has_magic=True,
            check_valid=is_valid_fti,
            check_damaged=is_damaged_fti,
            probe=probe_fti,
            load=lambda data, _name: parse_fti(data),
        )
    )
    _register_instrument_format(
        _InstrumentFormatSpec(
            name="bti",
            loader_name="BTMInstrument",
            extensions=(".bti",),
            has_magic=True,
            check_valid=is_valid_bti,
            check_damaged=is_damaged_bti,
            probe=probe_bti,
            load=lambda data, _name: parse_bti(data),
        )
    )
    _register_instrument_format(
        _InstrumentFormatSpec(
            name="ins",
            loader_name="GoatInstrument",
            extensions=(".ins",),
            has_magic=True,
            check_valid=is_valid_gti,
            check_damaged=is_damaged_gti,
            probe=probe_gti,
            load=lambda data, _name: parse_gti(data),
        )
    )
    _register_instrument_format(
        _InstrumentFormatSpec(
            name="a2i",
            loader_name="A2MInstrument",
            extensions=(".a2i",),
            has_magic=True,
            check_valid=is_valid_a2i,
            check_damaged=is_damaged_a2i,
            probe=probe_a2i,
            load=lambda data, _name: parse_a2i(data),
        )
    )
    _register_instrument_format(
        _InstrumentFormatSpec(
            name="sbi",
            loader_name="SBIInstrument",
            extensions=(".sbi",),
            has_magic=True,
            check_valid=is_valid_sbi,
            check_damaged=is_damaged_sbi,
            probe=probe_sbi,
            load=lambda data, _name: parse_sbi(data),
        )
    )
    _register_instrument_format(
        _InstrumentFormatSpec(
            name="ibk",
            loader_name="IBKBank",
            extensions=(".ibk",),
            has_magic=True,
            check_valid=is_valid_ibk,
            check_damaged=is_damaged_ibk,
            probe=probe_ibk,
            load=lambda data, _name: parse_ibk(data),
        )
    )
    _register_instrument_format(
        _InstrumentFormatSpec(
            name="dmp",
            loader_name="DMFInstrument",
            extensions=(".dmp",),
            has_magic=False,
            check_valid=is_valid_dmp,
            check_damaged=lambda _d, _n: False,
            probe=probe_dmp,
            load=lambda data, _name: parse_dmp(data),
        )
    )
