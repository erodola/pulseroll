"""Sphinx configuration for the pulseroll documentation (https://erodola.github.io/pulseroll/).

Build from the repository root, with warnings as errors:

    pip install -r docs/requirements.txt -e .
    sphinx-build -W --keep-going -b html docs docs/_build/html
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import pulseroll  # noqa: E402

project = "pulseroll"
author = "Emanuele Rodolà"
copyright = "2026, Emanuele Rodolà"
release = pulseroll.__version__
version = release

extensions = [
    "myst_parser",
    "sphinx.ext.autodoc",
    "sphinx.ext.viewcode",
]

source_suffix = {
    ".rst": "restructuredtext",
    ".md": "markdown",
}
root_doc = "index"
exclude_patterns = ["_build", "requirements.txt"]

myst_heading_anchors = 3
myst_enable_extensions = ["colon_fence"]

autodoc_default_options = {
    "members": True,
    "member-order": "bysource",
    "show-inheritance": True,
}
autodoc_typehints = "signature"
autodoc_type_aliases = {
    "TSong": "Song",
}
autodoc_preserve_defaults = True
add_module_names = False
python_display_short_literal_types = True

html_baseurl = "https://erodola.github.io/pulseroll/"
html_theme = "furo"
html_title = f"pulseroll {release}"
html_show_sourcelink = False
html_theme_options = {
    "source_repository": "https://github.com/erodola/pulseroll/",
    "source_branch": "main",
    "source_directory": "docs/",
}


def _autodoc_process_bases(app: object, name: str, obj: object, options: object, bases: list[type]) -> None:
    """Display public ``Song`` instead of private ``_AHXBaseSong`` in generated API bases."""
    del app, name, obj, options
    from pulseroll.formats.ahx.song import _AHXBaseSong
    from pulseroll.song import Song

    for i, base in enumerate(bases):
        if base is _AHXBaseSong:
            bases[i] = Song


def _autodoc_process_signature(
    app: object,
    what: str,
    name: str,
    obj: object,
    options: object,
    signature: str | None,
    return_annotation: str | None,
) -> tuple[str | None, str | None]:
    """Normalize internal ``TSong`` TypeVar and dataclass ``<factory>`` sentinels in rendered signatures."""
    del app, what, name, obj, options
    if signature is not None:
        if "TSong" in signature:
            signature = signature.replace("TSong", "Song")
        if "<factory>" in signature:
            signature = signature.replace("<factory>", "...")
    if return_annotation is not None and "TSong" in return_annotation:
        return_annotation = return_annotation.replace("TSong", "Song")
    return signature, return_annotation


def setup(app: object) -> None:
    app.connect("autodoc-process-bases", _autodoc_process_bases)  # type: ignore[attr-defined]
    app.connect("autodoc-process-signature", _autodoc_process_signature)  # type: ignore[attr-defined]
