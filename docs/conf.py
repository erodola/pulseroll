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
