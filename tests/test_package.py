"""Baseline package metadata, PEP 561 marker, and zero-dependency checks."""

from __future__ import annotations

import importlib.resources
import subprocess
import sys

import pulseroll


def test_version_and_exports() -> None:
    assert isinstance(pulseroll.__version__, str)
    assert pulseroll.__version__
    assert "__version__" in pulseroll.__all__


def test_py_typed_marker_present() -> None:
    marker = importlib.resources.files("pulseroll").joinpath("py.typed")
    assert marker.is_file()


def test_import_has_zero_numpy_dependency() -> None:
    code = "import sys, pulseroll; assert 'numpy' not in sys.modules"
    result = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
