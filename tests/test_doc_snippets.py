"""Execute all Python code blocks in README.md, docs/usage.md, and docs/timing.md so doc snippets never rot."""

from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path

from pulseroll import FurnaceInstrument, FurnaceSong

ROOT = Path(__file__).resolve().parents[1]
_PY_BLOCK_RE = re.compile(r"```python\n(.*?)```", re.DOTALL)


def _extract_python_blocks(path: Path) -> list[str]:
    return _PY_BLOCK_RE.findall(path.read_text(encoding="utf-8"))


def test_readme_python_snippets_execute(tmp_path: Path) -> None:
    blocks = _extract_python_blocks(ROOT / "README.md")
    assert blocks, "Expected at least one ```python block in README.md"

    # Seed the sample track, archive, and standalone patch referenced by the quickstart snippets
    seed = FurnaceSong(n_rows=16, title="Quickstart")
    seed.subsong.effect_columns[0] = 2
    seed_bytes = seed.to_bytes()
    (tmp_path / "track.fur").write_bytes(seed_bytes)
    with zipfile.ZipFile(tmp_path / "track.fur.zip", "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("track.fur", seed_bytes)
    FurnaceInstrument(name="Lead", type=0).save(tmp_path / "lead.fui")

    prev = Path.cwd()
    os.chdir(tmp_path)
    try:
        ns: dict[str, object] = {}
        for block in blocks:
            exec(compile(block, "README.md", "exec"), ns)
    finally:
        os.chdir(prev)


def test_docs_usage_python_snippets_execute(tmp_path: Path) -> None:
    blocks = _extract_python_blocks(ROOT / "docs" / "usage.md")
    assert blocks, "Expected Python blocks in docs/usage.md"

    seed = FurnaceSong(n_rows=16, title="Demo")
    (tmp_path / "demo.fur").write_bytes(seed.to_bytes())

    prev = Path.cwd()
    os.chdir(tmp_path)
    try:
        ns: dict[str, object] = {}
        for block in blocks:
            exec(compile(block, "docs/usage.md", "exec"), ns)
    finally:
        os.chdir(prev)


def test_docs_timing_python_snippets_execute(tmp_path: Path) -> None:
    blocks = _extract_python_blocks(ROOT / "docs" / "timing.md")
    assert blocks, "Expected Python blocks in docs/timing.md"

    seed = FurnaceSong(n_rows=8, title="TimingDemo")
    seed.set_note(0, 0, 0, "C-4")
    (tmp_path / "module.fur").write_bytes(seed.to_bytes())

    prev = Path.cwd()
    os.chdir(tmp_path)
    try:
        ns: dict[str, object] = {}
        for block in blocks:
            exec(compile(block, "docs/timing.md", "exec"), ns)
    finally:
        os.chdir(prev)
